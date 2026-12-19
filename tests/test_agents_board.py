"""The board's agent cursors and Agents panel, run under node (``tests/js/agents_board.mjs``).

``static/presence.js`` holds the cursor store and its drawing; ``static/agentpanel.js``
the list of recent agent batches with Undo, the plain-words refusals and the panel's
behaviour against a stand-in for the DOM. Both are kept out of ``board.js`` so they run
here. Skipped where node is not installed. What only a browser shows is in the spec's
Phase 2 notes (item 15).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

import apeSketch.host
from livehost import LiveHost
from revkit import HUMAN, A, text
from revkit import board as a_board

NODE = shutil.which("node")
STATIC = Path(apeSketch.host.__file__).parent / "static"
SCRIPT = Path(__file__).parent / "js" / "agents_board.mjs"
ROWS = Path(__file__).parent / "js" / "agent_rows.mjs"

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


@pytest.fixture(scope="module")
def board() -> dict[str, Any]:
    assert NODE is not None
    done = subprocess.run(
        [NODE, str(SCRIPT), str(STATIC)],
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout)
    return result


def test_cursors_lapse_when_not_refreshed_and_a_message_is_the_whole_list(
    board: dict[str, Any],
) -> None:
    case = board["presence"]
    assert case["first"] == ["agent:a#1", "agent:b#1"]  # p1, expired and malformed ones left out
    assert case["next"] == 2000  # the earliest lapse, in ms
    assert case["label"] == "agent:b#1"  # no label: the actor
    assert case["later"] == ["agent:a#1"]
    assert case["end"] == {"live": 0, "next": None, "size": 0}
    assert case["replaced"] == 0
    assert board["colors"] == {"same": True, "palette": True}


def test_cursors_draw_on_the_overlay_in_screen_sized_units(board: dict[str, Any]) -> None:
    draw = board["draw"]
    assert draw["texts"] == ["a#1 \u00b7 agent a"] and draw["balanced"]  # the actor, then its label
    assert draw["fonts"] == ["6px x"]  # 12 screen px at zoom 2
    assert draw["tip"] == [100, 50]  # the arrow's tip is the point


def test_the_panel_lists_agent_batches_that_can_still_be_undone(board: dict[str, Any]) -> None:
    case = board["recent"]
    # r4 took r2 back and r8 took r3 back (both stay gone); r6's rollback was itself
    # rolled back, so r5 is on the board again; the person's r1 and the rollbacks are no batches.
    assert case["revs"] == [9, 5]
    assert case["who"] == "c#1" and case["objects"] == 3
    assert case["limited"] == [9] and case["empty"] == 0
    assert board["ago"] == ["just now", "30 s ago", "5 min ago", "3 h ago", "", ""]


def test_a_chain_of_rollbacks_is_read_to_where_the_batch_is_now(board: dict[str, Any]) -> None:
    # [rev, the revision Undo sends, the rollback that brought the batch back]
    chain = board["chain"]
    assert chain["plain"] == [[5, 5, None]]
    assert chain["gone"] == []  # r6 took it back
    assert chain["back"] == [[5, 7, 7]]  # r7 took r6 back: on the board, undone by rolling r7 back
    assert chain["gone_again"] == []  # r8 took r7 back: it is off the board, whatever r7 says
    assert chain["back_again"] == [[5, 9, 9]]
    assert "rolls r7 back" in chain["title"] and chain["title"].startswith("Undo r5 again")
    assert chain["title_plain"].startswith("Undo r9: take back")
    assert chain["done"] == "undid r5 again (rolled back r7): a#1: note 5"


def test_undo_of_a_batch_brought_back_rolls_back_its_last_rollback(board: dict[str, Any]) -> None:
    chained = board["chained"]
    assert chained["when"] == "r5 · back since r7 · 2 objects"
    assert "rolls r7 back" in chained["title"]
    # The refusal names the revision the host was asked for, as the host's own message does.
    assert chained["refused"].startswith("Can't undo r7: object o5 was changed afterwards")
    assert chained["asked"] == [7, 7]  # never r5: the host refuses it as already rolled back
    assert chained["status"] == "undid r5 again (rolled back r7): a#1: note 5"
    assert chained["rows_after"] == []  # r5 is off the board again


def test_a_refusal_is_said_in_plain_words_naming_the_object(board: dict[str, Any]) -> None:
    said = board["refusal"]
    assert said["conflict"] == (
        "Can't undo r7: text t1 \"Dead load second line i…\", gone (not on the page now) "
        "was changed afterwards by a later edit. Undo that edit first, or fix it by hand."
    )
    # Its background or the page itself (its name, its place): the host names the page.
    assert said["background"].startswith("Can't undo r7: page p0 was changed afterwards")
    assert said["many"].count("and 2 more") == 1
    assert "too old" in said["old"] and "r12" in said["reverted"]
    assert "nothing to undo" in said["empty"] and "not in this board's history" in said["unknown"]
    assert said["other"] == "Can't undo r7: something broke"
    assert said["nobody"] == "Can't undo r7: status 500"
    assert said["ids"] == ["t1"] and said["no_ids"] == []
    assert said["label_gone"] == "zz (not on the page now)"


def test_the_panel_undoes_a_batch_and_reports_a_refusal(board: dict[str, Any]) -> None:
    panel = board["panel"]
    assert panel["rows"] == [
        {"name": "b#1: note 3", "when": "r3 · 2 objects · 3 min ago", "button": "Undo last"},
        {"name": "a#1: note 2", "when": "r2 · 2 objects", "button": "Undo"},
    ]
    assert panel["undone"]["reverts"] == [3]
    assert panel["undone"]["status"] == "undid r3: b#1: note 3"
    refused = panel["refused"]
    assert refused["reverts"] == [3, 2] and refused["selected"] == [["t1"]]
    assert refused["error"] is True
    assert "Can't undo r2" in refused["note"] and "(selected on the page)" in refused["note"]
    assert panel["failed"].startswith("Can't undo r2")
    assert panel["still_rows"] >= 1


def _rows(host: LiveHost) -> list[dict[str, Any]]:
    """The panel's rows for the host's journal, as ``board.js`` reads it."""
    assert NODE is not None
    status, changes = host.get("/api/changes?since=0")
    assert status == 200, changes
    done = subprocess.run(
        [NODE, str(ROWS), str(STATIC)],
        input=json.dumps(changes["revisions"]),
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    rows: list[dict[str, Any]] = json.loads(done.stdout)
    return rows


def test_the_panel_and_the_host_agree_along_a_chain_of_rollbacks(tmp_path: Path) -> None:
    """r is rolled back, brought back, rolled back again: at each step the panel lists
    what is on the board and sends the revision the host accepts."""
    with LiveHost(tmp_path / "root", document=a_board()) as host:
        document = host.session.document

        def revert(rev: int) -> tuple[int, dict[str, Any]]:
            return host.post("/api/revert", {"rev": rev, "author": HUMAN})

        batch = document.apply_batch([text("a-note", "by the agent", 700)], author=A).rev
        assert [(row["rev"], row["target"], row["backBy"]) for row in _rows(host)][0] == (
            batch,
            batch,
            None,
        )
        status, first = revert(batch)
        assert status == 200 and document.page().get("a-note") is None
        assert batch not in [row["rev"] for row in _rows(host)]  # off the board: not listed

        status, second = revert(first["rev"])  # the person brings it back
        assert status == 200 and document.page().get("a-note") is not None
        row = next(row for row in _rows(host) if row["rev"] == batch)
        assert (row["target"], row["backBy"]) == (second["rev"], second["rev"])
        assert f"rolls r{second['rev']} back" in row["title"]
        # The batch itself is refused, and the host names the same revision the panel sends.
        status, refused = revert(batch)
        assert status == 409 and refused["reason"] == "reverted"
        assert f"roll back revision {second['rev']} to undo it again" in refused["message"]

        status, third = revert(row["target"])
        assert status == 200, third
        assert document.page().get("a-note") is None
        assert batch not in [row["rev"] for row in _rows(host)]
        # And once more round: four rollbacks on it, so it is on the board again.
        status, fourth = revert(third["rev"])
        assert status == 200 and document.page().get("a-note") is not None
        row = next(row for row in _rows(host) if row["rev"] == batch)
        assert row["target"] == fourth["rev"]
        assert revert(row["target"])[0] == 200 and document.page().get("a-note") is None
