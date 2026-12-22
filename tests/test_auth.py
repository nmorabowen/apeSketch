"""Write authentication, loopback binding, pairing and actors (ADR 0016 §6 and §9, spec 0.5)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import ProxyHandler, build_opener

import pytest
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from apeSketch.document import Document
from apeSketch.host import auth as auth_mod
from apeSketch.host.auth import HostAuth, host_header_name, is_local_request, is_loopback
from apeSketch.host.instance import (
    DEFAULT_HOST,
    HostStamp,
    detect_lan_ip,
    pair_requested,
    read_stamp,
    write_stamp,
)
from apeSketch.schema import AUTH_SCHEMA, all_schemas, load_schema
from apeSketch.session import SketchSession
from livehost import LiveHost

jsonschema = pytest.importorskip("jsonschema")
referencing = pytest.importorskip("referencing")

_SRC = Path(__file__).resolve().parents[1] / "src"
_OPENER = build_opener(ProxyHandler({}))
LAN = detect_lan_ip()
needs_lan = pytest.mark.skipif(is_loopback(LAN), reason="this machine has no LAN address")


def _valid(instance: object, definition: str) -> list[str]:
    from referencing.jsonschema import DRAFT202012

    registry = referencing.Registry().with_resources(
        (uri, DRAFT202012.create_resource(schema)) for uri, schema in all_schemas().items()
    )
    schema = {"$ref": f"{load_schema(AUTH_SCHEMA)['$id']}#/$defs/{definition}"}
    validator = jsonschema.Draft202012Validator(schema, registry=registry)
    return [e.message for e in validator.iter_errors(instance)]


def _text(text_id: str = "", **fields: Any) -> dict[str, Any]:
    return {"op": "add_text", "text_id": text_id, "content": "x", "width": 100, "height": 30,
            **fields}


def _batch(ops: list[dict[str, Any]], key: str, base: int = 0, **fields: Any) -> dict[str, Any]:
    return {"base_revision": base, "ops": ops, "idempotency_key": key, **fields}


@pytest.fixture
def host(tmp_path: Path) -> Iterator[LiveHost]:
    with LiveHost(tmp_path / "root") as live:
        yield live


def _attach(host: LiveHost, client: str = "claude") -> dict[str, str]:
    status, body = host.post("/api/agents/attach", {"client": client}, token=host.auth.agent_token)
    assert status == 200, body
    return body


def _as(actor: dict[str, str]) -> dict[str, str]:
    return {"X-ApeSketch-Actor": actor["actor"], "Authorization": f"Bearer {actor['token']}"}


# ---------------------------------------------------------------- every write needs a token

WRITES: list[tuple[str, object]] = [
    ("/api/op", _text("t-1")),
    ("/api/ops", _batch([_text("t-1")], "k")),
    ("/api/asset", {"mime": "image/png", "data_base64": "iVBORw0KGgo="}),
    ("/api/sessions/save", {}),
    ("/api/sessions/new", {}),
    ("/api/sessions/load", {"id": "s"}),
    ("/api/sessions/open", {"document": {}}),
    ("/api/sessions/rename", {"id": "s", "title": "t"}),
    ("/api/sessions/delete", {"id": "s"}),
    ("/api/sessions/restore", {"id": "s"}),
    ("/api/perf", {"fps": 60}),
    ("/api/agents/attach", {"client": "claude"}),
    ("/api/pair/start", {}),
    ("/api/pair/stop", {}),
]


@pytest.mark.parametrize(("path", "body"), WRITES, ids=[w[0] for w in WRITES])
def test_a_write_without_a_token_is_401(host: LiveHost, path: str, body: object) -> None:
    status, refused = host.post(path, body, token=None)
    assert status == 401 and refused["error"] == "unauthorized"
    assert _valid(refused, "refusal") == []
    assert host.post(path, body, token="not-a-token")[0] == 401
    assert host.session.document.revision == 0
    assert not host.auth.lan_open


def test_a_refused_large_body_still_gets_its_401(host: LiveHost) -> None:
    """The host reads a refused body before answering, so the client sees 401, not a reset."""
    big = {"document": {"pad": "x" * 2_000_000}}
    for _ in range(5):
        status, refused = host.post("/api/sessions/open", big, token=None)
        assert status == 401 and refused["error"] == "unauthorized"


def test_room_token_and_agent_token_write(host: LiveHost) -> None:
    room = host.session.token
    assert host.post("/api/op", _text("t-1"))[0] == 200  # X-ApeSketch-Token
    assert host.post("/api/op", _text("t-2"), token=room)[0] == 200  # Authorization: Bearer
    status, result = host.post("/api/ops", _batch([_text("t-3")], "k", base=2),
                               token=host.auth.agent_token)
    assert (status, result["rev"]) == (200, 3)
    status, _ = host.post("/api/asset", {"mime": "image/png", "data_base64": "iVBORw0KGgo="},
                          token=host.auth.agent_token)
    assert status == 200
    assert host.post("/api/sessions/save", {"title": "Saved"})[0] == 200


def test_ws_writes_need_a_token_too(host: LiveHost) -> None:
    base = f"ws://127.0.0.1:{host.ws_port}/ws"
    for url in (f"{base}", f"{base}?room={host.session.room_code}&token=nope",
                f"{base}?room=WRONG&token={host.session.token}"):
        with connect(url, proxy=None, open_timeout=10) as client:
            with pytest.raises(ConnectionClosed) as err:
                client.recv(timeout=5)
            assert err.value.rcvd is not None and err.value.rcvd.code == 4401
    # The agent token opens the WebSocket too, with no room code.
    with host.ws(url=f"{base}?token={host.auth.agent_token}") as agent:
        agent.send({"type": "op", "op": _text("t-ws")})
    with host.ws() as board:
        board.send({"type": "op", "op": _text("t-board")})
    deadline = time.monotonic() + 5
    while host.session.document.revision < 2 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert {"t-ws", "t-board"} <= set(host.session.document.page().texts)


def test_reads_and_measure_stay_open_on_loopback(host: LiveHost) -> None:
    for path in ("/api/snapshot", "/api/sessions", "/api/host", "/api/perf/summary"):
        assert host.get(path, token=None)[0] == 200, path
    assert host.raw("GET", "/api/export/svg", token=None)[0] == 200
    status, measured = host.post(
        "/api/measure", {"content": "hello world", "width": 200, "font_size": 16}, token=None
    )
    assert status == 200 and measured["lines"]


def test_api_host_and_snapshot_never_carry_a_token(host: LiveHost) -> None:
    for path in ("/api/host", "/api/snapshot", "/api/sessions"):
        _, raw = host.get(path, token=None)
        text = json.dumps(raw)
        assert host.session.token not in text and host.auth.agent_token not in text, path


# ---------------------------------------------------------------- CORS: same origin only


def test_no_cors_on_the_api_and_get_only_on_static_files(host: LiveHost) -> None:
    status, headers, _ = host.raw("POST", "/api/op", _text("t-1"))
    assert status == 200 and "Access-Control-Allow-Origin" not in headers
    status, headers, _ = host.raw("GET", "/api/snapshot")
    assert "Access-Control-Allow-Origin" not in headers
    status, headers, _ = host.raw("OPTIONS", "/api/op",
                                  headers={"Origin": "http://evil.example",
                                           "Access-Control-Request-Method": "POST"})
    assert status == 204 and "Access-Control-Allow-Origin" not in headers
    status, headers, _ = host.raw("GET", "/textwrap.js")
    assert status == 200
    assert headers["Access-Control-Allow-Origin"] == "*"
    assert headers["Access-Control-Allow-Methods"] == "GET"


# ---------------------------------------------------------------- loopback only


def test_pair_answers_loopback_peers_only(
    host: LiveHost, monkeypatch: pytest.MonkeyPatch
) -> None:
    status, info = host.get("/api/pair")
    assert status == 200 and info["token"] == host.session.token
    assert info["pairing"] is False and info["board"] is None
    assert info["ws"].startswith(f"ws://127.0.0.1:{host.ws_port}/ws?room=")
    assert _valid(info, "pair_info") == []
    assert host.raw("GET", "/api/pair/qr.svg")[0] == 409  # nothing to scan yet

    # A LAN peer, simulated: while pairing is off it gets nothing at all.
    monkeypatch.setattr(auth_mod, "is_loopback", lambda _address: False)
    for path in ("/api/pair", "/api/pair/qr.svg", "/api/snapshot", "/"):
        status, _, raw = host.raw("GET", path, token=None)
        assert status == 403 and b"pairing is off" in raw, path
    # While pairing is on: the room routes stay closed even with a token; reads need one.
    host.auth.lan_open = True
    for path in ("/api/pair", "/api/pair/qr.svg"):
        status, refused = host.get(path)
        assert status == 403 and "this machine only" in refused["message"], path
    for path in ("/api/pair/start", "/api/pair/stop"):
        assert host.post(path, {})[0] == 403, path
    assert host.get("/api/snapshot", token=None)[0] == 401
    assert host.get("/api/snapshot")[0] == 200
    assert host.get(f"/api/snapshot?token={host.session.token}", token=None)[0] == 200
    assert host.raw("GET", "/", token=None)[0] == 200  # the board page itself holds no data
    status, _ = host.post("/api/measure", {"content": "x", "width": 50}, token=None)
    assert status == 401


def test_a_rebound_name_is_not_loopback(host: LiveHost) -> None:
    """A page whose DNS name now points at 127.0.0.1 is a LAN peer, not this machine."""
    evil = {"Host": f"evil.example:{host.http_port}"}
    status, refused = host.get("/api/pair", headers=evil)
    assert status == 403 and refused["message"] == "pairing is off"
    host.auth.lan_open = True
    assert host.get("/api/pair", headers=evil)[0] == 403
    assert host.get("/api/snapshot", headers=evil, token=None)[0] == 401
    ok = {"Host": f"localhost:{host.http_port}"}
    assert host.get("/api/pair", headers=ok)[0] == 200


def test_peer_and_host_header_helpers() -> None:
    assert is_loopback("127.0.0.1") and is_loopback("127.4.5.6") and is_loopback("::1")
    assert is_loopback("::ffff:127.0.0.1")
    assert not is_loopback("192.168.1.20") and not is_loopback("") and not is_loopback("x")
    assert host_header_name("127.0.0.1:9966") == "127.0.0.1"
    assert host_header_name("[::1]:9966") == "::1"
    assert host_header_name("LocalHost") == "localhost"
    assert host_header_name(None) is None
    assert is_local_request("127.0.0.1", None)
    assert is_local_request("127.0.0.1", "localhost:1")
    assert not is_local_request("127.0.0.1", "evil.example:1")
    assert not is_local_request("10.0.0.2", "127.0.0.1:1")


# ---------------------------------------------------------------- binding


def test_default_bind_is_loopback_and_pairing_is_opt_in() -> None:
    assert DEFAULT_HOST == "127.0.0.1"
    assert pair_requested({"APESKETCH_PAIR": "1"}) and pair_requested({"APESKETCH_PAIR": "on"})
    assert not pair_requested({}) and not pair_requested({"APESKETCH_PAIR": "0"})


def _run_host(root: Path, *extra: str, env: dict[str, str] | None = None) -> tuple[Any, int]:
    proc = subprocess.Popen(
        [sys.executable, "-m", "apeSketch", "--root", str(root), "--port", "0",
         "--no-browser", "--http-only", "--exit-with-stdin", *extra],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env={**os.environ, "PYTHONPATH": str(_SRC), **(env or {})},
        text=True,
    )
    assert proc.stdout is not None
    deadline = time.monotonic() + 20
    lines: list[str] = []
    while time.monotonic() < deadline:
        line = proc.stdout.readline()
        lines.append(line)
        if line.startswith("apeSketch room"):
            break
    text = "".join(lines)
    match = re.search(r"apeSketch board\s+http://127\.0\.0\.1:(\d+)/", text)
    assert match, text
    return proc, int(match.group(1))


def _stop(proc: Any) -> None:
    proc.stdin.close()
    try:
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()


def _host_info(port: int) -> dict[str, Any]:
    with _OPENER.open(f"http://127.0.0.1:{port}/api/host", timeout=5) as resp:
        parsed: dict[str, Any] = json.loads(resp.read().decode("utf-8"))
    return parsed


@pytest.mark.parametrize(
    ("extra", "env", "bind"),
    [
        ((), {"APESKETCH_PAIR": ""}, "127.0.0.1"),
        (("--pair",), {}, "0.0.0.0"),
        ((), {"APESKETCH_PAIR": "1"}, "0.0.0.0"),
    ],
    ids=["default", "--pair", "APESKETCH_PAIR"],
)
def test_the_cli_binds_loopback_unless_asked_to_pair(
    tmp_path: Path, extra: tuple[str, ...], env: dict[str, str], bind: str
) -> None:
    proc, port = _run_host(tmp_path / "root", *extra, env=env)
    try:
        info = _host_info(port)
        assert info["bind"] == bind and info["pairing"] is (bind == "0.0.0.0")
        stamp = read_stamp(tmp_path / "root" / "host.json")
        assert stamp is not None and len(stamp.agent_token) >= 16
        assert stamp.agent_token not in json.dumps(info)
        assert _valid(json.loads((tmp_path / "root" / "host.json").read_text("utf-8")),
                      "host_stamp") == []
    finally:
        _stop(proc)


# ---------------------------------------------------------------- the stamp


def test_the_stamp_is_readable_by_its_owner_only(tmp_path: Path) -> None:
    path = tmp_path / "root" / "host.json"
    write_stamp(path, HostStamp(pid=1, http_port=2, ws_port=3, root="r", advertise_host="a",
                                agent_token="t" * 32))
    write_stamp(path, HostStamp(pid=1, http_port=2, ws_port=3, root="r", advertise_host="a",
                                agent_token="u" * 32))
    stamp = read_stamp(path)
    assert stamp is not None and stamp.agent_token == "u" * 32
    if sys.platform == "win32":
        acl = subprocess.run(["icacls", str(path)], capture_output=True, text=True,
                             check=True).stdout
        user = os.environ["USERNAME"].lower()
        entries = [line.strip() for line in acl.splitlines()[:-2] if ":(" in line]
        principals = {line.split(":(")[0].rsplit(" ", 1)[-1].lower() for line in entries}
        assert principals and all(p.endswith("\\" + user) or p == user for p in principals), acl
    else:
        assert path.stat().st_mode & 0o077 == 0


# ---------------------------------------------------------------- pairing at runtime


def test_pair_start_needs_a_token_and_loopback(host: LiveHost) -> None:
    assert host.post("/api/pair/start", {}, token=None)[0] == 401
    assert host.get("/api/host")[1]["pairing"] is False


@needs_lan
def test_pair_start_opens_the_lan_and_pair_stop_closes_it(host: LiveHost) -> None:
    lan_snapshot = f"http://{LAN}:{host.http_port}/api/snapshot"
    with pytest.raises(URLError):
        _OPENER.open(lan_snapshot, timeout=2)  # loopback only: nothing listens there

    status, info = host.post("/api/pair/start", {})
    assert status == 200 and info["pairing"] is True, info
    assert _valid(info, "pair_info") == []
    lan_http, lan_ws = info["lan_http_port"], info["lan_ws_port"]
    assert info["lan_host"] == LAN and lan_http == host.http_port and lan_ws == host.ws_port
    assert info["board"] == (f"http://{LAN}:{lan_http}/#room={host.session.room_code}"
                             f"&token={host.session.token}&ws={lan_ws}")
    status, headers, svg = host.raw("GET", "/api/pair/qr.svg")
    assert status == 200 and svg.startswith(b"<svg") and "svg" in headers["Content-Type"]
    assert host.post("/api/pair/start", {})[1] == info  # idempotent

    # This machine's LAN address is not loopback: requests there are LAN peers.
    lan = {"address": LAN, "port": lan_http}
    assert host.get("/api/snapshot", token=None, **lan)[0] == 401
    assert host.get("/api/snapshot", **lan)[0] == 200
    assert host.get(f"/api/snapshot?token={host.session.token}", token=None, **lan)[0] == 200
    assert host.get("/api/pair", **lan)[0] == 403
    assert host.post("/api/pair/stop", {}, **lan)[0] == 403
    assert host.post("/api/op", _text("t-tablet"), token=None, **lan)[0] == 401
    assert host.post("/api/op", _text("t-tablet"), **lan)[0] == 200
    with host.ws(url=host.ws_url(address=LAN, port=lan_ws)) as tablet:
        assert tablet.snapshot["rev"] == 1
        tablet.send({"type": "op", "op": _text("t-ws")})
        status, info = host.post("/api/pair/stop", {})
        assert status == 200 and info["pairing"] is False and info["board"] is None
        with pytest.raises(TimeoutError):
            while True:  # the tablet's connection was closed
                tablet.recv(timeout=2)
    assert "t-ws" in host.session.document.page().texts
    with pytest.raises(URLError):
        _OPENER.open(lan_snapshot, timeout=2)
    assert host.get("/api/snapshot")[0] == 200  # the board on this machine carries on


@needs_lan
def test_a_host_bound_to_every_interface_gates_the_lan(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", bind="0.0.0.0") as host:
        assert host.auth.lan_open and host.get("/api/host")[1]["pairing"] is True
        lan = {"address": LAN, "port": host.http_port}
        assert host.post("/api/op", _text("t-1"), **lan)[0] == 200
        _, info = host.get("/api/pair")
        assert info["lan_http_port"] == host.http_port and info["lan_ws_port"] == host.ws_port
        with host.ws(url=host.ws_url(address=LAN)) as tablet:
            host.post("/api/pair/stop", {})
            with pytest.raises(TimeoutError):
                while True:
                    tablet.recv(timeout=2)
        status, refused = host.get("/api/snapshot", **lan)
        assert status == 403 and refused["message"] == "pairing is off"
        with connect(host.ws_url(address=LAN), proxy=None, open_timeout=10) as client:
            with pytest.raises(ConnectionClosed) as err:
                client.recv(timeout=5)
            assert err.value.rcvd is not None and err.value.rcvd.code == 4403
        assert host.post("/api/op", _text("t-2"))[0] == 200  # loopback still writes
        assert host.post("/api/pair/start", {})[1]["pairing"] is True
        assert host.get("/api/snapshot", **lan)[0] == 200


# ---------------------------------------------------------------- actors (§9)


def test_attach_assigns_distinct_actors_with_the_agent_token_only(host: LiveHost) -> None:
    first, second, other = _attach(host), _attach(host), _attach(host, "x.bot")
    assert (first["actor"], first["tag"]) == ("agent:claude#1", "agent-claude-1")
    assert second["actor"] == "agent:claude#2" and other["actor"] == "agent:x.bot#1"
    assert len({first["token"], second["token"], other["token"]}) == 3
    for result in (first, second, other):
        assert _valid(result, "attach_result") == []
    assert _valid({"client": "claude"}, "attach_request") == []

    status, refused = host.post("/api/agents/attach", {"client": "claude"})  # room token
    assert status == 403 and "agent token" in refused["message"]
    for bad in ({"client": ""}, {"client": "a#1"}, {"client": "x" * 41}, {}):
        status, _ = host.post("/api/agents/attach", bad, token=host.auth.agent_token)
        assert status == 400, bad
    # A per-actor token cannot attach more actors.
    assert host.post("/api/agents/attach", {"client": "c"}, token=first["token"])[0] == 403


def test_actor_numbers_continue_past_the_authors_on_the_board(tmp_path: Path) -> None:
    doc = Document()
    doc.apply_dict(_text("t-old", author="agent:claude#4"))
    with LiveHost(tmp_path / "root", document=doc) as host:
        assert _attach(host)["actor"] == "agent:claude#5"
        assert _attach(host, "other")["actor"] == "agent:other#1"


def test_the_host_stamps_the_actor_as_author(host: LiveHost) -> None:
    agent = _attach(host)
    actor = agent["actor"]
    status, result = host.post("/api/ops", _batch([_text()], "k1", note="from the agent"),
                               token=None, headers=_as(agent))
    assert status == 200 and result["ids"] == {"0": "agent-claude-1-1"}
    page = host.session.document.page()
    assert page.texts["agent-claude-1-1"].author == actor
    assert host.session.document.changes_since(0).revisions[-1].author == actor

    # Naming itself is fine; one op through /api/op is a batch of one under the actor.
    body = _batch([_text("t-own", author=actor)], "k2", base=1, author=actor)
    assert host.post("/api/ops", body, token=None, headers=_as(agent))[0] == 200
    status, result = host.post("/api/op", _text(""), token=None, headers=_as(agent))
    assert status == 200 and result["type"] == "batch"
    assert result["ids"] == {"0": "agent-claude-1-2"}
    assert host.session.document.changes_since(2).revisions[-1].author == actor

    # The per-actor token alone identifies the actor.
    status, _ = host.post("/api/op", _text("t-bare"), token=agent["token"])
    assert status == 200 and page_author(host, "t-bare") == actor


def page_author(host: LiveHost, text_id: str) -> str:
    return host.session.document.page().texts[text_id].author


def test_a_forged_or_borrowed_actor_is_403(host: LiveHost) -> None:
    agent, other = _attach(host), _attach(host, "other")
    forged = {"X-ApeSketch-Actor": "agent:claude#9", "Authorization": f"Bearer {agent['token']}"}
    status, refused = host.post("/api/op", _text("t-1"), token=None, headers=forged)
    assert status == 403 and "not assigned" in refused["message"]
    assert _valid(refused, "refusal") == []
    borrowed = {"X-ApeSketch-Actor": other["actor"], "Authorization": f"Bearer {agent['token']}"}
    assert host.post("/api/op", _text("t-1"), token=None, headers=borrowed)[0] == 403
    # The room token is not an actor's token either.
    with_room = {"X-ApeSketch-Actor": agent["actor"], "X-ApeSketch-Token": host.session.token}
    assert host.post("/api/op", _text("t-1"), token=None, headers=with_room)[0] == 403
    # An attached actor may not write as another actor.
    body = _batch([_text("t-1")], "k", author=other["actor"])
    status, refused = host.post("/api/ops", body, token=None, headers=_as(agent))
    assert status == 403 and "not your actor" in refused["message"]
    assert host.session.document.revision == 0


@pytest.mark.parametrize("token", ["room", "agent"])
def test_an_agent_author_without_its_actor_is_refused(host: LiveHost, token: str) -> None:
    credential = host.session.token if token == "room" else host.auth.agent_token
    claimed = "agent:claude#1"
    host.auth.grant(claimed)  # even an actor that exists must come with its own token
    cases = [
        ("/api/ops", _batch([_text("t-1")], "k1", author=claimed)),
        ("/api/ops", _batch([_text("t-1", author=claimed)], "k2")),
        ("/api/op", _text("t-1", author=claimed)),
    ]
    for path, body in cases:
        status, refused = host.post(path, body, token=credential)
        assert status == 403 and "X-ApeSketch-Actor" in refused["message"], (path, body)
    assert host.session.document.revision == 0
    # A person names any other author freely.
    assert host.post("/api/op", _text("t-2", author="nicolas"), token=credential)[0] == 200


def test_ws_actor_connection_stamps_its_author_and_refuses_claims(host: LiveHost) -> None:
    agent = _attach(host)
    url = (f"ws://127.0.0.1:{host.ws_port}/ws?actor={quote(agent['actor'], safe='')}"
           f"&token={agent['token']}")
    with host.ws(url=url) as client, host.ws() as board:
        client.send({"type": "hello", "author": agent["actor"]})
        client.send({"type": "op", "op": _text("t-agent")})
        message = board.recv()
        assert message["type"] == "batch" and message["author"] == agent["actor"]
        assert page_author(host, "t-agent") == agent["actor"]

        board.send({"type": "hello", "author": "agent:claude#1"})
        refused = board.recv()
        assert refused["type"] == "error" and refused["status"] == 403
        board.send({"type": "op", "op": _text("t-x", author="agent:claude#1")})
        assert board.recv()["status"] == 403
        board.send({"type": "ops", "ops": [_text("t-y", author="agent:claude#1")]})
        assert board.recv()["status"] == 403
        board.send({"type": "batch", **_batch([_text("t-z")], "k", base=1,
                                              author="agent:claude#1")})
        reply = board.recv()
        assert reply["status"] == 403 and reply["idempotency_key"] == "k"
    assert set(host.session.document.page().texts) == {"t-agent"}

    bad = f"ws://127.0.0.1:{host.ws_port}/ws?actor=agent%3Aclaude%239&token={agent['token']}"
    with connect(bad, proxy=None, open_timeout=10) as client:
        with pytest.raises(ConnectionClosed) as err:
            client.recv(timeout=5)
        assert err.value.rcvd is not None and err.value.rcvd.code == 4401


def test_host_auth_without_a_host() -> None:
    session = SketchSession()
    auth = HostAuth(session)
    assert len(auth.agent_token) >= 16 and auth.agent_token != session.token
    assert not auth.lan_open
    assert auth.caller(session.token).kind == "room"
    assert auth.caller(auth.agent_token).kind == "agent"
    attached = auth.attach("c")
    assert auth.caller(attached["token"]).actor == attached["actor"]
    assert auth.caller(attached["token"], attached["actor"]).kind == "actor"
    assert auth.reads(session.token) and not auth.reads("x") and not auth.reads(None)
    assert auth.actors() == ["agent:c#1"]
    with pytest.raises(ValueError):
        auth.grant("human")
