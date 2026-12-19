"""Every number a drawing scale or a dimension derives stays finite (spec item 18).

A scale bound to a picture divides by the picture's size, and its frame, its
bar, its freed value and the dimensions it governs are all derived from that.
A picture resized to ``1e-318`` px once made the frame ``Infinity``: a moved bar
stored ``x = inf`` and the next save failed; at ``1e-321`` a move divided by
zero; a freed scale kept a ``px_per_m`` the file then refused to load. These
tests hold the fixes: a box is at least ``limits.SIZE_MIN`` (refused on the
wire, raised on load), a scale is freed in range, a stored position stays
inside ``±COORD_MAX``, and no sequence of scale, dimension and image ops can put
a non-finite number in a Document, or save a file that loads back different.
"""

from __future__ import annotations

import json
import math
import random
from typing import Any

import pytest

from apeSketch import limits, measure
from apeSketch.agent.bodies import object_summary
from apeSketch.document import Document
from apeSketch.errors import DocumentError
from apeSketch.export import page_to_svg
from apeSketch.kinds.dimension import shown
from apeSketch.kinds.scale import (
    Frame,
    ScaleObject,
    factors,
    frame_of,
    move_scale,
    to_frame,
)
from apeSketch.ops import op_from_dict

HUMAN = "nico"
ASSET = "a-0123456789abcdef"


def plan(width: float = 1000, height: float = 1000, image_id: str = "plan") -> dict[str, Any]:
    return {"op": "add_image", "image_id": image_id, "asset_id": ASSET, "x": 0, "y": 0,
            "width": width, "height": height}  # fmt: skip


def saved_and_loaded(doc: Document) -> dict[str, Any]:
    """The pages as a saved file holds them, loaded back (strict JSON on the way)."""
    text = json.dumps(doc.to_dict(), allow_nan=False)
    return Document.from_dict(json.loads(text)).to_dict()["pages"]


# ---------------------------------------------------------------- the reviewer's cases


@pytest.mark.parametrize("width", [1e-318, 1e-321, 1e-300, 5e-4])
def test_a_picture_smaller_than_size_min_is_refused(width: float) -> None:
    doc = Document()
    doc.apply_batch([plan(), {"op": "add_scale", "scale_id": "sc", "image_id": "plan",
                              "px_per_m": 10}], author=HUMAN)  # fmt: skip
    with pytest.raises(DocumentError, match="at least 0.001"):
        doc.apply_batch([{"op": "transform_image", "image_id": "plan", "x": 0, "y": 0,
                          "width": width, "height": width}], author=HUMAN)  # fmt: skip
    with pytest.raises(DocumentError, match="at least 0.001"):
        doc.apply_batch([plan(width, 10, "other")], author=HUMAN)
    # The smallest allowed picture still moves its scale's bar to finite numbers that load.
    least = limits.SIZE_MIN
    doc.apply_batch([{"op": "transform_image", "image_id": "plan", "x": 0, "y": 0,
                      "width": least, "height": least}], author=HUMAN)  # fmt: skip
    doc.apply_batch([{"op": "move", "ids": ["sc"], "dx": limits.COORD_MAX, "dy": 5}],
                    author=HUMAN)  # fmt: skip
    sc = doc.page().scales["sc"]
    assert abs(sc.x) <= limits.COORD_MAX and math.isfinite(sc.y)
    assert saved_and_loaded(doc) == doc.to_dict()["pages"]


def test_the_size_floor_is_every_box_and_a_line_width() -> None:
    for op in (
        {"op": "add_shape", "shape_id": "s", "x": 0, "y": 0, "width": 1e-5, "height": 5},
        {"op": "add_text", "text_id": "t", "x": 0, "y": 0, "width": 5, "height": 1e-9},
        {"op": "add_frame", "frame_id": "f", "x": 0, "y": 0, "width": 1e-4, "height": 5},
        {"op": "set_stroke_style", "stroke_ids": ["s"], "width": 1e-6},
    ):
        with pytest.raises(DocumentError, match="at least 0.001"):
            op_from_dict(op)
    op_from_dict({"op": "add_shape", "shape_id": "s", "x": 0, "y": 0, "width": 1e-3, "height": 5})


