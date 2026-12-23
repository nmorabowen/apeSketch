"""Schema v1: shipped JSON Schemas, op examples, v0 -> v1 loading (spec 0.1)."""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

import pytest

from apeSketch import mathrender
from apeSketch.document import Document
from apeSketch.errors import DocumentError
from apeSketch.export import page_to_svg
from apeSketch.kinds.equation import EquationObject
from apeSketch.ops import OP_NAMES, SCHEMA_ID, SCHEMA_V0, op_from_dict, op_to_dict
from apeSketch.ops._base import REGISTRY
from apeSketch.schema import DOCUMENT_SCHEMA, OPS_SCHEMA, all_schemas, load_schema

jsonschema = pytest.importorskip("jsonschema")
referencing = pytest.importorskip("referencing")

FIXTURES = Path(__file__).parent / "fixtures"
V0_FIXTURE = FIXTURES / "v0_interleaved.json"
# Today's (v0) draw order for that fixture: images, then text, then strokes.
V0_DRAW_ORDER = ["i-a", "i-b", "t-b", "t-c", "s-a", "s-b", "s-c"]


def _validator(name: str) -> Any:
    registry: Any = referencing.Registry().with_resources(
        (uri, referencing.Resource.from_contents(schema)) for uri, schema in all_schemas().items()
    )
    schema = load_schema(name)
    cls = jsonschema.validators.validator_for(schema)
    cls.check_schema(schema)
    return cls(schema, registry=registry)


@pytest.fixture(scope="module")
def ops_validator() -> Any:
    return _validator(OPS_SCHEMA)


@pytest.fixture(scope="module")
def doc_validator() -> Any:
    return _validator(DOCUMENT_SCHEMA)


def _op_examples() -> list[tuple[str, dict[str, Any]]]:
    defs = load_schema(OPS_SCHEMA)["$defs"]
    out: list[tuple[str, dict[str, Any]]] = []
    for name in OP_NAMES:
        for i, example in enumerate(defs[name].get("examples", [])):
            out.append((f"{name}[{i}]", example))
    return out


OP_EXAMPLES = _op_examples()


def _errors(validator: Any, instance: object) -> list[str]:
    return [e.message for e in validator.iter_errors(instance)]


# ---- the schemas themselves


def test_schemas_are_draft_2020_12_and_ship_with_the_package() -> None:
    for name in (DOCUMENT_SCHEMA, OPS_SCHEMA):
        schema = load_schema(name)
        assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
        jsonschema.Draft202012Validator.check_schema(schema)
    assert load_schema(DOCUMENT_SCHEMA)["properties"]["schema"]["const"] == SCHEMA_ID


def test_ops_schema_op_list_is_the_registry() -> None:
    schema = load_schema(OPS_SCHEMA)
    registered = set(REGISTRY)
    assert set(OP_NAMES) == registered
    enum = schema["properties"]["op"]["enum"]
    assert len(enum) == len(set(enum)) and set(enum) == registered
    refs = [ref["$ref"] for ref in schema["oneOf"]]
    assert len(refs) == len(set(refs)) and set(refs) == {f"#/$defs/{n}" for n in registered}


def test_ops_schema_covers_every_op_with_examples() -> None:
    schema = load_schema(OPS_SCHEMA)
    for name in OP_NAMES:
        assert schema["$defs"][name]["properties"]["op"] == {"const": name}
        assert schema["$defs"][name].get("examples"), f"{name} has no example"
    assert {ex["op"] for _, ex in OP_EXAMPLES} == set(OP_NAMES)


@pytest.mark.parametrize(("label", "example"), OP_EXAMPLES, ids=[lbl for lbl, _ in OP_EXAMPLES])
def test_every_op_example_validates_and_round_trips(
    label: str, example: dict[str, Any], ops_validator: Any
) -> None:
    assert _errors(ops_validator, example) == [], label
    op = op_from_dict(copy.deepcopy(example))
    encoded = op_to_dict(op)
    assert op_from_dict(encoded) == op
    assert _errors(ops_validator, encoded) == []
    # The examples are written in canonical form: every field survives unchanged.
    for key, value in example.items():
        assert encoded[key] == value, (label, key)


