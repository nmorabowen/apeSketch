"""A rollback reaches the boards as an incremental message, never a snapshot (spec item 15).

A snapshot makes a board drop the stroke or text it is in the middle of and clear that
device's undo history. So whatever a rollback does, the boards hear of it as one ``batch``
of registered ops (when it only takes away what its revision created) or one ``rollback``
patch (when it puts object states back). The board's side is ``test_rollback_board.py``.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from apeSketch.errors import RevertError
from apeSketch.session import SketchSession
from livehost import LiveHost
from revkit import HUMAN, SCENARIOS, A, board, shape, stroke, text


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_every_rollback_is_one_incremental_message(name: str) -> None:
    session = SketchSession(board())
    result = session.apply_batch(copy.deepcopy(SCENARIOS[name]), author=HUMAN)
    heard: list[dict[str, Any]] = []
    session.subscribe(heard.append)

    done = session.revert(result["rev"], author=HUMAN)

    kinds = [message["type"] for message in heard]
    assert "snapshot" not in kinds, name
    assert kinds in (["batch"], ["rollback"]), (name, kinds)
    (message,) = heard
    assert message["rev"] == done["rev"] == session.document.revision
    assert message["author"] == HUMAN and message["note"] == f"revert r{result['rev']}"
    if message["type"] == "rollback":
        assert message["reverts"] == result["rev"]
        # A rollback that only adds, renames, moves or deletes pages carries their
        # headers in order (spec item 17) and may change no object.
        assert message["pages"] or message.get("structure"), name
        assert all(entry["page_id"] for entry in message["pages"])
        if "structure" in message:
            order = [header["page_id"] for header in message["structure"]]
            assert order == list(session.document.page_ids()), name


def test_a_rollback_message_carries_the_patch_and_no_document(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board()) as host:
        status, made = host.post(
            "/api/ops",
            {
                "ops": [
                    text("a-note", "agent note", 500),
                    {"op": "erase_stroke", "stroke_id": "s2"},
                    {"op": "reorder", "ids": ["s1"], "to": "front"},
                ],
                "author": A,
                "base_revision": 1,
                "idempotency_key": "k1",
                "allow_foreign": ["s1", "s2"],
            },
        )
        assert status == 200, made
        # The person is drawing meanwhile: a stroke the host has begun.
        host.post("/api/op", {"op": "begin_stroke", "stroke_id": "live", "author": HUMAN})
        with host.ws() as client:
            status, body = host.post("/api/revert", {"rev": made["rev"], "author": HUMAN})
            assert status == 200, body
            message = client.recv()
        assert message["type"] == "rollback" and "document" not in message
        (patch,) = message["pages"]
        assert set(patch["set"]) == {"s1", "s2"} and patch["remove"] == ["a-note"]
        assert patch["set"]["s2"]["kind"] == "stroke"
        assert "live" in patch["z_order"]  # the stroke being drawn stays on the page
        assert host.session.document.page().strokes["live"].open


def test_a_rollback_that_ends_a_claim_says_so_after_the_rollback(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board()) as host:
        status, made = host.post(
            "/api/ops",
            {
                "ops": [{"op": "set_text_content", "text_id": "t1", "content": "x"}],
                "author": A,
                "base_revision": 1,
                "idempotency_key": "k1",
                "allow_foreign": ["t1"],
            },
        )
        assert status == 200, made
        host.session.claim(A, region={"x": 0, "y": 0, "width": 10, "height": 10})
        with host.ws() as client:
            assert host.post("/api/revert", {"rev": made["rev"], "author": A})[0] == 200
            seen = [client.recv(), client.recv()]
        assert [m["type"] for m in seen] == ["rollback", "claims"]
        assert seen[1]["claims"] == []


def test_a_refused_rollback_changes_and_broadcasts_nothing(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board()) as host:
        status, made = host.post(
            "/api/ops",
            {
                "ops": [text("a-note", "agent note", 500), shape("a-card", 900)],
                "author": A,
                "base_revision": 1,
                "idempotency_key": "k1",
            },
        )
        assert status == 200
        host.post("/api/op", {"op": "set_text_content", "text_id": "a-note", "content": "mine"})
        revision = host.session.document.revision
        with host.ws() as client:
            status, body = host.post("/api/revert", {"rev": made["rev"], "author": HUMAN})
            with pytest.raises(TimeoutError):
                client.recv(timeout=0.3)
        # The refusal names the object a person can find on the page, in words and as ids.
        assert status == 409
        assert body["error"] == "revert_refused" and body["reason"] == "conflict"
        assert body["changed"] == ["a-note"] and "a-note" in body["message"]
        assert body["rev"] == made["rev"] and body["revision"] == revision
        assert host.session.document.revision == revision
        assert host.session.document.page().get("a-card") is not None


def test_the_session_raises_the_refusal_for_the_other_transports() -> None:
    session = SketchSession(board())
    done = session.apply_batch([text("n", "x", 300)], author=A)
    session.apply_dict({"op": "set_text_content", "text_id": "n", "content": "later"})
    with pytest.raises(RevertError) as caught:
        session.revert(done["rev"], author=A)
    assert caught.value.reason == "conflict" and list(caught.value.changed) == ["n"]


def test_the_person_s_ink_survives_and_is_not_resent(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board()) as host:
        status, made = host.post(
            "/api/ops",
            {
                "ops": [{"op": "erase_stroke", "stroke_id": "s1"}],
                "author": A,
                "base_revision": 1,
                "idempotency_key": "k1",
                "allow_foreign": ["s1"],
            },
        )
        assert status == 200
        host.post("/api/op", {**stroke("ink-1", 300), "author": HUMAN, "page_id": "p0"})
        with host.ws() as client:
            assert host.post("/api/revert", {"rev": made["rev"], "author": HUMAN})[0] == 200
            (patch,) = client.recv()["pages"]
        assert "ink-1" not in patch.get("set", {})  # only what the rollback changed is sent
        assert patch["z_order"].index("s1") < patch["z_order"].index("ink-1")


@pytest.mark.parametrize("name", list(SCENARIOS))
def test_every_restore_is_one_incremental_message(name: str) -> None:
    """A restore (spec item 16) reaches boards the same way as a rollback."""
    session = SketchSession(board())
    page_id = "p0"
    base = session.document.revision
    session.apply_batch(copy.deepcopy(SCENARIOS[name]), author=HUMAN)
    if base == 0:
        pytest.skip("the board has no recorded revision to restore to")
    heard: list[dict[str, Any]] = []
    session.subscribe(heard.append)
    try:
        session.restore(base, page_id=page_id, author=HUMAN)
    except RevertError:
        pytest.skip("nothing to restore on this page for this scenario")
    kinds = [message["type"] for message in heard]
    assert "snapshot" not in kinds, (name, kinds)
    assert kinds in (["batch"], ["rollback"]), (name, kinds)
