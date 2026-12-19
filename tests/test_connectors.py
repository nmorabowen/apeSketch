"""Connectors (spec item 8): routing, binding, the erase-frees-end rule, ops, export, concurrency.

The board half runs under node: ``tests/fixtures/connector_check.mjs`` checks
``static/kinds/routing.js`` against the shared fixture,
``tests/fixtures/connector_label_check.mjs`` checks the board's label layout
(inline math included) against ``connector_label_cases.json``, and
``tests/js/connector_board.mjs`` runs the kind module and history.js (undo of an
erase binds the freed end again). They are skipped where node is not installed.
"""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import pytest

import apeSketch.host
from apeSketch import mathrender
from apeSketch.agent.bodies import object_summary
from apeSketch.assets import AssetStore
from apeSketch.document import Document
from apeSketch.errors import BatchError, DocumentError, StaleError
from apeSketch.export import page_to_pdf, page_to_png, page_to_svg, png_available, render_available
from apeSketch.kinds._base import BBox
from apeSketch.kinds.connector import ConnectorEnd, ConnectorObject, routed
from apeSketch.routing import ELBOW_GAP, EndGeom, clip_point, facing_side, midpoint, route
from apeSketch.schema import LAYOUT_SCHEMA, all_schemas, load_schema
from apeSketch.textlayout import page_layout, pages_layout
from apeSketch.types import EquationObject, Page

FIXTURES = Path(__file__).parent / "fixtures"
FIXTURE = FIXTURES / "connector_cases.json"
CASES: list[dict[str, Any]] = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]
STATIC = Path(apeSketch.host.__file__).resolve().parent / "static"
NODE = shutil.which("node")
SVG = "{http://www.w3.org/2000/svg}"
A = "agent:a#1"
B = "agent:b#2"
LINE = [[0, 0, 0, 0.5], [40, 0, 1, 0.5]]
LABEL_FIXTURE = FIXTURES / "connector_label_cases.json"
HAS_TYPST = mathrender.available()
needs_typst = pytest.mark.skipif(not HAS_TYPST, reason="the [math] extra (typst) is not installed")
FLEXURE = "M_u <= phi M_n"

sys.path.insert(0, str(FIXTURES))
from make_connector_cases import build, end_geom  # noqa: E402
from make_connector_label_cases import build as build_labels  # noqa: E402


def _shape(shape_id: str, x: float, y: float, w: float = 100, h: float = 60) -> dict[str, Any]:
    return {"op": "add_shape", "shape_id": shape_id, "x": x, "y": y, "width": w, "height": h}


def _board(**connector: Any) -> Document:
    """Shapes a (0, 0, 100x60) and b (300, 100, 100x60), and connector c from a to b."""
    doc = Document()
    doc.apply_dict(_shape("a", 0, 0))
    doc.apply_dict(_shape("b", 300, 100))
    body: dict[str, Any] = {
        "op": "add_connector",
        "connector_id": "c",
        "start": {"object_id": "a"},
        "end": {"object_id": "b"},
    }
    body.update(connector)
    doc.apply_dict(body)
    return doc


def conn(doc: Document, connector_id: str = "c") -> ConnectorObject:
    return doc.page().connectors[connector_id]


def points(doc: Document, connector_id: str = "c") -> list[tuple[float, float]]:
    return list(routed(conn(doc, connector_id)).points)


def svg_path(doc: Document, connector_id: str = "c") -> str:
    root = ElementTree.fromstring(page_to_svg(doc.page()))
    for group in root.iter(f"{SVG}g"):
        if group.get("data-connector-id") == connector_id:
            path = group.find(f"{SVG}path")
            assert path is not None
            return path.get("d") or ""
    raise AssertionError(f"no connector {connector_id} in the SVG")


# ---------------------------------------------------------------- routing


def test_python_matches_the_shared_routing_fixture() -> None:
    for case in CASES:
        got = route(end_geom(case["start"]), end_geom(case["end"]), case["route"])
        flat = [v for p in got.points for v in p]
        assert flat == pytest.approx([v for p in case["points"] for v in p], rel=1e-9), case
        assert (got.start_side, got.end_side) == (case["start_side"], case["end_side"]), case
        assert list(midpoint(got.points)) == pytest.approx(case["midpoint"], rel=1e-9)


