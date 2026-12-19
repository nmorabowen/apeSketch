"""The ``stroke`` kind: ink, a polyline of pressure samples.

The object (``InkPoint``, ``StrokeStyle``, ``Stroke``), the width rules the
export draws it with and its box is grown by, and its SVG and PDF renderers.
The width rules live in one place so the export and the boxes cannot drift
(``geometry`` re-exports them).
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
from apeSketch.kinds._render import (
    PDF_CAP,
    PDF_JOIN,
    PdfOut,
    SvgOut,
    rgb,
    svg_color,
    xml_escape,
)


@dataclass(frozen=True, slots=True)
class InkPoint:
    """One sample in page space (prototype units: CSS pixels, top-left origin)."""

    x: float
    y: float
    t: float
    pressure: float = 0.5

    def to_list(self) -> list[float]:
        return [self.x, self.y, self.t, self.pressure]

    @classmethod
    def from_list(cls, values: list[float] | tuple[float, ...]) -> InkPoint:
        if len(values) < 3:
            raise ValueError("point needs at least x, y, t")
        pressure = float(values[3]) if len(values) > 3 else 0.5
        return cls(x=float(values[0]), y=float(values[1]), t=float(values[2]), pressure=pressure)


@dataclass(frozen=True, slots=True)
class StrokeStyle:
    color: str = "#111111"
    width: float = 2.0
    kind: str = "pen"  # pen | fountain | chalk
    tip: str = "round"  # round | square | chisel

    def to_dict(self) -> dict[str, object]:
        return {
            "color": self.color,
            "width": self.width,
            "kind": self.kind,
            "tip": self.tip,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> StrokeStyle:
        color = data.get("color", "#111111")
        width = data.get("width", 2.0)
        kind = data.get("kind", "pen")
        tip = data.get("tip", "round")
        if not isinstance(color, str):
            raise ValueError("style.color must be a string")
        if not isinstance(width, (int, float)):
            raise ValueError("style.width must be a number")
        if not isinstance(kind, str) or kind not in {"pen", "fountain", "chalk"}:
            raise ValueError("style.kind must be pen, fountain, or chalk")
        if not isinstance(tip, str) or tip not in {"round", "square", "chisel"}:
            raise ValueError("style.tip must be round, square, or chisel")
        return cls(color=color, width=float(width), kind=kind, tip=tip)


@dataclass(slots=True)
class Stroke:
    KIND: ClassVar[ObjectKind] = "stroke"

    stroke_id: str
    points: list[InkPoint] = field(default_factory=list[InkPoint])
    style: StrokeStyle = field(default_factory=StrokeStyle)
    layer: str = "default"
    author: str = ""
    open: bool = True
    locked: bool = False
    z: int = 0
    group_id: str | None = None

    @property
    def id(self) -> str:
        return self.stroke_id

    @property
    def kind(self) -> ObjectKind:
        return self.KIND

    def copy(self) -> Stroke:
        """An independent copy (points and style are immutable and shared)."""
        return replace(self, points=list(self.points))

    def to_dict(self) -> dict[str, object]:
        return {
            **envelope_dict(self.stroke_id, self.KIND, z=self.z, group_id=self.group_id),
            "stroke_id": self.stroke_id,
            "points": [p.to_list() for p in self.points],
            "style": self.style.to_dict(),
            "layer": self.layer,
            "author": self.author,
            "open": self.open,
            "locked": self.locked,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> Stroke:
        stroke_id, z, group_id = parse_envelope(data, kind=cls.KIND, legacy_key="stroke_id")
        raw_points = data.get("points", [])
        if not isinstance(raw_points, list):
            raise ValueError("points must be a list")
        points: list[InkPoint] = []
        for item in raw_points:
            if not isinstance(item, (list, tuple)):
                raise ValueError("each point must be a list")
            points.append(InkPoint.from_list([float(v) for v in item]))
        style_raw = data.get("style", {})
        if style_raw is None:
            style_raw = {}
        if not isinstance(style_raw, dict):
            raise ValueError("style must be an object")
        style = StrokeStyle.from_dict({str(k): v for k, v in style_raw.items()})
        layer = data.get("layer", "default")
        author = data.get("author", "")
        open_flag = data.get("open", False)
        locked = data.get("locked", False)
        if not isinstance(layer, str):
            raise ValueError("layer must be a string")
        if not isinstance(author, str):
            raise ValueError("author must be a string")
        if not isinstance(open_flag, bool):
            raise ValueError("open must be a bool")
        if not isinstance(locked, bool):
            raise ValueError("locked must be a bool")
        return cls(
            stroke_id=stroke_id,
            points=points,
            style=style,
            layer=layer,
            author=author,
            open=open_flag,
            locked=locked,
            z=z,
            group_id=group_id,
        )


# ---------------------------------------------------------------- width rules

CHALK_WIDTH_FACTOR = 1.6
"""Constant-pressure chalk is drawn this many times its nominal width."""

PRESSURE_VARIES = 0.02
"""A stroke whose pressures differ from the first by more than this is drawn per segment."""


def width_at_pressure(base_width: float, pressure: float, kind: str, tip: str) -> float:
    """Drawn width of a stroke segment at ``pressure`` (0..1), as the SVG export draws it."""
    p = max(0.0, min(1.0, pressure))
    if kind == "fountain":
        return base_width * (0.45 + p * 1.8)
    if kind == "chalk":
        return base_width * (0.55 + p * 1.05) * 1.7
    if tip == "chisel":
        return base_width * (0.5 + p * 1.0)
    if tip == "square":
        return base_width * (0.4 + p * 1.2)
    return base_width * (0.35 + p * 1.3)


def stroke_tip(stroke: Stroke) -> str:
    """The stroke's tip, with unknown values read as ``round``."""
    tip = stroke.style.tip
    return tip if tip in {"round", "square", "chisel"} else "round"


