"""Drawing scale and dimensions (spec item 18).

A scale says how many page px make a metre; bound to an image (a plan) it
belongs to that picture and follows it when it is resized. A dimension
measures between two points, each free or bound to an object, and shows the
length through the scale that governs it (``kinds/dimension.py``).

``tests/fixtures/dimension_cases.json`` holds the arithmetic of the two sides
together (``measure.py`` and ``static/kinds/measure.js``, run by
``dimension_check.mjs``), and ``tests/js/dimension_board.mjs`` runs the board's
kind modules and history.js over the same steps as the host, which replays
what the board sent. The node checks are skipped where node is not installed.
"""

from __future__ import annotations

import copy
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import pytest

import apeSketch.host
from apeSketch import measure
from apeSketch.agent.bodies import object_summary
from apeSketch.document import Document
from apeSketch.errors import BatchError, DocumentError
from apeSketch.export import page_to_pdf, page_to_png, page_to_svg, png_available, render_available
from apeSketch.kinds.dimension import DimensionObject, governing_scale, measured, shown
from apeSketch.kinds.scale import ScaleObject, bar_origin, effective_px_per_m, page_ref_points
from apeSketch.ops import op_from_dict
from apeSketch.schema import DOCUMENT_SCHEMA, OPS_SCHEMA, all_schemas, load_schema
from apeSketch.textlayout import page_layout

FIXTURES = Path(__file__).parent / "fixtures"
FIXTURE = FIXTURES / "dimension_cases.json"
DATA: dict[str, list[dict[str, Any]]] = json.loads(FIXTURE.read_text(encoding="utf-8"))
STATIC = Path(apeSketch.host.__file__).resolve().parent / "static"
NODE = shutil.which("node")
SVG = "{http://www.w3.org/2000/svg}"
HUMAN = "nico"
A = "agent:a#1"
ASSET = "a-0123456789abcdef"

sys.path.insert(0, str(FIXTURES))
from make_dimension_cases import build  # noqa: E402


def image(image_id: str = "plan", x: float = 100, y: float = 100, w: float = 600,
          h: float = 400) -> dict[str, Any]:  # fmt: skip
    return {"op": "add_image", "image_id": image_id, "asset_id": ASSET, "x": x, "y": y,
            "width": w, "height": h}  # fmt: skip


def shape(shape_id: str, x: float, y: float, w: float = 100, h: float = 50) -> dict[str, Any]:
    return {"op": "add_shape", "shape_id": shape_id, "x": x, "y": y, "width": w, "height": h}


# The plan is 600 x 400 px at (100, 100); its bottom edge, 600 px, is 6 m: 100 px/m.
SCALE = {"op": "add_scale", "scale_id": "sc", "image_id": "plan",
         "ref_points": [[100, 500], [700, 500]], "ref_length": 6}  # fmt: skip
SPAN = {"op": "add_dimension", "dimension_id": "span",
        "start": {"object_id": "plan", "u": 0, "v": 1},
        "end": {"object_id": "plan", "u": 1, "v": 1}, "offset": -30}  # fmt: skip


def plan_board() -> Document:
    """The plan, its scale and a dimension along its bottom edge (6.00 m)."""
    doc = Document()
    doc.apply_batch([image(), SCALE, SPAN], author=HUMAN)
    return doc


def dim(doc: Document, dimension_id: str = "span") -> DimensionObject:
    return doc.page().dimensions[dimension_id]


def text_of(doc: Document, dimension_id: str = "span") -> str:
    return shown(dim(doc, dimension_id))


# ---------------------------------------------------------------- shared arithmetic


def test_python_matches_the_shared_fixture() -> None:
    for case in DATA["formats"]:
        got = measure.format_length(case["metres"], case["units"], case["precision"])
        assert got == case["text"], case
    for case in DATA["lengths"]:
        factors = None if case["factors"] is None else tuple(case["factors"])
        metres, text = measure.measured_text(
            tuple(case["p1"]), tuple(case["p2"]), factors, case["units"], case["precision"]
        )
        assert text == case["text"], case
    for case in DATA["extremes"]:
        got = measure.format_length(_num(case["metres"]), case["units"], case["precision"])
        assert got == case["text"], case
    for case in DATA["extremes_px"]:
        assert measure.format_px(_num(case["px"]), case["precision"]) == case["text"], case
    for case in DATA["extreme_bars"]:
        assert measure.nice_bar(_num(case["px_per_m"]), case["units"]).label == case["label"]


def _num(value: float | str) -> float:
    """A fixture number: ``"inf"``, ``"-inf"`` and ``"nan"`` stand for the non-finite."""
    return float(value)


