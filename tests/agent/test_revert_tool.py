"""The ``revert`` tool on a live host (attach mode): spec item 2.0, ADR 0016 A2.

The rules themselves are in ``tests/test_revert.py``; here they arrive through
``POST /api/revert`` as tool envelopes, with the actor the host gave the agent.
"""

from __future__ import annotations

from pathlib import Path

from agentkit import ok, refused, stamped_host

from apeSketch.agent.attach import AttachBackend
from revkit import HUMAN, board, stroke, text


def test_the_revert_tool_on_a_live_host(tmp_path: Path) -> None:
    with stamped_host(tmp_path / "root", document=board()) as host:
        a = AttachBackend(tmp_path / "root", client="a")
        b = AttachBackend(tmp_path / "root", client="b")
        made = ok(
            a,
            "apply",
            ops=[
                text("", "agent note", 500),
                {"op": "set_text_content", "text_id": "t1", "content": "agent was here"},
            ],
            base_revision=1,
            allow_foreign=["t1"],
        )
        note_id = made["ids"]["0"]
        host.post("/api/op", {**stroke("ink-1", 300), "author": HUMAN, "page_id": "p0"})

        # Another agent must say which objects it would change.
        error = refused(b, "revert", "REFUSED", rev=made["rev"])
        assert error["foreign"] == [note_id, "t1"]

        # A later edit by the person is a refusal that names the object, not a retry.
        host.post("/api/op", {"op": "set_text_style", "text_id": "t1", "bold": True})
        error = refused(a, "revert", "REFUSED", rev=made["rev"])
        assert error["reason"] == "conflict" and error["changed"] == ["t1"]
        host.post("/api/revert", {"rev": host.session.document.revision, "author": HUMAN})

        undone = ok(a, "revert", rev=made["rev"], note="wrong load case")
        assert undone["reverted"] == made["rev"] and undone["revision"] == undone["rev"]
        page = host.session.document.page()
        assert page.get(note_id) is None and page.texts["t1"].content == "first"
        assert "ink-1" in page.strokes
        last = ok(a, "changes_since", rev=undone["rev"] - 1)["revisions"][-1]
        assert last["note"] == f"revert r{made['rev']}: wrong load case"

        error = refused(a, "revert", "REFUSED", rev=made["rev"])
        assert error["reason"] == "reverted" and error["reverted_by"] == undone["rev"]
        refused(a, "revert", "INVALID_ARGUMENT", rev=999)
        refused(a, "revert", "INVALID_ARGUMENT")
        refused(a, "revert", "INVALID_ARGUMENT", rev=made["rev"], note="two\nlines")
