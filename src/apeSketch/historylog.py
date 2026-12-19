"""The revision log as a reader sees it, and what restoring a page needs (ADR 0016 A2, item 16).

:func:`history_page` lists the recorded revisions newest first (``GET
/api/history``): who, the note, when, what each touched and whether it can
still be rolled back or restored to. :func:`restore_steps` plans a restore:
the inverse ops of every recorded revision after the one the page is wanted
as, newest first. ``Document.history_page`` and ``Document.restore_batch``
run them under the Document's lock; nothing here changes anything.

**Restoring is rewinding.** Making a page look as it did right after revision
``rev`` is undoing, newest first, every recorded revision after ``rev`` that
changed that page. Each one's records say what it found and left, so each
undo meets the state its revision left once the newer ones are undone (a
rollback among them included: it is a revision like any other). That is why a
restore needs no conflict rules of its own, and why it is one revision: the
inverse ops of all of them run as a batch.

**Scope is one page.** The records name objects and backgrounds per page; they
do not say that a page was added, removed or reordered. A restore of "the
whole board" could therefore not keep its promise, and a person looking at a
board means the page in front of them. The log is of the whole board (a batch
may touch several pages), but a restore rewinds one page and leaves the others.
"""

from __future__ import annotations

from typing import Any

from apeSketch.errors import RevertError
from apeSketch.history import History, Revision, RevisionRecords
from apeSketch.revert import OBJECT_INVERSES, ObjectInverse, inverse_ops

HISTORY_LIMIT_DEFAULT = 50
HISTORY_LIMIT_MAX = 200
TOUCHED_IDS_CAP = 300
"""Most ids listed per page for one revision; ``touched_more`` counts the rest."""


def _revertible(records: RevisionRecords | None) -> bool:
    return records is not None and bool(records.objects or records.backgrounds)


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
) -> dict[str, Any]:
    """The recorded revisions, newest first, as ``GET /api/history`` answers.

    ``page_id`` keeps the revisions that touched that page; ``before`` the ones
    older than that revision (the ``next_before`` of the last answer), at most
    ``limit`` of them. A stroke drawn live is one entry, its ``end_stroke``.
    Per entry: ``rev kind author note time ops touched pages records revertible
    restorable reverts reverted_by rolled_back``. ``time`` is epoch seconds, or
    ``null`` for a revision this run did not make (the time is not saved).
    ``records`` says its before and after states are kept; ``revertible`` that
    ``POST /api/revert`` may be tried (records kept, not already rolled back);
    ``restorable`` that restoring a page to it is not ruled out by lost records
    (the restore itself checks the revisions that touched the page).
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
            "revertible": _revertible(records) and revision.rev not in undone,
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


def restore_steps(
    history: History, rev: int, page_id: str, *, current: int
) -> list[tuple[Revision, tuple[ObjectInverse, ...]]]:
    """What undoing every recorded revision after ``rev`` does to ``page_id``, newest first.

    One ``(revision, inverse ops of that revision on the page)`` per recorded
    revision after ``rev`` that changed the page. :class:`RevertError` when
    ``rev`` is not a recorded revision of the log (``unknown``: live ink and
    revisions past the log are not restore points), or when a revision that
    changed the page has lost its records (``no_records``, naming it and the
    oldest revision the page can still be restored to).
    """
    if history.revision(rev) is None:
        raise RevertError(
            f"revision {rev} is not a restore point: only revisions in the log are "
            "(live ink is one entry, the revision that ended the stroke)",
            reason="unknown",
            rev=rev,
            revision=current,
        )
    log = [
        (revision, records) for revision, records in history.recorded_log() if revision.rev > rev
    ]
    steps: list[tuple[Revision, tuple[ObjectInverse, ...]]] = []
    for revision, records in reversed(log):
        names_page = page_id in revision.touched or page_id in revision.pages
        if records is None:
            if names_page:
                raise RevertError(
                    f"cannot restore page {page_id!r} to revision {rev}: revision "
                    f"{revision.rev}, which changed it, has no records any more (a board "
                    f"keeps those of its newest {history.records_limit} recorded revisions); "
                    f"the oldest revision this page can be restored to is {revision.rev}",
                    reason="no_records",
                    rev=revision.rev,
                    revision=current,
                )
            continue
        # What is on the page, not the page itself: a restore never adds, renames,
        # moves or deletes pages (spec item 17); a rollback of the revision does.
        ops = tuple(
            op
            for op in inverse_ops(revision, records)
            if op.page_id == page_id and isinstance(op, OBJECT_INVERSES)
        )
        if ops:
            steps.append((revision, ops))
    return steps