def test_the_text_never_raises_and_never_shows_an_exponent() -> None:
    """Huge, tiny and non-numbers: every text is digits, ``∞`` or ``—`` (finding 7)."""
    values = [0.0, -0.0, 5e-324, 1e-300, 2.0**52, 2.0**53, 1e21, 1e308, math.inf, -math.inf,
              math.nan]  # fmt: skip
    for value in values:
        for units in measure.UNITS:
            for precision in range(measure.PRECISION_MAX + 1):
                text = measure.format_length(value, units, precision)
                assert "e" not in text.replace("ft", "") and "inf" not in text, (value, text)
        assert "e" not in measure.format_px(value, 2), value
        for units in measure.UNITS:
            bar = measure.nice_bar(value, units)
            assert math.isfinite(bar.length_px) and math.isfinite(bar.value), (value, bar)
    assert measure.format_length(math.inf, "m", 2) == "\u221e m"
    assert measure.format_length(2.0**52, "m", 0) == "\u221e m"
    assert measure.format_length(2.0**52 - 1, "m", 0) == "4503599627370495 m"
    assert measure.format_length(math.nan, "ft-in", 1) == "\u2014'"
    assert measure.format_length(-math.inf, "mm", 0) == "0 mm"
    assert measure.nice_bar(0.0, "m") == measure.Bar(0.0, 0.0, "\u2014 m")


def test_the_fixture_is_what_measure_py_writes_now() -> None:
    """Regenerate with ``PYTHONPATH=src python tests/fixtures/make_dimension_cases.py``."""
    assert build() == DATA


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_board_measures_and_formats_the_same() -> None:
    assert NODE is not None
    run = subprocess.run(
        [NODE, str(FIXTURES / "dimension_check.mjs"), str(STATIC / "kinds" / "measure.js"),
         str(FIXTURE)],
        capture_output=True, text=True, check=True, timeout=60,
    )  # fmt: skip
    result = json.loads(run.stdout)
    assert result["mismatches"] == []
    assert result["checked"] > 2500


@pytest.mark.parametrize(
    ("metres", "units", "precision", "text"),
    [
        (6.0, "m", 2, "6.00 m"),
        (6.0, "mm", 0, "6000 mm"),
        (0.125, "cm", 1, "12.5 cm"),
        (1.015625, "m", 2, "1.02 m"),  # half up
        (1.005, "m", 2, "1.00 m"),  # of the binary value: 1.005 is 1.00499999...
        (6.096, "ft-in", 0, "20'-0\""),
        (0.3048 * 19 + 0.0254 * 8.5, "ft-in", 1, "19'-8.5\""),
        (0.0254 * 11.96, "ft-in", 1, "1'-0.0\""),  # 11.96 in rounds up to a whole foot
        (-1.0, "m", 1, "0.0 m"),
    ],
)
def test_format_length(metres: float, units: str, precision: int, text: str) -> None:
    assert measure.format_length(metres, units, precision) == text


def test_shown_text_puts_the_measurement_in_the_override() -> None:
    assert measure.shown_text("", "6.00 m") == "6.00 m"
    assert measure.shown_text("<> typ.", "6.00 m") == "6.00 m typ."
    assert measure.shown_text("by others", "6.00 m") == "by others"


def test_nice_bar_picks_a_round_length() -> None:
    bar = measure.nice_bar(100.0, "m")
    assert (bar.label, bar.length_px) == ("1 m", 100.0)
    assert measure.nice_bar(100.0, "mm").label == "1000 mm"
    assert measure.nice_bar(10.0, "m").label == "10 m"
    assert measure.nice_bar(1.0 / 0.3048 * 20, "ft-in").label == "5'"


# ---------------------------------------------------------------- the scale


def test_a_scale_from_a_reference_line_and_its_length() -> None:
    doc = plan_board()
    scale = doc.page().scales["sc"]
    assert scale.px_per_m == pytest.approx(100.0)
    assert (scale.ref_width, scale.ref_height) == (600.0, 400.0)
    assert page_ref_points(scale) == ((100.0, 500.0), (700.0, 500.0))
    assert bar_origin(scale) == (100.0, 508.0)  # below the plan's bottom-left
    assert text_of(doc) == "6.00 m"


def test_a_scale_needs_px_per_m_or_a_reference_line() -> None:
    with pytest.raises(DocumentError, match="px_per_m"):
        op_from_dict({"op": "add_scale", "scale_id": "x"} | {"ref_length": 3})
    with pytest.raises(DocumentError):
        op_from_dict({"op": "add_scale", "scale_id": "x", "px_per_m": 0})


def test_one_scale_per_image() -> None:
    doc = plan_board()
    with pytest.raises(BatchError, match="scale"):
        doc.apply_batch([{"op": "add_scale", "scale_id": "sc2", "image_id": "plan",
                          "px_per_m": 50}], author=HUMAN)  # fmt: skip


def test_scaling_the_bound_image_keeps_the_length_and_moves_the_bar() -> None:
    doc = plan_board()
    doc.apply_dict({"op": "transform_image", "image_id": "plan", "x": 0, "y": 0, "width": 1200,
                    "height": 800})  # fmt: skip
    scale = doc.page().scales["sc"]
    assert effective_px_per_m(scale) == pytest.approx(200.0)
    assert text_of(doc) == "6.00 m"
    assert bar_origin(scale) == pytest.approx((0.0, 816.0))
    refs = page_ref_points(scale)
    assert refs is not None
    assert [*refs[0], *refs[1]] == pytest.approx([0.0, 800.0, 1200.0, 800.0])


