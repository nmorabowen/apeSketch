"""The ``presence`` tool (spec item 15): an agent shows its cursor, on a host or a file."""

from __future__ import annotations

from pathlib import Path

from agentkit import ok, refused, stamped_host

from apeSketch.agent import bodies
from apeSketch.agent.attach import AttachBackend
from apeSketch.agent.local import LocalBackend
from apeSketch.document import Document
from revkit import board


def test_the_presence_tool_over_a_live_host(tmp_path: Path) -> None:
    with stamped_host(tmp_path / "root", document=board()) as host:
        a = AttachBackend(tmp_path / "root", client="a")
        shown = ok(a, "presence", x=40, y=60, label="reading the plan", ttl=10)
        assert shown["shown"] is True
        (cursor,) = host.session.presence_cursors()
        assert cursor["actor"] == a.actor and cursor["label"] == "reading the plan"
        assert (cursor["x"], cursor["y"]) == (40.0, 60.0)
        assert ok(a, "presence", clear=True)["cleared"] is True
        assert host.session.presence_cursors() == []
        refused(a, "presence", "INVALID_ARGUMENT")  # no point
        refused(a, "presence", "INVALID_ARGUMENT", x=1)
        refused(a, "presence", "INVALID_ARGUMENT", x=1, y=2, ttl=500)
        refused(a, "presence", "INVALID_ARGUMENT", x=1, y=2, page="p9")
        refused(a, "presence", "INVALID_ARGUMENT", clear=True, x=1)
        refused(a, "presence", "INVALID_ARGUMENT", x=1, y=2, colour="red")


def test_the_presence_tool_on_a_board_file_checks_and_shows_to_nobody(tmp_path: Path) -> None:
    path = tmp_path / "board.ape"
    Document().save(path)
    local = LocalBackend(file=path, client="test")
    assert ok(local, "presence", x=1, y=2)["shown"] is True
    assert ok(local, "presence", clear=True)["cleared"] is True
    refused(local, "presence", "INVALID_ARGUMENT", x="no", y=2)
    tool = next(t for t in bodies.tools() if t["name"] == "presence")
    assert tool["inputSchema"]["additionalProperties"] is False


