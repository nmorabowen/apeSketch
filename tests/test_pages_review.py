"""Review fixes for pages (spec item 17), questions (item 14) and the ids a board keys maps by.

- A new page, object, group or table part never takes an id a board's plain
  JavaScript maps already answer to (``__proto__``, ``constructor``, ...), and a
  new page id is a plain slug; a file saved before the rule keeps loading and
  its pages and objects can still be changed (``ops._base.require_new_id``).
- Page names lose control characters and bidirectional overrides.
- Every claim and cursor on a deleted page ends, whoever deleted it.
- ``answer_of`` names an existing question; an agent answers only a question it
  asked unless ``allow_foreign`` names it, and ``changes_since`` says which
  answers an agent wrote; an agent cannot reuse an erased question's id while
  answers still name it; an empty typed answer is no answer yet.
- The default page settles after each op of a batch (as the board does), and
  rolling back the delete of the default page makes it the default again.

The board's side of the same rules runs under node: ``test_pages_review_board.py``.
"""

from __future__ import annotations

from typing import Any

import pytest

from apeSketch.document import Document
from apeSketch.errors import BatchError, DocumentError
from apeSketch.session import SketchSession

HUMAN = "web-1"
A = "agent:a#1"
B = "agent:b#1"
REGION = {"x": 0, "y": 0, "width": 10, "height": 10}
RESERVED = ("__proto__", "constructor", "toString", "hasOwnProperty", "valueOf")


def _text(text_id: str, page_id: str = "p0", **more: Any) -> dict[str, Any]:
    return {
        "op": "add_text",
        "text_id": text_id,
        "content": text_id,
        "x": 150,
        "y": 200,
        "width": 50,
        "height": 20,
        "page_id": page_id,
        **more,
    }


def _ask(qid: str = "q1", page_id: str = "p0", **more: Any) -> dict[str, Any]:
    return {
        "op": "add_question",
        "question_id": qid,
        "content": "Which?",
        "x": 100,
        "y": 100,
        "width": 400,
        "height": 250,
        "prompt_height": 50,
        "page_id": page_id,
        **more,
    }


def _stroke(sid: str, page_id: str = "p0", **more: Any) -> dict[str, Any]:
    return {
        "op": "add_stroke",
        "stroke_id": sid,
        "points": [[1, 1, 0], [2, 2, 0]],
        "page_id": page_id,
        **more,
    }


# ---------------------------------------------------------------- ids a board can key a map by


@pytest.mark.parametrize(
    "page_id", [*RESERVED, "a b", "x\ny", "\u202e", "ü页", "-lead", "a.b", "a:b", "p" * 65]
)
def test_a_new_page_id_is_a_plain_slug_and_no_reserved_name(page_id: str) -> None:
    doc = Document()
    with pytest.raises(DocumentError):
        doc.apply_dict({"op": "add_page", "page_id": page_id})
    with pytest.raises(BatchError):
        doc.apply_batch([{"op": "add_page", "page_id": page_id}], author=A)
    assert doc.page_ids() == ("p0",)


@pytest.mark.parametrize("page_id", ["p1", "pg-1a2b3c", "Loads_2", "9", "p" * 64])
def test_ordinary_page_ids_are_taken(page_id: str) -> None:
    doc = Document()
    doc.apply_dict({"op": "add_page", "page_id": page_id})
    assert doc.page_ids() == ("p0", page_id)


@pytest.mark.parametrize(
    ("op", "field"),
    [
        (_text("__proto__"), "text_id"),
        (_text("constructor"), "text_id"),
        (_stroke("toString"), "stroke_id"),
        (_ask("hasOwnProperty"), "question_id"),
        (_text("bad\u202eid"), "text_id"),
        (_text("bad\x07id"), "text_id"),
        ({"op": "begin_stroke", "stroke_id": "valueOf"}, "stroke_id"),
    ],
)
def test_a_new_object_never_takes_a_reserved_or_unsafe_id(op: dict[str, Any], field: str) -> None:
    doc = Document()
    with pytest.raises(DocumentError, match=field):
        doc.apply_dict(dict(op))
    with pytest.raises(BatchError, match=field):
        doc.apply_batch([dict(op)], author=HUMAN)
    assert doc.page().z_order == []


