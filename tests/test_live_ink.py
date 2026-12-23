"""The stroke being drawn is painted piece by piece (``tests/js/live_ink.mjs``, under node).

Each frame used to repaint the whole stroke, so a long one fell behind the
pen. Now a frame paints only what is new, and the result must not differ.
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
SCRIPT = Path(__file__).parent / "js" / "live_ink.mjs"


@pytest.fixture(scope="module")
def ink() -> dict[str, Any]:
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


@pytest.mark.parametrize("kind", ["pen", "fountain", "chalk"])
@pytest.mark.parametrize("tip", ["round", "square", "chisel"])
def test_pieces_paint_what_the_whole_stroke_would(ink: dict[str, Any], kind: str, tip: str) -> None:
    assert ink["same"][f"{kind} {tip}"] is True


def test_a_frame_costs_the_same_however_long_the_stroke(ink: dict[str, Any]) -> None:
    for key in ("pieces_per_frame", "ribbon_pieces_per_frame"):
        short, long = ink[key]
        assert 0 < long <= 1.5 * short, key
    assert ink["held_pieces"] < 200


def test_a_long_ribbon_is_filled_in_bounded_paths(ink: dict[str, Any]) -> None:
    largest, total = ink["long_fills"]
    assert largest <= 64
    assert total > 1500


def test_a_predicted_tip_is_faint_and_never_kept(ink: dict[str, Any]) -> None:
    assert ink["predicted"] == {"faint": 0.6, "settled": False, "boxed": True}


def test_predictions_are_capped_on_screen(ink: dict[str, Any]) -> None:
    assert ink["next"] == {
        "guess": [18, 0],
        "guess_zoomed_in": [12, 0],
        "browser": [25, 0],
        "browser_capped": [34, 0],
        "browser_silent": None,
        "at_rest": None,
        "first_point": None,
    }


def test_the_ribbon_drawn_in_frames_is_the_whole_ribbon(ink: dict[str, Any]) -> None:
    assert ink["ribbon_live"] == {"same": True, "boxed": True, "settles": True}
    assert ink["ribbon_steps"] == {"changed": 0, "same": True, "settled": True}


def test_plain_ink_goes_when_the_pressure_first_varies(ink: dict[str, Any]) -> None:
    assert ink["ribbon_late"] == {
        "plain_first": True, "wiped": True, "old_ink_boxed": True,
        "same": True, "boxed": True, "settles": True,
    }  # fmt: skip


def test_the_ribbon_keeps_corners_and_its_ends_follow_the_hand(ink: dict[str, Any]) -> None:
    assert ink["ribbon_corners"] is True
    assert ink["ribbon_ends"] == {"careful": True, "flick": True, "no_time": True}


def test_boxes_and_picks_cover_the_widest_ribbon(ink: dict[str, Any]) -> None:
    assert ink["ribbon_reach"] == {
        "widest": True, "boxes": True,
        "picks": [[True, False]] * 3, "mouse_picks": [True, False],
    }  # fmt: skip


def test_a_decorated_pen_line_is_as_wide_as_its_ribbon(ink: dict[str, Any]) -> None:
    assert ink["decorated"] == {"pen": True, "mouse": True}


@pytest.mark.parametrize("kind", ["pen", "fountain", "chalk"])
@pytest.mark.parametrize("tip", ["round", "square", "chisel"])
def test_a_tap_is_a_dot(ink: dict[str, Any], kind: str, tip: str) -> None:
    assert ink["dots"][f"{kind} {tip}"] is True
