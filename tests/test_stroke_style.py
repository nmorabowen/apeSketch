"""Stroke styles (spec 1.9): dash, heads, closed and fill, on the style and its op."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from typing import Any

import pytest

from apeSketch.document import Document
from apeSketch.errors import DocumentError
from apeSketch.export import page_to_pdf, page_to_png, page_to_svg
from apeSketch.kinds._render import dash_array, end_direction, head_parts, head_size
from apeSketch.kinds.stroke import Stroke, stroke_bbox, stroke_shapes
from apeSketch.ops import AddStroke, SetStrokeStyle, op_from_dict, op_to_dict
from apeSketch.types import InkPoint, StrokeStyle

SVG = "{http://www.w3.org/2000/svg}"
LINE = tuple(InkPoint(10.0 + 20.0 * i, 50.0, float(i), 0.5) for i in range(6))
BOX = (
    InkPoint(10.0, 10.0, 0.0, 0.5),
    InkPoint(90.0, 10.0, 1.0, 0.5),
    InkPoint(90.0, 70.0, 2.0, 0.5),
    InkPoint(10.0, 70.0, 3.0, 0.5),
)


def _doc(style: StrokeStyle | None = None, points: tuple[InkPoint, ...] = LINE) -> Document:
    doc = Document()
    doc.apply(AddStroke(stroke_id="s1", points=points, style=style))
    return doc


def _style(doc: Document, sid: str = "s1") -> StrokeStyle:
    return doc.page().strokes[sid].style


def _paths(svg: str) -> list[ET.Element]:
    root = ET.fromstring(svg)
    return [el for el in root.iter(f"{SVG}path") if el.get("data-stroke-id")]


# ---------------------------------------------------------------- defaults / saving


def test_old_style_loads_with_defaults() -> None:
    style = StrokeStyle.from_dict({"color": "#222222", "width": 3, "kind": "pen", "tip": "round"})
    assert style.dash == "solid"
    assert (style.head_start, style.head_end) == ("none", "none")
    assert style.closed is False
    assert style.fill is None
    assert not style.decorated


def test_default_style_saves_the_old_four_keys() -> None:
    assert list(StrokeStyle().to_dict()) == ["color", "width", "kind", "tip"]
    saved = json.dumps(_doc(StrokeStyle()).to_dict(), sort_keys=True)
    assert "dash" not in saved and "head_" not in saved and "closed" not in saved


def test_untouched_old_document_saves_byte_identically() -> None:
    doc = _doc(StrokeStyle(color="#123456", width=2.5))
    first = json.dumps(doc.to_dict(), sort_keys=True)
    again = Document.from_dict(json.loads(first))
    assert json.dumps(again.to_dict(), sort_keys=True) == first


def test_non_default_fields_round_trip() -> None:
    style = StrokeStyle(
        dash="dashdot", head_start="dot", head_end="triangle", closed=True, fill="#cfe8ff"
    )
    data = style.to_dict()
    assert data["dash"] == "dashdot" and data["closed"] is True and data["fill"] == "#cfe8ff"
    assert StrokeStyle.from_dict(data) == style
    doc = _doc(style)
    assert _style(Document.from_dict(json.loads(json.dumps(doc.to_dict())))) == style


@pytest.mark.parametrize(
    "bad",
    [
        {"dash": "wavy"},
        {"head_start": "star"},
        {"head_end": 3},
        {"closed": "yes"},
        {"fill": 7},
        {"fill": " "},
    ],
)
def test_bad_style_fields_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        StrokeStyle.from_dict(bad)


# ---------------------------------------------------------------- set_stroke_style


def test_partial_update_changes_only_the_fields_given() -> None:
    doc = _doc(StrokeStyle(color="#111111", width=4.0, kind="fountain", tip="chisel"))
    doc.apply(SetStrokeStyle(stroke_ids=("s1",), dash="dashed", head_end="arrow"))
    style = _style(doc)
    assert (style.dash, style.head_end, style.head_start) == ("dashed", "arrow", "none")
    assert (style.color, style.width) == ("#111111", 4.0)
    assert (style.kind, style.tip) == ("fountain", "chisel")
    doc.apply(SetStrokeStyle(stroke_ids=("s1",), closed=True, fill="#abcdef"))
    style = _style(doc)
    assert style.closed and style.fill == "#abcdef"
    assert (style.dash, style.head_end) == ("dashed", "arrow")  # untouched by the second op


def test_fill_none_and_null_clear_the_fill() -> None:
    doc = _doc(StrokeStyle(closed=True, fill="#abcdef"))
    doc.apply(SetStrokeStyle(stroke_ids=("s1",), fill="none"))
    assert _style(doc).fill is None
    doc.apply(SetStrokeStyle(stroke_ids=("s1",), fill="#00ff00"))
    doc.apply_dict({"op": "set_stroke_style", "stroke_ids": ["s1"], "fill": None})
    assert _style(doc).fill is None
    assert _style(doc).closed  # clearing the fill does not open the stroke


def test_set_stroke_style_wire_roundtrip() -> None:
    op = SetStrokeStyle(
        stroke_ids=("a", "b"), dash="dotted", head_start="bar", closed=False, fill="none"
    )
    payload = op_to_dict(op)
    assert payload["closed"] is False  # an explicit false is sent, not dropped
    assert op_from_dict(payload) == op


@pytest.mark.parametrize(
    "bad",
    [
        {"stroke_ids": ["s1"]},
        {"stroke_ids": ["s1"], "dash": "wavy"},
        {"stroke_ids": ["s1"], "head_start": "star"},
        {"stroke_ids": ["s1"], "closed": 1},
        {"stroke_ids": ["s1"], "fill": 5},
        {"stroke_ids": ["s1"], "fill": " "},
    ],
)
def test_set_stroke_style_refuses_bad_payloads(bad: dict[str, Any]) -> None:
    with pytest.raises(DocumentError):
        op_from_dict({"op": "set_stroke_style", **bad})


def test_refused_restyle_changes_nothing() -> None:
    doc = _doc()
    with pytest.raises(DocumentError):
        doc.apply(SetStrokeStyle(stroke_ids=("s1", "ghost"), dash="dashed"))
    assert _style(doc).dash == "solid"


# ---------------------------------------------------------------- geometry helpers


def test_dash_pattern_scales_with_width() -> None:
    assert dash_array("solid", 3) == ()
    assert dash_array("dashed", 2) == (8.0, 6.0)
    assert dash_array("dashed", 4) == (16.0, 12.0)
    assert len(dash_array("dashdot", 2)) == 4
    assert dash_array("dotted", 2)[1] == 4.0


def test_head_parts_shapes_and_direction() -> None:
    assert head_parts("none", 0, 0, 1, 0, 2) == []
    assert head_parts("arrow", 0, 0, 0, 0, 2) == []
    size = head_size(2.0)
    (arrow,) = head_parts("arrow", 100.0, 0.0, 1.0, 0.0, 2.0)
    assert arrow.shape == "open" and arrow.points[1] == (100.0, 0.0)
    assert arrow.points[0][0] == pytest.approx(100.0 - size)
    (tri,) = head_parts("triangle", 100.0, 0.0, 5.0, 0.0, 2.0)
    assert tri.shape == "filled" and len(tri.points) == 3
    (dot,) = head_parts("dot", 100.0, 0.0, 1.0, 0.0, 2.0)
    assert dot.shape == "circle" and dot.points[0][0] < 100.0
    (bar,) = head_parts("bar", 100.0, 0.0, 1.0, 0.0, 2.0)
    assert bar.points[0][0] == bar.points[1][0] == 100.0


def test_end_direction_points_out_of_the_line() -> None:
    pts = [(0.0, 0.0), (0.2, 0.0), (10.0, 0.0)]
    assert end_direction(pts, at_start=False) == (10.0, 0.0, 9.8, 0.0)
    x, y, dx, dy = end_direction(pts, at_start=True) or (0, 0, 0, 0)
    assert (x, y) == (0.0, 0.0) and dx < 0 and dy == 0
    assert end_direction([(1.0, 1.0), (1.0, 1.0)], at_start=True) is None
    assert end_direction([(1.0, 1.0)], at_start=False) is None


def test_decorated_stroke_is_one_shape_even_with_varying_pressure() -> None:
    pts = tuple(InkPoint(10.0 * i, 0.0, float(i), 0.1 + 0.15 * i) for i in range(6))
    plain = Stroke(stroke_id="p", points=list(pts), style=StrokeStyle(tip="square"))
    dashed = Stroke(
        stroke_id="d", points=list(pts), style=StrokeStyle(tip="square", dash="dashed")
    )
    assert len(stroke_shapes(plain)) > 1
    (shape,) = stroke_shapes(dashed)
    assert shape.dash and len(shape.points) == 6


def test_heads_grow_the_box_only_when_open() -> None:
    plain = Stroke(stroke_id="a", points=list(LINE), style=StrokeStyle(width=4.0))
    arrow = Stroke(stroke_id="b", points=list(LINE), style=StrokeStyle(width=4.0, head_end="arrow"))
    closed = Stroke(
        stroke_id="c", points=list(BOX), style=StrokeStyle(width=4.0, head_end="arrow", closed=True)
    )
    box_plain = stroke_bbox(plain)
    box_arrow = stroke_bbox(arrow)
    assert box_plain is not None and box_arrow is not None
    assert box_arrow.max_x > box_plain.max_x
    plain_closed = Stroke(stroke_id="d", points=list(BOX), style=StrokeStyle(width=4.0))
    assert stroke_bbox(closed) == stroke_bbox(plain_closed)


# ---------------------------------------------------------------- exports


def test_svg_dashed_stroke_has_dasharray() -> None:
    svg = page_to_svg(_doc(StrokeStyle(width=2.0, dash="dashed")).page())
    (path,) = _paths(svg)
    assert path.get("stroke-dasharray") is not None
    assert re.fullmatch(r"[\d.]+ [\d.]+", path.get("stroke-dasharray") or "")
    solid = _paths(page_to_svg(_doc().page()))[0]
    assert solid.get("stroke-dasharray") is None


def test_svg_dotted_uses_round_caps_even_with_a_chisel_tip() -> None:
    svg = page_to_svg(_doc(StrokeStyle(dash="dotted", tip="chisel")).page())
    (path,) = _paths(svg)
    assert path.get("stroke-linecap") == "round"


@pytest.mark.parametrize(
    ("head", "tag"),
    [("arrow", "polyline"), ("triangle", "polygon"), ("dot", "circle"), ("bar", "polyline")],
)
def test_svg_heads_are_drawn_at_the_ends(head: str, tag: str) -> None:
    svg = page_to_svg(_doc(StrokeStyle(width=3.0, head_start=head, head_end=head)).page())
    parts = [el for el in ET.fromstring(svg).iter(f"{SVG}{tag}") if el.get("data-part") == "head"]
    assert len(parts) == 2
    none = page_to_svg(_doc().page())
    assert 'data-part="head"' not in none


def test_svg_head_end_only_draws_one_head_at_the_last_point() -> None:
    svg = page_to_svg(_doc(StrokeStyle(width=2.0, head_end="triangle")).page())
    (head,) = [
        el for el in ET.fromstring(svg).iter(f"{SVG}polygon") if el.get("data-part") == "head"
    ]
    xs = [float(p.split(",")[0]) for p in (head.get("points") or "").split()]
    assert max(xs) == pytest.approx(LINE[-1].x)  # the tip sits on the last point


def test_svg_closed_with_fill() -> None:
    svg = page_to_svg(_doc(StrokeStyle(closed=True, fill="#cfe8ff"), BOX).page())
    (path,) = _paths(svg)
    assert (path.get("d") or "").endswith(" Z")
    assert path.get("fill") == "#cfe8ff"


def test_svg_closed_without_fill_and_open_with_fill() -> None:
    (closed,) = _paths(page_to_svg(_doc(StrokeStyle(closed=True), BOX).page()))
    assert closed.get("fill") == "none" and (closed.get("d") or "").endswith(" Z")
    (opened,) = _paths(page_to_svg(_doc(StrokeStyle(fill="#cfe8ff"), BOX).page()))
    assert opened.get("fill") == "none" and " Z" not in (opened.get("d") or "")


def test_closed_stroke_draws_no_heads() -> None:
    svg = page_to_svg(_doc(StrokeStyle(closed=True, head_end="arrow"), BOX).page())
    assert 'data-part="head"' not in svg


def test_png_and_pdf_render_styled_strokes() -> None:
    pytest.importorskip("resvg_py")
    pytest.importorskip("reportlab")
    style = StrokeStyle(width=3.0, dash="dashed", head_start="dot", head_end="arrow")
    closed = StrokeStyle(closed=True, fill="#cfe8ff", dash="dotted")
    doc = _doc(style)
    doc.apply(AddStroke(stroke_id="s2", points=BOX, style=closed))
    page = doc.page()
    assert page_to_png(page)[:8] == b"\x89PNG\r\n\x1a\n"
    assert page_to_pdf(page).startswith(b"%PDF")


def test_filled_shape_changes_the_png() -> None:
    pil = pytest.importorskip("PIL.Image")
    pytest.importorskip("resvg_py")
    import io

    def centre(style: StrokeStyle) -> tuple[int, ...]:
        png = page_to_png(_doc(style, BOX).page(), fit="content")
        image = pil.open(io.BytesIO(png)).convert("RGB")
        return image.getpixel((image.width // 2, image.height // 2))

    assert centre(StrokeStyle(closed=True, fill="#ff0000")) == (255, 0, 0)
    assert centre(StrokeStyle(closed=True)) != (255, 0, 0)