@pytest.mark.parametrize(
    "bad",
    [
        {"op": "begin_stroke"},
        {"op": "begin_stroke", "stroke_id": ""},
        {"op": "begin_stroke", "stroke_id": "s", "colour": "red"},
        {"op": "append_points", "stroke_id": "s", "points": []},
        {"op": "append_points", "stroke_id": "s", "points": [[1, 2]]},
        {"op": "add_image", "image_id": "i", "asset_id": "a", "width": 0, "height": 5},
        {"op": "add_text", "text_id": "t", "width": 10},
        {"op": "set_text_style", "text_id": "t"},
        {"op": "set_image_lock", "image_id": "i", "locked": "yes"},
        {"op": "move_strokes", "stroke_ids": [], "dx": 1, "dy": 1},
        {"op": "move_strokes", "stroke_ids": ["s"], "dx": 1},
        {"op": "set_stroke_style", "stroke_ids": ["s"]},
        {"op": "set_stroke_style", "stroke_ids": ["s"], "width": 0},
        {"op": "add_stroke", "stroke_id": "s", "points": [[1, 2, 3]], "above": ""},
        {"op": "add_stroke", "stroke_id": "s", "points": [[1, 2, 3]], "above": 7},
        {"op": "no_such_op"},
    ],
)
def test_ops_schema_rejects_bad_ops(bad: dict[str, Any], ops_validator: Any) -> None:
    assert _errors(ops_validator, bad)


def test_schema_and_op_from_dict_agree_on_refusals(ops_validator: Any) -> None:
    for bad in (
        {"op": "set_text_style", "text_id": "t"},
        {"op": "add_image", "image_id": "i", "asset_id": "a", "width": 0, "height": 5},
        {"op": "set_image_lock", "image_id": "i", "locked": "yes"},
        {"op": "move_strokes", "stroke_ids": [], "dx": 1, "dy": 1},
        {"op": "set_stroke_style", "stroke_ids": ["s"]},
        {"op": "set_stroke_style", "stroke_ids": ["s"], "width": 0},
        {"op": "add_stroke", "stroke_id": "s", "points": [[1, 2, 3]], "above": 7},
    ):
        assert _errors(ops_validator, bad)
        with pytest.raises(DocumentError):
            op_from_dict(bad)


# ---- saved documents


def _adding_examples() -> list[dict[str, Any]]:
    """Copies of the examples that add an object, connectors last (they bind to shapes)."""
    adds = [
        copy.deepcopy(example)
        for _, example in OP_EXAMPLES
        if example["op"].startswith("add_") or example["op"] == "begin_stroke"
    ]
    return sorted(adds, key=lambda example: example["op"] == "add_connector")


def _every_kind_document() -> Document:
    doc = Document()
    for example in _adding_examples():
        if example["op"] == "add_equation" and not mathrender.available():
            # Without the [math] extra the op is refused; the object is still valid.
            doc.page().add(
                EquationObject(
                    equation_id=example["equation_id"],
                    source=example["source"],
                    x=example["x"],
                    y=example["y"],
                    width=example.get("width", 120.0),
                    height=example.get("height", 30.0),
                    author="human",
                )
            )
            continue
        doc.apply_dict(example)
    doc.apply_dict({"op": "append_points", "stroke_id": "s-1", "points": [[1, 1, 0, 0.5]]})
    doc.apply_dict({"op": "end_stroke", "stroke_id": "s-1"})
    doc.apply_dict({"op": "set_image_lock", "image_id": "i-plan", "locked": True})
    for _, example in OP_EXAMPLES:
        if example["op"] in ("move_strokes", "set_stroke_style"):
            doc.apply_dict(copy.deepcopy(example))
    return doc


def test_saved_document_validates(doc_validator: Any, tmp_path: Path) -> None:
    doc = _every_kind_document()
    data = doc.to_dict()
    assert data["schema"] == SCHEMA_ID
    assert _errors(doc_validator, data) == []
    path = tmp_path / "doc.apesketch.json"
    doc.save(path)
    on_disk = json.loads(path.read_text(encoding="utf-8"))
    assert _errors(doc_validator, on_disk) == []
    assert Document.load(path).to_dict() == data