def test_a_new_group_or_table_part_never_takes_a_reserved_id() -> None:
    doc = Document()
    doc.apply_batch([_text("t1"), _text("t2")], author=HUMAN)
    with pytest.raises(BatchError, match="group_id"):
        doc.apply_batch(
            [{"op": "group", "group_id": "constructor", "ids": ["t1", "t2"], "page_id": "p0"}],
            author=HUMAN,
        )
    table = {
        "op": "add_table",
        "table_id": "tb",
        "columns": [{"id": "c1"}],
        "rows": [{"id": "r1", "cells": {}}],
        "page_id": "p0",
    }
    with pytest.raises(BatchError, match="reserved"):
        doc.apply_batch(
            [{**table, "columns": [{"id": "constructor"}]}],
            author=HUMAN,
        )
    doc.apply_batch([table], author=HUMAN)
    with pytest.raises(BatchError, match="row_id"):
        doc.apply_batch(
            [{"op": "insert_row", "table_id": "tb", "row_id": "toString", "page_id": "p0"}],
            author=HUMAN,
        )
    with pytest.raises(BatchError, match="col_id"):
        doc.apply_batch(
            [{"op": "insert_column", "table_id": "tb", "col_id": "valueOf", "page_id": "p0"}],
            author=HUMAN,
        )


def _old_file() -> dict[str, Any]:
    """A board saved before the rule: a page and objects named like Object.prototype keys."""
    doc = Document()
    doc.apply_batch([_text("t0"), {"op": "add_page", "page_id": "p1"}], author=HUMAN)
    data = doc.to_dict(history=False)
    p1 = data["pages"].pop("p1")
    p1["page_id"] = "constructor"
    p0 = data["pages"]["p0"]
    text = p0["texts"].pop("t0")
    for oid in ("__proto__", "toString"):
        p0["texts"][oid] = {**text, "id": oid, "text_id": oid}
    p0["z_order"] = ["__proto__", "toString"]
    data["pages"]["constructor"] = p1
    data["page_order"] = ["p0", "constructor"]
    return data


def test_a_file_saved_before_the_rule_loads_and_stays_editable() -> None:
    doc = Document.from_dict(_old_file())
    assert doc.page_ids() == ("p0", "constructor")
    assert sorted(doc.page("p0").texts) == ["__proto__", "toString"]
    # Its pages and objects still take every op that names them.
    doc.apply_batch(
        [
            {"op": "rename_page", "page_id": "constructor", "name": "Old"},
            {"op": "move", "ids": ["__proto__"], "dx": 5, "dy": 5, "page_id": "p0"},
            {"op": "erase", "ids": ["toString"], "page_id": "p0"},
            _text("t-new", "constructor"),
        ],
        author=HUMAN,
    )
    assert doc.page("constructor").name == "Old"
    assert doc.page("p0").z_order == ["__proto__"]
    doc.apply_batch([{"op": "delete_page", "page_id": "constructor", "force": True}], author=HUMAN)
    assert doc.page_ids() == ("p0",)


@pytest.mark.parametrize(
    ("raw", "kept"),
    [
        ("Loads\u202e", "Loads"),
        ("\u2066Calc\u2069", "Calc"),
        ("A\x00B\x1bC", "ABC"),
        ("  Plan \u200f ", "Plan"),
        ("Plain name", "Plain name"),
    ],
)
def test_page_names_lose_control_and_bidi_characters(raw: str, kept: str) -> None:
    doc = Document()
    doc.apply_dict({"op": "add_page", "page_id": "p1", "name": raw})
    assert doc.page("p1").name == kept
    doc.apply_dict({"op": "rename_page", "page_id": "p1", "name": "x"})
    doc.apply_dict({"op": "rename_page", "page_id": "p1", "name": raw})
    assert doc.page("p1").name == kept


def test_a_page_name_with_a_line_break_is_still_refused() -> None:
    doc = Document()
    with pytest.raises(DocumentError, match="one line"):
        doc.apply_dict({"op": "add_page", "page_id": "p1", "name": "a\nb"})


# ---------------------------------------------------------------- claims on a deleted page


@pytest.mark.parametrize("author_claims_too", [False, True])
def test_every_claim_and_cursor_on_a_deleted_page_ends(author_claims_too: bool) -> None:
    session = SketchSession(Document())
    session.apply_batch([{"op": "add_page", "page_id": "p1"}], author=A)
    session.claim(B, page_id="p1", region=REGION)
    session.set_presence(B, page_id="p1", x=1, y=1)
    if author_claims_too:
        session.claim(A, page_id="p1", region=REGION)
    heard: list[dict[str, Any]] = []
    session.subscribe(heard.append)
    session.apply_batch([{"op": "delete_page", "page_id": "p1"}], author=A)
    assert session.claims() == []
    assert session.presence_cursors() == []
    # The boards hear of the claims once, and of the cursors.
    claims = [m for m in heard if m["type"] == "claims"]
    assert len(claims) == 1 and claims[0]["claims"] == []
    assert [m["cursors"] for m in heard if m["type"] == "presence"] == [[]]


