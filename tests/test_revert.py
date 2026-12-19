"""Rolling one revision back as a new revision (ADR 0016 A2, spec 2.0).

``Document.revert_batch`` undoes exactly what one recorded revision did and
nothing else: later ink stays. It refuses, naming what stands in the way, when
a later revision changed the same objects, when the records are gone, and when
the revision was already rolled back. An agent rolls back its own revisions;
another actor's needs ``allow_foreign``. The same over HTTP
(``POST /api/revert``) and through the agent tools (``revert``: on a board file
here, on a live host in ``agent/test_revert_tool.py``).
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from apeSketch.agent import bodies
from apeSketch.agent.local import LocalBackend
from apeSketch.document import Document
from apeSketch.errors import BatchError, RevertError, StaleError
from apeSketch.ops import AppendPoints, BeginStroke, EndStroke, op_from_dict, op_to_dict
from apeSketch.revert import RemoveObject, RestoreBackground, RestoreObject, RestoreParts
from apeSketch.types import InkPoint
from livehost import LiveHost
from revkit import HUMAN, SCENARIOS, A, B, board, board_state, page_state, shape, stroke, text

INK = (InkPoint(1.0, 2.0, 0.0, 0.5), InkPoint(30.0, 40.0, 16.0, 0.5))


def _draw(doc: Document, stroke_id: str) -> int:
    doc.apply(BeginStroke(stroke_id=stroke_id, author=HUMAN))
    doc.apply(AppendPoints(stroke_id=stroke_id, points=INK))
    doc.apply(EndStroke(stroke_id=stroke_id))
    return doc.revision


def _agent_batch(doc: Document, author: str = A) -> int:
    """An agent's batch on :func:`board`: a new text and shape, an edit and an erase."""
    return doc.apply_batch(
        [
            text("a-note", "agent note", 500),
            shape("a-card", 900),
            {"op": "set_text_content", "text_id": "t1", "content": "agent was here"},
            {"op": "erase_stroke", "stroke_id": "s2"},
        ],
        author=author,
        note="agent work",
        allow_foreign=["t1", "s2"],
    ).rev


def _refusal(doc: Document, rev: int, **kwargs: Any) -> RevertError:
    """The refusal of ``revert_batch``, having checked that nothing changed."""
    state, revision = doc.to_dict(), doc.revision
    with pytest.raises(RevertError) as caught:
        doc.revert_batch(rev, **kwargs)
    assert doc.revision == revision and doc.to_dict() == state
    return caught.value


# ---------------------------------------------------------------- what a rollback does


def test_reverting_an_agent_batch_leaves_later_human_ink() -> None:
    doc = board()
    before = page_state(doc.page())
    rev = _agent_batch(doc)
    _draw(doc, "ink-1")
    doc.apply(op_from_dict(stroke("ink-2", 400, author=HUMAN)))
    ink = {sid: doc.page().strokes[sid].to_dict() for sid in ("ink-1", "ink-2")}

    result = doc.revert_batch(rev, author=HUMAN)

    page = doc.page()
    assert {sid: page.strokes[sid].to_dict() for sid in ink} == ink  # not a point moved
    assert page.z_order[-2:] == ["ink-1", "ink-2"]
    assert page.get("a-note") is None and page.get("a-card") is None
    assert page.texts["t1"].content == "first"
    assert "s2" in page.strokes
    # Apart from the ink drawn since, the page is the one the batch found.
    for sid in ink:
        page.remove(sid)
    assert page_state(page) == before
    assert result.reverted == rev and result.rev == doc.revision


def test_the_rollback_is_a_new_revision_and_history_is_not_rewritten() -> None:
    doc = board()
    rev = _agent_batch(doc)
    at = doc.revision
    result = doc.revert_batch(rev, author=HUMAN, note="not what I asked")
    made = result.revision
    assert made.rev == at + 1 == doc.revision
    assert made.kind == "batch" and made.author == HUMAN
    assert made.note == f"revert r{rev}: not what I asked"
    assert made.reverts == rev and made.ops == len(result.ops) == 4
    assert set(made.touched["p0"]) == {"a-note", "a-card", "t1", "s2"}
    journal = doc.changes_since(0).revisions
    assert [r.rev for r in journal] == list(range(1, at + 2))  # the batch is still there
    assert journal[-1].to_dict()["reverts"] == rev
    assert "reverts" not in journal[rev - 1].to_dict()
    assert doc.revert_batch(doc.apply_batch([text("x")]).rev).revision.note.startswith("revert r")


def test_an_erased_object_comes_back_where_it_was_with_its_author() -> None:
    doc = Document()
    doc.apply_batch([text("a-1", "one"), text("a-2", "two"), text("a-3", "three")], author=A)
    order = list(doc.page().z_order)
    was = doc.page().texts["a-2"].to_dict()
    erased = doc.apply_batch([{"op": "erase_text", "text_id": "a-2"}], author=HUMAN).rev
    _draw(doc, "ink-1")
    doc.revert_batch(erased, author=HUMAN)
    page = doc.page()
    assert page.z_order == [*order, "ink-1"]  # between its neighbours, under the later ink
    assert page.texts["a-2"].to_dict() == was  # the agent's object, the agent's author
    assert page.texts["a-2"].author == A
    assert [obj.z for obj in page.objects()] == sorted(obj.z for obj in page.objects())
    assert "a-2" not in page.erased  # it is back: nothing left to restore