def test_moving_a_bound_shape_updates_the_length() -> None:
    doc = plan_board()
    doc.apply_batch(
        [
            shape("col", 200, 200),
            {"op": "add_dimension", "dimension_id": "d", "start": {"object_id": "col", "u": 0.5,
             "v": 0.5}, "end": {"x": 650, "y": 225}},
        ],
        author=HUMAN,
    )  # fmt: skip
    # Both points lie on the plan: its scale governs a dimension bound to a shape on it.
    assert governing_scale(dim(doc, "d")).scale_id == "sc"  # type: ignore[union-attr]
    assert text_of(doc, "d") == "4.00 m"
    doc.apply_dict({"op": "transform_shape", "shape_id": "col", "x": 300, "y": 200, "width": 100,
                    "height": 50})  # fmt: skip
    assert text_of(doc, "d") == "3.00 m"
    assert dim(doc, "d").start.object_id == "col"  # no write to the dimension


def test_changing_the_scale_updates_the_length() -> None:
    doc = plan_board()
    doc.apply_dict({"op": "set_scale", "scale_id": "sc", "px_per_m": 50, "units": "mm",
                    "precision": 0})  # fmt: skip
    assert text_of(doc) == "12000 mm"
    doc.apply_dict({"op": "set_scale", "scale_id": "sc", "ref_points": [[100, 100], [100, 500]],
                    "ref_length": 2})  # fmt: skip
    assert doc.page().scales["sc"].px_per_m == pytest.approx(200.0)
    assert text_of(doc) == "3000 mm"


def test_dimension_units_and_precision_override_the_scale() -> None:
    doc = plan_board()
    doc.apply_dict({"op": "set_dimension", "dimension_id": "span", "units": "ft-in",
                    "precision": 0})  # fmt: skip
    assert text_of(doc) == "19'-8\""
    doc.apply_dict({"op": "set_dimension", "dimension_id": "span", "units": "auto",
                    "precision": None})  # fmt: skip
    assert text_of(doc) == "6.00 m"


def test_the_text_override_wins() -> None:
    doc = plan_board()
    doc.apply_dict({"op": "set_dimension", "dimension_id": "span", "text": "by others"})
    assert text_of(doc) == "by others"
    doc.apply_dict({"op": "set_dimension", "dimension_id": "span", "text": "<> clear"})
    assert text_of(doc) == "6.00 m clear"
    doc.apply_dict({"op": "set_dimension", "dimension_id": "span", "text": ""})
    assert text_of(doc) == "6.00 m"


def test_which_scale_governs() -> None:
    doc = Document()
    doc.apply_batch(
        [
            image("p1", 0, 0, 500, 500),
            image("p2", 600, 0, 500, 500),
            {"op": "add_scale", "scale_id": "s1", "image_id": "p1", "px_per_m": 100},
            {"op": "add_scale", "scale_id": "s2", "image_id": "p2", "px_per_m": 50},
            {"op": "add_scale", "scale_id": "page", "px_per_m": 10, "x": 0, "y": 900},
            {"op": "add_dimension", "dimension_id": "on2", "start": {"x": 700, "y": 100},
             "end": {"x": 800, "y": 100}},
            {"op": "add_dimension", "dimension_id": "bound1", "start": {"object_id": "p1"},
             "end": {"x": 800, "y": 100}},
            {"op": "add_dimension", "dimension_id": "off", "start": {"x": 0, "y": 600},
             "end": {"x": 100, "y": 600}},
            {"op": "add_dimension", "dimension_id": "named", "start": {"x": 700, "y": 100},
             "end": {"x": 800, "y": 100}, "scale_id": "s1"},
        ],
        author=HUMAN,
    )  # fmt: skip
    governs = {d: governing_scale(dim(doc, d)).scale_id for d in ("on2", "bound1", "off", "named")}  # type: ignore[union-attr]
    assert governs == {"on2": "s2", "bound1": "s1", "off": "page", "named": "s1"}
    assert text_of(doc, "on2") == "2.00 m"
    assert text_of(doc, "off") == "10.00 m"
    assert text_of(doc, "named") == "1.00 m"


def test_with_no_scale_the_length_is_in_px() -> None:
    doc = Document()
    doc.apply_dict({"op": "add_dimension", "dimension_id": "d", "start": {"x": 0, "y": 0},
                    "end": {"x": 300, "y": 400}})  # fmt: skip
    assert text_of(doc, "d") == "500 px"


# ---------------------------------------------------------------- erasing frees


