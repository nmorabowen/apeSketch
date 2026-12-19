"""The board side of the pages, questions and ids review fixes, under node.

``tests/js/pages_review.mjs`` runs the cases.

Each case is fed what a real host sent and compared with what the host's
Document holds after it:

- maps keyed by wire ids (pages, every kind's objects) are safe for a page or
  object called ``__proto__`` or ``constructor`` (a file saved before the host
  refused such ids), and ``Object.prototype`` is never touched;
- the default page settles after each op, on the board as on the host;
- a rollback marks the default page (rolling back the delete of the default
  page makes it the default again);
- this device's ops still on their way to the host when a rollback lands are
  applied again on what it set (an op it sent before it heard of the reverted
  revision is not), and a page it just added stays;
- ``answer_of`` is kept only for a question on the page, an empty typed answer
  is no answer yet, and page names lose control and bidi characters as on the host.

Skipped where node is not installed.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

import apeSketch.host
from apeSketch.document import Document
from apeSketch.ops.page import page_name
from apeSketch.session import SketchSession

NODE = shutil.which("node")
STATIC = Path(apeSketch.host.__file__).parent / "static"
SCRIPT = Path(__file__).parent / "js" / "pages_review.mjs"
HUMAN = "web-1"
A = "agent:a#1"

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


def _text(text_id: str, page_id: str = "p0", x: float = 10, **more: Any) -> dict[str, Any]:
    return {
        "op": "add_text",
        "text_id": text_id,
        "content": text_id,
        "x": x,
        "y": 10,
        "width": 60,
        "height": 20,
        "page_id": page_id,
        **more,
    }


def _state(doc: Document) -> dict[str, Any]:
    return doc.to_dict(history=False)


def _settle() -> dict[str, Any]:
    doc = Document()
    doc.apply_batch(
        [
            {"op": "add_page", "page_id": "p1", "name": "Loads"},
            {"op": "set_background", "color": "#000000", "page_id": "p1"},
        ],
        author=HUMAN,
    )
    before = _state(doc)
    ops = [
        {"op": "delete_page", "page_id": "p0"},
        {"op": "add_page", "page_id": "x", "position": 0},
    ]
    doc.apply_batch(ops, author=HUMAN)
    return {
        "before": before,
        "ops": ops,
        "host": {
            "order": list(doc.page_ids()),
            "default": doc.active_page_id,
            "x_background": doc.page("x").background,
        },
    }


def _default_back() -> dict[str, Any]:
    session = SketchSession(Document())
    session.apply_batch([_text("t0")], author=HUMAN)
    session.apply_batch([{"op": "add_page", "page_id": "p1"}], author=HUMAN)
    rev = session.apply_batch(
        [{"op": "delete_page", "page_id": "p0", "force": True}], author=HUMAN
    )["rev"]
    before = _state(session.document)
    heard: list[dict[str, Any]] = []
    session.subscribe(heard.append)
    session.revert(rev, author=HUMAN)
    (message,) = heard
    return {
        "before": before,
        "message": message,
        "host": {
            "order": list(session.document.page_ids()),
            "default": session.document.active_page_id,
        },
    }


def _in_flight(local: dict[str, Any], *, sent_before: bool) -> dict[str, Any]:
    """An agent edits X (revision R); a person's move ``local`` is in flight when R is reverted.

    ``sent_before``: the board sent ``local`` before it heard of R (the host
    applied it before R, so the rollback found nothing in its way).
    """
    session = SketchSession(Document())
    session.apply_batch([_text("X"), _text("Y", x=200)], author=A)
    start = _state(session.document)
    start_rev = session.document.revision
    if sent_before:
        session.apply_dict(dict(local))  # the person's move lands before R
    heard: list[dict[str, Any]] = []
    session.subscribe(heard.append)
    rev = session.apply_batch(
        [{"op": "set_text_content", "text_id": "X", "content": "agent words", "page_id": "p0"}],
        author=A,
    )["rev"]
    session.revert(rev, author=HUMAN)
    if not sent_before:
        session.apply_dict(dict(local))  # still on its way: lands after the rollback
    agent_batch, rollback = (m for m in heard if m["type"] in ("batch", "rollback"))
    assert rollback["type"] == "rollback"
    page = session.document.page("p0")
    return {
        "start": start,
        "start_rev": start_rev,
        "agent_batch": agent_batch,
        "rollback": rollback,
        "local": local,
        "sent_before": sent_before,
        "host": {
            oid: {
                "x": page.texts[oid].x,
                "y": page.texts[oid].y,
                "content": page.texts[oid].content,
            }
            for oid in ("X", "Y")
        },
    }


def _page_in_flight() -> dict[str, Any]:
    session = SketchSession(Document())
    rev = session.apply_batch(
        [{"op": "add_page", "page_id": "pa", "name": "Agent"}, _text("ta", "pa")], author=A
    )["rev"]
    start = _state(session.document)
    heard: list[dict[str, Any]] = []
    session.subscribe(heard.append)
    session.revert(rev, author=HUMAN)
    local = {"op": "add_page", "page_id": "pg-mine01", "name": "", "position": 2}
    session.apply_dict(dict(local))
    (rollback,) = (m for m in heard if m["type"] == "rollback")
    return {
        "start": start,
        "rev": rev,
        "rollback": rollback,
        "local": local,
        "host": {"order": list(session.document.page_ids())},
    }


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
    # What a host serves for it (the snapshot a board loads).
    return Document.from_dict(data).to_dict(history=False)


def _answers() -> dict[str, Any]:
    doc = Document()
    doc.apply_batch([{**_text("q-host"), "op": "add_text"}], author=HUMAN)
    doc.apply_batch(
        [
            {
                "op": "add_question",
                "question_id": "q1",
                "content": "Which?",
                "x": 100,
                "y": 100,
                "width": 400,
                "height": 250,
                "prompt_height": 50,
                "page_id": "p0",
            }
        ],
        author=A,
    )
    start = _state(doc)
    ops = [
        {
            "op": "add_stroke",
            "stroke_id": "s-ok",
            "points": [[1, 1, 0], [2, 2, 0]],
            "answer_of": "q1",
            "page_id": "p0",
        },
        {
            "op": "add_stroke",
            "stroke_id": "s-gone",
            "points": [[1, 1, 0], [2, 2, 0]],
            "answer_of": "nope",
            "page_id": "p0",
        },
        {**_text("t-empty", x=200), "y": 200, "content": "", "answer_of": "q1"},
        {**_text("t-ghost", x=600), "answer_of": "nope"},
    ]
    doc.apply_batch(ops, author=HUMAN)
    page = doc.page()
    links = {oid: obj.answer_of for oid, obj in {**page.strokes, **page.texts}.items()}
    return {"start": start, "ops": ops, "host": {"links": links}}


NAMES = ["Loads\u202e", "\u2066Calc\u2069", "A\x00B\x1bC", "  Plan \u200f ", "Plain name"]


def _fixtures() -> dict[str, Any]:
    move_x = {"op": "move", "ids": ["X"], "dx": 30, "dy": 5, "page_id": "p0"}
    move_xy = {"op": "move", "ids": ["X", "Y"], "dx": 30, "dy": 5, "page_id": "p0"}
    return {
        "settle": _settle(),
        "default_back": _default_back(),
        "in_flight": _in_flight(move_x, sent_before=False),
        "in_flight_two": _in_flight(move_xy, sent_before=False),
        "sent_before": _in_flight(move_x, sent_before=True),
        "page_in_flight": _page_in_flight(),
        "old_file": _old_file(),
        "answers": _answers(),
        "names": {"raw": NAMES, "host": [page_name(n) for n in NAMES]},
    }


@pytest.fixture(scope="module")
def fixtures() -> dict[str, Any]:
    return _fixtures()


@pytest.fixture(scope="module")
def board(tmp_path_factory: pytest.TempPathFactory, fixtures: dict[str, Any]) -> dict[str, Any]:
    assert NODE is not None
    path = tmp_path_factory.mktemp("pages-review") / "fixtures.json"
    path.write_text(json.dumps(fixtures), encoding="utf-8")
    done = subprocess.run(
        [NODE, str(SCRIPT), str(STATIC), str(path)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout)
    return result


def test_maps_keyed_by_wire_ids_are_safe(board: dict[str, Any]) -> None:
    got = board["maps"]
    assert got["prototype_clean"] is True
    assert got["proto_pages"] == ["p0", "constructor", "toString", "__proto__"]
    assert got["valueOf_delete"] == ["p0", "p1"]
    assert got["kind_of_constructor"] is None and got["object_of_toString"] is None
    assert got["fresh_page_texts"] == []
    assert got["cell_constructor"] is None


def test_a_file_saved_before_the_rule_works_on_the_board(board: dict[str, Any]) -> None:
    got = board["old_file"]
    assert got["order"] == ["p0", "constructor"]
    assert got["kinds"] == {"__proto__": "text", "toString": "text"}
    assert got["after_erase"] == ["__proto__"]
    assert got["moved_x"] == 15
    assert got["prototype_clean"] is True


def test_the_board_settles_the_default_page_as_the_host(
    board: dict[str, Any], fixtures: dict[str, Any]
) -> None:
    assert board["settle"] == fixtures["settle"]["host"]


def test_a_rollback_makes_the_deleted_default_page_the_default_again(
    board: dict[str, Any], fixtures: dict[str, Any]
) -> None:
    assert board["default_back"] == fixtures["default_back"]["host"]


@pytest.mark.parametrize("case", ["in_flight", "in_flight_two", "sent_before"])
def test_ops_on_their_way_land_on_what_the_rollback_set(
    case: str, board: dict[str, Any], fixtures: dict[str, Any]
) -> None:
    assert board[case] == fixtures[case]["host"]


def test_a_page_this_device_just_added_survives_a_rollback(
    board: dict[str, Any], fixtures: dict[str, Any]
) -> None:
    got = board["page_in_flight"]
    assert got["order"] == fixtures["page_in_flight"]["host"]["order"]
    # The same rollback heard before the board sent its add_page takes nothing extra.
    assert got["without_log"] == ["p0"]


def test_answers_on_the_board_follow_the_host(
    board: dict[str, Any], fixtures: dict[str, Any]
) -> None:
    got = board["answers"]
    host = {oid: link for oid, link in fixtures["answers"]["host"]["links"].items() if link}
    assert got["links"] == host
    # The empty typed answer is linked but no answer yet; typing makes it one.
    assert got["count_empty"] == 1 and got["count_typed"] == 2


def test_page_names_are_cleaned_as_the_host_cleans_them(
    board: dict[str, Any], fixtures: dict[str, Any]
) -> None:
    assert board["names"] == fixtures["names"]["host"]


def test_the_board_knows_when_its_page_goes(board: dict[str, Any]) -> None:
    assert board["takes_page"] == {
        "own_delete": True,
        "other_page": False,
        "last_page": False,
        "rename": False,
        "drops": True,
        "listed": False,
        "kept": False,
    }