def test_a_stroke_drawn_live_is_rolled_back_by_the_revision_that_ended_it() -> None:
    doc = board()
    before = page_state(doc.page())
    end = _draw(doc, "ink-1")
    assert _refusal(doc, end - 1).reason == "no_records"  # an append_points
    doc.revert_batch(end, author=HUMAN)
    assert page_state(doc.page()) == before


def test_rolling_back_takes_what_was_created_out_of_frames_and_frees_connectors() -> None:
    doc = board()
    rev = doc.apply_batch([shape("a-card", 900)], author=A).rev
    doc.apply_batch(
        [
            {"op": "set_frame", "frame_id": "f1", "add": ["a-card"]},
            {
                "op": "add_connector",
                "connector_id": "k2",
                "start": {"x": 0, "y": 0},
                "end": {"object_id": "a-card", "side": "top", "anchor": 0.5},
            },
        ],
        author=HUMAN,
    )
    # The frame was changed since (it adopted the card): a conflict, like any later edit.
    assert _refusal(doc, rev, author=A).changed == ("a-card",)

    doc = board()
    rev = doc.apply_batch([shape("a-card", 900)], author=A).rev
    doc.apply_batch(
        [
            {
                "op": "add_connector",
                "connector_id": "k2",
                "start": {"x": 0, "y": 0},
                "end": {"object_id": "a-card", "side": "top", "anchor": 0.5},
            }
        ],
        author=HUMAN,
    )
    tip = doc.page().connectors["k2"].to_dict()["end"]
    result = doc.revert_batch(rev, author=A)
    # The person's connector stays, its end free where it pointed (as when a shape is erased).
    end = doc.page().connectors["k2"].to_dict()["end"]
    assert "object_id" not in end and "object_id" in tip
    assert "k2" in result.revision.touched["p0"]
    # And rolling the rollback back binds it again.
    doc.revert_batch(result.rev, author=HUMAN)
    assert doc.page().connectors["k2"].to_dict()["end"] == tip


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_every_op_rolls_back_to_the_page_it_found_and_forth_again(name: str) -> None:
    doc = board()
    before = board_state(doc)
    rev = doc.apply_batch(copy.deepcopy(SCENARIOS[name]), author=HUMAN).rev
    after = board_state(doc)
    assert after != before
    _draw(doc, "later-ink")  # later ink never stands in the way

    undone = doc.revert_batch(rev, author=HUMAN)
    page = doc.page()
    if name != "clear_page":  # the cleared page comes back under the later ink too
        assert page.z_order[-1] == "later-ink"
    assert board_state(doc, without="later-ink") == before

    doc.revert_batch(undone.rev, author=HUMAN)  # the rollback rolls back as well
    assert board_state(doc, without="later-ink") == after


def test_a_batch_over_two_pages_rolls_back_on_both_or_on_neither() -> None:
    doc = board()
    doc.apply_batch(
        [{"op": "add_page", "page_id": "p1"}, text("q1", "on page two", page_id="p1")],
        author=HUMAN,
    )
    before = {pid: page_state(doc.page(pid)) for pid in ("p0", "p1")}
    rev = doc.apply_batch(
        [
            text("a-0", "agent on p0", 500),
            text("a-1", "agent on p1", 500, page_id="p1"),
            {"op": "set_text_content", "text_id": "q1", "content": "changed", "page_id": "p1"},
            {"op": "set_background", "color": "#202020", "page_id": "p1"},
        ],
        author=A,
        allow_foreign=["q1"],
    ).rev
    records = doc.revision_records(rev)
    assert records is not None
    assert {pid: set(objs) for pid, objs in records.objects.items()} == {
        "p0": {"a-0"}, "p1": {"a-1", "q1"},
    }
    assert set(records.backgrounds) == {"p1"}

    # A later edit on one page refuses the whole rollback: the other page stays too.
    doc.apply(
        op_from_dict({"op": "set_text_style", "text_id": "a-1", "bold": True, "page_id": "p1"})
    )
    assert _refusal(doc, rev, author=A).changed == ("a-1",)
    assert doc.page("p0").get("a-0") is not None
    doc.revert_batch(doc.revision, author=HUMAN)

    result = doc.revert_batch(rev, author=A)
    assert {pid: page_state(doc.page(pid)) for pid in ("p0", "p1")} == before
    assert set(result.revision.touched) == {"p0", "p1"} and result.revision.pages == ("p1",)