def pressure_varies(stroke: Stroke) -> bool:
    """True when the export draws the stroke segment by segment (pressure changes)."""
    pressures = [pt.pressure for pt in stroke.points]
    if not pressures:
        return False
    return any(abs(p - pressures[0]) > PRESSURE_VARIES for p in pressures[1:])


def uniform_stroke_width(stroke: Stroke) -> float:
    """Width of a stroke drawn as one path (pressure constant, or fewer than two points)."""
    kind = stroke.style.kind or "pen"
    if kind == "chalk":
        return stroke.style.width * CHALK_WIDTH_FACTOR
    pressure = stroke.points[0].pressure if stroke.points else 0.5
    return width_at_pressure(stroke.style.width, pressure, kind, stroke_tip(stroke))


def stroke_draw_width(stroke: Stroke) -> float:
    """The widest width the SVG export draws ``stroke`` with."""
    if not pressure_varies(stroke) or len(stroke.points) < 2:
        return uniform_stroke_width(stroke)
    kind = stroke.style.kind or "pen"
    tip = stroke_tip(stroke)
    return max(
        width_at_pressure(stroke.style.width, (a.pressure + b.pressure) * 0.5, kind, tip)
        for a, b in zip(stroke.points, stroke.points[1:], strict=False)
    )


def _stroke_pad(stroke: Stroke) -> float:
    width = stroke_draw_width(stroke)
    tip = stroke_tip(stroke)
    if tip == "square":
        return width * math.sqrt(2.0) / 2.0
    if tip == "chisel" and pressure_varies(stroke) and len(stroke.points) >= 2:
        return width * 0.55
    return width / 2.0


def stroke_bbox(stroke: Stroke) -> BBox | None:
    """Its points grown by half the widest drawn width (tip-aware); ``None`` with no points."""
    if not stroke.points:
        return None
    pad = _stroke_pad(stroke)
    xs = [p.x for p in stroke.points]
    ys = [p.y for p in stroke.points]
    return BBox(min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)


# ---------------------------------------------------------------- drawing


@dataclass(frozen=True, slots=True)
class StrokeShape:
    """One thing the ink draws: a stroked polyline or a filled quad."""

    stroke_id: str
    kind: str
    tip: str
    points: tuple[tuple[float, float], ...]
    color: str
    opacity: str
    filled: bool = False
    width: float = 0.0
    cap: str = "round"
    join: str = "round"


