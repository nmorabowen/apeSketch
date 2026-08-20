from __future__ import annotations

import json
from threading import Thread
from urllib.request import Request, urlopen

from apeSketch.document import Document
from apeSketch.host.server import (
    SessionHttpServer,
    _is_desk_lan,
    _title_from_open_request,
    resolve_instance,
)
from apeSketch.host.session_store import SessionStore
from apeSketch.ops import BeginStroke
from apeSketch.session import SketchSession
from apeSketch.types import StrokeStyle


def test_desk_lan_skips_tailscale_and_loopback():
    assert _is_desk_lan("192.168.1.66") is True
    assert _is_desk_lan("10.0.0.5") is True
    assert _is_desk_lan("127.0.0.1") is False
    assert _is_desk_lan("169.254.1.1") is False
    assert _is_desk_lan("100.85.76.55") is False
    assert _is_desk_lan("192.168.68.105") is True


def test_resolve_instance_prefers_files_and_pictures(tmp_path):
    root = tmp_path / "apeSketch"
    (root / "files").mkdir(parents=True)
    (root / "pictures").mkdir()
    bound, sessions, assets = resolve_instance(root=str(root))
    assert bound == root.resolve()
    assert sessions == (root / "files").resolve()
    assert assets == (root / "pictures").resolve()


def test_resolve_instance_cli_overrides_layout(tmp_path):
    root = tmp_path / "inst"
    sessions = tmp_path / "sess"
    assets = tmp_path / "pix"
    bound, sess, pix = resolve_instance(
        root=str(root),
        sessions=str(sessions),
        assets=str(assets),
    )
    assert bound == root.resolve()
    assert sess == sessions.resolve()
    assert pix == assets.resolve()
    assert sess.is_dir()
    assert pix.is_dir()


def test_title_from_open_request_prefers_explicit_title():
    assert _title_from_open_request("Bridge", "other.apesketch.json") == "Bridge"
    assert _title_from_open_request("  ", "notes.apesketch.json") == "notes"


def test_title_from_open_request_uses_filename():
    assert _title_from_open_request(None, "sketch.apesketch.json") == "sketch"
    assert _title_from_open_request(None, "sketch.json") == "sketch"
    assert _title_from_open_request(None, "") == "Untitled"


def test_api_sessions_open_imports_document(tmp_path):
    sessions = tmp_path / "sessions"
    assets = tmp_path / "assets"
    sessions.mkdir()
    assets.mkdir()
    store = SessionStore(sessions)
    session = SketchSession(Document())
    httpd = SessionHttpServer(
        ("127.0.0.1", 0),
        session,
        advertise_host="127.0.0.1",
        ws_port=0,
        store=store,
        sessions_dir=sessions,
        assets_dir=assets,
        http_only=True,
    )
    thread = Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        port = int(httpd.server_address[1])
        doc = Document()
        doc.apply(
            BeginStroke(
                stroke_id="s1",
                author="t",
                style=StrokeStyle(color="#111111", width=2),
            )
        )
        body = json.dumps(
            {"document": doc.to_dict(), "filename": "imported.apesketch.json"}
        ).encode("utf-8")
        req = Request(
            f"http://127.0.0.1:{port}/api/sessions/open",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        assert payload["session"]["title"] == "imported"
        assert payload["snapshot"]["document"]["revision"] == 1
        assert len(payload["sessions"]) == 1
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_api_host_reports_instance(tmp_path):
    root = tmp_path / "tools" / "apeSketch"
    sessions = root / "files"
    assets = root / "pictures"
    sessions.mkdir(parents=True)
    assets.mkdir(parents=True)
    store = SessionStore(sessions)
    session = SketchSession(Document())
    httpd = SessionHttpServer(
        ("127.0.0.1", 0),
        session,
        advertise_host="127.0.0.1",
        ws_port=0,
        store=store,
        instance_root=root,
        sessions_dir=sessions,
        assets_dir=assets,
        http_only=True,
    )
    thread = Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        port = int(httpd.server_address[1])
        with urlopen(f"http://127.0.0.1:{port}/api/host") as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        assert payload["root"] == str(root.resolve())
        assert payload["sessions"] == str(sessions.resolve())
        assert payload["assets"] == str(assets.resolve())
        assert payload["http_port"] == port
        assert payload["http_only"] is True
        assert payload["pid"] > 0
        pair = json.loads(urlopen(f"http://127.0.0.1:{port}/api/pair").read().decode("utf-8"))
        assert pair["http_only"] is True
        assert pair["ws"] == ""
        assert pair["board"].startswith("http://")
    finally:
        httpd.shutdown()
        httpd.server_close()