def test_a_rollback_that_only_removes_has_a_wire_form_proved_on_the_page() -> None:
    agent_ops: list[dict[str, Any]] = [
        text("a-note", "agent note", 500),
        shape("a-card", 900),
        {
            "op": "add_frame",
            "frame_id": "a-frame",
            "x": 0,
            "y": 0,
            "width": 250,
            "height": 60,
            "children": ["t1"],
        },
        {
            "op": "add_connector",
            "connector_id": "a-k",
            "start": {"object_id": "sh2", "side": "top", "anchor": 0.5},
            "end": {"object_id": "$1", "side": "left", "anchor": 0.5},
        },
        {"op": "set_background", "color": "#202020"},
    ]
    # Later the person binds a connector of theirs to the agent's card.
    person_ops: list[dict[str, Any]] = [
        {
            "op": "add_connector",
            "connector_id": "k2",
            "start": {"x": 0, "y": 0},
            "end": {"object_id": "a-card", "side": "top", "anchor": 0.5},
        }
    ]
    doc, mirror = board(), board()  # the host, and a board that only hears wire ops
    background = doc.page().background
    for each in (doc, mirror):
        rev = each.apply_batch(copy.deepcopy(agent_ops), author=A, allow_foreign=["t1"]).rev
        each.apply_batch(copy.deepcopy(person_ops), author=HUMAN)

    result = doc.revert_batch(rev, author=A)
    assert result.wire is not None
    wire = [op_to_dict(op) for op in result.wire]
    assert wire == [
        {"op": "erase", "ids": ["a-note", "a-card", "a-frame", "a-k"], "page_id": "p0"},
        {"op": "set_background", "color": background, "page_id": "p0"},
    ]
    mirror.apply_batch(wire)
    assert mirror.page().to_dict() == doc.page().to_dict()
    assert "object_id" not in doc.page().connectors["k2"].to_dict()["end"]  # freed on both


def test_a_rollback_that_puts_states_back_has_no_wire_form() -> None:
    for name in ("set_text_content", "erase_stroke", "set_cell", "reorder_front", "clear_page"):
        doc = board()
        rev = doc.apply_batch(_ops_of(name), author=HUMAN).rev
        assert doc.revert_batch(rev, author=HUMAN).wire is None, name
    doc = board()
    rev = doc.apply_batch(_ops_of("set_background"), author=HUMAN).rev
    wire = doc.revert_batch(rev, author=HUMAN).wire
    assert wire is not None and [op.kind for op in wire] == ["set_background"]


def test_the_inverse_ops_can_be_read_without_applying_them() -> None:
    doc = board()
    rev = doc.apply_batch(
        [
            *_ops_of("a_mixed_batch"),
            {"op": "set_cell", "table_id": "tb", "row_id": "r2", "col_id": "c2", "content": "15"},
        ],
        author=HUMAN,
    ).rev
    state = doc.to_dict()
    ops = doc.inverse_ops(rev)
    assert doc.to_dict() == state
    kinds = [type(op) for op in ops]
    assert kinds.count(RemoveObject) == 1 and kinds.count(RestoreBackground) == 1
    assert RestoreObject in kinds and RestoreParts in kinds
    assert kinds.index(RemoveObject) < kinds.index(RestoreObject)  # what it made goes first
    parts = next(op for op in ops if isinstance(op, RestoreParts))
    assert (parts.object_id, parts.parts) == ("tb", ("r2/c2",))
    assert all(op.page_id == "p0" for op in ops)
    described = [op.to_dict() for op in ops]
    assert json.loads(json.dumps(described)) == described
    assert {entry["op"] for entry in described} == {
        "remove_object", "restore_object", "restore_parts", "restore_background",
    }
    with pytest.raises(RevertError):
        doc.inverse_ops(999)


def _ops_of(name: str) -> list[dict[str, Any]]:
    return copy.deepcopy(SCENARIOS[name])


# ---------------------------------------------------------------- conflicts


def test_a_later_edit_of_the_same_object_refuses_the_rollback_and_names_it() -> None:
    doc = board()
    rev = _agent_batch(doc)
    doc.apply(op_from_dict({"op": "set_text_content", "text_id": "a-note", "content": "mine now"}))
    doc.apply(op_from_dict({"op": "set_text_style", "text_id": "t1", "bold": True}))
    _draw(doc, "ink-1")
    error = _refusal(doc, rev, author=A)
    assert error.reason == "conflict"
    assert error.changed == ("a-note", "t1")
    assert error.rev == rev and error.revision == doc.revision
    assert "a-note" in str(error) and "t1" in str(error)


@pytest.mark.parametrize(
    ("later", "named"),
    [
        ({"op": "erase_text", "text_id": "a-note"}, "a-note"),
        ({"op": "move", "ids": ["a-card"], "dx": 5, "dy": 5}, "a-card"),
        ({"op": "set_lock", "ids": ["a-card"], "locked": True}, "a-card"),
        ({"op": "reorder", "ids": ["t1"], "to": "front"}, "t1"),
        (stroke("s2", 700), "s2"),  # the id it erased is taken again
        ({"op": "group", "group_id": "g9", "ids": ["a-note", "s1"]}, "a-note"),
    ],
    ids=["erased", "moved", "locked", "restacked", "id-taken", "grouped"],
)
def test_any_later_change_to_what_the_revision_touched_is_a_conflict(
    later: dict[str, Any], named: str
) -> None:
    doc = board()
    rev = _agent_batch(doc)
    doc.apply(op_from_dict(later))
    assert _refusal(doc, rev, author=HUMAN).changed == (named,)