def test_an_old_file_with_a_tiny_picture_loads_at_the_floor() -> None:
    doc = Document()
    doc.apply_batch([plan(), {"op": "add_scale", "scale_id": "sc", "image_id": "plan",
                              "px_per_m": 10}], author=HUMAN)  # fmt: skip
    data = doc.to_dict()
    page = data["pages"]["p0"]
    page["images"]["plan"]["width"] = 1e-318
    page["images"]["plan"]["height"] = 1e-321
    page["scales"]["sc"]["px_per_m"] = 5e-05  # what a freed scale once stored
    loaded = Document.from_dict(json.loads(json.dumps(data)))
    img = loaded.page().get("plan")
    assert (img.width, img.height) == (limits.SIZE_MIN, limits.SIZE_MIN)  # pyright: ignore[reportAttributeAccessIssue]
    assert loaded.page().scales["sc"].px_per_m == measure.PX_PER_M_MIN
    assert saved_and_loaded(loaded) == loaded.to_dict()["pages"]


@pytest.mark.parametrize(("px", "width", "kept"), [(5000.0, 1e6, 1e6), (0.05, 1.0, 0.01)])
def test_freeing_a_scale_keeps_it_in_range(px: float, width: float, kept: float) -> None:
    """Erasing or unbinding a stretched plan frees its scale at its value then, pulled
    into the range a scale stores: the saved file loads with the same numbers (finding 2)."""
    for free in ({"op": "erase", "ids": ["plan"]},
                 {"op": "set_scale", "scale_id": "sc", "image_id": None}):  # fmt: skip
        doc = Document()
        doc.apply_batch([plan(), {"op": "add_scale", "scale_id": "sc", "image_id": "plan",
                                  "px_per_m": px}], author=HUMAN)  # fmt: skip
        doc.apply_batch([{"op": "transform_image", "image_id": "plan", "x": 0, "y": 0,
                          "width": width, "height": width}], author=HUMAN)  # fmt: skip
        doc.apply_batch([free], author=HUMAN)
        sc = doc.page().scales["sc"]
        assert (sc.image_id, sc.px_per_m) == (None, kept)
        assert saved_and_loaded(doc) == doc.to_dict()["pages"]


def test_a_tiny_scale_shows_an_overflow_mark_not_a_crash() -> None:
    doc = Document()
    doc.apply_batch([
        plan(),
        {"op": "add_scale", "scale_id": "sc", "image_id": "plan", "px_per_m": 0.01},
        {"op": "add_dimension", "dimension_id": "d", "start": {"x": 0, "y": 0},
         "end": {"x": 1e7, "y": 0}, "scale_id": "sc", "units": "mm"},
        {"op": "transform_image", "image_id": "plan", "x": 0, "y": 0, "width": limits.SIZE_MIN,
         "height": limits.SIZE_MIN},
    ], author=HUMAN)  # fmt: skip
    assert shown(doc.page().dimensions["d"]) == "\u221e mm"  # 1e18 mm: past 2**52
    assert "\u221e mm" in page_to_svg(doc.page())


def test_the_frame_and_its_inverse_are_total() -> None:
    """A frame that is not finite and positive is no frame; a stored position stays in range."""
    sc = ScaleObject(scale_id="sc", px_per_m=10, image_id="plan", ref_width=1e-320,
                     ref_height=1.0)  # fmt: skip

    class _Page:
        def get(self, _id: str) -> Any:
            from apeSketch.kinds.image import ImageObject

            return ImageObject(image_id="plan", asset_id=ASSET, x=0, y=0, width=1e6, height=1)

    sc.page = _Page()
    assert frame_of(sc) == Frame()  # 1e6 / 1e-320 is Infinity
    assert all(math.isfinite(f) for f in factors(sc))
    move_scale(sc, 5, 5)
    assert (sc.x, sc.y) == (5.0, 5.0)
    assert to_frame(Frame(kx=1e-9, ky=1e-9), (1e7, -1e7)) == (limits.COORD_MAX, -limits.COORD_MAX)


# ---------------------------------------------------------------- the exact rebind (finding 3)


