"""Ink Document. Mutate only through Ops.

A saved v1 file is the page state plus a compact revision log (the newest
``history_save_limit`` journal records, ADR 0016 §7), not the ops: loading
restores pages and the journal. A v1 file of the 0.1/0.2 era that still
carries ``ops`` loads (the ops are ignored) and its next save drops them. v0
JSON is replayed (or its pages read) and restacked into one z-order.

It also carries ``records``: the recorded revisions (every one but live ink)
with, for the newest of them, each object as the revision found it and left
it (ADR 0016 A2; the bounds are in ``apeSketch.history``). ``revert_batch``
reads them to roll one revision back as a new revision, so a rollback still
works after the host restarts. A file without ``records`` loads with none.

Each op kind ``<kind>`` is handled by a ``_<kind>`` method on Document;
``_dispatch`` finds it by that naming convention. Adding an op means
one op class (in ``apeSketch.ops``) plus one handler method here, or an
``apply(page)`` method on the op class itself, which ``_dispatch`` calls when
Document has no ``_<kind>`` (the way for a new object kind's ops, so its lane
does not edit this file; ``AProjects/guides/adding-an-object-kind.md``).

``apply`` commits one op as one revision. ``apply_batch`` commits several
ops as one revision, all or none (ADR 0016 §3, §9). A handler reaches its
page only through ``_ensure_page``: inside a batch that is a private copy
of the page, swapped in when every op has succeeded.

Math is never compiled under the lock: both render the math their ops carry
first (``prepare_math``, ``mathrender.prepare``) and take the lock after, so
a slow equation holds up its own writer only.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any, cast

from apeSketch import limits, mathrender, structure
from apeSketch.errors import BatchError, DocumentError, RevertError, StaleError
from apeSketch.history import (
    RECORD_LOG_LIMIT,
    RECORDS_SAVE_BYTES,
    Changes,
    History,
    ObjectRecord,
    PageHeader,
    PageRecord,
    RecordedLog,
    Revision,
    RevisionRecords,
    load_records,
    make_revision,
    record_copy,
    save_records,
)
from apeSketch.historylog import history_page, restore_plan
from apeSketch.kinds import question as question_kind
from apeSketch.ops import (
    SCHEMA_ID,
    SCHEMA_V0,
    UNITS,
    AddImage,
    AddStroke,
    AddText,
    AppendPoints,
    BeginStroke,
    ClearPage,
    EndStroke,
    EraseImage,
    EraseStroke,
    EraseText,
    MoveStrokes,
    Op,
    ReplaceStrokePoints,
    SetBackground,
    SetImageLock,
    SetStrokeStyle,
    SetTextContent,
    SetTextLock,
    SetTextStyle,
    TransformImage,
    TransformText,
    op_from_dict,
    op_to_dict,
)
from apeSketch.ops._base import (
    PART_SEP,
    REGISTRY,
    Footprint,
    OpIds,
    actor_tag,
    batch_strings,
    bound_to,
    edited_ids,
    erased_ids,
    is_agent,
    op_ids,
    part_id,
    part_tag,
    require_new_id,
    resolve_batch,
)
from apeSketch.ops.page import (
    MAX_PAGES,
    PAGE_OPS,
    AddPage,
    DeletePage,
    MovePage,
    RenamePage,
)
from apeSketch.ops.question import AddQuestion, SetAnswerOf
from apeSketch.questions import question_events
from apeSketch.revert import (
    OBJECT_INVERSES,
    PAGE_INVERSES,
    InverseOp,
    ObjectInverse,
    RemoveObject,
    RemovePage,
    RestoreBackground,
    RestoreObject,
    RestorePage,
    RestorePageHeader,
    RestoreParts,
    inverse_ops,
    page_conflicts,
    page_index,
    reference_conflicts,
    rollback_patch,
    same_state,
    state_conflicts,
    wire_ops,
)
from apeSketch.substrate import canonical_json, write_text_atomic
from apeSketch.types import (
    ImageObject,
    InkPoint,
    Page,
    PageObject,
    Stroke,
    StrokeStyle,
    TextObject,
    flatten_blocks,
    parse_blocks,
)


def _history_records(raw: object) -> list[Revision]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise DocumentError("history must be a list")
    records: list[Revision] = []
    for item in cast("list[object]", raw):
        fields = _str_keyed(item)
        if fields is None:
            raise DocumentError("history entries must be objects")
        try:
            records.append(Revision.from_dict(fields))
        except (KeyError, TypeError, ValueError) as exc:
            raise DocumentError(f"invalid history entry: {exc}") from exc
    return records


def _page_of(op: object) -> str:
    page_id = getattr(op, "page_id", None)
    return page_id if isinstance(page_id, str) else ""


def _merged(first: OpIds, second: OpIds) -> OpIds:
    """``first`` with the targets and dependents of ``second`` it lacks (another page state)."""
    extra = tuple(oid for oid in second.targets if oid not in first.targets)
    more = tuple(oid for oid in second.dependents if oid not in first.dependents)
    if not extra and not more:
        return first
    return replace(
        first,
        targets=(*first.targets, *extra),
        dependents=(*first.dependents, *more),
    )


def _in_page_order(pages: dict[str, Page], raw: object) -> dict[str, Page]:
    """``pages`` in the saved ``page_order``: the pages it names first, then the rest as read.

    Lenient, so a board always opens: an id that names no page, or names one
    twice, is skipped, and a missing or malformed list keeps the order read.
    """
    if not isinstance(raw, list):
        return pages
    named = [pid for pid in cast("list[object]", raw) if isinstance(pid, str) and pid in pages]
    order = list(dict.fromkeys([*named, *pages]))
    return {pid: pages[pid] for pid in order}


def _str_keyed(value: object) -> dict[str, Any] | None:
    """A JSON object with its keys as strings; ``None`` when ``value`` is not one."""
    if not isinstance(value, dict):
        return None
    return {str(k): v for k, v in cast("dict[object, Any]", value).items()}


_State = tuple[PageObject | None, str | None]
"""An object as a record keeps it (a private copy, ``None`` when not on the page) and the
id it sits directly above (``None`` at the bottom)."""

_FEW = 8
"""Up to this many objects are found in ``z_order`` one by one; more share one index."""


def _states(page: Page | None, ids: Collection[str]) -> dict[str, _State]:
    """Each of ``ids`` as ``page`` holds it now, for a revision's records."""
    if page is None:
        return {obj_id: (None, None) for obj_id in ids}
    order = page.z_order
    where = {oid: n for n, oid in enumerate(order)} if len(ids) > _FEW else None
    out: dict[str, _State] = {}
    for obj_id in ids:
        obj = page.get(obj_id)
        if obj is None:
            out[obj_id] = (None, None)
            continue
        at = where[obj_id] if where is not None else order.index(obj_id)
        out[obj_id] = (record_copy(obj), order[at - 1] if at > 0 else None)
    return out


def _moved(before: Sequence[str], after: Sequence[str], ids: Collection[str]) -> set[str]:
    """Which of ``ids`` changed place among the objects on the page before and after.

    Read on the two orders cut down to the ids in both: an object moved when
    its neighbour below or above there is another one.
    """
    in_after, in_before = set(after), set(before)
    was = [oid for oid in before if oid in in_after]
    now = [oid for oid in after if oid in in_before]
    if was == now:
        return set()

    def neighbours(order: list[str]) -> dict[str, tuple[str | None, str | None]]:
        below = [None, *order[:-1]]
        above = [*order[1:], None]
        return {oid: (below[n], above[n]) for n, oid in enumerate(order)}

    old, new = neighbours(was), neighbours(now)
    return {oid for oid in ids if oid in old and old[oid] != new[oid]}


@dataclass(slots=True)
class _Before:
    """One page as a revision is about to change it: what its records start from."""

    page_id: str
    states: dict[str, _State]
    order: Sequence[str]
    shuffles: int
    background: str | None
    ended: Collection[str] = ()
    """Strokes the revision ends: one still open is recorded as made by it (live ink)."""

    def records(self, after: Page | None) -> tuple[dict[str, ObjectRecord], tuple[str, str] | None]:
        """The page's records now the revision ran: every watched object that changed."""
        moved: set[str] = set()
        if after is not None and after.shuffles != self.shuffles:
            moved = _moved(self.order, after.z_order, self.states)
        out: dict[str, ObjectRecord] = {}
        for obj_id, (was, above) in self.states.items():
            now = after.get(obj_id) if after is not None else None
            if was is not None and obj_id in self.ended and getattr(was, "open", False):
                was, above = None, None
            if now is None:
                if was is not None:
                    out[obj_id] = ObjectRecord(before=was, after=None, above=above)
                continue
            if was is None:
                out[obj_id] = ObjectRecord(before=None, after=record_copy(now))
            elif obj_id in moved or not same_state(now, was):
                out[obj_id] = ObjectRecord(
                    before=was, after=record_copy(now), above=above, moved=obj_id in moved
                )
        background: tuple[str, str] | None = None
        if after is not None and self.background is not None:
            if after.background != self.background:
                background = (self.background, after.background)
        return out, background


def _before(
    page_id: str, page: Page | None, ids: Collection[str], ended: Collection[str] = ()
) -> _Before:
    return _Before(
        page_id=page_id,
        states=_states(page, ids),
        order=list(page.z_order) if page is not None else (),
        shuffles=page.shuffles if page is not None else 0,
        background=page.background if page is not None else None,
        ended=ended,
    )


def _revision_records(
    found: Iterable[tuple[_Before, Page | None]],
    pages: Mapping[str, PageRecord] | None = None,
) -> RevisionRecords:
    objects: dict[str, Mapping[str, ObjectRecord]] = {}
    backgrounds: dict[str, tuple[str, str]] = {}
    for before, after in found:
        records, background = before.records(after)
        if records:
            objects[before.page_id] = MappingProxyType(records)
        if background is not None:
            backgrounds[before.page_id] = background
    return RevisionRecords(
        objects=MappingProxyType(objects),
        backgrounds=MappingProxyType(backgrounds),
        pages=MappingProxyType(dict(pages or {})),
    )


def _headers(pages: Mapping[str, Page], ids: Iterable[str]) -> dict[str, PageHeader]:
    """The header of each of ``ids`` that ``pages`` holds: what a page record starts from."""
    return {pid: PageHeader.of(pages[pid]) for pid in ids if pid in pages}


def _page_records(
    ids: Iterable[str],
    before_order: Sequence[str],
    before: Mapping[str, PageHeader],
    after_order: Sequence[str],
    after: Mapping[str, Page],
) -> dict[str, PageRecord]:
    """The record of each page of ``ids`` a revision added, renamed, moved or deleted."""
    wanted = list(dict.fromkeys(ids))
    moved = _moved(before_order, after_order, wanted)
    out: dict[str, PageRecord] = {}
    for pid in wanted:
        was = before.get(pid)
        page = after.get(pid) if pid in after_order else None
        now = PageHeader.of(page) if page is not None else None
        if was is None and now is None:
            continue
        if was is not None and now is not None and was == now and pid not in moved:
            continue
        at = list(before_order).index(pid) if pid in before_order else 0
        out[pid] = PageRecord(
            before=was,
            after=now,
            after_page=before_order[at - 1] if at > 0 else None,
            index=at,
            moved=pid in moved,
        )
    return out


