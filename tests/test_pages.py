"""Pages (spec item 17): add, rename, move and delete pages; ops on an unknown page are refused.

Which page a device shows is the device's own (ADR 0006): no op sets it. The
Document keeps ``active_page_id`` only as the default page (a new viewer's
first page, the page an agent reads when it names none).
"""

from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

from apeSketch.claims import ClaimStore
from apeSketch.document import Document
from apeSketch.errors import BatchError, DocumentError, RevertError, StaleError
from apeSketch.export import pages_to_pdf
from apeSketch.ops import op_from_dict
from apeSketch.schema import DOCUMENT_SCHEMA, all_schemas, load_schema
from apeSketch.session import SketchSession
from livehost import LiveHost

HUMAN = "nico"
A = "agent:a#1"
HAS_PDF = importlib.util.find_spec("reportlab") is not None


def _text(text_id: str, page_id: str = "p0", **more: Any) -> dict[str, Any]:
    return {
        "op": "add_text",
        "text_id": text_id,
        "content": text_id,
        "x": 10,
        "y": 10,
        "width": 120,
        "height": 30,
        "page_id": page_id,
        **more,
    }


def _three_pages() -> Document:
    """p0 with a text, "Loads" (p1) with a text, and an empty "Notes" (p2)."""
    doc = Document()
    doc.apply_batch(
        [
            _text("t0"),
            {"op": "add_page", "page_id": "p1", "name": "Loads"},
            _text("t1", "p1"),
            {"op": "add_page", "page_id": "p2", "name": "Notes"},
        ],
        author=HUMAN,
    )
    return doc


def _state(doc: Document) -> str:
    return json.dumps(doc.to_dict(history=False), sort_keys=True)


# ---------------------------------------------------------------- the ops


def test_a_new_board_has_page_p0_and_no_page_order() -> None:
    doc = Document()
    assert doc.page_ids() == ("p0",) and doc.active_page_id == "p0"
    saved = doc.to_dict()
    assert "page_order" not in saved and "name" not in saved["pages"]["p0"]


def test_add_page_at_the_end_or_at_a_position() -> None:
    doc = Document()
    doc.apply_dict({"op": "add_page", "page_id": "p1", "name": "Loads"})
    doc.apply_dict({"op": "add_page", "page_id": "p2", "name": " Notes ", "position": 0})
    doc.apply_dict({"op": "add_page", "page_id": "p3", "position": 99})
    assert doc.page_ids() == ("p2", "p0", "p1", "p3")
    assert doc.page("p2").name == "Notes" and doc.page("p3").name == ""
    assert doc.page_index() == (
        {"page_id": "p2", "name": "Notes", "objects": 0},
        {"page_id": "p0", "name": "", "objects": 0},
        {"page_id": "p1", "name": "Loads", "objects": 0},
        {"page_id": "p3", "name": "", "objects": 0},
    )
    # Adding a page moves nobody: the default page stays.
    assert doc.active_page_id == "p0"


def test_a_new_page_takes_the_size_and_background_of_the_default_page() -> None:
    doc = Document(page_width=900, page_height=600)
    doc.apply_dict({"op": "set_background", "color": "#1f2a24"})
    doc.apply_dict({"op": "add_page", "page_id": "p1"})
    page = doc.page("p1")
    assert (page.width, page.height, page.background) == (900, 600, "#1f2a24")


@pytest.mark.parametrize(
    ("op", "message"),
    [
        ({"op": "add_page", "page_id": "p0"}, "already exists"),
        ({"op": "add_page"}, "needs page_id"),
        ({"op": "add_page", "page_id": "a/b"}, "without '/'"),
        ({"op": "add_page", "page_id": "x" * 65}, "at most 64"),
        ({"op": "add_page", "page_id": "p1", "name": "two\nlines"}, "one line"),
        ({"op": "add_page", "page_id": "p1", "name": "n" * 81}, "at most 80"),
        ({"op": "add_page", "page_id": "p1", "position": -1}, "non-negative"),
        ({"op": "add_page", "page_id": "p1", "position": True}, "non-negative"),
        ({"op": "rename_page", "page_id": "p9", "name": "x"}, "unknown page 'p9'"),
        ({"op": "rename_page", "page_id": "p0"}, "name must be a string"),
        ({"op": "move_page", "page_id": "p9", "position": 0}, "unknown page 'p9'"),
        ({"op": "delete_page", "page_id": "p9"}, "unknown page 'p9'"),
        ({"op": "delete_page", "page_id": "p0"}, "at least one page"),
        ({"op": "delete_page", "page_id": "p0", "force": "yes"}, "force must be a boolean"),
    ],
)
def test_page_ops_refuse_what_they_cannot_do(op: dict[str, Any], message: str) -> None:
    doc = Document()
    before = _state(doc)
    with pytest.raises(DocumentError, match=message):
        doc.apply_dict(op)
    assert _state(doc) == before and doc.revision == 0


