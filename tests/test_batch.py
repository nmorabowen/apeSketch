"""Atomic batches: Document.apply_batch, the session, POST /api/ops and the WebSocket (spec 0.2)."""

from __future__ import annotations

import copy
import json
import threading
from pathlib import Path
from typing import Any

import pytest

from apeSketch import mathrender
from apeSketch import session as session_mod
from apeSketch.document import BatchResult, Document
from apeSketch.errors import BatchError, DocumentError, IdempotencyConflict, StaleError
from apeSketch.history import History, make_revision
from apeSketch.kinds.dimension import DimEnd, DimensionObject
from apeSketch.kinds.equation import EquationObject
from apeSketch.kinds.frame import FrameObject
from apeSketch.kinds.question import QuestionObject
from apeSketch.kinds.scale import ScaleObject
from apeSketch.kinds.table import TableObject
from apeSketch.kinds.viewsuggestion import ViewSuggestionObject
from apeSketch.ops import (
    AddImage,
    AddStroke,
    AddText,
    BeginStroke,
    EraseText,
    SetBackground,
    SetTextLock,
    SetTextStyle,
    op_from_dict,
    op_to_dict,
)
from apeSketch.ops._base import REGISTRY, Footprint, OpIds, actor_tag, is_agent, op_ids, register
from apeSketch.schema import BATCH_SCHEMA, DOCUMENT_SCHEMA, all_schemas, load_schema
from apeSketch.session import SketchSession, error_response
from apeSketch.types import (
    ConnectorEnd,
    ConnectorObject,
    InkPoint,
    Page,
    ShapeObject,
    TextObject,
)
from livehost import LiveHost

PTS = (InkPoint(1.0, 2.0, 0.0, 0.5), InkPoint(30.0, 40.0, 16.0, 0.5))
WIRE_PTS = [[1, 2, 0, 0.5], [30, 40, 16, 0.5]]
A = "agent:a#1"
B = "agent:b#2"
BAD: dict[str, Any] = {"op": "erase_text", "text_id": "no-such-text"}


def _board() -> Document:
    """A page with every kind, by two authors, one stroke still open. Revision 6.

    Agent A's empty frame ``f-a`` is put on the page directly, with no
    revision, so the revision numbers the tests below count stay as they were.
    """
    doc = Document()
    doc.apply(
        AddText(text_id="t-a", content="alpha", x=10, y=10, width=200, height=40, author="human")
    )
    doc.apply(AddText(text_id="t-b", content="beta", x=10, y=60, width=200, height=40, author=A))
    doc.apply(
        AddImage(image_id="i-a", asset_id="a1", x=0, y=0, width=50, height=50, author="human")
    )
    doc.apply(AddStroke(stroke_id="s-a", points=PTS, author="human"))
    doc.apply(AddStroke(stroke_id="s-b", points=PTS, author=A))
    doc.apply(BeginStroke(stroke_id="s-open", author="human"))
    doc.page().add(FrameObject(frame_id="f-a", x=300, y=0, width=200, height=150, author=A))
    assert doc.revision == 6
    # A shape too, put on the page directly so the revision stays 6 (the tests count on it).
    doc.page().add(
        ShapeObject(shape_id="sh-a", x=10, y=120, width=120, height=50, content="gamma",
                    author="human")
    )
    # And a connector from the shape to a free point, the same way.
    doc.page().add(
        ConnectorObject(connector_id="c-a", start=ConnectorEnd(object_id="sh-a"),
                        end=ConnectorEnd.free(400, 300), author="human")
    )
    # And an equation (spec 11), the same way.
    doc.page().add(
        EquationObject(equation_id="eq-a", source="x^2", x=400, y=300, width=40, height=30,
                       author="human")
    )
    # And a table (spec 13): two columns, a header row and a body row.
    doc.page().add(
        TableObject.from_dict({
            "id": "tb-a", "kind": "table", "table_id": "tb-a", "x": 500, "y": 400,
            "columns": [{"id": "c1", "width": 100}, {"id": "c2", "width": 60}],
            "rows": [{"id": "r1", "cells": {"c1": "Load", "c2": "kN"}},
                     {"id": "r2", "cells": {"c1": "Dead", "c2": "12"}}],
            "header_rows": 1, "author": "human",
        })
    )
    # And a view suggestion (spec 19), the same way.
    doc.page().add(
        ViewSuggestionObject(suggestion_id="vs-a", x=50, y=60, width=300, height=200,
                             label="look here", author=A, created=1.0)
    )
    # And a question (spec 14), the same way.
    doc.page().add(
        QuestionObject(question_id="q-a", content="Why?", x=700, y=0, width=300, height=200,
                       prompt_height=40, author="human")
    )
    # And a scale bound to the image, and a dimension from it to the shape (spec 18).
    doc.page().add(
        ScaleObject(scale_id="sc-a", px_per_m=50, image_id="i-a", ref_width=50, ref_height=50,
                    author="human")
    )
    doc.page().add(
        DimensionObject(dimension_id="d-a", start=DimEnd(object_id="i-a", u=1, v=1),
                        end=DimEnd(object_id="sh-a", u=0, v=0.5), author="human")
    )
    # And a second page holding one text (spec 17), with no revision either.
    two = Page(page_id="p-two", name="Two")
    two.add(TextObject(text_id="t-two", content="two", x=0, y=0, width=50, height=20,
                       author="human"))
    doc._pages["p-two"] = two  # pyright: ignore[reportPrivateUsage]
    return doc


MATH_OPS = frozenset({"add_equation", "set_equation_source"})
"""Ops that render with Typst: their cases skip without the [math] extra."""


def _needs_math(op: dict[str, Any]) -> None:
    if op["op"] in MATH_OPS and not mathrender.available():
        pytest.skip("the [math] extra (typst) is not installed")


# One valid op of every registered kind against ``_board()``.
EVERY_OP: list[dict[str, Any]] = [
    {"op": "begin_stroke", "stroke_id": "n-s1"},
    {"op": "append_points", "stroke_id": "s-open", "points": WIRE_PTS},
    {"op": "end_stroke", "stroke_id": "s-open"},
    {"op": "erase_stroke", "stroke_id": "s-a"},
    {"op": "clear_page"},
    {"op": "set_background", "color": "#000000"},
    {"op": "add_stroke", "stroke_id": "n-s2", "points": WIRE_PTS},
    {"op": "replace_stroke_points", "stroke_id": "s-a", "points": WIRE_PTS[:1]},
    {"op": "add_image", "image_id": "n-i", "asset_id": "a2", "width": 5, "height": 6},
    {"op": "erase_image", "image_id": "i-a"},
    {"op": "transform_image", "image_id": "i-a", "x": 9, "y": 9, "width": 8, "height": 7},
    {"op": "set_image_lock", "image_id": "i-a", "locked": True},
    {"op": "replace_image_source", "image_id": "i-a", "asset_id": "a2"},
    {"op": "add_text", "text_id": "n-t", "content": "new", "width": 100, "height": 30},
    {"op": "set_text_content", "text_id": "t-a", "content": "changed"},
    {"op": "set_text_style", "text_id": "t-a", "bold": True},
    {"op": "transform_text", "text_id": "t-a", "x": 1, "y": 2, "width": 90, "height": 35},
    {"op": "erase_text", "text_id": "t-a"},
    {"op": "set_text_lock", "text_id": "t-a", "locked": True},
    {"op": "move_strokes", "stroke_ids": ["s-a", "s-b"], "dx": 4, "dy": -2},
    {
        "op": "set_stroke_style",
        "stroke_ids": ["s-a"],
        "color": "#ff0000",
        "dash": "dashed",
        "head_end": "arrow",
        "closed": True,
        "fill": "#cfe8ff",
    },
    {"op": "add_frame", "frame_id": "n-f", "width": 300, "height": 200, "children": ["t-a"]},
    {"op": "set_frame", "frame_id": "f-a", "title": "Loads", "add": ["s-a"]},
    {"op": "erase_frame", "frame_id": "f-a"},
    {"op": "move", "ids": ["t-a", "s-b"], "dx": 3, "dy": 4},
    {"op": "erase", "ids": ["i-a", "s-b"]},
    {"op": "reorder", "ids": ["s-a"], "to": "back"},
    {"op": "set_lock", "ids": ["s-a", "i-a"], "locked": True},
    {"op": "group", "group_id": "n-g", "ids": ["t-a", "s-a"]},
    {"op": "ungroup", "ids": ["t-a"]},
    {"op": "add_shape", "shape_id": "n-sh", "shape": "pill", "width": 100, "height": 30,
     "content": "box"},
    {"op": "set_shape_style", "shape_id": "sh-a", "fill": "#ffeecc", "dash": "dotted"},
    {"op": "set_shape_text", "shape_id": "sh-a", "content": "changed"},
    {"op": "transform_shape", "shape_id": "sh-a", "x": 3, "y": 4, "width": 90, "height": 40},
    {"op": "erase_shape", "shape_id": "sh-a"},
    {"op": "add_equation", "equation_id": "n-eq", "source": "M_u <= phi M_n", "x": 5, "y": 6},
    {"op": "set_equation_source", "equation_id": "eq-a", "source": "x^3", "font_size": 30},
    {"op": "add_connector", "connector_id": "n-c", "start": {"object_id": "t-a"},
     "end": {"x": 5, "y": 6}, "label": "to t-a"},
    {"op": "set_connector_ends", "connector_id": "c-a", "end": {"object_id": "i-a",
                                                                "side": "left"}},
    {"op": "set_connector_style", "connector_id": "c-a", "route": "elbow", "head_start": "dot"},
    {"op": "erase_connector", "connector_id": "c-a"},
    {"op": "add_view_suggestion", "suggestion_id": "n-vs", "x": 5, "y": 6, "width": 100,
     "height": 80, "label": "see this", "created": 5.0},
    {"op": "dismiss_view_suggestion", "suggestion_id": "vs-a"},
    {"op": "add_scale", "scale_id": "n-sc", "px_per_m": 40},
    {"op": "set_scale", "scale_id": "sc-a", "px_per_m": 25, "units": "mm"},
    {"op": "add_dimension", "dimension_id": "n-d", "start": {"object_id": "i-a", "u": 0, "v": 0},
     "end": {"x": 300, "y": 10}},
    {"op": "set_dimension", "dimension_id": "d-a", "offset": 30, "text": "<> typ."},
    {"op": "add_table", "table_id": "n-tb", "columns": 2, "rows": [["a", "b"], ["c"]]},
    {"op": "set_cell", "table_id": "tb-a", "row_id": "r2", "col_id": "c1", "content": "changed"},
    {"op": "insert_row", "table_id": "tb-a", "row_id": "n-r", "before": "r2",
     "cells": {"c2": "new"}},
    {"op": "delete_row", "table_id": "tb-a", "row_id": "r2"},
    {"op": "insert_column", "table_id": "tb-a", "col_id": "n-col", "before": "c2", "width": 70,
     "cells": {"r1": "note"}},
    {"op": "delete_column", "table_id": "tb-a", "col_id": "c1"},
    {"op": "set_column", "table_id": "tb-a", "col_id": "c2", "width": 90, "align": "right"},
    {"op": "set_table_style", "table_id": "tb-a", "border_width": 2, "header_rows": 0},
    {"op": "add_page", "page_id": "n-p", "name": "Loads", "position": 0},
    {"op": "rename_page", "name": "Sketch"},
    {"op": "move_page", "position": 3},
    {"op": "delete_page", "page_id": "p-two", "force": True},
    {"op": "add_question", "question_id": "n-q", "content": "Which?", "x": 5, "y": 600},
    {"op": "set_question", "question_id": "q-a", "status": "answered"},
    {"op": "set_answer_of", "ids": ["s-a", "t-a"], "question_id": "q-a"},
    {"op": "set_recognised_text", "ids": ["s-a"], "text": "seen"},
]