def test_set_scale_with_ref_size_puts_a_stretched_scale_back_exactly() -> None:
    doc = Document()
    doc.apply_batch([
        {**plan(600, 400), "x": 100, "y": 100},
        {"op": "add_scale", "scale_id": "sc", "image_id": "plan",
         "ref_points": [[100, 500], [700, 500]], "ref_length": 6},
        {"op": "transform_image", "image_id": "plan", "x": 100, "y": 100, "width": 1200,
         "height": 400},
    ], author=HUMAN)  # fmt: skip
    before = doc.page().scales["sc"].to_dict()
    doc.apply_batch([{"op": "erase", "ids": ["plan"]}], author=HUMAN)
    doc.apply_batch([
        {**plan(1200, 400), "x": 100, "y": 100},
        {"op": "set_scale", "scale_id": "sc", "image_id": "plan", "px_per_m": 100,
         "ref_width": 600, "ref_height": 400},
    ], author=HUMAN)  # fmt: skip
    after = doc.page().scales["sc"]
    assert factors(after) == (200.0, 100.0)
    got = after.to_dict()
    for key in ("px_per_m", "image_id", "ref_width", "ref_height", "ref_length"):
        assert got[key] == before[key], key
    assert got["x"] == pytest.approx(before["x"]) and got["y"] == pytest.approx(before["y"])


@pytest.mark.parametrize(
    ("op", "why"),
    [
        ({"ref_width": 600, "ref_height": 400}, "need px_per_m"),
        ({"px_per_m": 10, "ref_width": 600}, "together"),
        ({"px_per_m": 10, "ref_width": 1e-4, "ref_height": 4}, "at least"),
        ({"px_per_m": 10, "ref_width": 600, "ref_height": 400, "image_id": None}, "bound"),
    ],
)
def test_set_scale_ref_size_is_checked(op: dict[str, Any], why: str) -> None:
    doc = Document()
    doc.apply_batch([plan(), {"op": "add_scale", "scale_id": "sc", "image_id": "plan",
                              "px_per_m": 10}], author=HUMAN)  # fmt: skip
    before = doc.to_dict()["pages"]
    with pytest.raises(DocumentError, match=why):
        doc.apply_batch([{"op": "set_scale", "scale_id": "sc", **op}], author=HUMAN)
    assert doc.to_dict()["pages"] == before


# ---------------------------------------------------------------- no sequence breaks a number

SIZES = [1e-321, 1e-300, 5e-4, limits.SIZE_MIN, 0.5, 3.0, 600.0, 1e6, 2e6]
COORDS = [-limits.COORD_MAX, -5.5, 0.0, 3.25, 777.0, limits.COORD_MAX]
PX_PER_M = [1e-5, measure.PX_PER_M_MIN, 0.05, 1.0, 100.0, measure.PX_PER_M_MAX, 2e6]
IMAGES = ["plan", "other"]
SCALES = ["sc", "sd"]
DIMS = ["d1", "d2"]


def _random_op(rng: random.Random) -> dict[str, Any]:
    choice = rng.randrange(11)
    image_id = rng.choice(IMAGES)
    scale_id = rng.choice(SCALES)
    if choice == 0:
        return {"op": "add_image", "image_id": image_id, "asset_id": ASSET,
                "x": rng.choice(COORDS), "y": rng.choice(COORDS),
                "width": rng.choice(SIZES), "height": rng.choice(SIZES)}  # fmt: skip
    if choice in (1, 2):
        return {"op": "transform_image", "image_id": image_id, "x": rng.choice(COORDS),
                "y": rng.choice(COORDS), "width": rng.choice(SIZES),
                "height": rng.choice(SIZES)}  # fmt: skip
    if choice == 3:
        return {"op": "erase", "ids": [rng.choice(IMAGES + SCALES + DIMS)]}
    if choice == 4:
        op: dict[str, Any] = {"op": "add_scale", "scale_id": scale_id,
                              "px_per_m": rng.choice(PX_PER_M)}  # fmt: skip
        if rng.random() < 0.6:
            op["image_id"] = image_id
        return op
    if choice == 5:
        fields: list[dict[str, Any]] = [
            {"px_per_m": rng.choice(PX_PER_M)},
            {"image_id": rng.choice([*IMAGES, None])},
            {"x": rng.choice(COORDS), "y": rng.choice(COORDS)},
            {"ref_points": [[rng.choice(COORDS), 0], [rng.choice(COORDS), 1]],
             "ref_length": rng.choice([1e-6, 1.0, 1e9])},
            {"px_per_m": rng.choice(PX_PER_M), "ref_width": rng.choice(SIZES),
             "ref_height": rng.choice(SIZES)},
        ]  # fmt: skip
        return {"op": "set_scale", "scale_id": scale_id, **rng.choice(fields)}
    if choice in (6, 7):
        return {"op": "move", "ids": [rng.choice(SCALES + DIMS + IMAGES)],
                "dx": rng.choice(COORDS), "dy": rng.choice(COORDS)}  # fmt: skip
    if choice == 8:
        ends = [{"object_id": image_id, "u": rng.random(), "v": rng.random()},
                {"x": rng.choice(COORDS), "y": rng.choice(COORDS)}]  # fmt: skip
        return {"op": "add_dimension", "dimension_id": rng.choice(DIMS),
                "start": rng.choice(ends), "end": rng.choice(ends),
                "units": rng.choice(measure.DIMENSION_UNITS),
                "precision": rng.randrange(measure.PRECISION_MAX + 1)}  # fmt: skip
    if choice == 9:
        return {"op": "set_dimension", "dimension_id": rng.choice(DIMS),
                "scale_id": rng.choice([*SCALES, None])}  # fmt: skip
    return {"op": "erase_image", "image_id": image_id}


