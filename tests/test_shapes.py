"""Shapes (spec 1.7): geometry, the five ops, auto-grow, layout, export, the board's twin."""

from __future__ import annotations

import io
import json
import math
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

import apeSketch.host
from apeSketch.agent.bodies import object_summary
from apeSketch.document import Document
from apeSketch.errors import BatchError, DocumentError
from apeSketch.export import page_to_pdf, page_to_png, page_to_svg, resolve_view
from apeSketch.geometry import bbox, drawn_bbox
from apeSketch.kinds.shape import (
    DASHES,
    SHAPE_PADDING,
    SHAPES,
    ShapeObject,
    corner_radius,
    dash_array,
    height_for_text,
    inner_rect,
    round_up,
)
from apeSketch.ops import (
    AddShape,
    SetShapeStyle,
    SetShapeText,
    TransformShape,
    op_from_dict,
    op_to_dict,
)
from apeSketch.textlayout import (
    layout_blocks,
    layout_shape,
    measure_request,
    page_layout,
    pages_layout,
    shape_draw_lines,
    shape_required_height,
)
from apeSketch.types import Page, parse_blocks

FIXTURE = Path(__file__).parent / "fixtures" / "shape_cases.json"
CASES: list[dict[str, Any]] = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]
STATIC = Path(apeSketch.host.__file__).resolve().parent / "static"
SVG = "{http://www.w3.org/2000/svg}"
LONG = "Shear wall W3 needs a boundary element where the compression exceeds the limit"
K = {"rect": 1.0, "round_rect": 1.0, "pill": 1.0, "ellipse": 1 / math.sqrt(2), "diamond": 0.5}


def _doc(**fields: Any) -> Document:
    doc = Document()
    add(doc, **fields)
    return doc


def add(doc: Document, shape_id: str = "sh1", **fields: Any) -> None:
    body: dict[str, Any] = {"op": "add_shape", "shape_id": shape_id, "width": 200, "height": 100}
    body.update(fields)
    doc.apply_dict(body)


def shape(doc: Document, shape_id: str = "sh1") -> ShapeObject:
    return doc.page().shapes[shape_id]


def needed_height(kind: str, content: str, width: float, **style: Any) -> float:
    """The box height an agent computes by hand: measure at the inner width, add padding."""
    inner_w = max(0.0, width * K[kind] - 2 * SHAPE_PADDING)
    body = {"content": content, "width": inner_w, "font_size": 20, **style}
    text_height = measure_request(body).text_height
    return round_up((text_height + 2 * SHAPE_PADDING) / K[kind])


# ---------------------------------------------------------------- geometry


def test_the_inner_rectangle_of_each_shape_by_hand() -> None:
    pad = SHAPE_PADDING
    assert inner_rect("rect", 0, 0, 200, 100) == (pad, pad, 200 - 2 * pad, 100 - 2 * pad)
    assert inner_rect("round_rect", 10, 20, 200, 100) == inner_rect("rect", 10, 20, 200, 100)
    assert inner_rect("pill", 10, 20, 200, 100) == inner_rect("rect", 10, 20, 200, 100)
    # A diamond's inscribed rectangle is half of each side, centred.
    assert inner_rect("diamond", 10, 20, 200, 100) == (
        10 + 50 + pad,
        20 + 25 + pad,
        100 - 2 * pad,
        50 - 2 * pad,
    )
    # An ellipse's is 1/sqrt(2) of each side, centred.
    ix, iy, iw, ih = inner_rect("ellipse", 0, 0, 200, 100)
    assert iw == pytest.approx(200 / math.sqrt(2) - 2 * pad)
    assert ih == pytest.approx(100 / math.sqrt(2) - 2 * pad)
    assert ix == pytest.approx((200 - 200 / math.sqrt(2)) / 2 + pad)
    assert iy == pytest.approx((100 - 100 / math.sqrt(2)) / 2 + pad)
    # The corners of the inscribed rectangle lie on the ellipse (less the padding).
    cx, cy = 100.0, 50.0
    corner = ((ix - pad - cx) / 100) ** 2 + ((iy - pad - cy) / 50) ** 2
    assert corner == pytest.approx(1.0)


def test_a_tiny_shape_has_an_empty_inner_rectangle_not_a_negative_one() -> None:
    assert inner_rect("rect", 0, 0, 8, 8)[2:] == (0.0, 0.0)
    assert inner_rect("diamond", 0, 0, 20, 20)[2:] == (0.0, 0.0)