def _state(doc: Document) -> str:
    return json.dumps(doc.to_dict(), sort_keys=True)


def _clone(doc: Document) -> Document:
    return Document.from_dict(json.loads(json.dumps(doc.to_dict())))


def _text(text_id: str = "", **fields: Any) -> dict[str, Any]:
    return {"op": "add_text", "text_id": text_id, "content": "x", "width": 100, "height": 30,
            **fields}


def _stroke(stroke_id: str = "", **fields: Any) -> dict[str, Any]:
    return {"op": "add_stroke", "stroke_id": stroke_id, "points": WIRE_PTS, **fields}


# ---------------------------------------------------------------- op footprints


def test_every_registered_op_has_a_case_here() -> None:
    assert {op["op"] for op in EVERY_OP} == set(REGISTRY)
    assert len(EVERY_OP) == len(REGISTRY)


def test_every_op_declares_what_it_touches() -> None:
    by_kind = {kind: cls.footprint for kind, cls in REGISTRY.items()}
    assert all(isinstance(fp, Footprint) for fp in by_kind.values())
    creating = {kind: fp.creates for kind, fp in by_kind.items() if fp.creates}
    assert creating == {
        "begin_stroke": "stroke_id",
        "add_stroke": "stroke_id",
        "add_image": "image_id",
        "add_text": "text_id",
        "add_frame": "frame_id",
        "group": "group_id",
        "add_shape": "shape_id",
        "add_equation": "equation_id",
        "add_connector": "connector_id",
        "add_table": "table_id",
        "add_view_suggestion": "suggestion_id",
        "add_question": "question_id",
        "add_scale": "scale_id",
        "add_dimension": "dimension_id",
    }
    # A new row or column gets its id the same way but is no page object (Footprint.assigns).
    assert {kind: fp.assigns for kind, fp in by_kind.items() if fp.assigns} == {
        "insert_row": "row_id",
        "insert_column": "col_id",
    }
    assert {kind for kind, fp in by_kind.items() if fp.pen} == {
        "begin_stroke",
        "append_points",
        "end_stroke",
    }
    assert {kind for kind, fp in by_kind.items() if fp.whole_page} == {
        "clear_page",
        "set_background",
        "add_page",
        "rename_page",
        "move_page",
        "delete_page",
    }
    assert {kind for kind, fp in by_kind.items() if fp.every_object} == {
        "clear_page",
        "delete_page",
    }
    # Every other op names the existing objects it works on.
    for kind, fp in by_kind.items():
        assert fp.creates or fp.targets or fp.whole_page or fp.within, kind
        for name in (fp.creates, fp.assigns, *fp.targets, *fp.within):
            assert name is None or name in op_to_dict(op_from_dict(_case(kind))), (kind, name)


def _case(kind: str) -> dict[str, Any]:
    return copy.deepcopy(next(op for op in EVERY_OP if op["op"] == kind))


def test_op_ids_reads_single_ids_and_lists() -> None:
    assert op_ids(op_from_dict(_case("move_strokes"))) == OpIds(
        page_id="p0", targets=("s-a", "s-b")
    )
    made = op_ids(op_from_dict(_case("begin_stroke")))
    assert (made.created, made.targets, made.pen) == ("n-s1", (), True)
    assert made.touched() == ("n-s1",)
    cleared = op_ids(op_from_dict(_case("clear_page")))
    assert cleared.whole_page and cleared.every_object and cleared.touched() == ()
    with pytest.raises(DocumentError, match="unknown op type"):
        op_ids(object())


def test_an_op_class_without_a_footprint_cannot_register() -> None:
    class NoFootprint:
        kind = "no_footprint_op"

    with pytest.raises(TypeError, match="footprint"):
        register(NoFootprint)
    assert "no_footprint_op" not in REGISTRY


def test_actor_tags() -> None:
    assert actor_tag("agent:bot#2") == "agent-bot-2"
    assert actor_tag("agent:Claude Code#11") == "agent-Claude-Code-11"
    assert actor_tag("agent:") == "agent"
    assert actor_tag("human") == actor_tag("") == actor_tag("web-3fa9c1") == "h"
    assert is_agent("agent:bot#2") and not is_agent("human") and not is_agent("")


# ---------------------------------------------------------------- all or none


@pytest.mark.parametrize("op", EVERY_OP, ids=lambda op: op["op"])
def test_a_batch_of_one_op_does_what_apply_does(op: dict[str, Any]) -> None:
    _needs_math(op)
    single = _board()
    single.apply_dict(copy.deepcopy(op))
    batched = _board()
    result = batched.apply_batch([copy.deepcopy(op)])
    assert isinstance(result, BatchResult)
    assert result.rev == batched.revision == 7
    assert [op_to_dict(o) for o in result.ops] == [op_to_dict(op_from_dict(copy.deepcopy(op)))]
    assert batched.to_dict()["pages"] == single.to_dict()["pages"]


@pytest.mark.parametrize("op", EVERY_OP, ids=lambda op: op["op"])
def test_any_op_followed_by_a_failing_op_changes_nothing(op: dict[str, Any]) -> None:
    _needs_math(op)
    doc = _board()
    before = _state(doc)
    with pytest.raises(BatchError) as err:
        doc.apply_batch([copy.deepcopy(op), BAD], author="human", note="doomed")
    assert err.value.index == 1
    assert "no-such-text" in str(err.value)
    assert _state(doc) == before
    assert doc.revision == 6
    assert doc.changes_since(6).revisions == ()


@pytest.mark.parametrize("k", range(6))
def test_all_or_none_on_a_bad_op_at_index_k(k: int) -> None:
    doc = _board()
    before = _state(doc)
    ops: list[dict[str, Any]] = [_text(f"n-{i}") for i in range(5)]
    ops.insert(k, BAD)
    with pytest.raises(BatchError) as err:
        doc.apply_batch(ops)
    assert err.value.index == k
    assert _state(doc) == before
    # The same batch without the bad op commits whole, as one revision.
    del ops[k]
    result = doc.apply_batch(ops)
    assert result.rev == 7 and len(result.ops) == 5
    assert doc.page().text_order[-5:] == [f"n-{i}" for i in range(5)]


def test_a_failed_batch_leaves_in_place_edits_and_new_pages_undone() -> None:
    doc = _board()
    points_before = list(doc.page().strokes["s-a"].points)
    before = _state(doc)
    with pytest.raises(BatchError) as err:
        doc.apply_batch(
            [
                {"op": "move_strokes", "stroke_ids": ["s-a"], "dx": 100, "dy": 100},
                {"op": "append_points", "stroke_id": "s-open", "points": WIRE_PTS},
                {"op": "erase_image", "image_id": "i-a"},
                {"op": "add_page", "page_id": "p-new"},
                _text("n-elsewhere", page_id="p-new"),
                {"op": "clear_page"},
                BAD,
            ]
        )
    assert err.value.index == 6
    assert _state(doc) == before
    assert doc.page().strokes["s-a"].points == points_before
    assert "p-new" not in doc.to_dict()["pages"]


