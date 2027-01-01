"""Questions (spec item 14): the kind, the linking rule, what agents read, the board mirror.

A question is a card with a prompt band and an answer zone below it. A
person's stroke that ends, or text box placed, with its centre in an open
question's zone answers it (``answer_of``), in the same revision; the board
(``static/kinds/answers.js``) applies the same rule, checked here under node.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

import apeSketch.host
from apeSketch.agent.bodies import TOOLS
from apeSketch.document import Document
from apeSketch.errors import BatchError, DocumentError
from apeSketch.export import page_to_svg
from apeSketch.kinds.question import HINT, QuestionObject, answers_of, link_answer
from apeSketch.ops import op_from_dict
from apeSketch.questions import question_view
from apeSketch.schema import BATCH_SCHEMA, DOCUMENT_SCHEMA, OPS_SCHEMA, load_schema

HUMAN = "web-1"
A = "agent:a#1"

NODE = shutil.which("node")
STATIC = Path(apeSketch.host.__file__).parent / "static"
SCRIPT = Path(__file__).parent / "js" / "question_board.mjs"


def ask(qid: str = "q3", x: float = 100, y: float = 100, **more: Any) -> dict[str, Any]:
    """A question card at (x, y), 400 wide: band 50 tall, zone the 200 below it."""
    return {
        "op": "add_question",
        "question_id": qid,
        "content": "Which load case governs?",
        "x": x,
        "y": y,
        "width": 400,
        "height": 250,
        "prompt_height": 50,
        **more,
    }


def live(sid: str, points: list[list[float]], author: str = HUMAN) -> list[dict[str, Any]]:
    """A stroke drawn live: begin, one append, end."""
    return [
        {"op": "begin_stroke", "stroke_id": sid, "author": author},
        {"op": "append_points", "stroke_id": sid, "points": [[*p, 0] for p in points]},
        {"op": "end_stroke", "stroke_id": sid},
    ]


def typed(tid: str, x: float, y: float, author: str = HUMAN, **more: Any) -> dict[str, Any]:
    return {"op": "add_text", "text_id": tid, "content": "LC2", "x": x, "y": y, "width": 100,
            "height": 30, "author": author, **more}


def draw(doc: Document, sid: str, points: list[list[float]], author: str = HUMAN) -> int:
    for op in live(sid, points, author):
        doc.apply_dict(op)
    return doc.revision


def asked(**more: Any) -> Document:
    doc = Document()
    doc.apply_batch([ask(**more)], author=A)
    return doc


# ---------------------------------------------------------------- the zone and the rule


def test_a_question_gets_its_band_and_zone() -> None:
    doc = asked()
    q = doc.page().questions["q3"]
    assert q.zone() == (100, 150, 400, 200)
    assert q.status == "open" and q.author == A
    # No prompt_height: the band fits the prompt; no height: the zone is 200 tall.
    doc.apply_batch([{"op": "add_question", "question_id": "q4", "content": "Why?", "y": 600}],
                    author=A)
    q4 = doc.page().questions["q4"]
    assert q4.prompt_height >= 16 and q4.height == q4.prompt_height + 200 and q4.width == 480


def test_a_stroke_ending_in_the_zone_answers_the_question() -> None:
    doc = asked()
    draw(doc, "s1", [[150, 200], [250, 260]])
    draw(doc, "s2", [[150, 20], [250, 60]])  # above the card
    draw(doc, "s3", [[120, 120], [160, 140]])  # in the band, not the zone
    page = doc.page()
    assert page.strokes["s1"].answer_of == "q3"
    assert page.strokes["s2"].answer_of is None
    assert page.strokes["s3"].answer_of is None
    assert [s.id for s in answers_of(page, "q3")] == ["s1"]


def test_the_centre_decides_not_where_the_stroke_starts() -> None:
    doc = asked()
    # Starts in the band, its points' box centre (300, 175) is in the zone.
    draw(doc, "s1", [[300, 130], [300, 220]])
    # Ends below the card, its centre (300, 350) on the zone's bottom edge: inside.
    draw(doc, "s2", [[300, 340], [300, 360]])
    # Starts in the zone, but its centre (300, 360) is below the card.
    draw(doc, "s3", [[300, 320], [300, 400]])
    page = doc.page()
    assert page.strokes["s1"].answer_of == "q3"
    assert page.strokes["s2"].answer_of == "q3"
    assert page.strokes["s3"].answer_of is None


def test_a_typed_answer_links_and_an_explicit_answer_of_wins() -> None:
    doc = asked()
    doc.apply_dict(typed("t1", 200, 200))  # centre (250, 215): in the zone
    doc.apply_dict(typed("t2", 200, 10))  # above
    doc.apply_dict(typed("t3", 200, 200, answer_of=""))  # in the zone, but "answers nothing"
    doc.apply_dict(typed("t4", 900, 900, answer_of="q3"))  # far away, linked by name
    page = doc.page()
    assert page.texts["t1"].answer_of == "q3"
    assert page.texts["t2"].answer_of is None
    assert page.texts["t3"].answer_of is None
    assert page.texts["t4"].answer_of == "q3"
    assert [t.id for t in answers_of(page, "q3")] == ["t1", "t4"]


def test_overlapping_zones_the_topmost_question_wins() -> None:
    doc = asked()
    doc.apply_batch([ask("q4", x=300, y=120)], author=A)  # on top, its zone overlaps q3's
    draw(doc, "s1", [[350, 200], [370, 220]])  # in both zones
    draw(doc, "s2", [[150, 200], [170, 220]])  # in q3's only
    assert doc.page().strokes["s1"].answer_of == "q4"
    assert doc.page().strokes["s2"].answer_of == "q3"
    doc.apply_dict({"op": "reorder", "ids": ["q3"], "to": "front"})
    draw(doc, "s3", [[350, 200], [370, 220]])
    assert doc.page().strokes["s3"].answer_of == "q3"
    assert doc.page().strokes["s1"].answer_of == "q4"  # a link never follows the stack


def test_agent_ink_added_strokes_and_closed_questions_are_not_linked() -> None:
    doc = asked()
    draw(doc, "s1", [[150, 200], [250, 260]], author=A)
    doc.apply_dict(typed("t1", 200, 200, author=A))
    doc.apply_dict({"op": "add_stroke", "stroke_id": "s2", "author": HUMAN,
                    "points": [[150, 200, 0], [250, 260, 1]]})
    doc.apply_dict({"op": "add_stroke", "stroke_id": "s3", "author": HUMAN, "answer_of": "q3",
                    "points": [[1, 1, 0], [2, 2, 1]]})
    page = doc.page()
    assert page.strokes["s1"].answer_of is None and page.texts["t1"].answer_of is None
    assert page.strokes["s2"].answer_of is None
    assert page.strokes["s3"].answer_of == "q3"
    doc.apply_batch([{"op": "set_question", "question_id": "q3", "status": "answered"}], author=A)
    draw(doc, "s4", [[150, 200], [250, 260]])
    assert doc.page().strokes["s4"].answer_of is None


def test_moving_an_answer_keeps_its_link_and_set_answer_of_changes_it() -> None:
    doc = asked()
    draw(doc, "s1", [[150, 200], [250, 260]])
    draw(doc, "s2", [[900, 900], [950, 950]])
    doc.apply_dict({"op": "move", "ids": ["s1"], "dx": 2000, "dy": 0})
    doc.apply_dict({"op": "move", "ids": ["s2"], "dx": -700, "dy": -700})
    page = doc.page()
    assert page.strokes["s1"].answer_of == "q3"  # moved out: still an answer
    assert page.strokes["s2"].answer_of is None  # moved in: still not
    doc.apply_dict({"op": "set_answer_of", "ids": ["s2"], "question_id": "q3"})
    doc.apply_dict({"op": "set_answer_of", "ids": ["s1"], "question_id": None})
    assert [s.id for s in answers_of(doc.page(), "q3")] == ["s2"]
    with pytest.raises(DocumentError, match="no question|unknown question"):
        doc.apply_dict({"op": "set_answer_of", "ids": ["s2"], "question_id": "nope"})
    with pytest.raises(DocumentError, match="cannot answer"):
        doc.apply_dict({"op": "set_answer_of", "ids": ["q3"], "question_id": "q3"})


def test_an_agent_links_the_persons_ink_only_by_naming_it() -> None:
    doc = asked()
    draw(doc, "s1", [[900, 900], [950, 950]])
    op = {"op": "set_answer_of", "ids": ["s1"], "question_id": "q3"}
    with pytest.raises(BatchError):
        doc.apply_batch([op], author=A)
    doc.apply_batch([op], author=A, allow_foreign=["s1"])
    assert doc.page().strokes["s1"].answer_of == "q3"


def test_recognised_text_is_stored_as_the_agent_wrote_it() -> None:
    doc = asked()
    draw(doc, "s1", [[150, 200], [250, 260]])
    draw(doc, "s2", [[260, 200], [300, 260]])
    doc.apply_batch(
        [{"op": "set_recognised_text", "ids": ["s1", "s2"], "text": "LC2: 1.2D + 1.6L"}],
        author=A, allow_foreign=["s1", "s2"],
    )
    page = doc.page()
    assert page.strokes["s1"].recognised_text == page.strokes["s2"].recognised_text
    view = question_view(page, page.questions["q3"])
    assert view["recognised"] == ["LC2: 1.2D + 1.6L"] and view["ink"] == 2
    doc.apply_batch([{"op": "set_recognised_text", "ids": ["s1"], "text": None}], author=A,
                    allow_foreign=["s1"])
    assert doc.page().strokes["s1"].recognised_text is None
    doc.apply_dict(typed("t1", 900, 900))
    with pytest.raises(DocumentError, match="unknown stroke"):
        doc.apply_dict({"op": "set_recognised_text", "ids": ["t1"], "text": "x"})


def test_a_locked_question_refuses_edits_but_still_takes_answers() -> None:
    doc = asked()
    doc.apply_dict({"op": "set_lock", "ids": ["q3"], "locked": True})
    with pytest.raises(DocumentError, match="locked"):
        doc.apply_dict({"op": "set_question", "question_id": "q3", "content": "x"})
    draw(doc, "s1", [[150, 200], [250, 260]])
    assert doc.page().strokes["s1"].answer_of == "q3"


def test_a_card_too_small_for_its_zone_is_refused() -> None:
    doc = asked()
    with pytest.raises(DocumentError):
        doc.apply_dict({"op": "set_question", "question_id": "q3", "height": 60})
    with pytest.raises(DocumentError):
        op_from_dict({"op": "set_question", "question_id": "q3"})  # nothing to change
    with pytest.raises(DocumentError):
        op_from_dict({**ask("q9"), "status": "maybe"})


# ---------------------------------------------------------------- what agents read


def test_changes_since_reports_the_question_answered() -> None:
    doc = asked()
    base = doc.revision
    draw(doc, "s1", [[150, 200], [250, 260]])
    doc.apply_dict(typed("t1", 200, 220))
    changes = doc.changes_since(base).to_dict()
    assert changes["questions"] == [
        {
            "question": "q3",
            "page_id": "p0",
            "content": "Which load case governs?",
            "status": "open",
            "answered": True,
            "answers": ["s1", "t1"],
            "agent_answers": [],
            "changed": ["s1", "t1"],
            "by": HUMAN,
            "rev": doc.revision,
        }
    ]


def test_changes_since_names_a_new_question_and_says_nothing_without_questions() -> None:
    doc = Document()
    draw(doc, "s1", [[0, 0], [10, 10]])
    assert "questions" not in doc.changes_since(0).to_dict()
    base = doc.revision
    doc.apply_batch([ask()], author=A)
    (event,) = doc.changes_since(base).to_dict()["questions"]
    assert event["question"] == "q3" and event["answered"] is False and event["by"] == A
    assert event["answers"] == [] and event["changed"] == []
    # Unrelated ink afterwards reports no question.
    base = doc.revision
    draw(doc, "s2", [[900, 900], [950, 950]])
    assert "questions" not in doc.changes_since(base).to_dict()


def test_an_answer_erased_since_is_reported_as_changed() -> None:
    doc = asked()
    draw(doc, "s1", [[150, 200], [250, 260]])
    base = doc.revision
    doc.apply_dict({"op": "erase", "ids": ["s1"]})
    (event,) = doc.changes_since(base).to_dict()["questions"]
    assert event["answered"] is False and event["changed"] == ["s1"]


def test_an_agent_asks_waits_and_reads_through_the_tools(tmp_path: Path) -> None:
    from apeSketch.agent import bodies
    from apeSketch.agent.local import LocalBackend

    path = tmp_path / "board.ape"
    Document().save(path)
    agent = LocalBackend(file=path, client="test")
    asked_ = bodies.call(agent, "apply", {"ops": [ask()], "base_revision": 0})
    assert asked_["ok"], asked_
    rev = asked_["rev"]
    # The person answers (here: a stroke linked by name, as a board's typed answer is).
    done = bodies.call(agent, "apply", {
        "ops": [{"op": "add_stroke", "stroke_id": "", "answer_of": "q3",
                 "points": [[150, 200, 0], [250, 260, 1]]}],
        "base_revision": rev,
    })
    assert done["ok"], done
    waited = bodies.call(agent, "wait_for_change", {"rev": rev, "timeout": 0})
    (event,) = waited["questions"]
    assert event["question"] == "q3" and event["answered"] is True
    changes = bodies.call(agent, "changes_since", {"rev": rev})
    assert changes["questions"] == waited["questions"]
    read = bodies.call(agent, "questions", {"id": "q3"})
    assert read["ok"] and [a["id"] for a in read["questions"][0]["answers"]] == event["answers"]
    assert bodies.call(agent, "questions", {"id": "nope"})["error"]["code"] == "INVALID_ARGUMENT"
    quiet = bodies.call(agent, "wait_for_change", {"rev": done["rev"], "timeout": 0})
    assert quiet["changed"] is False and "questions" not in quiet


def test_the_questions_tool_reads_a_question_and_its_answers() -> None:
    names = {tool.name for tool in TOOLS}
    assert "questions" in names
    doc = asked()
    draw(doc, "s1", [[150, 200], [250, 260]])
    doc.apply_dict(typed("t1", 200, 300))
    page = doc.page()
    view = question_view(page, page.questions["q3"])
    assert view["answered"] is True and view["typed"] == ["LC2"]
    assert [a["id"] for a in view["answers"]] == ["s1", "t1"]
    region = view["answer_region"]
    assert region["x"] <= 100 and region["y"] <= 150
    assert region["x"] + region["width"] >= 500 and region["y"] + region["height"] >= 350


# ---------------------------------------------------------------- rollback, save, export


def test_rolling_back_the_stroke_that_answered_takes_the_answer_away() -> None:
    doc = asked()
    end = draw(doc, "s1", [[150, 200], [250, 260]])
    doc.revert_batch(end, author=HUMAN)
    assert "s1" not in doc.page().strokes
    assert answers_of(doc.page(), "q3") == []
    # Rolling back the link alone (set_answer_of) restores the earlier link.
    draw(doc, "s2", [[150, 200], [250, 260]])
    doc.apply_dict({"op": "set_answer_of", "ids": ["s2"], "question_id": None})
    doc.revert_batch(doc.revision, author=HUMAN)
    assert doc.page().strokes["s2"].answer_of == "q3"


def test_rolling_back_the_question_leaves_its_answers_linked_to_nothing_on_the_page() -> None:
    doc = Document()
    rev = doc.apply_batch([ask()], author=A).rev
    draw(doc, "s1", [[150, 200], [250, 260]])
    doc.revert_batch(rev, author=A)
    page = doc.page()
    assert "q3" not in page.questions and page.strokes["s1"].answer_of == "q3"
    doc.revert_batch(doc.revision, author=A)  # the question comes back, with its answer
    assert [s.id for s in answers_of(doc.page(), "q3")] == ["s1"]


def test_questions_and_answers_save_and_load(tmp_path: Path) -> None:
    doc = asked(blocks=[{"kind": "p", "indent": 0, "runs": [{"text": "Which "},
                                                             {"text": "M_u", "math": True}]}])
    draw(doc, "s1", [[150, 200], [250, 260]])
    doc.apply_dict(typed("t1", 200, 300))
    doc.apply_batch([{"op": "set_recognised_text", "ids": ["s1"], "text": "LC2"}], author=A,
                    allow_foreign=["s1"])
    first = tmp_path / "a.apesketch.json"
    second = tmp_path / "b.apesketch.json"
    doc.save(first)
    again = Document.load(first)
    again.save(second)
    assert first.read_bytes() == second.read_bytes()
    page = again.page()
    assert page.strokes["s1"].answer_of == "q3" and page.strokes["s1"].recognised_text == "LC2"
    assert page.texts["t1"].answer_of == "q3"
    assert [o.id for o in answers_of(page, "q3")] == ["s1", "t1"]
    # A stroke or text that answers nothing saves no answer_of (older files stay as they were).
    data = json.loads(first.read_text(encoding="utf-8"))
    saved = data["pages"]["p0"]
    assert saved["questions"]["q3"]["kind"] == "question"
    plain = Document()
    draw(plain, "s9", [[0, 0], [5, 5]])
    assert "answer_of" not in plain.page().strokes["s9"].to_dict()


def test_the_document_validates_against_the_schemas() -> None:
    jsonschema = pytest.importorskip("jsonschema")
    referencing = pytest.importorskip("referencing")
    from apeSketch.schema import all_schemas

    registry: Any = referencing.Registry().with_resources(
        (uri, referencing.Resource.from_contents(schema)) for uri, schema in all_schemas().items()
    )

    def validator(schema: dict[str, Any]) -> Any:
        return jsonschema.validators.validator_for(schema)(schema, registry=registry)

    doc = asked()
    draw(doc, "s1", [[150, 200], [250, 260]])
    doc.apply_dict(typed("t1", 200, 300))
    doc.apply_batch([{"op": "set_recognised_text", "ids": ["s1"], "text": "LC2"}], author=A,
                    allow_foreign=["s1"])
    validator(load_schema(DOCUMENT_SCHEMA)).validate(doc.to_dict())
    ops = validator(load_schema(OPS_SCHEMA))
    for op in (ask(), {"op": "set_question", "question_id": "q3", "status": "answered"},
               {"op": "set_answer_of", "ids": ["s1"], "question_id": None},
               {"op": "set_recognised_text", "ids": ["s1"], "text": "x"},
               typed("t2", 0, 0, answer_of="q3")):
        ops.validate(op)
        ops.validate(op_from_dict(op).to_dict())
    batch = load_schema(BATCH_SCHEMA)
    changes = validator({"$ref": batch["$id"] + "#/$defs/changes"})
    changes.validate(doc.changes_since(0).to_dict())
    with pytest.raises(jsonschema.ValidationError):
        ops.validate({**ask(), "status": "maybe"})


def test_export_draws_the_card_its_zone_and_its_answers_count() -> None:
    doc = asked()
    svg = page_to_svg(doc.page())
    assert 'data-question-id="q3"' in svg and HINT in svg
    draw(doc, "s1", [[150, 200], [250, 260]])
    svg = page_to_svg(doc.page())
    assert "1 answer" in svg and 'data-status="open"' in svg
    doc.apply_dict({"op": "set_question", "question_id": "q3", "status": "answered"})
    assert "Answered (1)" in page_to_svg(doc.page())


def test_link_answer_ignores_objects_that_cannot_answer() -> None:
    doc = asked()
    page = doc.page()
    q = page.questions["q3"]
    assert link_answer(page, q) is None
    assert isinstance(q, QuestionObject)


# ---------------------------------------------------------------- the board mirror


CASES: dict[str, list[list[dict[str, Any]]]] = {
    "ink": [
        [ask()],
        live("s1", [[150, 200], [250, 260]]),
        live("s2", [[150, 20], [250, 60]]),
        live("s3", [[300, 130], [300, 220]]),
        live("s4", [[300, 320], [300, 400]]),
        live("s5", [[150, 200], [250, 260]], author=A),
    ],
    "typed": [
        [ask()],
        [typed("t1", 200, 200)],
        [typed("t2", 200, 10)],
        [typed("t3", 200, 200, answer_of="")],
        [typed("t4", 900, 900, answer_of="q3")],
        [typed("t5", 200, 200, author=A)],
    ],
    "overlap": [
        [ask()],
        [ask("q4", x=300, y=120)],
        live("s1", [[350, 200], [370, 220]]),
        live("s2", [[150, 200], [170, 220]]),
        [{"op": "reorder", "ids": ["q3"], "to": "front", "page_id": "p0"}],
        live("s3", [[350, 200], [370, 220]]),
    ],
    "status_and_ops": [
        [ask()],
        live("s1", [[150, 200], [250, 260]]),
        [{"op": "set_question", "question_id": "q3", "status": "answered", "page_id": "p0"}],
        live("s2", [[150, 200], [250, 260]]),
        [{"op": "set_answer_of", "ids": ["s2"], "question_id": "q3", "page_id": "p0"}],
        [{"op": "set_answer_of", "ids": ["s1"], "question_id": None, "page_id": "p0"}],
        [{"op": "set_recognised_text", "ids": ["s2"], "text": "LC2", "page_id": "p0"}],
        [{"op": "add_stroke", "stroke_id": "s3", "author": HUMAN, "page_id": "p0",
          "points": [[150, 200, 0], [250, 260, 1]]}],
        [{"op": "move", "ids": ["s2"], "dx": 2000, "dy": 0, "page_id": "p0"}],
        [{"op": "set_question", "question_id": "q3", "content": "Why?", "x": 120,
          "height": 300, "page_id": "p0"}],
    ],
    "erase_and_undo": [
        [ask()],
        live("s1", [[150, 200], [250, 260]]),
        [{"op": "set_recognised_text", "ids": ["s1"], "text": "LC2", "page_id": "p0"}],
        [{"op": "erase", "ids": ["s1"], "page_id": "p0"}],
        [{"op": "erase", "ids": ["q3"], "page_id": "p0"}],
    ],
}


def _host_state(steps: list[list[dict[str, Any]]]) -> dict[str, Any]:
    doc = Document()
    for step in steps:
        for op in step:
            doc.apply_dict(op)
    page = doc.page()
    links = {oid: obj.answer_of for oid, obj in {**page.strokes, **page.texts}.items()}
    read = {oid: s.recognised_text for oid, s in page.strokes.items() if s.recognised_text}
    questions = {
        qid: {
            "box": [q.x, q.y, q.width, q.height, q.prompt_height],
            "status": q.status,
            "content": q.content,
            "answers": [o.id for o in answers_of(page, qid)],
        }
        for qid, q in page.questions.items()
    }
    return {"links": links, "read": read, "questions": questions, "z": list(page.z_order)}


@pytest.fixture(scope="module")
def board() -> dict[str, Any]:
    if NODE is None:
        pytest.skip("node is not installed")
    done = subprocess.run(
        [NODE, str(SCRIPT), str(STATIC)],
        input=json.dumps({"cases": CASES}),
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout)
    return result


@pytest.mark.parametrize("name", list(CASES))
def test_the_board_links_what_the_host_links(board: dict[str, Any], name: str) -> None:
    got = board[name]["after"]
    want = _host_state(CASES[name])
    assert got["links"] == want["links"]
    assert got["read"] == want["read"]
    assert got["z"] == want["z"]
    for qid, q in want["questions"].items():
        mine = got["questions"][qid]
        assert {k: mine[k] for k in q} == q, qid


@pytest.mark.parametrize("name", list(CASES))
def test_undoing_every_step_on_the_board_leaves_an_empty_page(
    board: dict[str, Any], name: str
) -> None:
    undone = board[name]["undone"]
    assert undone["z"] == [] and undone["links"] == {} and undone["questions"] == {}


def test_the_board_cards_label_and_typed_answers(board: dict[str, Any]) -> None:
    labels = {name: case["after"]["questions"] for name, case in board.items() if name in CASES}
    assert labels["ink"]["q3"]["label"] == "2 answers"
    assert labels["status_and_ops"]["q3"]["label"] == "Answered (1)"
    typed_case = board["probe"]
    assert typed_case["inZone"] == {"answer_of": "q", "width": 94}
    assert typed_case["nearEdge"] == {"answer_of": "q", "width": 40}
    assert typed_case["outside"] is None
    # A mouse click may type with the pen tool; a stylus or finger tap stays ink.
    assert typed_case["clicks"] == {
        "mouse": True, "pen": False, "touch": False, "band": False, "closed": False,
    }
    assert typed_case["hits"] == {"band": True, "zoneInside": False, "border": True}