def test_height_for_text_inverts_the_inner_rectangle() -> None:
    for kind in SHAPES:
        h = height_for_text(kind, 77.0)
        assert inner_rect(kind, 0, 0, 300, h)[3] == pytest.approx(77.0)


@pytest.mark.parametrize("case", CASES, ids=lambda c: f"{c['shape']}-{c['box']}")
def test_python_matches_the_shared_geometry_fixture(case: dict[str, Any]) -> None:
    x, y, w, h = case["box"]
    assert inner_rect(case["shape"], x, y, w, h) == pytest.approx(tuple(case["inner"]), rel=1e-9)
    assert corner_radius(case["shape"], w, h) == pytest.approx(case["radius"])
    for text_height, want in case["height_for_text"].items():
        got = round_up(height_for_text(case["shape"], float(text_height)))
        assert got == pytest.approx(want)


def test_dash_patterns_scale_with_the_stroke_width() -> None:
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))["dashes"]
    assert set(fixture) == set(DASHES)
    for dash, by_width in fixture.items():
        for width, want in by_width.items():
            assert list(dash_array(dash, float(width))) == pytest.approx(want)
    assert dash_array("solid", 3) == ()
    assert dash_array("dashed", 4) == tuple(2 * v for v in dash_array("dashed", 2))


