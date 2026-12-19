"""Structure ops on objects of any kind: move, erase, reorder, lock, group (spec item 10).

These ops name objects by id whatever their kind, and a group id stands for
every member of the group (``apeSketch.structure``). They reach each kind only
through the kind registry, so a kind added later (shapes, connectors, tables)
is moved, erased, restacked, locked and grouped with no change here.

Locks: ``move`` and ``erase`` refuse a locked object (and a locked object a
moved frame or group carries); ``erase`` also refuses a child of a locked
frame; ``set_lock``, ``reorder``, ``group`` and ``ungroup`` work on locked
objects.

Groups in footprints: a group is not an object, but its id is journaled as a
touched pseudo-id by ``group`` and ``ungroup``, and every op here that acts on
group members names their groups too (``expand``). A batch based on a revision
before someone joined or left the group is then stale (ADR 0016 §9).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar, cast

from apeSketch import structure
from apeSketch.errors import DocumentError
from apeSketch.limits import COORD_MAX
from apeSketch.ops._base import Footprint, finite, register, require_id, require_str
from apeSketch.types import Page, PageObject


def _ids_field(data: dict[str, Any], key: str = "ids") -> tuple[str, ...]:
    raw = data.get(key)
    if not isinstance(raw, list):
        raise DocumentError(f"{key} must be a list of ids")
    ids: list[str] = []
    for item in cast("list[object]", raw):
        if not isinstance(item, str):
            raise DocumentError(f"{key} must be a list of ids")
        ids.append(item)
    return tuple(ids)


def _require_ids(name: str, ids: tuple[str, ...]) -> tuple[str, ...]:
    if not ids:
        raise DocumentError(f"{name} must name at least one object")
    return tuple(require_id(name, item) for item in ids)


def _number(data: dict[str, Any], key: str) -> float:
    return finite(key, data.get(key))


def _with_groups(page: Page, ids: list[str]) -> tuple[str, ...]:
    """``ids`` and then the groups they are in (pseudo-ids, for staleness)."""
    return (*ids, *(gid for gid in structure.groups_of(page, ids) if gid not in ids))


@register
@dataclass(frozen=True, slots=True)
class Move:
    """Translate objects of any kind by ``(dx, dy)``, with everything they carry.

    A frame carries its children, an object in a group brings its whole group,
    and a group id stands for its members. All or nothing: an unknown id, or a
    locked object anywhere in what moves, refuses the op. z is kept.
    """

    kind: ClassVar[str] = "move"
    footprint: ClassVar[Footprint] = Footprint(targets=("ids",))

    ids: tuple[str, ...]
    dx: float
    dy: float
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "ids", _require_ids("ids", tuple(self.ids)))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        object.__setattr__(self, "dx", finite("dx", self.dx))
        object.__setattr__(self, "dy", finite("dy", self.dy))

    def expand(self, page: Page) -> tuple[str, ...]:
        return _with_groups(page, structure.carried(page, self.ids))

    def apply(self, page: Page) -> None:
        moving = structure.carried(page, self.ids)
        structure.refuse_locked(page, moving, "moving it needs it unlocked")
        objs = [page.get(oid) for oid in moving]
        for obj in objs:
            assert obj is not None
            _refuse_out_of_range(obj, self.dx, self.dy)
        for obj in objs:
            assert obj is not None
            structure.translate(obj, self.dx, self.dy)

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.kind,
            "ids": list(self.ids),
            "dx": self.dx,
            "dy": self.dy,
            "page_id": self.page_id,
        }

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> Move:
        return cls(
            ids=_ids_field(data),
            dx=_number(data, "dx"),
            dy=_number(data, "dy"),
            page_id=page_id,
        )


@register
@dataclass(frozen=True, slots=True)
class Erase:
    """Erase objects of any kind. A group id erases every member; a frame id the frame alone.

    The children of an erased frame stay on the page (``erase_frame`` with
    ``children`` erases them too). A locked object, or a child of a locked
    frame, refuses the op.
    """

    kind: ClassVar[str] = "erase"
    footprint: ClassVar[Footprint] = Footprint(targets=("ids",), erases=True)

    ids: tuple[str, ...]
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "ids", _require_ids("ids", tuple(self.ids)))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))

    def expand(self, page: Page) -> tuple[str, ...]:
        return _with_groups(page, structure.resolve_ids(page, self.ids))

    def apply(self, page: Page) -> None:
        targets = structure.resolve_ids(page, self.ids)
        structure.refuse_locked(page, targets, "erasing it needs it unlocked")
        structure.refuse_locked_holders(page, targets)
        for oid in targets:
            page.remove(oid)

    def to_dict(self) -> dict[str, Any]:
        return {"op": self.kind, "ids": list(self.ids), "page_id": self.page_id}

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> Erase:
        return cls(ids=_ids_field(data), page_id=page_id)


@register
@dataclass(frozen=True, slots=True)
class Reorder:
    """Restack objects on the page's single ``z_order``.

    ``to`` is ``front``, ``back``, ``forward``, ``backward`` or an int (the
    index the lowest selected object gets); ``above`` puts the objects directly
    above another one instead. Exactly one of the two. The selected objects
    keep their order relative to each other (``structure.reorder``).
    """

    kind: ClassVar[str] = "reorder"
    footprint: ClassVar[Footprint] = Footprint(targets=("ids",), edits=(), refs=("above",))

    ids: tuple[str, ...]
    to: str | int | None = None
    above: str | None = None
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "ids", _require_ids("ids", tuple(self.ids)))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        if (self.to is None) == (self.above is None):
            raise DocumentError("reorder needs exactly one of to and above")
        if self.above is not None:
            object.__setattr__(self, "above", require_id("above", self.above))
        if isinstance(self.to, bool) or (
            isinstance(self.to, str) and self.to not in structure.REORDER_TARGETS
        ):
            raise DocumentError(
                f"reorder: to must be one of {', '.join(structure.REORDER_TARGETS)} or an int"
            )
        if isinstance(self.to, int) and self.to < 0:
            raise DocumentError("reorder: an index must not be negative")

    def expand(self, page: Page) -> tuple[str, ...]:
        return _with_groups(page, structure.resolve_ids(page, self.ids))

    def apply(self, page: Page) -> None:
        targets = structure.resolve_ids(page, self.ids)
        structure.reorder(page, targets, to=self.to, above=self.above)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"op": self.kind, "ids": list(self.ids)}
        if self.to is not None:
            out["to"] = self.to
        if self.above is not None:
            out["above"] = self.above
        out["page_id"] = self.page_id
        return out

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> Reorder:
        to = data.get("to")
        above = data.get("above")
        if to is not None and (isinstance(to, bool) or not isinstance(to, (str, int))):
            raise DocumentError("to must be a string or an int")
        if above is not None and not isinstance(above, str):
            raise DocumentError("above must be a string")
        return cls(ids=_ids_field(data), to=to, above=above, page_id=page_id)


@register
@dataclass(frozen=True, slots=True)
class SetLock:
    """Lock or unlock objects of any kind (a group id: every member).

    A locked object refuses every op that moves, resizes, restyles, edits or
    erases it, from any author, until a ``set_lock`` unlocks it (in the same
    batch is fine). ``set_image_lock`` and ``set_text_lock`` are its aliases.
    """

    kind: ClassVar[str] = "set_lock"
    footprint: ClassVar[Footprint] = Footprint(targets=("ids",), edits=())

    ids: tuple[str, ...]
    locked: bool
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "ids", _require_ids("ids", tuple(self.ids)))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))

    def expand(self, page: Page) -> tuple[str, ...]:
        return _with_groups(page, structure.resolve_ids(page, self.ids))

    def apply(self, page: Page) -> None:
        for oid in structure.resolve_ids(page, self.ids):
            obj = page.get(oid)
            assert obj is not None
            obj.locked = self.locked

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.kind,
            "ids": list(self.ids),
            "locked": self.locked,
            "page_id": self.page_id,
        }

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> SetLock:
        locked = data.get("locked")
        if not isinstance(locked, bool):
            raise DocumentError("locked must be a bool")
        return cls(ids=_ids_field(data), locked=locked, page_id=page_id)


@register
@dataclass(frozen=True, slots=True)
class Group:
    """Put objects in group ``group_id`` (a new group, or one that exists: they join it).

    ``group_id`` ``""`` in a batch gets a host-assigned id. Groups do not nest:
    an object already in another group, or a group id among ``ids``, refuses
    the op; ungroup first. A group is selected, moved, locked and erased as one.

    Joining a group that exists touches its members (they move with the new
    one from now on): they are in the footprint, so an agent joining another
    actor's group needs their ids in ``allow_foreign``.
    """

    kind: ClassVar[str] = "group"
    footprint: ClassVar[Footprint] = Footprint(creates="group_id", targets=("ids",), edits=())

    group_id: str
    ids: tuple[str, ...]
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "group_id", require_id("group_id", self.group_id))
        object.__setattr__(self, "ids", _require_ids("ids", tuple(self.ids)))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))

    def expand(self, page: Page) -> tuple[str, ...]:
        members = structure.group_members(page, self.group_id)
        if not members or page.get(self.group_id) is not None:
            return ()
        return (self.group_id, *members)

    def apply(self, page: Page) -> None:
        if page.get(self.group_id) is not None:
            raise DocumentError(f"group id {self.group_id!r} is an object id on this page")
        objs: list[PageObject] = []
        for oid in dict.fromkeys(self.ids):
            obj = page.get(oid)
            if obj is None:
                if structure.is_group(page, oid):
                    raise DocumentError(f"groups do not nest: {oid!r} is a group; ungroup it first")
                raise DocumentError(f"unknown object {oid!r} on page {page.page_id!r}")
            if obj.group_id is not None and obj.group_id != self.group_id:
                raise DocumentError(
                    f"groups do not nest: {oid!r} is in group {obj.group_id!r}; ungroup it first"
                )
            objs.append(obj)
        for obj in objs:
            obj.group_id = self.group_id

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.kind,
            "group_id": self.group_id,
            "ids": list(self.ids),
            "page_id": self.page_id,
        }

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> Group:
        return cls(group_id=require_str(data, "group_id"), ids=_ids_field(data), page_id=page_id)


@register
@dataclass(frozen=True, slots=True)
class Ungroup:
    """Take objects out of their group: a group id dissolves the group, an object id leaves.

    An object in no group is left as it is; an unknown id refuses the op.
    """

    kind: ClassVar[str] = "ungroup"
    footprint: ClassVar[Footprint] = Footprint(targets=("ids",), edits=())

    ids: tuple[str, ...]
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "ids", _require_ids("ids", tuple(self.ids)))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))

    def expand(self, page: Page) -> tuple[str, ...]:
        return _with_groups(page, structure.resolve_ids(page, self.ids))

    def apply(self, page: Page) -> None:
        for oid in structure.resolve_ids(page, self.ids):
            obj = page.get(oid)
            assert obj is not None
            obj.group_id = None

    def to_dict(self) -> dict[str, Any]:
        return {"op": self.kind, "ids": list(self.ids), "page_id": self.page_id}

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> Ungroup:
        return cls(ids=_ids_field(data), page_id=page_id)


def _refuse_out_of_range(obj: PageObject, dx: float, dy: float) -> None:
    """Refuse a move that would put a coordinate of ``obj`` past ``COORD_MAX``.

    Before anything moves, so the op stays all or nothing. A load clamps such a
    coordinate (``limits.repair_numbers``), so a file saved after it would come
    back different; refusing keeps the board and its file the same.
    """

    def walk(value: object, key: str = "") -> None:
        if isinstance(value, dict):
            for k, v in cast("dict[str, object]", value).items():
                walk(v, k)
        elif isinstance(value, list):
            items = cast("list[object]", value)
            if key == "points":
                for point in items:
                    if isinstance(point, list) and len(cast("list[object]", point)) >= 2:
                        pair = cast("list[object]", point)
                        check(pair[0], dx)
                        check(pair[1], dy)
            else:
                for v in items:
                    walk(v, key)
        elif key == "x":
            check(value, dx)
        elif key == "y":
            check(value, dy)

    def check(value: object, delta: float) -> None:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if abs(float(value) + delta) > COORD_MAX:
                raise DocumentError(
                    f"moving {obj.kind} {obj.id!r} by ({dx:g}, {dy:g}) would put it past "
                    f"the coordinate limit of +/-{COORD_MAX:g}"
                )

    walk(obj.to_dict())