def _watched(op: object, ids: OpIds, page: Page | None) -> list[str]:
    """The objects whose state a revision of ``op`` may change: what its records watch.

    Everything its footprint names (a part id stands for the object it is a
    part of), and the frames holding what it erases, which let it go. Ids
    that are no object (a group) are watched and found on no page.
    """
    names: dict[str, None] = {}
    for name in (*ids.touched(), *ids.within):
        names[name.split(PART_SEP, 1)[0] if PART_SEP in name else name] = None
    footprint = getattr(type(op), "footprint", None)
    erases = isinstance(footprint, Footprint) and footprint.erases
    if page is not None and (erases or callable(getattr(op, "erased", None))):
        try:
            erased = erased_ids(op, page)
        except DocumentError:
            erased = ()  # the op refuses when it runs
        names.update(dict.fromkeys(structure.holders_of(page, erased)))
    return list(names)


NOTE_MAX = 200
"""Longest batch note, in characters. A note is one line."""

_DEFAULT_MOVES_KEPT = 1000
"""Revisions that moved the default page a Document remembers (``Document._default_moves``)."""

HISTORY_SAVE_LIMIT = 2000
"""Journal records a save keeps (the newest). ``APESKETCH_HISTORY_LIMIT`` overrides it."""


HISTORY_SAVE_BYTES = 2_000_000
"""Most bytes of touched ids a save writes in its journal (``history``), each id counted
as its length plus the quotes and comma. The newest records are written; the first one
that does not fit ends the saved journal, as ``history_save_limit`` does by count (a
shorter journal only means an older base revision is stale after a reload)."""

DELETED_PAGES_KEPT = 4
"""Deleted pages a Document remembers, in memory, so a person's undo of ``delete_page``
may bring an agent's objects back under their author (``Document.may_restore``)."""

REVERTIBLE_CHECK_RECORDS = 5_000
"""Object records ``history_page`` compares with the board to say which of the revisions
it lists can be rolled back now (about 10 microseconds each, under the lock). Past it the
journal's answer stands for the rest of that page of the log (records kept, not rolled
back, no later revision changed what it touched): right but for a change no revision
recorded, which the rollback itself still refuses."""


def default_history_save_limit() -> int:
    raw = os.environ.get("APESKETCH_HISTORY_LIMIT", "").strip()
    try:
        value = int(raw)
    except ValueError:
        return HISTORY_SAVE_LIMIT
    return max(0, value)


def _within_bytes(journal: Sequence[Revision], limit: int | None = None) -> Sequence[Revision]:
    """The newest run of ``journal`` whose touched ids fit in ``limit`` bytes."""
    if limit is None:
        limit = HISTORY_SAVE_BYTES
    spent = 0
    for back, record in enumerate(reversed(journal)):
        for ids in record.touched.values():
            spent += sum(len(obj_id) + 3 for obj_id in ids)
        if spent > limit:
            return journal[len(journal) - back :]
    return journal


@dataclass(frozen=True, slots=True)
class DocumentSnapshot:
    """A private copy of a Document's state; reading it needs no lock."""

    revision: int
    active_page_id: str
    pages: Mapping[str, Page]
    history: tuple[Revision, ...]
    records: RecordedLog = ()
    records_save_bytes: int = RECORDS_SAVE_BYTES

    def to_dict(self, *, history: bool = True, records: bool = True) -> dict[str, Any]:
        """The saved form. ``history`` keeps the journal; ``records`` (with it) the recorded
        revisions and their before and after states, which hold what was erased from the
        board: an export leaves them out unless asked (``GET /api/export/json?history=1``).
        """
        data: dict[str, Any] = {
            "schema": SCHEMA_ID,
            "units": UNITS,
            "revision": self.revision,
            "active_page_id": self.active_page_id,
            "pages": {pid: page.to_dict() for pid, page in self.pages.items()},
        }
        if len(self.pages) > 1:
            # JSON objects keep no order (a save sorts its keys): the page order is a list.
            # Absent with one page, so a one-page board re-saves as it was.
            data["page_order"] = list(self.pages)
        if history:
            data["history"] = [record.to_dict() for record in _within_bytes(self.history)]
            if self.records and records:
                # Absent when empty: a board no recorded revision touched re-saves as it was.
                data["records"] = save_records(
                    self.records, self.pages, max_bytes=self.records_save_bytes
                )
        return data


@dataclass(frozen=True, slots=True)
class BatchResult:
    """What ``Document.apply_batch`` committed.

    ``ops`` are the ops as applied: host-assigned ids filled in, ``$<index>``
    references resolved, the batch author stamped on new objects. ``ids`` maps
    the index of each op that asked for an id (``""``) to the id it got.
    ``rebased`` says the batch named a base revision older than the one it
    landed on.
    """

    revision: Revision
    ops: tuple[Op, ...]
    ids: Mapping[int, str]
    rebased: bool

    @property
    def rev(self) -> int:
        return self.revision.rev


@dataclass(frozen=True, slots=True)
class RevertResult:
    """What ``Document.revert_batch`` committed: the new revision and the inverse ops it ran.

    ``wire`` is the same change as registered ops, proved equal on a copy of the
    pages, for a client that only knows the wire vocabulary (a board); ``None``
    when the rollback has no such form (``revert.wire_ops``): send ``patch``.
    ``patch`` is what the rollback made of each page it changed
    (``revert.rollback_patch``), for a board to apply in place; never a snapshot.
    ``structure`` is set when the rollback added, renamed, moved or took away
    pages (spec item 17): every page's header (``page_id``, ``name``, ``width``,
    ``height``, ``background``) in the new order, which a board applies first.
    """

    revision: Revision
    reverted: int
    ops: tuple[InverseOp, ...]
    wire: tuple[Op, ...] | None = None
    patch: tuple[dict[str, Any], ...] = ()
    structure: tuple[dict[str, Any], ...] = ()

    @property
    def rev(self) -> int:
        return self.revision.rev


def _as_erased(
    made: Mapping[str, object], before: Mapping[str, object], *, loose: bool = False
) -> bool:
    """Whether an object re-created is the one erased: every saved field but ``z``.

    ``loose`` reads a frame's ``children`` as a set: an undo puts them back in
    draw order, not in the order they once joined.
    """

    def norm(data: Mapping[str, object]) -> dict[str, object]:
        out = {key: value for key, value in data.items() if key != "z"}
        children = out.get("children")
        if loose and isinstance(children, list):
            out["children"] = sorted(cast("list[str]", children))
        return out

    return norm(made) == norm(before)


def _rewind(page: Page, ops: Sequence[ObjectInverse], order: Sequence[str]) -> None:
    """Make ``page`` what a restore's net ops say, in the draw order ``order``.

    What was made since goes, every other object the ops name is put back in
    the state it had, and the page takes ``order``. Each ``z`` is the one the
    object had then when those still rise along ``order`` (so a page restored
    saves as it was saved then); otherwise they are numbered again.
    ``DocumentError`` when ``order`` is not the page's objects: the records do
    not describe this page.
    """
    then: dict[str, int] = {}
    gone = {op.object_id for op in ops if isinstance(op, RemoveObject)}
    if len(gone) > _FEW:
        page.retain([obj_id for obj_id in page.z_order if obj_id not in gone])
    else:
        for obj_id in gone:
            page.remove(obj_id, force=True)
    back: list[PageObject] = []
    for op in ops:
        if isinstance(op, RestoreBackground):
            page.background = op.color
        elif isinstance(op, RestoreObject):
            obj = record_copy(op.state)
            then[obj.id] = obj.z
            if page.get(obj.id) is None:
                back.append(obj)  # on top for now; the order comes after
            else:
                page.swap(obj)
    page.place_all(back)
    zs: list[int] = []
    for obj_id in order:
        obj = page.get(obj_id)
        if obj is None:
            raise DocumentError(f"the records name {obj_id!r}, which is not on the page")
        zs.append(then.get(obj_id, obj.z))
    page.restack(list(order))
    if all(low < high for low, high in zip(zs, zs[1:], strict=False)):
        for obj_id, z in zip(order, zs, strict=True):
            obj = page.get(obj_id)
            if obj is not None:
                obj.z = z


def _page_header(page_id: str, page: Page) -> dict[str, Any]:
    """A page's place-free header, as a rollback's ``structure`` lists it."""
    return {
        "page_id": page_id,
        "name": page.name,
        "width": page.width,
        "height": page.height,
        "background": page.background,
    }


def _changed_objects(live: Page, restored: Page) -> dict[str, str]:
    """``{id: author}`` of every object whose state differs between two copies of a page.

    The author is the one the object has on ``live``, else the restored one's:
    whose work a restore changes (``z`` aside, as a rollback judges it).
    """
    out: dict[str, str] = {}
    for obj in live.objects():
        other = restored.get(obj.id)
        if other is None or not same_state(obj, other):
            out[obj.id] = obj.author
    for obj in restored.objects():
        if obj.id not in out and live.get(obj.id) is None:
            out[obj.id] = obj.author
    return out


