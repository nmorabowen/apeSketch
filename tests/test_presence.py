"""Presence: agent cursors (spec item 15, ADR 0016 §9).

A cursor is a point and a label an agent shows for a few seconds. It travels as a
``presence`` message, is drawn by the board on its overlay, lapses when it is not
sent again, and is never Document state: not saved, not in history, not in an export.
The board's drawing of it is ``tests/test_agents_board.py``.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest

from apeSketch.document import Document
from apeSketch.presence import (
    PRESENCE_MIN_INTERVAL,
    PRESENCE_TTL,
    PresenceError,
    PresenceStore,
)
from livehost import LiveHost
from revkit import HUMAN, A, B, board

# ---------------------------------------------------------------- the store


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def test_a_cursor_lapses_unless_it_is_sent_again() -> None:
    clock = Clock()
    store = PresenceStore(clock)
    cursor, send = store.put("agent:a#1", page_id="p0", x=10, y=20)
    assert send and cursor.label == "agent:a#1"
    (shown,) = store.live()
    assert shown == {
        "actor": "agent:a#1",
        "label": "agent:a#1",
        "page_id": "p0",
        "x": 10.0,
        "y": 20.0,
        "expires_in": PRESENCE_TTL,
    }
    clock.now += PRESENCE_TTL - 1
    assert store.live()[0]["expires_in"] == pytest.approx(1.0)
    store.put("agent:a#1", page_id="p0", x=11, y=21, label="beams")  # refreshed and moved
    clock.now += PRESENCE_TTL - 1
    assert [c["label"] for c in store.live()] == ["beams"]
    clock.now += 2
    assert store.live() == []


def test_one_cursor_per_actor_and_each_page_lists_its_own() -> None:
    store = PresenceStore(Clock())
    store.put("agent:a#1", page_id="p0", x=1, y=1)
    store.put("agent:b#1", page_id="p1", x=2, y=2)
    store.put("agent:a#1", page_id="p0", x=3, y=3)
    assert [(c["actor"], c["x"]) for c in store.live()] == [("agent:a#1", 3.0), ("agent:b#1", 2.0)]
    assert [c["actor"] for c in store.live("p1")] == ["agent:b#1"]
    assert store.clear("agent:a#1") and not store.clear("agent:a#1")
    assert store.clear_all() and store.live() == []


def test_a_position_sent_too_soon_is_kept_but_not_broadcast() -> None:
    clock = Clock()
    store = PresenceStore(clock)
    assert store.put("agent:a#1", page_id="p0", x=1, y=1)[1] is True
    clock.now += PRESENCE_MIN_INTERVAL / 2
    _, send = store.put("agent:a#1", page_id="p0", x=2, y=2)
    assert send is False and store.live()[0]["x"] == 2.0  # the next broadcast carries it
    clock.now += PRESENCE_MIN_INTERVAL
    assert store.put("agent:a#1", page_id="p0", x=3, y=3)[1] is True
    assert store.put("agent:b#1", page_id="p0", x=3, y=3)[1] is True  # per actor


@pytest.mark.parametrize(
    "fields",
    [
        {"x": "1", "y": 2},
        {"x": True, "y": 2},
        {"x": 1, "y": None},
        {"x": float("nan"), "y": 2},
        {"x": 1e30, "y": 2},
        {"x": 1, "y": 2, "label": 5},
        {"x": 1, "y": 2, "label": "two\nlines"},
        {"x": 1, "y": 2, "label": "x" * 41},
        {"x": 1, "y": 2, "ttl": 0},
        {"x": 1, "y": 2, "ttl": 31},
        {"x": 1, "y": 2, "ttl": "5"},
    ],
)
def test_a_bad_cursor_is_refused_and_nothing_is_shown(fields: dict[str, Any]) -> None:
    store = PresenceStore(Clock())
    with pytest.raises(PresenceError):
        store.put("agent:a#1", page_id="p0", **fields)
    assert store.live() == []


# ---------------------------------------------------------------- over HTTP and WebSocket


def agent(host: LiveHost, actor: str = A) -> dict[str, Any]:
    """The headers of an attached agent (the helper grants the actor in-process)."""
    return host.credentials({"author": actor})


def show(host: LiveHost, body: dict[str, Any], actor: str = A) -> tuple[int, dict[str, Any]]:
    return host.post("/api/presence", body, token=None, headers=agent(host, actor))


def test_an_agent_cursor_is_broadcast_and_a_new_board_is_sent_it(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board()) as host:
        with host.ws() as client:
            status, body = show(host, {"x": 120, "y": 80, "label": "checking loads"})
            assert status == 200, body
            assert body["shown"] is True and body["throttled"] is False
            assert 0 < body["expires_in"] <= PRESENCE_TTL
            message = client.recv()
            assert message["type"] == "presence"
            (cursor,) = message["cursors"]
            assert cursor["actor"] == A and cursor["label"] == "checking loads"
            assert (cursor["page_id"], cursor["x"], cursor["y"]) == ("p0", 120.0, 80.0)
            assert 0 < cursor["expires_in"] <= PRESENCE_TTL
        # A board that joins while the agent is at work hears of it right after its snapshot.
        with host.ws() as late:
            assert late.snapshot["type"] == "snapshot"
            assert [c["actor"] for c in late.recv()["cursors"]] == [A]
        status, listed = host.get("/api/presence")
        assert status == 200 and [c["actor"] for c in listed["cursors"]] == [A]
        assert host.get("/api/presence?page=p9")[1] == {"cursors": []}


def test_a_cursor_that_is_not_refreshed_is_gone(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board()) as host:
        assert show(host, {"x": 1, "y": 2, "ttl": 0.05})[0] == 200
        deadline = 100
        while host.get("/api/presence")[1]["cursors"] and deadline:
            deadline -= 1
            time.sleep(0.02)
        assert host.get("/api/presence")[1] == {"cursors": []}
        with host.ws() as late:  # nothing to tell a board that joins now
            assert late.snapshot["type"] == "snapshot"


def test_clear_ends_a_cursor_and_tells_the_boards(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board()) as host:
        show(host, {"x": 1, "y": 2})
        with host.ws() as client:
            client.recv_until(lambda m: m.get("type") == "presence")  # the one for late joiners
            assert show(host, {"clear": True}) == (200, {"cleared": True})
            assert client.recv() == {"type": "presence", "cursors": []}
            assert show(host, {"clear": True}) == (200, {"cleared": False})


def test_two_agents_each_have_a_cursor_and_a_burst_is_throttled(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board()) as host:
        with host.ws() as client:
            first = show(host, {"x": 1, "y": 1})[1]
            other = show(host, {"x": 9, "y": 9}, actor=B)[1]
            burst = show(host, {"x": 2, "y": 2})[1]
            assert (first["throttled"], other["throttled"], burst["throttled"]) == (
                False,
                False,
                True,
            )
            sent = [client.recv(), client.recv()]
            assert [len(m["cursors"]) for m in sent] == [1, 2]
            # The throttled position is kept: the next message shows it.
            time.sleep(PRESENCE_MIN_INTERVAL + 0.05)
            assert show(host, {"x": 3, "y": 3})[1]["throttled"] is False
            last = client.recv()
            assert {c["actor"]: c["x"] for c in last["cursors"]} == {A: 3.0, B: 9.0}
            with pytest.raises(TimeoutError):  # nothing more was sent for the burst
                client.recv(timeout=0.3)


def test_presence_needs_a_token_and_an_attached_actor(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board(), ws=False) as host:
        body = {"x": 1, "y": 2}
        assert host.post("/api/presence", body, token=None)[0] == 401  # no credential
        assert host.post("/api/presence", body, token="wrong")[0] == 401
        status, error = host.post("/api/presence", body)  # the room token: a person, no actor
        assert status == 403 and "attach" in error["message"]
        assert host.get("/api/presence")[1] == {"cursors": []}
        assert show(host, body)[0] == 200


def test_presence_checks_its_body(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board(), ws=False) as host:
        for bad in (
            {"x": 1},
            {"x": "1", "y": 2},
            {"x": 1, "y": 2, "page_id": 7},
            {"x": 1, "y": 2, "page_id": "p9"},  # an unknown page is refused, not shown
            {"x": 1, "y": 2, "colour": "red"},
            {"x": 1, "y": 2, "label": "a\nb"},
            {"x": 1, "y": 2, "ttl": 99},
        ):
            status, error = show(host, bad)
            assert status == 400 and error["error"], bad
        assert host.get("/api/presence")[1] == {"cursors": []}


def test_a_cursor_is_never_document_state(tmp_path: Path) -> None:
    doc = board()
    with LiveHost(tmp_path / "root", document=doc, ws=False) as host:
        revision = doc.revision
        svg = host.raw("GET", "/api/export/svg")[2]
        changes = host.get("/api/changes?since=0")[1]
        state = json.dumps(doc.to_dict(), sort_keys=True)
        for n in range(5):
            assert show(host, {"x": 100 + n, "y": 50, "label": "thinking"})[0] == 200
        assert host.session.presence_cursors()  # it is shown ...
        # ... and nowhere else:
        assert doc.revision == revision  # no revision, so nothing in the history or journal
        assert host.get("/api/changes?since=0")[1] == changes
        assert json.dumps(doc.to_dict(), sort_keys=True) == state
        assert host.raw("GET", "/api/export/svg")[2] == svg  # not in an export
        snapshot = host.get("/api/snapshot")[1]
        assert snapshot["document"] == host.session.snapshot_message()["document"]
        saved = tmp_path / "saved.ape"
        doc.save(saved)
        assert "thinking" not in saved.read_text(encoding="utf-8")
        assert Document.load(saved).to_dict() == doc.to_dict()


def test_opening_another_board_drops_the_cursors(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board()) as host:
        show(host, {"x": 1, "y": 2})
        with host.ws() as client:
            client.recv_until(lambda m: m.get("type") == "presence")
            host.session.replace_document(Document())
            seen = client.recv_until(lambda m: m.get("type") == "presence")
            assert seen[0]["type"] == "snapshot" and seen[-1] == {"type": "presence", "cursors": []}
        assert host.session.presence_cursors() == []


def test_a_cursor_does_not_end_a_claim_or_wake_a_waiter(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board(), ws=False) as host:
        host.session.claim(A, region={"x": 0, "y": 0, "width": 10, "height": 10})
        show(host, {"x": 1, "y": 2})
        assert len(host.session.claims()) == 1
        waited = host.session.wait_for_change(host.session.document.revision, 0.05)
        assert waited["timed_out"] is True


def test_a_person_never_gets_a_cursor_through_the_agent_route(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board(), ws=False) as host:
        # A person's author never gets a cursor through the agent route.
        status, _ = host.post("/api/presence", {"x": 1, "y": 2, "author": HUMAN})
        assert status in (400, 403)
        assert host.get("/api/presence")[1] == {"cursors": []}