def test_document_schema_rejects_broken_pages(doc_validator: Any) -> None:
    data = _every_kind_document().to_dict()
    page = data["pages"]["p0"]

    missing_envelope = copy.deepcopy(data)
    del missing_envelope["pages"]["p0"]["texts"]["t-title"]["z"]
    assert _errors(doc_validator, missing_envelope)

    wrong_kind = copy.deepcopy(data)
    wrong_kind["pages"]["p0"]["images"]["i-plan"]["kind"] = "text"
    assert _errors(doc_validator, wrong_kind)

    v0_lists = copy.deepcopy(data)
    v0_lists["pages"]["p0"]["stroke_order"] = page["z_order"]
    assert _errors(doc_validator, v0_lists)

    repeated = copy.deepcopy(data)
    repeated["pages"]["p0"]["z_order"].append(page["z_order"][0])
    assert _errors(doc_validator, repeated)

    # The revision log's items are batch.v1.json revision records.
    bad_log = copy.deepcopy(data)
    bad_log["history"][0]["kind"] = "nonsense"
    assert _errors(doc_validator, bad_log)

    # A legacy ops log still validates: its items resolve to ops.v1.json through its $id.
    legacy = copy.deepcopy(data)
    legacy["ops"] = [{"op": "add_text", "text_id": "t-x", "content": "x", "width": 1, "height": 1}]
    assert _errors(doc_validator, legacy) == []
    legacy["ops"].append({"op": "no_such_op"})
    assert _errors(doc_validator, legacy)


def _legacy_v1_ops(doc: Document) -> list[dict[str, Any]]:
    """The ops log a 0.1/0.2 file carried, from the examples the document was built with."""
    return [
        example
        for example in _adding_examples()
        # no 0.1/0.2 log holds an equation (spec 11) or a view suggestion (spec 19, stamped)
        if example["op"] not in ("add_equation", "add_view_suggestion")
    ]


def test_v1_with_ops_and_pages_loads_without_replaying_and_resaves_without_ops() -> None:
    doc = _every_kind_document()
    data = json.loads(json.dumps(doc.to_dict()))
    del data["history"]
    # A log that would not replay (erase of a missing id) proves it is not replayed.
    data["ops"] = [*_legacy_v1_ops(doc), {"op": "erase_text", "text_id": "gone", "page_id": "p0"}]
    loaded = Document.from_dict(data)
    assert loaded.page().z_order == doc.page().z_order
    assert loaded.revision == doc.revision
    resaved = loaded.to_dict()
    assert "ops" not in resaved
    assert resaved["pages"] == doc.to_dict()["pages"]


def test_v1_with_ops_and_no_pages_replays() -> None:
    doc = Document()
    for op in _legacy_v1_ops(doc):
        doc.apply_dict(op)
    data = {
        "schema": SCHEMA_ID, "units": "css_px", "revision": doc.revision,
        "active_page_id": "p0", "ops": _legacy_v1_ops(doc),
    }
    loaded = Document.from_dict(data)
    assert loaded.to_dict()["pages"] == doc.to_dict()["pages"]
    assert "ops" not in loaded.to_dict()


def test_unknown_schema_refused() -> None:
    with pytest.raises(DocumentError, match="unsupported schema"):
        Document.from_dict({"schema": "apeSketch.document.v9", "pages": {}})


# ---- v0 documents


def _v0() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(V0_FIXTURE.read_text(encoding="utf-8"))
    assert data["schema"] == SCHEMA_V0
    return data


def _svg_ids(svg: str) -> list[str]:
    seen: list[str] = []
    for match in re.finditer(r'data-(?:image|text|stroke)-id="([^"]+)"', svg):
        if match.group(1) not in seen:
            seen.append(match.group(1))
    return seen


@pytest.mark.parametrize("path", ["ops", "pages"])
def test_v0_fixture_loads_into_v1_with_the_same_draw_order(path: str, doc_validator: Any) -> None:
    data = _v0()
    if path == "pages":
        del data["ops"]  # pages-only v0 snapshot
    doc = Document.from_dict(data)
    page = doc.page()
    assert page.z_order == V0_DRAW_ORDER
    assert [obj.z for obj in page.objects()] == list(range(len(V0_DRAW_ORDER)))
    assert page.stroke_order == ["s-a", "s-b", "s-c"]
    assert page.image_order == ["i-a", "i-b"]
    assert page.text_order == ["t-b", "t-c"]

    saved = doc.to_dict()
    assert saved["schema"] == SCHEMA_ID
    assert _errors(doc_validator, saved) == []
    again = Document.from_json(json.dumps(saved))
    assert again.page().z_order == V0_DRAW_ORDER
    assert again.to_dict()["pages"] == saved["pages"]

    # SVG export is byte-identical to what the v0 code drew for this file, except
    # that the one-point stroke s-c is a dot now (ADR 0010 A2; it drew nothing).
    svg = page_to_svg(again.page())
    expected = (FIXTURES / "v0_interleaved.svg").read_text(encoding="utf-8")
    assert svg == expected
    assert _svg_ids(svg) == V0_DRAW_ORDER