def test_a_reader_holding_the_live_page_never_sees_half_a_batch() -> None:
    doc = _board()
    live = doc.page()
    doc.apply_batch([{"op": "erase_text", "text_id": "t-a"}, _text("n-1")])
    # The page object a reader took before the batch is the old revision, whole.
    assert "t-a" in live.texts and "n-1" not in live.texts
    assert "t-a" not in doc.page().texts and "n-1" in doc.page().texts


def test_a_refusal_inside_a_batch_respects_locks() -> None:
    doc = _board()
    doc.apply(SetTextLock(text_id="t-a", locked=True))
    before = _state(doc)
    with pytest.raises(BatchError, match="'t-a' is locked") as err:
        doc.apply_batch(
            [_text("n-1"), {"op": "set_text_content", "text_id": "t-a", "content": "no"}]
        )
    assert err.value.index == 1
    assert _state(doc) == before
    # Unlock, edit and lock again in one batch.
    doc.apply_batch(
        [
            {"op": "set_text_lock", "text_id": "t-a", "locked": False},
            {"op": "set_text_content", "text_id": "t-a", "content": "yes"},
            {"op": "set_text_lock", "text_id": "t-a", "locked": True},
        ]
    )
    text = doc.page().texts["t-a"]
    assert (text.content, text.locked) == ("yes", True)


def test_batch_refuses_an_id_that_exists_and_an_id_used_twice() -> None:
    doc = _board()
    before = _state(doc)
    with pytest.raises(BatchError, match="'s-a' already exists") as err:
        doc.apply_batch([_text("n-1"), _text("s-a")])
    assert err.value.index == 1
    with pytest.raises(BatchError, match="'n-1' already exists") as err:
        doc.apply_batch([_text("n-1"), _stroke("n-1")])
    assert err.value.index == 1
    assert _state(doc) == before


def test_batch_argument_refusals() -> None:
    doc = _board()
    before = _state(doc)
    with pytest.raises(BatchError, match="at least one op") as err:
        doc.apply_batch([])
    assert err.value.index is None
    with pytest.raises(BatchError, match="one line"):
        doc.apply_batch([_text("n-1")], note="two\nlines")
    with pytest.raises(BatchError, match="one line"):
        doc.apply_batch([_text("n-1")], note="x" * 201)
    with pytest.raises(BatchError, match="base_revision"):
        doc.apply_batch([_text("n-1")], base_revision=-1)
    with pytest.raises(BatchError, match="unknown op 'warp'") as err:
        doc.apply_batch([_text("n-1"), {"op": "warp"}])
    assert err.value.index == 1
    with pytest.raises(BatchError, match="op field must be a string") as err:
        doc.apply_batch([{"text_id": "n-1"}])
    assert err.value.index == 0
    with pytest.raises(BatchError, match="width") as err:
        doc.apply_batch([_text("n-1"), {"op": "add_text", "text_id": "n-2", "width": -1,
                                        "height": 3}])
    assert err.value.index == 1
    assert _state(doc) == before


def test_batch_takes_typed_ops_and_wire_dicts_alike() -> None:
    doc = _board()
    result = doc.apply_batch(
        [
            AddText(text_id="n-1", content="typed", x=0, y=0, width=10, height=10),
            {"op": "set_text_style", "text_id": "n-1", "italic": True},
            EraseText(text_id="t-a"),
        ],
        note="  mixed  ",
    )
    assert result.revision.note == "mixed"
    assert doc.page().texts["n-1"].italic is True
    assert "t-a" not in doc.page().texts
    assert all(type(op) in REGISTRY.values() for op in result.ops)


def test_apply_still_makes_one_revision_per_op() -> None:
    doc = _board()
    doc.apply(SetTextStyle(text_id="t-a", bold=True))
    doc.apply_dict({"op": "erase_stroke", "stroke_id": "s-a"})
    assert doc.revision == 8
    with pytest.raises(DocumentError):
        doc.apply_dict({"op": "add_text", "text_id": "", "width": 10, "height": 10})
    assert doc.revision == 8


def test_page_copy_is_independent_for_every_kind() -> None:
    doc = _board()
    page = doc.page()
    page.texts["t-a"].blocks[0].runs[0].bold = None
    twin = page.copy()
    assert twin.to_dict() == page.to_dict()
    before = json.dumps(page.to_dict())
    twin.strokes["s-a"].points.append(InkPoint(9, 9, 9))
    twin.strokes["s-a"].locked = True
    twin.images["i-a"].x = 999.0
    twin.texts["t-a"].blocks[0].runs[0].text = "edited"
    twin.texts["t-a"].blocks.append(twin.texts["t-a"].blocks[0].copy())
    twin.tables["tb-a"].columns[0].width = 999.0
    twin.tables["tb-a"].rows[1].cells["c1"].blocks[0].runs[0].text = "edited"
    del twin.tables["tb-a"].rows[0]
    twin.remove("t-b")
    twin.restack(list(reversed(twin.z_order)))
    twin.questions["q-a"].blocks[0].runs[0].text = "edited"
    twin.questions["q-a"].status = "answered"
    twin.background = "#000000"
    assert json.dumps(page.to_dict()) == before
    assert {obj.kind for obj in page.objects()} == {
        "stroke", "image", "text", "shape", "frame", "equation", "connector", "table",
        "view_suggestion", "question", "scale", "dimension",
    }


# ---------------------------------------------------------------- stale and rebase


def test_stale_names_the_current_revision_and_the_changed_ids() -> None:
    doc = _board()
    base = doc.revision
    doc.apply(SetTextStyle(text_id="t-a", bold=True))  # someone else, after the read
    batch = [
        {"op": "transform_text", "text_id": "t-a", "x": 5, "y": 5, "width": 50, "height": 20},
        {"op": "erase_stroke", "stroke_id": "s-a"},
    ]
    before = _state(doc)
    with pytest.raises(StaleError) as err:
        doc.apply_batch(batch, base_revision=base)
    assert err.value.revision == 7
    assert err.value.changed == ("t-a",)
    assert err.value.pages == ()
    assert "t-a" in str(err.value)
    assert _state(doc) == before
    # Read again, retry on the revision the error named.
    result = doc.apply_batch(batch, base_revision=err.value.revision)
    assert result.rev == 8 and result.rebased is False


def test_a_batch_on_untouched_objects_is_rebased() -> None:
    doc = _board()
    base = doc.revision
    doc.apply(SetTextStyle(text_id="t-a", bold=True))
    doc.apply_batch([_text("n-other")])
    result = doc.apply_batch(
        [{"op": "set_text_content", "text_id": "t-b", "content": "mine"}, _text("n-1")],
        base_revision=base,
    )
    assert result.rebased is True
    assert result.rev == doc.revision == 9
    assert doc.page().texts["t-b"].content == "mine"
    assert doc.page().texts["t-a"].bold is True  # the other writer's change stands


def test_an_object_erased_after_the_base_is_stale_not_unknown() -> None:
    doc = _board()
    base = doc.revision
    doc.apply(EraseText(text_id="t-a"))
    with pytest.raises(StaleError) as err:
        doc.apply_batch(
            [{"op": "set_text_content", "text_id": "t-a", "content": "x"}], base_revision=base
        )
    assert err.value.changed == ("t-a",)
    # With no base revision the same op is an ordinary refusal.
    with pytest.raises(BatchError, match="unknown text"):
        doc.apply_batch([{"op": "set_text_content", "text_id": "t-a", "content": "x"}])


@pytest.mark.parametrize("whole", [{"op": "clear_page"}, {"op": "set_background", "color": "#000"}])
def test_clear_page_and_set_background_touch_the_whole_page(whole: dict[str, Any]) -> None:
    doc = _board()
    doc.apply_dict({"op": "add_page", "page_id": "p1"})
    base = doc.revision
    doc.apply_dict(dict(whole))
    with pytest.raises(StaleError) as err:
        doc.apply_batch([_text("n-1")], base_revision=base)
    assert (err.value.changed, err.value.pages) == ((), ("p0",))
    with pytest.raises(StaleError) as err:
        doc.apply_batch(
            [{"op": "set_text_style", "text_id": "t-a", "bold": True}], base_revision=base
        )
    assert (err.value.changed, err.value.pages) == (("t-a",), ("p0",))
    # Another page is not touched by it.
    assert doc.apply_batch([_text("n-1", page_id="p1")], base_revision=base).rebased


def test_clear_page_is_stale_when_anything_on_the_page_changed() -> None:
    doc = _board()
    base = doc.revision
    doc.apply(AddStroke(stroke_id="s-new", points=PTS, author="human"))
    doc.apply(SetTextStyle(text_id="t-a", bold=True))
    # It would erase ink and an edit its sender never saw.
    with pytest.raises(StaleError) as err:
        doc.apply_batch([{"op": "clear_page"}], base_revision=base)
    assert (set(err.value.changed), err.value.pages) == ({"s-new", "t-a"}, ())
    assert doc.apply_batch([{"op": "clear_page"}], base_revision=doc.revision).rev == 9


def test_set_background_conflicts_with_a_whole_page_change_not_with_new_ink() -> None:
    doc = _board()
    base = doc.revision
    doc.apply(AddStroke(stroke_id="s-new", points=PTS, author="human"))
    doc.apply(SetTextStyle(text_id="t-a", bold=True))
    paint = [{"op": "set_background", "color": "#abcdef"}]
    assert doc.apply_batch(paint, base_revision=base).rebased
    # Somebody else's background, or a cleared page, is a conflict.
    with pytest.raises(StaleError) as err:
        doc.apply_batch([{"op": "set_background", "color": "#123456"}], base_revision=base)
    assert (err.value.changed, err.value.pages) == ((), ("p0",))
    assert doc.page().background == "#abcdef"


