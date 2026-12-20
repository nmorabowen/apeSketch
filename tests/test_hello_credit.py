"""A person's board is credited in the revision log by the name in its hello.

Ops with no author of their own (an edit, a page op, an undo batch) used to be
recorded with an empty author, so the history panel showed "unknown" for the
person's own work (Phase 2 acceptance, 2026-12-19).
"""

from __future__ import annotations

import time
from pathlib import Path

from livehost import LiveHost
from revkit import board

NAME = "web-test1"


def _edit(content: str) -> dict[str, object]:
    """One edit with no author of its own, as the board sends it."""
    return {"type": "op", "op": {"op": "set_text_content", "text_id": "t1", "content": content}}


def _authors(host: LiveHost, since: int) -> list[str]:
    return [r.author for r in host.session.document.changes_since(since).revisions]


def _wait(host: LiveHost, rev: int) -> None:
    """Until the host is at ``rev`` (the sender gets no echo of its own op)."""
    deadline = time.monotonic() + 10
    while host.session.document.revision < rev:
        assert time.monotonic() < deadline, "the op never landed"
        time.sleep(0.02)


def test_an_edit_and_a_page_op_are_credited_to_the_hello_name(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board()) as host:
        start = host.session.document.revision
        with host.ws() as client:
            client.send({"type": "hello", "author": NAME, "role": "capture"})
            client.send(_edit("x"))
            client.send({"type": "op", "op": {"op": "add_page", "page_id": "p9"}})
            client.send({"type": "ops", "ops": [
                {"op": "set_text_content", "text_id": "t1", "content": "y"},
            ]})
            _wait(host, start + 3)
        assert _authors(host, start) == [NAME, NAME, NAME]


def test_an_op_s_own_author_wins_and_nothing_is_stamped(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board()) as host:
        start = host.session.document.revision
        with host.ws() as client:
            client.send({"type": "hello", "author": NAME})
            client.send({"type": "op", "op": {
                "op": "add_text", "text_id": "t9", "content": "z", "x": 0, "y": 0,
                "width": 50, "height": 20, "author": "web-other"}})
            _wait(host, start + 1)
        assert _authors(host, start) == ["web-other"]
        assert host.session.document.page().texts["t9"].author == "web-other"


def test_without_a_hello_or_with_an_odd_name_the_author_stays_empty(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board()) as host:
        start = host.session.document.revision
        with host.ws() as client:
            client.send(_edit("a"))
            _wait(host, start + 1)
            client.send({"type": "hello", "author": 42})
            client.send(_edit("b"))
            _wait(host, start + 2)
            client.send({"type": "hello", "author": " web\u202e-x\n" + "y" * 100 + " "})
            client.send(_edit("c"))
            _wait(host, start + 3)
        first, second, third = _authors(host, start)
        assert first == "" and second == ""
        assert third.startswith("web-x") and len(third) == 64 and "\u202e" not in third
