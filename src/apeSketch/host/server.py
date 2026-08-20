"""HTTP + optional WebSocket Session host (prototype P1).

Live multi-client WS needs ``websockets`` (included in ``pip install apeSketch``).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from apeSketch.assets import AssetStore
from apeSketch.document import Document
from apeSketch.errors import DocumentError
from apeSketch.host.perf_store import append_sample, summarize
from apeSketch.host.qr_svg import board_qr_svg
from apeSketch.host.session_store import SessionStore
from apeSketch.session import SketchSession
from apeSketch.substrate import export_filename, title_from_open_request

STATIC_DIR = Path(__file__).resolve().parent / "static"
REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_HOST = "0.0.0.0"
# Keep clear of apeCAD scratchpad (8765).
DEFAULT_PORT = 9966
ASSET_DIR = REPO_ROOT / ".apeSketch" / "assets"
SESSIONS_DIR = REPO_ROOT / ".apeSketch" / "sessions"
HOST_STAMP = "host.json"
AUTOSAVE_DELAY_S = 0.8


def _is_desk_lan(ip: str) -> bool:
    """Home/office Wi-Fi. Skip loopback, link-local, and Tailscale CGNAT."""
    parts = ip.split(".")
    if len(parts) != 4:
        return False
    try:
        nums = [int(part) for part in parts]
    except ValueError:
        return False
    first, second = nums[0], nums[1]
    if first == 127 or first == 169:
        return False
    if first == 100 and 64 <= second <= 127:
        return False
    if first == 10:
        return True
    if first == 192 and second == 168:
        return True
    return first == 172 and 16 <= second <= 31


def _lan_candidates() -> list[str]:
    found: list[str] = []
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if _is_desk_lan(ip) and ip not in found:
                found.append(ip)
    except OSError:
        pass
    return found


def _lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            guess = sock.getsockname()[0]
        if _is_desk_lan(guess):
            return guess
    except OSError:
        pass
    candidates = _lan_candidates()
    return candidates[0] if candidates else "127.0.0.1"


def _path_or_env(cli: str | None, env_name: str) -> Path | None:
    raw = (cli or os.environ.get(env_name) or "").strip()
    if not raw:
        return None
    return Path(raw).expanduser().resolve()


def resolve_instance(
    *,
    root: str | None = None,
    sessions: str | None = None,
    assets: str | None = None,
) -> tuple[Path, Path, Path]:
    """Bind this process to a folder (Workbench ``tools/apeSketch`` or ``.apeSketch``)."""
    root_path = _path_or_env(root, "APESKETCH_ROOT")
    sessions_path = _path_or_env(sessions, "APESKETCH_SESSION_SKETCHES")
    assets_path = _path_or_env(assets, "APESKETCH_ASSETS")
    if root_path is None:
        root_path = (REPO_ROOT / ".apeSketch").resolve()
    if sessions_path is None:
        files = root_path / "files"
        sessions_path = files if files.is_dir() else (root_path / "sessions")
    if assets_path is None:
        pictures = root_path / "pictures"
        assets_path = pictures if pictures.is_dir() else (root_path / "assets")
    sessions_path.mkdir(parents=True, exist_ok=True)
    assets_path.mkdir(parents=True, exist_ok=True)
    return root_path, sessions_path, assets_path


def write_host_stamp(root: Path, payload: dict[str, Any]) -> Path:
    path = root / HOST_STAMP
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def clear_host_stamp(root: Path) -> None:
    path = root / HOST_STAMP
    try:
        path.unlink()
    except OSError:
        pass


class SessionHttpServer(ThreadingHTTPServer):
    def __init__(
        self,
        address: tuple[str, int],
        session: SketchSession,
        *,
        advertise_host: str,
        ws_port: int,
        store: SessionStore,
        instance_root: Path | None = None,
        sessions_dir: Path | None = None,
        assets_dir: Path | None = None,
        http_only: bool = False,
    ) -> None:
        self.session = session
        self.advertise_host = advertise_host
        self.ws_port = ws_port
        self.store = store
        self.instance_root = (
            instance_root.resolve() if instance_root is not None else (REPO_ROOT / ".apeSketch")
        )
        self.sessions_dir = sessions_dir.resolve() if sessions_dir is not None else store.root
        self.assets_dir = assets_dir.resolve() if assets_dir is not None else ASSET_DIR
        self.http_only = http_only
        self._autosave_timer: threading.Timer | None = None
        self._autosave_lock = threading.Lock()
        super().__init__(address, SessionHttpHandler)
        session.on_change(lambda _msg: self.schedule_autosave())

    def host_payload(self) -> dict[str, Any]:
        http_port = int(self.server_address[1])
        return {
            "pid": os.getpid(),
            "root": str(self.instance_root),
            "sessions": str(self.sessions_dir),
            "assets": str(self.assets_dir),
            "http_port": http_port,
            "ws_port": 0 if self.http_only else self.ws_port,
            "advertise_host": self.live_advertise(),
            "http_only": self.http_only,
        }

    def live_advertise(self) -> str:
        """Current desk LAN IP — Wi-Fi can move after the process starts."""
        host = _lan_ip()
        self.advertise_host = host
        return host

    def pair_payload(self) -> dict[str, Any]:
        host = self.live_advertise()
        http_port = int(self.server_address[1])
        board = f"http://{host}:{http_port}/"
        pair = f"http://{host}:{http_port}/pair"
        if self.http_only:
            return {
                "room": self.session.room_code,
                "token": self.session.token,
                "ws": "",
                "board": board,
                "pair": pair,
                "http_port": http_port,
                "ws_port": 0,
                "http_only": True,
            }
        info = self.session.pair_info(host=host, port=self.ws_port)
        info["board"] = board
        info["pair"] = pair
        info["http_port"] = http_port
        info["ws_port"] = self.ws_port
        info["http_only"] = False
        return info

    def session_payload(self) -> dict[str, Any]:
        return {
            "active_id": self.session.session_id,
            "title": self.session.session_title,
            "revision": self.session.document.revision,
            "sessions": [meta.to_dict() for meta in self.store.list()],
        }

    def ensure_bound_session(self) -> dict[str, Any]:
        """Create a library entry if the live board is not bound yet."""
        if self.session.session_id is not None:
            meta = self.store.save(
                self.session.session_id,
                self.session.document,
                title=self.session.session_title,
            )
            self.session.bind_session(meta.id, meta.title)
            return meta.to_dict()
        meta = self.store.create(
            self.session.document,
            title=self.session.session_title,
        )
        self.session.bind_session(meta.id, meta.title)
        return meta.to_dict()

    def schedule_autosave(self) -> None:
        with self._autosave_lock:
            if self._autosave_timer is not None:
                self._autosave_timer.cancel()
            timer = threading.Timer(AUTOSAVE_DELAY_S, self._autosave_now)
            timer.daemon = True
            self._autosave_timer = timer
            timer.start()

    def _autosave_now(self) -> None:
        with self._autosave_lock:
            self._autosave_timer = None
        try:
            if self.session.session_id is None:
                if self.session.document.revision <= 0:
                    return
                self.ensure_bound_session()
                return
            self.store.save(
                self.session.session_id,
                self.session.document,
                title=self.session.session_title,
            )
        except (DocumentError, OSError):
            return

    def flush_autosave(self) -> None:
        with self._autosave_lock:
            if self._autosave_timer is not None:
                self._autosave_timer.cancel()
                self._autosave_timer = None
        try:
            if self.session.session_id is None:
                if self.session.document.revision > 0:
                    self.ensure_bound_session()
                return
            self.store.save(
                self.session.session_id,
                self.session.document,
                title=self.session.session_title,
            )
        except (DocumentError, OSError):
            return


class SessionHttpHandler(BaseHTTPRequestHandler):
    server: SessionHttpServer  # type: ignore[assignment]

    def log_message(self, format: str, *args: object) -> None:
        return

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if path in ("/", "/index.html", "/board.html"):
            self._send_file(
                STATIC_DIR / "board.html",
                "text/html; charset=utf-8",
                no_store=True,
            )
            return
        if path == "/board.js":
            self._send_file(
                STATIC_DIR / "board.js",
                "text/javascript; charset=utf-8",
                no_store=True,
            )
            return
        if path == "/selection.js":
            self._send_file(
                STATIC_DIR / "selection.js",
                "text/javascript; charset=utf-8",
                no_store=True,
            )
            return
        if path == "/pair":
            self._send_file(
                STATIC_DIR / "pair.html",
                "text/html; charset=utf-8",
                no_store=True,
            )
            return
        if path == "/api/snapshot":
            self._send_json(200, self.server.session.snapshot_message())
            return
        if path == "/api/host":
            self._send_json(200, self.server.host_payload())
            return
        if path == "/api/sessions":
            self._send_json(200, self.server.session_payload())
            return
        if path == "/api/pair":
            self._send_json(200, self.server.pair_payload())
            return
        if path == "/api/perf/summary":
            self._send_json(200, summarize(root=REPO_ROOT))
            return
        if path.startswith("/api/asset/"):
            asset_id = path[len("/api/asset/") :].strip("/")
            if not asset_id or "/" in asset_id:
                self._send_json(404, {"error": "missing asset id"})
                return
            item = self.server.session.assets.get(asset_id)
            if item is None:
                self._send_json(404, {"error": "unknown asset"})
                return
            self.send_response(200)
            self.send_header("Content-Type", item.mime)
            self.send_header("Content-Length", str(len(item.data)))
            self.send_header("Cache-Control", "public, max-age=3600")
            self._cors()
            self.end_headers()
            self.wfile.write(item.data)
            return
        if path == "/api/export/svg":
            page = self.server.session.document.page()
            svg = Document._page_to_svg(page, assets=self.server.session.assets)
            raw = svg.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header(
                "Content-Disposition",
                f'attachment; filename="apesketch-{self.server.session.document.revision}.svg"',
            )
            self.send_header("Cache-Control", "no-store")
            self._cors()
            self.end_headers()
            self.wfile.write(raw)
            return
        if path == "/api/export/json":
            payload = self.server.session.document.to_dict()
            raw = json.dumps(payload, indent=2).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header(
                "Content-Disposition",
                f'attachment; filename="{export_filename(product="apeSketch", revision=self.server.session.document.revision)}"',
            )
            self.send_header("Cache-Control", "no-store")
            self._cors()
            self.end_headers()
            self.wfile.write(raw)
            return
        if path == "/api/pair/qr.svg":
            board = str(self.server.pair_payload()["board"])
            try:
                svg = board_qr_svg(board)
            except DocumentError as exc:
                self._send_json(503, {"error": str(exc)})
                return
            raw = svg.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)
            return
        self._send_json(404, {"error": f"unknown path {path}"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/perf":
            try:
                payload = self._read_json_object()
                meta = append_sample(payload, root=REPO_ROOT)
                self._send_json(200, meta)
            except DocumentError as exc:
                self._send_json(400, {"error": str(exc)})
            except OSError as exc:
                self._send_json(500, {"error": str(exc)})
            return
        if parsed.path in ("/api/asset", "/api/asset/"):
            try:
                payload = self._read_json_object()
                mime = payload.get("mime", "image/png")
                data_b64 = payload.get("data_base64")
                if not isinstance(mime, str) or not isinstance(data_b64, str):
                    raise DocumentError("mime and data_base64 required")
                item = self.server.session.assets.put_base64(data_b64, mime)
                self._send_json(
                    200,
                    {
                        "asset_id": item.asset_id,
                        "mime": item.mime,
                        "bytes": len(item.data),
                        "url": f"/api/asset/{item.asset_id}",
                    },
                )
            except DocumentError as exc:
                self._send_json(400, {"error": str(exc)})
            except OSError as exc:
                self._send_json(500, {"error": str(exc)})
            return
        if parsed.path == "/api/sessions/save":
            try:
                payload = self._read_json_object_optional()
                title = payload.get("title")
                if title is not None and not isinstance(title, str):
                    raise DocumentError("title must be a string")
                if isinstance(title, str) and title.strip():
                    self.server.session.session_title = title.strip()
                meta = self.server.ensure_bound_session()
                self._send_json(200, {"session": meta, **self.server.session_payload()})
            except DocumentError as exc:
                self._send_json(400, {"error": str(exc)})
            except OSError as exc:
                self._send_json(500, {"error": str(exc)})
            return
        if parsed.path == "/api/sessions/new":
            try:
                payload = self._read_json_object_optional()
                title = payload.get("title")
                if title is not None and not isinstance(title, str):
                    raise DocumentError("title must be a string")
                self.server.flush_autosave()
                label = title.strip() if isinstance(title, str) and title.strip() else "Untitled"
                doc = Document()
                meta = self.server.store.create(doc, title=label)
                self.server.session.replace_document(
                    doc,
                    session_id=meta.id,
                    session_title=meta.title,
                )
                self._send_json(
                    200,
                    {
                        "session": meta.to_dict(),
                        "snapshot": self.server.session.snapshot_message(),
                        **self.server.session_payload(),
                    },
                )
            except DocumentError as exc:
                self._send_json(400, {"error": str(exc)})
            except OSError as exc:
                self._send_json(500, {"error": str(exc)})
            return
        if parsed.path == "/api/sessions/load":
            try:
                payload = self._read_json_object()
                sid = payload.get("id")
                if not isinstance(sid, str) or not sid:
                    raise DocumentError("id required")
                self.server.flush_autosave()
                meta, doc = self.server.store.load(sid)
                self.server.session.replace_document(
                    doc,
                    session_id=meta.id,
                    session_title=meta.title,
                )
                self._send_json(
                    200,
                    {
                        "session": meta.to_dict(),
                        "snapshot": self.server.session.snapshot_message(),
                        **self.server.session_payload(),
                    },
                )
            except DocumentError as exc:
                self._send_json(400, {"error": str(exc)})
            except OSError as exc:
                self._send_json(500, {"error": str(exc)})
            return
        if parsed.path == "/api/sessions/open":
            try:
                payload = self._read_json_object()
                doc_raw = payload.get("document")
                if not isinstance(doc_raw, dict):
                    raise DocumentError("document object required")
                title = payload.get("title")
                filename = payload.get("filename")
                if title is not None and not isinstance(title, str):
                    raise DocumentError("title must be a string")
                if filename is not None and not isinstance(filename, str):
                    raise DocumentError("filename must be a string")
                label = title_from_open_request(title, filename)
                self.server.flush_autosave()
                doc = Document.from_dict({str(k): v for k, v in doc_raw.items()})
                meta = self.server.store.create(doc, title=label)
                self.server.session.replace_document(
                    doc,
                    session_id=meta.id,
                    session_title=meta.title,
                )
                self._send_json(
                    200,
                    {
                        "session": meta.to_dict(),
                        "snapshot": self.server.session.snapshot_message(),
                        **self.server.session_payload(),
                    },
                )
            except DocumentError as exc:
                self._send_json(400, {"error": str(exc)})
            except OSError as exc:
                self._send_json(500, {"error": str(exc)})
            return
        if parsed.path == "/api/sessions/rename":
            try:
                payload = self._read_json_object()
                sid = payload.get("id")
                title = payload.get("title")
                if not isinstance(sid, str) or not sid:
                    raise DocumentError("id required")
                if not isinstance(title, str):
                    raise DocumentError("title must be a string")
                meta = self.server.store.rename(sid, title)
                if self.server.session.session_id == sid:
                    self.server.session.bind_session(meta.id, meta.title)
                    self.server.session.broadcast_snapshot()
                self._send_json(200, {"session": meta.to_dict(), **self.server.session_payload()})
            except DocumentError as exc:
                self._send_json(400, {"error": str(exc)})
            except OSError as exc:
                self._send_json(500, {"error": str(exc)})
            return
        if parsed.path == "/api/sessions/delete":
            try:
                payload = self._read_json_object()
                sid = payload.get("id")
                if not isinstance(sid, str) or not sid:
                    raise DocumentError("id required")
                if self.server.session.session_id == sid:
                    raise DocumentError("cannot delete the active session")
                self.server.store.delete(sid)
                self._send_json(200, self.server.session_payload())
            except DocumentError as exc:
                self._send_json(400, {"error": str(exc)})
            except OSError as exc:
                self._send_json(500, {"error": str(exc)})
            return
        if parsed.path != "/api/op":
            self._send_json(404, {"error": f"unknown path {parsed.path}"})
            return
        try:
            payload = self._read_json_object()
            message = self.server.session.apply_dict(payload)
            self._send_json(200, message)
        except DocumentError as exc:
            self._send_json(400, {"error": str(exc)})

    def _read_json_object_optional(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        if not raw.strip():
            return {}
        parsed: object = json.loads(raw.decode("utf-8") or "null")
        if parsed is None:
            return {}
        if not isinstance(parsed, dict):
            raise DocumentError("JSON body must be an object")
        return {str(k): v for k, v in parsed.items()}

    def _read_json_object(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        parsed: object = json.loads(raw.decode("utf-8") or "null")
        if not isinstance(parsed, dict):
            raise DocumentError("JSON body must be an object")
        return {str(k): v for k, v in parsed.items()}

    def _cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _send_file(self, path: Path, content_type: str, *, no_store: bool = False) -> None:
        if not path.is_file():
            self._send_json(404, {"error": f"missing {path.name}"})
            return
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if no_store:
            self.send_header("Cache-Control", "no-store, max-age=0")
            self.send_header("Pragma", "no-cache")
        self.end_headers()
        self.wfile.write(data)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self._cors()
        self.end_headers()
        self.wfile.write(raw)


async def _ws_handler(websocket: Any, session: SketchSession) -> None:
    request = getattr(websocket, "request", None)
    path = getattr(request, "path", "") if request is not None else ""
    query = parse_qs(urlparse(path).query)
    room = (query.get("room") or [""])[0]
    token = (query.get("token") or [""])[0]
    try:
        session.authorize(room, token)
    except DocumentError:
        await websocket.close(code=4401, reason="unauthorized")
        return

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    def on_message(message: dict[str, Any]) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, message)

    session.subscribe(on_message)
    try:
        await websocket.send(json.dumps(session.snapshot_message()))

        async def sender() -> None:
            while True:
                message = await queue.get()
                await websocket.send(json.dumps(message))

        async def receiver() -> None:
            async for raw in websocket:
                try:
                    parsed_msg: object = json.loads(raw)
                except json.JSONDecodeError:
                    await websocket.send(json.dumps({"type": "error", "message": "invalid json"}))
                    continue
                if not isinstance(parsed_msg, dict):
                    await websocket.send(
                        json.dumps({"type": "error", "message": "object required"})
                    )
                    continue
                msg_type = parsed_msg.get("type")
                if msg_type == "hello":
                    continue
                if msg_type == "op":
                    op_payload = parsed_msg.get("op")
                    if not isinstance(op_payload, dict):
                        await websocket.send(
                            json.dumps({"type": "error", "message": "op payload required"})
                        )
                        continue
                    try:
                        session.apply_dict(
                            {str(k): v for k, v in op_payload.items()},
                            exclude=on_message,
                        )
                    except DocumentError as exc:
                        await websocket.send(json.dumps({"type": "error", "message": str(exc)}))
                    continue
                if msg_type == "ops":
                    ops_payload = parsed_msg.get("ops")
                    if not isinstance(ops_payload, list) or not ops_payload:
                        await websocket.send(
                            json.dumps({"type": "error", "message": "ops array required"})
                        )
                        continue
                    batch: list[dict[str, Any]] = []
                    for item in ops_payload:
                        if not isinstance(item, dict):
                            await websocket.send(
                                json.dumps({"type": "error", "message": "ops entries must be objects"})
                            )
                            batch = []
                            break
                        batch.append({str(k): v for k, v in item.items()})
                    if not batch:
                        continue
                    try:
                        session.apply_many_dicts(batch, exclude=on_message)
                    except DocumentError as exc:
                        await websocket.send(json.dumps({"type": "error", "message": str(exc)}))
                    continue
                if "op" in parsed_msg:
                    try:
                        session.apply_dict(
                            {str(k): v for k, v in parsed_msg.items()},
                            exclude=on_message,
                        )
                    except DocumentError as exc:
                        await websocket.send(json.dumps({"type": "error", "message": str(exc)}))
                    continue
                await websocket.send(json.dumps({"type": "error", "message": "unknown message"}))

        await asyncio.gather(sender(), receiver())
    finally:
        session.unsubscribe(on_message)


async def _run_ws(session: SketchSession, host: str, port: int) -> None:
    try:
        from websockets.asyncio.server import serve
    except ImportError as exc:
        raise SystemExit("WebSocket host requires: pip install apeSketch") from exc

    async def handler(websocket: Any) -> None:
        await _ws_handler(websocket, session)

    async with serve(handler, host, port):
        await asyncio.Future()


def _title_from_open_request(title: str | None, filename: str | None) -> str:
    if isinstance(title, str) and title.strip():
        return title.strip()
    if isinstance(filename, str) and filename.strip():
        stem = Path(filename.strip()).stem
        if stem.endswith(".apesketch"):
            stem = stem[: -len(".apesketch")]
        if stem.strip():
            return stem.strip()
    return "Untitled"


def _resolve_startup_document(
    store: SessionStore,
    *,
    load: str | None,
    resume: bool,
) -> tuple[Document, str | None, str]:
    """Return (document, session_id, title) for host startup."""
    if load:
        candidate = Path(load)
        if candidate.is_file():
            return Document.load(candidate), None, candidate.stem
        meta, doc = store.load(load)
        return doc, meta.id, meta.title
    if resume:
        latest = store.latest()
        if latest is not None:
            meta, doc = store.load(latest.id)
            return doc, meta.id, meta.title
    return Document(), None, "Untitled"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="apeSketch ink Session host")
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--ws-port", type=int, default=None, help="defaults to HTTP port + 1")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument(
        "--http-only",
        action="store_true",
        help="serve HTTP board without WebSocket (POST /api/op only)",
    )
    parser.add_argument(
        "--root",
        default=None,
        help="instance folder (Workbench: tools/apeSketch). Env: APESKETCH_ROOT",
    )
    parser.add_argument(
        "--sessions",
        default=None,
        help="session library directory. Env: APESKETCH_SESSION_SKETCHES",
    )
    parser.add_argument(
        "--assets",
        default=None,
        help="asset / pictures directory. Env: APESKETCH_ASSETS",
    )
    parser.add_argument(
        "--load",
        default=None,
        help="open a saved session id or a .ape.json / .apesketch.json path",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="open the most recently updated saved session",
    )
    args = parser.parse_args(argv)

    instance_root, sessions_dir, assets_dir = resolve_instance(
        root=args.root,
        sessions=args.sessions,
        assets=args.assets,
    )
    store = SessionStore(sessions_dir)
    document, session_id, session_title = _resolve_startup_document(
        store,
        load=args.load,
        resume=args.resume,
    )
    session = SketchSession(document, assets=AssetStore(assets_dir))
    session.bind_session(session_id, session_title)
    http_port = args.port
    ws_port = args.ws_port if args.ws_port is not None else http_port + 1
    advertise = _lan_ip()

    http = SessionHttpServer(
        (args.host, http_port),
        session,
        advertise_host=advertise,
        ws_port=ws_port,
        store=store,
        instance_root=instance_root,
        sessions_dir=sessions_dir,
        assets_dir=assets_dir,
        http_only=args.http_only,
    )
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    stamp = write_host_stamp(instance_root, http.host_payload())

    board_url = f"http://{advertise}:{http_port}/"
    print(f"apeSketch board  {board_url}", flush=True)
    print(f"apeSketch pair   http://{advertise}:{http_port}/pair", flush=True)
    print(f"apeSketch room   {session.room_code}", flush=True)
    print(f"apeSketch root   {instance_root}", flush=True)
    print(f"apeSketch stamp  {stamp}", flush=True)
    if session.session_id:
        print(
            f"apeSketch session {session.session_id} · {session.session_title}",
            flush=True,
        )
    else:
        print(f"apeSketch sessions {sessions_dir}", flush=True)

    if not args.no_browser:
        webbrowser.open(f"http://127.0.0.1:{http_port}/")

    try:
        if args.http_only:
            print("apeSketch mode   HTTP only (no WS)", flush=True)
            try:
                threading.Event().wait()
            except KeyboardInterrupt:
                pass
            return

        pair = session.pair_info(host=advertise, port=ws_port)
        print(f"apeSketch ws     {pair['ws']}", flush=True)
        try:
            asyncio.run(_run_ws(session, args.host, ws_port))
        except KeyboardInterrupt:
            pass
    finally:
        http.flush_autosave()
        http.shutdown()
        clear_host_stamp(instance_root)


if __name__ == "__main__":
    main()