def test_pen_strokes_on_other_objects_do_not_make_a_batch_stale() -> None:
    doc = _board()
    base = doc.revision
    # The person keeps drawing between the agent's read and its batch.
    doc.apply_dict({"op": "append_points", "stroke_id": "s-open", "points": WIRE_PTS})
    doc.apply_dict({"op": "end_stroke", "stroke_id": "s-open"})
    doc.apply_dict({"op": "begin_stroke", "stroke_id": "s-pen", "author": "human"})
    doc.apply_dict({"op": "append_points", "stroke_id": "s-pen", "points": WIRE_PTS})
    result = doc.apply_batch(
        [{"op": "set_text_content", "text_id": "t-b", "content": "agent"}, _text("n-1")],
        base_revision=base,
        author=A,
    )
    assert result.rebased and result.rev == 11
    # Unless the batch touches that stroke.
    with pytest.raises(StaleError) as err:
        doc.apply_batch(
            [{"op": "move_strokes", "stroke_ids": ["s-open", "s-a"], "dx": 1, "dy": 1}],
            base_revision=base,
        )
    assert err.value.changed == ("s-open",)
    # The human stroke is exactly as drawn.
    assert [p.to_list() for p in doc.page().strokes["s-open"].points] == [
        [float(v) for v in p] for p in WIRE_PTS
    ]


def test_pen_ops_are_never_refused_as_stale() -> None:
    doc = _board()
    base = doc.revision
    doc.apply_dict({"op": "append_points", "stroke_id": "s-open", "points": WIRE_PTS})
    doc.apply_dict({"op": "set_background", "color": "#123456"})
    result = doc.apply_batch(
        [
            {"op": "append_points", "stroke_id": "s-open", "points": WIRE_PTS},
            {"op": "end_stroke", "stroke_id": "s-open"},
            {"op": "begin_stroke", "stroke_id": "s-next", "author": "human"},
        ],
        base_revision=base,
    )
    assert result.rebased and len(doc.page().strokes["s-open"].points) == 4
    # A non-pen op beside them is still checked.
    with pytest.raises(StaleError) as err:
        doc.apply_batch(
            [
                {"op": "append_points", "stroke_id": "s-next", "points": WIRE_PTS},
                {"op": "erase_stroke", "stroke_id": "s-open"},
            ],
            base_revision=base,
        )
    assert err.value.changed == ("s-open",)


def test_objects_a_batch_creates_are_never_stale() -> None:
    doc = _board()
    base = doc.revision
    doc.apply(EraseText(text_id="t-a"))
    # The batch makes its own t-a and edits it: nothing it reads was changed.
    result = doc.apply_batch(
        [_text("t-a"), {"op": "set_text_style", "text_id": "t-a", "bold": True}],
        base_revision=base,
    )
    assert result.rebased and doc.page().texts["t-a"].bold is True


def test_a_base_ahead_of_the_document_is_stale_with_nothing_named() -> None:
    doc = _board()
    with pytest.raises(StaleError) as err:
        doc.apply_batch([_text("n-1")], base_revision=99)
    assert (err.value.revision, err.value.changed, err.value.pages) == (6, (), ())


def test_no_base_revision_skips_the_check() -> None:
    doc = _board()
    doc.apply(SetTextStyle(text_id="t-a", bold=True))
    result = doc.apply_batch([{"op": "set_text_style", "text_id": "t-a", "italic": True}])
    assert result.rebased is False and result.rev == 8


def _clone_without_history(doc: Document) -> Document:
    data = json.loads(json.dumps(doc.to_dict()))
    del data["history"]
    return Document.from_dict(data)


def test_a_loaded_document_knows_nothing_before_its_load() -> None:
    # A file with no revision log (a 0.1/0.2 file): nothing is known before the load.
    doc = _clone_without_history(_board())
    assert doc.revision == 6
    # A base from before the load: anything the batch reads may have changed.
    with pytest.raises(StaleError) as err:
        doc.apply_batch(
            [{"op": "set_text_style", "text_id": "t-a", "bold": True}], base_revision=3
        )
    assert (err.value.revision, err.value.changed, err.value.pages) == (6, ("t-a",), ("p0",))
    with pytest.raises(StaleError):
        doc.apply_batch([_text("n-1")], base_revision=3)
    # A base at the load is as good as any.
    assert doc.apply_batch(
        [{"op": "set_text_style", "text_id": "t-a", "bold": True}], base_revision=6
    ).rev == 7


# ---------------------------------------------------------------- host-assigned ids


def test_empty_ids_get_the_actor_tag_and_a_number() -> None:
    doc = _board()
    result = doc.apply_batch(
        [_text(), _stroke("mine"), _stroke(), {"op": "begin_stroke", "stroke_id": ""},
         {"op": "add_image", "image_id": "", "asset_id": "a", "width": 1, "height": 1},
         {"op": "end_stroke", "stroke_id": "$3"}],  # an agent ends the strokes it begins
        author="agent:bot#2",
    )
    assert result.ids == {0: "agent-bot-2-1", 2: "agent-bot-2-2", 3: "agent-bot-2-3",
                          4: "agent-bot-2-4"}
    page = doc.page()
    assert page.z_order[-5:] == ["agent-bot-2-1", "mine", "agent-bot-2-2", "agent-bot-2-3",
                                 "agent-bot-2-4"]
    assert page.kind_of("agent-bot-2-1") == "text" and page.kind_of("agent-bot-2-4") == "image"
    # The numbering goes on in the next batch, per actor; people share "h".
    assert doc.apply_batch([_text()], author="agent:bot#2").ids == {0: "agent-bot-2-5"}
    assert doc.apply_batch([_text()], author="agent:other#1").ids == {0: "agent-other-1-1"}
    assert doc.apply_batch([_text(), _text()], author="human").ids == {0: "h-1", 1: "h-2"}
    assert doc.apply_batch([_text()]).ids == {0: "h-3"}


def test_assigned_ids_skip_ids_in_use_in_the_batch_and_erased() -> None:
    doc = _board()
    doc.apply(AddStroke(stroke_id="h-1", points=PTS))
    # h-1 is on the page; h-2 is named later in this very batch.
    result = doc.apply_batch([_text(), _text("h-2")])
    assert result.ids == {0: "h-3"}
    doc.apply(EraseText(text_id="h-3"))
    assert doc.apply_batch([_text()]).ids == {0: "h-4"}
    # A loaded document has no counter: it still never collides.
    loaded = _clone_without_history(doc)
    assert loaded.apply_batch([_text(), _text()]).ids == {0: "h-3", 1: "h-5"}
    # With the revision log the erased id is remembered, so it is not reused either.
    kept = _clone(doc)
    assert kept.apply_batch([_text(), _text()]).ids == {0: "h-5", 1: "h-6"}


def test_a_refused_batch_uses_up_no_number() -> None:
    doc = _board()
    with pytest.raises(BatchError):
        doc.apply_batch([_text(), _text(), BAD], author=A)
    assert doc.apply_batch([_text()], author=A).ids == {0: "agent-a-1-1"}


def test_later_ops_reference_a_created_id_by_op_index() -> None:
    doc = _board()
    ops = [
        _text(),
        {"op": "set_text_style", "text_id": "$0", "bold": True},
        _stroke(),
        _stroke("explicit"),
        {"op": "move_strokes", "stroke_ids": ["$2", "$3", "s-a"], "dx": 10, "dy": 0},
        {"op": "begin_stroke", "stroke_id": ""},
        {"op": "append_points", "stroke_id": "$5", "points": WIRE_PTS},
        {"op": "end_stroke", "stroke_id": "$5"},
    ]
    sent = copy.deepcopy(ops)
    result = doc.apply_batch(ops, author=A, allow_foreign=["s-a"])
    assert ops == sent, "the caller's ops are not modified"
    assert result.ids == {0: "agent-a-1-1", 2: "agent-a-1-2", 5: "agent-a-1-3"}
    wire = [op_to_dict(op) for op in result.ops]
    assert wire[1]["text_id"] == "agent-a-1-1"
    assert wire[4]["stroke_ids"] == ["agent-a-1-2", "explicit", "s-a"]
    assert wire[6]["stroke_id"] == wire[7]["stroke_id"] == "agent-a-1-3"
    page = doc.page()
    assert page.texts["agent-a-1-1"].bold is True
    assert page.strokes["explicit"].points[0].x == 11.0
    assert page.strokes["agent-a-1-3"].open is False


@pytest.mark.parametrize(
    ("ops", "index", "message"),
    [
        ([{"op": "erase_text", "text_id": "$0"}], 0, "earlier op"),
        ([_text("n-1"), {"op": "erase_text", "text_id": "$3"}], 1, "earlier op"),
        ([{"op": "clear_page"}, {"op": "erase_text", "text_id": "$0"}], 1, "creates no object"),
        ([_text("n-1"), _text("$0")], 1, "batch reference"),
        (
            [_text("n-1"), {"op": "move_strokes", "stroke_ids": ["s-a", "$1"], "dx": 1, "dy": 1}],
            1,
            "earlier op",
        ),
        # A reference resolves to an id of another kind: the op itself refuses it.
        ([_text("n-1"), {"op": "erase_stroke", "stroke_id": "$0"}], 1, "unknown stroke"),
    ],
)
def test_bad_references_are_refused_naming_the_op(
    ops: list[dict[str, Any]], index: int, message: str
) -> None:
    doc = _board()
    before = _state(doc)
    with pytest.raises(BatchError, match=message) as err:
        doc.apply_batch(ops)
    assert err.value.index == index
    assert _state(doc) == before