def test_the_fixture_is_what_routing_py_writes_now() -> None:
    """Regenerate with ``PYTHONPATH=src python tests/fixtures/make_connector_cases.py``."""
    assert build()["cases"] == CASES


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_board_routes_the_same() -> None:
    assert NODE is not None
    run = subprocess.run(
        [NODE, str(FIXTURES / "connector_check.mjs"), str(STATIC / "kinds" / "routing.js"),
         str(FIXTURE)],
        capture_output=True, text=True, check=True, timeout=60,
    )  # fmt: skip
    result = json.loads(run.stdout)
    assert result["mismatches"] == []
    assert result["checked"] > 1000


def test_auto_picks_the_side_facing_the_other_end() -> None:
    box = BBox(0, 0, 100, 60)
    assert facing_side(box, (400, 30)) == "right"
    assert facing_side(box, (-400, 30)) == "left"
    assert facing_side(box, (50, 400)) == "bottom"
    assert facing_side(box, (50, -400)) == "top"
    # The diagonal from the centre through a corner is a tie: horizontal wins.
    assert facing_side(box, (100, 60)) == "right"
    # The box's aspect counts: (100, 60) from the centre leaves a square box through
    # its right edge, a wide one through its bottom.
    assert facing_side(BBox(0, 0, 100, 100), (150, 110)) == "right"
    assert facing_side(BBox(0, 0, 400, 100), (300, 110)) == "bottom"


def test_auto_ends_face_each_other_and_take_their_anchor() -> None:
    doc = _board()
    assert points(doc) == [(100.0, 30.0), (300.0, 130.0)]
    result = routed(conn(doc))
    assert (result.start_side, result.end_side) == ("right", "left")
    doc.apply_dict({"op": "set_connector_ends", "connector_id": "c",
                    "start": {"object_id": "a", "side": "auto", "anchor": 0.0}})  # fmt: skip
    assert points(doc)[0] == (100.0, 0.0)
    # Move b below a: both ends turn to face the other way.
    doc.apply_dict({"op": "transform_shape", "shape_id": "b", "x": 0, "y": 400, "width": 100,
                    "height": 60})  # fmt: skip
    result = routed(conn(doc))
    assert (result.start_side, result.end_side) == ("bottom", "top")


def test_explicit_sides_and_anchors() -> None:
    doc = _board(start={"object_id": "a", "side": "top", "anchor": 0.25},
                 end={"object_id": "b", "side": "left", "anchor": 1.0})  # fmt: skip
    assert points(doc) == [(25.0, 0.0), (300.0, 160.0)]


def test_a_straight_center_end_aims_at_the_centre_and_stops_at_the_edge() -> None:
    box = BBox(0, 0, 100, 60)
    assert clip_point(box, (250, 30)) == (100.0, 30.0)
    assert clip_point(box, (50, 30)) == (50.0, 30.0)  # the centre itself: inside
    assert clip_point(box, (60, 32)) == (50.0, 30.0)
    got = route(EndGeom(box=box, side="center"), EndGeom(point=(250.0, 330.0)))
    # The ray from (50, 30) to (250, 330) leaves through the bottom edge.
    assert got.points[0] == pytest.approx((70.0, 60.0))
    assert got.start_side is None


def test_elbow_routes_leave_outward_with_one_or_two_bends() -> None:
    box = BBox(0, 0, 100, 60)
    other = BBox(300, 200, 400, 260)
    facing = route(EndGeom(box=box, side="right"), EndGeom(box=other, side="left"), "elbow")
    assert facing.points == ((100, 30), (200, 30), (200, 230), (300, 230))
    same = route(EndGeom(box=box, side="top"), EndGeom(box=other, side="top"), "elbow")
    assert same.points == ((50, 0), (50, -ELBOW_GAP), (350, -ELBOW_GAP), (350, 200))
    mixed = route(EndGeom(box=box, side="right"), EndGeom(box=other, side="top"), "elbow")
    assert mixed.points == ((100, 30), (350, 30), (350, 200))
    aligned = route(EndGeom(box=box, side="right"), EndGeom(point=(300.0, 30.0)), "elbow")
    assert aligned.points == ((100, 30), (300, 30))


