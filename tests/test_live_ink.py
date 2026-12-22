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
    short, long = ink["pieces_per_frame"]
    assert long <= 1.5 * short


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
