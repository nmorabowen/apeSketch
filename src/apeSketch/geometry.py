"""Bounding boxes for page objects (page space, CSS px, top-left origin).

``bbox(obj)`` covers every object kind on a page:

- **stroke**: its points, grown by half the widest width ``export.page_to_svg``
  draws it with (pressure, pen kind and tip as there; chalk is drawn wider).
  Square caps reach ``sqrt(2)/2`` of the width past an end on a diagonal and
  chisel quads ``0.55``, so those pads are used instead of one half. A
  stroke with no points has no box (``None``).
- **image**: its placed rectangle.
- **text**: its stored box (``x, y, width, height``) by default. Pass
  ``text_measure=textlayout.measured_text_box`` for the measured box: the
  stored box grown to hold the laid-out text (spec 0.3). The default stays the
  stored box so this module needs no fonts.

The stroke width rules live here, not in ``export``, so the SVG export and
the boxes cannot drift apart.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from apeSketch.types import ImageObject, PageObject, Stroke, TextObject

CHALK_WIDTH_FACTOR = 1.6
"""Constant-pressure chalk is drawn this many times its nominal width."""

PRESSURE_VARIES = 0.02
"""A stroke whose pressures differ from the first by more than this is drawn per segment."""


@dataclass(frozen=True, slots=True)
class BBox:
    """Axis-aligned box. ``min_*`` <= ``max_*``."""

    min_x: float
    min_y: float
    max_x: float
    max_y: float

    @property
    def width(self) -> float:
        return self.max_x - self.min_x

    @property
    def height(self) -> float:
        return self.max_y - self.min_y

    def union(self, other: BBox) -> BBox:
        return BBox(
            min(self.min_x, other.min_x),
            min(self.min_y, other.min_y),
            max(self.max_x, other.max_x),
            max(self.max_y, other.max_y),
        )

    def intersects(self, other: BBox) -> bool:
        return not (
            other.min_x > self.max_x
            or other.max_x < self.min_x
            or other.min_y > self.max_y
            or other.max_y < self.min_y
        )

    def to_dict(self) -> dict[str, float]:
        return {"x": self.min_x, "y": self.min_y, "width": self.width, "height": self.height}

    @classmethod
    def from_rect(cls, x: float, y: float, width: float, height: float) -> BBox:
        return cls(min(x, x + width), min(y, y + height), max(x, x + width), max(y, y + height))


TextMeasure = Callable[[TextObject], BBox]
"""Returns the laid-out box of a text object (``textlayout.measured_text_box``)."""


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


def stored_text_box(text: TextObject) -> BBox:
    """The text box as stored (the window the board clips text to)."""
    return BBox.from_rect(text.x, text.y, text.width, text.height)


def _stroke_pad(stroke: Stroke) -> float:
    width = stroke_draw_width(stroke)
    tip = stroke_tip(stroke)
    if tip == "square":
        return width * math.sqrt(2.0) / 2.0
    if tip == "chisel" and pressure_varies(stroke) and len(stroke.points) >= 2:
        return width * 0.55
    return width / 2.0


def bbox(obj: PageObject, *, text_measure: TextMeasure | None = None) -> BBox | None:
    """Bounding box of any page object; ``None`` for a stroke with no points."""
    if isinstance(obj, Stroke):
        if not obj.points:
            return None
        pad = _stroke_pad(obj)
        xs = [p.x for p in obj.points]
        ys = [p.y for p in obj.points]
        return BBox(min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)
    if isinstance(obj, ImageObject):
        return BBox.from_rect(obj.x, obj.y, obj.width, obj.height)
    measure = text_measure if text_measure is not None else stored_text_box
    return measure(obj)


def union_bbox(
    objects: Iterable[PageObject], *, text_measure: TextMeasure | None = None
) -> BBox | None:
    """Box around every object that has one; ``None`` when none does."""
    out: BBox | None = None
    for obj in objects:
        box = bbox(obj, text_measure=text_measure)
        if box is None:
            continue
        out = box if out is None else out.union(box)
    return out