def test_revisions_roll_back_newest_first_one_after_the_other() -> None:
    doc = board()
    before = page_state(doc.page())
    first = _agent_batch(doc)
    second = doc.apply_batch(
        [{"op": "set_text_style", "text_id": "t1", "bold": True}], author=HUMAN
    ).rev
    third = doc.apply_batch(
        [{"op": "move", "ids": ["a-card", "t1"], "dx": 5, "dy": 5}], author=B,
        allow_foreign=["a-card", "t1"],
    ).rev
    # Out of order is a conflict; newest first is not: a rolled-back revision and
    # its rollback cancel, so they do not stand in the way of the one before.
    assert _refusal(doc, first, author=HUMAN).changed == ("a-card", "t1")
    assert _refusal(doc, second, author=HUMAN).changed == ("t1",)
    doc.revert_batch(third, author=HUMAN)
    assert _refusal(doc, first, author=HUMAN).changed == ("t1",)
    undo_second = doc.revert_batch(second, author=HUMAN)
    doc.revert_batch(first, author=HUMAN)
    assert page_state(doc.page()) == before

    # A revision brought back stands in the way again.
    doc = board()
    first = _agent_batch(doc)
    second = doc.apply_batch(
        [{"op": "set_text_style", "text_id": "t1", "bold": True}], author=HUMAN
    ).rev
    undo_second = doc.revert_batch(second, author=HUMAN)
    doc.revert_batch(undo_second.rev, author=HUMAN)
    assert doc.page().texts["t1"].bold is True
    assert _refusal(doc, first, author=HUMAN).changed == ("t1",)


def test_rolling_back_an_older_revision_is_a_later_change_like_any_other() -> None:
    doc = board()
    older = doc.apply_batch(
        [{"op": "set_text_style", "text_id": "t1", "bold": True}], author=HUMAN
    ).rev
    newer = doc.apply_batch(
        [{"op": "set_text_content", "text_id": "t2", "content": "x"}, text("n", "n", 300)],
        author=A,
        allow_foreign=["t2"],
    ).rev
    doc.revert_batch(older, author=HUMAN)  # touches t1, which the newer one did not
    doc.revert_batch(newer, author=A)
    doc = board()
    older = doc.apply_batch(
        [{"op": "set_text_style", "text_id": "t2", "bold": True}], author=HUMAN
    ).rev
    newer = doc.apply_batch([text("n", "n", 300)], author=A).rev
    doc.apply(op_from_dict({"op": "set_text_content", "text_id": "n", "content": "edited"}))
    assert _refusal(doc, newer, author=A).changed == ("n",)


def test_a_later_clear_page_or_background_is_a_conflict() -> None:
    doc = board()
    rev = _agent_batch(doc)
    doc.apply(op_from_dict({"op": "clear_page"}))
    error = _refusal(doc, rev, author=HUMAN)
    assert error.reason == "conflict" and set(error.changed) == {"a-note", "a-card", "t1"}

    doc = board()
    rev = doc.apply_batch([{"op": "set_background", "color": "#101010"}], author=A).rev
    doc.revert_batch(doc.apply_batch([text("x")], author=HUMAN).rev)  # unrelated: no conflict
    doc.apply(op_from_dict({"op": "set_background", "color": "#202020"}))
    error = _refusal(doc, rev, author=A)
    assert error.changed == () and error.pages == ("p0",)
    assert "background of page p0" in str(error)


def test_other_cells_of_a_table_are_no_conflict_and_survive() -> None:
    doc = board()
    rev = doc.apply_batch(
        [{"op": "set_cell", "table_id": "tb", "row_id": "r2", "col_id": "c2", "content": "15"}],
        author=A,
        allow_foreign=["tb"],
    ).rev
    # Later, a person writes another cell, adds a row and restyles a column.
    doc.apply_batch(
        [
            {"op": "set_cell", "table_id": "tb", "row_id": "r3", "col_id": "c1", "content": "Snow"},
            {"op": "insert_row", "table_id": "tb", "row_id": "r4", "cells": {"c1": "Wind"}},
            {"op": "set_column", "table_id": "tb", "col_id": "c3", "width": 222},
        ],
        author=HUMAN,
    )
    result = doc.revert_batch(rev, author=A, allow_foreign=["tb"])
    table = doc.page().tables["tb"].to_dict()
    rows = {row["id"]: row["cells"] for row in table["rows"]}
    assert rows["r2"]["c2"]["blocks"][0]["runs"][0]["text"] == "12"  # the agent's cell is back
    assert rows["r3"]["c1"]["blocks"][0]["runs"][0]["text"] == "Snow"  # the person's stay
    assert rows["r4"]["c1"]["blocks"][0]["runs"][0]["text"] == "Wind"
    assert next(c for c in table["columns"] if c["id"] == "c3")["width"] == 222
    assert result.revision.touched == {"p0": ("tb/r2/c2",)}  # the part, not the table