def test_erasing_a_bound_object_frees_the_point() -> None:
    doc = plan_board()
    doc.apply_dict({"op": "erase_image", "image_id": "plan"})
    d = dim(doc)
    assert d.start.to_dict() == {"x": 100.0, "y": 500.0}
    assert d.end.to_dict() == {"x": 700.0, "y": 500.0}
    # The scale is freed too, at the value it had: it now governs as the page scale.
    scale = doc.page().scales["sc"]
    assert scale.image_id is None and scale.px_per_m == pytest.approx(100.0)
    assert bar_origin(scale) == (100.0, 508.0)
    assert text_of(doc) == "6.00 m"


def test_erasing_a_named_scale_drops_the_name() -> None:
    doc = plan_board()
    doc.apply_batch(
        [{"op": "add_scale", "scale_id": "free", "px_per_m": 10, "x": 0, "y": 0},
         {"op": "set_dimension", "dimension_id": "span", "scale_id": "free"}],
        author=HUMAN,
    )  # fmt: skip
    assert text_of(doc) == "60.00 m"
    doc.apply_dict({"op": "erase", "ids": ["free"]})
    assert dim(doc).scale_id is None
    assert text_of(doc) == "6.00 m"


def test_a_point_cannot_bind_to_a_connector_a_scale_or_a_dimension() -> None:
    doc = plan_board()
    for target in ("sc", "span"):
        with pytest.raises(BatchError, match="cannot bind"):
            doc.apply_batch([{"op": "add_dimension", "dimension_id": "x",
                              "start": {"object_id": target}, "end": {"x": 0, "y": 0}}],
                            author=HUMAN)  # fmt: skip
    with pytest.raises(BatchError, match="unknown object"):
        doc.apply_batch([{"op": "add_dimension", "dimension_id": "x",
                          "start": {"object_id": "nope"}, "end": {"x": 0, "y": 0}}],
                        author=HUMAN)  # fmt: skip
    with pytest.raises(BatchError, match="unknown scale"):
        doc.apply_batch([{"op": "set_dimension", "dimension_id": "span", "scale_id": "nope"}],
                        author=HUMAN)  # fmt: skip


def test_moving_moves_free_points_and_the_bar() -> None:
    doc = plan_board()
    doc.apply_batch([{"op": "add_dimension", "dimension_id": "d", "start": {"x": 0, "y": 0},
                      "end": {"object_id": "plan", "u": 0, "v": 0}}], author=HUMAN)  # fmt: skip
    doc.apply_dict({"op": "move", "ids": ["d", "sc"], "dx": 10, "dy": 5})
    assert dim(doc, "d").start.to_dict() == {"x": 10.0, "y": 5.0}
    assert dim(doc, "d").end.object_id == "plan"
    assert bar_origin(doc.page().scales["sc"]) == (110.0, 513.0)


def test_lock_refuses_edits() -> None:
    doc = plan_board()
    doc.apply_dict({"op": "set_lock", "ids": ["span", "sc"], "locked": True})
    with pytest.raises(BatchError):
        doc.apply_batch([{"op": "set_dimension", "dimension_id": "span", "offset": 9}],
                        author=HUMAN)  # fmt: skip
    with pytest.raises(BatchError):
        doc.apply_batch([{"op": "set_scale", "scale_id": "sc", "px_per_m": 9}], author=HUMAN)


# ---------------------------------------------------------------- pages


def test_an_unknown_page_is_refused() -> None:
    doc = plan_board()
    for op in (
        {"op": "add_scale", "scale_id": "x", "px_per_m": 1, "page_id": "p9"},
        {"op": "set_scale", "scale_id": "sc", "px_per_m": 1, "page_id": "p9"},
        {"op": "add_dimension", "dimension_id": "x", "start": {"x": 0, "y": 0},
         "end": {"x": 1, "y": 1}, "page_id": "p9"},
        {"op": "set_dimension", "dimension_id": "span", "offset": 1, "page_id": "p9"},
    ):  # fmt: skip
        with pytest.raises(BatchError, match="unknown page 'p9'"):
            doc.apply_batch([op], author=HUMAN)


def test_a_point_on_another_page_is_refused() -> None:
    doc = plan_board()
    doc.apply_batch([{"op": "add_page", "page_id": "p2"}], author=HUMAN)
    with pytest.raises(BatchError, match="unknown object"):
        doc.apply_batch([{"op": "add_dimension", "dimension_id": "x", "page_id": "p2",
                          "start": {"object_id": "plan"}, "end": {"x": 0, "y": 0}}],
                        author=HUMAN)  # fmt: skip


# ---------------------------------------------------------------- agents, export, save


def test_the_agent_summary_reports_the_measurement() -> None:
    doc = plan_board()
    layout = page_layout(doc.page())
    summary = object_summary(dim(doc), layout, full=True)
    assert summary["text"] == "6.00 m" and summary["length_m"] == pytest.approx(6.0)
    assert summary["scale_id"] == "sc" and summary["points"] == [[100.0, 500.0], [700.0, 500.0]]
    scale = object_summary(doc.page().scales["sc"], layout, full=True)
    assert scale["px_per_m_now"] == {"x": 100.0, "y": 100.0} and scale["bar_label"] == "1 m"