def test_a_route_has_two_points_even_when_both_ends_coincide() -> None:
    got = route(EndGeom(point=(5.0, 5.0)), EndGeom(point=(5.0, 5.0)), "elbow")
    assert got.points == ((5.0, 5.0), (5.0, 5.0))
    assert route(EndGeom(), EndGeom()).points == ((0.0, 0.0), (0.0, 0.0))


# ---------------------------------------------------------------- derived geometry


def test_moving_a_bound_shape_moves_the_end_in_layout_and_export_not_the_connector() -> None:
    doc = _board()
    stored = conn(doc).to_dict()
    before_layout = page_layout(doc.page())["c"]
    assert before_layout["points"] == [[100.0, 30.0], [300.0, 130.0]]
    assert svg_path(doc) == "M100,30 L300,130"
    result = doc.apply_batch(
        [{"op": "transform_shape", "shape_id": "b", "x": 500, "y": 0, "width": 100, "height": 60}]
    )
    assert result.revision.touched == {"p0": ("b",)}  # the connector was not written
    assert conn(doc).to_dict() == stored
    after_layout = page_layout(doc.page())["c"]
    assert after_layout["points"] == [[100.0, 30.0], [500.0, 30.0]]
    assert after_layout["end_side"] == "left"
    assert svg_path(doc) == "M100,30 L500,30"
    # A generic move of the shape does the same.
    doc.apply_dict({"op": "move", "ids": ["a"], "dx": 0, "dy": 100})
    assert points(doc)[0] == (100.0, 130.0)


def test_the_layout_entry_validates_and_holds_the_label_box() -> None:
    jsonschema = pytest.importorskip("jsonschema")
    referencing = pytest.importorskip("referencing")
    doc = _board(label="V = 85 kN", route="elbow", head_start="dot")
    entry = page_layout(doc.page())["c"]
    assert entry["lines"] == 1
    label = entry["label"]
    mx, my = midpoint(routed(conn(doc)).points)
    assert label["x"] + label["width"] / 2 == pytest.approx(mx)
    assert label["y"] + label["height"] / 2 == pytest.approx(my)
    registry: Any = referencing.Registry().with_resources(
        (uri, referencing.Resource.from_contents(schema)) for uri, schema in all_schemas().items()
    )
    root = load_schema(LAYOUT_SCHEMA)
    validator = jsonschema.Draft202012Validator(
        {"$ref": f"{root['$id']}#/$defs/snapshot_layout"}, registry=registry
    )
    assert list(validator.iter_errors(pages_layout(doc.pages()))) == []


def test_the_agent_summary_reports_where_the_connector_runs() -> None:
    doc = _board()
    layout = page_layout(doc.page())
    summary = object_summary(conn(doc), layout, full=True)
    assert summary["start"] == {"object_id": "a", "side": "auto", "anchor": 0.5}
    assert summary["points"] == [[100.0, 30.0], [300.0, 130.0]]


def test_a_saved_and_loaded_board_routes_the_same(tmp_path: Path) -> None:
    doc = _board(route="elbow")
    path = tmp_path / "c.apesketch.json"
    doc.save(path)
    again = Document.load(path)
    assert points(again) == points(doc)
    copied = doc.page().copy()
    assert routed(copied.connectors["c"]).points == routed(conn(doc)).points
    assert copied.connectors["c"].page is copied


def test_binding_to_a_stroke_image_text_and_frame_uses_their_boxes() -> None:
    doc = Document()
    doc.apply_dict({"op": "add_stroke", "stroke_id": "s", "points": LINE})
    doc.apply_dict({"op": "add_text", "text_id": "t", "content": "x", "x": 200, "y": 0,
                    "width": 80, "height": 40})  # fmt: skip
    doc.apply_dict({"op": "add_frame", "frame_id": "f", "x": 0, "y": 300, "width": 200,
                    "height": 100, "collapsed": True, "title": "Loads"})  # fmt: skip
    doc.apply_dict({"op": "add_connector", "connector_id": "c1", "start": {"object_id": "s"},
                    "end": {"object_id": "t", "side": "left"}})  # fmt: skip
    doc.apply_dict({"op": "add_connector", "connector_id": "c2",
                    "start": {"object_id": "t", "side": "bottom"},
                    "end": {"object_id": "f", "side": "top"}})  # fmt: skip
    assert points(doc, "c1")[-1] == (200.0, 20.0)
    # A collapsed frame binds by its title bar; the end sits on its top edge.
    assert points(doc, "c2")[-1] == (100.0, 300.0)


