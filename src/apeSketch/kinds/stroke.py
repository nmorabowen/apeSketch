"""The ``stroke`` kind: ink, a polyline of pressure samples (``_ribbon`` has the smooth brush).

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

from apeSketch import limits
from apeSketch.kinds._base import (
    BBox,
    KindSpec,
    ObjectKind,
    envelope_dict,
    parse_envelope,
    register_kind,
)
from apeSketch.kinds._render import (
    DASHES,
    HEADS,
    PDF_CAP,
    PDF_JOIN,
    HeadPart,
    PdfOut,
    SvgOut,
    dash_array,
    end_direction,
    head_parts,
    head_size,
    num,
    rgb,
    svg_color,
    xml_escape,
)
from apeSketch.kinds._ribbon import (
    Circle,
    ribbon_circles,
    ribbon_path,
    ribbon_radius,
    ribbon_to_pdf,
    ribbon_widest,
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
    """How a stroke looks.

    ``dash`` is one of ``DASHES``; ``head_start`` / ``head_end`` one of
    ``HEADS``; ``closed`` joins the last point back to the first; ``fill`` (a
    colour, or ``None``) is drawn only when ``closed``. The dict form leaves
    out each of these while it holds its default, so a stroke that never used
    them saves exactly as before.
    """

    color: str = "#111111"
    width: float = 2.0
    kind: str = "pen"  # pen | fountain | chalk
    tip: str = "round"  # round | square | chisel
    dash: str = "solid"  # solid | dashed | dotted | dashdot
    head_start: str = "none"  # none | arrow | triangle | dot | bar
    head_end: str = "none"
    closed: bool = False
    fill: str | None = None

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "color": self.color,
            "width": self.width,
            "kind": self.kind,
            "tip": self.tip,
        }
        if self.dash != "solid":
            out["dash"] = self.dash
        if self.head_start != "none":
            out["head_start"] = self.head_start
        if self.head_end != "none":
            out["head_end"] = self.head_end
        if self.closed:
            out["closed"] = True
        if self.fill is not None:
            out["fill"] = self.fill
        return out

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> StrokeStyle:
        color = data.get("color", "#111111")
        width = data.get("width", 2.0)
        kind = data.get("kind", "pen")
        tip = data.get("tip", "round")
        dash = data.get("dash", "solid")
        head_start = data.get("head_start", "none")
        head_end = data.get("head_end", "none")
        closed = data.get("closed", False)
        fill = data.get("fill")
        if not isinstance(color, str):
            raise ValueError("style.color must be a string")
        if not isinstance(width, (int, float)) or isinstance(width, bool):
            raise ValueError("style.width must be a number")
        if not isinstance(kind, str) or kind not in {"pen", "fountain", "chalk"}:
            raise ValueError("style.kind must be pen, fountain, or chalk")
        if not isinstance(tip, str) or tip not in {"round", "square", "chisel"}:
            raise ValueError("style.tip must be round, square, or chisel")
        if not isinstance(dash, str) or dash not in DASHES:
            raise ValueError(f"style.dash must be one of {', '.join(DASHES)}")
        if not isinstance(head_start, str) or head_start not in HEADS:
            raise ValueError(f"style.head_start must be one of {', '.join(HEADS)}")
        if not isinstance(head_end, str) or head_end not in HEADS:
            raise ValueError(f"style.head_end must be one of {', '.join(HEADS)}")
        if not isinstance(closed, bool):
            raise ValueError("style.closed must be a bool")
        if fill is not None and (not isinstance(fill, str) or fill.strip() == ""):
            raise ValueError("style.fill must be a colour string or null")
        return cls(
            color=color,
            width=limits.size("style.width", width),
            kind=kind,
            tip=tip,
            dash=dash,
            head_start=head_start,
            head_end=head_end,
            closed=closed,
            fill=fill.strip() if isinstance(fill, str) else None,
        )

    @property
    def decorated(self) -> bool:
        """True when the style needs the stroke drawn as one styled path (dash, heads, closed)."""
        return (
            self.dash != "solid"
            or self.head_start != "none"
            or self.head_end != "none"
            or self.closed
        )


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
    answer_of: str | None = None
    """The question this stroke answers (spec item 14, ``kinds/question.py``), or ``None``."""
    recognised_text: str | None = None
    """What an agent read in this stroke (``set_recognised_text``), or ``None``. Stored only."""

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
        out: dict[str, object] = {
            **envelope_dict(self.stroke_id, self.KIND, z=self.z, group_id=self.group_id),
            "stroke_id": self.stroke_id,
            "points": [p.to_list() for p in self.points],
            "style": self.style.to_dict(),
            "layer": self.layer,
            "author": self.author,
            "open": self.open,
            "locked": self.locked,
        }
        # Only when set: a board with no questions saves byte for byte as before.
        if self.answer_of is not None:
            out["answer_of"] = self.answer_of
        if self.recognised_text is not None:
            out["recognised_text"] = self.recognised_text
        return out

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
        answer_of = data.get("answer_of")
        if answer_of is not None and (not isinstance(answer_of, str) or answer_of == ""):
            raise ValueError("answer_of must be null or a non-empty string")
        recognised = data.get("recognised_text")
        if recognised is not None and not isinstance(recognised, str):
            raise ValueError("recognised_text must be null or a string")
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
            answer_of=answer_of,
            recognised_text=recognised,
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


def is_ribbon(stroke: Stroke) -> bool:
    """True for ink a real pen drew with the plain brush: round pen tip, pressure not constant.

    It is drawn as one smooth ribbon (``_ribbon``), or when decorated as one
    path of the ribbon's width. The board tells them apart the same way.
    """
    if (stroke.style.kind or "pen") != "pen" or stroke_tip(stroke) != "round":
        return False
    return any(p.pressure != stroke.points[0].pressure for p in stroke.points)


def is_dot(stroke: Stroke) -> bool:
    """True when every sample is on one spot: a tap, drawn as a filled circle."""
    if not stroke.points:
        return False
    first = stroke.points[0]
    return all(p.x == first.x and p.y == first.y for p in stroke.points)


def pressure_varies(stroke: Stroke) -> bool:
    """True when the export draws the stroke segment by segment (pressure changes).

    A decorated stroke (dash, heads, closed) is one path so its pattern runs on;
    it is drawn at its mean pressure instead. A ribbon is one shape.
    """
    if stroke.style.decorated or is_ribbon(stroke):
        return False
    pressures = [pt.pressure for pt in stroke.points]
    if not pressures:
        return False
    return any(abs(p - pressures[0]) > PRESSURE_VARIES for p in pressures[1:])


def uniform_stroke_width(stroke: Stroke) -> float:
    """Width of a stroke drawn as one path (pressure constant, or fewer than two points)."""
    kind = stroke.style.kind or "pen"
    if kind == "chalk":
        return stroke.style.width * CHALK_WIDTH_FACTOR
    if stroke.style.decorated and stroke.points:
        pressure = sum(p.pressure for p in stroke.points) / len(stroke.points)
        if is_ribbon(stroke):
            return 2 * ribbon_radius(stroke.style.width, pressure)
    else:
        pressure = stroke.points[0].pressure if stroke.points else 0.5
    return width_at_pressure(stroke.style.width, pressure, kind, stroke_tip(stroke))


def stroke_draw_width(stroke: Stroke) -> float:
    """The widest width the SVG export draws ``stroke`` with (for a ribbon, can draw)."""
    if is_ribbon(stroke) and not stroke.style.decorated:
        return ribbon_widest(stroke.style.width)
    if not pressure_varies(stroke) or len(stroke.points) < 2:
        return uniform_stroke_width(stroke)
    kind = stroke.style.kind or "pen"
    tip = stroke_tip(stroke)
    if is_dot(stroke):
        return width_at_pressure(
            stroke.style.width, max(p.pressure for p in stroke.points), kind, tip
        )
    return max(
        width_at_pressure(stroke.style.width, (a.pressure + b.pressure) * 0.5, kind, tip)
        for a, b in zip(stroke.points, stroke.points[1:], strict=False)
    )


def _stroke_pad(stroke: Stroke) -> float:
    width = stroke_draw_width(stroke)
    tip = stroke_tip(stroke)
    if tip == "square":
        pad = width * math.sqrt(2.0) / 2.0
    elif tip == "chisel" and pressure_varies(stroke) and len(stroke.points) >= 2:
        pad = width * 0.55
    else:
        pad = width / 2.0
    style = stroke.style
    if not style.closed and (style.head_start != "none" or style.head_end != "none"):
        pad = max(pad, head_size(width) + width / 2.0)
    return pad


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
    """One thing the ink draws: a stroked polyline, a filled quad or a filled ribbon.

    ``circles`` are the ribbon's; a dot has one.
    """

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
    dash: tuple[float, ...] = ()
    closed: bool = False
    fill: str | None = None
    heads: tuple[HeadPart, ...] = ()
    circles: tuple[Circle, ...] = ()


def _circles(stroke: Stroke) -> tuple[Circle, ...]:
    """The circles of a stroke drawn as a dot or a ribbon; empty for any other."""
    dot = is_dot(stroke)
    if is_ribbon(stroke) and not stroke.style.decorated:
        samples = [(p.x, p.y, p.t, p.pressure) for p in stroke.points]
        circles = ribbon_circles(samples, stroke.style.width)
        return (max(circles, key=lambda c: c.r),) if dot else tuple(circles)
    if dot:
        return (Circle(stroke.points[0].x, stroke.points[0].y, stroke_draw_width(stroke) / 2),)
    return ()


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
    if circles := _circles(stroke):
        return [StrokeShape(sid, kind, tip, (), color, opacity, filled=True, circles=circles)]
    if not pressure_varies(stroke) or len(pts) < 2:
        style = stroke.style
        width = uniform_stroke_width(stroke)
        xy = [(p.x, p.y) for p in pts]
        dash = dash_array(style.dash, width)
        if style.dash in ("dotted", "dashdot"):
            cap = "round"  # a butt cap would erase the dots
        heads: list[HeadPart] = []
        if not style.closed:
            for name, at_start in ((style.head_start, True), (style.head_end, False)):
                end = end_direction(xy, at_start)
                if name != "none" and end is not None:
                    heads.extend(head_parts(name, *end, width))
        return [
            StrokeShape(
                sid,
                kind,
                tip,
                tuple(xy),
                color,
                opacity,
                width=width,
                cap=cap,
                join=join,
                dash=dash,
                closed=style.closed and len(xy) >= 3,
                fill=style.fill if style.closed and len(xy) >= 3 else None,
                heads=tuple(heads),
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
        tag = "circle" if len(shape.circles) == 1 else "path"
        head = (
            f'<{tag} data-stroke-id="{xml_escape(shape.stroke_id)}" '
            f'data-kind="{xml_escape(shape.kind)}" data-tip="{xml_escape(shape.tip)}"'
        )
        if shape.filled:
            if tag == "circle":
                x, y, radius = shape.circles[0]
                geometry = f'cx="{x:.2f}" cy="{y:.2f}" r="{radius:.3f}"'
            elif shape.circles:
                geometry = f'd="{ribbon_path(shape.circles)}"'
            else:
                pts = [f"{x:.2f},{y:.2f}" for x, y in shape.points]
                geometry = f'd="M{pts[0]} L{pts[1]} L{pts[2]} L{pts[3]} Z"'
            out.parts.append(
                f'{head} {geometry} fill="{svg_color(shape.color)}" stroke="none" '
                f'fill-opacity="{shape.opacity}"/>'
            )
            continue
        d = " ".join(
            f"{'M' if i == 0 else 'L'}{x:.2f},{y:.2f}" for i, (x, y) in enumerate(shape.points)
        )
        fill = "none"
        extra = ""
        if shape.closed:
            d += " Z"
            if shape.fill is not None:
                fill = svg_color(shape.fill)
                extra = f' fill-opacity="{shape.opacity}"'
        if shape.dash:
            extra += f' stroke-dasharray="{" ".join(num(v) for v in shape.dash)}"'
        out.parts.append(
            f'{head} d="{d}" fill="{fill}"{extra} stroke="{svg_color(shape.color)}" '
            f'stroke-width="{shape.width:.3f}" stroke-opacity="{shape.opacity}" '
            f'stroke-linecap="{xml_escape(shape.cap)}" '
            f'stroke-linejoin="{xml_escape(shape.join)}"/>'
        )
        for part in shape.heads:
            _head_svg(shape, part, out)


def _head_svg(shape: StrokeShape, part: HeadPart, out: SvgOut) -> None:
    color = svg_color(shape.color)
    def base(tag: str) -> str:
        return (
            f'<{tag} data-stroke-id="{xml_escape(shape.stroke_id)}" data-part="head" '
            f'stroke-opacity="{shape.opacity}" fill-opacity="{shape.opacity}"'
        )

    if part.shape == "circle":
        cx, cy = part.points[0]
        out.parts.append(
            base("circle")
            + f' cx="{cx:.2f}" cy="{cy:.2f}" r="{part.r:.2f}" fill="{color}" stroke="none"/>'
        )
        return
    pts = " ".join(f"{x:.2f},{y:.2f}" for x, y in part.points)
    if part.shape == "filled":
        out.parts.append(
            base("polygon")
            + f' points="{pts}" fill="{color}" stroke="{color}" '
            f'stroke-width="{shape.width * 0.5:.3f}" stroke-linejoin="round"/>'
        )
    else:
        out.parts.append(
            base("polyline")
            + f' points="{pts}" fill="none" stroke="{color}" stroke-width="{shape.width:.3f}" '
            f'stroke-linecap="round" stroke-linejoin="round"/>'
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
            if shape.circles:
                ribbon_to_pdf(shape.circles, path)
            else:
                path.moveTo(*shape.points[0])
                for point in shape.points[1:]:
                    path.lineTo(*point)
                path.close()
            pdf.drawPath(path, stroke=0, fill=1, fillMode=1)  # nonzero; the default is even-odd
        elif len(shape.points) >= 2:
            pdf.setStrokeColorRGB(*rgb(shape.color))
            pdf.setStrokeAlpha(alpha)
            pdf.setLineWidth(shape.width)
            pdf.setLineCap(PDF_CAP[shape.cap])
            pdf.setLineJoin(PDF_JOIN[shape.join])
            if shape.dash:
                pdf.setDash(list(shape.dash))
            path = pdf.beginPath()
            path.moveTo(*shape.points[0])
            for point in shape.points[1:]:
                path.lineTo(*point)
            fill = shape.closed and shape.fill is not None
            if shape.closed:
                path.close()
            if fill and shape.fill is not None:
                pdf.setFillColorRGB(*rgb(shape.fill))
                pdf.setFillAlpha(alpha)
            pdf.drawPath(path, stroke=1, fill=1 if fill else 0)
        pdf.restoreState()
        for part in shape.heads:
            _head_pdf(shape, part, pdf)


def _head_pdf(shape: StrokeShape, part: HeadPart, pdf: Any) -> None:
    alpha = float(shape.opacity)
    pdf.saveState()
    pdf.setStrokeColorRGB(*rgb(shape.color))
    pdf.setFillColorRGB(*rgb(shape.color))
    pdf.setStrokeAlpha(alpha)
    pdf.setFillAlpha(alpha)
    if part.shape == "circle":
        cx, cy = part.points[0]
        pdf.circle(cx, cy, part.r, stroke=0, fill=1)
    else:
        filled = part.shape == "filled"
        pdf.setLineWidth(shape.width * 0.5 if filled else shape.width)
        pdf.setLineCap(1)
        pdf.setLineJoin(1)
        path = pdf.beginPath()
        path.moveTo(*part.points[0])
        for point in part.points[1:]:
            path.lineTo(*point)
        if filled:
            path.close()
        pdf.drawPath(path, stroke=1, fill=1 if filled else 0)
    pdf.restoreState()


def stroke_summary(stroke: Stroke, layout: Mapping[str, Any]) -> dict[str, Any]:
    del layout
    out: dict[str, Any] = {
        "points": len(stroke.points),
        "color": stroke.style.color,
        "width": stroke.style.width,
    }
    if stroke.answer_of is not None:
        out["answer_of"] = stroke.answer_of
    if stroke.recognised_text is not None:
        out["recognised_text"] = stroke.recognised_text
    return out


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
