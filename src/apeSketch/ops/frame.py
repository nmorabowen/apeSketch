"""Frame ops: titled regions that hold other objects (spec item 10, ``kinds/frame.py``).

Membership is explicit: ``add_frame`` names the children, ``set_frame`` adds
and removes them. An object is in one frame at most; adding it to a frame
takes it out of the one it was in (that frame is part of the op's footprint,
and a locked one refuses: a locked frame's lock protects its membership).
Moving a frame with its children is the generic ``move`` op; ``set_frame``
geometry reshapes the frame alone.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, cast

from apeSketch import structure
from apeSketch.errors import DocumentError
from apeSketch.kinds.frame import FrameObject
from apeSketch.ops._base import Footprint, finite, register, require_id, require_str
from apeSketch.types import Page


def _frame(page: Page, frame_id: str) -> FrameObject:
    frame = page.of_kind(FrameObject).get(frame_id)
    if frame is None:
        raise DocumentError(f"unknown frame {frame_id!r}")
    return frame


def _optional_number(data: dict[str, Any], key: str) -> float | None:
    value = data.get(key)
    if value is None:
        return None
    return finite(key, value)


def _finite_or_none(name: str, value: float | None) -> float | None:
    return None if value is None else finite(name, value)


def _id_list(data: dict[str, Any], key: str) -> tuple[str, ...]:
    raw = data.get(key, [])
    if not isinstance(raw, list):
        raise DocumentError(f"{key} must be a list of ids")
    ids: list[str] = []
    for item in cast("list[object]", raw):
        if not isinstance(item, str):
            raise DocumentError(f"{key} must be a list of ids")
        ids.append(item)
    return tuple(ids)


def _old_frames(page: Page, ids: Sequence[str], frame_id: str) -> tuple[str, ...]:
    """The frames other than ``frame_id`` that hold any of ``ids`` now."""
    out: dict[str, None] = {}
    for oid in ids:
        holder = structure.container_of(page, oid)
        if holder is not None and holder.id != frame_id:
            out[holder.id] = None
    return tuple(out)


def _adopt(page: Page, frame: FrameObject, ids: Sequence[str]) -> None:
    """Make ``ids`` children of ``frame``, taking each out of the frame it was in."""
    for oid in ids:
        obj = page.get(oid)
        if obj is None:
            raise DocumentError(f"unknown object {oid!r} on page {page.page_id!r}")
        if oid == frame.frame_id or frame.frame_id in structure.descendants(page, oid):
            raise DocumentError(f"frame {frame.frame_id!r} cannot hold {oid!r}: it holds the frame")
    for oid in ids:
        holder = structure.container_of(page, oid)
        if holder is not None and holder is not frame and holder.locked:
            raise DocumentError(
                f"{holder.kind} {holder.id!r} is locked and holds {oid!r} "
                "(unlock the frame to take it out)"
            )
    for oid in ids:
        holder = structure.container_of(page, oid)
        if holder is frame:
            continue
        if isinstance(holder, FrameObject):
            holder.children.remove(oid)
        frame.children.append(oid)


@register
@dataclass(frozen=True, slots=True)
class AddFrame:
    """Place a frame. With ``children`` it goes directly below the lowest of them.

    Without children it goes on top of the stack, like any new object.
    """

    kind: ClassVar[str] = "add_frame"
    footprint: ClassVar[Footprint] = Footprint(
        creates="frame_id", targets=("children",), edits=(), edits_expanded=True
    )

    frame_id: str
    x: float
    y: float
    width: float
    height: float
    title: str = ""
    collapsed: bool = False
    children: tuple[str, ...] = ()
    author: str = ""
    layer: str = "frames"
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "frame_id", require_id("frame_id", self.frame_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        object.__setattr__(self, "layer", self.layer.strip() or "frames")
        object.__setattr__(self, "children", tuple(dict.fromkeys(self.children)))
        for name in ("x", "y", "width", "height"):
            object.__setattr__(self, name, finite(name, getattr(self, name)))
        if self.width <= 0 or self.height <= 0:
            raise DocumentError("frame width/height must be positive")

    def expand(self, page: Page) -> tuple[str, ...]:
        return _old_frames(page, self.children, self.frame_id)

    def apply(self, page: Page) -> None:
        frame = FrameObject(
            frame_id=self.frame_id,
            x=self.x,
            y=self.y,
            width=self.width,
            height=self.height,
            title=self.title,
            collapsed=self.collapsed,
            author=self.author,
            layer=self.layer,
        )
        for oid in self.children:
            if page.get(oid) is None:
                raise DocumentError(f"unknown object {oid!r} on page {page.page_id!r}")
        page.add(frame)
        _adopt(page, frame, self.children)
        if self.children:
            lowest = min(page.z_order.index(oid) for oid in self.children)
            order = [oid for oid in page.z_order if oid != self.frame_id]
            order.insert(lowest, self.frame_id)
            page.restack(order)

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.kind,
            "frame_id": self.frame_id,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "title": self.title,
            "collapsed": self.collapsed,
            "children": list(self.children),
            "author": self.author,
            "layer": self.layer,
            "page_id": self.page_id,
        }

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> AddFrame:
        x = _optional_number(data, "x")
        y = _optional_number(data, "y")
        width = _optional_number(data, "width")
        height = _optional_number(data, "height")
        if width is None or height is None:
            raise DocumentError("add_frame needs width and height")
        title = data.get("title", "")
        collapsed = data.get("collapsed", False)
        author = data.get("author", "")
        layer = data.get("layer", "frames")
        if not isinstance(title, str) or not isinstance(author, str) or not isinstance(layer, str):
            raise DocumentError("title/author/layer must be strings")
        if not isinstance(collapsed, bool):
            raise DocumentError("collapsed must be a bool")
        return cls(
            frame_id=require_str(data, "frame_id"),
            x=x if x is not None else 0.0,
            y=y if y is not None else 0.0,
            width=width,
            height=height,
            title=title,
            collapsed=collapsed,
            children=_id_list(data, "children"),
            author=author,
            layer=layer,
            page_id=page_id,
        )


@register
@dataclass(frozen=True, slots=True)
class SetFrame:
    """Change a frame: title, collapsed, its own box, and which objects it holds.

    Fields left out stay as they are. A new box reshapes the frame and leaves
    its children where they are (``move`` moves a frame with them). ``add``
    takes each object out of any other frame; ``remove`` names children only.
    A locked frame refuses the op, and so does a locked frame ``add`` would
    take a child from.
    """

    kind: ClassVar[str] = "set_frame"
    footprint: ClassVar[Footprint] = Footprint(
        targets=("frame_id", "add", "remove"), edits=("frame_id",), edits_expanded=True
    )

    frame_id: str
    title: str | None = None
    collapsed: bool | None = None
    x: float | None = None
    y: float | None = None
    width: float | None = None
    height: float | None = None
    add: tuple[str, ...] = ()
    remove: tuple[str, ...] = ()
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "frame_id", require_id("frame_id", self.frame_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        object.__setattr__(self, "add", tuple(dict.fromkeys(self.add)))
        object.__setattr__(self, "remove", tuple(dict.fromkeys(self.remove)))
        for name in ("x", "y", "width", "height"):
            object.__setattr__(self, name, _finite_or_none(name, getattr(self, name)))
        if (self.width is not None and self.width <= 0) or (
            self.height is not None and self.height <= 0
        ):
            raise DocumentError("frame width/height must be positive")
        both = set(self.add) & set(self.remove)
        if both:
            raise DocumentError(f"set_frame adds and removes {', '.join(sorted(both))}")

    def expand(self, page: Page) -> tuple[str, ...]:
        return _old_frames(page, self.add, self.frame_id)

    def apply(self, page: Page) -> None:
        frame = _frame(page, self.frame_id)
        for oid in self.remove:
            if oid not in frame.children:
                raise DocumentError(f"{oid!r} is not in frame {self.frame_id!r}")
        _adopt(page, frame, self.add)
        for oid in self.remove:
            frame.children.remove(oid)
        if self.title is not None:
            frame.title = self.title
        if self.collapsed is not None:
            frame.collapsed = self.collapsed
        if self.x is not None:
            frame.x = self.x
        if self.y is not None:
            frame.y = self.y
        if self.width is not None:
            frame.width = self.width
        if self.height is not None:
            frame.height = self.height

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"op": self.kind, "frame_id": self.frame_id}
        for key in ("title", "collapsed", "x", "y", "width", "height"):
            value: object = getattr(self, key)
            if value is not None:
                out[key] = value
        out["add"] = list(self.add)
        out["remove"] = list(self.remove)
        out["page_id"] = self.page_id
        return out

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> SetFrame:
        title = data.get("title")
        collapsed = data.get("collapsed")
        if title is not None and not isinstance(title, str):
            raise DocumentError("title must be a string")
        if collapsed is not None and not isinstance(collapsed, bool):
            raise DocumentError("collapsed must be a bool")
        return cls(
            frame_id=require_str(data, "frame_id"),
            title=title,
            collapsed=collapsed,
            x=_optional_number(data, "x"),
            y=_optional_number(data, "y"),
            width=_optional_number(data, "width"),
            height=_optional_number(data, "height"),
            add=_id_list(data, "add"),
            remove=_id_list(data, "remove"),
            page_id=page_id,
        )


@register
@dataclass(frozen=True, slots=True)
class EraseFrame:
    """Erase a frame. Its children stay on the page unless ``children`` is true.

    With ``children`` everything the frame carries goes too (nested frames'
    children, the rest of a child's group). A locked frame, a locked object
    among what would be erased, or a locked frame holding the frame, refuses
    the op.
    """

    kind: ClassVar[str] = "erase_frame"
    footprint: ClassVar[Footprint] = Footprint(targets=("frame_id",), erases=True)

    frame_id: str
    children: bool = False
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "frame_id", require_id("frame_id", self.frame_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))

    def expand(self, page: Page) -> tuple[str, ...]:
        if not self.children:
            return ()
        carried = structure.carried(page, [self.frame_id])
        return tuple(oid for oid in carried if oid != self.frame_id)

    def apply(self, page: Page) -> None:
        _frame(page, self.frame_id)
        doomed = structure.carried(page, [self.frame_id]) if self.children else [self.frame_id]
        structure.refuse_locked(page, doomed, "erasing it needs it unlocked")
        structure.refuse_locked_holders(page, doomed)
        for oid in doomed:
            page.remove(oid)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"op": self.kind, "frame_id": self.frame_id}
        if self.children:
            out["children"] = True
        out["page_id"] = self.page_id
        return out

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> EraseFrame:
        children = data.get("children", False)
        if not isinstance(children, bool):
            raise DocumentError("children must be a bool")
        return cls(frame_id=require_str(data, "frame_id"), children=children, page_id=page_id)
