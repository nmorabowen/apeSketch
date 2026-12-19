"""File-bound host for the desktop shell (ADR 0013)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from apeSketch.assets import AssetStore
from apeSketch.document import Document
from apeSketch.host.cli import _open_bound_file  # pyright: ignore[reportPrivateUsage]
from apeSketch.host.instance import resolve_instance
from apeSketch.host.server import SessionHttpServer, bind_http
from apeSketch.host.session_store import SessionStore
from apeSketch.ops import BeginStroke, EndStroke, op_to_dict
from apeSketch.session import SketchSession
from apeSketch.types import StrokeStyle

_OPENER = build_opener(ProxyHandler({}))
_SRC = Path(__file__).resolve().parents[1] / "src"


def _stroke(session: SketchSession, stroke_id: str = "s1") -> None:
    session.apply(
        BeginStroke(
            stroke_id=stroke_id,
            author="t",
            style=StrokeStyle(color="#111111", width=2),
        )
    )
    session.apply(EndStroke(stroke_id=stroke_id))


def _start(root: Path, file_path: Path) -> SessionHttpServer:
    paths = resolve_instance(root=root)
    document, bound, title = _open_bound_file(str(file_path))
    session = SketchSession(document, assets=AssetStore(paths.assets))
    session.bind_session(None, title)
    http = bind_http(
        "127.0.0.1",
        0,
        session,
        advertise_host="127.0.0.1",
        ws_port=0,
        store=SessionStore(paths.sessions),
        instance=paths,
        http_only=True,
        file_path=bound,
    )
    threading.Thread(target=http.serve_forever, daemon=True).start()
    return http


def _stop(http: SessionHttpServer) -> None:
    http.flush_autosave()
    http.shutdown()
    http.server_close()


def _post(http: SessionHttpServer, path: str, body: dict[str, object]) -> dict[str, object]:
    port = int(http.server_address[1])
    req = Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-ApeSketch-Token": http.session.token},
        method="POST",
    )
    with _OPENER.open(req, timeout=5) as resp:
        parsed: dict[str, object] = json.loads(resp.read().decode("utf-8"))
    return parsed


def test_open_bound_file_creates_a_missing_file(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "Bridge notes.ape"
    document, bound, title = _open_bound_file(str(target))
    assert bound == target.resolve()
    assert title == "Bridge notes"
    assert target.is_file()
    assert Document.load(target).revision == document.revision == 0


def test_document_save_leaves_no_temp_file(tmp_path: Path) -> None:
    target = tmp_path / "a.ape"
    Document().save(target)
    Document().save(target)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.ape"]


def test_bound_file_saves_are_byte_identical_and_lf(tmp_path: Path) -> None:
    target = tmp_path / "sketch.ape"
    http = _start(tmp_path / "root", target)
    try:
        _stroke(http.session)
        http.flush_autosave()
        first = target.read_bytes()
        assert first.endswith(b"}\n") and b"\r" not in first
        http.save_file()
        assert target.read_bytes() == first
        http.flush_autosave()
        assert target.read_bytes() == first
        assert sorted(p.name for p in tmp_path.iterdir()) == ["root", "sketch.ape"]
    finally:
        _stop(http)


@pytest.mark.parametrize("name", ["sketch.ape", "legacy.ape.json"])
def test_edits_save_to_the_bound_file_not_the_library(tmp_path: Path, name: str) -> None:
    # A legacy name is never renamed (ADR 0014 decision 3).
    target = tmp_path / name
    http = _start(tmp_path / "root", target)
    try:
        _stroke(http.session)
        http.flush_autosave()
        assert Document.load(target).revision == 2
        payload = _post(http, "/api/sessions/save", {})
        assert payload["file"] == str(target.resolve())
        assert http.store.list() == []
        assert sorted(p.name for p in tmp_path.iterdir()) == sorted([name, "root"])
    finally:
        _stop(http)


def test_bound_file_carries_the_revision_log_across_a_host_restart(tmp_path: Path) -> None:
    target = tmp_path / "sketch.ape"
    http = _start(tmp_path / "root", target)
    try:
        _stroke(http.session)
        http.flush_autosave()
        saved = json.loads(target.read_text(encoding="utf-8"))
        assert "ops" not in saved
        assert [r["rev"] for r in saved["history"]] == [1, 2]
    finally:
        _stop(http)
    # A restarted host opens the same file: the revisions survive.
    again = _start(tmp_path / "root2", target)
    try:
        changes = again.session.document.changes_since(0)
        assert changes.complete is True
        assert [r.rev for r in changes.revisions] == [1, 2]
        _stroke(again.session, "s2")
        again.flush_autosave()
        assert [r["rev"] for r in json.loads(target.read_text(encoding="utf-8"))["history"]] == [
            1, 2, 3, 4
        ]
    finally:
        _stop(again)


def test_new_session_from_the_board_leaves_the_file(tmp_path: Path) -> None:
    target = tmp_path / "sketch.ape"
    http = _start(tmp_path / "root", target)
    try:
        _stroke(http.session)
        _post(http, "/api/sessions/new", {"title": "Other"})
        assert http.file_path is None
        assert Document.load(target).revision == 2
        _stroke(http.session, "s2")
        http.flush_autosave()
        assert Document.load(target).revision == 2
    finally:
        _stop(http)


def test_host_saves_and_exits_when_stdin_closes(tmp_path: Path) -> None:
    target = tmp_path / "live.ape"
    env = {**os.environ, "PYTHONPATH": str(_SRC)}
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "apeSketch",
            "--file",
            str(target),
            "--root",
            str(tmp_path / "root"),
            "--port",
            "0",
            "--host",
            "127.0.0.1",
            "--no-browser",
            "--exit-with-stdin",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=env,
        text=True,
    )
    try:
        assert proc.stdout is not None
        port = None
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            line = proc.stdout.readline()
            match = re.search(r"apeSketch board\s+http://[^:]+:(\d+)/", line)
            if match:
                port = int(match.group(1))
                break
        assert port is not None
        # A local agent writes with the agent token from the host.json stamp.
        stamp = json.loads((tmp_path / "root" / "host.json").read_text(encoding="utf-8"))
        req = Request(
            f"http://127.0.0.1:{port}/api/op",
            data=json.dumps(
                op_to_dict(
                    BeginStroke(
                        stroke_id="s1",
                        author="t",
                        style=StrokeStyle(color="#111111", width=2),
                    )
                )
            ).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {stamp['agent_token']}",
            },
            method="POST",
        )
        with _OPENER.open(req, timeout=5) as resp:
            assert resp.status == 200
        assert proc.stdin is not None
        proc.stdin.close()
        assert proc.wait(timeout=10) == 0
        assert Document.load(target).revision == 1
        assert not (tmp_path / "root" / "host.json").exists()
        assert (tmp_path / "root" / ".gitignore").read_bytes() == b"host.json\nperf/\n"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