def test_the_batch_author_is_stamped_on_new_objects() -> None:
    doc = _board()
    doc.apply_batch([_text("n-1"), _stroke("n-2", author=A), _text("n-3", author="")], author=A)
    page = doc.page()
    assert [page.get(oid).author for oid in ("n-1", "n-2", "n-3")] == [A, A, A]
    with pytest.raises(BatchError, match="is not the batch author") as err:
        doc.apply_batch([_text("n-4"), _text("n-5", author=B)], author=A)
    assert err.value.index == 1
    # Without a batch author each op keeps its own.
    doc.apply_batch([_text("n-6", author=B), _text("n-7")])
    assert (page := doc.page()).texts["n-6"].author == B and page.texts["n-7"].author == ""


# ---------------------------------------------------------------- allow_foreign


def test_an_agent_needs_allow_foreign_to_change_another_actors_object() -> None:
    doc = _board()
    erase_a_text = [{"op": "erase_text", "text_id": "t-b"}]  # t-b is agent A's
    before = _state(doc)
    with pytest.raises(BatchError) as err:
        doc.apply_batch(erase_a_text, author=B)
    assert err.value.index == 0
    assert err.value.foreign == ("t-b",)
    assert "allow_foreign" in str(err.value) and "t-b" in str(err.value)
    assert _state(doc) == before
    assert doc.apply_batch(erase_a_text, author=B, allow_foreign=["t-b"]).rev == 7
    assert "t-b" not in doc.page().texts


def test_every_foreign_id_is_named_at_once() -> None:
    doc = _board()
    with pytest.raises(BatchError) as err:
        doc.apply_batch(
            [
                _text("n-1"),
                {"op": "set_text_style", "text_id": "t-b", "bold": True},  # own
                {"op": "move_strokes", "stroke_ids": ["s-a", "s-b"], "dx": 1, "dy": 1},
                {"op": "transform_image", "image_id": "i-a", "x": 1, "y": 1, "width": 2,
                 "height": 2},
                {"op": "set_text_lock", "text_id": "t-a", "locked": True},
            ],
            author=A,
            allow_foreign=["i-a"],
        )
    assert err.value.index == 2
    assert err.value.foreign == ("s-a", "t-a")


def test_an_agent_changes_its_own_objects_and_what_the_batch_made_freely() -> None:
    doc = _board()
    doc.apply_batch(
        [
            {"op": "set_text_content", "text_id": "t-b", "content": "mine"},
            {"op": "move_strokes", "stroke_ids": ["s-b"], "dx": 1, "dy": 1},
            _text(),
            {"op": "erase_text", "text_id": "$2"},
            {"op": "set_background", "color": "#ffffff"},
        ],
        author=A,
    )
    assert doc.page().texts["t-b"].content == "mine"


def test_people_are_not_restricted() -> None:
    for author in ("human", "", "web-3fa9c1"):
        doc = _board()
        doc.apply_batch(
            [{"op": "erase_text", "text_id": "t-b"}, {"op": "erase_stroke", "stroke_id": "s-b"},
             {"op": "clear_page"}],
            author=author,
        )
        assert doc.page().z_order == []


def test_an_object_with_no_author_is_foreign_to_an_agent() -> None:
    doc = Document()
    doc.apply(AddText(text_id="t-anon", content="x", x=0, y=0, width=10, height=10))
    with pytest.raises(BatchError) as err:
        doc.apply_batch([{"op": "erase_text", "text_id": "t-anon"}], author=A)
    assert err.value.foreign == ("t-anon",)


def test_an_agent_clearing_the_page_must_name_everything_it_did_not_make() -> None:
    doc = _board()
    with pytest.raises(BatchError) as err:
        doc.apply_batch([{"op": "clear_page"}], author=A)
    assert err.value.foreign == (
        "t-a", "i-a", "s-a", "s-open", "sh-a", "c-a", "eq-a", "tb-a", "q-a", "sc-a", "d-a"
    )
    doc.apply_batch(
        [{"op": "clear_page"}], author=A,
        allow_foreign=["t-a", "i-a", "s-a", "s-open", "sh-a", "c-a", "eq-a", "tb-a", "q-a",
                       "sc-a", "d-a", "x"],
    )
    assert doc.page().z_order == []


# ---------------------------------------------------------------- the journal


def test_every_revision_leaves_a_record() -> None:
    doc = _board()
    doc.apply(SetBackground(color="#000000"))
    doc.apply_batch(
        [{"op": "add_page", "page_id": "p1"}, _text(), {"op": "erase_stroke", "stroke_id": "s-b"},
         _text("n-far", page_id="p1"), {"op": "clear_page", "page_id": "p1"},
         {"op": "set_text_style", "text_id": "$1", "bold": True}],
        author=A,
        note="tidy up",
    )
    changes = doc.changes_since(0)
    assert changes.revision == 8 and changes.since == 0 and changes.complete is True
    assert [r.rev for r in changes.revisions] == list(range(1, 9))
    first, background, batch = changes.revisions[0], changes.revisions[6], changes.revisions[7]
    assert first.to_dict() == {
        "rev": 1, "kind": "op", "author": "human", "note": "", "ops": 1,
        "touched": {"p0": ["t-a"]}, "pages": [],
    }
    assert background.to_dict() == {
        "rev": 7, "kind": "op", "author": "", "note": "", "ops": 1, "touched": {},
        "pages": ["p0"],
    }
    assert batch.to_dict() == {
        "rev": 8, "kind": "batch", "author": A, "note": "tidy up", "ops": 6,
        "touched": {"p0": ["agent-a-1-1", "s-b"], "p1": ["n-far"]}, "pages": ["p1"],
    }
    since = doc.changes_since(6)
    assert [r.rev for r in since.revisions] == [7, 8]
    assert since.touched() == {"p0": ("agent-a-1-1", "s-b"), "p1": ("n-far",)}
    assert since.pages() == ("p0", "p1")
    assert doc.changes_since(8).revisions == () and doc.changes_since(8).complete
    ahead = doc.changes_since(9)
    assert ahead.revisions == () and ahead.complete is False and ahead.revision == 8


def test_a_refused_op_or_batch_leaves_no_record() -> None:
    doc = _board()
    with pytest.raises(DocumentError):
        doc.apply_dict(BAD)
    with pytest.raises(BatchError):
        doc.apply_batch([_text("n-1"), BAD])
    assert doc.changes_since(6).revisions == ()


def test_the_journal_starts_at_load_without_a_saved_log() -> None:
    doc = _board()
    doc.apply_batch([_text("n-1")], author=A, note="one")
    saved = doc.to_dict()
    assert sorted(saved) == [
        "active_page_id", "history", "page_order", "pages", "records", "revision", "schema", "units"
    ]
    assert len(saved["history"]) == 7  # the batch is one record like any other
    del saved["history"]
    loaded = Document.from_dict(json.loads(json.dumps(saved)))
    assert loaded.revision == 7
    before = loaded.changes_since(0)
    assert before.revisions == () and before.complete is False
    assert loaded.changes_since(7).complete is True
    loaded.apply_batch([_text("n-2")])
    after = loaded.changes_since(7)
    assert [r.rev for r in after.revisions] == [8] and after.complete
    assert loaded.changes_since(2).complete is False


def test_a_replayed_v0_log_is_not_this_hosts_history() -> None:
    fixture = Path(__file__).parent / "fixtures" / "v0_interleaved.json"
    doc = Document.from_json(fixture.read_text(encoding="utf-8"))
    assert doc.revision > 0
    assert doc.changes_since(0).revisions == ()
    assert doc.changes_since(0).complete is False
    assert doc.changes_since(doc.revision).complete is True


def test_the_journal_is_bounded_and_says_when_it_was_trimmed() -> None:
    history = History(limit=3)
    for rev in range(1, 6):
        history.record(make_revision(rev, "op", [OpIds(page_id="p0", targets=(f"o{rev}",))]))
    kept = history.since(2, current=5)
    assert [r.rev for r in kept.revisions] == [3, 4, 5] and kept.complete is True
    older = history.since(0, current=5)
    assert [r.rev for r in older.revisions] == [3, 4, 5] and older.complete is False
    assert [r.rev for r in history.since(4, current=5).revisions] == [5]
    # The index is not trimmed: the rebase check stays exact.
    assert history.last_touched("p0", "o1") == 1
    assert history.changed_since(0, [OpIds(page_id="p0", targets=("o1", "o5", "new"))]) == (
        ("o1", "o5"),
        (),
    )


def test_saved_document_after_batches_still_validates() -> None:
    jsonschema = pytest.importorskip("jsonschema")
    referencing = pytest.importorskip("referencing")
    doc = _board()
    doc.apply_batch([_text(), _stroke(), {"op": "move_strokes", "stroke_ids": ["$1"], "dx": 1,
                                         "dy": 1}], author=A)
    registry: Any = referencing.Registry().with_resources(
        (uri, referencing.Resource.from_contents(schema)) for uri, schema in all_schemas().items()
    )
    validator = jsonschema.Draft202012Validator(load_schema(DOCUMENT_SCHEMA), registry=registry)
    assert [e.message for e in validator.iter_errors(doc.to_dict())] == []


