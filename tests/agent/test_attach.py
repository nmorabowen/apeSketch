"""Attach mode (spec 0.7): the live host of a root, found through ``host.json``.

Also the host routes it uses: ``/api/changes``, ``/api/wait``, the claims
routes and the export's view header.
"""

from __future__ import annotations

import importlib.util
import os
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from agentkit import ok, refused, stamp, stamped_host, stroke_op, text_op

from apeSketch.agent.attach import AttachBackend
from apeSketch.agent.bodies import Detached
from apeSketch.document import Document
from livehost import LiveHost

HAS_PNG = importlib.util.find_spec("resvg_py") is not None


def test_attach_reads_the_stamp_and_gets_an_actor(tmp_path: Path) -> None:
    with stamped_host(tmp_path / "root") as host:
        agent = AttachBackend(tmp_path / "root", client="bot")
        assert agent.actor == "agent:bot#1" and agent.pid == os.getpid()
        assert agent.actor in host.auth.actors()
        done = ok(agent, "apply", ops=[text_op("hi", 0, 0, 100, 40)], base_revision=0)
        assert done["ids"]["0"].startswith("agent-bot-1-")
        (obj,) = ok(agent, "page_get")["objects"]
        assert obj["author"] == "agent:bot#1" and obj["lines"] == 1
        listed = ok(agent, "session_list")
        assert listed["agent"]["mode"] == "attach" and listed["agent"]["host"]["port"]


def test_no_stamp_or_a_stale_stamp_is_detached(tmp_path: Path) -> None:
    with pytest.raises(Detached, match="no host stamp"):
        AttachBackend(tmp_path / "nothing")
    with stamped_host(tmp_path / "root"):
        pass  # the stamp is cleared on exit; write one that names a dead port
    with LiveHost(tmp_path / "root", ws=False) as host:
        stamp(host)
    with pytest.raises(Detached, match="no host answers"):
        AttachBackend(tmp_path / "root")