def _scales(pages: dict[str, Any]) -> list[Any]:
    return [page.get("scales", {}) for page in pages.values()]


def _check_finite(value: Any, where: str) -> None:
    if isinstance(value, float):
        assert math.isfinite(value), where
    elif isinstance(value, dict):
        for k, v in value.items():  # pyright: ignore[reportUnknownVariableType]
            _check_finite(v, f"{where}.{k}")
    elif isinstance(value, (list, tuple)):
        for i, v in enumerate(value):  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
            _check_finite(v, f"{where}[{i}]")


def test_no_sequence_of_scale_dimension_and_image_ops_breaks_a_number() -> None:
    """Random batches over extreme sizes, scales and moves: each refused or applied, the
    Document stays strict JSON, saves and loads back unchanged, and every derived length,
    bar and summary is finite text (finding 1)."""
    rng = random.Random(1802)
    applied = 0
    for _sequence in range(250):
        doc = Document()
        doc.apply_batch([plan()], author=HUMAN)
        for _step in range(20):
            ops = [_random_op(rng) for _ in range(rng.choice([1, 1, 2]))]
            try:
                doc.apply_batch(ops, author=HUMAN)
            except DocumentError:
                continue
            applied += 1
            pages = doc.to_dict()["pages"]
            _check_finite(pages, "pages")
            loaded = saved_and_loaded(doc)  # strict JSON, and it loads
            # The whole board loads with the same numbers: a move past COORD_MAX is
            # refused (ops/structure.py), so nothing a load would clamp is left.
            assert _scales(loaded) == _scales(pages), ops
            assert loaded == doc.to_dict()["pages"], ops
        page = doc.page()
        for obj in [*page.scales.values(), *page.dimensions.values()]:
            summary = object_summary(obj, {})
            _check_finite(summary, obj.id)
        for d in page.dimensions.values():
            text = shown(d)
            assert "e+" not in text and "inf" not in text and "nan" not in text, text
        page_to_svg(page)
    assert applied > 700  # the sequences did reach the cases (not all refused)


def test_the_schema_and_the_host_agree_on_the_floors() -> None:
    jsonschema = pytest.importorskip("jsonschema")
    referencing = pytest.importorskip("referencing")
    from apeSketch.schema import OPS_SCHEMA, all_schemas, load_schema

    registry: Any = referencing.Registry().with_resources(
        (uri, referencing.Resource.from_contents(schema)) for uri, schema in all_schemas().items()
    )
    schema = load_schema(OPS_SCHEMA)
    validator = jsonschema.validators.validator_for(schema)(schema, registry=registry)
    for bad in (
        {**plan(5e-4, 10)},
        {"op": "transform_image", "image_id": "i", "x": 0, "y": 0, "width": 1, "height": 1e-9},
        {"op": "set_scale", "scale_id": "sc", "px_per_m": 5e-3},
        {"op": "set_scale", "scale_id": "sc", "ref_width": 5, "ref_height": 5},
        {"op": "set_scale", "scale_id": "sc", "px_per_m": 5, "ref_width": 5},
        {"op": "set_scale", "scale_id": "sc", "px_per_m": 5, "ref_width": 1e-4, "ref_height": 5},
    ):
        assert list(validator.iter_errors(bad)), bad
        with pytest.raises(DocumentError):
            op_from_dict(bad)
    good = {"op": "set_scale", "scale_id": "sc", "px_per_m": 5, "ref_width": 5, "ref_height": 5}
    assert not list(validator.iter_errors(good))
    op_from_dict(good)