def test_svg_export_draws_the_dimension_and_the_scale_bar() -> None:
    doc = plan_board()
    root = ElementTree.fromstring(page_to_svg(doc.page()))
    groups = {g.get("data-dimension-id") or g.get("data-scale-id"): g for g in root.iter(f"{SVG}g")}
    span = groups["span"]
    assert "".join(t.text or "" for t in span.iter(f"{SVG}text")) == "6.00 m"
    assert len([el for el in span.iter() if el.get("data-part") == "end"]) == 2
    assert "".join(t.text or "" for t in groups["sc"].iter(f"{SVG}text")) == "1 m"
    doc.apply_dict({"op": "set_scale", "scale_id": "sc", "bar": False})
    assert 'data-scale-id="sc"' in page_to_svg(doc.page())
    assert "1 m" not in page_to_svg(doc.page())


@pytest.mark.skipif(not png_available(), reason="the [render] extra is not installed")
def test_png_export_draws_the_dimension() -> None:
    assert page_to_png(plan_board().page(), fit="content").startswith(b"\x89PNG")


@pytest.mark.skipif(not render_available(), reason="the [render] extra is not installed")
def test_pdf_export_draws_the_dimension() -> None:
    doc = plan_board()
    doc.apply_dict({"op": "set_dimension", "dimension_id": "span", "style": "tick"})
    assert page_to_pdf(doc.page(), fit="content").startswith(b"%PDF")


def test_save_and_load(tmp_path: Path) -> None:
    doc = plan_board()
    doc.apply_dict({"op": "transform_image", "image_id": "plan", "x": 0, "y": 0, "width": 300,
                    "height": 200})  # fmt: skip
    first = tmp_path / "a.apesketch.json"
    second = tmp_path / "b.apesketch.json"
    doc.save(first)
    again = Document.load(first)
    again.save(second)
    assert first.read_bytes() == second.read_bytes()
    assert text_of(again) == "6.00 m"
    assert again.page().scales["sc"].to_dict() == doc.page().scales["sc"].to_dict()
    copied = doc.page().copy()
    assert copied.dimensions["span"].page is copied and shown(copied.dimensions["span"]) == "6.00 m"


def test_the_document_and_the_ops_validate_against_the_schemas() -> None:
    jsonschema = pytest.importorskip("jsonschema")
    referencing = pytest.importorskip("referencing")
    registry: Any = referencing.Registry().with_resources(
        (uri, referencing.Resource.from_contents(schema)) for uri, schema in all_schemas().items()
    )

    def validator(schema: dict[str, Any]) -> Any:
        return jsonschema.validators.validator_for(schema)(schema, registry=registry)

    doc = plan_board()
    doc.apply_dict({"op": "erase_image", "image_id": "plan"})
    for data in (plan_board().to_dict(), doc.to_dict()):
        validator(load_schema(DOCUMENT_SCHEMA)).validate(data)
    ops = validator(load_schema(OPS_SCHEMA))
    for op in (
        image(), SCALE, SPAN,
        {"op": "set_scale", "scale_id": "sc", "image_id": None, "ref_points": None,
         "ref_length": None, "units": "ft-in", "bar": False},
        {"op": "set_dimension", "dimension_id": "span", "precision": None, "scale_id": None,
         "start": {"x": 1, "y": 2}, "style": "dot"},
    ):  # fmt: skip
        ops.validate(op)


# ---------------------------------------------------------------- revert


def test_revert_puts_the_scale_and_dimension_back() -> None:
    doc = plan_board()
    before = doc.page().to_dict()
    rev = doc.apply_batch(
        [{"op": "set_scale", "scale_id": "sc", "px_per_m": 25},
         {"op": "set_dimension", "dimension_id": "span", "text": "<> typ.", "offset": 40},
         {"op": "erase_image", "image_id": "plan"}],
        author=A, allow_foreign=["sc", "span", "plan"],
    ).rev  # fmt: skip
    assert dim(doc).start.object_id is None
    doc.revert_batch(rev, author=HUMAN)
    assert doc.page().to_dict() == before
    assert text_of(doc) == "6.00 m"


# ---------------------------------------------------------------- the board mirror


def _image_board() -> list[dict[str, Any]]:
    return [{"send": [{**image(), "page_id": "p0"}, {**SCALE, "page_id": "p0"},
                      {**SPAN, "page_id": "p0"}]}]  # fmt: skip


def _p0(*ops: dict[str, Any]) -> dict[str, Any]:
    return {"send": [{**op, "page_id": "p0"} for op in ops]}


