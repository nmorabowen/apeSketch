"""The ``shape`` kind: a rectangle, rounded rectangle, ellipse, diamond or pill with a text body.

A shape is a box (``x, y, width, height``) with a paint (``fill``, ``stroke``,
``stroke_width``, ``dash``, ``opacity``) and a text body of the same rich
blocks and runs as a text box (``kinds/text.py``), laid out by the same wrap
rule (``textlayout``) inside the shape's **inner rectangle**:

====================  =========================================================
``rect``, ``round_rect``, ``pill``  the box less ``SHAPE_PADDING`` on each side
``ellipse``           the rectangle inscribed in the ellipse (``1/sqrt(2)`` of
                      each side, centred), less the padding
``diamond``           the rectangle inscribed in the diamond (half of each
                      side, centred), less the padding
====================  =========================================================

``auto_grow`` keeps the box tall enough for its text: a write that could change
the text's height (``add_shape``, ``set_shape_text``, ``transform_shape``,
``set_shape_style`` changing the shape) raises ``height`` to
:func:`required_height` when it is lower, and never lowers it. The board
(``static/kinds/shape.js``) mirrors this module's geometry; the two are held
together by ``tests/fixtures/shape_cases.json``.

The pure geometry here needs no fonts. The text layout, the grow rule and the
drawn lines live in ``apeSketch.textlayout``, which sits above this module;
they are imported when they run, never at the top (``kinds/text.py`` does the
same).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, ClassVar

from apeSketch.kinds._base import (
    BBox,
    KindSpec,
    ObjectKind,
    envelope_dict,
    parse_envelope,
    register_kind,
)
from apeSketch.kinds._render import PdfOut, SvgOut, num, rgb, svg_color, xml_escape
from apeSketch.kinds.text import (
    TextBlock,
    blocks_from_plain_content,
    flatten_blocks,
    parse_blocks,
)

SHAPES: tuple[str, ...] = ("rect", "round_rect", "ellipse", "diamond", "pill")
"""The shape names, as ``shape`` and the ops carry them."""

DASHES: tuple[str, ...] = ("solid", "dashed", "dotted", "dashdot")
"""The dash vocabulary shared with stroke styles (spec 1.9)."""

ALIGNS: tuple[str, ...] = ("left", "center", "right")
VALIGNS: tuple[str, ...] = ("top", "middle", "bottom")

SHAPE_PADDING = 6.0
"""Between a shape's text rectangle and the box (or the inscribed rectangle), each side.
The text layout adds its own 4 px on top of this (``textlayout.BOX_PADDING``)."""

ROUND_RECT_RATIO = 0.2
"""``round_rect`` corner radius, as a fraction of the shorter side."""

DASH_UNITS: dict[str, tuple[float, ...]] = {
    "solid": (),
    "dashed": (4.0, 3.0),
    "dotted": (1.0, 2.0),
    "dashdot": (4.0, 2.0, 1.0, 2.0),
}
"""Dash patterns in stroke widths: ``stroke_width * unit`` is the drawn length."""

_INSCRIBED: dict[str, float] = {
    "rect": 1.0,
    "round_rect": 1.0,
    "pill": 1.0,
    "ellipse": 1.0 / math.sqrt(2.0),
    "diamond": 0.5,
}
"""The side of the rectangle inscribed in each shape, as a fraction of the box side."""

DEFAULT_FONT_SIZE = 20.0
DEFAULT_TEXT_COLOR = "#111111"
DEFAULT_STROKE = "#111111"


# ---------------------------------------------------------------- geometry (no fonts)


def inscribed_factor(shape: str) -> float:
    """The fraction of each box side the text rectangle takes before padding."""
    return _INSCRIBED[shape]


def inner_rect(
    shape: str, x: float, y: float, width: float, height: float
) -> tuple[float, float, float, float]:
    """``(x, y, width, height)`` the shape's text is laid out in (see the module doc).

    The size never goes below zero: a shape too small for its padding has an empty
    rectangle (the text layout then wraps at its 8 px floor).
    """
    k = _INSCRIBED[shape]
    iw = width * k
    ih = height * k
    left = x + (width - iw) / 2 + SHAPE_PADDING
    top = y + (height - ih) / 2 + SHAPE_PADDING
    return left, top, max(0.0, iw - 2 * SHAPE_PADDING), max(0.0, ih - 2 * SHAPE_PADDING)


def height_for_text(shape: str, text_height: float) -> float:
    """The box height whose inner rectangle is ``text_height`` tall (inverse of ``inner_rect``)."""
    return (text_height + 2 * SHAPE_PADDING) / _INSCRIBED[shape]


def round_up(value: float) -> float:
    """``value`` rounded up to 1/100 px, so Python and the board agree on a grown height."""
    return math.ceil(value * 100.0 - 1e-6) / 100.0


def corner_radius(shape: str, width: float, height: float) -> float:
    """Corner radius: ``ROUND_RECT_RATIO`` of a round_rect's shorter side; a pill's is half."""
    short = min(width, height)
    if shape == "pill":
        return short / 2.0
    if shape == "round_rect":
        return short * ROUND_RECT_RATIO
    return 0.0


def dash_array(dash: str, stroke_width: float) -> tuple[float, ...]:
    """The dash pattern in px for ``dash`` at ``stroke_width`` (empty: solid)."""
    return tuple(unit * stroke_width for unit in DASH_UNITS[dash])


def diamond_points(x: float, y: float, width: float, height: float) -> list[tuple[float, float]]:
    """The four corners of a diamond, clockwise from the top."""
    return [
        (x + width / 2, y),
        (x + width, y + height / 2),
        (x + width / 2, y + height),
        (x, y + height / 2),
    ]


# ---------------------------------------------------------------- the object


@dataclass(slots=True)
class ShapeObject:
    """A shape on the page: geometry, paint and a rich text body."""

    KIND: ClassVar[ObjectKind] = "shape"

    shape_id: str
    x: float
    y: float
    width: float
    height: float
    shape: str = "rect"
    fill: str | None = None
    stroke: str | None = DEFAULT_STROKE
    stroke_width: float = 2.0
    dash: str = "solid"
    opacity: float = 1.0
    content: str = ""
    blocks: list[TextBlock] = field(default_factory=list[TextBlock])
    font_size: float = DEFAULT_FONT_SIZE
    text_color: str = DEFAULT_TEXT_COLOR
    bold: bool = False
    italic: bool = False
    align: str = "center"
    valign: str = "middle"
    auto_grow: bool = True
    author: str = ""
    layer: str = "shapes"
    locked: bool = False
    z: int = 0
    group_id: str | None = None

    def __post_init__(self) -> None:
        if not self.blocks:
            self.blocks = blocks_from_plain_content(self.content)

    @property
    def id(self) -> str:
        return self.shape_id

    @property
    def kind(self) -> ObjectKind:
        return self.KIND

    def copy(self) -> ShapeObject:
        """An independent copy, blocks and runs included."""
        return replace(self, blocks=[block.copy() for block in self.blocks])

    def to_dict(self) -> dict[str, object]:
        return {
            **envelope_dict(self.shape_id, self.KIND, z=self.z, group_id=self.group_id),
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
            "blocks": [block.to_dict() for block in self.blocks],
            "font_size": self.font_size,
            "text_color": self.text_color,
            "bold": self.bold,
            "italic": self.italic,
            "align": self.align,
            "valign": self.valign,
            "auto_grow": self.auto_grow,
            "author": self.author,
            "layer": self.layer,
            "locked": self.locked,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ShapeObject:
        shape_id, z, group_id = parse_envelope(data, kind=cls.KIND, legacy_key="shape_id")
        content = data.get("content", "")
        if not isinstance(content, str):
            raise ValueError("content must be a string")
        numbers: dict[str, float] = {}
        for key, default in (
            ("x", 0.0),
            ("y", 0.0),
            ("width", 120.0),
            ("height", 80.0),
            ("stroke_width", 2.0),
            ("opacity", 1.0),
            ("font_size", DEFAULT_FONT_SIZE),
        ):
            value = data.get(key, default)
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"shape {key} must be a number")
            numbers[key] = float(value)
        shape = check_shape(data.get("shape", "rect"))
        dash = check_dash(data.get("dash", "solid"))
        align = check_align(data.get("align", "center"))
        valign = check_valign(data.get("valign", "middle"))
        x, y, width, height = (numbers[k] for k in ("x", "y", "width", "height"))
        stroke_width, opacity, font_size = (
            numbers[k] for k in ("stroke_width", "opacity", "font_size")
        )
        if width <= 0 or height <= 0 or font_size <= 0:
            raise ValueError("shape width/height/font_size must be positive")
        check_stroke_width(stroke_width)
        check_opacity(opacity)
        fill = check_paint("fill", data.get("fill"))
        stroke = check_paint("stroke", data.get("stroke", DEFAULT_STROKE))
        text_color = data.get("text_color", DEFAULT_TEXT_COLOR)
        if not isinstance(text_color, str) or text_color == "":
            raise ValueError("text_color must be a non-empty string")
        flags: dict[str, bool] = {}
        for key, default in (("bold", False), ("italic", False), ("auto_grow", True),
                             ("locked", False)):  # fmt: skip
            value = data.get(key, default)
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be a bool")
            flags[key] = value
        author = data.get("author", "")
        layer = data.get("layer", "shapes")
        if not isinstance(author, str) or not isinstance(layer, str):
            raise ValueError("author/layer must be strings")
        blocks = parse_blocks(data.get("blocks"), content=content)
        return cls(
            shape_id=shape_id,
            x=x,
            y=y,
            width=width,
            height=height,
            shape=shape,
            fill=fill,
            stroke=stroke,
            stroke_width=stroke_width,
            dash=dash,
            opacity=opacity,
            content=content if content else flatten_blocks(blocks),
            blocks=blocks,
            font_size=font_size,
            text_color=text_color,
            bold=flags["bold"],
            italic=flags["italic"],
            align=align,
            valign=valign,
            auto_grow=flags["auto_grow"],
            author=author,
            layer=layer or "shapes",
            locked=flags["locked"],
            z=z,
            group_id=group_id,
        )

    def inner_rect(self) -> tuple[float, float, float, float]:
        """The rectangle the text is laid out in, at the stored box."""
        return inner_rect(self.shape, self.x, self.y, self.width, self.height)

    def has_text(self) -> bool:
        """Whether the body holds any visible character (an empty shape never auto-grows)."""
        return any(run.text.strip() for block in self.blocks for run in block.runs)


# ---------------------------------------------------------------- checks (shared with the ops)


def check_shape(value: object) -> str:
    if not isinstance(value, str) or value not in SHAPES:
        raise ValueError(f"shape must be one of {', '.join(SHAPES)}")
    return value


def check_dash(value: object) -> str:
    if not isinstance(value, str) or value not in DASHES:
        raise ValueError(f"dash must be one of {', '.join(DASHES)}")
    return value


def check_align(value: object) -> str:
    if not isinstance(value, str) or value not in ALIGNS:
        raise ValueError(f"align must be one of {', '.join(ALIGNS)}")
    return value


def check_valign(value: object) -> str:
    if not isinstance(value, str) or value not in VALIGNS:
        raise ValueError(f"valign must be one of {', '.join(VALIGNS)}")
    return value


def check_paint(name: str, value: object) -> str | None:
    """A colour string, or ``None`` for no paint."""
    if value is None:
        return None
    if not isinstance(value, str) or value.strip() == "":
        raise ValueError(f"{name} must be null or a non-empty colour string")
    return value.strip()


def check_stroke_width(value: float) -> float:
    if not math.isfinite(value) or value <= 0:
        raise ValueError("stroke_width must be a positive number")
    return value


def check_opacity(value: float) -> float:
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise ValueError("opacity must be a number from 0 to 1")
    return value


# ---------------------------------------------------------------- boxes


def shape_bbox(shape: ShapeObject) -> BBox:
    """The box as stored (``auto_grow`` keeps it tall enough for the text)."""
    return BBox.from_rect(shape.x, shape.y, shape.width, shape.height)


def shape_drawn_bbox(shape: ShapeObject) -> BBox:
    """The box grown by half the stroke, which is drawn centred on the edge."""
    pad = shape.stroke_width / 2 if shape.stroke is not None else 0.0
    box = shape_bbox(shape)
    return BBox(box.min_x - pad, box.min_y - pad, box.max_x + pad, box.max_y + pad)


def layout_entry(shape: ShapeObject) -> dict[str, object]:
    """The shape's ``layout`` entry (``textlayout.shape_layout_entry``)."""
    from apeSketch.textlayout import shape_layout_entry

    return shape_layout_entry(shape)