def test_v0_without_schema_field_reads_as_v0() -> None:
    data = _v0()
    del data["schema"]
    del data["ops"]
    assert Document.from_dict(data).page().z_order == V0_DRAW_ORDER


def test_v0_pages_with_an_id_shared_by_two_kinds_are_refused() -> None:
    data = _v0()
    del data["ops"]
    page = data["pages"]["p0"]
    for old, new in (("t-c", "s-a"), ("i-b", "s-b")):
        text_or_image = "texts" if old.startswith("t-") else "images"
        order_key = "text_order" if old.startswith("t-") else "image_order"
        obj = page[text_or_image].pop(old)
        obj["text_id" if old.startswith("t-") else "image_id"] = new
        page[text_or_image][new] = obj
        page[order_key] = [new if x == old else x for x in page[order_key]]
    with pytest.raises(DocumentError, match="same id for two kinds: s-a, s-b"):
        Document.from_dict(data)


def test_v0_log_with_an_id_shared_by_two_kinds_is_refused() -> None:
    data = _v0()
    data["ops"].append(
        {"op": "add_text", "text_id": "s-c", "content": "x", "width": 10, "height": 10}
    )
    with pytest.raises(DocumentError, match=r"id 's-c' already exists on page 'p0' as stroke"):
        Document.from_dict(data)


def test_v1_page_with_an_id_shared_by_two_kinds_is_refused() -> None:
    data = _every_kind_document().to_dict()
    page = data["pages"]["p0"]
    text = page["texts"].pop("t-list")
    text["id"] = text["text_id"] = "s-2"
    page["texts"]["s-2"] = text
    page["z_order"] = [oid for oid in page["z_order"] if oid != "t-list"]
    with pytest.raises(DocumentError, match="same id for two kinds: s-2"):
        Document.from_dict(data)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda p: p["z_order"].append("ghost"), "unknown ids"),
        (lambda p: p["z_order"].remove("t-title"), "misses ids"),
        (lambda p: p["z_order"].append(p["z_order"][0]), "repeats"),
    ],
)
def test_v1_z_order_must_list_every_object_once(mutate: Any, message: str) -> None:
    data = _every_kind_document().to_dict()
    mutate(data["pages"]["p0"])
    with pytest.raises(DocumentError, match=message):
        Document.from_dict(data)


def test_v1_z_order_list_wins_over_stale_z_values() -> None:
    data = _every_kind_document().to_dict()
    page = data["pages"]["p0"]
    page["z_order"].reverse()
    doc = Document.from_dict(data)
    assert doc.page().z_order == page["z_order"]
    assert [obj.z for obj in doc.page().objects()] == list(range(len(page["z_order"])))


def test_real_board_saved_as_v1_validates(real_board: Path, doc_validator: Any) -> None:
    doc = Document.from_json(real_board.read_text(encoding="utf-8"))
    saved = json.loads(doc.to_json())
    assert saved["schema"] == SCHEMA_ID
    assert _errors(doc_validator, saved) == []


def test_real_board_saves_smaller_with_a_log_and_reloads_identical(
    real_board: Path, tmp_path: Path
) -> None:
    doc = Document.from_json(real_board.read_text(encoding="utf-8"))
    first = tmp_path / "a.ape"
    doc.save(first)
    reloaded = Document.load(first)
    assert reloaded.to_dict()["pages"] == doc.to_dict()["pages"]
    assert reloaded.revision == doc.revision
    again = tmp_path / "b.ape"
    reloaded.save(again)
    assert again.read_bytes() == first.read_bytes()
    # Before: the full op log rode along in every save.
    legacy = json.loads(real_board.read_text(encoding="utf-8"))
    old_size = len(json.dumps(legacy, indent=2, sort_keys=True).encode("utf-8"))
    print(f"real board: source {real_board.stat().st_size} B, v1 save {first.stat().st_size} B")
    assert "ops" not in json.loads(first.read_text(encoding="utf-8"))
    if legacy.get("ops"):
        assert first.stat().st_size < old_size
