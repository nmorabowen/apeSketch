"""The object-kind registry (spec 1.0): every kind round-trips, dispatch goes through it.

``SAMPLES`` needs one object per registered kind; the coverage test fails until
a new kind adds its own (``AProjects/guides/adding-an-object-kind.md``).
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, ClassVar

import pytest

import apeSketch.host
from apeSketch.agent.bodies import object_box, object_summary
from apeSketch.document import Document
from apeSketch.errors import DocumentError
from apeSketch.export import page_bounds, page_to_svg, resolve_view, write_agent_bundle
from apeSketch.geometry import BBox, bbox, drawn_bbox
from apeSketch.kinds import (
    KindSpec,
    kind_names,
    kind_spec,
    kind_specs,
    register_kind,
    spec_for_class,
    spec_of,
)
from apeSketch.kinds import _base as kinds_base
from apeSketch.kinds._base import envelope_dict, parse_envelope
from apeSketch.kinds._render import SvgOut
from apeSketch.kinds.dimension import DimEnd, DimensionObject
from apeSketch.kinds.equation import EquationObject
from apeSketch.kinds.frame import FrameObject
from apeSketch.kinds.question import QuestionObject
from apeSketch.kinds.scale import ScaleObject
from apeSketch.kinds.table import TableColumn, TableObject, TableRow, parse_cell
from apeSketch.kinds.viewsuggestion import ViewSuggestionObject
from apeSketch.ops._base import REGISTRY, Footprint
from apeSketch.schema import DOCUMENT_SCHEMA, load_schema
from apeSketch.textlayout import page_layout
from apeSketch.types import (
    ConnectorEnd,
    ConnectorObject,
    ImageObject,
    InkPoint,
    Page,
    PageObject,
    ShapeObject,
    Stroke,
    StrokeStyle,
    TextBlock,
    TextObject,
    TextRun,
)

ENVELOPE = ("id", "kind", "author", "layer", "locked", "z", "group_id")

SAMPLES: dict[str, PageObject] = {
    "stroke": Stroke(
        stroke_id="s-1",
        points=[InkPoint(10.0, 20.0, 0.0, 0.4), InkPoint(60.0, 25.0, 8.0, 0.7)],
        style=StrokeStyle(color="#2f5d50", width=3.0, kind="fountain", tip="chisel"),
        author="h",
        open=False,
    ),
    "image": ImageObject(
        image_id="i-1",
        asset_id="a-1",
        x=5.0,
        y=6.0,
        width=70.0,
        height=40.0,
        author="h",
        locked=True,
    ),
    "text": TextObject(
        text_id="t-1",
        content="Load P\nsecond line",
        x=100.0,
        y=40.0,
        width=160.0,
        height=60.0,
        author="agent:test#1",
        blocks=[
            TextBlock(kind="ul", indent=1, runs=[TextRun("Load "), TextRun("P", bold=True)]),
            TextBlock(runs=[TextRun("second line", color="#c64a1a")]),
        ],
    ),
    "frame": FrameObject(
        frame_id="f-1",
        x=0.0,
        y=0.0,
        width=300.0,
        height=200.0,
        title="Loads",
        children=["t-1", "s-1"],
        author="agent:test#1",
        group_id="g-1",
    ),
    "shape": ShapeObject(
        shape_id="sh-1",
        shape="diamond",
        x=300.0,
        y=40.0,
        width=180.0,
        height=140.0,
        fill="#fff4d6",
        stroke=None,
        stroke_width=3.0,
        dash="dashdot",
        opacity=0.75,
        content="Vu > phi Vc?\nyes",
        blocks=[
            TextBlock(runs=[TextRun("Vu > phi Vc?", bold=True)]),
            TextBlock(kind="ul", runs=[TextRun("yes", color="#2f5d50")]),
        ],
        font_size=18.0,
        text_color="#222222",
        align="left",
        valign="top",
        auto_grow=False,
        author="agent:test#1",
    ),
    "view_suggestion": ViewSuggestionObject(
        suggestion_id="vs-1",
        x=100.0,
        y=50.0,
        width=400.0,
        height=250.0,
        label="check the joint",
        author="agent:test#1",
        created=1700000000.0,
        dismissed=True,
    ),
    "equation": EquationObject(
        equation_id="eq-1",
        source="M_u <= phi M_n",
        x=520.0,
        y=60.0,
        width=140.0,
        height=26.0,
        font_size=28.0,
        color="#1a4f8a",
    ),
    "connector": ConnectorObject(
        connector_id="c-1",
        start=ConnectorEnd(object_id="sh-1", side="left", anchor=0.25),
        end=ConnectorEnd.free(40.0, 300.0),
        route="elbow",
        color="#b00020",
        width=3.0,
        dash="dashed",
        head_start="dot",
        head_end="triangle",
        opacity=0.8,
        label="R1",
        label_blocks=[TextBlock(runs=[TextRun("R1", bold=True)])],
        author="agent:test#1",
    ),
    "table": TableObject(
        table_id="tb-1",
        x=40.0,
        y=420.0,
        columns=[TableColumn("c1", 140.0, "left"), TableColumn("c2", 80.0, "right")],
        rows=[
            TableRow("r1", {"c1": parse_cell("Load"), "c2": parse_cell("kN")}),
            TableRow("r2", {"c1": parse_cell({"content": "Dead", "fill": "#fff4d6"})}),
        ],
        header_rows=1,
        border_color="#2f5d50",
        border_width=1.5,
        cell_padding=6.0,
        font_size=18.0,
        author="agent:test#1",
    ),
    "scale": ScaleObject(
        scale_id="sc-1",
        px_per_m=40.0,
        image_id="i-1",
        ref_width=320.0,
        ref_height=200.0,
        x=0.0,
        y=210.0,
        ref_points=((10.0, 20.0), (210.0, 20.0)),
        ref_length=5.0,
        units="mm",
        precision=0,
        author="human",
    ),
    "dimension": DimensionObject(
        dimension_id="d-1",
        start=DimEnd(object_id="sh-1", u=0.0, v=1.0),
        end=DimEnd.free(400.0, 300.0),
        offset=-25.0,
        text="<> typ.",
        units="mm",
        precision=1,
        style="tick",
        color="#1565c0",
        width=1.5,
        text_size=12.0,
        scale_id="sc-1",
        author="agent:test#1",
    ),
    "question": QuestionObject(
        question_id="q-1",
        content="Which load case governs?",
        x=700.0,
        y=40.0,
        width=360.0,
        height=240.0,
        prompt_height=48.0,
        status="answered",
        blocks=[TextBlock(runs=[TextRun("Which load case "), TextRun("governs?", bold=True)])],
        author="agent:test#1",
    ),
}


def test_every_registered_kind_has_a_sample() -> None:
    assert set(SAMPLES) == set(kind_names())


def test_the_builtin_kinds_register_in_saved_map_order() -> None:
    assert kind_names()[:4] == ("stroke", "image", "text", "shape")
    assert [spec.collection for spec in kind_specs()[:4]] == [
        "strokes",
        "images",
        "texts",
        "shapes",
    ]


@pytest.mark.parametrize("name", kind_names())
def test_a_kind_round_trips_through_its_spec(name: str) -> None:
    spec = kind_spec(name)
    obj = SAMPLES[name]
    assert spec_of(obj) is spec and spec_for_class(type(obj)) is spec
    assert obj.kind == name and spec.cls.KIND == name
    data = obj.to_dict()
    assert all(key in data for key in ("id", "kind", "z", "group_id", spec.id_field))
    assert data["id"] == data[spec.id_field] == obj.id
    assert spec.from_dict(json.loads(json.dumps(data))) == obj
    clone = obj.copy()
    assert clone == obj and clone is not obj


@pytest.mark.parametrize("name", kind_names())
def test_a_page_stores_each_kind_in_its_own_map(name: str) -> None:
    spec = kind_spec(name)
    page = Page(page_id="p0")
    for sample in SAMPLES.values():
        page.add(sample.copy())
    obj = SAMPLES[name]
    assert page.kind_of(obj.id) == name
    assert page.collection(name)[obj.id] == page.get(obj.id)
    assert page.of_kind(spec.cls) is page.by_kind[name]
    assert page.order_of(name) == [obj.id]
    data = page.to_dict()
    assert list(data)[5:] == [s.collection for s in kind_specs()]
    assert list(data[spec.collection]) == [obj.id]
    again = Page.from_dict(json.loads(json.dumps(data)))
    assert again == page
    copied = page.copy()
    assert copied == page
    assert copied.get(obj.id) is not page.get(obj.id)
    removed = page.remove(obj.id)
    assert removed.id == obj.id and page.kind_of(obj.id) is None
    assert obj.id not in page.collection(name) and obj.id not in page.z_order


def test_the_typed_views_are_the_registry_maps() -> None:
    page = Page(page_id="p0")
    assert page.strokes is page.by_kind["stroke"]
    assert page.images is page.by_kind["image"]
    assert page.texts is page.by_kind["text"]


def test_a_document_with_every_kind_saves_and_loads_byte_identical(tmp_path: Any) -> None:
    doc = Document()
    for sample in SAMPLES.values():
        doc.page().add(sample.copy())
    first = tmp_path / "a.apesketch.json"
    second = tmp_path / "b.apesketch.json"
    doc.save(first)
    Document.load(first).save(second)
    assert first.read_bytes() == second.read_bytes()


@pytest.mark.parametrize("name", kind_names())
def test_boxes_and_svg_come_from_the_kind(name: str) -> None:
    spec = kind_spec(name)
    obj = SAMPLES[name]
    assert bbox(obj) == spec.bbox(obj)
    assert drawn_bbox(obj) == (spec.drawn_bbox or spec.bbox)(obj)
    page = Page(page_id="p0")
    page.add(obj.copy())
    out = SvgOut(parts=[])
    if spec.svg is not None:
        spec.svg(obj, out)
    svg = page_to_svg(page)
    if spec.svg is None:  # working chrome, not drawing: never in an export (spec 19)
        assert spec.pdf is None and drawn_bbox(obj) is None
        assert obj.id not in svg
        return
    assert "".join(out.parts) and all(part in svg for part in out.parts)


# ---------------------------------------------------------------- a kind added later


@dataclass(slots=True)
class Dot:
    """A kind for these tests only: a filled circle."""

    KIND: ClassVar[str] = "dot"

    dot_id: str
    x: float
    y: float
    r: float = 5.0
    author: str = ""
    layer: str = "default"
    locked: bool = False
    z: int = 0
    group_id: str | None = None

    @property
    def id(self) -> str:
        return self.dot_id

    @property
    def kind(self) -> str:
        return self.KIND

    def copy(self) -> Dot:
        return replace(self)

    def to_dict(self) -> dict[str, object]:
        return {
            **envelope_dict(self.dot_id, self.KIND, z=self.z, group_id=self.group_id),
            "dot_id": self.dot_id,
            "x": self.x,
            "y": self.y,
            "r": self.r,
            "author": self.author,
            "layer": self.layer,
            "locked": self.locked,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> Dot:
        dot_id, z, group_id = parse_envelope(data, kind=cls.KIND, legacy_key="dot_id")
        x, y, r = data["x"], data["y"], data.get("r", 5.0)
        assert isinstance(x, (int, float)) and isinstance(y, (int, float))
        assert isinstance(r, (int, float))
        author = data.get("author", "")
        assert isinstance(author, str)
        return cls(dot_id, float(x), float(y), float(r), author=author, z=z, group_id=group_id)


def _dot_svg(dot: Dot, out: SvgOut) -> None:
    out.parts.append(f'<circle data-dot-id="{dot.dot_id}" cx="{dot.x}" cy="{dot.y}" r="{dot.r}"/>')


def _dot_summary(dot: Dot, layout: Mapping[str, Any]) -> dict[str, Any]:
    return {"r": dot.r, "layout": dict(layout)}


@pytest.fixture
def dot_kind() -> Iterator[KindSpec]:
    spec = register_kind(
        KindSpec(
            name="dot",
            cls=Dot,
            collection="dots",
            id_field="dot_id",
            from_dict=Dot.from_dict,
            bbox=lambda d: BBox(d.x - d.r, d.y - d.r, d.x + d.r, d.y + d.r),
            svg=_dot_svg,
            summary=_dot_summary,
            search_text=lambda d: f"dot {d.dot_id}",
            layout=lambda d: {"label_width": 2 * d.r},
        )
    )
    try:
        yield spec
    finally:
        del kinds_base._KINDS["dot"]
        del kinds_base._BY_CLASS[Dot]


def test_a_registered_kind_is_stored_saved_and_drawn_without_other_changes(
    dot_kind: KindSpec, tmp_path: Any
) -> None:
    doc = Document()
    doc.apply_dict({"op": "add_stroke", "stroke_id": "s1", "points": [[0, 0, 0], [9, 9, 1]]})
    page = doc.page()
    page.add(Dot("d1", x=300, y=200, r=10, author="h"))
    assert page.kind_of("d1") == "dot" and page.z_order == ["s1", "d1"]
    assert page.get("d1") is page.collection("dot")["d1"]

    data = page.to_dict()
    assert list(data["dots"]) == ["d1"]
    assert Page.from_dict(json.loads(json.dumps(data))) == page

    svg = page_to_svg(page)
    assert svg.index('data-stroke-id="s1"') < svg.index('data-dot-id="d1"')
    assert bbox(page.get("d1")) == BBox(290, 190, 310, 210)  # type: ignore[arg-type]
    assert page_bounds(page) is not None and page_bounds(page)["max_x"] == 310  # type: ignore[index]
    assert resolve_view(page, "content", margin=0).max_y == 210

    obj = page.get("d1")
    assert obj is not None
    summary = object_summary(obj, {"d1": {"note": 1}})
    assert summary["kind"] == "dot" and summary["r"] == 10 and summary["layout"] == {"note": 1}
    assert object_box(obj, {}) == BBox(290, 190, 310, 210)

    manifest = write_agent_bundle(doc, tmp_path / "bundle")
    assert manifest["dot_count"] == 1 and manifest["stroke_count"] == 1
    assert page_layout(page) == {"d1": {"label_width": 20.0}}

    doc.page().remove("d1")  # a saved file is read only with the kinds registered


def test_a_clashing_kind_is_refused(dot_kind: KindSpec) -> None:
    with pytest.raises(TypeError, match="clashes"):
        register_kind(dot_kind)
    other = type("Dot2", (), {"KIND": "dot2"})
    with pytest.raises(TypeError, match="clashes"):
        register_kind(replace(dot_kind, name="dot2", cls=other))  # same collection
    with pytest.raises(TypeError, match="KIND"):
        register_kind(replace(dot_kind, name="other", collection="others"))
    assert "dot2" not in kind_names() and "other" not in kind_names()


# ---------------------------------------------------------------- unknown kinds


def test_an_unknown_kind_is_refused_as_before() -> None:
    with pytest.raises(DocumentError, match="unknown object kind"):
        kind_spec("hologram")
    with pytest.raises(DocumentError, match="not a registered"):
        spec_of(object())
    with pytest.raises(DocumentError, match="unknown object kind"):
        Page(page_id="p0").collection("hologram")

    stroke = SAMPLES["stroke"].to_dict()
    mislabelled = {**stroke, "kind": "hologram"}
    with pytest.raises(ValueError, match="expected 'stroke'"):
        Page.from_dict({"page_id": "p0", "z_order": ["s-1"], "strokes": {"s-1": mislabelled}})
    # A map of a kind this build does not know is not read, so its ids are unknown.
    future = {"page_id": "p0", "z_order": ["h-1"], "holograms": {"h-1": {"kind": "hologram"}}}
    with pytest.raises(DocumentError, match="unknown ids"):
        Page.from_dict(future)


def test_an_id_used_by_two_kinds_is_refused() -> None:
    page = {
        "page_id": "p0",
        "z_order": ["x"],
        "strokes": {"x": {**SAMPLES["stroke"].to_dict(), "id": "x", "stroke_id": "x"}},
        "texts": {"x": {**SAMPLES["text"].to_dict(), "id": "x", "text_id": "x"}},
    }
    with pytest.raises(DocumentError, match="same id for two kinds: x"):
        Page.from_dict(page)


# ---------------------------------------------------------------- schema


def test_the_document_schema_names_every_kind() -> None:
    """Each kind's map is a page property; only the first three are required.

    A v1 file saved before a kind existed has no map for it (the loader reads
    it as empty), so a later kind's map stays optional in the schema.
    """
    schema = load_schema(DOCUMENT_SCHEMA)
    page = schema["$defs"]["page"]
    for spec in kind_specs():
        assert spec.collection in page["properties"], spec.name
        assert spec.name in schema["$defs"], spec.name
        ref = page["properties"][spec.collection]["additionalProperties"]["$ref"]
        assert ref == f"#/$defs/{spec.name}"
    assert {"strokes", "images", "texts"} <= set(page["required"])


def test_a_v1_page_without_a_later_kinds_map_loads() -> None:
    raw = Page(page_id="p0").to_dict()
    del raw["texts"]  # as if text were a kind added after this file was saved
    page = Page.from_dict(raw)
    assert page.texts == {}


# ---------------------------------------------------------------- an op's own handler


@dataclass(frozen=True, slots=True)
class _Retitle:
    """A test op with no Document handler: it carries ``apply(page)``."""

    kind: ClassVar[str] = "test_retitle_background"
    footprint: ClassVar[Footprint] = Footprint(whole_page=True)

    color: str
    page_id: str = "p0"

    def to_dict(self) -> dict[str, Any]:
        return {"op": self.kind, "color": self.color, "page_id": self.page_id}

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> _Retitle:
        return cls(color=str(data["color"]), page_id=page_id)

    def apply(self, page: Page) -> None:
        if not self.color.startswith("#"):
            raise DocumentError("color must start with #")
        page.background = self.color


@pytest.fixture
def retitle_op() -> Iterator[None]:
    REGISTRY[_Retitle.kind] = _Retitle
    try:
        yield
    finally:
        del REGISTRY[_Retitle.kind]


def test_an_op_without_a_document_handler_runs_its_own_apply(retitle_op: None) -> None:
    doc = Document()
    doc.apply_dict({"op": "test_retitle_background", "color": "#000000"})
    assert doc.page().background == "#000000" and doc.revision == 1
    doc.apply_batch([{"op": "test_retitle_background", "color": "#123456"}])
    assert doc.page().background == "#123456"
    from apeSketch.errors import BatchError

    with pytest.raises(BatchError):
        doc.apply_batch(
            [
                {"op": "set_background", "color": "#ffffff"},
                {"op": "test_retitle_background", "color": "red"},
            ]
        )
    assert doc.page().background == "#123456"  # the batch was all or none


# ---------------------------------------------------------------- the board side

STATIC = Path(apeSketch.host.__file__).resolve().parent / "static"
# board.js (pages.js for the pages themselves) and history.js keep these
PAGE_OPS = {
    "clear_page",
    "set_background",
    "add_page",
    "rename_page",
    "move_page",
    "delete_page",
}


def test_every_kind_has_a_board_module_in_the_board_registry() -> None:
    index = (STATIC / "kinds" / "index.js").read_text(encoding="utf-8")
    for name in kind_names():
        assert (STATIC / "kinds" / f"{name}.js").is_file(), f"no static/kinds/{name}.js"
        assert f'from "./{name}.js";' in index, f"kinds/index.js does not import {name}.js"


def test_the_board_mirrors_every_kind_op_in_a_kind_module() -> None:
    from apeSketch.ops import OP_NAMES

    sources = [p.read_text(encoding="utf-8") for p in (STATIC / "kinds").glob("*.js")]
    for name in OP_NAMES:
        if name in PAGE_OPS:
            continue
        handler = re.compile(rf"^\s+{name}\(page, op\b", re.MULTILINE)
        found = [src for src in sources if handler.search(src)]
        assert len(found) == 1, f"op {name}: {len(found)} board handlers in static/kinds/"


def test_the_kind_modules_ship_with_the_package() -> None:
    pyproject = tomllib.loads((STATIC.parents[3] / "pyproject.toml").read_text(encoding="utf-8"))
    globs = pyproject["tool"]["setuptools"]["package-data"]["apeSketch.host"]
    assert "static/kinds/*" in globs
