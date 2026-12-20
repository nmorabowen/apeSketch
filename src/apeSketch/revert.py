"""Rolling one revision back: the inverse of its records (ADR 0016 A2, spec item 2.0).

A recorded revision keeps each object it created, edited or erased as it was
before and after (``history.RevisionRecords``). Its inverse is a short list
of **inverse ops**, each putting one thing back:

``remove_object``
    Take off the page an object the revision created.
``restore_object``
    Put an object back as the revision found it: in place of the object with
    its id (an edit), or back in the stack where it was (an erase).
``restore_parts``
    For an object the revision changed only in part (a table's cell, row or
    column): put those parts back and leave the rest of the object, which
    later revisions may have written, as it is (``KindSpec.restore_parts``).
``restore_background``
    Give a page the background it had.
``restore_page`` / ``remove_page`` / ``restore_page_header``
    Make a page the revision deleted again, empty, where it was (its objects
    come back as ``restore_object``); take away a page it added (once its
    objects are gone); give a page back the name and place it had (spec
    item 17).

They are not ops of the wire vocabulary (``apeSketch.ops``): no client can
send one, because each carries a whole object state, author included. Only
``Document.revert_batch`` makes them, from records the host wrote itself, and
commits them as one new revision; history is never rewritten.

A board only knows the wire vocabulary. :func:`wire_ops` gives the registered
ops that say the same thing where there are any (a rollback that only takes
away what its revision created, the usual agent batch, is one ``erase``);
``Document.revert_batch`` proves them on a copy before it offers them
(``RevertResult.wire``). For any other rollback the host sends the boards a
``rollback`` message, never a snapshot: :func:`rollback_patch` says what the
rollback made of each page (the objects in their new state, the ids that went,
the draw order), which a board applies in place (``static/rollback.js``) as it
applies any remote change, leaving a stroke or edit in progress and the
device's undo history alone.

:func:`inverse_ops` builds the list and :func:`state_conflicts` says which of
them no longer fit the page; ``Document.revert_batch`` adds the journal's
answer (``History.touched_after``, ``History.pages_after``) and applies them.
Restoring a page to an older revision (spec item 16) is the net of those lists,
one object at a time (``apeSketch.historylog``).

**References.** An object refers to others: a frame holds its children, a
connector's or a dimension's end is bound to an object, a dimension names a
scale, a scale is bound to an image, an object is in a group. An erase lets
those go as it happens (the frame forgets the child, the end is freed where it
was). A rollback cannot: the object it brings back was not on the page when
its child was erased or taken into another frame, or when the shape its end
was bound to went. So a rollback **never brings back a reference that no
longer holds**; it refuses, as a conflict, naming what the reference is to
(:func:`reference_conflicts`). The rule is the same for every kind:

- a frame comes back only while each child it held is on the page, in no
  other frame, and (the journal's answer) unchanged since the frame let it go;
- a connector, a dimension or a scale comes back only while what it was
  bound to is on the page and can still take it (a scale needs an image that
  has no other scale, a dimension's ``scale_id`` a scale);
- an object comes back into its group only while the group's id is not an
  object's.

Rolling the later revision back first (newest first) clears each of them. An
answer's ``answer_of`` is not such a reference: it may name a question that
is not on the page (``kinds/question.py``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

from apeSketch.errors import DocumentError
from apeSketch.history import (
    ObjectRecord,
    PageHeader,
    PageRecord,
    Revision,
    RevisionRecords,
    record_copy,
)
from apeSketch.kinds import PageObject, kind_specs, spec_of
from apeSketch.kinds import connector as ck
from apeSketch.kinds import dimension as dk
from apeSketch.kinds.image import ImageObject
from apeSketch.kinds.scale import ScaleObject
from apeSketch.ops._base import PART_SEP
from apeSketch.ops.page import SetBackground
from apeSketch.ops.structure import Erase
from apeSketch.types import Page


def same_state(now: PageObject, then: PageObject) -> bool:
    """Whether ``now`` is ``then`` but for ``z`` (restacking others renumbers it)."""
    if now == then:
        return True
    if type(now) is not type(then):
        return False
    copy = then.copy()
    copy.z = now.z
    return copy == now


def _index_above(page: Page, order: list[str], above: str | None, z: int) -> int:
    """Where in ``order`` an object goes that sat directly above ``above`` with stacking key ``z``.

    Directly above ``above`` while it is on the page; at the bottom when it sat
    on nothing; else, its neighbour being gone, under the first object whose z
    is higher (exact until someone restacks the page).
    """
    if above is None:
        return 0
    if above in order:
        return order.index(above) + 1
    for index, oid in enumerate(order):
        obj = page.get(oid)
        if obj is not None and obj.z > z:
            return index
    return len(order)


@dataclass(frozen=True, slots=True)
class RemoveObject:
    """Take ``object_id`` off the page: the revision created it."""

    kind: ClassVar[str] = "remove_object"

    page_id: str
    object_id: str
    expected: PageObject
    """The object as the revision left it: what must still be there."""

    def apply(self, page: Page) -> None:
        page.remove(self.object_id, force=True)

    def to_dict(self) -> dict[str, Any]:
        return {"op": self.kind, "page_id": self.page_id, "id": self.object_id}


@dataclass(frozen=True, slots=True)
class RestoreObject:
    """Put ``state`` back on the page: over the object with its id, or back in the stack."""

    kind: ClassVar[str] = "restore_object"

    page_id: str
    state: PageObject
    above: str | None = None
    """The id it sat directly above (``None``: the bottom of the stack)."""
    moved: bool = False
    """The revision changed its place in the stack: it goes back above ``above``."""
    expected: PageObject | None = None
    """The object as the revision left it (``None``: it erased it, and the id must be free)."""

    @property
    def object_id(self) -> str:
        return self.state.id

    def apply(self, page: Page) -> None:
        obj = record_copy(self.state)
        if page.get(obj.id) is None:
            page.place(obj, _index_above(page, page.z_order, self.above, self.state.z))
            return
        page.swap(obj)
        if self.moved:
            rest = [oid for oid in page.z_order if oid != obj.id]
            page.shift(obj.id, _index_above(page, rest, self.above, self.state.z))

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "op": self.kind,
            "page_id": self.page_id,
            "object": self.state.to_dict(),
            "above": self.above,
        }
        if self.moved:
            out["moved"] = True
        return out


@dataclass(frozen=True, slots=True)
class RestoreParts:
    """Put ``parts`` of ``object_id`` back as ``source`` has them; the rest stays."""

    kind: ClassVar[str] = "restore_parts"

    page_id: str
    object_id: str
    parts: tuple[str, ...]
    source: PageObject
    """The whole object as the revision found it; only ``parts`` of it are read."""

    def apply(self, page: Page) -> None:
        obj = page.get(self.object_id)
        if obj is None:
            raise DocumentError(f"unknown object {self.object_id!r} on page {page.page_id!r}")
        self.apply_to(obj)

    def apply_to(self, obj: PageObject) -> None:
        """Put the parts back in ``obj`` (the object on the page, or a copy to try it on)."""
        hook = spec_of(obj).restore_parts
        if hook is None or type(obj) is not type(self.source):
            raise DocumentError(f"{obj.kind} {self.object_id!r} cannot be rolled back in part")
        try:
            hook(obj, self.source, self.parts)
        except ValueError as exc:
            raise DocumentError(f"{obj.kind} {self.object_id!r}: {exc}") from exc

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.kind,
            "page_id": self.page_id,
            "id": self.object_id,
            "parts": list(self.parts),
            "object": self.source.to_dict(),
        }


@dataclass(frozen=True, slots=True)
class RestoreBackground:
    """Give the page the background it had."""

    kind: ClassVar[str] = "restore_background"

    page_id: str
    color: str
    expected: str
    """The background the revision set: what the page must still have."""

    def apply(self, page: Page) -> None:
        page.background = self.color

    def to_dict(self) -> dict[str, Any]:
        return {"op": self.kind, "page_id": self.page_id, "color": self.color}


def page_index(order: Sequence[str], after_page: str | None, index: int) -> int:
    """Where in the page ``order`` a page goes back: after ``after_page``, else at ``index``."""
    if after_page is None:
        return 0
    if after_page in order:
        return list(order).index(after_page) + 1
    return min(index, len(order))


@dataclass(frozen=True, slots=True)
class RestorePage:
    """Make the page the revision deleted again, empty, where it was in the order."""

    kind: ClassVar[str] = "restore_page"

    page_id: str
    header: PageHeader
    after_page: str | None = None
    index: int = 0

    def make(self) -> Page:
        return Page(
            page_id=self.page_id,
            name=self.header.name,
            width=self.header.width,
            height=self.header.height,
            background=self.header.background,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.kind,
            "page_id": self.page_id,
            "page": self.header.to_dict(),
            "after_page": self.after_page,
        }


@dataclass(frozen=True, slots=True)
class RemovePage:
    """Take away the page the revision added; its objects go first (``remove_object``)."""

    kind: ClassVar[str] = "remove_page"

    page_id: str
    expected: PageHeader
    """The page as the revision left it: what must still be there."""

    def to_dict(self) -> dict[str, Any]:
        return {"op": self.kind, "page_id": self.page_id}


@dataclass(frozen=True, slots=True)
class RestorePageHeader:
    """Give the page the name it had and, when the revision moved it, its place."""

    kind: ClassVar[str] = "restore_page_header"

    page_id: str
    name: str
    expected: str
    """The name the revision left: what the page must still have."""
    after_page: str | None = None
    index: int = 0
    moved: bool = False

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"op": self.kind, "page_id": self.page_id, "name": self.name}
        if self.moved:
            out["after_page"] = self.after_page
        return out


PageInverse = RestorePage | RemovePage | RestorePageHeader
PAGE_INVERSES = (RestorePage, RemovePage, RestorePageHeader)

ObjectInverse = RemoveObject | RestoreObject | RestoreParts | RestoreBackground
OBJECT_INVERSES = (RemoveObject, RestoreObject, RestoreParts, RestoreBackground)

InverseOp = ObjectInverse | PageInverse


def _page_inverses(
    pages: Mapping[str, PageRecord],
) -> tuple[list[InverseOp], list[InverseOp], list[InverseOp]]:
    """The page ops that undo ``pages``: (pages made again, headers, pages removed)."""
    made: list[InverseOp] = []
    headers: list[InverseOp] = []
    removed: list[InverseOp] = []
    for page_id, record in pages.items():
        if record.before is None:
            if record.after is not None:
                removed.append(RemovePage(page_id, record.after))
        elif record.after is None:
            made.append(RestorePage(page_id, record.before, record.after_page, record.index))
        else:
            headers.append(
                RestorePageHeader(
                    page_id,
                    record.before.name,
                    record.after.name,
                    record.after_page,
                    record.index,
                    record.moved,
                )
            )
    # A page goes back where it was: those that were earlier in the order first.
    made.sort(key=lambda op: op.index if isinstance(op, RestorePage) else 0)
    return made, headers, removed


def _parts_of(obj_id: str, record: ObjectRecord, touched: tuple[str, ...]) -> tuple[str, ...]:
    """The parts of ``obj_id`` a revision wrote, when it wrote nothing but parts of it."""
    before, after = record.before, record.after
    if before is None or after is None or obj_id in touched or type(before) is not type(after):
        return ()
    if spec_of(before).restore_parts is None:
        return ()
    prefix = obj_id + PART_SEP
    return tuple(name[len(prefix) :] for name in touched if name.startswith(prefix))


def inverse_ops(revision: Revision, records: RevisionRecords) -> tuple[InverseOp, ...]:
    """The ops that undo ``revision``, in the order they apply.

    Per page: what it created goes first, then what it edited or erased comes
    back bottom of the stack first (so each object finds the one it sat on),
    then the parts of objects it changed in part, then the background. A page
    it deleted is made again before anything goes back on it, a page it
    renamed or moved gets its name and place back after, and a page it added
    is taken away last, once its objects are gone.
    """
    made, headers, removed = _page_inverses(records.pages)
    out: list[InverseOp] = [*made]
    for page_id, objects in records.objects.items():
        touched = revision.touched.get(page_id, ())
        removes: list[InverseOp] = []
        restores: list[RestoreObject] = []
        partial: list[InverseOp] = []
        for obj_id, record in objects.items():
            before = record.before
            if before is None:
                if record.after is not None:
                    removes.append(RemoveObject(page_id, obj_id, record.after))
                continue
            parts = _parts_of(obj_id, record, touched)
            if parts:
                partial.append(RestoreParts(page_id, obj_id, parts, before))
            else:
                restores.append(
                    RestoreObject(page_id, before, record.above, record.moved, record.after)
                )
        restores.sort(key=lambda op: op.state.z)
        out.extend((*removes, *restores, *partial))
    for page_id, (before_color, after_color) in records.backgrounds.items():
        out.append(RestoreBackground(page_id, before_color, after_color))
    out.extend((*headers, *removed))
    return tuple(out)


def wire_ops(ops: tuple[InverseOp, ...]) -> tuple[Erase | SetBackground, ...] | None:
    """Registered ops that should make the same change as ``ops``, or ``None`` when none do.

    Only a rollback that takes objects away and sets backgrounds has them: one
    ``erase`` per page, one ``set_background`` per page. The caller proves the
    result equal before trusting it (``Document.revert_batch``): an ``erase``
    refuses a locked object, and a restored object has no wire op at all.
    """
    gone: dict[str, list[str]] = {}
    out: list[Erase | SetBackground] = []
    backgrounds: list[SetBackground] = []
    for op in ops:
        if isinstance(op, RemoveObject):
            gone.setdefault(op.page_id, []).append(op.object_id)
        elif isinstance(op, RestoreBackground):
            backgrounds.append(SetBackground(color=op.color, page_id=op.page_id))
        else:
            return None
    try:
        out.extend(Erase(ids=tuple(ids), page_id=page_id) for page_id, ids in gone.items())
    except DocumentError:
        return None
    return (*out, *backgrounds)


def rollback_patch(
    before: Mapping[str, Page],
    after: Mapping[str, Page],
    changed: Mapping[str, Sequence[str]],
) -> tuple[dict[str, Any], ...]:
    """What a rollback made of each page it changed, as a board applies it.

    ``before`` holds the pages as they were, ``after`` the pages the rollback
    left, and ``changed`` the ids it changed per page (the objects its inverse
    ops wrote, and those that came along: a frame letting go of a child, a
    connector freed). One entry per page that differs, ``{"page_id", ...}``
    with, as they apply:

    ``set``
        ``{id: object}``, each object as saved (``to_dict``), in the state the
        rollback left it. A board puts it in the place of the object it has.
    ``remove``
        The ids that are no longer on the page.
    ``z_order``
        The page's draw order, when the rollback changed it, and ``z``: the
        stacking key of every object *not* in ``set`` that the rollback
        renumbered.
    ``background``
        The page's background, when the rollback changed it.

    The patch is built from the result, not from the inverse ops, so a board
    needs no rule of its own for putting a table's row back or an object back
    in a group: the host has already done it.
    """
    out: list[dict[str, Any]] = []
    for page_id, page in after.items():
        was = before.get(page_id)
        entry: dict[str, Any] = {"page_id": page_id}
        put: dict[str, Any] = {}
        gone: list[str] = []
        for obj_id in changed.get(page_id, ()):
            obj = page.get(obj_id)
            if obj is None:
                gone.append(obj_id)
            else:
                put[obj_id] = obj.to_dict()
        if put:
            entry["set"] = put
        if gone:
            entry["remove"] = gone
        if was is None or was.z_order != page.z_order:
            entry["z_order"] = list(page.z_order)
            moved: dict[str, int] = {}
            for obj_id in page.z_order:
                if obj_id in put:
                    continue
                obj = page.get(obj_id)
                old = was.get(obj_id) if was is not None else None
                if obj is not None and (old is None or old.z != obj.z):
                    moved[obj_id] = obj.z
            if moved:
                entry["z"] = moved
        if was is None or was.background != page.background:
            entry["background"] = page.background
        if len(entry) > 1:
            out.append(entry)
    return tuple(out)


def state_conflicts(
    ops: tuple[InverseOp, ...], pages: Mapping[str, Page]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(ids, pages)`` of the inverse ops that no longer fit the pages as they are.

    An object the revision left must still be as it left it (``z`` aside), and
    one it erased must still be gone; a background must still be the one it
    set. Objects rolled back in part are judged by the journal alone. Both
    empty means every op applies to exactly what its revision left behind.
    """
    changed: dict[str, None] = {}
    whole: dict[str, None] = {}
    for op in ops:
        if isinstance(op, PAGE_INVERSES):
            continue  # page_conflicts
        page = pages.get(op.page_id)
        if isinstance(op, RestoreBackground):
            if page is None or page.background != op.expected:
                whole[op.page_id] = None
            continue
        now = page.get(op.object_id) if page is not None else None
        if isinstance(op, RestoreParts):
            if now is None:
                changed[op.object_id] = None
            continue
        expected = op.expected
        if expected is None:
            if now is not None:
                changed[op.object_id] = None
        elif now is None or not same_state(now, expected):
            changed[op.object_id] = None
    return tuple(changed), tuple(whole)