def test_rename_and_move_a_page() -> None:
    doc = _three_pages()
    doc.apply_dict({"op": "rename_page", "page_id": "p1", "name": "Dead loads"})
    doc.apply_dict({"op": "move_page", "page_id": "p2", "position": 0})
    assert doc.page_ids() == ("p2", "p0", "p1")
    doc.apply_dict({"op": "move_page", "page_id": "p2", "position": 50})
    assert doc.page_ids() == ("p0", "p1", "p2")
    doc.apply_dict({"op": "rename_page", "page_id": "p1", "name": ""})
    assert doc.page("p1").name == "" and "name" not in doc.to_dict()["pages"]["p1"]


def test_delete_page_refuses_a_page_that_holds_objects_unless_forced() -> None:
    doc = _three_pages()
    with pytest.raises(DocumentError, match="holds 1 object"):
        doc.apply_dict({"op": "delete_page", "page_id": "p1"})
    doc.apply_dict({"op": "delete_page", "page_id": "p2"})
    doc.apply_dict({"op": "delete_page", "page_id": "p1", "force": True})
    assert doc.page_ids() == ("p0",)
    with pytest.raises(DocumentError, match="unknown page 'p1'"):
        doc.page("p1")


def test_a_locked_object_refuses_a_forced_delete() -> None:
    doc = _three_pages()
    doc.apply_dict({"op": "set_lock", "ids": ["t1"], "locked": True, "page_id": "p1"})
    with pytest.raises(DocumentError, match="locked"):
        doc.apply_dict({"op": "delete_page", "page_id": "p1", "force": True})
    assert "p1" in doc.page_ids()


def test_an_agent_deleting_a_page_needs_allow_foreign_for_what_it_did_not_make() -> None:
    doc = _three_pages()
    doc.apply_batch([_text("", "p1")], author=A)
    with pytest.raises(BatchError) as err:
        doc.apply_batch([{"op": "delete_page", "page_id": "p1", "force": True}], author=A)
    assert err.value.foreign == ("t1",)
    doc.apply_batch(
        [{"op": "delete_page", "page_id": "p1", "force": True}], author=A, allow_foreign=["t1"]
    )
    assert "p1" not in doc.page_ids()


def test_deleting_the_default_page_makes_the_page_in_its_place_the_default() -> None:
    doc = _three_pages()
    doc.apply_dict({"op": "delete_page", "page_id": "p0", "force": True})
    assert doc.active_page_id == "p1" and doc.page().page_id == "p1"
    doc.apply_dict({"op": "delete_page", "page_id": "p2"})
    doc.apply_dict({"op": "add_page", "page_id": "p3"})
    doc.apply_dict({"op": "move_page", "page_id": "p3", "position": 0})
    doc.apply_dict({"op": "delete_page", "page_id": "p1", "force": True})
    assert doc.active_page_id == "p3"


def test_page_ops_in_one_batch_see_each_other() -> None:
    doc = Document()
    result = doc.apply_batch(
        [
            {"op": "add_page", "page_id": "p1"},
            _text("", "p1"),
            {"op": "rename_page", "page_id": "p1", "name": "One"},
            {"op": "move_page", "page_id": "p1", "position": 0},
            {"op": "add_page", "page_id": "p2"},
            {"op": "delete_page", "page_id": "p2"},
            {"op": "add_page", "page_id": "p2", "name": "Again"},
        ],
        author=A,
    )
    assert doc.page_ids() == ("p1", "p0", "p2")
    assert doc.page("p1").get(result.ids[1]) is not None and doc.page("p2").name == "Again"


