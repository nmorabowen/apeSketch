"""The board's side of a rollback, run under node (``tests/js/rollback_board.mjs``).

A rollback that puts objects back reaches the boards as one ``rollback``
message, a patch built from the host's result (``revert.rollback_patch``).
Here the host rolls back every scenario of ``revkit`` (one per op), and the
board's own ``rollback.js``, with the kind registry as the browser runs it,
applies what the host sent to a copy of the page as it was. Each must end
equal to the host's page, so the board needs no rule of its own for any op.
Skipped where node is not installed.
"""

from __future__ import annotations

import copy
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

import apeSketch.host
from apeSketch.ops import op_from_dict
from apeSketch.revert import rollback_patch
from revkit import HUMAN, SCENARIOS, A, board, stroke, text

NODE = shutil.which("node")
STATIC = Path(apeSketch.host.__file__).parent / "static"
SCRIPT = Path(__file__).parent / "js" / "rollback_board.mjs"

LATER_INK = "ink-after"


def _fixture(name: str) -> dict[str, Any] | None:
    """The page before and after rolling back scenario ``name``, and the patch the host built.

    The person draws a stroke after the scenario, so the rollback leaves later ink and the
    draw order has something to merge with. ``None`` when the rollback has a wire form.
    """
    doc = board()
    rev = doc.apply_batch(copy.deepcopy(SCENARIOS[name]), author=HUMAN).rev
    doc.apply(op_from_dict({**stroke(LATER_INK, 700, author=HUMAN), "page_id": "p0"}))
    before = doc.page().to_dict()
    result = doc.revert_batch(rev, author=HUMAN)
    if result.wire is not None:
        return None
    return {"before": before, "after": doc.page().to_dict(), "patch": list(result.patch)}


def _run(fixtures: dict[str, Any], tmp_path: Path) -> dict[str, Any]:
    assert NODE is not None
    path = tmp_path / "fixtures.json"
    path.write_text(json.dumps(fixtures), encoding="utf-8")
    done = subprocess.run(
        [NODE, str(SCRIPT), str(STATIC), str(path)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout)
    return result


# One fixture per scenario whose rollback goes out as a ``rollback`` message; the others only take
# away what they created and go out as a batch of erases (``test_rollback_broadcast.py``).
FIXTURES: dict[str, dict[str, Any]] = {
    name: made for name in SCENARIOS if (made := _fixture(name)) is not None
}


@pytest.fixture(scope="module")
def applied(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    if NODE is None:
        pytest.skip("node is not installed")
    return _run(FIXTURES, tmp_path_factory.mktemp("rollback"))


def test_most_scenarios_need_the_rollback_message() -> None:
    # Only the scenarios that just create objects (and set a background) have a wire form.
    assert len(FIXTURES) >= len(SCENARIOS) - 12
    for name in ("set_text_content", "erase_stroke", "set_cell", "reorder_front", "clear_page"):
        assert name in FIXTURES


@pytest.mark.skipif(NODE is None, reason="node is not installed")
@pytest.mark.parametrize("name", list(FIXTURES))
def test_the_board_ends_where_the_host_did(name: str, applied: dict[str, Any]) -> None:
    result = applied[name]
    assert result["ok"], f"{name}: board {result.get('got')} != host {result.get('want')}"
    assert result.get("background", True)


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_a_rollback_leaves_what_the_board_is_drawing_and_reports_what_went(
    applied: dict[str, Any],
) -> None:
    cases = applied["_cases"]
    assert cases["local_stroke_kept"] and cases["open_flag_kept"]
    assert cases["removed"] and cases["erased_reported"] == ["stroke:a"]
    assert cases["page_made"]


def test_the_patch_names_what_changed_and_nothing_else() -> None:
    doc = board()
    background = doc.page().background
    rev = doc.apply_batch(
        [
            text("a-note", "agent note", 500),
            {"op": "set_text_content", "text_id": "t1", "content": "agent was here"},
            {"op": "erase_stroke", "stroke_id": "s2"},
            {"op": "set_background", "color": "#202020"},
        ],
        author=A,
        allow_foreign=["t1", "s2"],
    ).rev
    doc.apply(op_from_dict({**stroke("later", 900, author=HUMAN), "page_id": "p0"}))
    before = {"p0": doc.page().copy()}
    result = doc.revert_batch(rev, author=A)
    (patch,) = result.patch
    assert patch["page_id"] == "p0"
    assert set(patch["set"]) == {"t1", "s2"} and patch["remove"] == ["a-note"]
    assert patch["set"]["t1"]["content"] == "first"
    assert patch["set"]["s2"]["author"] == HUMAN  # an erased stroke is back with its author
    assert patch["background"] == background
    assert patch["z_order"] == doc.page().z_order and "later" in patch["z_order"]
    assert "t2" not in patch["set"]  # untouched objects are not sent
    # The patch is a pure function of the two states.
    after = {"p0": doc.page()}
    assert rollback_patch(before, after, {"p0": ["a-note", "t1", "s2"]}) == tuple(result.patch)
