"""The revision log as a reader sees it, and what restoring a page needs (ADR 0016 A2, item 16).

:func:`history_page` lists the recorded revisions newest first (``GET
/api/history``): who, the note, when, what each touched and whether it can
still be rolled back or restored to. :func:`restore_plan` plans a restore:
what undoing every recorded revision after the one the page is wanted as
comes to. ``Document.history_page`` and ``Document.restore_batch`` run them
under the Document's lock; nothing here changes anything.

**Restoring is rewinding.** Making a page look as it did right after revision
``rev`` is undoing, newest first, every recorded revision after ``rev`` that
changed that page. Each one's records say what it found and left, so each
undo meets the state its revision left once the newer ones are undone (a
rollback among them included: it is a revision like any other). That is why a
restore needs no conflict rules of its own, and why it is one revision.

**The rewind is computed, not replayed.** Undoing 450 batches that each moved
2000 objects by putting 900,000 states back one after the other held the
Document's lock for ten seconds. The result does not need them: an object is,
at ``rev``, what the *oldest* later record of it found (``before``), and the
page must hold now what the *newest* one left (``after``). So the plan reads
every later record once and keeps two per object; only the draw order is
replayed, on a list of ids (:class:`_Order`), for the records that erased,
made or restacked something. The work is one dictionary write per record,
and the records kept are themselves bounded (``history.RECORDS_MEMORY_BYTES``),
so a restore holds the lock for a fraction of a second on any board the host
can hold.

**Scope is one page.** The records name objects and backgrounds per page; they
do not say that a page was added, removed or reordered. A restore of "the
whole board" could therefore not keep its promise, and a person looking at a
board means the page in front of them. The log is of the whole board (a batch
may touch several pages), but a restore rewinds one page and leaves the others.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from apeSketch.errors import RevertError
from apeSketch.history import History, ObjectRecord
from apeSketch.revert import (
    ObjectInverse,
    RemoveObject,
    RestoreBackground,
    RestoreObject,
)
from apeSketch.types import Page

HISTORY_LIMIT_DEFAULT = 50
HISTORY_LIMIT_MAX = 200
TOUCHED_IDS_CAP = 300
"""Most ids listed per page for one revision; ``touched_more`` counts the rest."""


def restore_floor(history: History) -> int | None:
    """The oldest revision a page can be restored to, as far as the log can tell.

    The newest recorded revision whose records are gone: everything after it
    has records, so restoring to it (or later) needs none of the lost ones.
    ``None`` when no recorded revision has lost its records.
    """
    floor: int | None = None
    for revision, records in history.recorded_log():
        if records is None:
            floor = revision.rev
    return floor


def history_page(
    history: History,
    current: int,
    *,
    page_id: str | None = None,
    limit: int = HISTORY_LIMIT_DEFAULT,
    before: int | None = None,
    revertible: Callable[[int], bool] | None = None,
) -> dict[str, Any]:
    """The recorded revisions, newest first, as ``GET /api/history`` answers.

    ``page_id`` keeps the revisions that touched that page; ``before`` the ones
    older than that revision (the ``next_before`` of the last answer), at most
    ``limit`` of them. A stroke drawn live is one entry, its ``end_stroke``.
    Per entry: ``rev kind author note time ops touched pages records revertible
    restorable reverts reverted_by rolled_back``. ``time`` is epoch seconds, or
    ``null`` for a revision this run did not make (the time is not saved).
    ``records`` says its before and after states are kept; ``revertible`` that
    ``POST /api/revert`` of it would not be refused now (``revertible(rev)``,
    the Document's own answer: records kept, something to undo, not rolled
    back already, nothing in the way; an agent may still need
    ``allow_foreign``); ``restorable`` that restoring a page to it is not ruled
    out by lost records (the restore itself checks the revisions that touched
    the page).
    """
    limit = max(1, min(limit, HISTORY_LIMIT_MAX))
    log = history.recorded_log()
    floor = restore_floor(history)
    undone = history.undone()
    rolled_by: dict[int, int] = {}
    for revision, _ in log:
        if revision.reverts is not None:
            rolled_by[revision.reverts] = revision.rev
    entries: list[dict[str, Any]] = []
    more = False
    for revision, records in reversed(log):
        if before is not None and revision.rev >= before:
            continue
        if (
            page_id is not None
            and page_id not in revision.touched
            and page_id not in revision.pages
        ):
            continue
        if len(entries) >= limit:
            more = True
            break
        touched: dict[str, list[str]] = {}
        more_ids: dict[str, int] = {}
        for pid, ids in revision.touched.items():
            touched[pid] = list(ids[:TOUCHED_IDS_CAP])
            if len(ids) > TOUCHED_IDS_CAP:
                more_ids[pid] = len(ids) - TOUCHED_IDS_CAP
        for pid, count in revision.touched_more.items():  # ids a save left out
            touched.setdefault(pid, [])
            more_ids[pid] = more_ids.get(pid, 0) + count
        entry: dict[str, Any] = {
            "rev": revision.rev,
            "kind": revision.kind,
            "author": revision.author,
            "note": revision.note,
            "time": history.time_of(revision.rev),
            "ops": revision.ops,
            "touched": touched,
            "pages": list(revision.pages),
            "records": records is not None,
            "revertible": (
                records is not None
                and not records.empty()
                and revision.rev not in undone
                and (revertible is None or revertible(revision.rev))
            ),
            "restorable": floor is None or revision.rev >= floor,
            "reverts": revision.reverts,
            "reverted_by": rolled_by.get(revision.rev),
            "rolled_back": revision.rev in undone,
        }
        if more_ids:
            entry["touched_more"] = more_ids
        entries.append(entry)
    return {
        "revision": current,
        "entries": entries,
        "next_before": entries[-1]["rev"] if more and entries else None,
        "oldest": log[0][0].rev if log else None,
        "restorable_from": floor if floor is not None else (log[0][0].rev if log else None),
    }


class _Order:
    """A draw order the rewind replays on: ids only, each step O(1).

    A linked list keyed by id (``None`` is the bottom). An id taken out leaves
    a note of what it sat on, so one put back "above" an id that has gone in
    the meantime (live ink leaves no record) lands where that one was.
    """

    def __init__(self, order: Iterable[str]) -> None:
        self._next: dict[str | None, str | None] = {None: None}
        self._prev: dict[str, str | None] = {}
        self._was_on: dict[str, str | None] = {}
        last: str | None = None
        for obj_id in order:
            self._next[last] = obj_id
            self._next[obj_id] = None
            self._prev[obj_id] = last
            last = obj_id
        self._top = last

    def __contains__(self, obj_id: object) -> bool:
        return obj_id in self._prev

    def take(self, obj_id: str) -> None:
        """Take ``obj_id`` out (a no-op when it is not in the order)."""
        if obj_id not in self._prev:
            return
        below, above = self._prev.pop(obj_id), self._next.pop(obj_id)
        self._next[below] = above
        if above is None:
            self._top = below
        else:
            self._prev[above] = below
        self._was_on[obj_id] = below

    def put(self, obj_id: str, above: str | None) -> None:
        """Put ``obj_id`` directly above ``above`` (``None``: at the bottom), moving it if there."""
        if obj_id in self._prev:
            below, over = self._prev.pop(obj_id), self._next.pop(obj_id)
            self._next[below] = over
            if over is None:
                self._top = below
            else:
                self._prev[over] = below
        seen: set[str] = set()
        while above is not None and above not in self._prev:
            if above in seen or above not in self._was_on:
                above = self._top  # nothing says where it was: on top
                break
            seen.add(above)
            above = self._was_on[above]
        over = self._next[above]
        self._next[above] = obj_id
        self._next[obj_id] = over
        self._prev[obj_id] = above
        if over is None:
            self._top = obj_id
        else:
            self._prev[over] = obj_id

    def ids(self) -> list[str]:
        out: list[str] = []
        at = self._next[None]
        while at is not None:
            out.append(at)
            at = self._next[at]
        return out


@dataclass(frozen=True, slots=True)
class RestorePlan:
    """What restoring one page to a revision comes to (:func:`restore_plan`).

    ``ops`` are the net inverse ops, one per object some later revision
    changed: ``remove_object`` for what was made since, ``restore_object`` for
    the rest in the state it had (``expected``: what the newest record of it
    left, which the page must still hold), and the background. ``order`` is
    the page's draw order as it was. ``last`` maps each object to the newest
    revision that changed it, for a refusal to name.
    """

    ops: tuple[ObjectInverse, ...]
    order: tuple[str, ...]
    last: Mapping[str, int]
    revisions: int


def restore_plan(history: History, rev: int, page: Page, *, current: int) -> RestorePlan:
    """What undoing every recorded revision after ``rev`` does to ``page``.

    :class:`RevertError` when ``rev`` is not a recorded revision of the log
    (``unknown``: live ink and revisions past the log are not restore points),
    or when a revision that changed the page has lost its records
    (``no_records``, naming it and the oldest revision the page can still be
    restored to). The pages themselves are never part of it: a restore does
    not add, rename, move or delete pages (spec item 17); a rollback of the
    revision does.
    """
    page_id = page.page_id
    if history.revision(rev) is None:
        raise RevertError(
            f"revision {rev} is not a restore point: only revisions in the log are "
            "(live ink is one entry, the revision that ended the stroke)",
            reason="unknown",
            rev=rev,
            revision=current,
        )
    # Newest first: the first record met of an object is its newest, the last its oldest.
    oldest: dict[str, ObjectRecord] = {}
    newest: dict[str, ObjectRecord] = {}
    last: dict[str, int] = {}
    order: _Order | None = None
    background: tuple[str, str] | None = None
    count = 0
    for revision, records in reversed(history.recorded_log()):
        if revision.rev <= rev:
            break
        if records is None:
            if page_id in revision.touched or page_id in revision.pages:
                raise RevertError(
                    f"cannot restore page {page_id!r} to revision {rev}: revision "
                    f"{revision.rev}, which changed it, has no records any more (a board "
                    f"keeps those of its newest {history.records_limit} recorded revisions, "
                    f"and at most {history.records_memory_bytes} bytes of them); "
                    f"the oldest revision this page can be restored to is {revision.rev}",
                    reason="no_records",
                    rev=revision.rev,
                    revision=current,
                )
            continue
        colours = records.backgrounds.get(page_id)
        if colours is not None:
            background = (colours[0], colours[1] if background is None else background[1])
        entries = records.objects.get(page_id)
        if not entries:
            continue
        count += 1
        back: list[tuple[int, str, ObjectRecord]] = []
        for obj_id, record in entries.items():
            if obj_id not in newest:
                newest[obj_id] = record
                last[obj_id] = revision.rev
            before = record.before
            if before is None:
                if record.after is not None:  # it made the object: out of the order
                    if order is None:
                        order = _Order(page.z_order)
                    order.take(obj_id)
            elif (
                record.moved
                or record.after is None
                or (order is not None and obj_id not in order)
            ):
                back.append((before.z, obj_id, record))
        oldest.update(entries)
        if back:
            if order is None:
                order = _Order(page.z_order)
            # Bottom of the stack first, so each finds the one it sat on.
            back.sort(key=lambda item: item[0])
            for _, obj_id, record in back:
                order.put(obj_id, record.above)
    ops: list[ObjectInverse] = []
    for obj_id, record in oldest.items():
        target, expected = record.before, newest[obj_id].after
        if target is not None:
            ops.append(RestoreObject(page_id, target, record.above, expected=expected))
        elif expected is not None:
            ops.append(RemoveObject(page_id, obj_id, expected))
    if background is not None and background[0] != background[1]:
        ops.append(RestoreBackground(page_id, background[0], background[1]))
    return RestorePlan(
        ops=tuple(ops),
        order=tuple(order.ids() if order is not None else page.z_order),
        last=last,
        revisions=count,
    )