# ---------------------------------------------------------------- answer_of


def test_an_agent_answers_only_a_question_it_asked() -> None:
    doc = Document()
    doc.apply_batch([_ask("q1")], author=A)
    doc.apply_batch([_ask("q2", x=600)], author=HUMAN)
    with pytest.raises(BatchError, match="allow_foreign") as refused:
        doc.apply_batch([_text("tb", answer_of="q1")], author=B)
    assert refused.value.foreign == ("q1",)
    with pytest.raises(BatchError, match="allow_foreign"):
        doc.apply_batch([_stroke("sb", answer_of="q2")], author=A)
    with pytest.raises(BatchError, match="allow_foreign"):
        doc.apply_batch(
            [
                _text("tc", answer_of=""),
                {"op": "set_answer_of", "ids": ["$0"], "question_id": "q2", "page_id": "p0"},
            ],
            author=A,
        )
    # Its own question, or one allow_foreign names, it may answer.
    doc.apply_batch([_text("ta", answer_of="q1")], author=A)
    doc.apply_batch([_text("tq", answer_of="q2")], author=B, allow_foreign=["q2"])
    page = doc.page()
    assert page.texts["ta"].answer_of == "q1" and page.texts["tq"].answer_of == "q2"
    # A question it asks in the same batch is its own.
    doc.apply_batch([_ask("q3", x=1200), _text("t3", answer_of="$0")], author=B)
    assert doc.page().texts["t3"].answer_of == "q3"


@pytest.mark.parametrize(
    ("make", "message"),
    [
        (lambda: _text("tn", answer_of="nope"), "not a question"),
        (lambda: _text("tx", "p1", answer_of="q1"), "not a question"),
        (lambda: _stroke("s9", answer_of="t0"), "not a question"),
        (lambda: _text("tc", answer_of="qc"), "takes no new answers"),
    ],
)
def test_an_agents_answer_of_names_an_open_question_on_its_page(make: Any, message: str) -> None:
    doc = Document()
    doc.apply_batch(
        [
            _ask("q1"),
            _ask("qc", x=600),
            {"op": "set_question", "question_id": "qc", "status": "answered", "page_id": "p0"},
            _text("t0"),
            {"op": "add_page", "page_id": "p1"},
        ],
        author=A,
    )
    before = doc.revision
    with pytest.raises(BatchError, match=message):
        doc.apply_batch([make()], author=A)
    assert doc.revision == before


def test_a_persons_answer_of_stays_while_its_question_is_on_the_page() -> None:
    doc = Document()
    doc.apply_batch([_ask("q1"), {"op": "add_page", "page_id": "p1"}], author=A)
    doc.apply_batch(
        [{"op": "set_question", "question_id": "q1", "status": "answered", "page_id": "p0"}],
        author=A,
    )
    # The board sends answer_of on undo and on the eraser's pieces of an answer:
    # kept for a question on the page (closed too), dropped for any other name.
    doc.apply_batch(
        [
            _stroke("piece", answer_of="q1"),
            _text("tn", answer_of="nope"),
            _text("tx", "p1", answer_of="q1"),
            _stroke("s9", answer_of="piece"),
        ],
        author=HUMAN,
    )
    assert doc.page().strokes["piece"].answer_of == "q1"
    assert doc.page().texts["tn"].answer_of is None
    assert doc.page("p1").texts["tx"].answer_of is None
    assert doc.page().strokes["s9"].answer_of is None


def test_changes_since_names_the_answers_an_agent_wrote() -> None:
    doc = Document()
    doc.apply_batch([_ask("q1")], author=A)
    base = doc.revision
    doc.apply_batch([_text("th", x=200, y=200)], author=HUMAN)
    doc.apply_batch([_text("tb", answer_of="q1")], author=B, allow_foreign=["q1"])
    (event,) = doc.changes_since(base).to_dict()["questions"]
    assert event["answers"] == ["th", "tb"]
    assert event["agent_answers"] == ["tb"]


def test_an_agent_cannot_ask_a_new_question_under_an_erased_ones_id() -> None:
    doc = Document()
    doc.apply_batch([_ask("q1")], author=A)
    doc.apply_batch([_text("th", x=200, y=200)], author=HUMAN)
    assert doc.page().texts["th"].answer_of == "q1"
    erased = doc.apply_batch([{"op": "erase", "ids": ["q1"], "page_id": "p0"}], author=A).rev
    with pytest.raises(BatchError, match="still name question 'q1'"):
        doc.apply_batch([_ask("q1")], author=A)
    # A fresh id is fine, and takes none of the old answers.
    made = doc.apply_batch([_ask("")], author=A)
    fresh = made.ids[0]
    assert fresh != "q1"
    (event,) = [e for e in doc.changes_since(erased).to_dict()["questions"]]
    assert event["question"] == fresh and event["answers"] == []
    # Rolling the erase back brings the old question back with its answer.
    doc.revert_batch(erased, author=A)
    (back,) = [e for e in doc.changes_since(erased).to_dict()["questions"] if e["question"] == "q1"]
    assert back["answers"] == ["th"]