# ---------------------------------------------------------------- the session


def _session() -> tuple[SketchSession, list[dict[str, Any]]]:
    session = SketchSession(_board())
    seen: list[dict[str, Any]] = []
    session.subscribe(seen.append)
    return session, seen


def test_one_broadcast_per_batch() -> None:
    session, seen = _session()
    result = session.apply_batch(
        [_text(), {"op": "set_text_style", "text_id": "$0", "bold": True}, _stroke("n-s")],
        base_revision=6,
        idempotency_key="k1",
        author=A,
        note="three ops",
    )
    assert result == {"rev": 7, "ids": {"0": "agent-a-1-1"}, "applied": 3}
    assert len(seen) == 1
    message = seen[0]
    assert set(message) == {"type", "rev", "author", "note", "ops"}
    assert (message["type"], message["rev"], message["author"], message["note"]) == (
        "batch", 7, A, "three ops",
    )
    # The ops go out resolved: every client applies the same thing.
    assert [op["op"] for op in message["ops"]] == ["add_text", "set_text_style", "add_stroke"]
    assert message["ops"][0]["text_id"] == message["ops"][1]["text_id"] == "agent-a-1-1"
    assert message["ops"][0]["author"] == message["ops"][2]["author"] == A
    replayed = _board()
    for op in message["ops"]:
        replayed.apply_dict(op)
    assert replayed.to_dict()["pages"] == session.document.to_dict()["pages"]
    # A single op still goes out as an op.
    session.apply(SetTextStyle(text_id="t-a", bold=True))
    assert [m["type"] for m in seen] == ["batch", "op"] and seen[1]["rev"] == 8


def test_a_refused_batch_broadcasts_nothing() -> None:
    session, seen = _session()
    changes: list[dict[str, Any]] = []
    session.on_change(changes.append)
    with pytest.raises(BatchError):
        session.apply_batch([_text("n-1"), BAD])
    with pytest.raises(StaleError):
        session.apply_batch([_text("n-1")], base_revision=99)
    assert seen == [] and changes == []
    assert session.document.revision == 6


def test_the_sender_can_be_left_out_of_the_broadcast() -> None:
    session, seen = _session()
    other: list[dict[str, Any]] = []
    session.subscribe(other.append)
    session.apply_batch([_text("n-1")], exclude=seen.append)  # a different bound method
    assert len(seen) == 1
    mine = other.append
    session.subscribe(mine)
    session.apply_batch([_text("n-2")], exclude=mine)
    assert [m["rev"] for m in seen] == [7, 8]


def test_apply_many_dicts_is_atomic_and_one_revision() -> None:
    session, seen = _session()
    with pytest.raises(BatchError) as err:
        session.apply_many_dicts([_text("n-1"), _text("n-2"), BAD])
    assert err.value.index == 2
    assert seen == [] and session.document.revision == 6
    assert "n-1" not in session.document.page().texts
    message = session.apply_many_dicts(
        [
            {"op": "begin_stroke", "stroke_id": "b1", "author": "pc"},
            {"op": "append_points", "stroke_id": "b1", "points": WIRE_PTS},
            {"op": "end_stroke", "stroke_id": "b1"},
        ]
    )
    assert message["type"] == "ops" and message["rev"] == 7 and len(message["ops"]) == 3
    assert [m["type"] for m in seen] == ["batch"]
    assert seen[0]["ops"] == message["ops"] and seen[0]["author"] == ""
    assert session.document.page().strokes["b1"].author == "pc"
    assert session.apply_many_dicts([]) == {"type": "ops", "rev": 7, "ops": []}


def test_same_idempotency_key_twice_returns_the_first_result_and_applies_once() -> None:
    session, seen = _session()
    kwargs: dict[str, Any] = {"base_revision": 6, "idempotency_key": "k1", "author": A,
                              "note": "once"}
    first = session.apply_batch([_text(), _stroke()], **kwargs)
    session.apply(SetTextStyle(text_id="t-a", bold=True))
    again = session.apply_batch([_text(), _stroke()], **kwargs)
    assert again == first == {"rev": 7, "ids": {"0": "agent-a-1-1", "1": "agent-a-1-2"},
                              "applied": 2}
    assert session.document.revision == 8
    assert [m["type"] for m in seen] == ["batch", "op"]
    assert len(session.document.page().texts) == 3
    # The remembered result is the caller's to change.
    again["ids"]["0"] = "tampered"
    assert session.apply_batch([_text(), _stroke()], **kwargs) == first


def test_same_key_with_another_body_is_a_conflict_naming_the_key() -> None:
    session, seen = _session()
    session.apply_batch([_text()], base_revision=6, idempotency_key="k1", author=A)
    for changed in (
        {"ops": [_text(content="other")]},
        {"base_revision": 7},
        {"author": B},
        {"note": "other"},
        {"allow_foreign": ["t-a"]},
    ):
        kwargs: dict[str, Any] = {"ops": [_text()], "base_revision": 6, "author": A, **changed}
        ops = kwargs.pop("ops")
        with pytest.raises(IdempotencyConflict) as err:
            session.apply_batch(ops, idempotency_key="k1", **kwargs)
        assert err.value.key == "k1" and "'k1'" in str(err.value)
    assert session.document.revision == 7 and len(seen) == 1
    # Another key is another batch.
    assert session.apply_batch([_text()], base_revision=7, idempotency_key="k2")["rev"] == 8


def test_a_refused_batch_is_not_remembered_so_the_key_can_retry() -> None:
    session, _seen = _session()
    session.apply(SetTextStyle(text_id="t-a", bold=True))
    edit = [{"op": "set_text_style", "text_id": "t-a", "italic": True}]
    with pytest.raises(StaleError) as err:
        session.apply_batch(edit, base_revision=6, idempotency_key="k1")
    # Read again, retry under the same key with the new base.
    result = session.apply_batch(edit, base_revision=err.value.revision, idempotency_key="k1")
    assert result["rev"] == 8
    assert session.apply_batch(edit, base_revision=7, idempotency_key="k1") == result


def test_the_idempotency_cache_is_a_bounded_lru(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session_mod, "IDEMPOTENCY_KEYS", 3)
    session, _seen = _session()
    results = {
        key: session.apply_batch([_text(f"n-{key}")], idempotency_key=key)
        for key in ("k1", "k2", "k3")
    }
    # Using k1 again makes k2 the oldest; k4 pushes k2 out.
    assert session.apply_batch([_text("n-k1")], idempotency_key="k1") == results["k1"]
    session.apply_batch([_text("n-k4")], idempotency_key="k4")
    assert session.apply_batch([_text("n-k3")], idempotency_key="k3") == results["k3"]
    with pytest.raises(BatchError, match="'n-k2' already exists"):
        session.apply_batch([_text("n-k2")], idempotency_key="k2")
    assert session.document.revision == 10


def test_opening_another_document_forgets_the_keys() -> None:
    session, _seen = _session()
    session.apply_batch([_text("n-1")], idempotency_key="k1")
    session.replace_document(Document())
    assert session.apply_batch([_text("n-1")], idempotency_key="k1")["rev"] == 1


def test_change_listeners_run_after_the_write_lock_is_released() -> None:
    session, _seen = _session()
    reads: list[int] = []

    def on_change(_message: dict[str, Any]) -> None:
        # Another thread can read the session: the writer no longer holds the lock.
        reader = threading.Thread(target=lambda: reads.append(session.snapshot_message()["rev"]))
        reader.start()
        reader.join(5)
        assert not reader.is_alive(), "the write lock was still held"

    session.on_change(on_change)
    session.apply(SetTextStyle(text_id="t-a", bold=True))
    session.apply_dict({"op": "set_text_style", "text_id": "t-a", "italic": True})
    session.apply_many_dicts([_text("n-1")])
    session.apply_batch([_text("n-2")])
    assert reads == [7, 8, 9, 10]


def test_broadcast_listeners_run_under_the_write_lock() -> None:
    session, _seen = _session()
    blocked: list[bool] = []

    def listener(_message: dict[str, Any]) -> None:
        reader = threading.Thread(target=session.snapshot_message)
        reader.start()
        reader.join(0.2)
        blocked.append(reader.is_alive())

    session.subscribe(listener)
    session.apply(SetTextStyle(text_id="t-a", bold=True))
    session.apply_batch([_text("n-1")])
    assert blocked == [True, True]


def test_a_dead_listener_does_not_undo_or_hide_a_commit() -> None:
    session = SketchSession(_board())
    seen: list[dict[str, Any]] = []

    def dead(_message: dict[str, Any]) -> None:
        raise RuntimeError("event loop is closed")

    session.subscribe(dead)
    session.subscribe(seen.append)
    assert session.apply_batch([_text("n-1")])["rev"] == 7
    session.apply(SetTextStyle(text_id="t-a", bold=True))
    assert [m["rev"] for m in seen] == [7, 8]