def test_a_restarted_host_is_detached_never_local(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    with stamped_host(root) as host:
        agent = AttachBackend(root, client="a")
        ok(agent, "apply", ops=[text_op("one", 0, 0, 100, 40)], base_revision=0)
        # Same port, another process: the host answers with another pid.
        real = host.http.host_payload

        def restarted() -> dict[str, Any]:
            return {**real(), "pid": os.getpid() + 1}

        monkeypatch.setattr(host.http, "host_payload", restarted)
        for name, args in (
            ("page_get", {}),
            ("apply", {"ops": [text_op("two", 0, 60, 90, 40)], "base_revision": 1}),
            ("wait_for_change", {"rev": 1, "timeout": 0}),
        ):
            error = refused(agent, name, "DETACHED", **args)
            assert "restarted" in error["message"]
        assert host.session.document.revision == 1  # nothing was sent
        monkeypatch.setattr(host.http, "host_payload", real)
    # The host is gone (its port closed).
    error = refused(agent, "page_get", "DETACHED")
    assert "no host answers" in error["message"]
    # A new host on the root: reattach is the caller's choice and gives a new actor.
    with stamped_host(root) as host:
        refused(agent, "page_get", "DETACHED")
        again = ok(agent, "reattach")
        assert again["previous_actor"] == "agent:a#1" and again["actor"] == agent.actor
        assert ok(agent, "page_get")["revision"] == host.session.document.revision


def test_session_switches_need_switch_board(tmp_path: Path) -> None:
    with stamped_host(tmp_path / "root") as host:
        agent = AttachBackend(tmp_path / "root")
        ok(agent, "apply", ops=[text_op("keep", 0, 0, 100, 40)], base_revision=0)
        error = refused(agent, "session_new", "REFUSED", title="Other")
        assert "switch_board" in error["message"]
        made = ok(agent, "session_new", title="Other", switch_board=True)
        assert made["active"]["title"] == "Other" and host.session.session_title == "Other"
        board = tmp_path / "import.ape"
        doc = Document()
        doc.apply_dict({**text_op("from a file", 0, 0, 100, 40), "text_id": "t-f"})
        doc.save(board)
        refused(agent, "session_open", "REFUSED", path=str(board))
        opened = ok(agent, "session_open", path=str(board), switch_board=True)
        assert opened["active"]["title"] == "import"
        assert [o["id"] for o in ok(agent, "page_get")["objects"]] == ["t-f"]
        renamed = ok(agent, "session_rename", title="Imported")
        assert renamed["session"]["title"] == "Imported"
        assert ok(agent, "session_save")["active"]["title"] == "Imported"
        listed = {m["title"] for m in ok(agent, "session_list")["sessions"]}
        assert {"Imported", "Other"} <= listed


def test_changes_and_wait_routes(tmp_path: Path) -> None:
    with stamped_host(tmp_path / "root") as host:
        status, body = host.get("/api/changes?since=0")
        assert status == 200 and body["revision"] == 0 and body["revisions"] == []
        assert host.get("/api/changes")[0] == 400
        assert host.get("/api/changes?since=x")[0] == 400
        started = time.monotonic()
        status, body = host.get("/api/wait?rev=0&timeout=0.2")
        assert status == 200 and body["timed_out"] is True
        assert time.monotonic() - started < 3

        def pen() -> None:
            time.sleep(0.3)
            host.post("/api/op", {**stroke_op([(0, 0), (5, 5)]), "stroke_id": "s1"})

        threading.Thread(target=pen).start()
        status, body = host.get("/api/wait?rev=0&timeout=20")
        assert status == 200 and body["changed"] is True and body["revision"] == 1
        changes = host.get("/api/changes?since=0")[1]
        assert changes["revisions"][0]["touched"] == {"p0": ["s1"]}
        assert host.get("/api/wait?rev=0&timeout=-1")[0] == 400


def test_wait_does_not_hold_the_write_lock(tmp_path: Path) -> None:
    with stamped_host(tmp_path / "root") as host:
        result: dict[str, Any] = {}

        def wait() -> None:
            result.update(host.get("/api/wait?rev=0&timeout=20")[1])

        waiter = threading.Thread(target=wait)
        waiter.start()
        time.sleep(0.3)
        started = time.monotonic()
        status, _ = host.post(
            "/api/ops",
            {"base_revision": 0, "ops": [text_op("w", 0, 0, 90, 40)], "idempotency_key": "w1"},
        )
        assert status == 200 and time.monotonic() - started < 2
        waiter.join(10)
        assert result["revision"] == 1


def test_claim_routes_are_an_actors_own(tmp_path: Path) -> None:
    with stamped_host(tmp_path / "root") as host:
        region = {"x": 0, "y": 0, "width": 50, "height": 50}
        status, body = host.post("/api/claims", {"region": region})
        assert status == 403  # the room token is not an actor
        agent = AttachBackend(tmp_path / "root", client="a")
        other = AttachBackend(tmp_path / "root", client="b")
        claim = ok(agent, "claim", region=region, note="here")
        assert host.get("/api/claims")[1]["claims"][0]["claim_id"] == claim["claim_id"]
        assert host.get("/api/claims?page=p9")[1]["claims"] == []
        error = refused(other, "release", "REFUSED", claim_id=claim["claim_id"])
        assert "agent:a#1" in error["message"]
        refused(agent, "claim", "INVALID_ARGUMENT", region=region, page="p9")
        ok(agent, "release", claim_id=claim["claim_id"])
        assert host.get("/api/claims")[1]["claims"] == []


def test_claims_reach_the_board_in_the_snapshot_and_by_broadcast(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root") as host:
        stamp(host)
        agent = AttachBackend(tmp_path / "root", client="a")
        claim = ok(agent, "claim", region={"x": 1, "y": 2, "width": 30, "height": 40}, note="n")
        with host.ws() as board:
            assert [c["claim_id"] for c in board.snapshot["claims"]] == [claim["claim_id"]]
            ok(agent, "apply", ops=[text_op("done", 1, 2, 90, 40)], base_revision=0)
            seen = board.recv_until(lambda m: m["type"] == "claims")
            assert seen[-1]["claims"] == []  # released when the batch committed
            ok(agent, "claim", region={"x": 1, "y": 2, "width": 30, "height": 40}, ttl=5)
            update = board.recv_until(lambda m: m["type"] == "claims")[-1]
            assert update["claims"][0]["actor"] == "agent:a#1"
            assert 0 < update["claims"][0]["expires_in"] <= 5


@pytest.mark.skipif(not HAS_PNG, reason="the [render] extra is not installed")
def test_export_names_the_view_it_shows(tmp_path: Path) -> None:
    with stamped_host(tmp_path / "root") as host:
        host.post("/api/op", {**stroke_op([(100, 100), (300, 200)]), "stroke_id": "s1"})
        status, headers, _ = host.raw("GET", "/api/export/png?region=10,20,300,200&scale=0.5")
        assert status == 200
        assert headers["X-ApeSketch-View"] == "10.0,20.0,300.0,200.0"
        assert headers["X-ApeSketch-Revision"] == "1"
        agent = AttachBackend(tmp_path / "root")
        shot = ok(agent, "render", fit="content", scale=1)
        assert shot["revision"] == 1 and shot["width"] == round(shot["view"]["width"])