def test_an_empty_typed_answer_is_no_answer_until_it_holds_text() -> None:
    doc = Document()
    doc.apply_batch([_ask("q1")], author=A)
    base = doc.revision
    # What the board sends for a click in the zone: an empty box naming the question.
    doc.apply_batch([{**_text("tt", x=200, y=200, answer_of="q1"), "content": ""}], author=HUMAN)
    assert doc.page().texts["tt"].answer_of == "q1"
    assert doc.changes_since(base).to_dict().get("questions", []) == []
    typed = doc.revision
    doc.apply_batch(
        [{"op": "set_text_content", "text_id": "tt", "content": "Case 2", "page_id": "p0"}],
        author=HUMAN,
    )
    (event,) = doc.changes_since(typed).to_dict()["questions"]
    assert event["answered"] is True and event["answers"] == ["tt"]
    # Emptied again: the answer goes, and that is reported.
    emptied = doc.revision
    doc.apply_batch(
        [{"op": "set_text_content", "text_id": "tt", "content": "", "page_id": "p0"}],
        author=HUMAN,
    )
    (event,) = doc.changes_since(emptied).to_dict()["questions"]
    assert event["answered"] is False and event["changed"] == ["tt"]


# ---------------------------------------------------------------- the default page


def test_the_default_page_settles_after_each_op_of_a_batch() -> None:
    """The case tests/js/settle shares with the board (test_pages_review_board.py)."""
    doc = Document()
    doc.apply_batch(
        [
            {"op": "add_page", "page_id": "p1", "name": "Loads"},
            {"op": "set_background", "color": "#000000", "page_id": "p1"},
        ],
        author=HUMAN,
    )
    doc.apply_batch(
        [{"op": "delete_page", "page_id": "p0"}, {"op": "add_page", "page_id": "x", "position": 0}],
        author=HUMAN,
    )
    assert doc.page_ids() == ("x", "p1")
    # After the delete the default is p1 (in p0's place); the new page copies it.
    assert doc.active_page_id == "p1"
    assert doc.page("x").background == "#000000"


def test_a_refused_batch_leaves_the_default_page_alone() -> None:
    doc = Document()
    doc.apply_dict({"op": "add_page", "page_id": "p1"})
    with pytest.raises(BatchError):
        doc.apply_batch(
            [
                {"op": "delete_page", "page_id": "p0"},
                {"op": "rename_page", "page_id": "nope", "name": "x"},
            ],
            author=HUMAN,
        )
    assert doc.active_page_id == "p0" and doc.page_ids() == ("p0", "p1")
    doc.apply_dict({"op": "add_page", "page_id": "p2"})
    assert doc.active_page_id == "p0"


def test_rolling_back_the_delete_of_the_default_page_makes_it_the_default_again() -> None:
    session = SketchSession(Document())
    session.apply_batch([_text("t0")], author=HUMAN)
    session.apply_batch([{"op": "add_page", "page_id": "p1"}], author=HUMAN)
    rev = session.apply_batch(
        [{"op": "delete_page", "page_id": "p0", "force": True}], author=HUMAN
    )["rev"]
    assert session.document.active_page_id == "p1"
    heard: list[dict[str, Any]] = []
    session.subscribe(heard.append)
    session.revert(rev, author=HUMAN)
    assert session.document.page_ids() == ("p0", "p1")
    assert session.document.active_page_id == "p0"
    (message,) = heard
    assert [h["page_id"] for h in message["structure"] if h.get("default")] == ["p0"]


def test_the_default_stays_where_someone_moved_it_since() -> None:
    doc = Document()
    doc.apply_batch(
        [{"op": "add_page", "page_id": "p1"}, {"op": "add_page", "page_id": "p2"}], author=HUMAN
    )
    rev = doc.apply_batch([{"op": "delete_page", "page_id": "p0"}], author=HUMAN).rev
    assert doc.active_page_id == "p1"
    doc.apply_batch([{"op": "delete_page", "page_id": "p1"}], author=HUMAN)
    assert doc.active_page_id == "p2"
    doc.revert_batch(rev, author=HUMAN)
    # The default moved on since (to p2, not the page chosen at p0's delete): it stays.
    assert doc.active_page_id == "p2"