def test_attach_hands_over_the_snapshot_the_listener_starts_from() -> None:
    session = SketchSession(_board())
    seen: list[dict[str, Any]] = []
    snapshot = session.attach(seen.append)
    assert snapshot["type"] == "snapshot" and snapshot["rev"] == 6
    session.apply_batch([_text("n-1")])
    assert [m["rev"] for m in seen] == [7]


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        ({"ops": [_text("n-1")], "idempotency_key": "k"}, "base_revision"),
        ({"base_revision": True, "ops": [_text("n-1")], "idempotency_key": "k"}, "base_revision"),
        ({"base_revision": "6", "ops": [_text("n-1")], "idempotency_key": "k"}, "base_revision"),
        ({"base_revision": 6, "ops": [_text("n-1")]}, "idempotency_key"),
        ({"base_revision": 6, "ops": [_text("n-1")], "idempotency_key": " "}, "idempotency_key"),
        ({"base_revision": 6, "ops": [], "idempotency_key": "k"}, "non-empty list"),
        ({"base_revision": 6, "ops": {"op": "clear_page"}, "idempotency_key": "k"}, "non-empty"),
        ({"base_revision": 6, "ops": [_text("n-1")], "idempotency_key": "k", "author": 3},
         "author and note"),
        ({"base_revision": 6, "ops": [_text("n-1")], "idempotency_key": "k",
          "author": "agent:" + "x" * 120}, "at most 120"),
        ({"base_revision": 6, "ops": [_text("n-1")], "idempotency_key": "k",
          "allow_foreign": "t-a"}, "allow_foreign"),
        ({"base_revision": 6, "ops": [_text("n-1")], "idempotency_key": "k",
          "allow_foreign": [1]}, "allow_foreign"),
        ({"base_revision": 6, "ops": [_text("n-1")], "idempotency_key": "k",
          "allow_foriegn": ["t-a"]}, "unknown batch field"),
    ],
)
def test_a_malformed_batch_body_is_refused(payload: dict[str, Any], message: str) -> None:
    session, seen = _session()
    with pytest.raises(BatchError, match=message) as err:
        session.apply_batch_payload(payload)
    assert err.value.index is None
    assert error_response(err.value)[0] == 400
    assert seen == [] and session.document.revision == 6


def test_a_batch_body_names_the_op_that_is_not_an_object() -> None:
    session, _seen = _session()
    with pytest.raises(BatchError, match="each op must be an object") as err:
        session.apply_batch_payload(
            {"base_revision": 6, "ops": [_text("n-1"), "clear_page"], "idempotency_key": "k"}
        )
    assert err.value.index == 1


# ---------------------------------------------------------------- HTTP, WebSocket, schema


def _batch_validator(definition: str | None = None) -> Any:
    jsonschema = pytest.importorskip("jsonschema")
    referencing = pytest.importorskip("referencing")
    registry: Any = referencing.Registry().with_resources(
        (uri, referencing.Resource.from_contents(schema)) for uri, schema in all_schemas().items()
    )
    root = load_schema(BATCH_SCHEMA)
    jsonschema.Draft202012Validator.check_schema(root)
    schema = root if definition is None else {"$ref": f"{root['$id']}#/$defs/{definition}"}
    return jsonschema.Draft202012Validator(schema, registry=registry)


def _valid(instance: object, definition: str | None = None) -> list[str]:
    return [e.message for e in _batch_validator(definition).iter_errors(instance)]


def _body(ops: list[dict[str, Any]], key: str, base: int = 6, **fields: Any) -> dict[str, Any]:
    return {"base_revision": base, "ops": ops, "idempotency_key": key, **fields}


@pytest.fixture
def host(tmp_path: Path) -> Any:
    with LiveHost(tmp_path / "root", document=_board()) as live:
        yield live


def test_post_api_ops_commits_a_batch(host: LiveHost) -> None:
    seen: list[dict[str, Any]] = []
    host.session.subscribe(seen.append)
    body = _body(
        [_text(), {"op": "set_text_style", "text_id": "$0", "bold": True}, _stroke("n-s")],
        "k1",
        author=A,
        note="from HTTP",
    )
    assert _valid(body) == []
    status, result = host.post("/api/ops", body)
    assert (status, result) == (200, {"rev": 7, "ids": {"0": "agent-a-1-1"}, "applied": 3})
    assert _valid(result, "result") == []
    assert len(seen) == 1 and _valid(seen[0], "broadcast") == []
    _, snapshot = host.get("/api/snapshot")
    assert snapshot["rev"] == 7
    assert snapshot["document"]["pages"]["p0"]["texts"]["agent-a-1-1"]["bold"] is True
    # The same request again: the first answer, nothing applied.
    assert host.post("/api/ops", body) == (200, result)
    assert host.session.document.revision == 7 and len(seen) == 1


def test_post_api_ops_refusals(host: LiveHost) -> None:
    host.session.apply(SetTextStyle(text_id="t-a", bold=True))
    edit = [{"op": "set_text_style", "text_id": "t-a", "italic": True}]

    status, stale = host.post("/api/ops", _body(edit, "k-stale"))
    assert status == 409
    assert stale == {"error": "stale", "revision": 7, "changed": ["t-a"], "pages": [],
                     "message": "changed since revision 6: t-a"}
    assert _valid(stale, "stale") == []

    status, bad = host.post("/api/ops", _body([_text("n-1"), _text("n-2"), BAD], "k-bad", base=7))
    assert status == 400 and bad["index"] == 2 and "no-such-text" in bad["error"]
    assert _valid(bad, "refusal") == []

    status, foreign = host.post("/api/ops", _body(edit, "k-foreign", base=7, author=B))
    assert status == 400 and foreign["index"] == 0 and foreign["foreign"] == ["t-a"]
    assert _valid(foreign, "refusal") == []

    status, malformed = host.post("/api/ops", {"ops": edit, "idempotency_key": "k"})
    assert status == 400 and "base_revision" in malformed["error"] and "index" not in malformed
    assert _valid(malformed, "refusal") == []

    assert host.post("/api/ops", _body(edit, "k-ok", base=7))[0] == 200
    status, conflict = host.post("/api/ops", _body([_text("n-9")], "k-ok", base=8))
    assert status == 409
    assert conflict["error"] == "idempotency_conflict" and conflict["idempotency_key"] == "k-ok"
    assert _valid(conflict, "idempotency_conflict") == []

    # Nothing but the one good batch landed.
    assert host.session.document.revision == 8
    assert "n-1" not in host.session.document.page().texts


def test_post_api_ops_rejects_a_body_that_is_not_json(host: LiveHost) -> None:
    from urllib.error import HTTPError
    from urllib.request import ProxyHandler, Request, build_opener

    request = Request(
        f"http://127.0.0.1:{host.http_port}/api/ops",
        data=b"{not json",
        headers={"Content-Type": "application/json", **host.credentials(None)},
        method="POST",
    )
    with pytest.raises(HTTPError) as err:
        build_opener(ProxyHandler({})).open(request, timeout=5)
    assert err.value.code == 400
    assert json.loads(err.value.read()) == {"error": "invalid JSON"}


def test_post_api_op_still_takes_one_op(host: LiveHost) -> None:
    status, message = host.post("/api/op", _text("n-1"))
    assert status == 200 and message["type"] == "op" and message["rev"] == 7
    status, refused = host.post("/api/op", BAD)
    assert status == 400 and "index" not in refused


def test_ws_ops_message_is_atomic_and_one_batch_broadcast(host: LiveHost) -> None:
    with host.ws() as sender, host.ws() as watcher:
        assert sender.snapshot["rev"] == watcher.snapshot["rev"] == 6
        sender.send({"type": "ops", "ops": [_text("n-1"), _text("n-2"), BAD]})
        error = sender.recv()
        assert error["type"] == "error" and error["status"] == 400 and error["index"] == 2
        assert error["message"] == error["error"] and "no-such-text" in error["message"]
        assert _valid(error, "ws_error") == []
        assert host.session.document.revision == 6
        assert "n-1" not in host.session.document.page().texts

        sender.send({"type": "ops", "ops": [_text("n-1"), _text("n-2")]})
        # A single op afterwards proves the watcher got nothing from the refused message.
        sender.send({"type": "op", "op": _text("n-3")})
        first, second = watcher.recv(), watcher.recv()
        assert (first["type"], first["rev"], len(first["ops"])) == ("batch", 7, 2)
        assert _valid(first, "broadcast") == []
        assert (second["type"], second["rev"]) == ("op", 8)
        assert host.session.document.revision == 8


def test_ws_batch_message_gets_the_broadcast_then_its_result(host: LiveHost) -> None:
    body = _body([_text(), _stroke("n-s")], "k-ws", author=A, note="from WS")
    with host.ws(actor=A) as sender, host.ws() as watcher:
        sender.send({"type": "batch", **body})
        broadcast, result = sender.recv(), sender.recv()
        assert broadcast["type"] == "batch" and broadcast["rev"] == 7
        assert broadcast == watcher.recv()
        assert result == {"type": "batch_result", "idempotency_key": "k-ws", "rev": 7,
                          "ids": {"0": "agent-a-1-1"}, "applied": 2}
        assert _valid(result, "ws_result") == []
        # Stale, over the WebSocket: the HTTP body, as an error message.
        host.session.apply(SetTextStyle(text_id="t-a", bold=True))
        assert watcher.recv()["rev"] == 8 and sender.recv()["rev"] == 8
        sender.send({"type": "batch", **_body(
            [{"op": "erase_text", "text_id": "t-a"}], "k-stale", base=7)})
        stale = sender.recv()
        assert stale["type"] == "error" and stale["status"] == 409 and stale["error"] == "stale"
        assert (stale["revision"], stale["changed"], stale["idempotency_key"]) == (
            8, ["t-a"], "k-stale",
        )
        assert _valid(stale, "ws_error") == []


