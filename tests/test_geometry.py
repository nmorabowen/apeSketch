"""bbox(obj) for every page object kind (spec 0.1)."""

from __future__ import annotations

import math
import re

import pytest

from apeSketch.document import Document
from apeSketch.export import page_to_svg
from apeSketch.geometry import (
    BBox,
    bbox,
    stored_text_box,
    stroke_draw_width,
    union_bbox,
)
from apeSketch.types import ImageObject, InkPoint, Page, Stroke, StrokeStyle, TextObject


def _stroke(
    points: list[tuple[float, float]],
    *,
    width: float = 4.0,
    kind: str = "pen",
    tip: str = "round",
    pressures: list[float] | None = None,
) -> Stroke:
    ps = pressures if pressures is not None else [0.5] * len(points)
    return Stroke(
        stroke_id="s",
        points=[InkPoint(x, y, float(i), p) for i, ((x, y), p) in enumerate(zip(points, ps))],
        style=StrokeStyle(width=width, kind=kind, tip=tip),
    )


def test_stroke_box_is_points_plus_half_the_width() -> None:
    box = bbox(_stroke([(10, 20), (50, 5), (30, 40)], width=4))
    assert box == BBox(8, 3, 52, 42)
    assert box is not None and box.width == 44 and box.height == 39


def test_single_point_stroke_is_a_square_of_its_width() -> None:
    assert bbox(_stroke([(10, 10)], width=6)) == BBox(7, 7, 13, 13)


def test_chalk_is_drawn_wider_and_boxed_wider() -> None:
    chalk = _stroke([(0, 0), (100, 0)], width=10, kind="chalk")
    assert stroke_draw_width(chalk) == pytest.approx(16.0)
    assert bbox(chalk) == BBox(-8, -8, 108, 8)


def test_pressure_varying_stroke_is_boxed_by_its_widest_segment() -> None:
    # Segment mid pressures 0.6 and 0.9: a fountain pen draws 4 * (0.45 + 0.9 * 1.8).
    stroke = _stroke(
        [(0, 0), (10, 0), (20, 0)], width=4, kind="fountain", pressures=[0.2, 1.0, 0.8]
    )
    widest = 4 * (0.45 + 0.9 * 1.8)
    assert stroke_draw_width(stroke) == pytest.approx(widest)
    box = bbox(stroke)
    assert box is not None
    assert box.min_y == pytest.approx(-widest / 2) and box.max_x == pytest.approx(20 + widest / 2)


def test_square_tip_pads_for_the_cap_corner() -> None:
    stroke = _stroke([(0, 0), (10, 10)], width=4, tip="square")
    pad = stroke_draw_width(stroke) * math.sqrt(2) / 2
    assert bbox(stroke) == BBox(-pad, -pad, 10 + pad, 10 + pad)


@pytest.mark.parametrize(
    ("kind", "tip", "pressures"),
    [
        ("pen", "round", [0.5, 0.5]),
        ("pen", "square", [0.1, 0.9]),
        ("fountain", "round", [0.3, 0.8]),
        ("chalk", "round", [0.5, 0.5]),
        ("chalk", "round", [0.2, 0.7]),
        ("pen", "square", [0.5, 0.5]),
        ("pen", "chisel", [0.4, 0.4]),
    ],
)
def test_draw_width_is_the_widest_the_svg_export_draws(
    kind: str, tip: str, pressures: list[float]
) -> None:
    stroke = _stroke([(0, 0), (30, 40)], width=3, kind=kind, tip=tip, pressures=pressures)
    page = Page(page_id="p0")
    page.add(stroke)
    widths = [float(w) for w in re.findall(r'stroke-width="([0-9.]+)"', page_to_svg(page))]
    assert widths, "the export drew no stroked path"
    assert max(widths) == pytest.approx(stroke_draw_width(stroke), abs=1e-3)


def test_stroke_without_points_has_no_box() -> None:
    assert bbox(Stroke(stroke_id="empty")) is None


def test_image_box_is_its_rectangle() -> None:
    image = ImageObject(image_id="i", asset_id="a", x=5, y=-10, width=100, height=50)
    assert bbox(image) == BBox(5, -10, 105, 40)


def test_text_box_is_the_stored_box_until_layout_lands() -> None:
    text = TextObject(text_id="t", content="hello", x=1, y=2, width=300, height=40)
    assert bbox(text) == stored_text_box(text) == BBox(1, 2, 301, 42)


def test_text_measure_seam_replaces_the_stored_box() -> None:
    text = TextObject(text_id="t", content="a long line", x=0, y=0, width=50, height=20)
    measured = BBox(0, 0, 50, 75)  # e.g. three wrapped lines overflowing the box
    assert bbox(text, text_measure=lambda _t: measured) == measured
    # Strokes and images ignore the text measure.
    image = ImageObject(image_id="i", asset_id="a", x=0, y=0, width=1, height=1)
    assert bbox(image, text_measure=lambda _t: measured) == BBox(0, 0, 1, 1)


def test_union_skips_objects_without_a_box() -> None:
    doc = Document()
    doc.apply_dict({"op": "begin_stroke", "stroke_id": "empty"})
    assert union_bbox(doc.page().objects()) is None
    doc.apply_dict(
        {
            "op": "add_stroke",
            "stroke_id": "s",
            "points": [[0, 0, 0, 0.5], [10, 10, 1, 0.5]],
            "style": {"width": 2},
        }
    )
    doc.apply_dict(
        {
            "op": "add_text",
            "text_id": "t",
            "content": "x",
            "x": 1200,
            "y": 900,
            "width": 200,
            "height": 30,
        }
    )
    assert union_bbox(doc.page().objects()) == BBox(-1, -1, 1400, 930)


def test_bbox_helpers() -> None:
    a = BBox.from_rect(10, 10, -5, 20)  # negative width normalises
    assert a == BBox(5, 10, 10, 30)
    assert a.to_dict() == {"x": 5, "y": 10, "width": 5, "height": 20}
    assert a.intersects(BBox(9, 29, 12, 40))
    assert not a.intersects(BBox(11, 0, 20, 5))
    assert a.union(BBox(0, 0, 1, 1)) == BBox(0, 0, 10, 30)
