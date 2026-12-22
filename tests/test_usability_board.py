"""The first usability fixes on the board (``tests/js/usability_board.mjs``, under node).

Lists typed in a text box used to be glued into one line when it closed,
because Chromium puts the ``<ul>`` inside the paragraph; and a lost host was
only a word in the shared status line.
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
SCRIPT = Path(__file__).parent / "js" / "usability_board.mjs"


@pytest.fixture(scope="module")
def board() -> dict[str, Any]:
    if NODE is None:
        pytest.skip("node is not installed")
    done = subprocess.run(
        [NODE, str(SCRIPT), str(STATIC)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout)
    return result


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("in_paragraph", [["ul", 0, "Alpha"], ["ul", 0, "Beta"]]),
        ("top_level", [["ol", 0, "One"], ["ol", 0, "Two"]]),
        (
            "text_around",
            [["p", 0, "Before"], ["ul", 0, "Item"], ["p", 0, "After"], ["p", 0, "Last"]],
        ),
        ("nested", [["ul", 0, "Outer"], ["ul", 1, "Inner"], ["ul", 0, "Next"]]),
        ("plain", [["p", 0, "One"], ["p", 0, ""], ["p", 0, "Two"]]),
        ("empty_item", [["ul", 0, "A"], ["ul", 0, ""]]),
        ("keeps_style_wrappers", ["DIV", "P", "B", "LI"]),
    ],
)
def test_lists_are_found_wherever_the_browser_puts_them(
    board: dict[str, Any], case: str, expected: list[Any]
) -> None:
    assert board["lists"][case] == expected


def test_the_save_alert_stays_until_the_board_is_in_step(board: dict[str, Any]) -> None:
    assert board["save_alert"] == [True, False, 2, True, True, False, 0]


def test_the_undo_toast_undoes_once_and_times_out(board: dict[str, Any]) -> None:
    assert board["undo_toast"] == [False, 'Deleted "Zapata"', ["Zapata"], True]


def test_the_board_exports_everything_drawn() -> None:
    """The host's default is the page rectangle, which the board never shows."""
    source = (STATIC / "board.js").read_text(encoding="utf-8")
    for fmt in ("svg", "pdf"):
        assert source.count(f"/api/export/{fmt}?") == source.count(
            f"/api/export/{fmt}?fit=content&"
        ) == 1