@pytest.mark.parametrize(
    ("later", "named"),
    [
        (
            {"op": "set_cell", "table_id": "tb", "row_id": "r2", "col_id": "c2", "content": "20"},
            "tb/r2/c2",
        ),
        ({"op": "delete_row", "table_id": "tb", "row_id": "r2"}, "tb/r2/c2"),
        ({"op": "delete_column", "table_id": "tb", "col_id": "c2"}, "tb/r2/c2"),
        ({"op": "move", "ids": ["tb"], "dx": 10, "dy": 0}, "tb/r2/c2"),
        ({"op": "erase", "ids": ["tb"]}, "tb/r2/c2"),
    ],
    ids=["same-cell", "its-row", "its-column", "whole-table", "erased"],
)
def test_a_later_write_to_the_cell_or_around_it_is_a_conflict(
    later: dict[str, Any], named: str
) -> None:
    """The refusal names what the revision wrote (the cell) that a later one changed."""
    doc = board()
    rev = doc.apply_batch(
        [{"op": "set_cell", "table_id": "tb", "row_id": "r2", "col_id": "c2", "content": "15"}],
        author=HUMAN,
    ).rev
    doc.apply(op_from_dict(later))
    assert _refusal(doc, rev, author=HUMAN).changed[0] == named


def test_a_rolled_back_row_does_not_take_later_rows_with_it() -> None:
    doc = board()
    rev = doc.apply_batch(_ops_of("insert_row"), author=A, allow_foreign=["tb"]).rev
    doc.apply_batch(
        [{"op": "set_cell", "table_id": "tb", "row_id": "r3", "col_id": "c2", "content": "9"}],
        author=HUMAN,
    )
    doc.revert_batch(rev, author=A, allow_foreign=["tb"])
    table = doc.page().tables["tb"].to_dict()
    assert [row["id"] for row in table["rows"]] == ["r1", "r2", "r3"]
    assert table["rows"][2]["cells"]["c2"]["blocks"][0]["runs"][0]["text"] == "9"
    # A person wrote in the agent's row: rolling the row back would lose it.
    doc = board()
    rev = doc.apply_batch(_ops_of("insert_row"), author=A, allow_foreign=["tb"]).rev
    doc.apply_batch(
        [{"op": "set_cell", "table_id": "tb", "row_id": "n-r", "col_id": "c2", "content": "9"}],
        author=HUMAN,
    )
    assert _refusal(doc, rev, author=A, allow_foreign=["tb"]).changed == ("tb/n-r",)


def test_a_rollback_makes_a_batch_based_before_it_stale() -> None:
    doc = board()
    rev = _agent_batch(doc)
    base = doc.revision
    doc.revert_batch(rev, author=HUMAN)
    with pytest.raises(StaleError) as caught:
        doc.apply_batch(
            [{"op": "set_text_style", "text_id": "t1", "bold": True}],
            base_revision=base,
            author=B,
            allow_foreign=["t1"],
        )
    assert caught.value.changed == ("t1",)
    # Something it did not touch is not stale.
    doc.apply_batch(
        [{"op": "set_text_style", "text_id": "t2", "bold": True}],
        base_revision=base,
        author=B,
        allow_foreign=["t2"],
    )


# ---------------------------------------------------------------- refusals that are final


def test_an_unknown_revision_is_refused() -> None:
    doc = board()
    for rev in (0, -1, doc.revision + 1, 10_000):
        error = _refusal(doc, rev, author=HUMAN)
        assert error.reason == "unknown" and "no revision" in str(error)
    with pytest.raises(RevertError):
        doc.revert_batch(True, author=HUMAN)  # type: ignore[arg-type]


def test_records_past_the_bound_refuse_the_rollback_and_say_why() -> None:
    doc = board()
    doc.records_limit = 2
    rev = _agent_batch(doc)
    doc.apply(op_from_dict(text("x1")))
    assert doc.revision_records(rev) is not None
    doc.apply(op_from_dict(text("x2")))
    error = _refusal(doc, rev, author=A)
    assert error.reason == "no_records"
    assert "records of revision" in str(error) and "newest 2" in str(error)
    # The log entry is still there: who, what, and the note.
    entry = next(r for r in doc.recorded_revisions() if r.rev == rev)
    assert (entry.author, entry.note) == (A, "agent work")


def test_a_board_saved_before_the_records_cannot_roll_back_its_old_revisions() -> None:
    doc = board()
    rev = _agent_batch(doc)
    data = doc.to_dict()
    del data["records"]
    old = Document.from_dict(json.loads(json.dumps(data)))
    assert _refusal(old, rev, author=A).reason == "no_records"
    made = old.apply_batch([text("x")], author=A).rev  # what it does from now on can be
    old.revert_batch(made, author=A)


