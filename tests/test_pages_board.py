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

NODE = shutil.which("node")
STATIC = Path(apeSketch.host.__file__).parent / "static"
SCRIPT = Path(__file__).parent / "js" / "pages_board.mjs"

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


@pytest.fixture(scope="module")
def board() -> dict[str, Any]:
    assert NODE is not None
    done = subprocess.run(
        [NODE, str(SCRIPT), str(STATIC)],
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