BOARD_CASES: dict[str, list[dict[str, Any]]] = {
    "resize_plan": [
        *_image_board(),
        _p0({"op": "transform_image", "image_id": "plan", "x": 0, "y": 0, "width": 1200,
             "height": 800}),
        {"undo": True},
        {"redo": True},
    ],  # fmt: skip
    "move_shape": [
        *_image_board(),
        _p0(shape("col", 200, 200),
            {"op": "add_dimension", "dimension_id": "d", "start": {"object_id": "col", "u": 0.5,
             "v": 0.5}, "end": {"x": 650, "y": 225}}),
        _p0({"op": "transform_shape", "shape_id": "col", "x": 300, "y": 200, "width": 100,
             "height": 50}),
        {"undo": True},
    ],  # fmt: skip
    "change_scale": [
        *_image_board(),
        _p0({"op": "set_scale", "scale_id": "sc", "px_per_m": 50, "units": "mm", "precision": 0}),
        _p0({"op": "set_scale", "scale_id": "sc", "ref_points": [[100, 100], [100, 500]],
             "ref_length": 2}),
        {"undo": True},
        {"undo": True},
        {"redo": True},
    ],  # fmt: skip
    "erase_plan_frees_and_undo_binds": [
        *_image_board(),
        _p0({"op": "erase_image", "image_id": "plan"}),
        {"undo": True},
        {"redo": True},
        {"undo": True},
    ],
    "erase_through_generic_erase": [
        *_image_board(),
        _p0({"op": "set_lock", "ids": ["span"], "locked": True}),
        _p0({"op": "erase", "ids": ["plan"]}),
        {"undo": True},
    ],
    "rebind_scale_and_resize": [
        *_image_board(),
        _p0({"op": "set_scale", "scale_id": "sc", "image_id": None, "x": 10, "y": 10}),
        _p0({"op": "transform_image", "image_id": "plan", "x": 0, "y": 0, "width": 300,
             "height": 200}),
        _p0({"op": "set_scale", "scale_id": "sc", "image_id": "plan"}),
        _p0({"op": "transform_image", "image_id": "plan", "x": 0, "y": 0, "width": 600,
             "height": 300}),
        {"undo": True},
        {"undo": True},
        {"undo": True},
    ],  # fmt: skip
    "erase_dimension_and_scale_undo": [
        *_image_board(),
        _p0({"op": "add_scale", "scale_id": "free", "px_per_m": 10, "x": 0, "y": 0},
            {"op": "set_dimension", "dimension_id": "span", "scale_id": "free"}),
        _p0({"op": "erase", "ids": ["span", "sc", "free"]}),
        {"undo": True},
        _p0({"op": "erase", "ids": ["free"]}),
        {"undo": True},
    ],
    "styles_and_move": [
        *_image_board(),
        _p0({"op": "add_dimension", "dimension_id": "d", "start": {"x": 0, "y": 0},
             "end": {"x": 300, "y": 400}, "style": "dot"}),
        _p0({"op": "set_dimension", "dimension_id": "d", "text": "<> typ.", "units": "ft-in",
             "precision": 1, "style": "tick", "offset": 25, "color": "#cc0000"}),
        _p0({"op": "move", "ids": ["d", "sc"], "dx": 40, "dy": -10}),
        _p0({"op": "set_dimension", "dimension_id": "d", "precision": None, "units": "auto",
             "end": {"object_id": "plan", "u": 1, "v": 0}}),
        {"undo": True},
        {"undo": True},
        {"undo": True},
        {"undo": True},
    ],  # fmt: skip
    # A plan stretched along x only, then erased and brought back (finding 3): undo must
    # put the scale back exactly (200 px/m along x, 100 along y), not at the mean.
    "erase_stretched_plan_undo": [
        *_image_board(),
        _p0({"op": "add_dimension", "dimension_id": "h", "start": {"object_id": "plan", "u": 0,
             "v": 0}, "end": {"object_id": "plan", "u": 0, "v": 1}}),
        _p0({"op": "transform_image", "image_id": "plan", "x": 100, "y": 100, "width": 1200,
             "height": 400}),
        _p0({"op": "erase_image", "image_id": "plan"}),
        {"undo": True},
        {"redo": True},
        {"undo": True},
    ],  # fmt: skip
    "erase_stretched_plan_and_scale_undo": [
        *_image_board(),
        _p0({"op": "transform_image", "image_id": "plan", "x": 100, "y": 100, "width": 1200,
             "height": 400}),
        _p0({"op": "set_lock", "ids": ["sc"], "locked": True}),
        _p0({"op": "erase", "ids": ["plan"]}),
        {"undo": True},
        _p0({"op": "set_lock", "ids": ["sc"], "locked": False}),
        _p0({"op": "erase", "ids": ["plan", "sc"]}),
        {"undo": True},
    ],  # fmt: skip
    "recalibrate_and_unbind_a_stretched_plan_undo": [
        *_image_board(),
        _p0({"op": "transform_image", "image_id": "plan", "x": 100, "y": 100, "width": 1200,
             "height": 400}),
        _p0({"op": "set_scale", "scale_id": "sc", "px_per_m": 50}),
        {"undo": True},
        _p0({"op": "set_scale", "scale_id": "sc", "image_id": None}),
        {"undo": True},
    ],  # fmt: skip
    # Freeing a scale keeps it in the range a scale stores (finding 2).
    "erase_shrunk_plan_frees_in_range": [
        _p0(image(), {"op": "add_scale", "scale_id": "sc", "image_id": "plan", "px_per_m": 0.05}),
        _p0({"op": "transform_image", "image_id": "plan", "x": 100, "y": 100, "width": 1,
             "height": 1}),
        _p0({"op": "erase_image", "image_id": "plan"}),
        {"undo": True},
    ],  # fmt: skip
    "calibrate_a_free_scale": [
        _p0({"op": "add_dimension", "dimension_id": "d", "start": {"x": 0, "y": 0},
             "end": {"x": 300, "y": 400}}),
        _p0({"op": "add_scale", "scale_id": "s", "ref_points": [[0, 0], [250, 0]],
             "ref_length": 5, "units": "cm", "precision": 0}),
        _p0({"op": "set_scale", "scale_id": "s", "ref_points": [[0, 0], [0, 100]],
             "ref_length": 4}),
        {"undo": True},
        {"undo": True},
    ],  # fmt: skip
}


