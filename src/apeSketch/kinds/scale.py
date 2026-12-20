"""The ``scale`` kind: a drawing scale, "N px = 1 m", for the dimensions on a page (spec item 18).

A scale holds ``px_per_m`` and how it was found: optionally the two points of
the reference line a person drew (``ref_points``) and the length they typed
for it (``ref_length``, metres), so the calibration can be read back and done
again. ``units`` and ``precision`` are how its dimensions show lengths unless
they say otherwise. A small **scale bar** (``bar``) is drawn at ``x, y`` and in
exports; with ``bar`` false the board still shows a faint handle to select it,
and exports draw nothing.

**Bound to a picture.** With ``image_id`` the scale belongs to that image (a
plan): ``px_per_m`` holds at the image's size when it was set (``ref_width`` x
``ref_height``, filled in by the op), so when the image is resized the scale
follows it, ``px_per_m * width / ref_width`` along x and ``px_per_m * height /
ref_height`` along y, and a dimension on the plan keeps its length in metres.
The bar position and the reference points are kept in the image's frame
(image px at the reference size, from its top left), so they move and stretch
with it. **Ops speak page coordinates**: ``add_scale`` / ``set_scale`` take
``x``, ``y`` and ``ref_points`` on the page and store them in the frame; the
agent summary gives them back on the page. One image takes one scale
(``add_scale`` / ``set_scale`` refuse a second).

A ``set_scale`` that gives ``px_per_m`` with ``ref_width`` and ``ref_height``
sets all three as they are (the scale holds ``px_per_m`` at that image size, not
the image's size now): the board's undo uses it to put back a scale exactly,
a stretched one too.

**Erasing the image frees the scale** (``KindSpec.pin`` / ``release``, as a
connector's end): it becomes a page scale at the scale it had at that moment
(the geometric mean of its x and y scales, pulled into the range a scale
stores, ``PX_PER_M_MIN`` to ``PX_PER_M_MAX``, so the saved file loads back with
the same numbers), its bar and reference points where they were drawn.
Unbinding or rebinding with ``set_scale`` keeps the value the same way.

**Every number stays finite.** An image is at least ``limits.SIZE_MIN`` px wide
and high, so the frame's factors stay in ``1e-9..1e9``; a frame that is not
finite and positive anyway (an object built in code) counts as no frame. A
position stored in the frame is held inside ``±limits.COORD_MAX``.

Which scale governs a dimension is ``kinds/dimension.py``'s rule.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, ClassVar, cast

from apeSketch import limits, measure
from apeSketch.kinds._base import (
    BBox,
    KindSpec,
    ObjectKind,
    envelope_dict,
    parse_envelope,
    register_kind,
)
from apeSketch.kinds._render import PdfOut, SvgOut, num, rgb, svg_color, xml_escape

Point = tuple[float, float]

BAR_COLOR = "#111111"


# ---------------------------------------------------------------- checks (shared with the ops)


def check_px_per_m(value: object, name: str = "px_per_m") -> float:
    number = limits.finite(name, value, measure.PX_PER_M_MAX)
    if number < measure.PX_PER_M_MIN:
        raise ValueError(f"{name} must be at least {measure.PX_PER_M_MIN:g}")
    return number


def clamp_px_per_m(value: float) -> float:
    """``value`` pulled into the range ``check_px_per_m`` accepts (``NaN`` to the least)."""
    if value != value:  # NaN
        return measure.PX_PER_M_MIN
    return max(measure.PX_PER_M_MIN, min(measure.PX_PER_M_MAX, value))


def check_units(value: object, *, auto: bool = False) -> str:
    allowed = measure.DIMENSION_UNITS if auto else measure.UNITS
    if not isinstance(value, str) or value not in allowed:
        raise ValueError(f"units must be one of {', '.join(allowed)}")
    return value


def check_precision(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("precision must be an integer")
    if not 0 <= value <= measure.PRECISION_MAX:
        raise ValueError(f"precision must be from 0 to {measure.PRECISION_MAX}")
    return value


def check_length(value: object, name: str = "ref_length") -> float:
    number = limits.finite(name, value)
    if number <= 0:
        raise ValueError(f"{name} must be a positive number of metres")
    return number


def parse_point(raw: object, what: str) -> Point:
    if not isinstance(raw, (list, tuple)) or len(cast("list[object]", raw)) != 2:
        raise ValueError(f"{what} must be [x, y]")
    pair = cast("list[object]", raw)
    return (limits.coord(f"{what}.x", pair[0]), limits.coord(f"{what}.y", pair[1]))


def parse_ref_points(raw: object) -> tuple[Point, Point] | None:
    if raw is None:
        return None
    if not isinstance(raw, (list, tuple)) or len(cast("list[object]", raw)) != 2:
        raise ValueError("ref_points must be [[x, y], [x, y]]")
    pair = cast("list[object]", raw)
    return (parse_point(pair[0], "ref_points[0]"), parse_point(pair[1], "ref_points[1]"))


# ---------------------------------------------------------------- the object


@dataclass(slots=True)
class ScaleObject:
    """A drawing scale: ``px_per_m``, optionally bound to an image, with an optional bar."""

    KIND: ClassVar[ObjectKind] = "scale"

    scale_id: str
    px_per_m: float
    image_id: str | None = None
    ref_width: float | None = None
    """The bound image's width when ``px_per_m`` was set (``None`` when unbound)."""
    ref_height: float | None = None
    x: float = 0.0
    """The bar's top left, in the scale's frame (the page, or the bound image's)."""
    y: float = 0.0
    ref_points: tuple[Point, Point] | None = None
    """The reference line drawn to calibrate, in the scale's frame."""
    ref_length: float | None = None
    """The length typed for the reference line, metres."""
    units: str = "m"
    precision: int = measure.DEFAULT_PRECISION
    bar: bool = True
    author: str = ""
    layer: str = "scales"
    locked: bool = False
    z: int = 0
    group_id: str | None = None
    page: Any = field(default=None, compare=False, repr=False)
    """The page the scale is on (``KindSpec.attach``): where its image is read."""

    @property
    def id(self) -> str:
        return self.scale_id

    @property
    def kind(self) -> ObjectKind:
        return self.KIND

    def copy(self) -> ScaleObject:
        return replace(self)

    def to_dict(self) -> dict[str, object]:
        return {
            **envelope_dict(self.scale_id, self.KIND, z=self.z, group_id=self.group_id),
            "scale_id": self.scale_id,
            "px_per_m": self.px_per_m,
            "image_id": self.image_id,
            "ref_width": self.ref_width,
            "ref_height": self.ref_height,
            "x": self.x,
            "y": self.y,
            "ref_points": None
            if self.ref_points is None
            else [list(self.ref_points[0]), list(self.ref_points[1])],
            "ref_length": self.ref_length,
            "units": self.units,
            "precision": self.precision,
            "bar": self.bar,
            "author": self.author,
            "layer": self.layer,
            "locked": self.locked,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ScaleObject:
        scale_id, z, group_id = parse_envelope(data, kind=cls.KIND, legacy_key="scale_id")
        image_id = data.get("image_id")
        if image_id is not None and (not isinstance(image_id, str) or image_id == ""):
            raise ValueError("image_id must be null or a non-empty string")
        ref_width: float | None = None
        ref_height: float | None = None
        if image_id is not None:
            ref_width = check_ref_size(data.get("ref_width"), "ref_width")
            ref_height = check_ref_size(data.get("ref_height"), "ref_height")
        ref_length = data.get("ref_length")
        bar = data.get("bar", True)
        locked = data.get("locked", False)
        author = data.get("author", "")
        layer = data.get("layer", "scales")
        if not isinstance(bar, bool) or not isinstance(locked, bool):
            raise ValueError("bar/locked must be bools")
        if not isinstance(author, str) or not isinstance(layer, str):
            raise ValueError("author/layer must be strings")
        return cls(
            scale_id=scale_id,
            px_per_m=check_px_per_m(data.get("px_per_m")),
            image_id=image_id,
            ref_width=ref_width,
            ref_height=ref_height,
            x=limits.coord("x", data.get("x", 0.0)),
            y=limits.coord("y", data.get("y", 0.0)),
            ref_points=parse_ref_points(data.get("ref_points")),
            ref_length=None if ref_length is None else check_length(ref_length),
            units=check_units(data.get("units", "m")),
            precision=check_precision(data.get("precision", measure.DEFAULT_PRECISION)),
            bar=bar,
            author=author,
            layer=layer or "scales",
            locked=locked,
            z=z,
            group_id=group_id,
        )


def _positive(name: str, value: object) -> float:
    number = limits.finite(name, value, limits.SIZE_MAX)
    if number <= 0:
        raise ValueError(f"{name} must be a positive number")
    return number


def check_ref_size(value: object, name: str) -> float:
    """A reference width or height: ``limits.SIZE_MIN`` to ``limits.SIZE_MAX``."""
    number = _positive(name, value)
    if number < limits.SIZE_MIN:
        raise ValueError(f"{name} must be at least {limits.SIZE_MIN:g}")
    return number


# ---------------------------------------------------------------- the frame


@dataclass(frozen=True, slots=True)
class Frame:
    """The scale's frame on the page: page = ``(ox + lx * kx, oy + ly * ky)``."""

    ox: float = 0.0
    oy: float = 0.0
    kx: float = 1.0
    ky: float = 1.0


def bound_image(scale: ScaleObject) -> Any:
    """The image the scale is bound to, or ``None`` (unbound, or the image is gone)."""
    page = scale.page
    if scale.image_id is None or page is None:
        return None
    from apeSketch.kinds.image import ImageObject

    image = page.get(scale.image_id)
    return image if isinstance(image, ImageObject) else None


def frame_of(scale: ScaleObject) -> Frame:
    """Where the scale's frame sits now: the bound image's box at its reference size.

    No frame (the page's) when either factor is not a positive finite number.
    """
    image = bound_image(scale)
    if image is None or not scale.ref_width or not scale.ref_height:
        return Frame()
    kx = image.width / scale.ref_width
    ky = image.height / scale.ref_height
    if not (0 < kx < math.inf and 0 < ky < math.inf):
        return Frame()
    return Frame(ox=image.x, oy=image.y, kx=kx, ky=ky)


def frame_for_image(image: Any) -> Frame:
    """The frame of a scale bound to ``image`` now (reference size = its size)."""
    return Frame(ox=image.x, oy=image.y)


def to_page(frame: Frame, point: Point) -> Point:
    return (frame.ox + point[0] * frame.kx, frame.oy + point[1] * frame.ky)


def to_frame(frame: Frame, point: Point) -> Point:
    """A page point in the frame, held inside ``±COORD_MAX`` (what a scale stores)."""
    return (
        limits.clamp_coord((point[0] - frame.ox) / frame.kx),
        limits.clamp_coord((point[1] - frame.oy) / frame.ky),
    )


def factors(scale: ScaleObject) -> tuple[float, float]:
    """Page px per metre along x and y now (the bound image's resize included)."""
    frame = frame_of(scale)
    return (scale.px_per_m * frame.kx, scale.px_per_m * frame.ky)


def effective_px_per_m(scale: ScaleObject) -> float:
    """One number for the scale now: the geometric mean of its x and y scales."""
    sx, sy = factors(scale)
    return sx if sx == sy else math.sqrt(sx * sy)


def kept_px_per_m(scale: ScaleObject) -> float:
    """The value a scale keeps when it is freed or rebound: its effective value, in range."""
    return clamp_px_per_m(effective_px_per_m(scale))


def bar_origin(scale: ScaleObject) -> Point:
    """The bar's top left on the page."""
    return to_page(frame_of(scale), (scale.x, scale.y))


def page_ref_points(scale: ScaleObject) -> tuple[Point, Point] | None:
    if scale.ref_points is None:
        return None
    frame = frame_of(scale)
    return (to_page(frame, scale.ref_points[0]), to_page(frame, scale.ref_points[1]))


# ---------------------------------------------------------------- the bar


def bar_of(scale: ScaleObject) -> measure.Bar:
    return measure.nice_bar(factors(scale)[0], scale.units)


def text_line(text: str, left: float, baseline: float, size: float, color: str) -> Any:
    """One line of plain text (``textlayout.DrawnLine``) with its baseline at ``baseline``."""
    from apeSketch.textlayout import BASELINE_RATIO, DrawnLine, PlacedRun, measure_text

    width = measure_text(text, font_size=size)
    run = PlacedRun(
        text=text, x=left, width=width, font_size=size, bold=False, italic=False, color=color
    )
    return DrawnLine(top=baseline - BASELINE_RATIO * size, height=size * 1.25, runs=(run,))


def text_width(text: str, size: float) -> float:
    from apeSketch.textlayout import measure_text

    return measure_text(text, font_size=size)


def scale_bbox(scale: ScaleObject) -> BBox:
    """The bar's box: the bar, the gap and its label, ``BAR_HEIGHT`` tall."""
    x, y = bar_origin(scale)
    bar = bar_of(scale)
    width = bar.length_px + measure.BAR_TEXT_GAP + text_width(bar.label, measure.BAR_TEXT_SIZE)
    return BBox(x, y, x + width, y + measure.BAR_HEIGHT)


def scale_drawn_bbox(scale: ScaleObject) -> BBox | None:
    return scale_bbox(scale) if scale.bar else None


def _bar_parts(scale: ScaleObject) -> tuple[float, float, float, measure.Bar]:
    x, y = bar_origin(scale)
    bar = bar_of(scale)
    return x, y + measure.BAR_LINE_Y, x + bar.length_px, bar


def scale_svg(scale: ScaleObject, out: SvgOut) -> None:
    """The bar: an outlined strip, its left half filled, three ticks and the label."""
    sid = xml_escape(scale.scale_id)
    if not scale.bar:
        out.parts.append(f'<g data-scale-id="{sid}"/>')
        return
    from apeSketch.kinds.text import lines_svg

    x0, line_y, x1, bar = _bar_parts(scale)
    mid = (x0 + x1) / 2
    color = svg_color(BAR_COLOR)
    top = line_y - 4
    ticks = " ".join(
        f"M{num(t)},{num(line_y)} L{num(t)},{num(line_y - measure.BAR_TICK)}" for t in (x0, mid, x1)
    )
    parts = [
        f'<g data-scale-id="{sid}">',
        f'<rect x="{num(x0)}" y="{num(top)}" width="{num(mid - x0)}" height="4"'
        f' fill="{color}" stroke="none"/>',
        f'<rect x="{num(x0)}" y="{num(top)}" width="{num(x1 - x0)}" height="4"'
        f' fill="none" stroke="{color}" stroke-width="1"/>',
        f'<path d="{ticks}" fill="none" stroke="{color}" stroke-width="1"/>',
    ]
    line = text_line(bar.label, x1 + measure.BAR_TEXT_GAP, line_y, measure.BAR_TEXT_SIZE, BAR_COLOR)
    parts.extend(lines_svg([line], out))
    parts.append("</g>")
    out.parts.extend(parts)


def scale_pdf(scale: ScaleObject, out: PdfOut) -> None:
    if not scale.bar:
        return
    from apeSketch.kinds.text import lines_pdf

    pdf = out.pdf
    x0, line_y, x1, bar = _bar_parts(scale)
    mid = (x0 + x1) / 2
    pdf.saveState()
    pdf.setStrokeColorRGB(*rgb(BAR_COLOR))
    pdf.setFillColorRGB(*rgb(BAR_COLOR))
    pdf.setLineWidth(1)
    pdf.rect(x0, line_y - 4, mid - x0, 4, stroke=0, fill=1)
    pdf.rect(x0, line_y - 4, x1 - x0, 4, stroke=1, fill=0)
    for t in (x0, mid, x1):
        pdf.line(t, line_y, t, line_y - measure.BAR_TICK)
    pdf.restoreState()
    lines_pdf(
        [text_line(bar.label, x1 + measure.BAR_TEXT_GAP, line_y, measure.BAR_TEXT_SIZE, BAR_COLOR)],
        pdf,
    )


# ---------------------------------------------------------------- bindings


def scale_attach(scale: ScaleObject, page: Any) -> None:
    scale.page = page


def scale_binds(scale: ScaleObject) -> tuple[str, ...]:
    return () if scale.image_id is None else (scale.image_id,)


def scale_pin(scale: ScaleObject) -> dict[str, Any]:
    """Where the bound scale is now on the page (``KindSpec.pin``); empty when unbound."""
    if scale.image_id is None:
        return {}
    refs = page_ref_points(scale)
    return {
        "px_per_m": kept_px_per_m(scale),
        "bar": _held(bar_origin(scale)),
        "ref_points": None if refs is None else (_held(refs[0]), _held(refs[1])),
    }


def _held(point: Point) -> Point:
    """A page point a free scale stores: inside ``±COORD_MAX``."""
    return (limits.clamp_coord(point[0]), limits.clamp_coord(point[1]))


def unbind(scale: ScaleObject, pinned: Mapping[str, Any]) -> None:
    """Make the scale a page scale at the pinned scale and positions."""
    scale.px_per_m = float(pinned["px_per_m"])
    scale.x, scale.y = pinned["bar"]
    scale.ref_points = pinned["ref_points"]
    scale.image_id = None
    scale.ref_width = None
    scale.ref_height = None


def scale_release(scale: ScaleObject, pinned: Mapping[str, Any]) -> None:
    """Free the scale when its image left the page (``KindSpec.release``)."""
    if scale.image_id is None or not pinned:
        return
    page = scale.page
    if page is not None and page.get(scale.image_id) is not None:
        return
    unbind(scale, pinned)


def move_scale(scale: ScaleObject, dx: float, dy: float) -> None:
    """The generic ``move``: the bar moves (in the frame: a bound bar stays on its image)."""
    frame = frame_of(scale)
    scale.x = limits.clamp_coord(scale.x + dx / frame.kx)
    scale.y = limits.clamp_coord(scale.y + dy / frame.ky)


# ---------------------------------------------------------------- agents


def scale_summary(scale: ScaleObject, layout: Mapping[str, Any]) -> dict[str, Any]:
    """The scale now (page coordinates): its factors, image, bar and calibration."""
    sx, sy = factors(scale)
    refs = page_ref_points(scale)
    return {
        "px_per_m": scale.px_per_m,
        "px_per_m_now": {"x": sx, "y": sy},
        "image_id": scale.image_id,
        "units": scale.units,
        "precision": scale.precision,
        "bar": scale.bar,
        "bar_at": list(bar_origin(scale)),
        "bar_label": bar_of(scale).label,
        "ref_points": None if refs is None else [list(refs[0]), list(refs[1])],
        "ref_length": scale.ref_length,
    }


SCALE = register_kind(
    KindSpec(
        name=ScaleObject.KIND,
        cls=ScaleObject,
        collection="scales",
        id_field="scale_id",
        from_dict=ScaleObject.from_dict,
        bbox=scale_bbox,
        drawn_bbox=scale_drawn_bbox,
        svg=scale_svg,
        pdf=scale_pdf,
        summary=scale_summary,
        move=move_scale,
        attach=scale_attach,
        binds=scale_binds,
        pin=scale_pin,
        release=scale_release,
    )
)
