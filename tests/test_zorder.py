"""Object envelope and the single z-order per page (spec 0.1)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from apeSketch.document import Document
from apeSketch.errors import DocumentError
from apeSketch.export import page_to_svg
from apeSketch.ops import SCHEMA_ID
from apeSketch.types import ImageObject, Page, Stroke, TextObject

ENVELOPE = ("id", "kind", "author", "layer", "locked", "z", "group_id")


def _stroke(sid: str, y: float = 10.0) -> dict[str, Any]:
    return {"op": "add_stroke", "stroke_id": sid, "points": [[0, y, 0, 0.5], [50, y, 1, 0.5]]}


def _image(iid: str) -> dict[str, Any]:
    return {
        "op": "add_image",
        "image_id": iid,
        "asset_id": "a-1",
        "x": 0,
        "y": 0,
        "width": 40,
        "height": 30,
    }


def _text(tid: str) -> dict[str, Any]:
    return {"op": "add_text", "text_id": tid, "content": tid, "width": 80, "height": 30}


def _mixed() -> Document:
    doc = Document()
    for op in (_stroke("s1"), _text("t1"), _image("i1"), _stroke("s2"), _text("t2")):
        doc.apply_dict(op)
    return doc


def test_adds_go_on_top_of_one_stack_across_kinds() -> None:
    page = _mixed().page()
    assert page.z_order == ["s1", "t1", "i1", "s2", "t2"]
    assert [obj.z for obj in page.objects()] == [0, 1, 2, 3, 4]
    assert [obj.kind for obj in page.objects()] == ["stroke", "text", "image", "stroke", "text"]
    assert page.stroke_order == ["s1", "s2"]
    assert page.image_order == ["i1"]
    assert page.text_order == ["t1", "t2"]


def test_begin_stroke_takes_the_top_too() -> None:
    doc = _mixed()
    doc.apply_dict({"op": "begin_stroke", "stroke_id": "live"})
    page = doc.page()
    assert page.z_order[-1] == "live"
    assert page.strokes["live"].z == 5


def test_z_continues_above_the_top_after_erase() -> None:
    doc = _mixed()
    doc.apply_dict({"op": "erase_text", "text_id": "t2"})
    doc.apply_dict({"op": "erase_stroke", "stroke_id": "s1"})
    doc.apply_dict(_image("i2"))
    page = doc.page()
    assert page.z_order == ["t1", "i1", "s2", "i2"]
    assert page.images["i2"].z == 4  # top (s2 at 3) + 1; gaps are fine


def test_every_object_carries_the_envelope() -> None:
    doc = _mixed()
    doc.apply_dict({"op": "set_text_lock", "text_id": "t1", "locked": True})
    page = doc.to_dict()["pages"]["p0"]
    for kind_map, kind, legacy in (
        ("strokes", "stroke", "stroke_id"),
        ("images", "image", "image_id"),
        ("texts", "text", "text_id"),
    ):
        for oid, obj in page[kind_map].items():
            assert all(field in obj for field in ENVELOPE), obj
            assert obj["id"] == obj[legacy] == oid
            assert obj["kind"] == kind
            assert obj["group_id"] is None
    assert page["texts"]["t1"]["locked"] is True
    assert page["strokes"]["s1"]["locked"] is False
    assert [
        page[m][oid]["z"]
        for oid in page["z_order"]
        for m in ("strokes", "images", "texts")
        if oid in page[m]
    ] == [0, 1, 2, 3, 4]


@pytest.mark.parametrize(
    "dup",
    [
        _stroke("t1"),
        {"op": "begin_stroke", "stroke_id": "i1"},
        _image("s2"),
        _text("s1"),
        _text("t2"),
        _image("i1"),
        _stroke("s1"),
    ],
    ids=lambda op: f"{op['op']}-{op.get('stroke_id') or op.get('image_id') or op.get('text_id')}",
)
def test_add_with_an_existing_id_of_any_kind_is_refused_not_overwritten(
    dup: dict[str, Any],
) -> None:
    doc = _mixed()
    before = doc.to_dict()
    with pytest.raises(DocumentError, match="already exists on page 'p0' as"):
        doc.apply_dict(dup)
    assert doc.to_dict() == before


def test_same_id_on_two_pages_is_allowed() -> None:
    doc = _mixed()
    doc.apply_dict({"op": "add_page", "page_id": "p1"})
    doc.apply_dict({**_text("s1"), "page_id": "p1"})
    assert doc.page("p1").z_order == ["s1"]


def test_transforms_keep_z() -> None:
    doc = _mixed()
    before = {obj.id: obj.z for obj in doc.page().objects()}
    doc.apply_dict(
        {"op": "transform_image", "image_id": "i1", "x": 5, "y": 6, "width": 7, "height": 8}
    )
    doc.apply_dict(
        {"op": "transform_text", "text_id": "t1", "x": 5, "y": 6, "width": 70, "height": 8}
    )
    doc.apply_dict({"op": "set_text_content", "text_id": "t1", "content": "new"})
    doc.apply_dict({"op": "set_text_style", "text_id": "t1", "bold": True})
    doc.apply_dict({"op": "replace_stroke_points", "stroke_id": "s1", "points": [[1, 1, 0, 0.5]]})
    doc.apply_dict({"op": "move_strokes", "stroke_ids": ["s2", "s1"], "dx": 3, "dy": -4})
    doc.apply_dict({"op": "set_stroke_style", "stroke_ids": ["s1"], "color": "#225588"})
    doc.apply_dict({"op": "set_image_lock", "image_id": "i1", "locked": True})
    doc.apply_dict({"op": "set_text_lock", "text_id": "t2", "locked": True})
    doc.apply_dict({"op": "end_stroke", "stroke_id": "s2"})
    page = doc.page()
    assert {obj.id: obj.z for obj in page.objects()} == before
    assert page.z_order == ["s1", "t1", "i1", "s2", "t2"]


def test_clear_page_empties_the_stack() -> None:
    doc = _mixed()
    doc.apply_dict({"op": "clear_page"})
    page = doc.page()
    assert page.z_order == [] and not page.strokes and not page.images and not page.texts
    doc.apply_dict(_text("t1"))
    assert page.texts["t1"].z == 0


def test_replace_with_no_points_removes_from_the_stack() -> None:
    doc = _mixed()
    doc.apply_dict({"op": "replace_stroke_points", "stroke_id": "s2", "points": []})
    assert doc.page().z_order == ["s1", "t1", "i1", "t2"]


def _locked_stroke_doc() -> Document:
    doc = _mixed()
    doc.apply_dict({"op": "begin_stroke", "stroke_id": "open"})
    data = json.loads(json.dumps(doc.to_dict()))
    for sid in ("s1", "open"):
        data["pages"]["p0"]["strokes"][sid]["locked"] = True
    return Document.from_dict(data)


@pytest.mark.parametrize(
    "op",
    [
        {"op": "replace_stroke_points", "stroke_id": "s1", "points": [[1, 1, 0, 0.5]]},
        {"op": "replace_stroke_points", "stroke_id": "s1", "points": []},
        {"op": "append_points", "stroke_id": "open", "points": [[1, 1, 0, 0.5]]},
        {"op": "move_strokes", "stroke_ids": ["s2", "s1"], "dx": 1, "dy": 1},
        {"op": "set_stroke_style", "stroke_ids": ["s2", "s1"], "width": 9},
    ],
)
def test_locked_stroke_refuses_edits(op: dict[str, Any]) -> None:
    doc = _locked_stroke_doc()
    before = doc.to_dict()
    with pytest.raises(DocumentError, match="is locked"):
        doc.apply_dict(op)
    assert doc.to_dict() == before


@pytest.mark.parametrize(
    "op",
    [
        {"op": "move_strokes", "stroke_ids": ["s1", "nope"], "dx": 1, "dy": 1},
        {"op": "set_stroke_style", "stroke_ids": ["s1", "nope"], "color": "#ff0000"},
    ],
)
def test_multi_stroke_ops_change_nothing_when_one_id_is_unknown(op: dict[str, Any]) -> None:
    doc = _mixed()
    before = doc.to_dict()
    with pytest.raises(DocumentError, match="unknown stroke 'nope'"):
        doc.apply_dict(op)
    assert doc.to_dict() == before


def test_locked_stroke_still_ends_but_refuses_an_erase_until_unlocked() -> None:
    # Spec item 10: a lock stops erases too, for every kind; set_lock lifts it.
    doc = _locked_stroke_doc()
    doc.apply_dict({"op": "end_stroke", "stroke_id": "open"})
    with pytest.raises(DocumentError, match="stroke 's1' is locked"):
        doc.apply_dict({"op": "erase_stroke", "stroke_id": "s1"})
    doc.apply_dict({"op": "set_lock", "ids": ["s1"], "locked": False})
    doc.apply_dict({"op": "erase_stroke", "stroke_id": "s1"})
    assert "s1" not in doc.page().z_order


def test_svg_draws_every_kind_interleaved_by_z() -> None:
    doc = _mixed()
    svg = page_to_svg(doc.page())
    ids: list[str] = []
    for match in re.finditer(r'data-(?:image|text|stroke)-id="([^"]+)"', svg):
        if match.group(1) not in ids:
            ids.append(match.group(1))
    assert ids == ["s1", "t1", "i1", "s2", "t2"]


def test_page_add_and_remove_directly() -> None:
    page = Page(page_id="px")
    page.add(Stroke(stroke_id="a"))
    page.add(ImageObject(image_id="b", asset_id="x", x=0, y=0, width=1, height=1))
    page.add(TextObject(text_id="c", content="", x=0, y=0, width=1, height=1))
    assert page.kind_of("b") == "image" and page.get("zz") is None
    with pytest.raises(DocumentError):
        page.add(TextObject(text_id="a", content="", x=0, y=0, width=1, height=1))
    removed = page.remove("b")
    assert removed.kind == "image" and page.z_order == ["a", "c"]
    with pytest.raises(DocumentError):
        page.remove("b")
    page.restack(["c", "a"])
    assert [obj.z for obj in page.objects()] == [0, 1] and page.z_order == ["c", "a"]
    with pytest.raises(DocumentError):
        page.restack(["c"])


def test_object_dicts_reject_a_mismatched_id_or_kind() -> None:
    good = Stroke(stroke_id="a").to_dict()
    with pytest.raises(ValueError, match="does not match"):
        Stroke.from_dict({**good, "id": "b"})
    with pytest.raises(ValueError, match="kind"):
        Stroke.from_dict({**good, "kind": "text"})
    with pytest.raises(ValueError, match="z must be an int"):
        Stroke.from_dict({**good, "z": 1.5})
    assert Stroke.from_dict({k: v for k, v in good.items() if k != "stroke_id"}).id == "a"


# ---- the real board (private copy; never part of the repo)


def _svg_ids(svg: str) -> list[str]:
    ids: list[str] = []
    for match in re.finditer(r'data-(?:image|text|stroke)-id="([^"]+)"', svg):
        if match.group(1) not in ids:
            ids.append(match.group(1))
    return ids


def test_real_board_round_trips_through_v1(real_board: Path, tmp_path: Path) -> None:
    raw: dict[str, Any] = json.loads(real_board.read_text(encoding="utf-8"))
    assert raw["schema"] == "apeSketch.document.v0"
    v0_page = raw["pages"]["p0"]
    v0_order = v0_page["image_order"] + v0_page["text_order"] + v0_page["stroke_order"]
    assert len(v0_order) == 126

    doc = Document.from_dict(raw)
    page = doc.page()
    assert len(page.objects()) == 126
    assert page.z_order == v0_order
    assert [obj.z for obj in page.objects()] == list(range(126))
    svg_v1 = page_to_svg(page)
    drawn = [oid for oid in v0_order if oid not in page.strokes or page.strokes[oid].points]
    assert _svg_ids(svg_v1) == drawn

    out = tmp_path / "real.apesketch.json"
    doc.save(out)
    saved: dict[str, Any] = json.loads(out.read_text(encoding="utf-8"))
    assert saved["schema"] == SCHEMA_ID
    assert saved["pages"]["p0"]["z_order"] == v0_order
    assert "stroke_order" not in saved["pages"]["p0"]
    again = Document.load(out)
    assert len(again.page().objects()) == 126
    assert again.page().z_order == v0_order
    assert again.revision == doc.revision == raw["revision"]
    assert again.to_dict() == saved
    assert page_to_svg(again.page()) == svg_v1


# ---- add_stroke "above": a split piece stays under what was over the original


def test_add_stroke_above_lands_directly_above_the_named_object() -> None:
    doc = _mixed()  # s1 t1 i1 s2 t2
    doc.apply_dict({**_stroke("piece"), "above": "s1"})
    page = doc.page()
    assert page.z_order == ["s1", "piece", "t1", "i1", "s2", "t2"]
    assert [obj.z for obj in page.objects()] == [0, 1, 2, 3, 4, 5]
    assert page.strokes["piece"].z == 1
    assert page.strokes["piece"].kind == "stroke"


def test_add_stroke_above_the_top_is_the_top_and_any_kind_can_be_the_ref() -> None:
    doc = _mixed()
    doc.apply_dict({**_stroke("p1"), "above": "t2"})
    doc.apply_dict({**_stroke("p2"), "above": "i1"})
    assert doc.page().z_order == ["s1", "t1", "i1", "p2", "s2", "t2", "p1"]


def test_add_stroke_without_above_still_goes_on_top() -> None:
    doc = _mixed()
    doc.apply_dict(_stroke("top"))
    assert doc.page().z_order[-1] == "top"


def test_add_stroke_above_an_unknown_id_is_refused_and_changes_nothing() -> None:
    doc = _mixed()
    before = doc.to_dict()
    with pytest.raises(DocumentError, match="unknown object 'nope'"):
        doc.apply_dict({**_stroke("piece"), "above": "nope"})
    assert doc.to_dict() == before
    assert doc.revision == 5


def test_add_stroke_above_an_id_on_another_page_is_refused() -> None:
    doc = _mixed()
    doc.apply_dict({"op": "add_page", "page_id": "p1"})
    doc.apply_dict({**_stroke("q"), "page_id": "p1"})
    with pytest.raises(DocumentError, match="unknown object 's1'"):
        doc.apply_dict({**_stroke("piece"), "page_id": "p1", "above": "s1"})
    assert doc.page("p1").z_order == ["q"]


def test_add_stroke_above_with_a_taken_id_is_refused() -> None:
    doc = _mixed()
    before = doc.to_dict()
    with pytest.raises(DocumentError, match="already exists"):
        doc.apply_dict({**_stroke("t1"), "above": "s1"})
    assert doc.to_dict() == before


def test_add_stroke_above_itself_is_refused() -> None:
    doc = _mixed()
    with pytest.raises(DocumentError):
        doc.apply_dict({**_stroke("new"), "above": "new"})


def test_add_stroke_above_ignores_the_refs_lock() -> None:
    # A lock stops edits and moves; adding a neighbour is not an edit of it.
    doc = _mixed()
    doc.apply_dict({"op": "set_text_lock", "text_id": "t1", "locked": True})
    doc.apply_dict({**_stroke("piece"), "above": "t1"})
    assert doc.page().z_order[2] == "piece"


def test_partial_erase_split_keeps_both_pieces_under_the_image() -> None:
    """What the board sends: replace the original, add the rest above it."""
    doc = Document()
    doc.apply_dict(_stroke("s1"))
    doc.apply_dict(_image("img"))
    doc.apply_dict({"op": "replace_stroke_points", "stroke_id": "s1", "points": [[0, 1, 0, 0.5]]})
    doc.apply_dict({**_stroke("s1b"), "above": "s1"})
    page = doc.page()
    assert page.z_order == ["s1", "s1b", "img"]
    svg = page_to_svg(page)
    assert svg.index('data-stroke-id="s1b"') < svg.index('data-image-id="img"')


def test_add_stroke_above_survives_save_and_reload(tmp_path: Path) -> None:
    doc = _mixed()
    doc.apply_dict({**_stroke("piece"), "above": "s1"})
    target = tmp_path / "d.ape"
    doc.save(target)
    loaded = Document.load(target)
    assert loaded.page().z_order == doc.page().z_order
    assert loaded.changes_since(doc.revision - 1).touched() == {"p0": ("piece",)}
