"""Frames, groups, stacking order and the lock on any kind (spec item 10).

The board side of the same (undo puts objects back in place, in their group
and frame) runs under node in ``test_structure_board.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from apeSketch.agent.bodies import object_summary
from apeSketch.document import Document
from apeSketch.errors import BatchError, DocumentError
from apeSketch.export import page_to_svg
from apeSketch.geometry import BBox
from apeSketch.kinds import KindSpec, register_kind
from apeSketch.kinds import _base as kinds_base
from apeSketch.kinds.frame import FrameObject
from apeSketch.textlayout import page_layout
from apeSketch.types import Page
from test_kinds import Dot, _dot_summary, _dot_svg

A = "agent:a#1"
B = "agent:b#2"
PTS = [[0, 0, 0, 0.5], [20, 10, 1, 0.5]]


def _stroke(sid: str, **fields: Any) -> dict[str, Any]:
    return {"op": "add_stroke", "stroke_id": sid, "points": PTS, **fields}


def _text(tid: str, x: float = 0.0, y: float = 0.0, **fields: Any) -> dict[str, Any]:
    return {"op": "add_text", "text_id": tid, "content": tid, "x": x, "y": y,
            "width": 80, "height": 30, **fields}


def _image(iid: str, **fields: Any) -> dict[str, Any]:
    return {"op": "add_image", "image_id": iid, "asset_id": "a-1", "x": 0, "y": 0,
            "width": 40, "height": 30, **fields}


def _frame(fid: str, children: list[str] | None = None, **fields: Any) -> dict[str, Any]:
    return {"op": "add_frame", "frame_id": fid, "x": -10, "y": -10, "width": 300,
            "height": 200, "title": "Loads", "children": children or [], **fields}


def _doc(*ops: dict[str, Any]) -> Document:
    doc = Document()
    for op in ops:
        doc.apply_dict(op)
    return doc


def _fr(page: Page, fid: str) -> FrameObject:
    frame = page.get(fid)
    assert isinstance(frame, FrameObject)
    return frame


def _xy(doc: Document, oid: str) -> tuple[float, float]:
    obj: Any = doc.page().get(oid)
    if obj.kind == "stroke":
        return (obj.points[0].x, obj.points[0].y)
    return (obj.x, obj.y)


# ---------------------------------------------------------------- frames


def test_a_frame_holds_explicit_children_and_sits_below_the_lowest() -> None:
    doc = _doc(_stroke("s1"), _text("t1"), _stroke("s2"), _frame("f", ["t1", "s2"]))
    page = doc.page()
    frame = _fr(page, "f")
    assert frame.children == ["t1", "s2"]
    assert page.z_order == ["s1", "f", "t1", "s2"]
    # An empty frame lands on top like any add.
    doc.apply_dict(_frame("g"))
    assert page.z_order[-1] == "g"


def test_moving_a_frame_moves_its_children_of_every_kind() -> None:
    doc = _doc(_stroke("s1"), _text("t1", x=5, y=6), _image("i1"), _stroke("out"),
               _frame("f", ["s1", "t1", "i1"]))
    doc.apply_dict({"op": "move", "ids": ["f"], "dx": 10, "dy": -4})
    page = doc.page()
    assert (_fr(page, "f").x, _fr(page, "f").y) == (0, -14)
    assert _xy(doc, "s1") == (10, -4)
    assert page.strokes["s1"].points[1].x == 30
    assert _xy(doc, "t1") == (15, 2)
    assert _xy(doc, "i1") == (10, -4)
    assert _xy(doc, "out") == (0, 0)


def test_a_frame_in_a_frame_carries_its_own_children() -> None:
    doc = _doc(_stroke("s1"), _frame("inner", ["s1"]), _frame("outer", ["inner"]))
    doc.apply_dict({"op": "move", "ids": ["outer"], "dx": 1, "dy": 1})
    assert _xy(doc, "s1") == (1, 1)
    with pytest.raises(DocumentError, match="it holds the frame"):
        doc.apply_dict({"op": "set_frame", "frame_id": "inner", "add": ["outer"]})


def test_set_frame_geometry_reshapes_the_frame_only() -> None:
    doc = _doc(_stroke("s1"), _frame("f", ["s1"]))
    doc.apply_dict({"op": "set_frame", "frame_id": "f", "x": 50, "width": 120, "title": "Dead"})
    frame = _fr(doc.page(), "f")
    assert (frame.x, frame.width, frame.title) == (50, 120, "Dead")
    assert _xy(doc, "s1") == (0, 0)


def test_an_object_is_in_one_frame_at_most() -> None:
    doc = _doc(_stroke("s1"), _frame("f", ["s1"]), _frame("g"))
    doc.apply_dict({"op": "set_frame", "frame_id": "g", "add": ["s1"]})
    page = doc.page()
    assert _fr(page, "f").children == [] and _fr(page, "g").children == ["s1"]
    doc.apply_dict({"op": "set_frame", "frame_id": "g", "remove": ["s1"]})
    assert _fr(page, "g").children == []
    with pytest.raises(DocumentError):
        doc.apply_dict({"op": "set_frame", "frame_id": "g", "remove": ["s1"]})


def test_erasing_a_frame_keeps_its_children_unless_asked() -> None:
    doc = _doc(_stroke("s1"), _text("t1"), _frame("f", ["s1", "t1"]))
    doc.apply_dict({"op": "erase_frame", "frame_id": "f"})
    assert doc.page().z_order == ["s1", "t1"]

    doc = _doc(_stroke("s1"), _text("t1"), _stroke("keep"), _frame("f", ["s1", "t1"]))
    doc.apply_dict({"op": "erase_frame", "frame_id": "f", "children": True})
    assert doc.page().z_order == ["keep"]


def test_an_erased_child_leaves_its_frame() -> None:
    doc = _doc(_stroke("s1"), _stroke("s2"), _frame("f", ["s1", "s2"]))
    doc.apply_dict({"op": "erase_stroke", "stroke_id": "s1"})
    assert _fr(doc.page(), "f").children == ["s2"]


def test_a_collapsed_frame_hides_its_children_in_exports() -> None:
    doc = _doc(_text("t1", x=10, y=40), _frame("f", ["t1"]))
    page = doc.page()
    assert 'data-text-id="t1"' in page_to_svg(page) or "t1" in page_to_svg(page)
    doc.apply_dict({"op": "set_frame", "frame_id": "f", "collapsed": True})
    svg = page_to_svg(doc.page())
    assert 'data-text-id="t1"' not in svg
    assert "Loads (1)" in svg


def test_the_agent_summary_names_a_frames_children_and_an_objects_group() -> None:
    doc = _doc(_stroke("s1"), _stroke("s2"), _frame("f", ["s1"]))
    doc.apply_dict({"op": "group", "group_id": "g", "ids": ["s1", "s2"]})
    page = doc.page()
    layout = page_layout(page)
    frame = object_summary(_fr(page, "f"), layout)
    assert frame["children"] == ["s1"] and frame["title"] == "Loads"
    assert object_summary(page.strokes["s2"], layout)["group_id"] == "g"


# ---------------------------------------------------------------- groups


def test_a_group_moves_and_erases_as_one() -> None:
    doc = _doc(_stroke("s1"), _text("t1"), _image("i1"), _stroke("out"))
    doc.apply_dict({"op": "group", "group_id": "g", "ids": ["s1", "t1", "i1"]})
    # Naming one member moves the whole group; naming the group does too.
    doc.apply_dict({"op": "move", "ids": ["t1"], "dx": 2, "dy": 3})
    doc.apply_dict({"op": "move", "ids": ["g"], "dx": 1, "dy": 1})
    assert _xy(doc, "s1") == (3, 4) and _xy(doc, "i1") == (3, 4) and _xy(doc, "out") == (0, 0)
    doc.apply_dict({"op": "erase", "ids": ["g"]})
    assert doc.page().z_order == ["out"]


def test_groups_do_not_nest_and_ids_are_not_object_ids() -> None:
    doc = _doc(_stroke("s1"), _stroke("s2"), _stroke("s3"))
    doc.apply_dict({"op": "group", "group_id": "g", "ids": ["s1", "s2"]})
    with pytest.raises(DocumentError, match="do not nest"):
        doc.apply_dict({"op": "group", "group_id": "h", "ids": ["s2", "s3"]})
    with pytest.raises(DocumentError):
        doc.apply_dict({"op": "group", "group_id": "s3", "ids": ["s3"]})
    # Joining the same group is fine.
    doc.apply_dict({"op": "group", "group_id": "g", "ids": ["s3"]})
    assert doc.page().strokes["s3"].group_id == "g"


def test_ungroup_a_group_or_one_member() -> None:
    doc = _doc(_stroke("s1"), _stroke("s2"), _stroke("s3"))
    doc.apply_dict({"op": "group", "group_id": "g", "ids": ["s1", "s2", "s3"]})
    doc.apply_dict({"op": "ungroup", "ids": ["s1"]})
    page = doc.page()
    assert [page.strokes[s].group_id for s in ("s1", "s2", "s3")] == [None, "g", "g"]
    doc.apply_dict({"op": "ungroup", "ids": ["g"]})
    assert all(page.strokes[s].group_id is None for s in ("s1", "s2", "s3"))
    with pytest.raises(DocumentError):
        doc.apply_dict({"op": "ungroup", "ids": ["nope"]})


def test_a_batch_groups_objects_it_creates_with_a_host_assigned_id() -> None:
    doc = Document()
    result = doc.apply_batch(
        [_stroke(""), _text(""), {"op": "group", "group_id": "", "ids": ["$0", "$1"]}],
        author=A,
    )
    group_id = result.ids[2]
    page = doc.page()
    assert {page.get(result.ids[0]).group_id, page.get(result.ids[1]).group_id} == {group_id}  # type: ignore[union-attr]


# ---------------------------------------------------------------- reorder


@pytest.mark.parametrize(
    ("to", "expected"),
    [
        ("front", ["a", "c", "d", "b"]),
        ("back", ["b", "a", "c", "d"]),
        ("forward", ["a", "c", "b", "d"]),
        ("backward", ["b", "a", "c", "d"]),
        (0, ["b", "a", "c", "d"]),
        (2, ["a", "c", "b", "d"]),
        (99, ["a", "c", "d", "b"]),
    ],
)
def test_reorder_targets(to: str | int, expected: list[str]) -> None:
    doc = _doc(*(_stroke(s) for s in "abcd"))
    doc.apply_dict({"op": "reorder", "ids": ["b"], "to": to})
    assert doc.page().z_order == expected
    assert [doc.page().get(s).z for s in expected] == [0, 1, 2, 3]  # type: ignore[union-attr]


def test_reorder_many_keeps_their_order_and_above_places_them() -> None:
    doc = _doc(*(_stroke(s) for s in "abcde"))
    doc.apply_dict({"op": "reorder", "ids": ["d", "a"], "to": "front"})
    assert doc.page().z_order == ["b", "c", "e", "a", "d"]
    doc.apply_dict({"op": "reorder", "ids": ["a", "d"], "above": "b"})
    assert doc.page().z_order == ["b", "a", "d", "c", "e"]
    with pytest.raises(DocumentError):
        doc.apply_dict({"op": "reorder", "ids": ["a"], "above": "a"})
    with pytest.raises(DocumentError):
        doc.apply_dict({"op": "reorder", "ids": ["a"], "to": "sideways"})


def test_forward_steps_past_the_next_overlapping_object() -> None:
    # b does not overlap c (far away), so forward takes a past c's neighbour d.
    doc = _doc(_text("a"), _text("c", x=1000, y=1000), _text("d"))
    doc.apply_dict({"op": "reorder", "ids": ["a"], "to": "forward"})
    assert doc.page().z_order == ["c", "d", "a"]


def test_reorder_a_group_restacks_its_members() -> None:
    doc = _doc(*(_stroke(s) for s in "abcd"))
    doc.apply_dict({"op": "group", "group_id": "g", "ids": ["a", "c"]})
    doc.apply_dict({"op": "reorder", "ids": ["g"], "to": "front"})
    assert doc.page().z_order == ["b", "d", "a", "c"]


# ---------------------------------------------------------------- lock


def _locked(author: str = A) -> Document:
    doc = Document()
    doc.apply_batch([_stroke("s1"), _text("t1"), _image("i1"), _frame("f")], author=author)
    doc.apply_dict({"op": "set_lock", "ids": ["s1", "t1", "i1", "f"], "locked": True})
    return doc


@pytest.mark.parametrize(
    "op",
    [
        {"op": "transform_text", "text_id": "t1", "x": 1, "y": 1, "width": 9, "height": 9},
        {"op": "transform_image", "image_id": "i1", "x": 1, "y": 1, "width": 9, "height": 9},
        {"op": "move_strokes", "stroke_ids": ["s1"], "dx": 1, "dy": 1},
        {"op": "move", "ids": ["t1"], "dx": 1, "dy": 1},
        {"op": "set_stroke_style", "stroke_ids": ["s1"], "color": "#ff0000"},
        {"op": "set_text_style", "text_id": "t1", "bold": True},
        {"op": "erase", "ids": ["i1"]},
        {"op": "erase_stroke", "stroke_id": "s1"},
        {"op": "erase_text", "text_id": "t1"},
        {"op": "set_frame", "frame_id": "f", "title": "x"},
        {"op": "erase_frame", "frame_id": "f"},
    ],
)
def test_a_locked_object_refuses_changes_from_any_author(op: dict[str, Any]) -> None:
    doc = _locked(author=A)
    before = doc.to_dict()
    for author in (A, B, "web-xyz"):
        with pytest.raises(BatchError, match="is locked"):
            doc.apply_batch([op], author=author, allow_foreign=["s1", "t1", "i1", "f"])
    assert doc.to_dict() == before


def test_a_frame_carrying_a_locked_child_refuses_to_move() -> None:
    doc = _doc(_stroke("s1"), _frame("f", ["s1"]))
    doc.apply_dict({"op": "set_lock", "ids": ["s1"], "locked": True})
    with pytest.raises(DocumentError, match="stroke 's1' is locked"):
        doc.apply_dict({"op": "move", "ids": ["f"], "dx": 1, "dy": 1})
    # Erasing only the frame changes nothing locked: allowed.
    doc.apply_dict({"op": "erase_frame", "frame_id": "f"})
    assert doc.page().z_order == ["s1"]


def test_a_batch_may_unlock_then_edit() -> None:
    doc = _locked()
    doc.apply_batch(
        [
            {"op": "set_lock", "ids": ["t1"], "locked": False},
            {"op": "transform_text", "text_id": "t1", "x": 4, "y": 4, "width": 90, "height": 30},
            {"op": "set_lock", "ids": ["t1"], "locked": True},
        ],
        author=A,
    )
    text = doc.page().texts["t1"]
    assert (text.x, text.locked) == (4, True)


def test_lock_restack_and_group_still_work_on_locked_objects() -> None:
    doc = _locked()
    doc.apply_dict({"op": "reorder", "ids": ["s1"], "to": "front"})
    doc.apply_dict({"op": "group", "group_id": "g", "ids": ["s1", "t1"]})
    assert doc.page().z_order[-1] == "s1"
    assert doc.page().strokes["s1"].group_id == "g"


def test_set_image_lock_and_set_text_lock_are_aliases_of_set_lock() -> None:
    doc = _doc(_image("i1"), _text("t1"))
    doc.apply_dict({"op": "set_image_lock", "image_id": "i1", "locked": True})
    doc.apply_dict({"op": "set_text_lock", "text_id": "t1", "locked": True})
    page = doc.page()
    assert page.images["i1"].locked and page.texts["t1"].locked
    with pytest.raises(DocumentError, match="is locked"):
        doc.apply_dict({"op": "move", "ids": ["i1"], "dx": 1, "dy": 1})
    doc.apply_dict({"op": "set_lock", "ids": ["i1", "t1"], "locked": False})
    assert not page.images["i1"].locked and not page.texts["t1"].locked


def test_locking_a_group_locks_its_members() -> None:
    doc = _doc(_stroke("s1"), _text("t1"))
    doc.apply_dict({"op": "group", "group_id": "g", "ids": ["s1", "t1"]})
    doc.apply_dict({"op": "set_lock", "ids": ["g"], "locked": True})
    assert doc.page().strokes["s1"].locked and doc.page().texts["t1"].locked


# ---------------------------------------------------------------- a kind added later


@pytest.fixture
def dot() -> Iterator[KindSpec]:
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
        )
    )
    try:
        yield spec
    finally:
        del kinds_base._KINDS["dot"]
        del kinds_base._BY_CLASS[Dot]


def test_a_kind_added_later_is_framed_grouped_locked_moved_and_restacked(dot: KindSpec) -> None:
    doc = _doc(_stroke("s1"))
    page = doc.page()
    page.add(Dot("d1", x=10, y=10))
    page.add(Dot("d2", x=50, y=50))
    doc.apply_dict(_frame("f", ["d1"]))
    doc.apply_dict({"op": "group", "group_id": "g", "ids": ["d1", "d2"]})
    doc.apply_dict({"op": "move", "ids": ["f"], "dx": 5, "dy": 0})
    page = doc.page()
    # The frame carries d1, and d1 brings its group (d2) along.
    assert (page.get("d1").x, page.get("d2").x) == (15, 55)  # type: ignore[union-attr]
    doc.apply_dict({"op": "reorder", "ids": ["d2"], "to": "back"})
    assert page.z_order[0] == "d2"
    doc.apply_dict({"op": "set_lock", "ids": ["d1"], "locked": True})
    with pytest.raises(DocumentError, match="dot 'd1' is locked"):
        doc.apply_dict({"op": "erase", "ids": ["d1"]})
    assert _fr(page, "f").children == ["d1"]


# ---------------------------------------------------------------- the wave 2 kinds (items 7, 9, 12)


def _shape(sid: str, x: float = 0.0, **fields: Any) -> dict[str, Any]:
    return {"op": "add_shape", "shape_id": sid, "shape": "rect", "x": x, "y": 0, "width": 80,
            "height": 40, "content": "", **fields}


@pytest.mark.parametrize(
    "op",
    [
        {"op": "set_shape_style", "shape_id": "sh", "fill": "#ff0000"},
        {"op": "set_shape_text", "shape_id": "sh", "content": "new"},
        {"op": "transform_shape", "shape_id": "sh", "x": 5, "y": 5, "width": 90, "height": 50},
        {"op": "erase_shape", "shape_id": "sh"},
        {"op": "erase", "ids": ["sh"]},
        {"op": "move", "ids": ["sh"], "dx": 1, "dy": 1},
        {"op": "replace_image_source", "image_id": "pic", "asset_id": "a-2"},
        {"op": "set_stroke_style", "stroke_ids": ["s1"], "dash": "dotted"},
    ],
)
def test_locked_shapes_pictures_and_strokes_refuse_changes(op: dict[str, Any]) -> None:
    doc = _doc(_shape("sh"), _image("pic"), _stroke("s1"))
    doc.apply_dict({"op": "set_lock", "ids": ["sh", "pic", "s1"], "locked": True})
    before = doc.to_dict()
    for author in (A, B):
        with pytest.raises(BatchError, match="is locked"):
            doc.apply_batch([op], author=author, allow_foreign=["sh", "pic", "s1"])
    assert doc.to_dict() == before


def test_a_frame_move_carries_a_shape_an_svg_picture_and_a_styled_stroke() -> None:
    doc = _doc(
        _shape("sh", x=20),
        _image("pic"),
        _stroke("s1", style={"color": "#111", "width": 3, "dash": "dashed", "head_end": "arrow"}),
        _frame("f", ["sh", "pic", "s1"]),
    )
    doc.apply_dict({"op": "move", "ids": ["f"], "dx": 10, "dy": 5})
    page = doc.page()
    assert _xy(doc, "sh") == (30, 5) and _xy(doc, "pic") == (10, 5) and _xy(doc, "s1") == (10, 5)
    assert page.strokes["s1"].style.dash == "dashed"
    shown = page_to_svg(doc.page())
    assert all(f'data-{k}-id="{i}"' in shown for k, i in (("shape", "sh"), ("stroke", "s1")))
    # Collapsed: none of the three is drawn (the picture's asset is not stored here,
    # so it is checked by its id attribute only when drawn).
    doc.apply_dict({"op": "set_frame", "frame_id": "f", "collapsed": True})
    svg = page_to_svg(doc.page())
    for kind, oid in (("shape", "sh"), ("image", "pic"), ("stroke", "s1")):
        assert f'data-{kind}-id="{oid}"' not in svg


def test_a_group_of_a_shape_and_a_stroke_is_erased_as_one() -> None:
    doc = _doc(_shape("sh"), _stroke("s1"), _stroke("keep"))
    doc.apply_dict({"op": "group", "group_id": "g", "ids": ["sh", "s1"]})
    doc.apply_dict({"op": "erase", "ids": ["s1"]})  # one member: only it
    assert doc.page().z_order == ["sh", "keep"]
    doc.apply_dict({"op": "erase", "ids": ["g"]})
    assert doc.page().z_order == ["keep"]