@pytest.mark.parametrize(
    ("end", "why"),
    [
        ({"object_id": "c"}, "itself"),
        ({"object_id": "c0"}, "another connector"),
        ({"object_id": "nope"}, "unknown object"),
    ],
)
def test_binding_is_refused_to_itself_a_connector_or_a_missing_object(
    end: dict[str, Any], why: str
) -> None:
    doc = _board()
    doc.apply_dict({"op": "add_connector", "connector_id": "c0", "start": {"x": 0, "y": 0},
                    "end": {"x": 9, "y": 9}})  # fmt: skip
    with pytest.raises(DocumentError, match=why):
        doc.apply_dict({"op": "set_connector_ends", "connector_id": "c", "end": end})
    with pytest.raises(DocumentError):
        doc.apply_dict({"op": "add_connector", "connector_id": "c9", "start": end,
                        "end": {"x": 1, "y": 1}})  # fmt: skip


@pytest.mark.parametrize(
    "bad",
    [
        {"object_id": "a", "x": 1, "y": 2},
        {"object_id": "a", "side": "middle"},
        {"object_id": "a", "anchor": 1.5},
        {"x": 1},
        {"x": 1, "y": 2, "z": 3},
        "a",
    ],
)
def test_malformed_ends_are_refused(bad: object) -> None:
    doc = _board()
    with pytest.raises(DocumentError):
        doc.apply_dict({"op": "set_connector_ends", "connector_id": "c", "start": bad})


# ---------------------------------------------------------------- erasing a bound object


def test_erasing_a_bound_target_frees_the_end_where_it_was_drawn() -> None:
    doc = _board(route="elbow")
    drawn = points(doc)
    result = doc.apply_batch([{"op": "erase_shape", "shape_id": "b"}])
    assert result.revision.touched == {"p0": ("b", "c")}
    assert conn(doc).end == ConnectorEnd.free(*drawn[-1])
    assert conn(doc).start.object_id == "a"
    # The drawn end did not move.
    assert points(doc)[-1] == drawn[-1]


@pytest.mark.parametrize(
    "op",
    [
        {"op": "erase", "ids": ["b"]},
        {"op": "erase_shape", "shape_id": "b"},
        {"op": "clear_page"},
    ],
)
def test_every_erase_frees_the_ends_bound_to_what_it_takes(op: dict[str, Any]) -> None:
    doc = _board()
    doc.apply_dict({"op": "set_lock", "ids": ["c", "a"], "locked": True})
    drawn = points(doc)
    doc.apply_dict(op)
    assert conn(doc).end == ConnectorEnd.free(*drawn[-1])
    assert conn(doc).locked


def test_erasing_a_bound_stroke_by_emptying_its_points_frees_the_end() -> None:
    doc = Document()
    doc.apply_dict({"op": "add_stroke", "stroke_id": "s", "points": LINE})
    doc.apply_dict({"op": "add_connector", "connector_id": "c", "start": {"object_id": "s"},
                    "end": {"x": 200, "y": 0}})  # fmt: skip
    drawn = points(doc)
    result = doc.apply_batch([{"op": "replace_stroke_points", "stroke_id": "s", "points": []}])
    assert result.revision.touched == {"p0": ("s", "c")}
    assert conn(doc).start == ConnectorEnd.free(*drawn[0])


def test_a_locked_or_foreign_connector_does_not_block_erasing_its_target() -> None:
    """The freed end is a consequence: no lock refuses it, no allow_foreign names it."""
    doc = Document()
    doc.apply_batch([_shape("b", 300, 200)], author=A)
    doc.apply_batch(
        [{"op": "add_connector", "connector_id": "c", "start": {"x": 0, "y": 0},
          "end": {"object_id": "b"}},
         {"op": "set_lock", "ids": ["c"], "locked": True}],
        author=B,
    )  # fmt: skip
    doc.apply_batch([{"op": "erase_shape", "shape_id": "b"}], author=A)
    assert not conn(doc).end.bound
    assert conn(doc).locked