def test_a_second_rollback_is_refused_and_does_not_apply_twice() -> None:
    doc = board()
    before = page_state(doc.page())
    rev = _agent_batch(doc)
    first = doc.revert_batch(rev, author=A)
    error = _refusal(doc, rev, author=A)
    assert error.reason == "reverted" and error.reverted_by == first.rev
    assert f"already rolled back by revision {first.rev}" in str(error)
    assert page_state(doc.page()) == before


def test_rolling_the_rollback_back_brings_the_revision_back() -> None:
    doc = board()
    rev = _agent_batch(doc)
    after = page_state(doc.page())
    undo = doc.revert_batch(rev, author=HUMAN)
    redo = doc.revert_batch(undo.rev, author=HUMAN)
    assert page_state(doc.page()) == after
    assert redo.revision.reverts == undo.rev
    # The original is undone again by rolling back the newest link of the chain.
    error = _refusal(doc, rev, author=HUMAN)
    assert error.reason == "reverted" and f"roll back revision {redo.rev}" in str(error)
    assert _refusal(doc, undo.rev, author=HUMAN).reason == "reverted"
    doc.revert_batch(redo.rev, author=HUMAN)
    assert doc.page().get("a-note") is None


def test_a_revision_that_changed_nothing_has_nothing_to_roll_back() -> None:
    doc = board()
    doc.apply(op_from_dict({"op": "set_text_content", "text_id": "t1", "content": "first"}))
    assert _refusal(doc, doc.revision, author=HUMAN).reason == "empty"


def test_the_note_must_fit_one_line() -> None:
    doc = board()
    rev = _agent_batch(doc)
    for note in ("two\nlines", "x" * 400):
        with pytest.raises(BatchError):
            doc.revert_batch(rev, author=A, note=note)
    assert doc.revert_batch(rev, author=A).revision.note == f"revert r{rev}"


# ---------------------------------------------------------------- who may roll back


def test_an_agent_rolls_back_its_own_revision_without_allow_foreign() -> None:
    doc = board()
    rev = _agent_batch(doc)  # it edited the person's t1 and erased the person's s2
    result = doc.revert_batch(rev, author=A)
    assert result.revision.author == A
    assert doc.page().texts["t1"].author == HUMAN and doc.page().strokes["s2"].author == HUMAN


def test_another_agents_revision_needs_allow_foreign() -> None:
    doc = board()
    rev = _agent_batch(doc, author=A)
    state = doc.to_dict()
    with pytest.raises(BatchError) as caught:
        doc.revert_batch(rev, author=B)
    assert set(caught.value.foreign) == {"a-note", "a-card", "t1", "s2"}
    assert "allow_foreign" in str(caught.value) and doc.to_dict() == state
    with pytest.raises(BatchError) as caught:
        doc.revert_batch(rev, author=B, allow_foreign=["a-note", "t1"])
    assert caught.value.foreign == ("a-card", "s2")
    result = doc.revert_batch(rev, author=B, allow_foreign=["a-note", "a-card", "t1", "s2"])
    assert result.revision.author == B and doc.page().get("a-card") is None


def test_an_agent_names_only_what_it_did_not_create_itself() -> None:
    doc = board()
    doc.apply_batch([text("b-note", "b's", 700)], author=B)
    rev = doc.apply_batch(
        [{"op": "erase_text", "text_id": "b-note"}, {"op": "erase_stroke", "stroke_id": "s1"}],
        author=A,
        allow_foreign=["b-note", "s1"],
    ).rev
    # B rolls back A's erase: its own text needs no naming, the person's stroke does.
    with pytest.raises(BatchError) as caught:
        doc.revert_batch(rev, author=B)
    assert caught.value.foreign == ("s1",)
    doc.revert_batch(rev, author=B, allow_foreign=["s1"])
    assert doc.page().texts["b-note"].author == B and doc.page().strokes["s1"].author == HUMAN


def test_a_person_rolls_back_any_revision() -> None:
    doc = board()
    rev = _agent_batch(doc)
    assert doc.revert_batch(rev, author=HUMAN).revision.author == HUMAN
    doc = board()
    rev = _agent_batch(doc)
    assert doc.revert_batch(rev).revision.author == ""  # an unnamed person


# ---------------------------------------------------------------- restart


def test_a_rollback_works_after_a_save_and_load(tmp_path: Path) -> None:
    doc = board()
    before = page_state(doc.page())
    rev = _agent_batch(doc)
    _draw(doc, "ink-1")
    path = tmp_path / "board.ape"
    doc.save(path)

    loaded = Document.load(path)
    result = loaded.revert_batch(rev, author=HUMAN)
    page = loaded.page().copy()
    assert page.z_order[-1] == "ink-1"
    page.remove("ink-1")
    assert page_state(page) == before
    assert result.revision.reverts == rev

    # And the rollback itself survives the next restart: it is not applied twice.
    loaded.save(path)
    again = Document.load(path)
    assert _refusal(again, rev, author=HUMAN).reverted_by == result.rev
    again.revert_batch(result.rev, author=HUMAN)
    assert again.page().get("a-note") is not None