def test_a_failed_batch_leaves_the_pages_as_they_were() -> None:
    doc = _three_pages()
    before = _state(doc)
    with pytest.raises(BatchError) as err:
        doc.apply_batch(
            [
                {"op": "add_page", "page_id": "p3"},
                {"op": "move_page", "page_id": "p0", "position": 9},
                {"op": "delete_page", "page_id": "p2"},
                {"op": "rename_page", "page_id": "p1", "name": "x"},
                {"op": "set_text_content", "text_id": "nope", "content": "x"},
            ]
        )
    assert err.value.index == 4
    assert _state(doc) == before and doc.page_ids() == ("p0", "p1", "p2")


def test_an_op_on_a_page_deleted_earlier_in_the_batch_is_refused() -> None:
    doc = _three_pages()
    with pytest.raises(BatchError, match="unknown page 'p2'") as err:
        doc.apply_batch([{"op": "delete_page", "page_id": "p2"}, _text("x", "p2")])
    assert err.value.index == 1 and "p2" in doc.page_ids()


# ---------------------------------------------------------------- unknown pages are refused


def test_an_op_on_an_unknown_page_is_refused_not_made() -> None:
    doc = Document()
    with pytest.raises(DocumentError, match="unknown page 'p7'"):
        doc.apply_dict(_text("t", "p7"))
    with pytest.raises(BatchError, match="unknown page 'p7'") as err:
        doc.apply_batch([_text("t"), _text("u", "p7")])
    assert err.value.index == 1
    assert doc.page_ids() == ("p0",) and doc.revision == 0


