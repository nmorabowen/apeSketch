"""Equation ops (spec item 11): place a display equation, change its source, style or box.

An equation's source is Typst math (``mathrender.check_source``: math only).
Its box is the render's size unless the op gives one: ``add_equation`` and a
``set_equation_source`` that names both ``source`` and ``font_size`` fill
``width`` and ``height`` in when the op is read, so the op the host
broadcasts carries the box every board then applies. Applying an equation op
renders the source: without the ``[math]`` extra it is refused as
``UNAVAILABLE`` (``mathrender.MathUnavailableError``), and a source Typst
cannot compile is refused with the compiler's message.

Moving, erasing, locking, grouping and framing are the generic ops
(``ops/structure.py``).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, ClassVar

from apeSketch import mathrender
from apeSketch.errors import DocumentError
from apeSketch.kinds import equation as equation_kind
from apeSketch.kinds.equation import EquationObject
from apeSketch.kinds.text import check_run_color
from apeSketch.ops._base import Footprint, register, require_id, require_str
from apeSketch.types import Page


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


def _color(value: object) -> str:
    try:
        return check_run_color(value)
    except ValueError as exc:
        raise DocumentError(str(exc).replace("run color", "equation color")) from exc


def _box(width: float | None, height: float | None) -> None:
    if (width is None) != (height is None):
        raise DocumentError("give both width and height, or neither")
    if width is not None and height is not None and (width <= 0 or height <= 0):
        raise DocumentError("equation width/height must be positive")


def _natural(source: str, font_size: float, color: str) -> tuple[float, float] | None:
    """The render's size, or ``None`` when this host cannot render (applying refuses then)."""
    if not mathrender.available():
        return None
    out = mathrender.render(source, font_size, color=color, display=True)
    return out.width, out.height


def _equation(page: Page, equation_id: str) -> EquationObject:
    found = page.of_kind(EquationObject).get(equation_id)
    if found is None:
        raise DocumentError(f"unknown equation {equation_id!r}")
    return found


@register
@dataclass(frozen=True, slots=True)
class AddEquation:
    """Place a display equation on top of the z-order, its box the render's size by default."""

    kind: ClassVar[str] = "add_equation"
    footprint: ClassVar[Footprint] = Footprint(creates="equation_id")

    equation_id: str
    source: str
    x: float = 0.0
    y: float = 0.0
    font_size: float = equation_kind.DEFAULT_FONT_SIZE
    color: str = equation_kind.DEFAULT_COLOR
    width: float | None = None
    height: float | None = None
    author: str = ""
    layer: str = "equations"
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "equation_id", require_id("equation_id", self.equation_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        object.__setattr__(self, "layer", self.layer.strip() or "equations")
        mathrender.check_source(self.source)
        for name in ("x", "y"):
            _finite(name, getattr(self, name))
        mathrender.check_font_size(self.font_size)
        object.__setattr__(self, "color", _color(self.color))
        _box(self.width, self.height)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "op": self.kind,
            "equation_id": self.equation_id,
            "source": self.source,
            "x": self.x,
            "y": self.y,
            "font_size": self.font_size,
            "color": self.color,
            "author": self.author,
            "layer": self.layer,
            "page_id": self.page_id,
        }
        if self.width is not None and self.height is not None:
            payload["width"] = self.width
            payload["height"] = self.height
        return payload

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> AddEquation:
        source = data.get("source")
        if not isinstance(source, str):
            raise DocumentError("add_equation needs a source (Typst math) string")
        author = data.get("author", "")
        layer = data.get("layer", "equations")
        if not isinstance(author, str) or not isinstance(layer, str):
            raise DocumentError("author/layer must be strings")
        color = data.get("color", equation_kind.DEFAULT_COLOR)
        font_size = _number(data, "font_size", equation_kind.DEFAULT_FONT_SIZE)
        assert font_size is not None
        mathrender.check_source(source)
        mathrender.check_font_size(font_size)
        width = _number(data, "width")
        height = _number(data, "height")
        if width is None and height is None:
            natural = _natural(source, font_size, _color(color))
            if natural is not None:
                width, height = natural
        x = _number(data, "x", 0.0)
        y = _number(data, "y", 0.0)
        assert x is not None and y is not None
        return cls(
            equation_id=require_str(data, "equation_id"),
            source=source,
            x=x,
            y=y,
            font_size=font_size,
            color=color,
            width=width,
            height=height,
            author=author,
            layer=layer,
            page_id=page_id,
        )

    def apply(self, page: Page) -> None:
        mathrender.require(self.source)
        width, height = self.width, self.height
        if width is None or height is None:
            out = mathrender.render(self.source, self.font_size, color=self.color, display=True)
            width, height = out.width, out.height
        page.add(
            EquationObject(
                equation_id=self.equation_id,
                source=self.source,
                x=self.x,
                y=self.y,
                width=width,
                height=height,
                font_size=self.font_size,
                color=self.color,
                author=self.author,
                layer=self.layer,
            )
        )