def test_conflicts_are_still_found_after_a_restart(tmp_path: Path) -> None:
    doc = board()
    doc.history_save_limit = 3  # the saved journal will not reach back to the batch
    rev = _agent_batch(doc)
    doc.apply(op_from_dict({"op": "set_text_style", "text_id": "t1", "bold": True}))
    for n in range(5):
        _draw(doc, f"ink-{n}")
    path = tmp_path / "board.ape"
    doc.save(path)
    loaded = Document.load(path)
    assert loaded.changes_since(rev).complete is False
    assert _refusal(loaded, rev, author=A).changed == ("t1",)

    # Without the later edit the same file rolls back.
    doc = board()
    doc.history_save_limit = 3
    rev = _agent_batch(doc)
    for n in range(5):
        _draw(doc, f"ink-{n}")
    doc.save(path)
    Document.load(path).revert_batch(rev, author=A)


def test_a_revision_whose_records_did_not_fit_the_file_cannot_roll_back_after_a_restart(
    tmp_path: Path,
) -> None:
    doc = board()
    rev = _agent_batch(doc)
    doc.apply(op_from_dict(text("x")))
    doc.records_save_bytes = 200  # room for the newest record only
    path = tmp_path / "board.ape"
    doc.save(path)
    loaded = Document.load(path)
    assert _refusal(loaded, rev, author=A).reason == "no_records"
    doc.revert_batch(rev, author=A)  # in the run that made it, it still can


# ---------------------------------------------------------------- over HTTP


def _post_board(host: LiveHost) -> int:
    """The agent batch over HTTP, on a host started with :func:`board`."""
    status, made = host.post(
        "/api/ops",
        {
            "ops": [
                text("a-note", "agent note", 500),
                {"op": "set_text_content", "text_id": "t1", "content": "agent was here"},
            ],
            "author": A,
            "base_revision": host.session.document.revision,
            "idempotency_key": "the-agent-batch",
            "allow_foreign": ["t1"],
            "note": "agent work",
        },
    )
    assert status == 200, made
    return int(made["rev"])


def test_post_revert_rolls_back_and_broadcasts_a_rollback_not_a_snapshot(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board()) as host:
        rev = _post_board(host)
        status, _ = host.post(
            "/api/op", {**stroke("ink-1", 300), "author": HUMAN, "page_id": "p0"}
        )
        assert status == 200
        with host.ws() as client:
            status, body = host.post("/api/revert", {"rev": rev, "author": A})
            assert status == 200, body
            assert body == {
                "rev": rev + 2,
                "reverted": rev,
                "applied": 2,
                "touched": {"p0": ["a-note", "t1"]},
            }
            message = client.recv()
        # One incremental message, no snapshot: what the rollback made of the page.
        assert message["type"] == "rollback"
        assert message["rev"] == rev + 2 and message["reverts"] == rev
        assert message["author"] == A and message["note"] == f"revert r{rev}"
        (patch,) = message["pages"]
        assert patch["page_id"] == "p0" and patch["remove"] == ["a-note"]
        assert patch["set"]["t1"]["content"] == "first"
        assert "a-note" not in patch["z_order"] and "ink-1" in patch["z_order"]
        page = host.session.document.page()
        assert page.get("a-note") is None and page.texts["t1"].content == "first"
        assert "ink-1" in page.strokes  # the person's later ink stays
        status, changes = host.get(f"/api/changes?since={rev + 1}")
        assert changes["revisions"][0]["reverts"] == rev
        assert changes["revisions"][0]["author"] == A
        assert changes["revisions"][0]["note"] == f"revert r{rev}"


def test_a_rollback_that_only_removes_reaches_the_boards_as_a_batch(tmp_path: Path) -> None:
    """No snapshot: a board drops a stroke in progress when it gets one."""
    with LiveHost(tmp_path / "root", document=board()) as host:
        status, made = host.post(
            "/api/ops",
            {
                "ops": [text("", "agent note", 500), shape("", 900)],
                "author": A,
                "base_revision": 1,
                "idempotency_key": "two-new-objects",
                "note": "agent work",
            },
        )
        assert status == 200, made
        ids = [made["ids"]["0"], made["ids"]["1"]]
        with host.ws() as client:
            status, body = host.post("/api/revert", {"rev": made["rev"], "author": A})
            assert status == 200, body
            message = client.recv()
        assert message == {
            "type": "batch",
            "rev": body["rev"],
            "author": A,
            "note": f"revert r{made['rev']}",
            "ops": [{"op": "erase", "ids": ids, "page_id": "p0"}],
        }
        assert all(host.session.document.page().get(oid) is None for oid in ids)


