"""The ``history`` and ``restore`` tools (spec item 16): on a live host and on a board file.

The rules are in ``tests/test_history.py``; here they arrive as tool envelopes,
with the actor the host gave the agent.
"""

from __future__ import annotations

from pathlib import Path

from agentkit import ok, refused, stamped_host

from apeSketch.agent.attach import AttachBackend
from apeSketch.agent.local import LocalBackend
from apeSketch.document import Document
from revkit import HUMAN, board, page_state, stroke, text


def _state(doc: Document) -> object:
    return page_state(doc.page())


def test_the_history_and_restore_tools_on_a_live_host(tmp_path: Path) -> None:
    with stamped_host(tmp_path / "root", document=board()) as host:
        a = AttachBackend(tmp_path / "root", client="a")
        made = ok(
            a,
            "apply",
            ops=[text("", "agent note", 500)],
            base_revision=1,
            note="agent work",
        )
        note_id = made["ids"]["0"]
        snapshot = _state(host.session.document)
        host.post("/api/op", {**stroke("ink-1", 300), "author": HUMAN, "page_id": "p0"})

        listed = ok(a, "history", limit=5)
        assert [e["rev"] for e in listed["entries"]][-1] == 1
        assert listed["entries"][1]["note"] == "agent work"
        assert ok(a, "history", page="p0", before=made["rev"])["entries"][0]["rev"] == 1

        # The person's stroke is not the agent's: it must be named.
        error = refused(a, "restore", "REFUSED", rev=made["rev"])
        assert error["foreign"] == ["ink-1"]
        done = ok(a, "restore", rev=made["rev"], allow_foreign=["ink-1"], note="stroke was a slip")
        assert done["restored"] == made["rev"] and done["revision"] == done["rev"]
        assert _state(host.session.document) == snapshot
        assert note_id in host.session.document.page().texts
        last = ok(a, "changes_since", rev=done["rev"] - 1)["revisions"][-1]
        assert last["note"] == f"restore to r{made['rev']}: stroke was a slip"

        assert refused(a, "restore", "REFUSED", rev=made["rev"])["reason"] == "empty"
        refused(a, "restore", "INVALID_ARGUMENT", rev=999)
        refused(a, "restore", "INVALID_ARGUMENT")
        refused(a, "restore", "INVALID_ARGUMENT", rev=made["rev"], note="two\nlines")
        refused(a, "history", "INVALID_ARGUMENT", limit=0.5)


def test_the_history_and_restore_tools_on_a_board_file(tmp_path: Path) -> None:
    path = tmp_path / "board.ape"
    board().save(path)
    backend = LocalBackend(file=path, client="t")
    made = ok(backend, "apply", ops=[text("", "agent note", 500)], base_revision=1, note="mine")
    assert [e["note"] for e in ok(backend, "history")["entries"]][:2] == ["mine", "the board"]
    done = ok(backend, "restore", rev=1)
    assert done["restored"] == 1 and done["page"] == "p0" and done["saved"]
    assert made["ids"]["0"] not in Document.load(path).page().texts
    assert ok(backend, "history")["entries"][0]["note"] == "restore to r1"
    refused(backend, "restore", "REFUSED", rev=1)
