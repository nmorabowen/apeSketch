"""The board side of spec item 17, run under node (``tests/js/pages_board.mjs``).

pages.js's helpers (deep links, the page order, the mirror of the page ops)
and history.js undoing across pages: each op is inverted and replayed on its
own page, whichever page the device shows; a deleted page comes back with its
objects. Skipped where node is not installed.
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
from apeSketch.session import SketchSession

NODE = shutil.which("node")
STATIC = Path(apeSketch.host.__file__).parent / "static"
SCRIPT = Path(__file__).parent / "js" / "pages_board.mjs"

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


def _doc() -> Document:
    doc = Document()
    doc.apply_batch(
        [
            {"op": "add_page", "page_id": "p1", "name": "Loads"},
            {"op": "add_text", "text_id": "t1", "content": "dead", "x": 0, "y": 0,
             "width": 100, "height": 30, "page_id": "p1"},
            {"op": "add_question", "question_id": "q1", "content": "Which?", "x": 0, "y": 100,
             "width": 300, "page_id": "p1"},
            {"op": "add_page", "page_id": "p2"},
        ],
        author="nico",
    )
    return doc


def _rollback(ops: list[dict[str, Any]], shown: str) -> dict[str, Any]:
    """A real host's rollback message for undoing ``ops``, and the Document before and after."""
    session = SketchSession(_doc())
    rev = session.apply_batch(ops, author="nico")["rev"]
    before = session.document.to_dict(history=False)
    heard: list[dict[str, Any]] = []
    session.subscribe(heard.append)
    session.revert(rev, author="nico")
    (message,) = heard
    after = session.document.to_dict(history=False)
    return {"before": before, "message": message, "after": after, "shown": shown}


FIXTURES = {
    # A device on p2 sees p1 come back where it was, with its text and question.
    "deleted_page_back": _rollback([{"op": "delete_page", "page_id": "p1", "force": True}], "p2"),
    # A device on the page the rollback takes away moves to the page in its place.
    "added_page_gone": _rollback(
        [{"op": "add_page", "page_id": "p3", "position": 0, "name": "New"},
         {"op": "add_text", "text_id": "t3", "content": "x", "x": 0, "y": 0, "width": 9,
          "height": 9, "page_id": "p3"}],
        "p3",
    ),
    "rename_and_move_back": _rollback(
        [{"op": "rename_page", "page_id": "p2", "name": "Notes"},
         {"op": "move_page", "page_id": "p2", "position": 0}],
        "p0",
    ),
}


@pytest.fixture(scope="module")
def board(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    assert NODE is not None
    path = tmp_path_factory.mktemp("pages") / "fixtures.json"
    path.write_text(json.dumps(FIXTURES), encoding="utf-8")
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


def test_deep_links_parse_and_format(board: dict[str, Any]) -> None:
    links = board["deep_links"]
    assert links["full"] == {
        "page": "p2",
        "obj": "t-q1",
        "region": {"x": 10, "y": 20.5, "width": 300, "height": 200},
    }
    assert links["page_only"] == {"page": "p 2", "obj": None, "region": None}
    assert links["bad_region"] == {"page": "p2", "obj": None, "region": None}
    assert links["qr"] is None and links["empty"] is None
    # The same link the agent tools give (agent/bodies.py deep_link).
    assert links["formatted"] == "#page=p+2&obj=t-q1&region=10,20.5,300,200"


def test_the_board_mirrors_the_page_ops(board: dict[str, Any]) -> None:
    steps = board["page_ops"]
    assert steps["added"] == {
        "order": ["p0", "p3", "p1", "p2"],
        "background": "#202020",
        "name": "New",
    }
    assert steps["moved"] == ["p3", "p1", "p2", "p0"]
    assert steps["renamed"] == {"name": None, "label": "Page 2"}
    # The default page went: the page now in its place (here: the last) is the default.
    assert steps["deleted"] == {"deleted": "p0", "order": ["p3", "p1", "p2"], "default": "p2"}
    assert steps["fallback"] == "b" and steps["fallback_middle"] == "c"
    assert steps["last_refused"] is None
    assert steps["unknown_order"] == ["b", "a"]
    assert steps["new_id"] is True and steps["not_a_page_op"] is None


def test_undo_works_on_each_ops_own_page(board: dict[str, Any]) -> None:
    result = board["undo_across_pages"]
    assert result["first_pages"] == ["p0"] and result["second_pages"] == ["p1"]
    assert result["p0"] == [] and result["p1"] == []
    assert result["redo_p1"] == ["s1"]


def test_undo_brings_a_deleted_page_back_with_what_it_held(board: dict[str, Any]) -> None:
    result = board["undo_delete_page"]
    assert result["gone"] == ["p0", "p2"]
    assert result["applied"] == result["total"]
    assert result["order"] == ["p0", "p1", "p2"]
    assert result["name"] == "Loads" and result["background"] == "#123456"
    assert result["z"] == ["a", "b"] and result["group"] == "g"
    assert result["redone"] == ["p0", "p2"]


def test_undo_of_add_rename_and_move(board: dict[str, Any]) -> None:
    result = board["undo_add_rename_move"]
    assert result["after"] == {"order": ["p9", "p1", "p0", "p2"], "name": "Notes"}
    assert result["order"] == ["p0", "p1", "p2"] and result["name"] is None


def test_a_step_on_a_page_that_is_gone_is_skipped(board: dict[str, Any]) -> None:
    gone = board["undo_on_deleted_page"]
    assert gone == {"result": None, "order": ["p0", "p1"], "can_undo": False}
    assert board["redo_add_taken"] == {"result": None, "name": "Theirs"}


def test_a_rollback_that_changes_pages_lands_on_every_board(board: dict[str, Any]) -> None:
    got = board["rollbacks"]
    assert got["deleted_page_back"] == {
        "order": ["p0", "p1", "p2"], "shown": "p2", "pages_ok": True, "default": "p0",
    }
    assert got["added_page_gone"] == {
        "order": ["p0", "p1", "p2"], "shown": "p0", "pages_ok": True, "default": "p0",
    }
    assert got["rename_and_move_back"] == {
        "order": ["p0", "p1", "p2"], "shown": "p0", "pages_ok": True, "default": "p0",
    }