def stroke_shapes(stroke: Stroke) -> list[StrokeShape]:
    """The paths and quads that draw ``stroke`` (one path, or one per pressure segment)."""
    tip = stroke_tip(stroke)
    kind = stroke.style.kind or "pen"
    opacity = "0.7" if kind == "chalk" else "1"
    cap = "butt" if tip == "chisel" else ("square" if tip == "square" else "round")
    join = "miter" if tip == "square" else "round"
    color = stroke.style.color
    sid = stroke.stroke_id
    pts = stroke.points
    if not pressure_varies(stroke) or len(pts) < 2:
        return [
            StrokeShape(
                sid,
                kind,
                tip,
                tuple((p.x, p.y) for p in pts),
                color,
                opacity,
                width=uniform_stroke_width(stroke),
                cap=cap,
                join=join,
            )
        ]
    out: list[StrokeShape] = []
    for a, b in zip(pts, pts[1:], strict=False):
        width = width_at_pressure(stroke.style.width, (a.pressure + b.pressure) * 0.5, kind, tip)
        if tip == "chisel":
            length = math.hypot(b.x - a.x, b.y - a.y) or 1.0
            nx = (-(b.y - a.y) / length) * width * 0.55
            ny = ((b.x - a.x) / length) * width * 0.55
            quad = (
                (a.x - nx, a.y - ny),
                (a.x + nx, a.y + ny),
                (b.x + nx, b.y + ny),
                (b.x - nx, b.y - ny),
            )
            out.append(StrokeShape(sid, kind, tip, quad, color, opacity, filled=True))
        else:
            out.append(
                StrokeShape(
                    sid, kind, tip, ((a.x, a.y), (b.x, b.y)), color, opacity,
                    width=width, cap=cap, join=join,
                )
            )  # fmt: skip
    return out


def stroke_svg(stroke: Stroke, out: SvgOut) -> None:
    if not stroke.points:
        return
    for shape in stroke_shapes(stroke):
        head = (
            f'<path data-stroke-id="{xml_escape(shape.stroke_id)}" '
            f'data-kind="{xml_escape(shape.kind)}" data-tip="{xml_escape(shape.tip)}"'
        )
        if shape.filled:
            pts = [f"{x:.2f},{y:.2f}" for x, y in shape.points]
            d = f"M{pts[0]} L{pts[1]} L{pts[2]} L{pts[3]} Z"
            out.parts.append(
                f'{head} d="{d}" fill="{svg_color(shape.color)}" stroke="none" '
                f'fill-opacity="{shape.opacity}"/>'
            )
            continue
        d = " ".join(
            f"{'M' if i == 0 else 'L'}{x:.2f},{y:.2f}" for i, (x, y) in enumerate(shape.points)
        )
        out.parts.append(
            f'{head} d="{d}" fill="none" stroke="{svg_color(shape.color)}" '
            f'stroke-width="{shape.width:.3f}" stroke-opacity="{shape.opacity}" '
            f'stroke-linecap="{xml_escape(shape.cap)}" '
            f'stroke-linejoin="{xml_escape(shape.join)}"/>'
        )


def stroke_pdf(stroke: Stroke, out: PdfOut) -> None:
    if not stroke.points:
        return
    pdf = out.pdf
    for shape in stroke_shapes(stroke):
        alpha = float(shape.opacity)
        pdf.saveState()
        if shape.filled:
            pdf.setFillColorRGB(*rgb(shape.color))
            pdf.setFillAlpha(alpha)
            path = pdf.beginPath()
            path.moveTo(*shape.points[0])
            for point in shape.points[1:]:
                path.lineTo(*point)
            path.close()
            pdf.drawPath(path, stroke=0, fill=1)
        elif len(shape.points) >= 2:
            pdf.setStrokeColorRGB(*rgb(shape.color))
            pdf.setStrokeAlpha(alpha)
            pdf.setLineWidth(shape.width)
            pdf.setLineCap(PDF_CAP[shape.cap])
            pdf.setLineJoin(PDF_JOIN[shape.join])
            path = pdf.beginPath()
            path.moveTo(*shape.points[0])
            for point in shape.points[1:]:
                path.lineTo(*point)
            pdf.drawPath(path, stroke=1, fill=0)
        pdf.restoreState()


def stroke_summary(stroke: Stroke, layout: Mapping[str, Any]) -> dict[str, Any]:
    del layout
    return {"points": len(stroke.points), "color": stroke.style.color, "width": stroke.style.width}


def move_stroke(stroke: Stroke, dx: float, dy: float) -> None:
    """Translate every point (the generic ``move``; a frame carrying its ink)."""
    stroke.points = [InkPoint(p.x + dx, p.y + dy, p.t, p.pressure) for p in stroke.points]


STROKE = register_kind(
    KindSpec(
        name=Stroke.KIND,
        cls=Stroke,
        collection="strokes",
        id_field="stroke_id",
        from_dict=Stroke.from_dict,
        bbox=stroke_bbox,
        svg=stroke_svg,
        pdf=stroke_pdf,
        summary=stroke_summary,
        move=move_stroke,
    )
)