def test_the_board_computes_the_same_geometry() -> None:
    """``static/kinds/shape.js`` over the same fixture, in node (skipped without it)."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    run = subprocess.run(
        [
            node,
            str(Path(__file__).parent / "fixtures" / "shape_check.mjs"),
            str(STATIC / "kinds" / "shape.js"),
            str(FIXTURE),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    result = json.loads(run.stdout)
    assert result["mismatches"] == []
    assert result["checked"] > 100


# ---------------------------------------------------------------- the object


def test_a_shape_round_trips_and_validates() -> None:
    doc = _doc(shape="pill", fill="#fff4d6", stroke=None, dash="dotted", opacity=0.5,
               content="a\nb", align="right", valign="bottom", auto_grow=False)  # fmt: skip
    obj = shape(doc)
    data = obj.to_dict()
    assert data["kind"] == "shape" and data["shape_id"] == data["id"] == "sh1"
    assert ShapeObject.from_dict(json.loads(json.dumps(data))) == obj
    assert [b["runs"][0]["text"] for b in data["blocks"]] == ["a", "b"]
    for bad in (
        {"shape": "star"},
        {"dash": "wavy"},
        {"align": "justify"},
        {"valign": "baseline"},
        {"opacity": 1.5},
        {"stroke_width": 0},
        {"width": 0},
        {"fill": ""},
        {"auto_grow": "yes"},
    ):
        with pytest.raises(ValueError):
            ShapeObject.from_dict({**data, **bad})


def test_an_old_file_without_the_later_fields_takes_the_defaults() -> None:
    minimal = {"shape_id": "s", "x": 1, "y": 2, "width": 30, "height": 40}
    obj = ShapeObject.from_dict(minimal)
    assert (obj.shape, obj.fill, obj.stroke, obj.dash, obj.opacity) == (
        "rect", None, "#111111", "solid", 1.0)  # fmt: skip
    assert (obj.align, obj.valign, obj.auto_grow, obj.layer) == ("center", "middle", True, "shapes")


def test_a_page_saves_and_loads_shapes_in_z_order() -> None:
    doc = Document()
    add(doc, "a", content="one")
    doc.apply_dict({"op": "add_text", "text_id": "t", "content": "x", "width": 50, "height": 40})
    add(doc, "b", shape="diamond", content="two")
    page = Page.from_dict(json.loads(json.dumps(doc.page().to_dict())))
    assert page.z_order == ["a", "t", "b"] and page.order_of("shape") == ["a", "b"]
    assert page == doc.page()


# ---------------------------------------------------------------- the ops


def test_every_shape_op_round_trips_the_wire() -> None:
    ops = [
        AddShape(shape_id="s", width=10, height=10, fill=None, stroke="#111111"),
        SetShapeStyle(shape_id="s", fill=None),
        SetShapeStyle(shape_id="s", stroke="#abcdef", dash="dashdot"),
        SetShapeText(shape_id="s", content="x", valign="top"),
        TransformShape(shape_id="s", x=1, y=2, width=3, height=4),
    ]
    for op in ops:
        wire = json.loads(json.dumps(op_to_dict(op)))
        assert op_from_dict(wire) == op


def test_add_shape_places_it_on_top_with_the_defaults() -> None:
    doc = _doc(x=30, y=40, content="hi", author="agent:t#1")
    obj = shape(doc)
    assert (obj.x, obj.y, obj.width, obj.height) == (30, 40, 200, 100)
    assert (obj.shape, obj.fill, obj.stroke, obj.stroke_width) == ("rect", None, "#111111", 2.0)
    assert (obj.font_size, obj.text_color, obj.author, obj.layer) == (20.0, "#111111", "agent:t#1",
                                                                      "shapes")  # fmt: skip
    assert doc.page().z_order == ["sh1"] and obj.z == 0
    add(doc, "sh2")
    assert doc.page().z_order == ["sh1", "sh2"] and shape(doc, "sh2").z == 1
    with pytest.raises(DocumentError, match="already exists"):
        add(doc, "sh1")


@pytest.mark.parametrize(
    "bad",
    [
        {"shape": "star"},
        {"width": 0},
        {"height": -1},
        {"dash": "wavy"},
        {"opacity": 2},
        {"stroke_width": -1},
        {"fill": "  "},
        {"align": "middle"},
        {"valign": "center"},
        {"text_color": ""},
        {"bold": 1},
        {"blocks": [{"kind": "table", "runs": []}]},
    ],
)
def test_add_shape_refuses_bad_fields(bad: dict[str, Any]) -> None:
    doc = Document()
    with pytest.raises(DocumentError):
        add(doc, **bad)
    assert doc.page().shapes == {} and doc.revision == 0


def test_set_shape_style_changes_only_what_it_names() -> None:
    doc = _doc(fill="#eeeeee", stroke="#222222", stroke_width=3, dash="dashed", opacity=0.8)
    doc.apply_dict({"op": "set_shape_style", "shape_id": "sh1", "fill": "#ff0000"})
    obj = shape(doc)
    assert (obj.fill, obj.stroke, obj.stroke_width, obj.dash, obj.opacity) == (
        "#ff0000", "#222222", 3.0, "dashed", 0.8)  # fmt: skip
    doc.apply_dict({"op": "set_shape_style", "shape_id": "sh1", "dash": "dotted", "opacity": 0.3})
    assert (obj.fill, obj.dash, obj.opacity) == ("#ff0000", "dotted", 0.3)
    doc.apply_dict({"op": "set_shape_style", "shape_id": "sh1", "shape": "ellipse"})
    assert obj.shape == "ellipse" and obj.fill == "#ff0000"


def test_a_null_clears_a_paint_and_absent_leaves_it() -> None:
    doc = _doc(fill="#eeeeee", stroke="#222222")
    doc.apply_dict({"op": "set_shape_style", "shape_id": "sh1", "fill": None})
    assert shape(doc).fill is None and shape(doc).stroke == "#222222"
    doc.apply_dict({"op": "set_shape_style", "shape_id": "sh1", "stroke": None})
    assert shape(doc).stroke is None
    wire = op_to_dict(SetShapeStyle(shape_id="sh1", stroke=None))
    assert wire["stroke"] is None and "fill" not in wire


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"shape": "star"},
        {"dash": "wavy"},
        {"opacity": -0.1},
        {"stroke_width": 0},
        {"fill": ""},
    ],
)
def test_set_shape_style_refuses_nothing_to_do_and_bad_values(body: dict[str, Any]) -> None:
    doc = _doc()
    before = json.dumps(doc.to_dict(), sort_keys=True)
    with pytest.raises(DocumentError):
        doc.apply_dict({"op": "set_shape_style", "shape_id": "sh1", **body})
    assert json.dumps(doc.to_dict(), sort_keys=True) == before


def test_set_shape_text_replaces_the_body_and_keeps_the_rest() -> None:
    doc = _doc(content="old", font_size=24, align="left", fill="#eeeeee")
    doc.apply_dict({"op": "set_shape_text", "shape_id": "sh1", "content": "new\nlines"})
    obj = shape(doc)
    assert obj.content == "new\nlines" and len(obj.blocks) == 2
    assert (obj.font_size, obj.align, obj.fill) == (24.0, "left", "#eeeeee")
    blocks = [{"kind": "ul", "indent": 0, "runs": [{"text": "Vu ", "bold": True}, {"text": "85"}]}]
    doc.apply_dict({"op": "set_shape_text", "shape_id": "sh1", "blocks": blocks})
    assert obj.content == "Vu 85" and obj.blocks[0].kind == "ul"
    doc.apply_dict({"op": "set_shape_text", "shape_id": "sh1", "valign": "bottom", "bold": True})
    assert (obj.valign, obj.bold, obj.content) == ("bottom", True, "Vu 85")
    with pytest.raises(DocumentError, match="at least one"):
        doc.apply_dict({"op": "set_shape_text", "shape_id": "sh1"})
    with pytest.raises(DocumentError, match="align"):
        doc.apply_dict({"op": "set_shape_text", "shape_id": "sh1", "align": "full"})


def test_transform_shape_moves_and_resizes_and_keeps_z() -> None:
    doc = _doc()
    add(doc, "sh2")
    doc.apply_dict({"op": "transform_shape", "shape_id": "sh1", "x": 5, "y": 6, "width": 70,
                    "height": 33})  # fmt: skip
    obj = shape(doc)
    assert (obj.x, obj.y, obj.width, obj.height, obj.z) == (5, 6, 70, 33, 0)
    with pytest.raises(DocumentError, match="positive"):
        doc.apply_dict({"op": "transform_shape", "shape_id": "sh1", "x": 0, "y": 0, "width": 0,
                        "height": 5})  # fmt: skip


def test_erase_shape_removes_it_from_the_page_and_the_z_order() -> None:
    doc = _doc()
    add(doc, "sh2")
    doc.apply_dict({"op": "erase_shape", "shape_id": "sh1"})
    assert doc.page().z_order == ["sh2"] and "sh1" not in doc.page().shapes
    with pytest.raises(DocumentError, match="unknown shape"):
        doc.apply_dict({"op": "erase_shape", "shape_id": "sh1"})


@pytest.mark.parametrize(
    "op",
    [
        {"op": "set_shape_style", "shape_id": "nope", "fill": "#fff"},
        {"op": "set_shape_text", "shape_id": "nope", "content": "x"},
        {"op": "transform_shape", "shape_id": "nope", "x": 0, "y": 0, "width": 1, "height": 1},
        {"op": "erase_shape", "shape_id": "nope"},
    ],
)
def test_an_unknown_shape_is_refused(op: dict[str, Any]) -> None:
    with pytest.raises(DocumentError, match="unknown shape"):
        _doc().apply_dict(op)


def test_a_locked_shape_refuses_edits_and_erase_until_unlocked() -> None:
    # The generic lock (spec item 10): set_lock, checked for every kind.
    doc = _doc(content="x")
    doc.apply_dict({"op": "set_lock", "ids": ["sh1"], "locked": True})
    for op in (
        {"op": "set_shape_style", "shape_id": "sh1", "fill": "#fff"},
        {"op": "set_shape_text", "shape_id": "sh1", "content": "y"},
        {"op": "transform_shape", "shape_id": "sh1", "x": 1, "y": 1, "width": 9, "height": 9},
        {"op": "erase_shape", "shape_id": "sh1"},
        {"op": "erase", "ids": ["sh1"]},
        {"op": "move", "ids": ["sh1"], "dx": 1, "dy": 1},
    ):
        with pytest.raises(DocumentError, match="shape 'sh1' is locked"):
            doc.apply_dict(op)
    assert shape(doc).content == "x"
    doc.apply_dict({"op": "set_lock", "ids": ["sh1"], "locked": False})
    doc.apply_dict({"op": "erase_shape", "shape_id": "sh1"})
    assert "sh1" not in doc.page().shapes


def test_a_batch_with_a_bad_shape_op_changes_nothing() -> None:
    doc = _doc()
    before = json.dumps(doc.to_dict(), sort_keys=True)
    with pytest.raises(BatchError) as err:
        doc.apply_batch(
            [
                {"op": "add_shape", "shape_id": "new", "width": 50, "height": 50},
                {"op": "set_shape_style", "shape_id": "sh1", "fill": "#123456"},
                {"op": "transform_shape", "shape_id": "$0", "x": 0, "y": 0, "width": 9,
                 "height": 9},  # fmt: skip
                {"op": "set_shape_style", "shape_id": "sh1", "dash": "wavy"},
            ]
        )
    assert err.value.index == 3
    assert json.dumps(doc.to_dict(), sort_keys=True) == before


def test_a_batch_can_add_a_shape_and_style_it_by_reference() -> None:
    doc = Document()
    result = doc.apply_batch(
        [
            {"op": "add_shape", "shape_id": "", "width": 120, "height": 60, "content": "Start"},
            {"op": "set_shape_style", "shape_id": "$0", "fill": "#dff2e1"},
        ],
        author="agent:bot#2",
    )
    new_id = result.ids[0]
    assert shape(doc, new_id).fill == "#dff2e1" and shape(doc, new_id).author == "agent:bot#2"


# ---------------------------------------------------------------- auto-grow


@pytest.mark.parametrize("kind", SHAPES)
def test_auto_grow_height_equals_the_measured_text_height_plus_padding(kind: str) -> None:
    doc = _doc(shape=kind, width=180, height=30, content=LONG)
    obj = shape(doc)
    assert obj.height == pytest.approx(needed_height(kind, LONG, 180))
    assert obj.height > 30
    # ... which is exactly what the inner rectangle needs: the text fits, with nothing to spare.
    layout = layout_shape(obj)
    assert inner_rect(kind, obj.x, obj.y, obj.width, obj.height)[3] >= layout.text_height - 1e-9
    assert shape_required_height(obj) == obj.height
    assert len(layout.lines) > 2  # it did wrap


def test_the_grown_height_is_the_text_height_plus_twice_the_padding_for_a_rect() -> None:
    doc = _doc(width=180, height=10, content=LONG, font_size=20)
    text_height = layout_blocks(
        parse_blocks(None, content=LONG), width=180 - 12, font_size=20
    ).text_height
    assert shape(doc).height == pytest.approx(text_height + 2 * SHAPE_PADDING, abs=0.01)


def test_auto_grow_never_shrinks_below_the_height_the_author_set() -> None:
    doc = _doc(height=300, content="short")
    assert shape(doc).height == 300
    doc.apply_dict({"op": "set_shape_text", "shape_id": "sh1", "content": LONG})
    assert shape(doc).height == 300  # the text fits in 300: untouched
    doc.apply_dict({"op": "transform_shape", "shape_id": "sh1", "x": 0, "y": 0, "width": 60,
                    "height": 300})  # fmt: skip
    grown = shape(doc).height
    assert grown > 300  # a narrower box wraps to more lines
    doc.apply_dict({"op": "set_shape_text", "shape_id": "sh1", "content": "x"})
    assert shape(doc).height == grown  # shorter text leaves the box as it is
    doc.apply_dict({"op": "transform_shape", "shape_id": "sh1", "x": 0, "y": 0, "width": 60,
                    "height": 60})  # fmt: skip
    assert shape(doc).height == 60  # the author can set it lower, once the text allows


def test_a_resize_cannot_cut_the_box_below_its_text() -> None:
    doc = _doc(width=200, height=200, content=LONG)
    need = shape_required_height(shape(doc))
    doc.apply_dict({"op": "transform_shape", "shape_id": "sh1", "x": 0, "y": 0, "width": 200,
                    "height": 20})  # fmt: skip
    assert shape(doc).height == need


@pytest.mark.parametrize("field", ["font_size", "bold"])
def test_text_defaults_that_change_the_height_grow_the_box(field: str) -> None:
    doc = _doc(width=240, height=60, content="Vu = 85 t over the wall length")
    before = shape(doc).height
    value: Any = 48 if field == "font_size" else True
    doc.apply_dict({"op": "set_shape_text", "shape_id": "sh1", field: value})
    assert shape(doc).height > before and shape(doc).height == shape_required_height(shape(doc))


def test_changing_the_shape_regrows_for_the_new_inner_rectangle() -> None:
    doc = _doc(width=200, height=40, content=LONG)
    rect_height = shape(doc).height
    doc.apply_dict({"op": "set_shape_style", "shape_id": "sh1", "shape": "diamond"})
    assert shape(doc).height > rect_height
    assert shape(doc).height == pytest.approx(needed_height("diamond", LONG, 200))


def test_auto_grow_off_leaves_the_height_alone_and_reports_the_overflow() -> None:
    doc = _doc(width=120, height=30, content=LONG, auto_grow=False)
    assert shape(doc).height == 30
    entry = page_layout(doc.page())["sh1"]
    assert entry["overflow"] is True
    assert entry["bbox"]["height"] == shape_required_height(shape(doc)) > 30  # type: ignore[index]
    doc.apply_dict({"op": "set_shape_text", "shape_id": "sh1", "auto_grow": True})
    assert shape(doc).height == shape_required_height(shape(doc))
    assert page_layout(doc.page())["sh1"]["overflow"] is False


def test_a_shape_with_no_text_never_grows() -> None:
    for content in ("", "   ", "\n"):
        doc = _doc(width=40, height=20, content=content)
        assert shape(doc).height == 20 and shape_required_height(shape(doc)) == 0.0


def test_an_unbreakable_word_wider_than_the_shape_overflows_without_growing_forever() -> None:
    doc = _doc(width=60, height=20, content="Supercalifragilisticexpialidocious")
    entry = page_layout(doc.page())["sh1"]
    assert entry["overflow"] is True and entry["lines"] == 1
    assert shape(doc).height == shape_required_height(shape(doc))


# ---------------------------------------------------------------- layout, boxes, agent view


def test_the_snapshot_layout_map_holds_the_shapes_text_layout() -> None:
    doc = _doc(shape="ellipse", width=220, height=40, content=LONG)
    doc.apply_dict({"op": "add_text", "text_id": "t", "content": "x", "width": 80, "height": 40})
    layout = pages_layout(doc.snapshot().pages.values())["p0"]
    assert set(layout) == {"sh1", "t"}
    entry = layout["sh1"]
    obj = shape(doc)
    assert entry["lines"] == len(layout_shape(obj).lines) and entry["overflow"] is False
    assert entry["bbox"] == {"x": 0.0, "y": 0.0, "width": 220.0, "height": obj.height}
    ix, iy, iw, ih = obj.inner_rect()
    assert entry["inner"] == {"x": ix, "y": iy, "width": iw, "height": ih}
    assert entry["content_height"] == obj.height


def test_the_box_is_the_stored_box_and_the_drawn_box_adds_half_the_stroke() -> None:
    doc = _doc(x=10, y=20, width=100, height=50, stroke_width=6)
    obj = shape(doc)
    box = bbox(obj)
    assert box is not None and (box.min_x, box.min_y, box.max_x, box.max_y) == (10, 20, 110, 70)
    drawn = drawn_bbox(obj)
    assert drawn is not None and (drawn.min_x, drawn.max_y) == (7, 73)
    doc.apply_dict({"op": "set_shape_style", "shape_id": "sh1", "stroke": None})
    assert drawn_bbox(obj) == bbox(obj)
    view = resolve_view(doc.page(), "content", margin=0)
    assert (view.min_x, view.max_x) == (10, 110)


def test_page_get_and_find_describe_a_shape() -> None:
    doc = _doc(shape="pill", content="Check shear", fill="#d6ecff", dash="dashed")
    layout = page_layout(doc.page())
    summary = object_summary(shape(doc), layout)
    assert summary["kind"] == "shape" and summary["shape"] == "pill"
    assert summary["content"] == "Check shear" and summary["fill"] == "#d6ecff"
    assert summary["dash"] == "dashed" and summary["lines"] == 1 and summary["overflow"] is False
    assert summary["bbox"] == {"x": 0.0, "y": 0.0, "width": 200.0, "height": 100.0}
    from apeSketch.kinds import spec_of

    assert spec_of(shape(doc)).search_text(shape(doc)) == "Check shear"  # type: ignore[misc]


# ---------------------------------------------------------------- drawing and export


def _svg_group(svg: str, shape_id: str) -> ET.Element:
    root = ET.fromstring(svg)
    return next(g for g in root.iter(f"{SVG}g") if g.attrib.get("data-shape-id") == shape_id)


def _outline(group: ET.Element) -> ET.Element:
    return next(
        el for el in group if el.tag in {f"{SVG}rect", f"{SVG}ellipse", f"{SVG}polygon"}
    )


def _line_words(group: ET.Element) -> dict[int, str]:
    lines: dict[int, str] = {}
    for el in group.iter(f"{SVG}text"):
        if el.attrib.get("data-marker") == "1":
            continue
        n = int(el.attrib["data-line"])
        lines[n] = lines.get(n, "") + (el.text or "")
    return lines


@pytest.mark.parametrize(
    ("kind", "tag"),
    [
        ("rect", "rect"),
        ("round_rect", "rect"),
        ("pill", "rect"),
        ("ellipse", "ellipse"),
        ("diamond", "polygon"),
    ],
)
def test_the_svg_draws_each_shape_with_its_paint(kind: str, tag: str) -> None:
    doc = _doc(shape=kind, x=40, y=50, width=240, height=120, fill="#d6ecff", stroke="#2f5d50",
               stroke_width=3, dash="dashed", opacity=0.5)  # fmt: skip
    group = _svg_group(page_to_svg(doc.page()), "sh1")
    outline = _outline(group)
    assert outline.tag == f"{SVG}{tag}"
    assert outline.attrib["fill"] == "#d6ecff" and outline.attrib["stroke"] == "#2f5d50"
    assert outline.attrib["stroke-width"] == "3"
    assert outline.attrib["stroke-dasharray"] == "12 9"
    assert outline.attrib["fill-opacity"] == "0.5" and outline.attrib["stroke-opacity"] == "0.5"
    if kind in ("round_rect", "pill"):
        assert float(outline.attrib["rx"]) == pytest.approx(corner_radius(kind, 240, 120))
    if kind == "pill":
        assert float(outline.attrib["rx"]) == 60
    if kind == "diamond":
        assert outline.attrib["points"] == "160,50 280,110 160,170 40,110"
    if kind == "ellipse":
        assert (outline.attrib["cx"], outline.attrib["rx"]) == ("160", "120")


def test_the_svg_leaves_out_what_has_no_paint() -> None:
    doc = _doc(fill=None, stroke=None, content="")
    group = _svg_group(page_to_svg(doc.page()), "sh1")
    assert list(group) == []  # the id stays in the draw order, nothing is drawn
    doc.apply_dict({"op": "set_shape_style", "shape_id": "sh1", "stroke": "#000000"})
    outline = _outline(_svg_group(page_to_svg(doc.page()), "sh1"))
    assert outline.attrib["fill"] == "none" and "stroke-dasharray" not in outline.attrib
    assert "fill-opacity" not in outline.attrib


@pytest.mark.parametrize("kind", SHAPES)
def test_the_svg_has_the_wrapped_lines_of_the_text(kind: str) -> None:
    doc = _doc(shape=kind, width=200, height=40, content=LONG, align="left", valign="top")
    obj = shape(doc)
    group = _svg_group(page_to_svg(doc.page()), "sh1")
    words = _line_words(group)
    laid = layout_shape(obj).lines
    assert len(laid) > 2 and len(words) == len(laid)
    for n, line in enumerate(laid):
        assert words[n] == "".join(line.text.split())
    # The first line's first word sits at the inner rectangle's left, 4 px in.
    first = next(group.iter(f"{SVG}text"))
    ix, iy, _, _ = obj.inner_rect()
    assert float(first.attrib["x"]) == pytest.approx(ix + 4, abs=0.01)
    lines = shape_draw_lines(obj)
    assert lines[0].top == pytest.approx(iy + 4)


def test_text_alignment_moves_the_lines_inside_the_inner_rectangle() -> None:
    def first_x(align: str, valign: str) -> tuple[float, float]:
        doc = _doc(width=300, height=200, content="Vu = 85 t", align=align, valign=valign)
        (line,) = shape_draw_lines(shape(doc))
        return line.runs[0].x, line.top

    left_x, top_y = first_x("left", "top")
    center_x, middle_y = first_x("center", "middle")
    right_x, bottom_y = first_x("right", "bottom")
    assert left_x < center_x < right_x and top_y < middle_y < bottom_y
    doc = _doc(width=300, height=200, content="Vu = 85 t", align="right", valign="bottom")
    obj = shape(doc)
    (line,) = shape_draw_lines(obj)
    ix, iy, iw, ih = obj.inner_rect()
    ink = layout_shape(obj).lines[0].ink_width
    assert line.runs[-1].x + line.runs[-1].width == pytest.approx(ix + 4 + (iw - 8 - ink) + ink)
    assert line.top + line.height + 2 + 4 == pytest.approx(iy + ih)  # block ends at the bottom
    mid = _doc(width=300, height=200, content="Vu", align="center", valign="middle")
    ((a, b),) = [(shape_draw_lines(shape(mid))[0], layout_shape(shape(mid)))]
    ix, iy, iw, ih = shape(mid).inner_rect()
    assert (a.top - 4 - iy) == pytest.approx(ih - b.text_height - (a.top - 4 - iy))


def test_list_blocks_get_markers_in_a_shape() -> None:
    doc = _doc(width=240, height=100, blocks=[
        {"kind": "ul", "indent": 0, "runs": [{"text": "flanges"}]},
        {"kind": "ol", "indent": 0, "runs": [{"text": "web"}]},
    ], align="left")  # fmt: skip
    lines = shape_draw_lines(shape(doc))
    assert [ln.marker.text for ln in lines if ln.marker] == ["\u2022", "1."]
    svg = page_to_svg(doc.page())
    assert svg.count('data-marker="1"') == 2


def test_text_is_clipped_to_the_shape_box() -> None:
    doc = _doc(width=100, height=30, content=LONG, auto_grow=False)
    svg = page_to_svg(doc.page())
    group = _svg_group(svg, "sh1")
    clip_group = next(g for g in group if g.attrib.get("data-shape-text") == "1")
    clip_id = clip_group.attrib["clip-path"][5:-1]
    clip = next(c for c in ET.fromstring(svg).iter(f"{SVG}clipPath") if c.attrib["id"] == clip_id)
    rect = clip[0]
    assert (rect.attrib["width"], rect.attrib["height"]) == ("100", "30")
    # Lines that start below the box are not emitted at all.
    assert max(int(el.attrib["data-line"]) for el in group.iter(f"{SVG}text")) < len(
        layout_shape(shape(doc)).lines
    )


def test_a_shape_exports_to_pdf_and_png() -> None:
    pytest.importorskip("reportlab")
    pytest.importorskip("resvg_py")
    image_mod = pytest.importorskip("PIL.Image")
    doc = _doc(shape="ellipse", x=20, y=20, width=200, height=120, fill="#2f5d50", stroke=None,
               content="Vu", text_color="#ffffff")  # fmt: skip
    pdf = page_to_pdf(doc.page())
    assert pdf.startswith(b"%PDF") and b"/Count 1" in pdf
    png = page_to_png(doc.page(), fit="content", margin=10)
    image = image_mod.open(io.BytesIO(png)).convert("RGB")
    w, h = image.size
    assert image.getpixel((w // 2, h // 2 + 30)) == (0x2F, 0x5D, 0x50)  # inside the ellipse
    assert image.getpixel((14, 14)) != (0x2F, 0x5D, 0x50)  # the box corner is outside it
    # The white text is drawn on the fill: some pixels near the middle are not the fill.
    middle = [image.getpixel((x, h // 2)) for x in range(w // 2 - 20, w // 2 + 20)]
    assert any(px != (0x2F, 0x5D, 0x50) for px in middle)


def test_the_diamond_png_is_a_diamond_not_a_rectangle() -> None:
    pytest.importorskip("resvg_py")
    image_mod = pytest.importorskip("PIL.Image")
    doc = _doc(shape="diamond", x=0, y=0, width=200, height=100, fill="#c64a1a", stroke=None)
    png = page_to_png(doc.page(), fit=(0, 0, 200, 100))
    image = image_mod.open(io.BytesIO(png)).convert("RGB")
    assert image.getpixel((100, 50)) == (0xC6, 0x4A, 0x1A)
    assert image.getpixel((8, 8)) != (0xC6, 0x4A, 0x1A)  # a rectangle would fill this corner
    assert image.getpixel((100, 8)) == (0xC6, 0x4A, 0x1A)  # the top point's column is filled


def test_the_pdf_draws_dashes_and_every_shape_kind() -> None:
    pytest.importorskip("reportlab")
    doc = Document()
    for i, kind in enumerate(SHAPES):
        add(doc, f"s{i}", shape=kind, x=10 + 120 * i, y=10, width=100, height=60, fill="#eeeeee",
            dash=DASHES[i % len(DASHES)], opacity=0.7, content="x")  # fmt: skip
    first = page_to_pdf(doc.page())
    assert first == page_to_pdf(doc.page())  # deterministic
    assert b" d\n" in _inflate(first) or b"[" in _inflate(first)


def _inflate(pdf: bytes) -> bytes:
    """The page content of a reportlab PDF (ASCII85 + Flate by default), best effort."""
    import re
    import zlib
    from base64 import a85decode

    out = b""
    for match in re.finditer(rb"stream\r?\n(.*?)endstream", pdf, re.S):
        raw = match.group(1).strip()
        try:
            raw = a85decode(raw, adobe=raw.startswith(b"<~"))
        except ValueError:
            pass
        try:
            out += zlib.decompress(raw)
        except zlib.error:
            out += raw
    return out


# ---------------------------------------------------------------- the registries stay whole


def test_the_shape_ops_have_footprints_and_registered_names() -> None:
    from apeSketch.ops._base import REGISTRY

    names = {"add_shape", "set_shape_style", "set_shape_text", "transform_shape", "erase_shape"}
    assert names <= set(REGISTRY)
    assert REGISTRY["add_shape"].footprint.creates == "shape_id"
    for name in names - {"add_shape"}:
        assert REGISTRY[name].footprint.targets == ("shape_id",)


def test_the_board_module_mirrors_the_five_ops() -> None:
    source = (STATIC / "kinds" / "shape.js").read_text(encoding="utf-8")
    ops = ("add_shape", "set_shape_style", "set_shape_text", "transform_shape", "erase_shape")
    for name in ops:
        assert f"\n    {name}(page, op, b) {{" in source
        assert f'"{name}"' in source or f"{name}:" in source  # an undo inverse names it