def _run_over_http(host: LiveHost, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    return host.post("/api/ops", body)


def _run_over_ws(host: LiveHost, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    author = body.get("author")
    with host.ws(actor=author if isinstance(author, str) and is_agent(author) else None) as client:
        client.send({"type": "batch", **body})
        reply = client.recv_until(lambda m: m["type"] in ("batch_result", "error"))[-1]
    if reply["type"] == "batch_result":
        return 200, {k: v for k, v in reply.items() if k not in ("type", "idempotency_key")}
    status = reply["status"]
    return status, {
        k: v for k, v in reply.items() if k not in ("type", "status", "idempotency_key")
        and not (k == "message" and status == 400)
    }


WS_HTTP_CASES: list[tuple[str, dict[str, Any]]] = [
    ("commit", _body([_text(), {"op": "set_text_style", "text_id": "$0", "bold": True},
                      _stroke(), _stroke("n-s"),
                      {"op": "move_strokes", "stroke_ids": ["$2", "n-s"], "dx": 3, "dy": 4}],
                     "c1", author=A, note="same on both")),
    ("bad op", _body([_text("n-1"), BAD], "c2")),
    ("stale", _body([{"op": "erase_text", "text_id": "t-a"}], "c3", base=2)),
    ("ahead", _body([_text("n-1")], "c4", base=60)),
    ("foreign", _body([{"op": "erase_text", "text_id": "t-a"}], "c5", base=7, author=B)),
    ("allowed", _body([{"op": "erase_text", "text_id": "t-a"}], "c6", base=7, author=B,
                      allow_foreign=["t-a"])),
    ("malformed", {"ops": [_text("n-1")], "idempotency_key": "c7"}),
    ("unknown field", {**_body([_text("n-1")], "c8"), "extra": 1}),
]


@pytest.mark.parametrize(("label", "body"), WS_HTTP_CASES, ids=[c[0] for c in WS_HTTP_CASES])
def test_ws_and_http_paths_agree(tmp_path: Path, label: str, body: dict[str, Any]) -> None:
    def board() -> Document:
        doc = _board()
        doc.apply(SetTextStyle(text_id="t-a", bold=True))  # revision 7: bases 2 and 6 are behind
        return doc

    with LiveHost(tmp_path / "http", document=board(), ws=False) as over_http:
        http_answer = _run_over_http(over_http, body)
        http_state = over_http.session.document.to_dict()
    with LiveHost(tmp_path / "ws", document=board()) as over_ws:
        ws_answer = _run_over_ws(over_ws, body)
        ws_state = over_ws.session.document.to_dict()
    assert ws_answer == http_answer, label
    assert ws_state == http_state, label
    expected = {"commit": 200, "bad op": 400, "stale": 409, "ahead": 409, "foreign": 400,
                "allowed": 200, "malformed": 400, "unknown field": 400}
    assert http_answer[0] == expected[label]
    assert http_state["revision"] == (8 if expected[label] == 200 else 7)


def test_batch_schema_ships_and_its_examples_validate() -> None:
    root = load_schema(BATCH_SCHEMA)
    assert root["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert root["$id"] in all_schemas()
    for name, definition in root["$defs"].items():
        for example in definition.get("examples", []):
            assert _valid(example, name) == [], (name, example)
    examples = root["$defs"]["request"]["examples"]
    assert len(examples) >= 2
    for example in examples:
        assert _valid(example) == []
    # The first example really runs, ids and references included.
    doc = Document()
    doc.apply(AddText(text_id="t-question", content="?", x=0, y=0, width=9, height=9))
    for _ in range(40):
        doc.apply(SetTextStyle(text_id="t-question", bold=True))
    first = examples[0]
    result = doc.apply_batch(first["ops"], base_revision=first["base_revision"],
                             author=first["author"], note=first["note"])
    assert result.ids == {0: "agent-bot-2-1"}
    second = examples[1]
    doc.apply_batch(second["ops"], base_revision=doc.revision, author=second["author"],
                    allow_foreign=second["allow_foreign"])
    assert doc.page().texts["t-question"].content == "Answered below."


def test_batch_schema_names_every_creating_op_and_its_id_field() -> None:
    branches = load_schema(BATCH_SCHEMA)["$defs"]["host_assigned"]["oneOf"]
    in_schema: dict[str, str] = {}
    for branch in branches:
        (id_field,) = branch["required"]
        assert branch["properties"][id_field] == {"const": ""}
        op = branch["properties"]["op"]
        for kind in op.get("enum", [op.get("const")]):
            in_schema[kind] = id_field
    in_code = {kind: cls.footprint.creates or cls.footprint.assigns
               for kind, cls in REGISTRY.items()
               if cls.footprint.creates or cls.footprint.assigns}
    assert in_schema == in_code


@pytest.mark.parametrize(
    "bad",
    [
        {"ops": [_text("n-1")], "idempotency_key": "k"},
        {"base_revision": 1, "ops": [_text("n-1")]},
        {"base_revision": 1, "ops": [], "idempotency_key": "k"},
        {"base_revision": -1, "ops": [_text("n-1")], "idempotency_key": "k"},
        {"base_revision": 1, "ops": [_text("n-1")], "idempotency_key": ""},
        {"base_revision": 1, "ops": [_text("n-1")], "idempotency_key": "k", "note": "a\nb"},
        {"base_revision": 1, "ops": [_text("n-1")], "idempotency_key": "k", "note": "n" * 201},
        {"base_revision": 1, "ops": [_text("n-1")], "idempotency_key": "k", "author": "a" * 121},
        {"base_revision": 1, "ops": [_text("n-1")], "idempotency_key": "k" * 201},
        {"base_revision": 1, "ops": [_text("n-1")], "idempotency_key": "k", "extra": 1},
        {"base_revision": 1, "ops": [_text("n-1")], "idempotency_key": "k", "allow_foreign": "t"},
        {"base_revision": 1, "ops": [{"op": "warp"}], "idempotency_key": "k"},
        # "" is only for the id of a new object.
        {"base_revision": 1, "ops": [{"op": "erase_text", "text_id": ""}], "idempotency_key": "k"},
        {"base_revision": 1, "ops": [{"op": "add_text", "text_id": "t", "width": 0, "height": 1}],
         "idempotency_key": "k"},
    ],
)
def test_batch_schema_and_the_host_refuse_the_same_bodies(bad: dict[str, Any]) -> None:
    assert _valid(bad)
    session = SketchSession(_board())
    with pytest.raises(DocumentError):
        session.apply_batch_payload(bad)


def test_revision_records_validate_against_the_schema() -> None:
    doc = _board()
    doc.apply(SetBackground(color="#000000"))
    doc.apply_batch(
        [{"op": "add_page", "page_id": "p1"}, _text(), {"op": "clear_page", "page_id": "p1"}],
        author=A,
        note="n",
    )
    changes = doc.changes_since(0).to_dict()
    assert _valid(changes, "changes") == []
    assert all(_valid(record, "revision") == [] for record in changes["revisions"])
    assert _valid({**changes, "revisions": [{"rev": 1}]}, "changes")


# ---------------------------------------------------------------- a real board


def test_real_board_takes_a_forty_object_agent_batch_or_none_of_it(real_board: Path) -> None:
    doc = Document.from_json(real_board.read_text(encoding="utf-8"))
    page = doc.page()
    objects, base = len(page.z_order), doc.revision
    before = _state(doc)
    author = "agent:bot#2"
    ops: list[dict[str, Any]] = []
    for i in range(20):
        ops.append(_text(content=f"note {i}", x=40.0 * i, y=2000.0))
        ops.append(_stroke(points=[[40.0 * i, 2040, 0, 0.5], [40.0 * i + 30, 2040, 1, 0.5]]))
    ops.append({"op": "move_strokes", "stroke_ids": ["$1", "$3"], "dx": 0, "dy": 5})

    # One bad op at the end: the board is byte-identical afterwards.
    with pytest.raises(BatchError) as err:
        doc.apply_batch([*ops, BAD], base_revision=base, author=author)
    assert err.value.index == len(ops)
    assert _state(doc) == before

    result = doc.apply_batch(ops, base_revision=base, author=author, note="forty objects")
    assert result.rev == base + 1 and len(result.ids) == 40
    assert len(set(result.ids.values())) == 40
    assert all(obj_id.startswith("agent-bot-2-") for obj_id in result.ids.values())
    page = doc.page()
    assert len(page.z_order) == objects + 40
    assert page.z_order[-40:] == [result.ids[i] for i in range(40)]
    record = doc.changes_since(base).revisions[0]
    assert (record.author, record.note, record.ops) == (author, "forty objects", 41)
    assert set(record.touched["p0"]) == set(result.ids.values())

    # The board's own objects are the person's: the agent may not touch one unasked.
    theirs = next(oid for oid in page.z_order if oid not in result.ids.values())
    kind = page.kind_of(theirs)
    erase = {"op": f"erase_{kind}", f"{kind}_id": theirs}
    with pytest.raises(BatchError) as err:
        doc.apply_batch([erase], base_revision=doc.revision, author=author)
    assert err.value.foreign == (theirs,)
    doc.apply_batch([erase], base_revision=doc.revision, author=author, allow_foreign=[theirs])
    assert doc.page().get(theirs) is None
    # Saved again, it is still a v1 document: state plus the revision log.
    saved = json.loads(doc.to_json())
    assert sorted(saved) == [
        "active_page_id", "history", "pages", "records", "revision", "schema", "units"
    ]
    assert Document.from_dict(saved).to_dict() == doc.to_dict()