def test_an_agent_binds_to_another_actors_object_without_allow_foreign() -> None:
    doc = Document()
    doc.apply_batch([_shape("theirs", 0, 0)], author=A)
    doc.apply_batch(
        [{"op": "add_connector", "connector_id": "", "start": {"object_id": "theirs"},
          "end": {"x": 300, "y": 30}}],
        author=B,
    )  # fmt: skip
    mine = next(iter(doc.page().connectors))
    doc.apply_batch(
        [{"op": "set_connector_ends", "connector_id": mine,
          "end": {"object_id": "theirs", "side": "bottom"}}],
        author=B,
    )  # fmt: skip
    # Editing the connector A did not make still needs allow_foreign.
    with pytest.raises(BatchError, match="allow_foreign"):
        doc.apply_batch(
            [{"op": "set_connector_style", "connector_id": mine, "color": "#ff0000"}], author=A
        )


def test_a_locked_target_can_still_be_bound_but_a_locked_connector_refuses_edits() -> None:
    doc = _board()
    doc.apply_dict({"op": "set_lock", "ids": ["a", "b"], "locked": True})
    doc.apply_dict({"op": "set_connector_ends", "connector_id": "c",
                    "start": {"object_id": "b", "side": "top"}})  # fmt: skip
    doc.apply_dict({"op": "set_lock", "ids": ["c"], "locked": True})
    for op in (
        {"op": "set_connector_style", "connector_id": "c", "dash": "dotted"},
        {"op": "set_connector_ends", "connector_id": "c", "end": {"x": 0, "y": 0}},
        {"op": "erase_connector", "connector_id": "c"},
        {"op": "move", "ids": ["c"], "dx": 1, "dy": 1},
    ):
        with pytest.raises(DocumentError, match="locked"):
            doc.apply_dict(op)


def test_ref_binds_to_an_object_created_in_the_same_batch() -> None:
    doc = Document()
    result = doc.apply_batch(
        [_shape("", 0, 0) | {"shape_id": ""},
         _shape("", 300, 0) | {"shape_id": ""},
         {"op": "add_connector", "connector_id": "", "start": {"object_id": "$0"},
          "end": {"object_id": "$1", "side": "left", "anchor": 0.5}}],
        author=A,
    )  # fmt: skip
    first, second, made = result.ids[0], result.ids[1], result.ids[2]
    c = conn(doc, made)
    assert (c.start.object_id, c.end.object_id) == (first, second)
    assert points(doc, made) == [(100.0, 30.0), (300.0, 30.0)]


# ---------------------------------------------------------------- groups and frames


def test_moving_a_group_moves_the_free_ends_and_the_bound_ones_follow() -> None:
    doc = _board(end={"x": 500, "y": 30})
    doc.apply_dict({"op": "group", "group_id": "g", "ids": ["a", "c"]})
    doc.apply_dict({"op": "move", "ids": ["g"], "dx": 10, "dy": 20})
    assert conn(doc).end == ConnectorEnd.free(510, 50)
    assert conn(doc).start.object_id == "a"
    assert points(doc) == [(110.0, 50.0), (510.0, 50.0)]


def test_a_connector_is_a_frame_child_and_moves_with_the_frame() -> None:
    doc = _board(start={"x": 10, "y": 10}, end={"x": 90, "y": 10})
    doc.apply_dict({"op": "add_frame", "frame_id": "f", "x": 0, "y": 0, "width": 200,
                    "height": 100, "children": ["c"]})  # fmt: skip
    doc.apply_dict({"op": "move", "ids": ["f"], "dx": 5, "dy": 5})
    assert conn(doc).start == ConnectorEnd.free(15, 15)
    assert conn(doc).end == ConnectorEnd.free(95, 15)


# ---------------------------------------------------------------- concurrency