def test_an_unknown_page_is_refused_over_http_and_websocket(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root") as host:
        status, body = host.post("/api/op", _text("t", "p7"))
        assert status == 400 and "unknown page 'p7'" in body["error"]
        status, body = host.post(
            "/api/ops",
            {"base_revision": 0, "idempotency_key": "k", "ops": [_text("t"), _text("u", "p7")]},
        )
        assert status == 400 and body["index"] == 1 and "unknown page" in body["error"]
        with host.ws() as client:
            client.send({"type": "op", "op": _text("w", "p7")})
            message = client.recv()
            assert message["type"] == "error" and "unknown page 'p7'" in message["message"]
        assert host.session.document.page_ids() == ("p0",)
        assert host.session.document.revision == 0


def test_a_claim_on_an_unknown_page_is_refused_and_ends_with_its_page() -> None:
    session = SketchSession(_three_pages())
    with pytest.raises(DocumentError, match="unknown page"):
        session.claim(A, page_id="p9", region={"x": 0, "y": 0, "width": 9, "height": 9})
    session.claim(A, page_id="p2", region={"x": 0, "y": 0, "width": 9, "height": 9})
    heard: list[dict[str, Any]] = []
    session.subscribe(heard.append)
    session.apply_dict({"op": "delete_page", "page_id": "p2"})
    assert session.claims() == []
    assert heard[-1] == {"type": "claims", "claims": []}


def test_keep_pages_ends_claims_on_other_pages() -> None:
    store = ClaimStore()
    store.add(A, page_id="p1", region={"x": 0, "y": 0, "width": 1, "height": 1})
    assert store.keep_pages(("p0", "p1")) is False
    assert store.keep_pages(("p0",)) is True and store.live() == []


# ---------------------------------------------------------------- the journal and staleness


def test_a_page_op_changes_its_page_as_a_whole() -> None:
    doc = _three_pages()
    base = doc.revision
    doc.apply_dict({"op": "rename_page", "page_id": "p1", "name": "Renamed"})
    changes = doc.changes_since(base)
    assert changes.pages() == ("p1",) and changes.touched() == {}
    # A batch on that page read before is stale; one on another page rebases.
    with pytest.raises(StaleError) as err:
        doc.apply_batch([_text("n", "p1")], base_revision=base)
    assert err.value.pages == ("p1",)
    assert doc.apply_batch([_text("n", "p2")], base_revision=base).rebased


def test_deleting_a_page_journals_what_went_with_it() -> None:
    doc = _three_pages()
    doc.apply_dict({"op": "delete_page", "page_id": "p1", "force": True})
    last = doc.changes_since(doc.revision - 1).revisions[-1]
    assert last.touched == {"p1": ("t1",)} and last.pages == ("p1",)


# ---------------------------------------------------------------- rollback


def test_a_deleted_page_comes_back_with_its_objects_name_and_place() -> None:
    doc = _three_pages()
    doc.apply_batch(
        [
            {"op": "add_frame", "frame_id": "f1", "x": 0, "y": 0, "width": 400, "height": 200,
             "children": ["t1"], "page_id": "p1"},
            {"op": "set_background", "color": "#202020", "page_id": "p1"},
        ]
    )
    before = _state(doc)
    rev = doc.apply_batch([{"op": "delete_page", "page_id": "p1", "force": True}]).rev
    assert doc.page_ids() == ("p0", "p2")
    records = doc.revision_records(rev)
    assert records is not None
    assert set(records.objects["p1"]) == {"t1", "f1"}
    assert records.pages["p1"].before is not None and records.pages["p1"].after is None
    undone = doc.revert_batch(rev, author=HUMAN)
    assert _state(doc).replace(f'"revision": {undone.rev}', "") == before.replace(
        f'"revision": {rev - 1}', ""
    )
    assert doc.page_ids() == ("p0", "p1", "p2") and doc.page("p1").name == "Loads"
    # And forth again: the rollback rolls back too.
    doc.revert_batch(undone.rev, author=HUMAN)
    assert doc.page_ids() == ("p0", "p2")


def test_a_deleted_page_whose_neighbour_is_gone_comes_back_at_its_old_index() -> None:
    doc = _three_pages()
    rev = doc.apply_batch([{"op": "delete_page", "page_id": "p1", "force": True}]).rev
    doc.apply_dict({"op": "add_page", "page_id": "p3", "position": 0})
    doc.apply_dict({"op": "delete_page", "page_id": "p0", "force": True})
    doc.revert_batch(rev, author=HUMAN)  # it followed p0, gone: back at index 1
    assert doc.page_ids() == ("p3", "p1", "p2")


def test_rolling_back_add_page_takes_the_page_and_what_the_batch_put_on_it() -> None:
    doc = Document()
    rev = doc.apply_batch(
        [{"op": "add_page", "page_id": "p1"}, _text("", "p1")], author=A
    ).rev
    doc.revert_batch(rev, author=A)
    assert doc.page_ids() == ("p0",)


def test_add_page_does_not_roll_back_over_what_others_put_on_the_page_since() -> None:
    doc = Document()
    rev = doc.apply_batch([{"op": "add_page", "page_id": "p1"}], author=A).rev
    doc.apply_dict(_text("later", "p1", author=HUMAN))
    with pytest.raises(RevertError) as err:
        doc.revert_batch(rev, author=A)
    assert err.value.reason == "conflict" and err.value.changed == ("later",)
    assert "p1" in doc.page_ids()


def test_rename_and_move_roll_back_and_a_later_rename_is_a_conflict() -> None:
    doc = _three_pages()
    rev = doc.apply_batch(
        [
            {"op": "rename_page", "page_id": "p2", "name": "Sketch"},
            {"op": "move_page", "page_id": "p2", "position": 0},
        ]
    ).rev
    doc.revert_batch(rev, author=HUMAN)
    assert doc.page_ids() == ("p0", "p1", "p2") and doc.page("p2").name == "Notes"
    doc.apply_dict({"op": "rename_page", "page_id": "p2", "name": "A"})
    rev = doc.revision
    doc.apply_dict({"op": "rename_page", "page_id": "p2", "name": "B"})
    with pytest.raises(RevertError) as err:
        doc.revert_batch(rev, author=HUMAN)
    assert err.value.reason == "conflict" and err.value.pages == ("p2",)
    assert "page p2" in str(err.value)


def test_a_restored_page_id_taken_again_is_a_conflict() -> None:
    doc = _three_pages()
    rev = doc.apply_batch([{"op": "delete_page", "page_id": "p2"}]).rev
    doc.apply_dict({"op": "add_page", "page_id": "p2"})
    with pytest.raises(RevertError) as err:
        doc.revert_batch(rev, author=HUMAN)
    assert err.value.pages == ("p2",)


def test_page_rollback_survives_a_save(tmp_path: Path) -> None:
    doc = _three_pages()
    rev = doc.apply_batch([{"op": "delete_page", "page_id": "p1", "force": True}]).rev
    path = tmp_path / "board.ape"
    doc.save(path)
    saved = json.loads(path.read_text(encoding="utf-8"))
    entry = next(item for item in saved["records"] if item["rev"] == rev)
    assert entry["page_records"]["p1"]["before"]["name"] == "Loads"
    loaded = Document.load(path)
    loaded.revert_batch(rev, author=HUMAN)
    assert loaded.page_ids() == ("p0", "p1", "p2")
    assert loaded.page("p1").get("t1") is not None


def test_a_page_rollback_reaches_the_boards_as_one_rollback_message() -> None:
    session = SketchSession(_three_pages())
    rev = session.apply_batch([{"op": "delete_page", "page_id": "p1", "force": True}])["rev"]
    heard: list[dict[str, Any]] = []
    session.subscribe(heard.append)
    session.revert(rev, author=HUMAN)
    (message,) = heard
    assert message["type"] == "rollback"
    # Every page's header in the new order, then what is on the page that came back.
    assert [h["page_id"] for h in message["structure"]] == ["p0", "p1", "p2"]
    assert message["structure"][1]["name"] == "Loads"
    (patch,) = message["pages"]
    assert patch["page_id"] == "p1" and set(patch["set"]) == {"t1"}
    assert patch["z_order"] == ["t1"]


def test_a_rollback_that_takes_a_page_away_sends_no_patch_for_it() -> None:
    session = SketchSession(_three_pages())
    rev = session.apply_batch(
        [{"op": "add_page", "page_id": "p3"}, _text("t3", "p3")], author=HUMAN
    )["rev"]
    heard: list[dict[str, Any]] = []
    session.subscribe(heard.append)
    session.revert(rev, author=HUMAN)
    (message,) = heard
    assert [h["page_id"] for h in message["structure"]] == ["p0", "p1", "p2"]
    assert all(patch["page_id"] != "p3" for patch in message["pages"])


def test_restoring_a_page_leaves_the_pages_alone() -> None:
    doc = _three_pages()
    mark = doc.revision
    doc.apply_batch(
        [{"op": "rename_page", "page_id": "p1", "name": "Renamed"}, _text("t1b", "p1")]
    )
    doc.restore_batch(mark, page_id="p1", author=HUMAN)
    assert doc.page("p1").get("t1b") is None and doc.page("p1").name == "Renamed"
    with pytest.raises(DocumentError, match="unknown page"):
        doc.restore_batch(mark, page_id="p9", author=HUMAN)


# ---------------------------------------------------------------- files


def test_page_order_and_names_survive_a_save(tmp_path: Path) -> None:
    doc = _three_pages()
    doc.apply_dict({"op": "move_page", "page_id": "p2", "position": 0})
    path = tmp_path / "board.ape"
    doc.save(path)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["page_order"] == ["p2", "p0", "p1"]
    assert saved["pages"]["p1"]["name"] == "Loads"
    loaded = Document.load(path)
    assert loaded.page_ids() == ("p2", "p0", "p1") and loaded.page("p2").name == "Notes"
    loaded.save(tmp_path / "again.ape")
    assert (tmp_path / "again.ape").read_bytes() == path.read_bytes()


def test_a_one_page_board_saves_as_it_did_before_pages(tmp_path: Path) -> None:
    doc = Document()
    doc.apply_dict(_text("t"))
    saved = doc.to_dict()
    assert "page_order" not in saved and set(saved["pages"]["p0"]) >= {"page_id", "z_order"}
    assert "name" not in saved["pages"]["p0"]


def test_an_old_file_with_pages_and_no_page_order_loads() -> None:
    doc = _three_pages()
    data = doc.to_dict()
    del data["page_order"]
    loaded = Document.from_dict(copy.deepcopy(data))
    assert set(loaded.page_ids()) == {"p0", "p1", "p2"}
    # Ops on those pages work: a page in the file exists.
    loaded.apply_dict(_text("more", "p1"))


def test_page_order_is_read_leniently() -> None:
    data = _three_pages().to_dict()
    data["page_order"] = ["p2", "ghost", "p2", 7]
    assert Document.from_dict(copy.deepcopy(data)).page_ids()[0] == "p2"
    data["page_order"] = "not a list"
    assert len(Document.from_dict(copy.deepcopy(data)).page_ids()) == 3


def test_an_old_op_log_drawing_on_pages_it_never_added_still_loads() -> None:
    data = {
        "schema": "apeSketch.document.v0",
        "ops": [_text("a"), _text("b", "p1"), {"op": "clear_page", "page_id": "p2"}],
    }
    doc = Document.from_dict(data)
    assert doc.page_ids() == ("p0", "p1", "p2")
    assert doc.page("p1").get("b") is not None


def test_saved_pages_and_page_records_validate_against_the_schema() -> None:
    jsonschema = pytest.importorskip("jsonschema")
    referencing = pytest.importorskip("referencing")
    registry: Any = referencing.Registry().with_resources(
        (uri, referencing.Resource.from_contents(schema)) for uri, schema in all_schemas().items()
    )
    schema = load_schema(DOCUMENT_SCHEMA)
    validator = jsonschema.validators.validator_for(schema)(schema, registry=registry)
    doc = _three_pages()
    doc.apply_batch(
        [
            {"op": "rename_page", "page_id": "p2", "name": "Sketch"},
            {"op": "move_page", "page_id": "p2", "position": 0},
            {"op": "delete_page", "page_id": "p1", "force": True},
        ]
    )
    data = doc.to_dict()
    assert [e.message for e in validator.iter_errors(data)] == []
    assert any("page_records" in entry for entry in data["records"])


# ---------------------------------------------------------------- export


@pytest.mark.skipif(not HAS_PDF, reason="the [render] extra (reportlab) is not installed")
def test_a_pdf_of_every_page_has_a_pdf_page_each(tmp_path: Path) -> None:
    doc = _three_pages()
    _, pages = doc.pages_snapshot()
    pdf = pages_to_pdf(pages)
    assert pdf.startswith(b"%PDF") and pdf.count(b"/MediaBox") == 3
    with LiveHost(tmp_path / "root", document=_three_pages(), ws=False) as host:
        status, _, body = host.raw("GET", "/api/export/pdf?pages=all")
        assert status == 200 and body.count(b"/MediaBox") == 3
        status, _, body = host.raw("GET", "/api/export/pdf?page=p1")
        assert status == 200 and body.count(b"/MediaBox") == 1
        assert host.raw("GET", "/api/export/svg?pages=all")[0] == 400
        assert host.raw("GET", "/api/export/svg?page=p9")[0] == 400


def test_an_svg_export_of_another_page_draws_that_page(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=_three_pages(), ws=False) as host:
        status, _, body = host.raw("GET", "/api/export/svg?page=p1")
        assert status == 200 and b">t1<" in body and b">t0<" not in body


def test_op_round_trips_keep_their_fields() -> None:
    for wire in (
        {"op": "add_page", "page_id": "p1", "name": "A", "position": 2},
        {"op": "rename_page", "page_id": "p1", "name": "B"},
        {"op": "move_page", "page_id": "p1", "position": 0},
        {"op": "delete_page", "page_id": "p1", "force": True},
    ):
        assert op_from_dict(dict(wire)).to_dict() == wire


def test_cursors_on_a_deleted_page_end_with_it() -> None:
    session = SketchSession(_three_pages())
    session.set_presence(A, page_id="p2", x=1, y=2)
    session.set_presence("agent:b#1", page_id="p0", x=1, y=2)
    with pytest.raises(DocumentError, match="unknown page"):
        session.set_presence(A, page_id="p9", x=1, y=2)
    heard: list[dict[str, Any]] = []
    session.subscribe(heard.append)
    session.apply_dict({"op": "delete_page", "page_id": "p2"})
    assert [c["actor"] for c in session.presence_cursors()] == ["agent:b#1"]
    assert any(m["type"] == "presence" for m in heard)


def test_question_ops_on_an_unknown_page_are_refused() -> None:
    doc = Document()
    question = {"op": "add_question", "question_id": "q", "content": "Why?", "x": 0, "y": 0,
                "width": 300, "page_id": "p7"}
    with pytest.raises(DocumentError, match="unknown page 'p7'"):
        doc.apply_dict(question)
    suggestion = {"op": "add_view_suggestion", "suggestion_id": "v", "x": 0, "y": 0,
                  "width": 10, "height": 10, "page_id": "p7"}
    with pytest.raises(DocumentError, match="unknown page 'p7'"):
        doc.apply_dict(suggestion)