# ---------------------------------------------------------------- drawing


def _svg_geometry(shape: ShapeObject) -> str:
    """The SVG element for the outline, with geometry attributes only."""
    x, y, w, h = shape.x, shape.y, shape.width, shape.height
    if shape.shape == "ellipse":
        return (
            f'<ellipse cx="{num(x + w / 2)}" cy="{num(y + h / 2)}" '
            f'rx="{num(w / 2)}" ry="{num(h / 2)}"'
        )
    if shape.shape == "diamond":
        pts = " ".join(f"{num(px)},{num(py)}" for px, py in diamond_points(x, y, w, h))
        return f'<polygon points="{pts}"'
    r = corner_radius(shape.shape, w, h)
    rounded = f' rx="{num(r)}" ry="{num(r)}"' if r > 0 else ""
    return f'<rect x="{num(x)}" y="{num(y)}" width="{num(w)}" height="{num(h)}"{rounded}'


def shape_svg(shape: ShapeObject, out: SvgOut) -> None:
    """The outline, then the text by line (``textlayout.shape_draw_lines``), clipped to the box."""
    from apeSketch.kinds.text import lines_svg
    from apeSketch.textlayout import shape_draw_lines

    parts: list[str] = [f'<g data-shape-id="{xml_escape(shape.shape_id)}">']
    if shape.fill is not None or shape.stroke is not None:
        # Opacity is per paint (fill-opacity, stroke-opacity), as the board's globalAlpha and the
        # PDF's fill and stroke alpha apply it: the stroke does not show through the fill.
        paint = [_svg_geometry(shape)]
        paint.append(
            f' fill="{svg_color(shape.fill)}"' if shape.fill is not None else ' fill="none"'
        )
        if shape.fill is not None and shape.opacity < 1.0:
            paint.append(f' fill-opacity="{num(shape.opacity)}"')
        if shape.stroke is not None:
            paint.append(
                f' stroke="{svg_color(shape.stroke)}" stroke-width="{num(shape.stroke_width)}"'
                ' stroke-linejoin="round"'
            )
            if shape.opacity < 1.0:
                paint.append(f' stroke-opacity="{num(shape.opacity)}"')
            dashes = dash_array(shape.dash, shape.stroke_width)
            if dashes:
                paint.append(f' stroke-dasharray="{" ".join(num(d) for d in dashes)}"')
        paint.append("/>")
        parts.append("".join(paint))
    body = lines_svg(shape_draw_lines(shape), out)
    if body:
        clip = f"ape-clip-{out.take_clip()}"
        parts.append(
            f'<clipPath id="{clip}"><rect x="{num(shape.x)}" y="{num(shape.y)}" '
            f'width="{num(shape.width)}" height="{num(shape.height)}"/></clipPath>'
        )
        parts.append(f'<g data-shape-text="1" clip-path="url(#{clip})">')
        parts.extend(body)
        parts.append("</g>")
    parts.append("</g>")
    out.parts.extend(parts)