@register
@dataclass(frozen=True, slots=True)
class SetEquationSource:
    """Change an equation's source, font size, colour or box; absent fields stay.

    A new ``source`` or ``font_size`` without a ``width`` and ``height`` sets
    the box to the new render's size (at the same top left). ``x``, ``y``,
    ``width`` and ``height`` (the last two together) place and scale it, as
    the board's resize handles do.
    """

    kind: ClassVar[str] = "set_equation_source"
    footprint: ClassVar[Footprint] = Footprint(targets=("equation_id",))

    equation_id: str
    source: str | None = None
    font_size: float | None = None
    color: str | None = None
    x: float | None = None
    y: float | None = None
    width: float | None = None
    height: float | None = None
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "equation_id", require_id("equation_id", self.equation_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        if self.source is not None:
            mathrender.check_source(self.source)
        if self.font_size is not None:
            mathrender.check_font_size(self.font_size)
        if self.color is not None:
            object.__setattr__(self, "color", _color(self.color))
        for name in ("x", "y"):
            value = getattr(self, name)
            if value is not None:
                _finite(name, value)
        _box(self.width, self.height)
        fields = (self.source, self.font_size, self.color, self.x, self.y, self.width)
        if all(value is None for value in fields):
            raise DocumentError(
                "set_equation_source needs source, font_size, color, x, y or width/height"
            )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "op": self.kind,
            "equation_id": self.equation_id,
            "page_id": self.page_id,
        }
        for name in ("source", "font_size", "color", "x", "y", "width", "height"):
            value = getattr(self, name)
            if value is not None:
                payload[name] = value
        return payload

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> SetEquationSource:
        source = data.get("source")
        color = data.get("color")
        if source is not None and not isinstance(source, str):
            raise DocumentError("source must be a string")
        if color is not None and not isinstance(color, str):
            raise DocumentError("color must be a string")
        font_size = _number(data, "font_size")
        width = _number(data, "width")
        height = _number(data, "height")
        if width is None and height is None and source is not None and font_size is not None:
            mathrender.check_source(source)
            mathrender.check_font_size(font_size)
            natural = _natural(source, font_size, _color(color) if color else "#111111")
            if natural is not None:
                width, height = natural
        return cls(
            equation_id=require_str(data, "equation_id"),
            source=source,
            font_size=font_size,
            color=color,
            x=_number(data, "x"),
            y=_number(data, "y"),
            width=width,
            height=height,
            page_id=page_id,
        )

    def apply(self, page: Page) -> None:
        eq = _equation(page, self.equation_id)
        source = self.source if self.source is not None else eq.source
        font_size = self.font_size if self.font_size is not None else eq.font_size
        color = self.color if self.color is not None else eq.color
        mathrender.require(source)
        width, height = self.width, self.height
        if (width is None or height is None) and (
            self.source is not None or self.font_size is not None
        ):
            out = mathrender.render(source, font_size, color=color, display=True)
            width, height = out.width, out.height
        eq.source = source
        eq.font_size = font_size
        eq.color = color
        if self.x is not None:
            eq.x = self.x
        if self.y is not None:
            eq.y = self.y
        if width is not None and height is not None:
            eq.width = width
            eq.height = height