def page_conflicts(
    ops: tuple[InverseOp, ...], pages: Mapping[str, Page]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(ids, pages)`` that keep the page ops of a rollback from applying to the pages now.

    A page the revision deleted must still be gone, one it renamed or moved
    must still be there with the name it left, and one it added must still be
    as it left it (name, size, background) and hold nothing but what the
    rollback takes away: an object someone put on it since is named in ``ids``.
    """
    changed: dict[str, None] = {}
    whole: dict[str, None] = {}
    going: dict[str, set[str]] = {}
    for op in ops:
        if isinstance(op, RemoveObject):
            going.setdefault(op.page_id, set()).add(op.object_id)
    for op in ops:
        page = pages.get(op.page_id)
        if isinstance(op, RestorePage):
            if page is not None:
                whole[op.page_id] = None
        elif isinstance(op, RestorePageHeader):
            if page is None or page.name != op.expected:
                whole[op.page_id] = None
        elif isinstance(op, RemovePage):
            if page is None or PageHeader.of(page) != op.expected:
                whole[op.page_id] = None
                continue
            left = going.get(op.page_id, set())
            changed.update(dict.fromkeys(oid for oid in page.z_order if oid not in left))
    return tuple(changed), tuple(whole)


# ---------------------------------------------------------------- references


class _After:
    """One page as a rollback would leave it, read without applying anything."""

    def __init__(self, page: Page | None) -> None:
        self.page = page
        self.gone: set[str] = set()
        self.back: dict[str, PageObject] = {}

    def get(self, obj_id: str) -> PageObject | None:
        found = self.back.get(obj_id)
        if found is not None:
            return found
        if self.page is None or obj_id in self.gone:
            return None
        return self.page.get(obj_id)

    def objects(self, hook: str) -> list[PageObject]:
        """Every object whose kind has the ``KindSpec`` hook ``hook`` (``children``)."""
        out: list[PageObject] = [
            obj for obj in self.back.values() if getattr(spec_of(obj), hook) is not None
        ]
        if self.page is None:
            return out
        for spec in kind_specs():
            if getattr(spec, hook) is None:
                continue
            for obj_id, obj in self.page.by_kind[spec.name].items():
                if obj_id not in self.gone and obj_id not in self.back:
                    out.append(obj)
        return out


def _children(obj: PageObject) -> tuple[str, ...]:
    hook = spec_of(obj).children
    return hook(obj) if hook is not None else ()


def _reaches(after: _After, start: str, target: str) -> bool:
    """Whether ``start`` holds ``target`` through frames, at any depth."""
    todo, seen = [start], {start}
    while todo:
        obj = after.get(todo.pop())
        for child in _children(obj) if obj is not None else ():
            if child == target:
                return True
            if child not in seen:
                seen.add(child)
                todo.append(child)
    return False


def _cannot_bind(state: PageObject, bound: str, target: PageObject, after: _After) -> str | None:
    """Why ``state`` cannot be bound to ``target`` (the rules of the ops that bind), or ``None``."""
    if isinstance(state, ck.ConnectorObject):
        return ck.bindable(target)
    if isinstance(state, dk.DimensionObject):
        if state.scale_id == bound and not isinstance(target, ScaleObject):
            return "a dimension names a scale"
        if any(end.object_id == bound for _, end in state.ends()):
            return dk.bindable(target)
        return None
    if isinstance(state, ScaleObject):
        if not isinstance(target, ImageObject):
            return "a scale binds to an image"
        for other in after.objects("binds"):
            if (
                isinstance(other, ScaleObject)
                and other.id != state.id
                and other.image_id == bound
            ):
                return f"scale {other.id!r} is its scale now"
    return None


def reference_conflicts(
    ops: Sequence[InverseOp], pages: Mapping[str, Page]
) -> dict[str, str]:
    """``{id: why}``: what the objects ``ops`` bring back refer to that no longer holds.

    Read from the pages as they are and from the ops alone (nothing is
    applied): the page each restored object would land on is the page now,
    less what the ops take away, with the objects they bring back in the
    state they bring. The id named is the one referred to (the child, the
    bound object, the group), which is what stands in the way; ``why`` is a
    clause for the refusal. Empty when every reference holds (the module
    docstring has the rule).
    """
    views: dict[str, _After] = {}
    for op in ops:
        if isinstance(op, (RemoveObject, RestoreObject)):
            after = views.get(op.page_id)
            if after is None:
                after = views[op.page_id] = _After(pages.get(op.page_id))
            if isinstance(op, RemoveObject):
                after.gone.add(op.object_id)
            else:
                after.back[op.object_id] = op.state
    out: dict[str, str] = {}
    for after in views.values():
        holder_of: dict[str, list[str]] | None = None
        for obj_id, state in after.back.items():
            label = f"{state.kind} {obj_id!r}"
            spec = spec_of(state)
            group = state.group_id
            if group is not None and after.get(group) is not None:
                out.setdefault(group, f"{label} was in group {group!r}, which is an object now")
            for child in _children(state):
                why = ""
                if after.get(child) is None:
                    why = "is no longer on the page"
                else:
                    if holder_of is None:
                        holder_of = {}
                        for holder in after.objects("children"):
                            for held in _children(holder):
                                holder_of.setdefault(held, []).append(holder.id)
                    others = [name for name in holder_of.get(child, ()) if name != obj_id]
                    if others:
                        why = f"is in {others[0]!r} now"
                    elif child == obj_id or _reaches(after, child, obj_id):
                        why = "holds it now"
                if why:
                    out.setdefault(child, f"{label} held {child!r}, which {why}")
            if spec.binds is None:
                continue
            for bound in spec.binds(state):
                target = after.get(bound)
                if target is None:
                    out.setdefault(
                        bound, f"{label} was bound to {bound!r}, which is no longer on the page"
                    )
                    continue
                why = _cannot_bind(state, bound, target, after)
                if why is not None:
                    out.setdefault(bound, f"{label} was bound to {target.kind} {bound!r}: {why}")
    return out