def test_moving_a_shape_does_not_conflict_with_editing_its_connector() -> None:
    doc = _board()
    base = doc.revision
    doc.apply_batch(
        [{"op": "transform_shape", "shape_id": "b", "x": 500, "y": 0, "width": 100, "height": 60}],
        author=A, base_revision=base, allow_foreign=["b"],
    )  # fmt: skip
    result = doc.apply_batch(
        [{"op": "set_connector_style", "connector_id": "c", "route": "elbow", "label": "Q"}],
        author=B, base_revision=base, allow_foreign=["c"],
    )  # fmt: skip
    assert result.rebased
    assert conn(doc).route == "elbow"


def test_erasing_a_target_conflicts_with_editing_the_connector() -> None:
    doc = _board()
    base = doc.revision
    doc.apply_batch(
        [{"op": "erase_shape", "shape_id": "b"}], author=A, base_revision=base,
        allow_foreign=["b"],
    )  # fmt: skip
    with pytest.raises(StaleError) as err:
        doc.apply_batch(
            [{"op": "set_connector_ends", "connector_id": "c", "end": {"object_id": "a"}}],
            author=B, base_revision=base, allow_foreign=["c"],
        )  # fmt: skip
    assert "c" in err.value.changed


def test_editing_the_connector_first_makes_a_later_erase_of_its_target_stale() -> None:
    doc = _board()
    base = doc.revision
    doc.apply_batch(
        [{"op": "set_connector_style", "connector_id": "c", "color": "#ff0000"}],
        author=B, base_revision=base, allow_foreign=["c"],
    )  # fmt: skip
    with pytest.raises(StaleError) as err:
        doc.apply_batch(
            [{"op": "erase_shape", "shape_id": "b"}], author=A, base_revision=base,
            allow_foreign=["b"],
        )  # fmt: skip
    assert err.value.changed == ("c",)


# ---------------------------------------------------------------- export


def test_the_svg_draws_dash_heads_and_a_label_on_a_knockout() -> None:
    doc = _board(dash="dashed", head_start="dot", head_end="triangle", width=3, opacity=0.5,
                 label="V = 85 kN", color="#b00020")  # fmt: skip
    doc.apply_dict({"op": "set_background", "color": "#0b2540"})
    svg = page_to_svg(doc.page())
    root = ElementTree.fromstring(svg)
    group = next(g for g in root.iter(f"{SVG}g") if g.get("data-connector-id") == "c")
    path = group.find(f"{SVG}path")
    assert path is not None and path.get("stroke-dasharray") == "12 9"
    assert path.get("stroke-opacity") == "0.5"
    heads = [el for el in group if el.get("data-part") == "head"]
    assert [el.tag for el in heads] == [f"{SVG}circle", f"{SVG}polygon"]
    knockout = next(el for el in group if el.get("data-part") == "label")
    assert knockout.get("fill") == "#0b2540"
    assert "".join(t.text or "" for t in group.iter(f"{SVG}text")) == "V=85kN"


@pytest.mark.skipif(not png_available(), reason="the [render] extra is not installed")
def test_png_export_draws_the_connector() -> None:
    doc = _board(width=6)
    assert page_to_png(doc.page(), fit="content").startswith(b"\x89PNG")


@pytest.mark.skipif(not render_available(), reason="the [render] extra is not installed")
def test_pdf_export_draws_the_connector_with_its_label() -> None:
    doc = _board(label="Q", dash="dotted", head_start="bar")
    pdf = page_to_pdf(doc.page(), fit="content")
    assert pdf.startswith(b"%PDF")


def test_a_connector_with_a_missing_target_still_draws() -> None:
    page = Page(page_id="p0")
    page.add(ConnectorObject(connector_id="c", start=ConnectorEnd(object_id="gone"),
                             end=ConnectorEnd.free(40, 40)))  # fmt: skip
    assert routed(page.connectors["c"]).points == ((40.0, 40.0), (40.0, 40.0))
    assert 'data-connector-id="c"' in page_to_svg(page)


# ---------------------------------------------------------------- equations and inline math


def _equation(doc: Document, equation_id: str = "eq") -> None:
    """An equation at (300, 100), 140x26, put on the page directly (no typst needed)."""
    doc.page().add(
        EquationObject(equation_id=equation_id, source=FLEXURE, x=300, y=100, width=140,
                       height=26, author="human")
    )  # fmt: skip


