"""Bounding boxes for page objects (page space, CSS px, top-left origin).

``bbox(obj)`` covers every object kind on a page; each kind gives its own box
in its ``apeSketch.kinds`` module (``KindSpec.bbox``):

- **stroke**: its points, grown by half the widest width ``export.page_to_svg``
  draws it with (pressure, pen kind and tip as there; chalk is drawn wider).
  A smooth ribbon (a real pen's round tip) counts as its full width throughout.
  Square caps reach ``sqrt(2)/2`` of the width past an end on a diagonal and
  chisel quads ``0.55``, so those pads are used instead of one half. A
  stroke with no points has no box (``None``).
- **image**: its placed rectangle.
- **text**: its stored box (``x, y, width, height``) by default. Pass
  ``text_measure=textlayout.measured_text_box`` for the measured box: the
  stored box grown to hold the laid-out text (spec 0.3). The default stays the
  stored box so this module needs no fonts.

``drawn_bbox`` is the box an export draws into (``KindSpec.drawn_bbox``: text
measured, every other kind as ``bbox``).

The stroke width rules live in ``kinds/stroke.py`` and are re-exported here,
so the SVG export and the boxes cannot drift apart.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable

from apeSketch.kinds import BBox, PageObject, spec_of
from apeSketch.kinds.stroke import (
    CHALK_WIDTH_FACTOR,
    PRESSURE_VARIES,
    pressure_varies,
    stroke_draw_width,
    stroke_tip,
    uniform_stroke_width,
    width_at_pressure,
)
from apeSketch.kinds.text import TextObject, stored_text_box

__all__ = [
    "CHALK_WIDTH_FACTOR",
    "PRESSURE_VARIES",
    "BBox",
    "TextMeasure",
    "bbox",
    "drawn_bbox",
    "drawn_union_bbox",
    "pressure_varies",
    "stored_text_box",
    "stroke_draw_width",
    "stroke_tip",
    "uniform_stroke_width",
    "union_bbox",
    "width_at_pressure",
]

TextMeasure = Callable[[TextObject], BBox]
"""Returns the laid-out box of a text object (``textlayout.measured_text_box``)."""


def bbox(obj: PageObject, *, text_measure: TextMeasure | None = None) -> BBox | None:
    """Bounding box of any page object; ``None`` for a stroke with no points."""
    if text_measure is not None and isinstance(obj, TextObject):
        return text_measure(obj)
    return spec_of(obj).bbox(obj)


def drawn_bbox(obj: PageObject) -> BBox | None:
    """The box the export draws ``obj`` into (text measured); ``None`` when it has none."""
    spec = spec_of(obj)
    return (spec.drawn_bbox or spec.bbox)(obj)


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


def drawn_union_bbox(objects: Iterable[PageObject]) -> BBox | None:
    """Box around every object as drawn (``drawn_bbox``); ``None`` when none has one."""
    out: BBox | None = None
    for obj in objects:
        box = drawn_bbox(obj)
        if box is None:
            continue
        out = box if out is None else out.union(box)
    return out
