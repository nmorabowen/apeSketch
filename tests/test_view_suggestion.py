"""View suggestions (spec item 19): "look here" regions, never a camera move.

The Document holds each suggestion as an object (page, region, label, author,
created time, dismissed); the board draws a chip and moves its own view on a
click. These tests cover the host side and, under node, the board's mirror.
"""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from apeSketch.document import Document
from apeSketch.errors import DocumentError
from apeSketch.export import page_bounds, page_to_pdf, page_to_svg
from apeSketch.geometry import bbox
from apeSketch.kinds.viewsuggestion import ViewSuggestionObject
from apeSketch.ops import AddViewSuggestion, op_from_dict
from apeSketch.schema import DOCUMENT_SCHEMA, OPS_SCHEMA, load_schema
from revkit import HUMAN, A, board
from test_schema import _validator  # pyright: ignore[reportPrivateUsage]

NODE = shutil.which("node")
STATIC = Path(__file__).parent.parent / "src" / "apeSketch" / "host" / "static"

ADD = {
    "op": "add_view_suggestion",
    "suggestion_id": "v1",
    "x": 100,
    "y": 50,
    "width": 400,
    "height": 300,
    "label": "check the joint",
}
CAMERA_WORDS = {"view", "camera", "viewport", "zoom", "pan", "scroll", "scale", "center"}


def _keys(value: Any) -> set[str]:
    out: set[str] = set()
    if isinstance(value, dict):
        for k, v in value.items():  # pyright: ignore[reportUnknownVariableType]
            out.add(str(k))  # pyright: ignore[reportUnknownArgumentType]
            out |= _keys(v)
    elif isinstance(value, (list, tuple)):
        for v in value:  # pyright: ignore[reportUnknownVariableType]
            out |= _keys(v)
    return out


def test_add_and_dismiss_round_trip() -> None:
    doc = Document()
    made = doc.apply_batch([ADD], author=A, note="look")
    sug = doc.page().view_suggestions["v1"]
    assert (sug.x, sug.y, sug.width, sug.height) == (100, 50, 400, 300)
    assert sug.label == "check the joint" and sug.author == A and not sug.dismissed
    assert sug.created > 0  # stamped by the host when the op is read
    assert made.ops[0].to_dict()["created"] == sug.created  # the broadcast carries it
    doc.apply_batch([{"op": "dismiss_view_suggestion", "suggestion_id": "v1"}], author=HUMAN)
    assert doc.page().view_suggestions["v1"].dismissed
    doc.apply_batch(
        [{"op": "dismiss_view_suggestion", "suggestion_id": "v1", "dismissed": False}],
        author=HUMAN,
    )
    assert not doc.page().view_suggestions["v1"].dismissed
    doc.apply_batch([{"op": "erase", "ids": ["v1"]}], author=HUMAN)
    assert "v1" not in doc.page().view_suggestions


def test_the_agent_summary_and_search() -> None:
    doc = board()
    snap = doc.page().view_suggestions["vs1"]
    assert snap.label == "look here"
    assert bbox(snap).to_dict() == {"x": 10, "y": 500, "width": 300, "height": 200}


def test_dismiss_of_an_unknown_suggestion_and_bad_input_are_refused() -> None:
    doc = Document()
    with pytest.raises(DocumentError):
        doc.apply_batch([{"op": "dismiss_view_suggestion", "suggestion_id": "nope"}], author=A)
    for bad in (
        {**ADD, "width": 0},
        {**ADD, "label": "x" * 201},
        {**ADD, "x": float("nan")},
        {k: v for k, v in ADD.items() if k != "height"},
    ):
        with pytest.raises(DocumentError):
            op_from_dict(bad)


def test_a_locked_suggestion_cannot_be_dismissed() -> None:
    doc = Document()
    doc.apply_batch([ADD, {"op": "set_lock", "ids": ["v1"], "locked": True}], author=HUMAN)
    with pytest.raises(DocumentError):
        doc.apply_batch([{"op": "dismiss_view_suggestion", "suggestion_id": "v1"}], author=A)


def test_save_and_load_keep_the_suggestion(tmp_path: Path) -> None:
    doc = board()
    doc.apply_batch([{"op": "dismiss_view_suggestion", "suggestion_id": "vs1"}], author=HUMAN)
    path = tmp_path / "doc.json"
    doc.save(path)
    loaded = Document.load(path)
    sug = loaded.page().view_suggestions["vs1"]
    assert sug.dismissed and sug.label == "look here" and sug.created == 1.0
    assert loaded.page().to_dict() == doc.page().to_dict()


def test_a_board_without_one_saves_no_map() -> None:
    assert "view_suggestions" not in Document().to_dict()["pages"]["p0"]


def test_the_document_and_the_ops_validate_against_the_schemas() -> None:
    doc_validator = _validator(DOCUMENT_SCHEMA)
    ops_validator = _validator(OPS_SCHEMA)
    doc_validator.validate(json.loads(json.dumps(board().to_dict())))
    defs = load_schema(OPS_SCHEMA)["$defs"]
    for name in ("add_view_suggestion", "dismiss_view_suggestion"):
        assert defs[name]["examples"]
        for example in defs[name]["examples"]:
            ops_validator.validate(example)
            op_from_dict(example)
    for bad in ({**ADD, "width": 0}, {**ADD, "camera": {"x": 0}}, {**ADD, "label": "x" * 201}):
        assert not ops_validator.is_valid(bad)