def _host_state(doc: Document) -> dict[str, Any]:
    page = doc.page()
    texts: dict[str, str] = {}
    governing: dict[str, str | None] = {}
    points: dict[str, Any] = {}
    for dimension_id, d in page.dimensions.items():
        found = measured(d)
        texts[dimension_id] = found.text
        governing[dimension_id] = found.scale_id
        points[dimension_id] = [list(found.p1), list(found.p2)]
    scales: dict[str, Any] = {}
    for scale_id, s in page.scales.items():
        assert isinstance(s, ScaleObject)
        data = s.to_dict()
        scales[scale_id] = {k: data[k] for k in (
            "px_per_m", "image_id", "ref_width", "ref_height", "x", "y", "ref_points",
            "ref_length", "units", "precision", "bar", "locked")} | {
            "effective": effective_px_per_m(s)}  # fmt: skip
    dims: dict[str, Any] = {}
    for dimension_id, d in page.dimensions.items():
        data = d.to_dict()
        dims[dimension_id] = {k: data[k] for k in (
            "start", "end", "offset", "text", "units", "precision", "style", "color", "width",
            "text_size", "scale_id", "locked")}  # fmt: skip
    return {"texts": texts, "governing": governing, "points": points, "scales": scales,
            "dims": dims, "z": list(page.z_order)}  # fmt: skip


def _close(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool) or a is None or b is None:
        return a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(_close(x, y) for x, y in zip(a, b, strict=True))  # pyright: ignore[reportUnknownArgumentType, reportUnknownVariableType]
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_close(a[k], b[k]) for k in a)  # pyright: ignore[reportUnknownArgumentType, reportUnknownVariableType]
    return a == b