class Document:
    """In-memory ink scratchpad. Ops are the only writer."""

    def __init__(
        self,
        *,
        page_width: float = 1280.0,
        page_height: float = 800.0,
        history_save_limit: int | None = None,
    ) -> None:
        # Journal records a save keeps; 0 saves none (a later reload then answers stale).
        self._history_save_limit = (
            default_history_save_limit() if history_save_limit is None else history_save_limit
        )
        # Recorded revisions that keep their records, and the bytes of them a save writes.
        self._records_save_bytes = RECORDS_SAVE_BYTES
        self._pages: dict[str, Page] = {
            "p0": Page(page_id="p0", width=page_width, height=page_height),
        }
        self._active_page_id: str = "p0"
        self._revision: int = 0
        # Guards a whole revision: writers commit under it, to_dict reads under it.
        self._lock = threading.RLock()
        self._history = History()
        # Pages a batch in progress works on (copies); None outside a batch.
        self._staged: dict[str, Page] | None = None
        # The page order as a batch in progress left it, once it added, moved or
        # deleted a page; None otherwise. ``_pages`` keeps its pages in order.
        self._staged_order: list[str] | None = None
        # Last number handed out per actor tag for host-assigned ids.
        self._id_counters: dict[str, int] = {}
        # The default page as a batch in progress left it, once a page op of it
        # moved the default (None: unchanged). Read only while a batch runs.
        self._staged_active: str | None = None
        # Revisions that moved the default page (deleting it): rev -> (from, to),
        # so rolling one back makes the page default again (in memory only).
        self._default_moves: dict[int, tuple[str, str]] = {}
        # The last pages deleted, as they were (memory only): ``may_restore``.
        self._deleted_pages: dict[str, Page] = {}
        # The last message ``may_restore`` judged as a whole, and the objects it may restore.
        self._restore_check: tuple[object, frozenset[tuple[str, str]]] | None = None

    @property
    def revision(self) -> int:
        return self._revision

    @property
    def history_save_limit(self) -> int:
        return self._history_save_limit

    @history_save_limit.setter
    def history_save_limit(self, value: int) -> None:
        self._history_save_limit = max(0, value)

    @property
    def records_limit(self) -> int:
        """Recorded revisions that keep their before and after records (the newest)."""
        return self._history.records_limit

    @records_limit.setter
    def records_limit(self, value: int) -> None:
        with self._lock:
            self._history.records_limit = value

    @property
    def records_memory_bytes(self) -> int:
        """Most estimated bytes of records kept in memory (``history.RECORDS_MEMORY_BYTES``)."""
        return self._history.records_memory_bytes

    @records_memory_bytes.setter
    def records_memory_bytes(self, value: int) -> None:
        with self._lock:
            self._history.records_memory_bytes = value

    @property
    def records_save_bytes(self) -> int:
        """Most bytes of records a save writes (``history.RECORDS_SAVE_BYTES``)."""
        return self._records_save_bytes

    @records_save_bytes.setter
    def records_save_bytes(self, value: int) -> None:
        self._records_save_bytes = max(0, value)

    @property
    def active_page_id(self) -> str:
        return self._active_page_id

    def page(self, page_id: str | None = None) -> Page:
        pid = page_id or self._active_page_id
        try:
            return self._pages[pid]
        except KeyError as exc:
            raise DocumentError(f"unknown page {pid!r}") from exc

    def pages(self) -> list[Page]:
        """Every page, in the board's page order (``add_page``, ``move_page``)."""
        return list(self._pages.values())

    def page_ids(self) -> tuple[str, ...]:
        """The page ids, in the board's page order."""
        with self._lock:
            return tuple(self._pages)

    def page_index(self) -> tuple[dict[str, Any], ...]:
        """Each page in order: ``{page_id, name, objects}`` (how many objects it holds)."""
        with self._lock:
            return tuple(
                {"page_id": pid, "name": page.name, "objects": len(page.z_order)}
                for pid, page in self._pages.items()
            )

    def strokes(self, page_id: str | None = None) -> list[Stroke]:
        page = self.page(page_id)
        return [page.strokes[sid] for sid in page.stroke_order if sid in page.strokes]

    def prepare_math(self, ops: Iterable[object]) -> mathrender.Pins:
        """Render the math ``ops`` (ops or wire dicts) carry, now: call before taking the lock.

        The answers stay pinned to this thread until the returned
        ``mathrender.Pins`` is released (``with``), so applying the ops under
        the lock reads them back without compiling. Refuses
        (``mathrender.MathSourceError``) an op or batch carrying more math
        than ``mathrender.MAX_OP_MATH_SOURCES`` / ``MAX_OP_MATH_CHARS``.
        """
        requests = [
            request
            for op in ops
            for request in mathrender.op_requests(op, self._peek_equation, REGISTRY)
        ]
        return mathrender.prepare(requests)

    def _peek_equation(self, page_id: str, equation_id: str) -> object:
        """The object ``equation_id`` on ``page_id``, read without the lock (a render guess)."""
        page = self._pages.get(page_id)
        return None if page is None else page.get(equation_id)

    def apply(self, op: Op, *, credit: str = "") -> None:
        """Apply one op as one revision. Never refused as stale."""
        with self.prepare_math((op,)), self._lock, mathrender.locked():
            page = self._peek_page(getattr(op, "page_id", None))
            ids = op_ids(op, page)
            # Live ink records nothing until its stroke ends (ADR 0016 A2).
            before: _Before | None = None
            if not ids.pen:
                before = _before(ids.page_id, page, _watched(op, ids, page))
            elif isinstance(op, EndStroke):
                before = _before(ids.page_id, page, ids.targets, ended=ids.targets)
            # A page op also records the page itself (spec item 17).
            paged = isinstance(op, PAGE_OPS)
            order_before = list(self._pages)
            heads_before = _headers(self._pages, (ids.page_id,)) if paged else {}
            op_author: object = getattr(op, "author", None)
            if isinstance(op_author, str):
                self._refuse_question_rules(op, op_author, ())
            self._dispatch(op)
            self._revision += 1
            author: object = getattr(op, "author", None)
            if author is None and ids.pen and ids.targets:
                # Live ink continues a stroke: the actor is whoever began it.
                stroke = self._pages[ids.page_id].get(ids.targets[0])
                author = stroke.author if stroke is not None else ""
            if not author:
                # An op with no author of its own (an edit, a page op) is
                # credited to whoever sent it: the board's own name.
                author = credit
            records: RevisionRecords | None = None
            if before is not None:
                page_records = None
                if paged:
                    page_records = _page_records(
                        (ids.page_id,), order_before, heads_before, list(self._pages), self._pages
                    )
                records = _revision_records(
                    [(before, self._pages.get(ids.page_id))], page_records
                )
            self._history.record(
                make_revision(
                    self._revision,
                    "op",
                    (ids,),
                    author=author if isinstance(author, str) else "",
                    # An op that left everything as it was touched nothing (pen ops
                    # are not recorded one by one: they always count).
                    changed=ids.pen or records is None or not records.empty(),
                ),
                records,
            )

    def apply_dict(self, data: dict[str, Any]) -> None:
        self.apply(op_from_dict(data))

    def may_restore(self, data: Mapping[str, Any], batch: Sequence[object] | None = None) -> bool:
        """Whether ``data`` only brings back an object this document erased, as it was authored.

        A person's undo re-creates what they erased with its original author,
        which may be an agent; the host refuses a person who names an agent
        author except here: a creating op whose id is not on its page now and
        that, applied to a scratch copy of the page, makes exactly the object
        that page erased (same kind, content, geometry and author; ``z`` aside).
        So the exception restores an agent's work; it never puts new words
        under an agent's name. The record goes once the id is back.

        ``batch`` is the whole message ``data`` came in, when it is one of
        several ops. An undo often needs the others: the object comes back
        first and its group, its frame, its bound ends and its lock after it,
        and an object of a deleted page needs the ``add_page`` before it. So
        when ``data`` alone does not make the erased object, the message is
        applied as a whole to a scratch copy of the board, and ``data`` passes
        when the object *as the message leaves it* is the erased one (a
        frame's children in any order). The message is judged once, whatever
        number of its ops ask.
        """
        if self._restores_alone(data):
            return True
        if batch is None or len(batch) < 2:
            return False
        key = self._restore_key(data)
        if key is None:
            return False
        check = self._restore_check
        if check is None or check[0] is not batch:
            check = (batch, self._restorable(batch))
            self._restore_check = check
        return key in check[1]

    @staticmethod
    def _restore_key(data: Mapping[str, Any]) -> tuple[str, str] | None:
        """``(page id, object id)`` of the object a creating op with an author makes."""
        name: object = data.get("op")
        cls = REGISTRY.get(name) if isinstance(name, str) else None
        field_name = cls.footprint.creates if cls is not None else None
        if field_name is None:
            return None
        obj_id: object = data.get(field_name)
        page_id: object = data.get("page_id")
        if not isinstance(obj_id, str) or not obj_id or not isinstance(data.get("author"), str):
            return None
        return (page_id if isinstance(page_id, str) and page_id else "p0", obj_id)

    def _restores_alone(self, data: Mapping[str, Any]) -> bool:
        """``may_restore`` for one op by itself, on the page as it is."""
        key = self._restore_key(data)
        if key is None:
            return False
        pid, obj_id = key
        author: object = data.get("author")
        with self._lock:
            page = self._pages.get(pid)
            if page is None or page.get(obj_id) is not None:
                return False
            before = page.erased.get(obj_id)
            if before is None or before.get("author") != author:
                return False
            scratch = Document()
            scratch._pages = {pid: page.copy()}
            scratch._active_page_id = pid
        try:
            scratch.apply_dict(dict(data))
        except Exception:  # noqa: BLE001 - any refusal means "not a restore"
            return False
        made = scratch._pages[pid].get(obj_id)
        return made is not None and _as_erased(made.to_dict(), before)

    def _restorable(self, batch: Sequence[object]) -> frozenset[tuple[str, str]]:
        """The ``(page id, object id)`` that ``batch``, applied whole, brings back as erased.

        Every object an op of ``batch`` re-creates that this document erased
        (from a page, or with a page it deleted) and that the batch leaves
        exactly as it was erased. Empty when the batch does not apply.
        """
        ops = [dict(cast("dict[str, Any]", op)) for op in batch if isinstance(op, dict)]
        wanted = {key for key in (self._restore_key(op) for op in ops) if key is not None}
        erased: dict[tuple[str, str], dict[str, object]] = {}
        with self._lock:
            for pid, obj_id in wanted:
                page = self._pages.get(pid)
                if page is not None:
                    if page.get(obj_id) is None and obj_id in page.erased:
                        erased[(pid, obj_id)] = page.erased[obj_id]
                    continue
                gone = self._deleted_pages.get(pid)
                obj = gone.get(obj_id) if gone is not None else None
                if obj is not None:
                    erased[(pid, obj_id)] = obj.to_dict()
            if not erased:
                return frozenset()
            scratch = Document()
            scratch._pages = {pid: page.copy() for pid, page in self._pages.items()}
            scratch._active_page_id = self._active_page_id
            scratch._deleted_pages = dict(self._deleted_pages)
        try:
            scratch.apply_batch(ops)
        except Exception:  # noqa: BLE001 - any refusal means "not a restore"
            return frozenset()
        out: set[tuple[str, str]] = set()
        for (pid, obj_id), before in erased.items():
            page = scratch._pages.get(pid)
            made = page.get(obj_id) if page is not None else None
            if made is not None and _as_erased(made.to_dict(), before, loose=True):
                out.add((pid, obj_id))
        return frozenset(out)

    def apply_batch(
        self,
        ops: Sequence[Op | Mapping[str, Any]],
        *,
        base_revision: int | None = None,
        author: str = "",
        note: str = "",
        allow_foreign: Collection[str] = (),
        credit: str = "",
    ) -> BatchResult:
        """Apply ``ops`` as one revision, all or none.

        Each op is an ``Op`` or its wire dict. Two id forms exist only here:
        a creating op whose id is ``""`` gets ``<actor tag>-<n>`` from the
        host, and a target id ``"$<k>"`` names the object op ``k`` of this
        batch created. ``author`` is stamped on every new object.

        ``base_revision`` is the revision the caller read. When later
        revisions touched nothing the batch reads or writes, the batch is
        rebased and commits; otherwise :class:`StaleError` names the current
        revision and what changed. ``None`` skips the check. Pen ops never
        make a batch stale.

        An ``agent:`` author may edit, move or erase another actor's object
        only when its id is in ``allow_foreign``.

        A refusal is a :class:`BatchError` naming the failing op's index, and
        leaves the Document exactly as it was.

        Atomicity is copy-on-write per page, not an undo journal: the ops run
        on a copy of each page they name (``_ensure_page``), and the copies
        replace the live pages in one step at the end. A reader holding a live
        page never sees half a batch, a failed batch has nothing to undo, and a
        new op needs no inverse. The cost is one page copy per batch
        (``Page.copy``: every object once, the points themselves shared).

        The batch's math is rendered before the lock is taken
        (``prepare_math``); too much of it is a :class:`BatchError` too.
        """
        try:
            pins = self.prepare_math(ops)
        except mathrender.MathSourceError as exc:
            raise BatchError(str(exc)) from exc
        with pins, self._lock, mathrender.locked():
            if self._staged is not None:
                raise DocumentError("a batch is already being applied")
            if isinstance(base_revision, bool) or (
                base_revision is not None and base_revision < 0
            ):
                raise BatchError("base_revision must be a non-negative int")
            note = note.strip()
            if "\n" in note or "\r" in note or len(note) > NOTE_MAX:
                raise BatchError(f"note must be one line of at most {NOTE_MAX} characters")
            if len(ops) == 0:
                raise BatchError("a batch needs at least one op")

            resolved, assigned, counters = self._resolve_batch(ops, author)
            # What each op touches on the pages as they are now, carried
            # objects included (a moved frame's children): staleness and
            # allow_foreign are judged on these, before anything runs...
            footprints = [op_ids(op, self._pages.get(_page_of(op))) for op in resolved]
            if base_revision is not None:
                self._refuse_stale(base_revision, footprints)
            self._refuse_foreign(footprints, author, allow_foreign)

            staged: dict[str, Page] = {}
            self._staged = staged
            self._staged_order = None
            self._staged_active = None
            staged_order: list[str] | None = None
            recorded: list[OpIds] = []
            made: set[tuple[str, str]] = set()
            # Pages the batch's page ops name: their own records (spec item 17).
            paged: dict[str, None] = {}
            # What the batch's records watch, per page; live ink only where a stroke ends.
            watched: dict[str, dict[str, None]] = {}
            ended: dict[str, set[str]] = {}
            inked = True
            # Strokes the batch drew live and has not ended yet: (page, id) -> op index.
            begun: dict[tuple[str, str], int] = {}
            try:
                for index, op in enumerate(resolved):
                    # ...and again on the page as the batch left it for this op:
                    # an earlier op may have changed what it carries (joined a
                    # group, filled a frame), and that must not slip past either.
                    now = op_ids(op, self._peek_page(_page_of(op)))
                    if base_revision is not None:
                        self._refuse_stale(base_revision, [now], made=made)
                    self._refuse_foreign(
                        [now], author, allow_foreign, made=made, offset=index
                    )
                    self._refuse_question_rules(op, author, allow_foreign, index=index)
                    # The journal names both.
                    merged = _merged(footprints[index], now)
                    recorded.append(merged)
                    if not merged.pen:
                        inked = False
                        watched.setdefault(merged.page_id, {}).update(
                            dict.fromkeys(_watched(op, merged, self._peek_page(merged.page_id)))
                        )
                    elif isinstance(op, EndStroke):
                        inked = False
                        watched.setdefault(merged.page_id, {}).update(
                            dict.fromkeys(merged.targets)
                        )
                        ended.setdefault(merged.page_id, set()).update(merged.targets)
                    if now.created is not None:
                        made.add((now.page_id, now.created))
                    if isinstance(op, (BeginStroke, AppendPoints)):
                        begun.setdefault((op.page_id, op.stroke_id), index)
                    elif isinstance(op, EndStroke):
                        begun.pop((op.page_id, op.stroke_id), None)
                    if isinstance(op, PAGE_OPS):
                        paged[merged.page_id] = None
                    try:
                        self._dispatch(op)
                    except BatchError:
                        raise
                    except DocumentError as exc:
                        raise BatchError(str(exc), index=index) from exc
                if begun and is_agent(author):
                    # Live ink is a pen's: a stroke left open is recorded by no
                    # revision (its end_stroke records it), so the batch that made it
                    # could not be rolled back. An agent ends what it begins.
                    (_, stroke_id), index = next(iter(begun.items()))
                    raise BatchError(
                        f"stroke {stroke_id!r} is left open: an agent's batch ends the "
                        "strokes it draws live (end_stroke), or draws with add_stroke",
                        index=index,
                    )
            finally:
                staged_order = self._staged_order
                self._staged = None
                self._staged_order = None

            # The live pages still hold what the batch found: its records start there.
            after = self._pages_after(staged, staged_order)
            records: RevisionRecords | None = None
            if not inked:
                records = _revision_records(
                    (
                        (
                            _before(
                                page_id, self._pages.get(page_id), names, ended.get(page_id, ())
                            ),
                            after.get(page_id),
                        )
                        for page_id, names in watched.items()
                    ),
                    _page_records(
                        paged, list(self._pages), _headers(self._pages, paged), list(after), after
                    ),
                )
            self._swap_in(staged, staged_order)
            self._id_counters.update(counters)
            rebased = base_revision is not None and base_revision < self._revision
            self._revision += 1
            revision = make_revision(
                self._revision,
                "batch",
                recorded,
                # ``credit`` names the sender in the record only: it is
                # stamped on nothing (a person's undo restores an agent's
                # object as the agent's).
                author=author or credit,
                note=note,
                # A batch that left everything as it was touched nothing: it makes no
                # later batch stale and stands in the way of no rollback.
                changed=records is None
                or not records.empty()
                or any(ids.pen for ids in recorded),
            )
            self._history.record(revision, records)
            return BatchResult(
                revision=revision, ops=tuple(resolved), ids=assigned, rebased=rebased
            )

    # ---- rolling a revision back (ADR 0016 A2, spec item 2.0)

    def recorded_revisions(self) -> tuple[Revision, ...]:
        """The log of recorded revisions, oldest first: every revision but live ink.

        A stroke drawn live appears once, as its ``end_stroke``. The log keeps
        the newest ``history.RECORD_LOG_LIMIT`` entries and survives a save;
        ``revision_records`` says which of them can still be rolled back.
        """
        with self._lock:
            return tuple(revision for revision, _ in self._history.recorded_log())

    def revision_records(self, rev: int) -> RevisionRecords | None:
        """Each object revision ``rev`` created, edited or erased, before and after.

        ``None`` when the revision has no records: it is live ink, it is not
        in the log, or its records are past the bounds (``apeSketch.history``).
        The records are shared, not copied: read them, never change them.
        """
        with self._lock:
            return self._history.records_of(rev)

    def inverse_ops(self, rev: int) -> tuple[InverseOp, ...]:
        """The ops that would undo revision ``rev`` (``apeSketch.revert``), in order.

        Whether they still fit the page is ``revert_batch``'s to judge; this
        only reads the records. :class:`RevertError` when the revision is not
        in the log or has no records left.
        """
        with self._lock:
            revision, records = self._revertible(rev)
            return inverse_ops(revision, records)

    def _revertible(self, rev: object) -> tuple[Revision, RevisionRecords]:
        """The log entry and records of ``rev``, or the :class:`RevertError` saying why not.

        ``rev`` is whatever the caller sent: anything but a revision number is ``unknown``.
        """
        if isinstance(rev, bool) or not isinstance(rev, int) or not 0 < rev <= self._revision:
            raise RevertError(
                f"no revision {rev!r}: the board is at revision {self._revision}",
                reason="unknown",
                rev=rev if isinstance(rev, int) else 0,
                revision=self._revision,
            )
        revision = self._history.revision(rev)
        if revision is None:
            raise RevertError(
                f"revision {rev} has no records: it is live ink (roll back the revision "
                f"that ended the stroke), older than the {RECORD_LOG_LIMIT} recorded "
                "revisions the log keeps, or from before the history was purged",
                reason="no_records",
                rev=rev,
                revision=self._revision,
            )
        records = self._history.records_of(rev)
        if records is None:
            raise RevertError(
                f"the records of revision {rev} are gone: a board keeps those of its newest "
                f"{self._history.records_limit} recorded revisions, at most about "
                f"{self._history.records_memory_bytes} bytes of them in memory (and, in a "
                f"saved file, {self._records_save_bytes}), so it cannot be rolled back",
                reason="no_records",
                rev=rev,
                revision=self._revision,
            )
        return revision, records

    def _revert_plan(self, rev: object) -> tuple[Revision, RevisionRecords, tuple[InverseOp, ...]]:
        """The log entry, records and inverse ops of ``rev``, or why it has none to run."""
        revision, records = self._revertible(rev)
        self._refuse_reverted(revision.rev)
        ops = inverse_ops(revision, records)
        if not ops:
            raise RevertError(
                f"revision {revision.rev} changed nothing: there is nothing to roll back",
                reason="empty",
                rev=revision.rev,
                revision=self._revision,
            )
        return revision, records, ops

    def _refuse_conflicts(
        self,
        revision: Revision,
        records: RevisionRecords,
        ops: tuple[InverseOp, ...],
        *,
        journal: bool = True,
    ) -> None:
        """Refuse (``conflict``) a rollback whose inverse ops no longer fit the board.

        Everything that can stand in the way is read here, before anything is
        applied, so ``history_page`` can say truthfully whether a revision can
        be rolled back: what a later revision changed of what this one touched
        (the journal; skipped with ``journal=False`` by a caller that read it),
        each object and page against what the revision left (the state), what
        the objects it brings back refer to (``revert.reference_conflicts``),
        and the parts of an object it puts back in part.
        """
        rev = revision.rev
        changed: dict[str, None] = {}
        if journal:
            later = self._history.touched_after(revision)
            changed = dict.fromkeys(oid for ids in later.values() for oid in ids)
        unfit, pages = state_conflicts(ops, self._pages)
        changed.update(dict.fromkeys(unfit))
        left, whole = page_conflicts(ops, self._pages)
        changed.update(dict.fromkeys(left))
        if journal:
            whole = (*whole, *self._history.pages_after(revision, tuple(records.pages)))
        whole = tuple(dict.fromkeys(whole))
        notes: list[str] = []
        dangling = reference_conflicts(ops, self._pages)
        changed.update(dict.fromkeys(dangling))
        notes.extend(dangling.values())
        for op in ops:
            if isinstance(op, RestoreParts) and op.object_id not in changed:
                why = self._parts_misfit(op)
                if why:
                    changed[op.object_id] = None
                    notes.append(why)
        last = [op.page_id for op in ops if isinstance(op, RemovePage)]
        made = sum(1 for op in ops if isinstance(op, RestorePage))
        if last and len(self._pages) + made - len(last) < 1:
            whole = tuple(dict.fromkeys((*whole, *last)))
            notes.append(f"page {last[0]!r} is the board's last page")
        if not (changed or pages or whole):
            return
        what = ", ".join(
            [
                *changed,
                *(f"the background of page {pid}" for pid in pages),
                *(f"page {pid}" for pid in whole),
            ]
        )
        because = f" ({'; '.join(notes)})" if notes else ""
        raise RevertError(
            f"revision {rev} cannot be rolled back: changed since by a later "
            f"revision: {what}{because}",
            reason="conflict",
            rev=rev,
            revision=self._revision,
            changed=changed,
            pages=tuple(dict.fromkeys((*pages, *whole))),
        )

    def _parts_misfit(self, op: RestoreParts) -> str:
        """Why the parts ``op`` puts back no longer fit (tried on a copy), or ``""``."""
        page = self._pages.get(op.page_id)
        now = page.get(op.object_id) if page is not None else None
        if now is None:
            return ""  # state_conflicts names it
        try:
            op.apply_to(now.copy())
        except DocumentError as exc:
            return str(exc)
        return ""

    def _refuse_reverted(self, rev: int) -> None:
        """A revision already rolled back is not rolled back twice."""
        by = self._history.reverted_by(rev)
        if by is None:
            return
        chain = [by]
        while (later := self._history.reverted_by(chain[-1])) is not None:
            chain.append(later)
        if len(chain) % 2:
            message = f"revision {rev} was already rolled back by revision {by}"
            if len(chain) > 1:
                message += f" (last by revision {chain[-1]})"
        else:
            message = (
                f"revision {rev} was rolled back by revision {by} and brought back since: "
                f"roll back revision {chain[-1]} to undo it again"
            )
        raise RevertError(
            message, reason="reverted", rev=rev, revision=self._revision, reverted_by=by
        )

    def _refuse_foreign_revert(
        self,
        revision: Revision,
        ops: Sequence[InverseOp],
        author: str,
        allow_foreign: Collection[str],
    ) -> None:
        """An agent rolls back its own revisions; another actor's needs ``allow_foreign``.

        As for any batch: each object the rollback would change that the agent
        did not create must be listed. A person may roll back any revision.
        """
        if not is_agent(author) or revision.author == author:
            return
        allowed = frozenset(allow_foreign)
        foreign: dict[str, None] = {}
        for op in ops:
            if not isinstance(op, (RemoveObject, RestoreObject, RestoreParts)):
                continue  # a background or a page: no object of anyone's
            if op.object_id in allowed:
                continue
            page = self._pages.get(op.page_id)
            now = page.get(op.object_id) if page is not None else None
            if now is not None:
                owner = now.author
            else:
                owner = op.state.author if isinstance(op, RestoreObject) else ""
            if owner != author:
                foreign[op.object_id] = None
        if foreign:
            raise BatchError(
                f"revision {revision.rev} is {revision.author or 'another actor'}'s and "
                f"{author} did not create {', '.join(foreign)}; "
                "name them in allow_foreign to roll it back",
                foreign=foreign,
            )

    def revert_batch(
        self,
        rev: int,
        *,
        author: str = "",
        note: str = "",
        allow_foreign: Collection[str] = (),
    ) -> RevertResult:
        """Roll revision ``rev`` back as one new revision, all or nothing.

        ``rev`` is a recorded revision: a batch, a single op, or the
        ``end_stroke`` of a stroke drawn live. What it created goes, what it
        edited is as before, what it erased is back where it was in the stack,
        with the author it had. Nothing else on the board is touched: ink and
        objects of later revisions stay. The new revision's author is
        ``author``, its note ``revert r<rev>`` (then ``note``), and its
        ``reverts`` field names ``rev``. History is never rewritten: rolling
        the new revision back brings ``rev`` back.

        Refused with :class:`RevertError`, nothing changed, when

        - ``rev`` is not in the log (``unknown``) or its records are gone
          (``no_records``: past the bounds of ``apeSketch.history``);
        - ``rev`` was already rolled back (``reverted``);
        - a later revision changed anything ``rev`` created, edited or erased
          (``conflict``, naming the ids). The journal decides, part ids
          nesting as for a stale batch, so another cell of a table ``rev``
          wrote in is no conflict; and each object must still be as ``rev``
          left it;
        - ``rev`` changed nothing (``empty``).

        An agent may roll back its own revisions. For another actor's, every
        object the rollback changes that the agent did not create must be in
        ``allow_foreign``, or a :class:`BatchError` lists them (``foreign``).
        A person may roll back any revision. An object brought back keeps its
        recorded author, an agent's included: the host restores the state it
        recorded itself, the caller sends no content (compare ``may_restore``).
        """
        with self._lock:
            if self._staged is not None:
                raise DocumentError("a batch is already being applied")
            note = note.strip()
            label = f"revert r{rev}" if not note else f"revert r{rev}: {note}"
            if "\n" in label or "\r" in label or len(label) > NOTE_MAX:
                raise BatchError(f"note must be one line of at most {NOTE_MAX} characters")
            revision, records, ops = self._revert_plan(rev)
            self._refuse_foreign_revert(revision, ops, author, allow_foreign)
            self._refuse_conflicts(revision, records, ops)

            by_page: dict[str, list[ObjectInverse]] = {}
            for op in ops:
                if isinstance(op, OBJECT_INVERSES):
                    by_page.setdefault(op.page_id, []).append(op)
            paged = [op.page_id for op in ops if isinstance(op, PAGE_INVERSES)]
            staged: dict[str, Page] = {}
            self._staged = staged
            self._staged_order = None
            self._staged_active = None
            staged_order: list[str] | None = None
            watched: dict[str, list[str]] = {}
            touched: dict[str, tuple[str, ...]] = {}
            try:
                # A page the revision deleted is there again before its objects come back.
                for op in ops:
                    if isinstance(op, RestorePage):
                        order = self._page_order()
                        order.insert(page_index(order, op.after_page, op.index), op.page_id)
                        self._put_order(order, added=op.make())
                for page_id, page_ops in by_page.items():
                    page = self._ensure_page(page_id)
                    own = [op.object_id for op in page_ops if not isinstance(op, RestoreBackground)]
                    gone = [op.object_id for op in page_ops if isinstance(op, RemoveObject)]
                    # What changes with it, as for an erase: the connectors bound to
                    # what goes are freed where they were, and frames let it go.
                    carried = [
                        oid
                        for oid in (*bound_to(page, gone), *structure.holders_of(page, gone))
                        if oid not in own
                    ]
                    pins = structure.pin_bindings(page, only=carried)
                    for op in page_ops:
                        try:
                            op.apply(page)
                        except DocumentError as exc:
                            named = () if isinstance(op, RestoreBackground) else (op.object_id,)
                            raise RevertError(
                                f"revision {rev} cannot be rolled back: {exc}",
                                reason="conflict",
                                rev=rev,
                                revision=self._revision,
                                changed=named,
                            ) from exc
                    structure.release_bindings(page, pins)
                    watched[page_id] = list(dict.fromkeys((*own, *carried)))
                    # Touched as the revision touched it (an object rolled back in part
                    # by its parts only), plus what changed whole and what came along.
                    whole = [
                        op.object_id
                        for op in page_ops
                        if isinstance(op, (RemoveObject, RestoreObject))
                    ]
                    touched[page_id] = tuple(
                        dict.fromkeys((*revision.touched.get(page_id, ()), *whole, *carried))
                    )
                for op in ops:
                    if isinstance(op, RestorePageHeader):
                        self._ensure_page(op.page_id).name = op.name
                        if op.moved:
                            order = [pid for pid in self._page_order() if pid != op.page_id]
                            order.insert(page_index(order, op.after_page, op.index), op.page_id)
                            self._put_order(order)
                for op in ops:
                    if isinstance(op, RemovePage):
                        gone = self._peek_page(op.page_id)
                        if gone is not None and gone.z_order:
                            raise RevertError(
                                f"revision {rev} cannot be rolled back: page {op.page_id!r} "
                                "holds objects it did not add",
                                reason="conflict",
                                rev=rev,
                                revision=self._revision,
                                changed=tuple(gone.z_order),
                            )
                        self._put_order(
                            [pid for pid in self._page_order() if pid != op.page_id],
                            removed=op.page_id,
                        )
                # The revision moved the default page off a page it deleted, and the
                # default is still where it went: the page that is back is the default.
                default_move = self._default_moves.get(rev)
                if default_move is not None:
                    was, went = default_move
                    if self._default_page() == went and was in self._page_order() and was != went:
                        self._staged_active = was
            finally:
                staged_order = self._staged_order
                self._staged = None
                self._staged_order = None

            after = self._pages_after(staged, staged_order)
            own_records = _revision_records(
                (
                    (_before(page_id, self._pages.get(page_id), names), after.get(page_id))
                    for page_id, names in watched.items()
                ),
                _page_records(
                    paged, list(self._pages), _headers(self._pages, paged), list(after), after
                ),
            )
            wire = self._wire_equivalent(ops, staged) if staged_order is None else None
            patch = (
                rollback_patch(self._pages, staged, watched)
                if wire is None and staged
                else ()
            )
            # Pages added, renamed, moved or taken away: every page's header, in order.
            # The default page is marked: a rollback may make a page the default again.
            default = self._staged_active or self._active_page_id
            headers = (
                tuple(
                    {**_page_header(pid, pg), **({"default": True} if pid == default else {})}
                    for pid, pg in after.items()
                )
                if paged
                else ()
            )
            self._swap_in(staged, staged_order)
            self._revision += 1
            made = Revision(
                rev=self._revision,
                kind="batch",
                author=author,
                note=label,
                ops=len(ops),
                touched=MappingProxyType(touched),
                pages=revision.pages,
                reverts=rev,
            )
            self._history.record(made, own_records)
            return RevertResult(
                revision=made,
                reverted=rev,
                ops=ops,
                wire=wire,
                patch=patch,
                structure=headers,
            )

    # ---- the log and restoring a page (ADR 0016 A2, spec item 16)

    def history_page(
        self, *, page_id: str | None = None, limit: int = 50, before: int | None = None
    ) -> dict[str, Any]:
        """The recorded revisions newest first, for ``GET /api/history`` (``history_page``)."""
        with self._lock:
            budget = REVERTIBLE_CHECK_RECORDS
            history = self._history

            def revertible(rev: int) -> bool:
                """What ``revert_batch(rev)`` would say, the cheap reasons first."""
                nonlocal budget
                revision = history.revision(rev)
                records = history.records_of(rev)
                if revision is None or records is None or history.reverted_by(rev) is not None:
                    return False
                # The journal: most old revisions end here, at the first later change.
                if history.touched_after(revision, first=True):
                    return False
                if history.pages_after(revision, tuple(records.pages)):
                    return False
                cost = sum(len(entries) for entries in records.objects.values()) + 1
                if cost > budget:
                    return True  # too much to compare for one page of the log
                budget -= cost
                try:
                    ops = inverse_ops(revision, records)
                    if not ops:
                        return False
                    self._refuse_conflicts(revision, records, ops, journal=False)
                except RevertError:
                    return False
                return True

            return history_page(
                self._history,
                self._revision,
                page_id=page_id,
                limit=limit,
                before=before,
                revertible=revertible,
            )

    def authors(self) -> set[str]:
        """Every author this document knows: of its objects, its revisions and its records.

        Who an agent's actor must not collide with (``host.auth``, ``agent.local``): an
        actor handed out twice would own the first agent's objects and revisions.
        """
        with self._lock:
            names = self._history.authors()
            for page in self._pages.values():
                names.update(obj.author for obj in page.objects())
            names.discard("")
            return names

    def purge_history(self) -> int:
        """Forget the history: the journal, the log and every before and after record.

        The board itself is untouched and stays at its revision; what was
        erased from it is gone for good (the records kept it, and a save
        writes them), and nothing before now can be rolled back or restored
        to. Returns how many recorded revisions were forgotten. For a person,
        never an agent: the host decides who may call it.
        """
        with self._lock:
            if self._staged is not None:
                raise DocumentError("a batch is already being applied")
            for page in self._pages.values():
                page.erased.clear()
            self._deleted_pages.clear()
            self._restore_check = None
            return self._history.purge(revision=self._revision)

    def restore_batch(
        self,
        rev: int,
        *,
        page_id: str | None = None,
        author: str = "",
        note: str = "",
        allow_foreign: Collection[str] = (),
    ) -> RevertResult:
        """Make a page look as it did right after revision ``rev``, as one new revision.

        ``page_id`` defaults to the active page: the scope is one page, never
        the whole board (``apeSketch.historylog`` says why). Every recorded
        revision after ``rev`` that changed the page is undone, from its
        records: what that comes to is computed per object
        (``historylog.restore_plan``), not replayed revision by revision, so
        the lock is held for about as long as one batch on those objects. All
        of it commits as one revision with note ``restore to r<rev>`` (then
        ``note``) and the page in ``pages``. Revisions on other pages, and the
        log, are untouched: history is never rewritten, and the restore can
        itself be rolled back.

        Refused with :class:`RevertError`, nothing changed, when ``rev`` is not
        in the log (``unknown``), a revision that changed the page has lost its
        records (``no_records``, naming it), the page already looks as it did,
        draw order included (``empty``), or a record no longer fits the page
        (``conflict``: only a change no revision recorded can cause it). An
        agent must name in ``allow_foreign`` every object whose state or place
        in the draw order changes that it did not create (a
        :class:`BatchError`, ``foreign``), as for a ``reorder``; a person may
        restore any page.
        """
        with self._lock:
            if self._staged is not None:
                raise DocumentError("a batch is already being applied")
            pid = page_id or self._active_page_id
            live = self._pages.get(pid)
            if live is None:
                raise DocumentError(f"unknown page {pid!r}")
            note = note.strip()
            label = f"restore to r{rev}" if not note else f"restore to r{rev}: {note}"
            if "\n" in label or "\r" in label or len(label) > NOTE_MAX:
                raise BatchError(f"note must be one line of at most {NOTE_MAX} characters")
            plan = restore_plan(self._history, rev, live, current=self._revision)
            all_ops = plan.ops
            if not all_ops and plan.order == tuple(live.z_order):
                raise RevertError(
                    f"page {pid!r} has not changed since revision {rev}: nothing to restore"
                    if not plan.revisions
                    else f"page {pid!r} already looks as it did after revision {rev}: "
                    "the revisions since cancel out",
                    reason="empty",
                    rev=rev,
                    revision=self._revision,
                )
            # The page must still hold what the newest record of each object left.
            unfit, _ = state_conflicts(all_ops, {pid: live})
            if unfit:
                rev_of = plan.last.get(unfit[0], rev)
                raise RevertError(
                    f"page {pid!r} cannot be restored to revision {rev}: "
                    f"{', '.join(unfit)} no longer matches what revision {rev_of} left",
                    reason="conflict",
                    rev=rev,
                    revision=self._revision,
                    changed=unfit,
                )
            dangling = reference_conflicts(all_ops, {pid: live})
            if dangling:
                raise RevertError(
                    f"page {pid!r} cannot be restored to revision {rev}: "
                    f"{'; '.join(dangling.values())}",
                    reason="conflict",
                    rev=rev,
                    revision=self._revision,
                    changed=tuple(dangling),
                )
            gone = [op.object_id for op in all_ops if isinstance(op, RemoveObject)]
            own = [op.object_id for op in all_ops if not isinstance(op, RestoreBackground)]
            staged: dict[str, Page] = {}
            self._staged = staged
            try:
                page = self._ensure_page(pid)
                # As a rollback: connectors bound to what goes are freed where they
                # were, and frames let it go.
                taken = set(own)
                carried = [
                    oid
                    for oid in (*bound_to(page, gone), *structure.holders_of(page, gone))
                    if oid not in taken
                ]
                pins = structure.pin_bindings(page, only=carried)
                try:
                    _rewind(page, all_ops, plan.order)
                except DocumentError as exc:
                    raise RevertError(
                        f"page {pid!r} cannot be restored to revision {rev}: {exc}",
                        reason="conflict",
                        rev=rev,
                        revision=self._revision,
                    ) from exc
                structure.release_bindings(page, pins)
            finally:
                self._staged = None

            restored = staged[pid]
            changed = _changed_objects(live, restored)
            # What changed place counts too: a restore that only restacks is not empty,
            # and an agent needs leave to restack another actor's object, as for a reorder.
            placed = _moved(live.z_order, restored.z_order, own)
            for obj_id in placed:
                obj = live.get(obj_id)
                if obj is not None:
                    changed.setdefault(obj_id, obj.author)
            if not changed and live.background == restored.background:
                raise RevertError(
                    f"page {pid!r} already looks as it did after revision {rev}: "
                    "the revisions since cancel out",
                    reason="empty",
                    rev=rev,
                    revision=self._revision,
                )
            if is_agent(author):
                allowed = frozenset(allow_foreign)
                foreign = {
                    oid: None
                    for oid, owner in changed.items()
                    if owner != author and oid not in allowed
                }
                if foreign:
                    raise BatchError(
                        f"restoring page {pid!r} to revision {rev} changes "
                        f"{', '.join(foreign)}, which {author} did not create; "
                        "name them in allow_foreign to restore",
                        foreign=foreign,
                    )

            names = list(dict.fromkeys((*own, *carried)))
            own_records = _revision_records([(_before(pid, live, names), restored)])
            wire = self._wire_equivalent(all_ops, staged)
            patch = (
                rollback_patch(self._pages, staged, {pid: names})
                if wire is None
                else ()
            )
            self._pages.update(staged)
            self._revision += 1
            made = Revision(
                rev=self._revision,
                kind="batch",
                author=author,
                note=label,
                ops=len(all_ops),
                touched=MappingProxyType({pid: tuple(names)}),
                pages=(pid,),
            )
            self._history.record(made, own_records)
            return RevertResult(
                revision=made, reverted=rev, ops=all_ops, wire=wire, patch=patch
            )

    def _wire_equivalent(
        self, ops: tuple[InverseOp, ...], staged: Mapping[str, Page]
    ) -> tuple[Op, ...] | None:
        """Registered ops that leave the pages exactly as the rollback in ``staged`` did.

        Run on a second copy of the pages as they still are, and compared:
        ``None`` unless every page comes out the same, so a board that applies
        them ends where the host did.
        """
        candidate = wire_ops(ops)
        if candidate is None:
            return None
        scratch: dict[str, Page] = {}
        self._staged = scratch
        try:
            for op in candidate:
                self._dispatch(op)
        except DocumentError:
            return None
        finally:
            self._staged = None
        if scratch.keys() != staged.keys():
            return None
        if any(scratch[page_id].to_dict() != page.to_dict() for page_id, page in staged.items()):
            return None
        return candidate

    def changes_since(self, rev: int) -> Changes:
        """The revisions committed after ``rev``, oldest first, and the current revision.

        The journal is in memory: it starts when this Document is made or
        loaded. ``Changes.complete`` is false when it does not reach back to
        ``rev``.
        """
        with self._lock:
            changes = self._history.since(rev, current=self._revision)
            events = question_events(changes.revisions, self._pages, self._history.records_of)
            return replace(changes, questions=events) if events else changes

    def _peek_page(self, page_id: object) -> Page | None:
        """The page ``page_id`` as the current op sees it (the batch's copy), never made."""
        if not isinstance(page_id, str):
            return None
        if self._staged is not None and page_id in self._staged:
            return self._staged[page_id]
        if self._staged_order is not None and page_id not in self._staged_order:
            return None  # deleted earlier in the batch
        return self._pages.get(page_id)

    # ---- the pages of the board (spec item 17)

    def _page_order(self) -> list[str]:
        """The page ids in order as the current op sees them: a list the caller may change."""
        if self._staged_order is not None:
            return list(self._staged_order)
        return list(self._pages)

    def _put_order(
        self, order: list[str], *, added: Page | None = None, removed: str | None = None
    ) -> None:
        """Make ``order`` the page order, with the page ``added`` in it or ``removed`` gone.

        Inside a batch it changes the batch's order and copies (``_swap_in`` commits them).
        """
        if self._staged is not None:
            old = self._page_order()
            self._staged_order = order
            if added is not None:
                self._staged[added.page_id] = added
            if removed is not None:
                self._staged.pop(removed, None)
            # The default page settles after each op, as on the board (pages.js
            # applyPageOp): a later op of the batch sees the new default.
            active = self._default_page()
            if active not in order:
                at = old.index(active) if active in old else 0
                self._staged_active = order[min(at, len(order) - 1)]
            return
        pages = dict(self._pages)
        if added is not None:
            pages[added.page_id] = added
        if removed is not None:
            pages.pop(removed, None)
        old = list(self._pages)
        self._remember_deleted(order)
        self._pages = {pid: pages[pid] for pid in order}
        self._settle_active(old)

    def _remember_deleted(self, order: Collection[str]) -> None:
        """Keep the pages about to leave the board (those not in ``order``), the newest few.

        Memory only, as ``Page.erased``: a person who deletes a page and undoes
        it sends its objects back under their authors (``may_restore``).
        """
        for pid, page in self._pages.items():
            if pid not in order:
                self._deleted_pages.pop(pid, None)
                self._deleted_pages[pid] = page
        while len(self._deleted_pages) > DELETED_PAGES_KEPT:
            del self._deleted_pages[next(iter(self._deleted_pages))]

    def _pages_after(
        self, staged: Mapping[str, Page], order: Sequence[str] | None
    ) -> dict[str, Page]:
        """Every page, in order, as committing ``staged`` and ``order`` would leave them."""
        ids = list(self._pages) if order is None else order
        return {pid: staged[pid] if pid in staged else self._pages[pid] for pid in ids}

    def _swap_in(self, staged: Mapping[str, Page], order: list[str] | None) -> None:
        """Commit a batch's copies of pages (and its page order, when it changed it)."""
        moved, self._staged_active = self._staged_active, None
        if order is None:
            self._pages.update(staged)
            return
        old = list(self._pages)
        before = self._active_page_id
        self._remember_deleted(order)
        self._pages = self._pages_after(staged, order)
        if moved is not None and moved in self._pages:
            self._active_page_id = moved
        self._settle_active(old)
        self._note_default(before)

    def _default_page(self) -> str:
        """The default page as the current op sees it (an earlier op of the batch may move it)."""
        if self._staged is not None and self._staged_active is not None:
            return self._staged_active
        return self._active_page_id

    def _settle_active(self, old: Sequence[str]) -> None:
        """The default page was deleted: the page that took its place is the default now."""
        if self._active_page_id in self._pages:
            return
        before = self._active_page_id
        at = list(old).index(self._active_page_id) if self._active_page_id in old else 0
        order = list(self._pages)
        self._active_page_id = order[min(at, len(order) - 1)]
        self._note_default(before)

    def _note_default(self, before: str) -> None:
        """Remember that the revision being committed moved the default page from ``before``."""
        if self._active_page_id == before:
            return
        self._default_moves[self._revision + 1] = (before, self._active_page_id)
        while len(self._default_moves) > _DEFAULT_MOVES_KEPT:
            del self._default_moves[next(iter(self._default_moves))]

    def _add_page(self, op: AddPage) -> None:
        order = self._page_order()
        if op.page_id in order:
            raise DocumentError(f"page {op.page_id!r} already exists")
        if len(order) >= MAX_PAGES:
            raise DocumentError(f"a board holds at most {MAX_PAGES} pages")
        model = self._peek_page(self._default_page()) or self._peek_page(order[0])
        page = Page(page_id=op.page_id, name=op.name)
        if model is not None:
            page.width, page.height, page.background = model.width, model.height, model.background
        gone = self._deleted_pages.get(op.page_id)
        if gone is not None:
            # A deleted page made again: what it held counts as erased from it, so a
            # person's undo may bring an agent's objects back (``may_restore``).
            page.erased = {**gone.erased, **{obj.id: obj.to_dict() for obj in gone.objects()}}
        at = len(order) if op.position is None else min(op.position, len(order))
        order.insert(at, op.page_id)
        self._put_order(order, added=page)

    def _rename_page(self, op: RenamePage) -> None:
        self._ensure_page(op.page_id).name = op.name

    def _move_page(self, op: MovePage) -> None:
        order = self._page_order()
        if op.page_id not in order:
            raise DocumentError(f"unknown page {op.page_id!r}")
        order.remove(op.page_id)
        order.insert(min(op.position, len(order)), op.page_id)
        self._put_order(order)

    def _delete_page(self, op: DeletePage) -> None:
        # Locked objects refused a forced delete before this runs (_refuse_locked).
        order = self._page_order()
        page = self._peek_page(op.page_id)
        if page is None or op.page_id not in order:
            raise DocumentError(f"unknown page {op.page_id!r}")
        if len(order) == 1:
            raise DocumentError("a board keeps at least one page")
        if page.z_order and not op.force:
            raise DocumentError(
                f"page {op.page_id!r} holds {len(page.z_order)} object(s): erase them first, "
                "or send force: true to delete them with it"
            )
        order.remove(op.page_id)
        self._put_order(order, removed=op.page_id)

    def _refuse_locked(self, op: Op) -> None:
        """A locked object refuses every op that changes it, whoever sends it (spec item 10).

        Which ids an op changes is its footprint (``Footprint.edits``, plus
        what it carries). A batch may unlock an object and then change it: the
        check reads the batch's copy of the page as earlier ops left it.
        """
        page = self._peek_page(getattr(op, "page_id", None))
        if page is None:
            return
        for obj_id in edited_ids(op, page):
            obj = page.get(obj_id)
            if obj is not None and obj.locked:
                raise DocumentError(f"{obj.kind} {obj_id!r} is locked")

    def _dispatch(self, op: Op) -> None:
        self._refuse_locked(op)
        mathrender.require_op(op)  # inline math must render here (spec item 11)
        page_id: object = getattr(op, "page_id", None)
        # A connector end bound to an object the op erases is freed where it was
        # (kinds/connector.py): note those ends first. Only those: pinning routes
        # a connector, and an op that erases nothing (live ink, an edit) pins none.
        footprint = getattr(type(op), "footprint", None)
        if isinstance(footprint, Footprint) and footprint.creates is not None:
            # A new id must be a safe key on the board (ops._base.JS_RESERVED_IDS).
            created: object = getattr(op, footprint.creates, None)
            if isinstance(created, str):
                require_new_id(footprint.creates, created)
        page = self._peek_page(page_id)
        pins: dict[str, object] = {}
        if page is not None and not (isinstance(footprint, Footprint) and footprint.pen):
            try:
                erased = erased_ids(op, page)
            except DocumentError:
                erased = ()  # the op refuses when it runs
            if erased:
                pins = structure.pin_bindings(page, only=bound_to(page, erased))
        self._run(op, page_id)
        if pins:
            after = self._peek_page(page_id)
            if after is not None:
                structure.release_bindings(after, pins)

    def _run(self, op: Op, page_id: object) -> None:
        kind = getattr(op, "kind", None)
        handler = getattr(self, f"_{kind}", None) if isinstance(kind, str) else None
        if handler is not None and callable(handler):
            handler(op)
            return
        # An op class may carry its own handler instead: ``apply(page)`` changes
        # the page it names (the copy, inside a batch) or raises DocumentError.
        apply: object = getattr(op, "apply", None)
        if callable(apply) and isinstance(page_id, str):
            apply(self._ensure_page(page_id))
            return
        raise DocumentError(f"unknown op type {type(op)!r}")

    def _resolve_batch(
        self, ops: Sequence[Op | Mapping[str, Any]], author: str
    ) -> tuple[list[Op], dict[int, str], dict[str, int]]:
        """Parse a batch: assign ids, resolve references, stamp the author."""
        items: list[Mapping[str, Any]] = []
        for index, op in enumerate(ops):
            if isinstance(op, Mapping):
                items.append(op)
                continue
            try:
                items.append(op_to_dict(op))
            except DocumentError as exc:
                raise BatchError(str(exc), index=index) from exc

        tag = actor_tag(author)
        counters = {tag: self._id_counters.get(tag, 0)}

        def assign(taken: Collection[str]) -> str:
            # Never an id the batch names, one on any page, or one erased earlier.
            while True:
                counters[tag] += 1
                candidate = f"{tag}-{counters[tag]}"
                if candidate in taken or self._history.knows(candidate):
                    continue
                if any(page.get(candidate) is not None for page in self._pages.values()):
                    continue
                return candidate

        ptag = part_tag(author)
        counters.setdefault(ptag, self._id_counters.get(ptag, 0))
        mentioned: set[str] | None = None

        def assign_part(taken: Collection[str], owner: str | None, page_id: str) -> str:
            # A row or column id must be free in its own table: not one it has
            # (they are not page objects, and a reloaded Document's counters
            # start again at 0), not one the batch names, not one the journal
            # saw in that table (a deleted row's old writers stay STALE).
            nonlocal mentioned
            if mentioned is None:
                mentioned = batch_strings(items)
            page = self._pages.get(page_id)
            obj = page.get(owner) if page is not None and owner is not None else None
            parts_of: object = getattr(obj, "part_ids", None)
            existing = cast("Collection[str]", parts_of()) if callable(parts_of) else ()
            while True:
                counters[ptag] += 1
                candidate = f"{ptag}-{counters[ptag]}"
                if candidate in taken or candidate in existing or candidate in mentioned:
                    continue
                if owner is not None and self._history.knows(part_id(owner, candidate)):
                    continue
                return candidate

        wire, assigned = resolve_batch(
            items, author=author, assign=assign, assign_part=assign_part
        )
        resolved: list[Op] = []
        for index, item in enumerate(wire):
            try:
                resolved.append(op_from_dict(item))
            except DocumentError as exc:
                raise BatchError(str(exc), index=index) from exc
        return resolved, assigned, counters

    def _refuse_stale(
        self,
        base_revision: int,
        footprints: Sequence[OpIds],
        *,
        made: Collection[tuple[str, str]] = (),
    ) -> None:
        if base_revision > self._revision:
            raise StaleError(
                f"base_revision {base_revision} is ahead of revision {self._revision}; "
                "read the page again",
                revision=self._revision,
            )
        if base_revision == self._revision:
            return
        changed, pages = self._history.changed_since(base_revision, footprints, made=made)
        if changed or pages:
            what = ", ".join([*changed, *(f"page {page_id}" for page_id in pages)])
            raise StaleError(
                f"changed since revision {base_revision}: {what}",
                revision=self._revision,
                changed=changed,
                pages=pages,
            )

    def _refuse_foreign(
        self,
        footprints: Sequence[OpIds],
        author: str,
        allow_foreign: Collection[str],
        *,
        made: Collection[tuple[str, str]] = (),
        offset: int = 0,
    ) -> None:
        """An agent may change another actor's object only when the batch lists its id.

        Objects are looked up on the page each op sees (the batch's copy once
        it has one). ``made`` holds what earlier ops of the batch created, and
        ``offset`` is the batch index of ``footprints[0]``.
        """
        if not is_agent(author):
            return
        allowed = frozenset(allow_foreign)
        foreign: dict[str, None] = {}
        first: int | None = None
        made = set(made)
        for index, ids in enumerate(footprints, start=offset):
            page = self._peek_page(ids.page_id)
            if page is not None:
                # clear_page's targets are what it erases (ClearPage.expand).
                # ...and an object changed in part (a table's cell) is changed.
                for obj_id in (*ids.targets, *ids.within):
                    if (ids.page_id, obj_id) in made or obj_id in allowed:
                        continue
                    obj = page.get(obj_id)
                    if obj is not None and obj.author != author:
                        foreign[obj_id] = None
                        first = index if first is None else first
            if ids.created is not None:
                made.add((ids.page_id, ids.created))
        if foreign:
            raise BatchError(
                f"{author} did not create {', '.join(foreign)}; "
                "name them in allow_foreign to change them",
                index=first,
                foreign=foreign,
            )

    def _refuse_question_rules(
        self,
        op: Op,
        author: str,
        allow_foreign: Collection[str],
        *,
        index: int | None = None,
    ) -> None:
        """What an agent may do with questions (spec item 14); a person is never refused here.

        Questions are for the person to answer. An agent that links its own ink
        or text to a question (``answer_of`` on ``add_stroke`` / ``add_text``, or
        ``set_answer_of``) needs that question in ``allow_foreign`` unless it
        asked it itself; ``changes_since`` names the answers an agent wrote
        (``agent_answers``). An agent may not ask a new question under an id
        that answers on the page still name (a question erased since): the new
        one would take the old one's answers. Rolling the erase back
        (``revert_batch``) brings the old question back with its answers.
        """
        if not is_agent(author):
            return
        page = self._peek_page(getattr(op, "page_id", None))
        if page is None:
            return  # the op refuses: unknown page
        if isinstance(op, AddQuestion):
            if page.get(op.question_id) is None and question_kind.linked_to(
                page, op.question_id
            ):
                raise BatchError(
                    f"answers on page {page.page_id!r} still name question {op.question_id!r} "
                    "(a question erased since): ask under another id, or \"\" for one",
                    index=index,
                )
            return
        if isinstance(op, (AddText, AddStroke)):
            target = op.answer_of or None
        elif isinstance(op, SetAnswerOf):
            target = op.question_id
        else:
            return
        if target is None or target in allow_foreign:
            return
        question = page.questions.get(target)
        if question is None or question.author == author:
            return  # unknown: the op refuses; its own question: answer away
        raise BatchError(
            f"{author} did not ask question {target!r}: questions are for the person to "
            "answer; name it in allow_foreign to answer it anyway",
            index=index,
            foreign=(target,),
        )

    @staticmethod
    def _answer_target(page: Page, answer_of: str | None, author: str) -> str | None:
        """The question a new stroke or text box answers, from its ``answer_of`` (spec item 14).

        An agent's must be an open question on the same page, or the op is
        refused. A person's board names one when undo brings an answer back or
        the eraser splits an answer stroke: the link stays while the question is
        on the page (open or closed) and is dropped when it is not.
        """
        if not answer_of:
            return None
        question = page.questions.get(answer_of)
        if not is_agent(author):
            return answer_of if question is not None else None
        if question is None:
            raise DocumentError(
                f"answer_of {answer_of!r} is not a question on page {page.page_id!r}"
            )
        if question.status != "open":
            raise DocumentError(
                f"question {answer_of!r} is {question.status}: it takes no new answers"
            )
        return answer_of

    def _ensure_page(self, page_id: str) -> Page:
        """The page ``page_id`` an op changes; an unknown page refuses the op (``add_page`` first).

        Inside a batch it is a copy, made on first use.
        """
        staged = self._staged
        if staged is not None:
            page = staged.get(page_id)
            if page is None:
                live = self._peek_page(page_id)
                if live is None:
                    raise DocumentError(f"unknown page {page_id!r}: add it first (add_page)")
                page = live.copy()
                staged[page_id] = page
            return page
        page = self._pages.get(page_id)
        if page is None:
            raise DocumentError(f"unknown page {page_id!r}: add it first (add_page)")
        return page

    def _begin_stroke(self, op: BeginStroke) -> None:
        page = self._ensure_page(op.page_id)
        style = op.style if op.style is not None else StrokeStyle()
        stroke = Stroke(
            stroke_id=op.stroke_id,
            style=style,
            layer=op.layer,
            author=op.author,
            open=True,
        )
        page.add(stroke)

    @staticmethod
    def _stroke(page: Page, stroke_id: str, *, edit: bool = False) -> Stroke:
        """The stroke ``stroke_id``; ``edit`` refuses a locked one."""
        stroke = page.strokes.get(stroke_id)
        if stroke is None:
            raise DocumentError(f"unknown stroke {stroke_id!r}")
        if edit and stroke.locked:
            raise DocumentError(f"stroke {stroke_id!r} is locked")
        return stroke

    def _append_points(self, op: AppendPoints) -> None:
        page = self._ensure_page(op.page_id)
        stroke = self._stroke(page, op.stroke_id, edit=True)
        if not stroke.open:
            raise DocumentError(f"stroke {op.stroke_id!r} is already ended")
        stroke.points.extend(op.points)

    def _end_stroke(self, op: EndStroke) -> None:
        page = self._ensure_page(op.page_id)
        stroke = self._stroke(page, op.stroke_id)
        stroke.open = False
        # Ink ending in an open question's zone answers it, in this revision (spec item 14).
        question_kind.link_answer(page, stroke)

    def _erase_stroke(self, op: EraseStroke) -> None:
        # A locked stroke is refused before this runs (_refuse_locked).
        page = self._ensure_page(op.page_id)
        self._stroke(page, op.stroke_id)
        page.remove(op.stroke_id)

    def _add_stroke(self, op: AddStroke) -> None:
        page = self._ensure_page(op.page_id)
        style = op.style if op.style is not None else StrokeStyle()
        stroke = Stroke(
            stroke_id=op.stroke_id,
            points=list(op.points),
            style=style,
            layer=op.layer,
            author=op.author,
            open=False,
            answer_of=self._answer_target(page, op.answer_of, op.author),
        )
        if op.above is None:
            page.add(stroke)
        else:
            page.insert_above(stroke, op.above)

    def _replace_stroke_points(self, op: ReplaceStrokePoints) -> None:
        page = self._ensure_page(op.page_id)
        stroke = self._stroke(page, op.stroke_id, edit=True)
        if len(op.points) == 0:
            page.remove(op.stroke_id)
            return
        stroke.points = list(op.points)
        stroke.open = False

    def _clear_page(self, op: ClearPage) -> None:
        # Locked objects stay, and what a locked frame holds (ClearPage).
        page = self._ensure_page(op.page_id)
        page.retain(structure.kept_by_clear(page))

    def _set_background(self, op: SetBackground) -> None:
        page = self._ensure_page(op.page_id)
        page.background = op.color

    def _add_image(self, op: AddImage) -> None:
        page = self._ensure_page(op.page_id)
        page.add(
            ImageObject(
                image_id=op.image_id,
                asset_id=op.asset_id,
                x=op.x,
                y=op.y,
                width=op.width,
                height=op.height,
                author=op.author,
                layer=op.layer,
            )
        )

    def _erase_image(self, op: EraseImage) -> None:
        page = self._ensure_page(op.page_id)
        if op.image_id not in page.images:
            raise DocumentError(f"unknown image {op.image_id!r}")
        page.remove(op.image_id)

    def _transform_image(self, op: TransformImage) -> None:
        page = self._ensure_page(op.page_id)
        image = page.images.get(op.image_id)
        if image is None:
            raise DocumentError(f"unknown image {op.image_id!r}")
        if image.locked:
            raise DocumentError(f"image {op.image_id!r} is locked")
        image.x = op.x
        image.y = op.y
        image.width = op.width
        image.height = op.height

    def _set_image_lock(self, op: SetImageLock) -> None:
        page = self._ensure_page(op.page_id)
        image = page.images.get(op.image_id)
        if image is None:
            raise DocumentError(f"unknown image {op.image_id!r}")
        image.locked = op.locked

    def _add_text(self, op: AddText) -> None:
        page = self._ensure_page(op.page_id)
        try:
            blocks = parse_blocks(
                list(op.blocks) if op.blocks is not None else None,
                content=op.content,
            )
        except ValueError as exc:
            raise DocumentError(str(exc)) from exc
        content = op.content if op.content else flatten_blocks(blocks)
        page.add(
            TextObject(
                text_id=op.text_id,
                content=content,
                x=op.x,
                y=op.y,
                width=op.width,
                height=op.height,
                font_size=op.font_size,
                color=op.color,
                bold=op.bold,
                italic=op.italic,
                author=op.author,
                layer=op.layer,
                blocks=blocks,
                answer_of=self._answer_target(page, op.answer_of, op.author),
            )
        )
        if op.answer_of is None:
            # A person's box placed in an open question's zone answers it (spec item 14).
            question_kind.link_answer(page, page.texts[op.text_id])

    def _set_text_content(self, op: SetTextContent) -> None:
        page = self._ensure_page(op.page_id)
        text = page.texts.get(op.text_id)
        if text is None:
            raise DocumentError(f"unknown text {op.text_id!r}")
        if text.locked:
            raise DocumentError(f"text {op.text_id!r} is locked")
        try:
            blocks = parse_blocks(
                list(op.blocks) if op.blocks is not None else None,
                content=op.content,
            )
        except ValueError as exc:
            raise DocumentError(str(exc)) from exc
        text.blocks = blocks
        text.content = op.content if op.content else flatten_blocks(blocks)

    def _set_text_style(self, op: SetTextStyle) -> None:
        page = self._ensure_page(op.page_id)
        text = page.texts.get(op.text_id)
        if text is None:
            raise DocumentError(f"unknown text {op.text_id!r}")
        if text.locked:
            raise DocumentError(f"text {op.text_id!r} is locked")
        if op.font_size is not None:
            text.font_size = op.font_size
        if op.color is not None:
            text.color = op.color
        if op.bold is not None:
            text.bold = op.bold
        if op.italic is not None:
            text.italic = op.italic

    def _transform_text(self, op: TransformText) -> None:
        page = self._ensure_page(op.page_id)
        text = page.texts.get(op.text_id)
        if text is None:
            raise DocumentError(f"unknown text {op.text_id!r}")
        if text.locked:
            raise DocumentError(f"text {op.text_id!r} is locked")
        text.x = op.x
        text.y = op.y
        text.width = op.width
        text.height = op.height
        if op.font_size is not None:
            text.font_size = op.font_size

    def _erase_text(self, op: EraseText) -> None:
        page = self._ensure_page(op.page_id)
        if op.text_id not in page.texts:
            raise DocumentError(f"unknown text {op.text_id!r}")
        page.remove(op.text_id)

    def _set_text_lock(self, op: SetTextLock) -> None:
        page = self._ensure_page(op.page_id)
        text = page.texts.get(op.text_id)
        if text is None:
            raise DocumentError(f"unknown text {op.text_id!r}")
        text.locked = op.locked

    def _move_strokes(self, op: MoveStrokes) -> None:
        # Check every id first: a refusal leaves no stroke moved. z is kept.
        page = self._ensure_page(op.page_id)
        strokes = [self._stroke(page, sid, edit=True) for sid in op.stroke_ids]
        for stroke in strokes:
            stroke.points = [
                InkPoint(p.x + op.dx, p.y + op.dy, p.t, p.pressure) for p in stroke.points
            ]

    def _set_stroke_style(self, op: SetStrokeStyle) -> None:
        # Check every id first: a refusal leaves no stroke restyled. z is kept.
        page = self._ensure_page(op.page_id)
        strokes = [self._stroke(page, sid, edit=True) for sid in op.stroke_ids]
        for stroke in strokes:
            changes: dict[str, Any] = {
                name: getattr(op, name)
                for name in ("color", "width", "dash", "head_start", "head_end", "closed")
                if getattr(op, name) is not None
            }
            if op.fill is not None:
                changes["fill"] = None if op.fill == "none" else op.fill
            stroke.style = replace(stroke.style, **changes)

    def snapshot(self) -> DocumentSnapshot:
        """A consistent copy of the state, taken under the lock and cheap to take.

        Pages are copied (``Page.copy``: every object once, the points lists
        copied, the points shared); the journal is a tuple of immutable
        records. Everything slow (building dicts, JSON, SVG, text layout)
        reads the copy outside the lock, so a writer waits for the copy only,
        not for the serialisation.
        """
        with self._lock:
            return DocumentSnapshot(
                revision=self._revision,
                active_page_id=self._active_page_id,
                pages={pid: page.copy() for pid, page in self._pages.items()},
                history=self._history.records(self._history_save_limit),
                records=self._history.recorded_log(),
                records_save_bytes=self._records_save_bytes,
            )

    def page_snapshot(self, page_id: str | None = None) -> tuple[int, Page]:
        """``(revision, copy of one page)``, for an export that must not hold the lock."""
        with self._lock:
            return self._revision, self.page(page_id).copy()

    def pages_snapshot(self) -> tuple[int, tuple[Page, ...]]:
        """``(revision, a copy of every page in order)``, for an export of the whole board."""
        with self._lock:
            return self._revision, tuple(page.copy() for page in self._pages.values())

    def to_dict(self, *, history: bool = True, records: bool = True) -> dict[str, Any]:
        """The saved form. Built from a snapshot: the lock is held for the copy only.

        ``history`` is the compact journal (the newest ``history_save_limit``
        revisions) and, with it, ``records``: the recorded revisions and the
        before and after records of the newest (``history.save_records``). A
        snapshot message for a board client leaves both out. ``records=False``
        keeps the journal and leaves the records out: they hold what was
        erased from the board, so an export carries them only when asked.
        """
        return self.snapshot().to_dict(history=history, records=records)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Document:
        """Load a saved Document. Accepts schema v1 and v0 (and no schema, read as v0).

        v1: ``pages`` is the state and ``history`` the compact journal, both
        restored, with the ``records`` a rollback reads (dropped, never
        refused, where they do not read: ``history.load_records``). A v1 file
        that still carries ``ops`` loads the same way and
        the ops are dropped; with ops but no pages it is rebuilt by replaying
        them. After a reload ``changes_since`` and the rebase check are exact
        for a base at or after the oldest saved record's predecessor; an
        older base stays stale (see ``History.restore``).

        v0: the op log is replayed when present (as v0 did), else pages are
        read. Either way each page's draw order is then the v0 one: images,
        then text, then strokes. An id shared by two kinds is refused.
        """
        schema = data.get("schema")
        if schema is not None and schema not in (SCHEMA_ID, SCHEMA_V0):
            raise DocumentError(f"unsupported schema {schema!r}")
        is_v1 = schema == SCHEMA_ID
        ops_raw: object = data.get("ops")
        if ops_raw is None:
            ops_raw = []
        if not isinstance(ops_raw, list):
            raise DocumentError("ops must be a list")
        ops_items: list[dict[str, Any]] = []
        for item in cast("list[object]", ops_raw):
            fields = _str_keyed(item)
            if fields is None:
                raise DocumentError("ops entries must be objects")
            # A file from before the numeric bounds (apeSketch.limits) still opens.
            ops_items.append(limits.repair_numbers(fields))
        pages_raw: object = data.get("pages")

        if ops_items and not (is_v1 and pages_raw is not None):
            doc = cls()
            for item in ops_items:
                op = op_from_dict(item)
                pid = _page_of(op)
                if pid and pid not in doc._pages and not isinstance(op, PAGE_OPS):
                    # An old log drew on pages it never added (they were made on first use).
                    doc._pages[pid] = Page(page_id=pid)
                doc.apply(op)
            if not is_v1:
                for page in doc._pages.values():
                    page.restack([*page.image_order, *page.text_order, *page.stroke_order])
            # The journal starts at load: a replayed log is not this host's history.
            doc._history = History(floor=doc._revision)
            return doc

        if not isinstance(pages_raw, dict):
            raise DocumentError("document needs ops or pages")
        doc = cls()
        doc._pages = {}
        for pid, page_data in cast("dict[object, object]", pages_raw).items():
            fields = _str_keyed(page_data)
            if not isinstance(pid, str) or fields is None:
                raise DocumentError("invalid page entry")
            # A number out of range (apeSketch.limits) is pulled to its bound: an old board opens.
            fields = limits.repair_numbers(fields)
            try:
                page = Page.from_dict(fields) if is_v1 else Page.from_v0_dict(fields)
            except DocumentError:
                raise
            except (ValueError, OverflowError) as exc:
                raise DocumentError(f"page {pid!r}: {exc}") from exc
            if page.page_id != pid:
                raise DocumentError(f"page keyed {pid!r} has page_id {page.page_id!r}")
            doc._pages[pid] = page
        doc._pages = _in_page_order(doc._pages, data.get("page_order"))
        active = data.get("active_page_id", "p0")
        if not isinstance(active, str):
            raise DocumentError("active_page_id must be a string")
        if active not in doc._pages:
            raise DocumentError(f"active_page_id {active!r} missing")
        doc._active_page_id = active
        rev = data.get("revision", 0)
        if not isinstance(rev, int) or rev < 0:
            raise DocumentError("revision must be a non-negative int")
        doc._revision = rev
        # The saved ops (0.1/0.2 era) are not kept: the pages are the state.
        doc._history = History.restore(_history_records(data.get("history")), revision=rev)
        # A file from before the records (ADR 0016 A2) has none: nothing to roll back.
        doc._history.restore_recorded(load_records(data.get("records"), doc._pages, revision=rev))
        return doc

    def to_json(self, *, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> Document:
        fields = _str_keyed(json.loads(text))
        if fields is None:
            raise DocumentError("JSON root must be an object")
        return cls.from_dict(fields)

    def save(self, path: str | Path) -> None:
        """Write the document atomically and deterministically.

        A reader never sees half a file, and saving an unchanged document
        twice gives identical bytes (see ``substrate.canonical_json``). A
        document holding a non-finite number is refused, never written.
        """
        try:
            text = canonical_json(self.to_dict())
        except ValueError as exc:
            raise DocumentError(f"not saved: {exc}") from exc
        write_text_atomic(path, text)

    @classmethod
    def load(cls, path: str | Path) -> Document:
        return cls.from_json(Path(path).read_text(encoding="utf-8"))

    def to_agent_bundle(self, out_dir: str | Path, *, assets: Any | None = None) -> dict[str, Any]:
        """Write structured ink for agents (see :mod:`apeSketch.export`)."""
        from apeSketch.export import write_agent_bundle

        return write_agent_bundle(self, out_dir, assets=assets)