def test_a_suggestion_never_enters_an_export() -> None:
    doc = board()
    page = doc.page()
    svg = page_to_svg(page)
    assert "vs1" not in svg and "look here" not in svg
    assert b"look here" not in page_to_pdf(page)
    # Nor does it stretch fit="content": a suggestion far from everything changes no bound.
    before = page_bounds(page)
    far = board()
    far.apply_batch(
        [{**ADD, "suggestion_id": "far", "x": 9000, "y": 9000, "width": 500, "height": 500}],
        author=A,
    )
    assert page_bounds(far.page()) == before
    assert page_to_svg(far.page(), fit="content") == page_to_svg(page, fit="content")


def test_no_op_changes_a_camera_and_the_document_stores_none() -> None:
    doc = Document()
    result = doc.apply_batch(
        [ADD, {"op": "dismiss_view_suggestion", "suggestion_id": "v1"}], author=A
    )
    wire = [op.to_dict() for op in result.ops]
    assert not (_keys(wire) & CAMERA_WORDS)
    assert not (_keys(doc.to_dict()) & CAMERA_WORDS)
    assert not (_keys(doc.snapshot().pages["p0"].to_dict()) & CAMERA_WORDS)
    assert not (_keys(AddViewSuggestion.from_payload(ADD, "p0").to_dict()) & CAMERA_WORDS)
    # The op schemas name no camera field either.
    ops = load_schema(OPS_SCHEMA)["$defs"]
    for name in ("add_view_suggestion", "dismiss_view_suggestion"):
        assert not (set(ops[name]["properties"]) & CAMERA_WORDS)


def test_it_reads_like_any_object_to_history_and_rollback() -> None:
    doc = Document()
    made = doc.apply_batch([ADD], author=A).rev
    dismissed = doc.apply_batch(
        [{"op": "dismiss_view_suggestion", "suggestion_id": "v1"}], author=HUMAN
    ).rev
    doc.revert_batch(dismissed, author=HUMAN)
    assert not doc.page().view_suggestions["v1"].dismissed
    doc.revert_batch(made, author=HUMAN)
    assert "v1" not in doc.page().view_suggestions


def test_the_object_round_trips_and_clips_a_long_saved_label() -> None:
    obj = ViewSuggestionObject(suggestion_id="s", x=1, y=2, width=3, height=4, label="a")
    assert ViewSuggestionObject.from_dict(obj.to_dict()) == obj
    with pytest.raises(ValueError):
        ViewSuggestionObject.from_dict({**obj.to_dict(), "width": -1})
    data = {**obj.to_dict(), "label": "z" * 500}
    assert len(ViewSuggestionObject.from_dict(data).label) == 200


# ---------------------------------------------------------------- the board, under node


@pytest.fixture(scope="module")
def web() -> dict[str, Any]:
    if NODE is None:
        pytest.skip("node is not installed")
    done = subprocess.run(
        [NODE, str(Path(__file__).parent / "js" / "viewsuggestion_board.mjs"), str(STATIC)],
        capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout)
    return result


def test_board_dismiss_and_undo_mirror_the_host(web: dict[str, Any]) -> None:
    case = web["round_trip"]
    assert case["added"]["label"] == "check the joint" and case["added"]["dismissed"] is False
    assert (case["dismissed"], case["undismissed"], case["redismissed"]) == (True, False, True)
    assert case["gone"] is True and case["back"]["dismissed"] is False
    assert case["restored"]["dismissed"] is True  # undoing an erase brings it back dismissed
    assert case["z_order"] == ["v1"]
    assert web["live"] == []  # the list shows only what is not dismissed


def test_every_op_the_board_sends_replays_on_the_host(web: dict[str, Any]) -> None:
    doc = Document()
    doc.apply_batch([ADD], author=A)
    for op in web["sent"]:
        if op["op"] == "add_view_suggestion":
            doc.apply_batch([{"op": "erase", "ids": ["v1"]}], author=HUMAN)
            doc.apply_batch([copy.deepcopy(op)], author=op["author"])
        elif op["op"] == "erase":
            doc.apply_batch([copy.deepcopy(op)], author=HUMAN)
            doc.apply_batch([ADD], author=A)
        else:
            doc.apply_batch([copy.deepcopy(op)], author=HUMAN)


def test_the_camera_frames_the_region_centred_and_clamped(web: dict[str, Any]) -> None:
    cam = web["camera"]
    assert cam["centre"] == pytest.approx({"x": 500, "y": 400})
    assert cam["view"]["scale"] == pytest.approx(min(904 / 400, 704 / 300))
    assert cam["clamped_scale"] == 4


def test_the_board_wires_the_list_without_moving_the_camera_itself() -> None:
    board_js = (STATIC / "board.js").read_text(encoding="utf-8")
    assert 'from "./viewsuggestions.js"' in board_js
    mod = (STATIC / "viewsuggestions.js").read_text(encoding="utf-8")
    kind = (STATIC / "kinds" / "view_suggestion.js").read_text(encoding="utf-8")
    assert "view.x" not in kind and "view." not in kind  # the kind module never touches the camera
    # The camera is written in goTo's animation step only (a click's handler).
    assert mod.count("view.x = ") == 1
