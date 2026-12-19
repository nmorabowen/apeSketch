"""The board side of spec item 10, run under node (``tests/js/structure_undo.mjs``).

The kind modules and history.js run as in the browser, against a stand-in for
board.js's kind services. Covers the undo stacking bugs fixed with item 10:
undoing an erase puts the object back at its old place in ``z_order`` (not on
top), and redo after a partial erase keeps the new piece directly above the
first one. Skipped where node is not installed.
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
SCRIPT = Path(__file__).parent / "js" / "structure_undo.mjs"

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


def test_undo_of_an_erase_puts_the_object_back_in_place(board: dict[str, Any]) -> None:
    case = board["undo_erase"]
    assert case["erased"] == ["b", "c"]
    assert case["undone"] == ["a", "b", "c"]
    assert case["redone"] == ["b", "c"]


def test_redo_of_a_partial_erase_keeps_the_piece_above_the_first(board: dict[str, Any]) -> None:
    case = board["partial_erase"]
    assert case["erased"] == ["a", "b", "LONG", "piece", "cross"]
    assert case["undone"] == ["a", "b", "LONG", "cross"]
    assert case["redone"] == ["a", "b", "LONG", "piece", "cross"]


def test_undo_of_an_erase_puts_the_object_back_in_its_group_and_frame(
    board: dict[str, Any],
) -> None:
    case = board["erase_restores_structure"]
    assert case["frame_after_erase"] == ["c"]
    assert case["z"] == ["f", "a", "b", "c"]
    assert case["group"] == "g"
    assert case["frame"] == ["a", "c"]


def test_moving_a_frame_on_the_board_carries_its_children_and_undoes(
    board: dict[str, Any],
) -> None:
    case = board["move_frame"]
    assert case["moved"] == {"frame": [10, 5], "stroke": [10, 5]}
    assert case["undone"] == {"frame": [0, 0], "stroke": [0, 0]}


def test_reorder_on_the_board_matches_the_host_and_undoes(board: dict[str, Any]) -> None:
    expected = {
        "front": ["a", "c", "d", "b"],
        "back": ["b", "a", "c", "d"],
        "forward": ["a", "c", "b", "d"],
        "backward": ["b", "a", "c", "d"],
        "1": ["a", "b", "c", "d"],
    }
    for to, after in expected.items():
        assert board["reorder"][to] == {"after": after, "undone": ["a", "b", "c", "d"]}, to


def test_lock_on_the_board_refuses_and_undoes_per_object(board: dict[str, Any]) -> None:
    case = board["lock"]
    assert case["both"] == [True, True]
    assert case["kept"] == {"a_x": 0, "b": True}
    assert case["undone"] == [True, False]


def test_group_and_ungroup_on_the_board_undo(board: dict[str, Any]) -> None:
    case = board["group"]
    assert case == {"grouped": ["a", "b"], "ungrouped": [], "regrouped": ["a", "b"], "undone": []}


def test_clear_page_keeps_a_locked_frame_and_undo_brings_back_the_rest(
    board: dict[str, Any],
) -> None:
    case = board["clear_page"]
    # The locked frame f and the child it holds stay; b goes and comes back in place.
    assert case["cleared"] == ["f", "a"]
    assert case["z"] == case["before"]
    assert case["group"] == ["a", "b"] and case["frame"] == ["a"] and case["locked"] is True


def test_clear_page_with_nothing_locked_empties_the_page_and_undoes(board: dict[str, Any]) -> None:
    case = board["clear_page_all"]
    assert case["cleared"] == []
    assert case["z"] == case["before"] and case["frame"] == ["b"]


def test_moving_a_group_on_the_board_moves_every_kind(board: dict[str, Any]) -> None:
    assert board["group_move"] == {"text": [4, 6], "stroke": [3, 4]}


def test_shapes_pictures_and_styled_strokes_follow_the_generic_structure(
    board: dict[str, Any],
) -> None:
    case = board["shapes"]
    # A locked shape refuses transform, style and erase on the board as on the host.
    assert case["lockedShape"] == {"x": 10, "fill": None, "present": True}
    # A frame carries a shape, an SVG picture and a dashed, arrow-headed stroke.
    assert case["carried"] == {"shape": [17, 3], "picture": [107, 3], "stroke": [7, 3],
                               "dash": "dashed"}
    # Erasing the group of shape + stroke, then undo: same places, group, frame, style.
    assert case["erased"] == ["f", "pic", "top"]
    assert case["restored"] == {"z": case["before"], "group": ["s", "sh"],
                                "frame": ["pic", "s", "sh"], "style": "arrow"}
    # erase_shape, then undo: the shape is back at its old z place, not on top.
    assert case["eraseShapeUndo"]["z"] == case["eraseShapeUndo"]["z0"]