def test_a_connector_bound_to_an_equation_follows_it_and_is_freed_when_it_goes() -> None:
    doc = Document()
    doc.apply_dict(_shape("a", 0, 0))
    _equation(doc)
    doc.apply_dict({"op": "add_connector", "connector_id": "c", "start": {"object_id": "a"},
                    "end": {"object_id": "eq", "side": "left"}})  # fmt: skip
    assert points(doc) == [(100.0, 30.0), (300.0, 113.0)]
    stored = conn(doc).to_dict()
    result = doc.apply_batch([{"op": "move", "ids": ["eq"], "dx": 100, "dy": 50}])
    assert result.revision.touched == {"p0": ("eq",)}
    assert conn(doc).to_dict() == stored
    assert page_layout(doc.page())["c"]["points"] == [[100.0, 30.0], [400.0, 163.0]]
    assert svg_path(doc) == "M100,30 L400,163"
    result = doc.apply_batch([{"op": "erase", "ids": ["eq"]}])
    assert result.revision.touched == {"p0": ("eq", "c")}
    assert conn(doc).end == ConnectorEnd.free(400, 163)


@needs_typst
def test_an_equation_made_in_the_same_batch_binds_by_ref() -> None:
    doc = Document()
    result = doc.apply_batch(
        [{"op": "add_equation", "equation_id": "", "source": FLEXURE, "x": 300, "y": 100},
         {"op": "add_connector", "connector_id": "", "start": {"x": 0, "y": 0},
          "end": {"object_id": "$0", "side": "left"}}],
        author=A,
    )  # fmt: skip
    eq = doc.page().equations[result.ids[0]]
    assert conn(doc, result.ids[1]).end.object_id == eq.equation_id
    assert points(doc, result.ids[1])[-1] == pytest.approx((eq.x, eq.y + eq.height / 2))


def test_the_label_fixture_is_what_python_writes_now() -> None:
    """Regenerate with ``PYTHONPATH=src python tests/fixtures/make_connector_label_cases.py``."""
    saved = json.loads(LABEL_FIXTURE.read_text(encoding="utf-8"))
    assert build_labels() == saved
    assert any(line["rise"] > 0 for case in saved["cases"] for line in case["expected"]["lines"])
    assert any(
        run["math"]
        for case in saved["cases"]
        for line in case["expected"]["lines"]
        for run in line["runs"]
    )


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_board_lays_out_labels_with_inline_math_the_same() -> None:
    assert NODE is not None
    run = subprocess.run(
        [NODE, str(FIXTURES / "connector_label_check.mjs"), str(STATIC), str(LABEL_FIXTURE)],
        capture_output=True, text=True, check=True, timeout=60,
    )  # fmt: skip
    result = json.loads(run.stdout)
    assert result["mismatches"] == []
    assert result["missing"] == []
    assert result["checked"] > 200


MATH_LABEL = [
    {"kind": "p", "indent": 0, "runs": [{"text": "Corte "}, {"text": FLEXURE, "math": True}]}
]


@needs_typst
def test_a_label_with_inline_math_lays_out_and_exports_the_render(tmp_path: Path) -> None:
    doc = _board()
    doc.apply_dict({"op": "set_connector_style", "connector_id": "c", "label": "Corte",
                    "label_blocks": MATH_LABEL})  # fmt: skip
    entry = page_layout(doc.page())["c"]
    plain = page_layout(_board(label="Corte ").page())["c"]
    math = mathrender.metrics(FLEXURE, 16, color="#111111")
    assert math is not None
    assert entry["label"]["width"] == pytest.approx(plain["label"]["width"] + math.width, abs=4)
    svg = page_to_svg(doc.page(), assets=AssetStore(tmp_path))
    root = ElementTree.fromstring(svg)
    group = next(g for g in root.iter(f"{SVG}g") if g.get("data-connector-id") == "c")
    assert [el.get("data-math") for el in group.iter(f"{SVG}image")] == ["1"]


@needs_typst
def test_a_label_whose_math_does_not_compile_is_refused() -> None:
    doc = _board()
    bad = [{"kind": "p", "indent": 0, "runs": [{"text": "frac(1,", "math": True}]}]
    with pytest.raises(mathrender.MathSourceError):
        doc.apply_dict({"op": "set_connector_style", "connector_id": "c", "label_blocks": bad})
    assert conn(doc).label == ""


