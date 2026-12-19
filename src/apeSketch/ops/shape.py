"""Shape ops: rectangles, ellipses, diamonds and pills with a text body (spec 1.7).

Each op changes one page and carries its own ``apply(page)`` (``Document``
calls it when it has no ``_<op>`` method). Every write that can change the text's
height runs the ``auto_grow`` rule afterwards (``textlayout.grow_shape``): the
height rises to what the text needs and never falls.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, ClassVar, Final

from apeSketch.errors import DocumentError
from apeSketch.kinds import shape as shape_kind
from apeSketch.ops._base import Footprint, blocks_tuple, register, require_id, require_str
from apeSketch.types import Page, ShapeObject, flatten_blocks, parse_blocks


class _Unset:
    """Marks a paint field the op leaves alone (``None`` means "no paint")."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "UNSET"


UNSET: Final = _Unset()

Paint = str | None | _Unset


def _checked(check: Callable[[Any], object], value: Any) -> Any:
    """``check(value)``, its ``ValueError`` as a ``DocumentError``; ``value`` back."""
    try:
        check(value)
    except ValueError as exc:
        raise DocumentError(str(exc)) from exc
    return value


def _finite(name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DocumentError(f"{name} must be a number")
    if not math.isfinite(float(value)):
        raise DocumentError(f"{name} must be finite")
    return float(value)


def _number(data: dict[str, Any], key: str, default: float | None = None) -> float | None:
    if key not in data or data[key] is None:
        return default
    return _finite(key, data[key])


def _paint(name: str, value: object) -> str | None:
    try:
        return shape_kind.check_paint(name, value)
    except ValueError as exc:
        raise DocumentError(str(exc)) from exc


def _bool(data: dict[str, Any], key: str, default: bool | None) -> bool | None:
    value = data.get(key, default)
    if value is not None and not isinstance(value, bool):
        raise DocumentError(f"{key} must be a bool")
    return value


def _str(data: dict[str, Any], key: str) -> str | None:
    value = data.get(key)
    if value is not None and not isinstance(value, str):
        raise DocumentError(f"{key} must be a string")
    return value


def _validate_blocks(blocks: tuple[dict[str, Any], ...] | None, content: str) -> None:
    if blocks is None:
        return
    try:
        parse_blocks(list(blocks), content=content)
    except ValueError as exc:
        raise DocumentError(str(exc)) from exc


def _shape(page: Page, shape_id: str, *, edit: bool = False) -> ShapeObject:
    """The shape ``shape_id``; ``edit`` refuses a locked one."""
    found = page.shapes.get(shape_id)
    if found is None:
        raise DocumentError(f"unknown shape {shape_id!r}")
    if edit and found.locked:
        raise DocumentError(f"shape {shape_id!r} is locked")
    return found


def _grow(shape: ShapeObject) -> None:
    from apeSketch.textlayout import grow_shape

    grow_shape(shape)


@register
@dataclass(frozen=True, slots=True)
class AddShape:
    """Place a shape on top of the z-order. ``blocks`` win over ``content`` when both are given."""

    kind: ClassVar[str] = "add_shape"
    footprint: ClassVar[Footprint] = Footprint(creates="shape_id")

    shape_id: str
    width: float
    height: float
    shape: str = "rect"
    x: float = 0.0
    y: float = 0.0
    fill: str | None = None
    stroke: str | None = shape_kind.DEFAULT_STROKE
    stroke_width: float = 2.0
    dash: str = "solid"
    opacity: float = 1.0
    content: str = ""
    blocks: tuple[dict[str, Any], ...] | None = None
    font_size: float = shape_kind.DEFAULT_FONT_SIZE
    text_color: str = shape_kind.DEFAULT_TEXT_COLOR
    bold: bool = False
    italic: bool = False
    align: str = "center"
    valign: str = "middle"
    auto_grow: bool = True
    author: str = ""
    layer: str = "shapes"
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "shape_id", require_id("shape_id", self.shape_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        object.__setattr__(self, "layer", self.layer.strip() or "shapes")
        _checked(shape_kind.check_shape, self.shape)
        _checked(shape_kind.check_dash, self.dash)
        _checked(shape_kind.check_align, self.align)
        _checked(shape_kind.check_valign, self.valign)
        for name in ("x", "y", "width", "height", "stroke_width", "opacity", "font_size"):
            _finite(name, getattr(self, name))
        if self.width <= 0 or self.height <= 0 or self.font_size <= 0:
            raise DocumentError("shape width/height/font_size must be positive")
        _checked(shape_kind.check_stroke_width, self.stroke_width)
        _checked(shape_kind.check_opacity, self.opacity)
        object.__setattr__(self, "fill", _paint("fill", self.fill))
        object.__setattr__(self, "stroke", _paint("stroke", self.stroke))
        color = self.text_color.strip()
        if color == "":
            raise DocumentError("text_color must be non-empty")
        object.__setattr__(self, "text_color", color)
        if not isinstance(self.content, str):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise DocumentError("content must be a string")
        for name in ("bold", "italic", "auto_grow"):
            if not isinstance(getattr(self, name), bool):
                raise DocumentError(f"{name} must be a bool")
        _validate_blocks(self.blocks, self.content)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "op": self.kind,
            "shape_id": self.shape_id,
            "shape": self.shape,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "fill": self.fill,
            "stroke": self.stroke,
            "stroke_width": self.stroke_width,
            "dash": self.dash,
            "opacity": self.opacity,
            "content": self.content,
            "font_size": self.font_size,
            "text_color": self.text_color,
            "bold": self.bold,
            "italic": self.italic,
            "align": self.align,
            "valign": self.valign,
            "auto_grow": self.auto_grow,
            "author": self.author,
            "layer": self.layer,
            "page_id": self.page_id,
        }
        if self.blocks is not None:
            payload["blocks"] = list(self.blocks)
        return payload

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> AddShape:
        width = _number(data, "width")
        height = _number(data, "height")
        if width is None or height is None:
            raise DocumentError("add_shape needs width and height")
        content = data.get("content", "")
        if not isinstance(content, str):
            raise DocumentError("content must be a string")
        author = data.get("author", "")
        layer = data.get("layer", "shapes")
        text_color = data.get("text_color", shape_kind.DEFAULT_TEXT_COLOR)
        if not isinstance(author, str) or not isinstance(layer, str):
            raise DocumentError("author/layer must be strings")
        if not isinstance(text_color, str):
            raise DocumentError("text_color must be a string")
        shape = data.get("shape", "rect")
        dash = data.get("dash", "solid")
        align = data.get("align", "center")
        valign = data.get("valign", "middle")
        if not all(isinstance(v, str) for v in (shape, dash, align, valign)):
            raise DocumentError("shape/dash/align/valign must be strings")
        x = _number(data, "x", 0.0)
        y = _number(data, "y", 0.0)
        stroke_width = _number(data, "stroke_width", 2.0)
        opacity = _number(data, "opacity", 1.0)
        font_size = _number(data, "font_size", shape_kind.DEFAULT_FONT_SIZE)
        assert x is not None and y is not None and stroke_width is not None
        assert opacity is not None and font_size is not None
        return cls(
            shape_id=require_str(data, "shape_id"),
            shape=shape,
            x=x,
            y=y,
            width=width,
            height=height,
            fill=_paint("fill", data.get("fill")),
            stroke=_paint("stroke", data.get("stroke", shape_kind.DEFAULT_STROKE)),
            stroke_width=stroke_width,
            dash=dash,
            opacity=opacity,
            content=content,
            blocks=blocks_tuple(data),
            font_size=font_size,
            text_color=text_color,
            bold=bool(_bool(data, "bold", False)),
            italic=bool(_bool(data, "italic", False)),
            align=align,
            valign=valign,
            auto_grow=bool(_bool(data, "auto_grow", True)),
            author=author,
            layer=layer,
            page_id=page_id,
        )

    def apply(self, page: Page) -> None:
        blocks = parse_blocks(list(self.blocks) if self.blocks is not None else None,
                              content=self.content)  # fmt: skip
        shape = ShapeObject(
            shape_id=self.shape_id,
            x=self.x,
            y=self.y,
            width=self.width,
            height=self.height,
            shape=self.shape,
            fill=self.fill,
            stroke=self.stroke,
            stroke_width=self.stroke_width,
            dash=self.dash,
            opacity=self.opacity,
            content=self.content if self.content else flatten_blocks(blocks),
            blocks=blocks,
            font_size=self.font_size,
            text_color=self.text_color,
            bold=self.bold,
            italic=self.italic,
            align=self.align,
            valign=self.valign,
            auto_grow=self.auto_grow,
            author=self.author,
            layer=self.layer,
        )
        _grow(shape)
        page.add(shape)


@register
@dataclass(frozen=True, slots=True)
class SetShapeStyle:
    """Change the shape's paint, or which shape it is; absent fields stay, ``null`` clears one."""

    kind: ClassVar[str] = "set_shape_style"
    footprint: ClassVar[Footprint] = Footprint(targets=("shape_id",))

    shape_id: str
    shape: str | None = None
    fill: Paint = UNSET
    stroke: Paint = UNSET
    stroke_width: float | None = None
    dash: str | None = None
    opacity: float | None = None
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "shape_id", require_id("shape_id", self.shape_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        if (
            self.shape is None
            and isinstance(self.fill, _Unset)
            and isinstance(self.stroke, _Unset)
            and self.stroke_width is None
            and self.dash is None
            and self.opacity is None
        ):
            raise DocumentError("set_shape_style needs at least one style field")
        if self.shape is not None:
            _checked(shape_kind.check_shape, self.shape)
        if self.dash is not None:
            _checked(shape_kind.check_dash, self.dash)
        if self.stroke_width is not None:
            _checked(shape_kind.check_stroke_width, _finite("stroke_width", self.stroke_width))
        if self.opacity is not None:
            _checked(shape_kind.check_opacity, _finite("opacity", self.opacity))
        if not isinstance(self.fill, _Unset):
            object.__setattr__(self, "fill", _paint("fill", self.fill))
        if not isinstance(self.stroke, _Unset):
            object.__setattr__(self, "stroke", _paint("stroke", self.stroke))

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"op": self.kind, "shape_id": self.shape_id,
                                   "page_id": self.page_id}  # fmt: skip
        if self.shape is not None:
            payload["shape"] = self.shape
        if not isinstance(self.fill, _Unset):
            payload["fill"] = self.fill
        if not isinstance(self.stroke, _Unset):
            payload["stroke"] = self.stroke
        if self.stroke_width is not None:
            payload["stroke_width"] = self.stroke_width
        if self.dash is not None:
            payload["dash"] = self.dash
        if self.opacity is not None:
            payload["opacity"] = self.opacity
        return payload

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> SetShapeStyle:
        return cls(
            shape_id=require_str(data, "shape_id"),
            shape=_str(data, "shape"),
            fill=_paint("fill", data["fill"]) if "fill" in data else UNSET,
            stroke=_paint("stroke", data["stroke"]) if "stroke" in data else UNSET,
            stroke_width=_number(data, "stroke_width"),
            dash=_str(data, "dash"),
            opacity=_number(data, "opacity"),
            page_id=page_id,
        )

    def apply(self, page: Page) -> None:
        shape = _shape(page, self.shape_id, edit=True)
        if self.shape is not None:
            shape.shape = self.shape
        if not isinstance(self.fill, _Unset):
            shape.fill = self.fill
        if not isinstance(self.stroke, _Unset):
            shape.stroke = self.stroke
        if self.stroke_width is not None:
            shape.stroke_width = self.stroke_width
        if self.dash is not None:
            shape.dash = self.dash
        if self.opacity is not None:
            shape.opacity = self.opacity
        _grow(shape)  # a new shape changes the inner rectangle


@register
@dataclass(frozen=True, slots=True)
class SetShapeText:
    """Change the text body and its defaults. Absent fields stay."""

    kind: ClassVar[str] = "set_shape_text"
    footprint: ClassVar[Footprint] = Footprint(targets=("shape_id",))

    shape_id: str
    content: str | None = None
    blocks: tuple[dict[str, Any], ...] | None = None
    font_size: float | None = None
    text_color: str | None = None
    bold: bool | None = None
    italic: bool | None = None
    align: str | None = None
    valign: str | None = None
    auto_grow: bool | None = None
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "shape_id", require_id("shape_id", self.shape_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        if all(
            value is None
            for value in (
                self.content,
                self.blocks,
                self.font_size,
                self.text_color,
                self.bold,
                self.italic,
                self.align,
                self.valign,
                self.auto_grow,
            )
        ):
            raise DocumentError("set_shape_text needs at least one field")
        if self.content is not None and not isinstance(self.content, str):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise DocumentError("content must be a string")
        _validate_blocks(self.blocks, self.content or "")
        if self.font_size is not None and _finite("font_size", self.font_size) <= 0:
            raise DocumentError("font_size must be positive")
        if self.text_color is not None:
            color = self.text_color.strip()
            if color == "":
                raise DocumentError("text_color must be non-empty")
            object.__setattr__(self, "text_color", color)
        for name in ("bold", "italic", "auto_grow"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, bool):
                raise DocumentError(f"{name} must be a bool")
        if self.align is not None:
            _checked(shape_kind.check_align, self.align)
        if self.valign is not None:
            _checked(shape_kind.check_valign, self.valign)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"op": self.kind, "shape_id": self.shape_id,
                                   "page_id": self.page_id}  # fmt: skip
        for name in (
            "content",
            "font_size",
            "text_color",
            "bold",
            "italic",
            "align",
            "valign",
            "auto_grow",
        ):
            value = getattr(self, name)
            if value is not None:
                payload[name] = value
        if self.blocks is not None:
            payload["blocks"] = list(self.blocks)
        return payload

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> SetShapeText:
        return cls(
            shape_id=require_str(data, "shape_id"),
            content=_str(data, "content"),
            blocks=blocks_tuple(data),
            font_size=_number(data, "font_size"),
            text_color=_str(data, "text_color"),
            bold=_bool(data, "bold", None),
            italic=_bool(data, "italic", None),
            align=_str(data, "align"),
            valign=_str(data, "valign"),
            auto_grow=_bool(data, "auto_grow", None),
            page_id=page_id,
        )

    def apply(self, page: Page) -> None:
        shape = _shape(page, self.shape_id, edit=True)
        if self.blocks is not None or self.content is not None:
            blocks = parse_blocks(list(self.blocks) if self.blocks is not None else None,
                                  content=self.content or "")  # fmt: skip
            shape.blocks = blocks
            shape.content = self.content if self.content else flatten_blocks(blocks)
        if self.font_size is not None:
            shape.font_size = self.font_size
        if self.text_color is not None:
            shape.text_color = self.text_color
        if self.bold is not None:
            shape.bold = self.bold
        if self.italic is not None:
            shape.italic = self.italic
        if self.align is not None:
            shape.align = self.align
        if self.valign is not None:
            shape.valign = self.valign
        if self.auto_grow is not None:
            shape.auto_grow = self.auto_grow
        _grow(shape)


@register
@dataclass(frozen=True, slots=True)
class TransformShape:
    """Move or resize the box; keeps z. ``auto_grow`` may keep it taller than asked."""

    kind: ClassVar[str] = "transform_shape"
    footprint: ClassVar[Footprint] = Footprint(targets=("shape_id",))

    shape_id: str
    x: float
    y: float
    width: float
    height: float
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "shape_id", require_id("shape_id", self.shape_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        for name in ("x", "y", "width", "height"):
            _finite(name, getattr(self, name))
        if self.width <= 0 or self.height <= 0:
            raise DocumentError("shape width/height must be positive")

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.kind,
            "shape_id": self.shape_id,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "page_id": self.page_id,
        }

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> TransformShape:
        values = [_number(data, key) for key in ("x", "y", "width", "height")]
        if any(v is None for v in values):
            raise DocumentError("transform_shape needs numeric x/y/width/height")
        x, y, width, height = (float(v) for v in values if v is not None)
        return cls(
            shape_id=require_str(data, "shape_id"),
            x=x,
            y=y,
            width=width,
            height=height,
            page_id=page_id,
        )

    def apply(self, page: Page) -> None:
        shape = _shape(page, self.shape_id, edit=True)
        shape.x = self.x
        shape.y = self.y
        shape.width = self.width
        shape.height = self.height
        _grow(shape)  # a new width wraps differently


@register
@dataclass(frozen=True, slots=True)
class EraseShape:
    kind: ClassVar[str] = "erase_shape"
    footprint: ClassVar[Footprint] = Footprint(targets=("shape_id",))

    shape_id: str
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "shape_id", require_id("shape_id", self.shape_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))

    def to_dict(self) -> dict[str, Any]:
        return {"op": self.kind, "shape_id": self.shape_id, "page_id": self.page_id}

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> EraseShape:
        return cls(shape_id=require_str(data, "shape_id"), page_id=page_id)

    def apply(self, page: Page) -> None:
        _shape(page, self.shape_id)
        page.remove(self.shape_id)
