"""Presence: agent cursors (spec item 15, ADR 0016 §9).

A cursor is a point and a label an agent shows for a few seconds. It travels as a
``presence`` message, is drawn by the board on its overlay, lapses when it is not
sent again, and is never Document state: not saved, not in history, not in an export.
The board's drawing of it is ``tests/test_agents_board.py``.
"""

from __future__ import annotations

import json
import shutil
import subprocess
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


def test_a_kept_position_is_due_after_the_interval_and_delivered_once() -> None:
    clock = Clock()
    store = PresenceStore(clock)
    assert store.due() is None
    store.put("agent:a#1", page_id="p0", x=1, y=1)
    assert store.due() is None  # sent at once: nothing waits
    clock.now += 0.03
    store.put("agent:a#1", page_id="p0", x=2, y=2)
    assert store.due() == pytest.approx(PRESENCE_MIN_INTERVAL - 0.03)
    clock.now += 0.5
    assert store.due() == 0.0
    store.delivered()
    assert store.due() is None
    # The flush counts as the actor's broadcast: the next position right after waits.
    assert store.put("agent:a#1", page_id="p0", x=3, y=3)[1] is False


def test_the_last_position_of_a_burst_reaches_the_boards() -> None:
    """Two positions within the interval, then silence: the second still goes out, once,
    with its own lease (boards do not drop a cursor the host still lists)."""
    from apeSketch.session import SketchSession

    session = SketchSession()
    heard: list[dict[str, Any]] = []
    session.attach(lambda m: heard.append(m) if m.get("type") == "presence" else None)
    assert session.set_presence(A, x=10, y=10, label="working", ttl=1.0)["throttled"] is False
    assert session.set_presence(A, x=500, y=500, label="here now", ttl=5.0)["throttled"] is True
    for _ in range(40):  # a fair margin over PRESENCE_MIN_INTERVAL on a busy machine
        if len(heard) >= 2:
            break
        time.sleep(0.025)
    time.sleep(PRESENCE_MIN_INTERVAL * 2)
    assert [[(c["x"], c["label"]) for c in m["cursors"]] for m in heard] == [
        [(10.0, "working")],
        [(500.0, "here now")],
    ]
    assert heard[1]["cursors"][0]["expires_in"] > 4.0
    assert session._presence_timer is None  # pyright: ignore[reportPrivateUsage]


def test_a_burst_runs_one_timer_at_a_time() -> None:
    from apeSketch.session import SketchSession

    session = SketchSession()
    heard: list[dict[str, Any]] = []
    session.attach(lambda m: heard.append(m) if m.get("type") == "presence" else None)
    session.set_presence(A, x=0, y=0)
    timers = set()
    for i in range(50):
        session.set_presence(A, x=i, y=i)
        session.set_presence(B, x=i, y=i)
        timer = session._presence_timer  # pyright: ignore[reportPrivateUsage]
        if timer is not None:
            timers.add(id(timer))
    assert len(timers) == 1
    time.sleep(PRESENCE_MIN_INTERVAL * 4)
    last = heard[-1]["cursors"]
    assert {c["actor"]: c["x"] for c in last} == {A: 49.0, B: 49.0}


@pytest.mark.parametrize(
    ("label", "shown"),
    [
        (None, A),
        ("", A),
        ("  reading  the\tplan ", "reading the plan"),
        ("\u202enocin", "nocin"),  # a right-to-left override is stripped
        ("a\u200bb\u2066c\u2069", "abc"),  # zero-width and isolate marks too
        ("a#1", A),  # its own tag: the actor
        (A, A),
        ("nico", "nico"),  # a word: boards still show the actor beside it
    ],
)
def test_a_label_is_cleaned(label: Any, shown: str) -> None:
    store = PresenceStore(Clock())
    cursor, _ = store.put(A, page_id="p0", x=1, y=1, label=label)
    assert cursor.label == shown


@pytest.mark.parametrize(
    "label", ["agent:b#1", "b#1", "AGENT:B#1", "\uff41gent:b#1", "I am claude#2", "agent:"]
)
def test_a_label_that_names_another_actor_is_refused(label: str) -> None:
    store = PresenceStore(Clock())
    with pytest.raises(PresenceError, match="actor"):
        store.put(A, page_id="p0", x=1, y=1, label=label)
    assert store.live() == []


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
            # The throttled position is not lost: it goes out once the interval is over.
            flushed = client.recv(timeout=1.0)
            assert {c["actor"]: c["x"] for c in flushed["cursors"]} == {A: 2.0, B: 9.0}
            with pytest.raises(TimeoutError):  # one message for the burst, no more
                client.recv(timeout=0.3)
            assert show(host, {"x": 3, "y": 3})[1]["throttled"] is False
            last = client.recv()
            assert {c["actor"]: c["x"] for c in last["cursors"]} == {A: 3.0, B: 9.0}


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


# ---------------------------------------------------------------- the board's pill


def test_the_board_always_names_the_actor_beside_the_label() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    static = Path(__file__).resolve().parents[1] / "src" / "apeSketch" / "host" / "static"
    script = Path(__file__).parent / "js" / "presence_board.mjs"
    done = subprocess.run(
        [node, str(script), str(static)],
        capture_output=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout)
    assert got["texts"] == [
        "a#1",  # its own tag as the label: once
        "b#2 \u00b7 nico",  # a person's name never shows alone
        "c#3 \u00b7 nocin",  # the right-to-left override is gone
        "d#4",
        "e#5 \u00b7 ab",
        "f#6 \u00b7 d#4",  # even an actor tag the host let through shows beside the actor
    ]
    assert got["drawn"] == ["z#9 \u00b7 nico"]
    assert got["direction"] == ["ltr"]