@pytest.fixture(scope="module")
def board_run(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    if NODE is None:
        pytest.skip("node is not installed")
    path = tmp_path_factory.mktemp("dims") / "cases.json"
    path.write_text(json.dumps(BOARD_CASES), encoding="utf-8")
    done = subprocess.run(
        [NODE, str(Path(__file__).parent / "js" / "dimension_board.mjs"), str(STATIC), str(path)],
        capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout)
    return result


@pytest.mark.parametrize("name", list(BOARD_CASES))
def test_the_board_and_the_host_agree_step_by_step(name: str, board_run: dict[str, Any]) -> None:
    """The host replays what the board sent (its batches, and what undo and redo emitted)
    and ends each step where the board did: same texts, scales, points and bindings."""
    run = board_run[name]
    doc = Document()
    for index, (sent, want) in enumerate(zip(run["sent"], run["states"], strict=True)):
        if sent:
            doc.apply_batch(copy.deepcopy(sent), author=HUMAN)
        got = _host_state(doc)
        assert got["texts"] == want["texts"], (name, index)
        for key in ("governing", "points", "scales", "dims", "z"):
            assert _close(got[key], want[key]), (name, index, key, got[key], want[key])


def test_board_undo_of_an_erased_plan_binds_the_points_and_the_scale_again(
    board_run: dict[str, Any],
) -> None:
    states = board_run["erase_plan_frees_and_undo_binds"]["states"]
    erased, undone, redone = states[1], states[2], states[3]
    assert erased["dims"]["span"]["start"] == {"x": 100, "y": 500}
    assert erased["scales"]["sc"]["image_id"] is None
    assert erased["texts"]["span"] == "6.00 m"
    assert undone["dims"]["span"]["start"] == {"object_id": "plan", "u": 0, "v": 1}
    assert undone["scales"]["sc"]["image_id"] == "plan"
    assert redone == erased
    locked = board_run["erase_through_generic_erase"]["states"]
    assert locked[-1]["dims"]["span"]["start"]["object_id"] == "plan"
    assert locked[-1]["dims"]["span"]["locked"] is True


def test_board_undo_of_an_erased_stretched_plan_restores_the_exact_scale(
    board_run: dict[str, Any],
) -> None:
    """Undo binds the scale again at px_per_m at its reference size, not the mean of x and y:
    the plan's width and height read what they read before the erase (finding 3)."""
    states = board_run["erase_stretched_plan_undo"]["states"]
    stretched, erased, undone, redone, again = states[2], states[3], states[4], states[5], states[6]
    assert stretched["texts"] == {"span": "6.00 m", "h": "4.00 m"}
    assert erased["scales"]["sc"]["image_id"] is None
    for state in (undone, again):
        assert state["texts"] == stretched["texts"]
        assert _close(state["scales"], stretched["scales"])
        assert state["dims"] == stretched["dims"]
    assert redone["texts"] == erased["texts"]
    # A locked scale on an erased plan, then the plan and the scale erased together.
    both = board_run["erase_stretched_plan_and_scale_undo"]["states"]
    for before, after in ((both[2], both[4]), (both[5], both[7])):
        assert _close(after["scales"], before["scales"]) and after["texts"] == before["texts"]
    assert both[4]["scales"]["sc"]["locked"] is True
    recal = board_run["recalibrate_and_unbind_a_stretched_plan_undo"]["states"]
    for done, undone_ in ((recal[2], recal[3]), (recal[4], recal[5])):
        assert done["scales"] != recal[1]["scales"]
        assert _close(undone_["scales"], recal[1]["scales"])
        assert undone_["texts"] == recal[1]["texts"]


def test_board_frees_a_scale_inside_its_range(board_run: dict[str, Any]) -> None:
    states = board_run["erase_shrunk_plan_frees_in_range"]["states"]
    assert states[2]["scales"]["sc"]["px_per_m"] == measure.PX_PER_M_MIN
    assert _close(states[3]["scales"], states[1]["scales"])


def test_board_resize_keeps_the_text(board_run: dict[str, Any]) -> None:
    states = board_run["resize_plan"]["states"]
    assert [s["texts"]["span"] for s in states] == ["6.00 m"] * 4
    assert states[1]["scales"]["sc"]["effective"] == pytest.approx(200.0)


def test_board_tool_helpers(board_run: dict[str, Any]) -> None:
    """Snapping to 0, 0.5 and 1, the signed offset, the typed length, and which scale a
    calibration line sets (the image's, else the page scale, else a new free one)."""
    got = board_run["_tool"]
    assert got["snap"] == [0, 0.5, 0.3, 1]
    assert got["offset"] == [20, -20]  # above a left-to-right line is positive
    assert got["on_plan"] == {"op": "set_scale", "scale_id": "sc",
                              "ref_points": [[100, 500], [700, 500]],
                              "ref_length": 6, "units": "m", "page_id": "p0"}  # fmt: skip
    assert got["on_detail"]["op"] == "add_scale" and got["on_detail"]["image_id"] == "detail"
    assert got["off_images"]["op"] == "set_scale" and got["off_images"]["scale_id"] == "pg"
    assert got["no_page_scale"]["op"] == "add_scale" and "image_id" not in got["no_page_scale"]
    parsed = got["parse"]
    assert parsed[:3] == pytest.approx([6.0, 6.0, 6.0])
    assert parsed[3] == pytest.approx(19 * 0.3048 + 8.5 * 0.0254)
    assert parsed[4:6] == pytest.approx([6.096, 236 * 0.0254])
    assert parsed[6] is None and parsed[7] == pytest.approx(6.5)
    assert got["parse_ft"] == pytest.approx(6.096)
    # Each calibration op is one the host accepts.
    for key in ("on_plan", "on_detail", "off_images", "no_page_scale"):
        op_from_dict(dict(got[key]))


def test_board_says_a_calibration_out_of_range_instead_of_sending_it(
    board_run: dict[str, Any],
) -> None:
    got = board_run["_calibration"]
    assert got["ok"] is None
    assert "too small" in got["too_small"] and "too large" in got["too_large"]
    assert "length" in got["too_long"] and "length" in got["not_a_length"]
    assert got["scales"] == ["fine"]  # 0.001 px/m and 1e9 px/m never reach the board's copy
    assert got["fine"] == 10  # nor a set_scale the host refuses (out of range; refs unbound)
    for name, (p1, p2, metres) in {
        "too_small": ((0, 0), (100, 0), 1e6),
        "too_large": ((0, 0), (1e6, 0), 1e-3),
    }.items():
        with pytest.raises(DocumentError):  # what the host would have said
            op_from_dict({"op": "add_scale", "scale_id": name, "ref_points": [p1, p2],
                          "ref_length": metres})  # fmt: skip


def test_board_finds_a_dimensions_scale_without_reading_every_object(
    board_run: dict[str, Any],
) -> None:
    """One page scale: the z_order is never read; two: its 1052 entries are read once for
    all fifty dimensions while the board's z_order version holds (finding 4)."""
    got = board_run["_lookup"]
    assert got["oneScale"] == 0
    assert got["cached"] == 1052
    assert got["texts"] == ["1.00 m", "2.00 m"]