def shape_pdf(shape: ShapeObject, out: PdfOut) -> None:
    from apeSketch.kinds.text import lines_pdf
    from apeSketch.textlayout import shape_draw_lines

    pdf = out.pdf
    if shape.fill is not None or shape.stroke is not None:
        pdf.saveState()
        pdf.setFillAlpha(shape.opacity)
        pdf.setStrokeAlpha(shape.opacity)
        if shape.fill is not None:
            pdf.setFillColorRGB(*rgb(shape.fill))
        if shape.stroke is not None:
            pdf.setStrokeColorRGB(*rgb(shape.stroke))
            pdf.setLineWidth(shape.stroke_width)
            pdf.setLineJoin(1)
            dashes = dash_array(shape.dash, shape.stroke_width)
            if dashes:
                pdf.setDash(list(dashes), 0)
        fill = 1 if shape.fill is not None else 0
        line = 1 if shape.stroke is not None else 0
        x, y, w, h = shape.x, shape.y, shape.width, shape.height
        if shape.shape == "ellipse":
            pdf.ellipse(x, y, x + w, y + h, stroke=line, fill=fill)
        elif shape.shape == "diamond":
            path = pdf.beginPath()
            pts = diamond_points(x, y, w, h)
            path.moveTo(*pts[0])
            for point in pts[1:]:
                path.lineTo(*point)
            path.close()
            pdf.drawPath(path, stroke=line, fill=fill)
        else:
            r = corner_radius(shape.shape, w, h)
            if r > 0:
                pdf.roundRect(x, y, w, h, r, stroke=line, fill=fill)
            else:
                pdf.rect(x, y, w, h, stroke=line, fill=fill)
        pdf.restoreState()
    lines = shape_draw_lines(shape)
    if lines:
        pdf.saveState()
        clip = pdf.beginPath()
        clip.rect(shape.x, shape.y, shape.width, shape.height)
        pdf.clipPath(clip, stroke=0, fill=0)
        lines_pdf(lines, pdf)
        pdf.restoreState()