# ---------------------------------------------------------------- the board, under node


@pytest.fixture(scope="module")
def board() -> dict[str, Any]:
    if NODE is None:
        pytest.skip("node is not installed")
    done = subprocess.run(
        [NODE, str(Path(__file__).parent / "js" / "connector_board.mjs"), str(STATIC)],
        capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout)
    return result


def test_board_erase_frees_the_end_and_undo_binds_it_again(board: dict[str, Any]) -> None:
    case = board["erase_undo"]
    assert case["erased"] == {"x": 300, "y": 130}
    assert case["undone"] == {"object_id": "b", "side": "auto", "anchor": 0.5}
    assert case["undone_z"] == ["a", "b", "c"]
    assert case["redone"] == {"x": 300, "y": 130}


def test_board_undo_rebinds_a_locked_connector_and_keeps_it_locked(board: dict[str, Any]) -> None:
    case = board["locked_rebind"]
    assert case["erased"] == {"x": 300, "y": 115}
    assert case["undone"] == {"object_id": "b", "side": "left", "anchor": 0.25}
    assert case["locked"] is True


def test_board_undo_of_erasing_a_connector_brings_it_back_bound(board: dict[str, Any]) -> None:
    case = board["erase_connector_undo"]
    assert case["undone"] == {"start": {"object_id": "a", "side": "auto", "anchor": 0.5},
                              "end": {"object_id": "b", "side": "auto", "anchor": 0.5}}  # fmt: skip
    assert case["z"] == ["c", "a", "b"]


def test_board_undo_of_clear_page_rebinds(board: dict[str, Any]) -> None:
    case = board["clear_undo"]
    assert case["cleared"] == []
    assert case["undone"] == {"start": "a", "end": "b"}


def test_board_routes_bound_ends_from_live_boxes(board: dict[str, Any]) -> None:
    case = board["live"]
    assert case["before"] == [[100, 30], [300, 130]]
    assert case["after"] == [[100, 30], [500, 30]]


def test_board_moves_free_ends_with_a_group(board: dict[str, Any]) -> None:
    case = board["group_move"]
    assert case["moved"] == {"x": 510, "y": 50}
    assert case["undone"] == {"x": 500, "y": 30}


def test_board_binds_to_an_equation_and_frees_it_on_erase(board: dict[str, Any]) -> None:
    case = board["equation"]
    assert case["before"] == [[100, 30], [300, 113]]
    assert case["moved"] == [[100, 30], [400, 163]]
    assert case["erased"] == {"x": 400, "y": 163}
    assert case["undone"] == {"object_id": "eq", "side": "left", "anchor": 0.5}
    assert case["back"] is True


def test_board_applicable_mirrors_the_host(board: dict[str, Any]) -> None:
    assert board["applicable"] == {
        "locked_style": False,
        "locked_ends": False,
        "to_missing": False,
        "to_connector": False,
        "to_self": False,
        "fine": True,
    }


def test_board_add_connector_refuses_what_the_host_refuses(board: dict[str, Any]) -> None:
    assert board["refused_adds"] == []


def test_board_snapshot_matches_host_shape() -> None:
    """The add_connector the board's undo sends validates against the ops schema."""
    jsonschema = pytest.importorskip("jsonschema")
    referencing = pytest.importorskip("referencing")
    if NODE is None:
        pytest.skip("node is not installed")
    registry: Any = referencing.Registry().with_resources(
        (uri, referencing.Resource.from_contents(schema)) for uri, schema in all_schemas().items()
    )
    validator = jsonschema.Draft202012Validator(load_schema("ops.v1.json"), registry=registry)
    done = subprocess.run(
        [NODE, str(Path(__file__).parent / "js" / "connector_board.mjs"), str(STATIC)],
        capture_output=True, text=True, timeout=60, check=True,
    )  # fmt: skip
    for op in json.loads(done.stdout)["sent"]:
        assert list(validator.iter_errors(op)) == [], op
    doc = _board()
    for op in json.loads(done.stdout)["sent_against_board"]:
        doc.apply_dict(copy.deepcopy(op))