def test_post_revert_refusals_have_their_status_and_reason(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board(), ws=False) as host:
        rev = _post_board(host)
        # Another agent: 400 with the foreign ids, as for a batch.
        status, body = host.post("/api/revert", {"rev": rev, "author": B})
        assert status == 400 and body["foreign"] == ["a-note", "t1"]
        # A later edit: 409, naming it.
        host.post("/api/op", {"op": "set_text_style", "text_id": "t1", "bold": True})
        status, body = host.post("/api/revert", {"rev": rev, "author": A})
        assert status == 409
        assert body["error"] == "revert_refused" and body["reason"] == "conflict"
        assert body["changed"] == ["t1"] and body["rev"] == rev
        assert body["revision"] == rev + 1 and "t1" in body["message"]
        # No such revision: 404.
        status, body = host.post("/api/revert", {"rev": 999})
        assert status == 404 and body["reason"] == "unknown"
        # A person rolls back the later edit, then the batch; a second try is refused.
        status, body = host.post("/api/revert", {"rev": rev + 1, "author": HUMAN})
        assert status == 200
        status, body = host.post("/api/revert", {"rev": rev, "author": HUMAN, "note": "undo"})
        assert status == 200, body
        status, again = host.post("/api/revert", {"rev": rev, "author": HUMAN})
        assert status == 409 and again["reason"] == "reverted"
        assert again["reverted_by"] == body["rev"]
        assert host.session.document.page().texts["t1"].content == "first"


def test_post_revert_checks_the_body_and_the_token(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board(), ws=False) as host:
        rev = _post_board(host)
        at = host.session.document.revision
        for body in ({}, {"rev": "3"}, {"rev": True}, {"rev": rev, "ops": []},
                     {"rev": rev, "allow_foreign": "t1"}, {"rev": rev, "note": 5}):
            status, answer = host.post("/api/revert", body)
            assert status == 400 and "error" in answer, body
        # No token, and a wrong one: refused before anything is read.
        status, _ = host.post("/api/revert", {"rev": rev}, token=None)
        assert status in (401, 403)
        status, _ = host.post("/api/revert", {"rev": rev}, token="not-the-token")
        assert status in (401, 403)
        # A person may not sign a rollback as an agent, nor an agent as another.
        status, _ = host.post("/api/revert", {"rev": rev, "author": A}, token=host.session.token)
        assert status in (401, 403)
        status, _ = host.post(
            "/api/revert",
            {"rev": rev, "author": B},
            headers={
                "X-ApeSketch-Actor": A,
                "Authorization": f"Bearer {host.auth.grant(A)}",
                "X-ApeSketch-Token": "",
            },
        )
        assert status == 403
        assert host.session.document.revision == at


def test_a_rollback_releases_the_actors_claim_on_what_it_touched(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board(), ws=False) as host:
        rev = _post_board(host)
        region = {"x": 0, "y": 0, "width": 50, "height": 50}
        host.session.claim(A, page_id="p0", region=region)
        host.session.claim(B, page_id="p0", region=region)
        status, _ = host.post("/api/revert", {"rev": rev, "author": A})
        assert status == 200
        assert [claim["actor"] for claim in host.session.claims("p0")] == [B]


# ---------------------------------------------------------------- through the agent tools


def ok(backend: bodies.Backend, name: str, **arguments: Any) -> dict[str, Any]:
    envelope = bodies.call(backend, name, arguments)
    assert envelope["ok"] is True, envelope
    return envelope


def refused(backend: bodies.Backend, name: str, code: str, **arguments: Any) -> dict[str, Any]:
    envelope = bodies.call(backend, name, arguments)
    assert envelope["ok"] is False and envelope["error"]["code"] == code, envelope
    return envelope["error"]


def test_the_revert_tool_on_a_board_file(tmp_path: Path) -> None:
    path = tmp_path / "board.ape"
    board().save(path)
    agent = LocalBackend(file=path, client="solo")
    made = ok(
        agent,
        "apply",
        ops=[
            text("", "agent note", 500),
            {"op": "erase_stroke", "stroke_id": "s2"},
        ],
        base_revision=1,
        allow_foreign=["s2"],
    )
    assert "s2" not in Document.load(path).page().strokes
    undone = ok(agent, "revert", rev=made["rev"])
    assert undone["reverted"] == made["rev"] and undone["applied"] == 2

    saved = Document.load(path)  # the rollback is in the file
    assert "s2" in saved.page().strokes and saved.page().get(made["ids"]["0"]) is None
    assert saved.revision == undone["revision"]

    # A new process on the same file knows it was rolled back, and can bring it back.
    # It is another actor (solo#2), so it names what it did not create.
    later = LocalBackend(file=path, client="solo")
    error = refused(later, "revert", "REFUSED", rev=made["rev"])
    assert error["reason"] == "reverted"
    error = refused(later, "revert", "REFUSED", rev=undone["revision"])
    assert set(error["foreign"]) == {"s2", made["ids"]["0"]}
    ok(later, "revert", rev=undone["revision"], allow_foreign=error["foreign"])
    assert Document.load(path).page().get(made["ids"]["0"]) is not None
    refused(later, "revert", "INVALID_ARGUMENT", rev=999)


def test_revert_is_listed_with_the_tools() -> None:
    tool = next(t for t in bodies.tools() if t["name"] == "revert")
    assert tool["inputSchema"]["required"] == ["rev"]
    assert set(tool["inputSchema"]["properties"]) == {"rev", "note", "allow_foreign"}