# ---------------------------------------------------------------- agents


def shape_summary(shape: ShapeObject, layout: Mapping[str, Any]) -> dict[str, Any]:
    """The shape's paint and text fields, and its measured layout (lines, overflow)."""
    out: dict[str, Any] = {
        "shape": shape.shape,
        "content": shape.content,
        "box": {"x": shape.x, "y": shape.y, "width": shape.width, "height": shape.height},
        "fill": shape.fill,
        "stroke": shape.stroke,
        "stroke_width": shape.stroke_width,
        "dash": shape.dash,
        "opacity": shape.opacity,
        "align": shape.align,
        "valign": shape.valign,
        "auto_grow": shape.auto_grow,
        "font_size": shape.font_size,
        "lines": layout.get("lines"),
        "content_height": layout.get("content_height"),
        "overflow": layout.get("overflow"),
        "inner": layout.get("inner"),
    }
    if "missing" in layout:
        out["missing"] = layout["missing"]
    return out


def shape_content(shape: ShapeObject) -> str:
    return shape.content


SHAPE = register_kind(
    KindSpec(
        name=ShapeObject.KIND,
        cls=ShapeObject,
        collection="shapes",
        id_field="shape_id",
        from_dict=ShapeObject.from_dict,
        bbox=shape_bbox,
        drawn_bbox=shape_drawn_bbox,
        svg=shape_svg,
        pdf=shape_pdf,
        summary=shape_summary,
        search_text=shape_content,
        layout=layout_entry,
    )
)
