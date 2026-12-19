"""Ink Document. Mutate only through Ops.

A saved v1 file is the page state plus a compact revision log (the newest
``history_save_limit`` journal records, ADR 0016 §7), not the ops: loading
restores pages and the journal. A v1 file of the 0.1/0.2 era that still
carries ``ops`` loads (the ops are ignored) and its next save drops them. v0
JSON is replayed (or its pages read) and restacked into one z-order.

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
from typing import Any, cast

from apeSketch import limits, mathrender, structure
from apeSketch.errors import BatchError, DocumentError, StaleError
from apeSketch.history import Changes, History, Revision, make_revision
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
    resolve_batch,
)
from apeSketch.substrate import canonical_json, write_text_atomic
from apeSketch.types import (
    ImageObject,
    InkPoint,
    Page,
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


def _str_keyed(value: object) -> dict[str, Any] | None:
    """A JSON object with its keys as strings; ``None`` when ``value`` is not one."""
    if not isinstance(value, dict):
        return None
    return {str(k): v for k, v in cast("dict[object, Any]", value).items()}


NOTE_MAX = 200
"""Longest batch note, in characters. A note is one line."""

HISTORY_SAVE_LIMIT = 2000
"""Journal records a save keeps (the newest). ``APESKETCH_HISTORY_LIMIT`` overrides it."""


def default_history_save_limit() -> int:
    raw = os.environ.get("APESKETCH_HISTORY_LIMIT", "").strip()
    try:
        value = int(raw)
    except ValueError:
        return HISTORY_SAVE_LIMIT
    return max(0, value)


@dataclass(frozen=True, slots=True)
class DocumentSnapshot:
    """A private copy of a Document's state; reading it needs no lock."""

    revision: int
    active_page_id: str
    pages: Mapping[str, Page]
    history: tuple[Revision, ...]

    def to_dict(self, *, history: bool = True) -> dict[str, Any]:
        data: dict[str, Any] = {
            "schema": SCHEMA_ID,
            "units": UNITS,
            "revision": self.revision,
            "active_page_id": self.active_page_id,
            "pages": {pid: page.to_dict() for pid, page in self.pages.items()},
        }
        if history:
            data["history"] = [record.to_dict() for record in self.history]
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
        # Last number handed out per actor tag for host-assigned ids.
        self._id_counters: dict[str, int] = {}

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
    def active_page_id(self) -> str:
        return self._active_page_id

    def page(self, page_id: str | None = None) -> Page:
        pid = page_id or self._active_page_id
        try:
            return self._pages[pid]
        except KeyError as exc:
            raise DocumentError(f"unknown page {pid!r}") from exc

    def pages(self) -> list[Page]:
        """Every page, in the order they were created."""
        return list(self._pages.values())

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

    def apply(self, op: Op) -> None:
        """Apply one op as one revision. Never refused as stale."""
        with self.prepare_math((op,)), self._lock, mathrender.locked():
            ids = op_ids(op, self._peek_page(getattr(op, "page_id", None)))
            self._dispatch(op)
            self._revision += 1
            author: object = getattr(op, "author", None)
            if author is None and ids.pen and ids.targets:
                # Live ink continues a stroke: the actor is whoever began it.
                stroke = self._pages[ids.page_id].get(ids.targets[0])
                author = stroke.author if stroke is not None else ""
            self._history.record(
                make_revision(
                    self._revision,
                    "op",
                    (ids,),
                    author=author if isinstance(author, str) else "",
                )
            )

    def apply_dict(self, data: dict[str, Any]) -> None:
        self.apply(op_from_dict(data))

    def may_restore(self, data: Mapping[str, Any]) -> bool:
        """Whether ``data`` only brings back an object this document erased, as it was authored.

        A person's undo re-creates what they erased with its original author,
        which may be an agent; the host refuses a person who names an agent
        author except here: a creating op whose id is not on its page now and
        that, applied to a scratch copy of the page, makes exactly the object
        that page erased (same kind, content, geometry and author; ``z`` aside).
        So the exception restores an agent's work; it never puts new words
        under an agent's name. The record goes once the id is back.
        """
        name: object = data.get("op")
        cls = REGISTRY.get(name) if isinstance(name, str) else None
        field_name = cls.footprint.creates if cls is not None else None
        if field_name is None:
            return False
        obj_id: object = data.get(field_name)
        author: object = data.get("author")
        page_id: object = data.get("page_id")
        if not isinstance(obj_id, str) or not obj_id or not isinstance(author, str):
            return False
        with self._lock:
            pid = page_id if isinstance(page_id, str) and page_id else "p0"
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
        if made is None:
            return False
        after = made.to_dict()
        return {k: v for k, v in after.items() if k != "z"} == {
            k: v for k, v in before.items() if k != "z"
        }

    def apply_batch(
        self,
        ops: Sequence[Op | Mapping[str, Any]],
        *,
        base_revision: int | None = None,
        author: str = "",
        note: str = "",
        allow_foreign: Collection[str] = (),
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
            recorded: list[OpIds] = []
            made: set[tuple[str, str]] = set()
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
                    # The journal names both.
                    recorded.append(_merged(footprints[index], now))
                    if now.created is not None:
                        made.add((now.page_id, now.created))
                    try:
                        self._dispatch(op)
                    except BatchError:
                        raise
                    except DocumentError as exc:
                        raise BatchError(str(exc), index=index) from exc
            finally:
                self._staged = None

            self._pages.update(staged)
            self._id_counters.update(counters)
            rebased = base_revision is not None and base_revision < self._revision
            self._revision += 1
            revision = make_revision(
                self._revision, "batch", recorded, author=author, note=note
            )
            self._history.record(revision)
            return BatchResult(
                revision=revision, ops=tuple(resolved), ids=assigned, rebased=rebased
            )

    def changes_since(self, rev: int) -> Changes:
        """The revisions committed after ``rev``, oldest first, and the current revision.

        The journal is in memory: it starts when this Document is made or
        loaded. ``Changes.complete`` is false when it does not reach back to
        ``rev``.
        """
        with self._lock:
            return self._history.since(rev, current=self._revision)

    def _peek_page(self, page_id: object) -> Page | None:
        """The page ``page_id`` as the current op sees it (the batch's copy), never made."""
        if not isinstance(page_id, str):
            return None
        if self._staged is not None and page_id in self._staged:
            return self._staged[page_id]
        return self._pages.get(page_id)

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

    def _ensure_page(self, page_id: str) -> Page:
        staged = self._staged
        if staged is not None:
            # Inside a batch: hand out a copy, made on first use.
            page = staged.get(page_id)
            if page is None:
                live = self._pages.get(page_id)
                page = live.copy() if live is not None else Page(page_id=page_id)
                staged[page_id] = page
            return page
        page = self._pages.get(page_id)
        if page is None:
            page = Page(page_id=page_id)
            self._pages[page_id] = page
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
            )
        )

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
            )

    def page_snapshot(self, page_id: str | None = None) -> tuple[int, Page]:
        """``(revision, copy of one page)``, for an export that must not hold the lock."""
        with self._lock:
            return self._revision, self.page(page_id).copy()

    def to_dict(self, *, history: bool = True) -> dict[str, Any]:
        """The saved form. Built from a snapshot: the lock is held for the copy only.

        ``history`` is the compact journal (the newest ``history_save_limit``
        revisions); a snapshot message for a board client leaves it out.
        """
        return self.snapshot().to_dict(history=history)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Document:
        """Load a saved Document. Accepts schema v1 and v0 (and no schema, read as v0).

        v1: ``pages`` is the state and ``history`` the compact journal, both
        restored. A v1 file that still carries ``ops`` loads the same way and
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
                doc.apply(op_from_dict(item))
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
