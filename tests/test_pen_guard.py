"""Palm rejection and finger drawing (``tests/js/pen_guard.mjs``, under node).

A palm resting on the tablet used to end the pen's stroke and zoom the page,
and a finger could never draw.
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
SCRIPT = Path(__file__).parent / "js" / "pen_guard.mjs"


@pytest.fixture(scope="module")
def guard() -> dict[str, Any]:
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


def test_a_palm_during_a_stroke_never_reaches_the_board(guard: dict[str, Any]) -> None:
    assert guard["palm_during_stroke"] == ["down pen1", "move pen1", "up pen1"]


def test_a_palm_stays_ignored_until_it_lifts(guard: dict[str, Any]) -> None:
    assert guard["palm_outlives_pen"] == ["down pen1", "up pen1", "down touch2"]


def test_a_hovering_pen_keeps_palms_out(guard: dict[str, Any]) -> None:
    assert guard["palm_under_hover"] == ["move pen1", "down touch2"]


def test_a_palm_just_before_the_pen_gives_the_view_back(guard: dict[str, Any]) -> None:
    assert guard["palm_first"] == {
        "log": ["down touch2", "move touch2", "drop 2", "down pen1"],
        "x": 0,
    }


def test_a_long_pan_keeps_its_view_when_the_pen_lands(guard: dict[str, Any]) -> None:
    assert guard["pan_then_pen"]["x"] == 50


def test_one_finger_draws_once_it_moves(guard: dict[str, Any]) -> None:
    assert guard["finger_draws"]["quiet"] == []
    assert guard["finger_draws"]["log"] == [
        "down touch2",
        "move touch2",
        "move touch2",
        "up touch2",
    ]


def test_a_tap_and_a_held_finger_reach_the_tool(guard: dict[str, Any]) -> None:
    assert guard["finger_tap"] == ["down touch2", "up touch2"]
    assert guard["finger_held_still"] == ["down touch2"]


def test_a_pinch_moves_the_page_and_leaves_no_ink(guard: dict[str, Any]) -> None:
    assert guard["pinch"] == [
        "down touch2",
        "down touch3",
        "move touch3",
        "up touch2",
        "move touch3",
        "up touch3",
    ]


def test_the_pen_takes_over_from_a_drawing_palm(guard: dict[str, Any]) -> None:
    assert guard["pen_over_finger_ink"] == [
        "down touch2",
        "move touch2",
        "discard",
        "up touch2",
        "drop 2",
        "down pen1",
    ]


def test_a_cancelled_finger_leaves_no_ink(guard: dict[str, Any]) -> None:
    assert guard["cancelled_finger"][-2:] == ["discard", "up touch2"]


def test_a_finger_draws_until_a_pen_is_seen_or_the_person_chooses(guard: dict[str, Any]) -> None:
    # new device, after a pen, after a reload, chosen on, chosen off
    assert guard["choice"] == {"steps": [True, False, False, True, False], "told": [True]}
