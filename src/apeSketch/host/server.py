"""HTTP Session host: routes, static files, autosave, pairing.

The WebSocket bridge lives in ``apeSketch.host.ws``; the CLI and host
lifecycle live in ``apeSketch.host.cli``; who may write lives in
``apeSketch.host.auth``. ``main`` is re-exported here for the ``apeSketch``
console script and older callers.

Every POST but ``/api/measure`` needs a token; loopback peers read freely,
LAN peers read with a token and only while pairing is on (ADR 0016 §6).

``POST /api/revert {rev, author?, note?, allow_foreign?}`` rolls one revision
back as a new revision (ADR 0016 A2; ``SketchSession.revert``, which also says
what the boards are sent).

``GET /api/history?page=&limit=&before=`` lists the recorded revisions newest
first (``historylog.history_page``) and ``POST /api/history/restore {rev, page?,
author?, note?, allow_foreign?}`` makes one page look as it did after a revision,
as one new revision (``SketchSession.restore``). ``POST /api/history/purge
{"confirm": true}`` forgets the history for good, here and in the saved file; it
takes the room token (a person at the board) and is refused to every agent.
``GET /api/export/json`` leaves the recorded states out unless ``?history=1``.

For agents (spec 0.7): ``GET /api/changes?since=N`` (the revision journal),
``GET /api/wait?rev=N&timeout=s`` (long-poll until the revision moves),
``GET /api/claims``, and ``POST /api/claims`` / ``/api/claims/release`` (an
attached actor's "working here" regions, display only), and
``POST /api/presence`` / ``GET /api/presence`` (an attached actor's cursor,
shown for a few seconds, never part of the Document; spec item 15).
"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs, urlparse

from apeSketch import export, mathrender
from apeSketch.assets import is_asset_id
from apeSketch.claims import ClaimError
from apeSketch.document import Document
from apeSketch.errors import DocumentError, RenderUnavailableError
from apeSketch.host.auth import (
    ACTOR_HEADER,
    AuthError,
    Caller,
    HostAuth,
    bearer,
    is_local_request,
    is_loopback,
    unauthorized,
)
from apeSketch.host.instance import InstancePaths, detect_lan_ip, iter_http_ports
from apeSketch.host.perf_store import append_sample, summarize
from apeSketch.host.qr_svg import board_qr_svg
from apeSketch.host.session_store import SessionStore
from apeSketch.host.ws import WsControl
from apeSketch.limits import safe_dumps
from apeSketch.presence import PresenceError
from apeSketch.session import WAIT_MAX_S, SketchSession, error_response, internal_response
from apeSketch.substrate import (
    canonical_json,
    export_filename,
    loads_strict,
    title_from_open_request,
)
from apeSketch.textlayout import measure_request

log = logging.getLogger("apeSketch")

STATIC_DIR = Path(__file__).resolve().parent / "static"
# Workbench may assign these before calling main(); otherwise resolve_instance.
SESSIONS_DIR: Path | None = None
ASSET_DIR: Path | None = None
AUTOSAVE_DELAY_S = 0.8
PAIR_ROUTES = ("/api/pair/start", "/api/pair/stop")
LOOPBACK_ONLY = ("/api/pair", "/api/pair/qr.svg", *PAIR_ROUTES)
"""Routes that answer loopback peers only: they hand out or open the room."""
ASSET_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox"
"""``GET /api/asset/<id>``: an asset opened as a page runs no script and loads
nothing from anywhere (``img-src data:`` lets an SVG's embedded rasters show)."""
REFUSED_BODY_LIMIT = 8 * 1024 * 1024


def board_csp(ws_ports: tuple[int, ...]) -> str:
    """The board page's Content-Security-Policy: its own scripts only (no inline
    script, no eval), its WebSocket ports, pictures from itself, data: and blob:.
    Inline styles stay allowed (the page and the text editor use them)."""
    ws = " ".join(f"ws://*:{p} wss://*:{p}" for p in dict.fromkeys(ws_ports) if p)
    return (
        "default-src 'self'; script-src 'self'; object-src 'none'; base-uri 'none'; "
        "form-action 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
        f"font-src 'self'; connect-src 'self'{' ' + ws if ws else ''}"
    )
"""A refused request's body is read (and dropped) up to this size."""


_RENDER_ROUTES = frozenset({"/api/export/svg", "/api/export/png", "/api/export/pdf"})


def _first(query: dict[str, list[str]], key: str) -> str | None:
    values = query.get(key)
    return values[0] if values else None


def _int(query: dict[str, list[str]], key: str) -> int:
    raw = _first(query, key)
    if raw is None or raw.strip() == "":
        raise DocumentError(f"{key} is required")
    try:
        value = int(raw)
    except ValueError:
        raise DocumentError(f"{key} must be an integer") from None
    if value < 0:
        raise DocumentError(f"{key} must be a non-negative integer")
    return value


def _opt_int(query: dict[str, list[str]], key: str) -> int | None:
    return None if (_first(query, key) or "").strip() == "" else _int(query, key)


def _float(query: dict[str, list[str]], key: str, default: float) -> float:
    raw = _first(query, key)
    if raw is None or raw == "":
        return default
    try:
        return float(raw)
    except ValueError:
        raise DocumentError(f"{key} must be a number") from None


class SessionHttpServer(ThreadingHTTPServer):
    # Exclusive bind so a second instance cannot share a port (ADR 0007).
    allow_reuse_address = False
    daemon_threads = True
    block_on_close = False

    def __init__(
        self,
        address: tuple[str, int],
        session: SketchSession,
        *,
        advertise_host: str,
        ws_port: int,
        store: SessionStore,
        instance: InstancePaths,
        http_only: bool = False,
        file_path: Path | None = None,
    ) -> None:
        self.session = session
        # A file-bound host (ADR 0013) saves to this path, not the library.
        self.file_path = file_path
        self.advertise_host = advertise_host
        self.ws_port = ws_port
        self.store = store
        self.instance = instance
        self.http_only = http_only
        self._autosave_timer: threading.Timer | None = None
        self._autosave_lock = threading.Lock()
        # One save at a time (autosave timer, flushes, explicit saves), so an
        # older snapshot never lands after a newer one.
        self._save_lock = threading.RLock()
        # Bound to a non-loopback address (--pair binds 0.0.0.0): the LAN is
        # reachable from the start, and pairing only gates it.
        self.bind_host = address[0]
        self.lan_bound = not is_loopback(address[0]) if address[0] else True
        self.auth = HostAuth(session, lan_open=self.lan_bound)
        self.ws_control = WsControl()
        self._pair_lock = threading.Lock()
        self._lan_http: LanListener | None = None
        self.lan_http_port = 0
        self.lan_ws_port = 0
        super().__init__(address, SessionHttpHandler)
        self.timeout = 0.5
        session.on_change(lambda _msg: self.schedule_autosave())

    def host_payload(self) -> dict[str, Any]:
        # Never a token: GET /api/host answers anyone who may read.
        return {
            "pid": os.getpid(),
            "root": str(self.instance.root),
            "sessions": str(self.instance.sessions),
            "assets": str(self.instance.assets),
            "http_port": int(self.server_address[1]),
            "ws_port": self.ws_port,
            "advertise_host": self.advertise_host,
            "http_only": self.http_only,
            "file": str(self.file_path) if self.file_path is not None else None,
            "bind": self.bind_host,
            "pairing": self.auth.lan_open,
        }

    # ---- pairing (ADR 0016 §6)

    def pair_payload(self) -> dict[str, Any]:
        """``GET /api/pair``: the room token and the URLs (loopback peers only).

        ``board`` is what the QR shows: the LAN board URL with the room code,
        token and WebSocket port in its fragment (never sent to a server), or
        null while pairing is off. ``local`` is this machine's board.
        """
        http_port = int(self.server_address[1])
        session = self.session
        info = session.pair_info(host="127.0.0.1", port=self.ws_port)
        info["local"] = f"http://127.0.0.1:{http_port}/"
        info["pair"] = f"http://127.0.0.1:{http_port}/pair"
        info["http_port"] = http_port
        info["ws_port"] = self.ws_port
        lan_http, lan_ws = self.lan_ports()
        on = self.auth.lan_open
        info["pairing"] = on
        info["lan_host"] = self.advertise_host
        info["lan_http_port"] = lan_http if on else None
        info["lan_ws_port"] = lan_ws if on and not self.http_only else None
        info["board"] = None
        if on:
            fragment = f"room={session.room_code}&token={session.token}"
            if lan_ws and not self.http_only:
                fragment += f"&ws={lan_ws}"
            info["board"] = f"http://{self.advertise_host}:{lan_http}/#{fragment}"
        return info

    def lan_ports(self) -> tuple[int, int]:
        """The HTTP and WebSocket ports a LAN peer uses (0 while nothing listens there)."""
        if self.lan_bound:
            return int(self.server_address[1]), self.ws_port
        return self.lan_http_port, self.lan_ws_port

    def start_pairing(self) -> dict[str, Any]:
        """Open the LAN: tablets may connect until ``stop_pairing``.

        Bound to ``0.0.0.0`` the listeners already reach the LAN and only the
        gate opens. Bound to loopback, a second HTTP listener (and WebSocket
        listener) opens on this machine's LAN address, on the same ports when
        they are free there. Raises ``OSError`` with no LAN address.
        """
        with self._pair_lock:
            if self.auth.lan_open:
                return self.pair_payload()
            if self.lan_bound:
                # The listeners already reach the LAN; open the gate.
                if self.bind_host not in ("", "0.0.0.0", "::"):
                    self.advertise_host = self.bind_host
                self.auth.lan_open = True
                return self.pair_payload()
            lan = detect_lan_ip()
            if is_loopback(lan):
                raise OSError("this machine has no LAN address to pair on")
            listener = _bind_lan(lan, int(self.server_address[1]), self)
            try:
                ws_port = 0
                if not self.http_only and self.ws_control.bound:
                    ws_port = self.ws_control.open_lan(lan, self.ws_port)
            except OSError:
                listener.shutdown()
                listener.server_close()
                raise
            self.advertise_host = lan
            self._lan_http = listener
            self.lan_http_port = int(listener.server_address[1])
            self.lan_ws_port = ws_port
            self.auth.lan_open = True
            return self.pair_payload()

    def stop_pairing(self) -> dict[str, Any]:
        """Close the LAN again; connected tablets are dropped."""
        with self._pair_lock:
            self.auth.lan_open = False
            listener, self._lan_http = self._lan_http, None
            if listener is not None:
                listener.shutdown()
                listener.server_close()
            try:
                self.ws_control.close_lan()
                self.ws_control.drop_lan_clients()
            except (OSError, RuntimeError, TimeoutError):
                pass
            self.lan_http_port = 0
            self.lan_ws_port = 0
            return self.pair_payload()

    def server_close(self) -> None:
        with self._pair_lock:
            listener, self._lan_http = self._lan_http, None
        if listener is not None:
            listener.shutdown()
            listener.server_close()
        super().server_close()

    def session_payload(self) -> dict[str, Any]:
        return {
            "active_id": self.session.session_id,
            "title": self.session.session_title,
            "file": str(self.file_path) if self.file_path is not None else None,
            "revision": self.session.document.revision,
            "sessions": [meta.to_dict() for meta in self.store.list()],
        }

    def ensure_bound_session(self) -> dict[str, Any]:
        """Create a library entry if the live board is not bound yet."""
        with self._save_lock:
            return self._ensure_bound_session()

    def _ensure_bound_session(self) -> dict[str, Any]:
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

    def save_file(self) -> None:
        """Write the live Document to the bound file (ADR 0013)."""
        with self._save_lock:
            if self.file_path is not None:
                self.session.document.save(self.file_path)

    def unbind_file(self) -> None:
        """Flush to the bound file, then leave it: the board switched sessions."""
        self.flush_autosave()
        self.file_path = None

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
            with self._save_lock:
                if self.file_path is not None:
                    self.save_file()
                    return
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
            with self._save_lock:
                if self.file_path is not None:
                    self.save_file()
                    return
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
    protocol_version = "HTTP/1.0"

    def log_message(self, format: str, *args: object) -> None:
        return

    def do_OPTIONS(self) -> None:
        # No CORS: the board is served by the host, so its requests are
        # same-origin; a page from another origin gets no preflight approval.
        self.send_response(204)
        self.send_header("Allow", "GET, POST, OPTIONS")
        self.end_headers()

    # ---- who is asking (ADR 0016 §6)

    def _local(self) -> bool:
        return is_local_request(self.client_address[0], self.headers.get("Host"))

    def _token(self, *, query: str = "") -> str | None:
        found = bearer(self.headers)
        if found is None and query:
            # GET only: an <img src> cannot send a header.
            values = parse_qs(query).get("token")
            found = values[0] if values else None
        return found

    def _admit(self, path: str, *, query: str = "", write: bool) -> Caller | None:
        """Gate one request; on refusal answer it and return None.

        A LAN peer gets nothing while pairing is off, never the loopback-only
        routes, and must show a token to read. Every write needs a token.
        Returns the caller of a write, or ``Caller("room")`` for a read
        that needed none.
        """
        local = self._local()
        if not local and not self.server.auth.lan_open:
            self._refuse(AuthError(403, "pairing is off"))
            return None
        if path in LOOPBACK_ONLY and not local:
            self._refuse(AuthError(403, f"{path} answers this machine only"))
            return None
        if not write:
            if local or not path.startswith("/api/"):
                return Caller("room")
            if self.server.auth.reads(self._token(query=query)):
                return Caller("room")
            self._refuse(unauthorized("a LAN read"))
            return None
        try:
            return self.server.auth.caller(self._token(), self.headers.get(ACTOR_HEADER))
        except AuthError as exc:
            self._refuse(exc)
            return None

    def _send_auth_error(self, exc: AuthError) -> None:
        self._send_json(exc.status, exc.body())

    def _refuse(self, exc: AuthError) -> None:
        """Refuse a request whose body is still unread.

        The body is read first: answering while the client still sends it
        resets the connection, and the client sees an abort, not the 401.
        """
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if 0 < length <= REFUSED_BODY_LIMIT:
            self.rfile.read(length)
        self._send_json(exc.status, exc.body())

    def _guarded(self, handler: Callable[[], None]) -> None:
        """Run a request handler; an unexpected exception is a ``500``, not a dropped connection.

        The traceback goes to the host's log. The client gets a JSON body with no
        traceback and no path of this machine (``session.internal_response``).
        """
        try:
            handler()
        except (BrokenPipeError, ConnectionError, TimeoutError):
            self.close_connection = True  # the client left: nothing to answer
        except Exception:
            log.exception("%s %s failed", self.command, self.path.split("?", 1)[0])
            status, body = internal_response()
            try:
                self._send_json(status, body)
            except OSError:
                self.close_connection = True

    def do_GET(self) -> None:
        self._guarded(self._do_get)

    def do_POST(self) -> None:
        self._guarded(self._do_post)

    def _do_get(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        self.close_connection = True
        if self._admit(path, query=parsed.query, write=False) is None:
            return
        if path in ("/", "/index.html", "/board.html"):
            self._send_file(
                STATIC_DIR / "board.html",
                "text/html; charset=utf-8",
                no_store=True,
                csp=board_csp((self.server.ws_port, self.server.lan_ports()[1])),
            )
            return
        if path == "/pair":
            self._send_file(
                STATIC_DIR / "pair.html",
                "text/html; charset=utf-8",
                no_store=True,
            )
            return
        if path == "/api/host":
            self._send_json(200, self.server.host_payload())
            return
        if path == "/api/snapshot":
            self._send_json(200, self.server.session.snapshot_message())
            return
        if path == "/api/sessions":
            self._send_json(200, self.server.session_payload())
            return
        if path == "/api/pair":
            self._send_json(200, self.server.pair_payload())
            return
        if path in ("/api/changes", "/api/wait", "/api/claims", "/api/presence"):
            self._send_agent_read(path, parse_qs(parsed.query))
            return
        if path == "/api/history":
            query = parse_qs(parsed.query)
            try:
                self._send_json(
                    200,
                    self.server.session.history(
                        page_id=_first(query, "page") or None,
                        limit=_opt_int(query, "limit"),
                        before=_opt_int(query, "before"),
                    ),
                )
            except DocumentError as exc:
                self._send_json(400, {"error": str(exc)})
            return
        if path == "/api/perf/summary":
            self._send_json(200, summarize(directory=self.server.instance.perf))
            return
        if path.startswith("/api/asset/"):
            asset_id = path[len("/api/asset/") :].strip("/")
            if not is_asset_id(asset_id):
                self._send_json(404, {"error": "missing or malformed asset id"})
                return
            item = self.server.session.assets.get(asset_id)
            if item is None:
                self._send_json(404, {"error": "unknown asset"})
                return
            self.send_response(200)
            self.send_header("Content-Type", item.mime)
            self.send_header("Content-Length", str(len(item.data)))
            self.send_header("Cache-Control", "private, max-age=3600")
            # An asset opened on its own is a document: let it run nothing and
            # load nothing (SVGs are sanitised too; this is the second wall).
            self.send_header("Content-Security-Policy", ASSET_CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(item.data)
            return
        if path in _RENDER_ROUTES:
            self._send_render(path[len("/api/export/") :], parse_qs(parsed.query))
            return
        if path == "/api/export/json":
            # The board as it is. The recorded revisions hold what was erased from it
            # (ADR 0016 A2), so an export carries them only when asked: ?history=1.
            wants = parse_qs(parsed.query).get("history", [""])[-1].lower()
            payload = self.server.session.document.to_dict(
                records=wants in ("1", "true", "yes")
            )
            raw = canonical_json(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            download_name = export_filename(
                product="apeSketch", revision=self.server.session.document.revision
            )
            self.send_header(
                "Content-Disposition",
                f'attachment; filename="{download_name}"',
            )
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)
            return
        if path == "/api/pair/qr.svg":
            board: object = self.server.pair_payload()["board"]
            if not isinstance(board, str):
                self._send_json(
                    409, {"error": "pairing_off", "message": "POST /api/pair/start first"}
                )
                return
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
        if not path.startswith("/api/") and self._try_static_file(path):
            return
        self._send_json(404, {"error": f"unknown path {path}"})

    def _do_post(self) -> None:
        parsed = urlparse(self.path)
        # /api/measure computes and stores nothing: a read. Every other POST
        # writes (the board, the library, assets, perf samples, pairing).
        caller = self._admit(parsed.path, write=parsed.path != "/api/measure")
        if caller is None:
            return
        if parsed.path in PAIR_ROUTES:
            try:
                self._read_json_object_optional()  # nothing to read; drain it
            except (json.JSONDecodeError, DocumentError, UnicodeDecodeError):
                pass
            try:
                if parsed.path == "/api/pair/start":
                    self._send_json(200, self.server.start_pairing())
                else:
                    self._send_json(200, self.server.stop_pairing())
            except OSError as exc:
                self._send_json(503, {"error": "no_lan", "message": str(exc)})
            return
        if parsed.path == "/api/agents/attach":
            if caller.kind != "agent":
                self._refuse(AuthError(403, "attach needs the agent token (host.json)"))
                return
            try:
                payload = self._read_json_object_optional()
                self._send_json(200, self.server.auth.attach(payload.get("client")))
            except json.JSONDecodeError:
                self._send_json(400, {"error": "invalid JSON"})
            except DocumentError as exc:
                self._send_json(400, {"error": str(exc)})
            return
        if parsed.path in ("/api/claims", "/api/claims/release"):
            self._post_claim(parsed.path, caller)
            return
        if parsed.path == "/api/presence":
            self._post_presence(caller)
            return
        if parsed.path == "/api/perf":
            try:
                payload = self._read_json_object()
                meta = append_sample(payload, directory=self.server.instance.perf)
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
                if self.server.file_path is not None:
                    self.server.flush_autosave()
                    self._send_json(200, self.server.session_payload())
                    return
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
                self.server.unbind_file()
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
                self.server.unbind_file()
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
                self.server.unbind_file()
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
        if parsed.path == "/api/sessions/restore":
            # Undo of a delete: the session comes back from the trash.
            try:
                payload = self._read_json_object()
                sid = payload.get("id")
                if not isinstance(sid, str) or not sid:
                    raise DocumentError("id required")
                meta = self.server.store.restore(sid)
                self._send_json(200, {"restored": meta.to_dict(), **self.server.session_payload()})
            except DocumentError as exc:
                self._send_json(400, {"error": str(exc)})
            except OSError as exc:
                self._send_json(500, {"error": str(exc)})
            return
        if parsed.path == "/api/ops":
            # One atomic batch (ADR 0016 §3): 200 {rev, ids, applied}, 409 stale, 400 + index.
            try:
                payload = self.server.auth.stamp_batch(
                    caller, self._read_json_object(), self.server.session.document.may_restore
                )
                self._send_json(200, self.server.session.apply_batch_payload(payload))
            except json.JSONDecodeError:
                self._send_json(400, {"error": "invalid JSON"})
            except AuthError as exc:
                self._send_auth_error(exc)
            except DocumentError as exc:
                self._send_json(*error_response(exc))
            return
        if parsed.path == "/api/revert":
            # Roll one revision back as a new revision (ADR 0016 A2): 200 {rev, reverted,
            # applied, touched}; 409 revert_refused (conflict, no_records, reverted); 404
            # for a revision that does not exist; 400 + foreign for allow_foreign.
            try:
                payload = self.server.auth.stamp_batch(caller, self._read_json_object())
                self._send_json(200, self.server.session.revert_payload(payload))
            except json.JSONDecodeError:
                self._send_json(400, {"error": "invalid JSON"})
            except AuthError as exc:
                self._send_auth_error(exc)
            except DocumentError as exc:
                self._send_json(*error_response(exc))
            return
        if parsed.path == "/api/history/purge":
            # Forget the history for good: the journal, the log and every record, here
            # and in the saved file (ADR 0016 A2). A person's call, never an agent's:
            # 200 {purged, revision}; 403 for an agent; 400 without {"confirm": true}.
            try:
                payload = self._read_json_object()
                if caller.kind != "room":
                    raise AuthError(
                        403,
                        "only a person at the board may purge its history; "
                        "an agent cannot (ask the person to do it from the history panel)",
                    )
                if payload.get("confirm") is not True or set(payload) - {"confirm"}:
                    raise DocumentError(
                        'purging the history cannot be undone: send {"confirm": true}'
                    )
                answer = self.server.session.purge_history()
                self.server.flush_autosave()  # the saved journal and records go now
                self._send_json(200, answer)
            except json.JSONDecodeError:
                self._send_json(400, {"error": "invalid JSON"})
            except AuthError as exc:
                self._send_auth_error(exc)
            except DocumentError as exc:
                self._send_json(*error_response(exc))
            return
        if parsed.path == "/api/history/restore":
            # Make one page look as it did after revision rev, as one new revision:
            # 200 {rev, restored, page, applied, touched}; 409 revert_refused (no_records,
            # empty, conflict); 404 unknown rev; 400 + foreign for allow_foreign.
            try:
                payload = self.server.auth.stamp_batch(caller, self._read_json_object())
                self._send_json(200, self.server.session.restore_payload(payload))
            except json.JSONDecodeError:
                self._send_json(400, {"error": "invalid JSON"})
            except AuthError as exc:
                self._send_auth_error(exc)
            except DocumentError as exc:
                self._send_json(*error_response(exc))
            return
        if parsed.path == "/api/measure":
            try:
                layout = measure_request(self._read_json_object())
                self._send_json(200, layout.to_dict())
            except (DocumentError, ValueError) as exc:
                self._send_json(400, {"error": str(exc)})
            return
        if parsed.path == "/api/math/render":
            # Typst math to metrics + an SVG asset (spec 11). A write: the SVGs
            # go into the asset store, so it needs a token like the others.
            try:
                answer = mathrender.render_request(
                    self._read_json_object(), self.server.session.assets
                )
                self._send_json(200, answer)
            except json.JSONDecodeError:
                self._send_json(400, {"error": "invalid JSON"})
            except mathrender.MathUnavailableError as exc:
                self._send_json(501, {"error": str(exc), "code": "UNAVAILABLE"})
            except (DocumentError, ValueError) as exc:
                self._send_json(400, {"error": str(exc)})
            return
        if parsed.path != "/api/op":
            self._send_json(404, {"error": f"unknown path {parsed.path}"})
            return
        try:
            payload = self._read_json_object()
            if caller.actor is not None:
                # An agent's op is a batch of one under its actor: the author
                # is stamped and allow_foreign applies (ADR 0016 §9).
                result = self.server.session.apply_batch([payload], author=caller.actor)
                self._send_json(200, {"type": "batch", **result})
                return
            self.server.auth.check_ops(
                caller, [payload], self.server.session.document.may_restore
            )
            message = self.server.session.apply_dict(payload)
            self._send_json(200, message)
        except AuthError as exc:
            self._send_auth_error(exc)
        except DocumentError as exc:
            self._send_json(*error_response(exc))

    def _send_agent_read(self, path: str, query: dict[str, list[str]]) -> None:
        """``GET /api/changes``, ``/api/wait`` and ``/api/claims`` (spec 0.7)."""
        session = self.server.session
        try:
            if path == "/api/changes":
                since = _int(query, "since")
                body = session.document.changes_since(since).to_dict()
                body["session_id"] = session.session_id
            elif path == "/api/wait":
                rev = _int(query, "rev")
                timeout = _float(query, "timeout", 30.0)
                if not timeout >= 0:
                    raise DocumentError("timeout must be a non-negative number")
                body = session.wait_for_change(rev, min(timeout, WAIT_MAX_S))
            elif path == "/api/presence":
                body = {"cursors": session.presence_cursors(_first(query, "page"))}
            else:
                body = {"claims": session.claims(_first(query, "page"))}
        except DocumentError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(200, body)

    def _post_presence(self, caller: Caller) -> None:
        """``POST /api/presence`` ``{x, y, page_id?, label?, ttl?}`` shows an attached actor's
        cursor; ``{clear: true}`` ends it. 200 ``{shown, throttled, expires_in}`` or
        ``{cleared}``; 403 for a caller that is not an attached actor."""
        try:
            payload = self._read_json_object()
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._send_json(400, {"error": "invalid JSON"})
            return
        except DocumentError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        if caller.actor is None:
            self._send_auth_error(
                AuthError(403, "a cursor is an attached agent's: POST /api/agents/attach first")
            )
            return
        session = self.server.session
        try:
            if payload.get("clear") is True:
                body = session.clear_presence(caller.actor)
            else:
                unknown = sorted(set(payload) - {"x", "y", "page_id", "label", "ttl", "clear"})
                if unknown:
                    raise PresenceError(f"unknown presence field(s): {', '.join(unknown)}")
                page_id: object = payload.get("page_id")
                if page_id is not None and not isinstance(page_id, str):
                    raise PresenceError("page_id must be a string")
                body = session.set_presence(
                    caller.actor,
                    page_id=page_id,
                    x=payload.get("x"),
                    y=payload.get("y"),
                    label=payload.get("label"),
                    ttl=payload.get("ttl"),
                )
        except DocumentError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(200, body)

    def _post_claim(self, path: str, caller: Caller) -> None:
        """``POST /api/claims`` ``{page_id?, region, ttl?, note?}`` and ``/api/claims/release``
        ``{claim_id}``: an attached actor's own claims only."""
        try:
            payload = self._read_json_object()
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._send_json(400, {"error": "invalid JSON"})
            return
        except DocumentError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        if caller.actor is None:
            self._send_auth_error(
                AuthError(403, "a claim is an attached agent's: POST /api/agents/attach first")
            )
            return
        session = self.server.session
        try:
            if path == "/api/claims":
                page_id: object = payload.get("page_id")
                if page_id is not None and not isinstance(page_id, str):
                    raise ClaimError("page_id must be a string")
                body = session.claim(
                    caller.actor,
                    page_id=page_id,
                    region=payload.get("region"),
                    ttl=payload.get("ttl"),
                    note=payload.get("note", ""),
                )
            else:
                body = session.release_claim(payload.get("claim_id"), caller.actor)
        except ClaimError as exc:
            status = 403 if exc.forbidden else 400
            code = "forbidden" if exc.forbidden else str(exc)
            self._send_json(status, {"error": code, "message": str(exc)})
            return
        except DocumentError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self._send_json(200, body)

    def _read_body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise DocumentError("invalid Content-Length") from exc
        return self.rfile.read(length) if length > 0 else b""

    @staticmethod
    def _parse_json(raw: bytes) -> object:
        """The body as JSON; anything else (bad UTF-8, not JSON, NaN) is a 400 on every route."""
        try:
            return loads_strict(raw.decode("utf-8") or "null")
        except (UnicodeDecodeError, ValueError) as exc:
            raise DocumentError("invalid JSON") from exc

    def _read_json_object_optional(self) -> dict[str, Any]:
        raw = self._read_body()
        if not raw.strip():
            return {}
        parsed = self._parse_json(raw)
        if parsed is None:
            return {}
        if not isinstance(parsed, dict):
            raise DocumentError("JSON body must be an object")
        return {str(k): v for k, v in cast("dict[object, Any]", parsed).items()}

    def _read_json_object(self) -> dict[str, Any]:
        parsed = self._parse_json(self._read_body())
        if not isinstance(parsed, dict):
            raise DocumentError("JSON body must be an object")
        return {str(k): v for k, v in cast("dict[object, Any]", parsed).items()}

    _STATIC_MIME = {
        ".ico": "image/x-icon",
        ".png": "image/png",
        ".svg": "image/svg+xml",
        ".css": "text/css",
        ".ttf": "font/ttf",
        ".woff2": "font/woff2",
        ".js": "text/javascript; charset=utf-8",
        ".mjs": "text/javascript; charset=utf-8",
        ".html": "text/html; charset=utf-8",
    }
    # Client code should always be fresh during development; assets may cache.
    _STATIC_NO_STORE = {".js", ".mjs", ".css", ".html"}

    def _try_static_file(self, path: str) -> bool:
        """Serve any whitelisted file under static/ (client modules, brand, fonts)."""
        if path == "/favicon.ico":
            rel = "favicon.ico"
        elif path == "/apple-touch-icon.png":
            rel = "apple-touch-icon.png"
        elif path.startswith("/brand/"):
            rel = path[len("/brand/") :]
        else:
            rel = path.lstrip("/")
        if not rel or ".." in Path(rel).parts:
            return False
        suffix = Path(rel).suffix.lower()
        mime = self._STATIC_MIME.get(suffix)
        if mime is None:
            return False
        candidate = (STATIC_DIR / rel).resolve()
        try:
            candidate.relative_to(STATIC_DIR.resolve())
        except ValueError:
            return False
        if not candidate.is_file():
            return False
        self._send_file(candidate, mime, no_store=suffix in self._STATIC_NO_STORE, cors=True)
        return True

    def _send_file(
        self,
        path: Path,
        content_type: str,
        *,
        no_store: bool = False,
        cors: bool = False,
        csp: str | None = None,
    ) -> None:
        if not path.is_file():
            self._send_json(404, {"error": f"missing {path.name}"})
            return
        data = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if cors:
            # Static client files hold no board data; GET only, so a check page
            # on another origin can import textwrap.js and its fonts
            # (tests/fixtures/wrap_harness.html). The API sends no CORS header.
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET")
        if no_store:
            self.send_header("Cache-Control", "no-store, max-age=0")
            self.send_header("Pragma", "no-cache")
        if csp:
            self.send_header("Content-Security-Policy", csp)
        self.end_headers()
        self.wfile.write(data)
        self.wfile.flush()

    def _send_render(self, fmt: str, query: dict[str, list[str]]) -> None:
        """``GET /api/export/{svg,png,pdf}``: ``fit``, ``region``, ``scale``, ``page``, ``margin``.

        ``svg`` also takes ``embed_fonts=1``, and ``pdf`` takes ``pages=all``: every
        page of the board, a PDF page each, in order (``page`` is then not read).
        Defaults keep the old SVG export: the page rectangle at scale 1.
        """
        session = self.server.session
        try:
            every = (_first(query, "pages") or "").lower()
            if every not in ("", "all") or (every == "all" and fmt != "pdf"):
                raise DocumentError("pages=all is the only pages value, and only for pdf")
            # A copy under the lock, the drawing after it: writers do not wait for the render.
            if every == "all":
                revision, everything = session.document.pages_snapshot()
                page = everything[0]
            else:
                revision, page = session.document.page_snapshot(_first(query, "page"))
                everything = (page,)
            fit: export.Fit = _first(query, "fit") or "page"
            region = _first(query, "region")
            if region is not None:
                fit = export.parse_region(region)
            kwargs: dict[str, Any] = {"fit": fit, "scale": _float(query, "scale", 1.0)}
            if "margin" in query:
                kwargs["margin"] = _float(query, "margin", export.CONTENT_MARGIN)
            view = export.resolve_view(
                page, fit, margin=kwargs.get("margin", export.CONTENT_MARGIN)
            )
            if fmt == "svg":
                embed = (_first(query, "embed_fonts") or "").lower() in ("1", "true", "yes")
                body = export.page_to_svg(
                    page, assets=session.assets, embed_fonts=embed, **kwargs
                ).encode("utf-8")
                content_type = "image/svg+xml; charset=utf-8"
            elif fmt == "png":
                body = export.page_to_png(page, assets=session.assets, **kwargs)
                content_type = "image/png"
            else:
                body = export.pages_to_pdf(everything, assets=session.assets, **kwargs)
                content_type = "application/pdf"
        except RenderUnavailableError as exc:
            self._send_json(501, {"error": str(exc)})
            return
        except DocumentError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        name = f"apesketch-{revision}.{fmt}"
        self.send_header("Content-Disposition", f'attachment; filename="{name}"')
        # The page rectangle the picture shows, so a reader maps pixels to the page.
        self.send_header(
            "X-ApeSketch-View",
            ",".join(repr(v) for v in (view.min_x, view.min_y, view.width, view.height)),
        )
        self.send_header("X-ApeSketch-Revision", str(revision))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        raw = safe_dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)
        self.wfile.flush()
        self.close_connection = True


class LanListener(ThreadingHTTPServer):
    """A second HTTP listener on the LAN address while pairing is on.

    It serves the same host: each request is handed to the handler with the
    primary server as ``self.server``.
    """

    allow_reuse_address = False
    daemon_threads = True
    block_on_close = False

    def __init__(self, address: tuple[str, int], primary: SessionHttpServer) -> None:
        self.primary = primary
        super().__init__(address, SessionHttpHandler)

    def finish_request(self, request: Any, client_address: Any) -> None:
        SessionHttpHandler(request, client_address, self.primary)


def _bind_lan(host: str, port: int, primary: SessionHttpServer) -> LanListener:
    last: OSError | None = None
    for candidate in dict.fromkeys((port, 0)):
        try:
            listener = LanListener((host, candidate), primary)
        except OSError as exc:
            last = exc
            continue
        threading.Thread(
            target=listener.serve_forever,
            kwargs={"poll_interval": 0.1},
            name="apesketch-lan-http",
            daemon=True,
        ).start()
        return listener
    raise OSError(f"no HTTP port on {host}") from last


def bind_http(
    host: str,
    preferred_port: int,
    session: SketchSession,
    *,
    advertise_host: str,
    ws_port: int,
    store: SessionStore,
    instance: InstancePaths,
    http_only: bool,
    file_path: Path | None = None,
) -> SessionHttpServer:
    last_error: OSError | None = None
    for port in iter_http_ports(preferred_port):
        try:
            return SessionHttpServer(
                (host, port),
                session,
                advertise_host=advertise_host,
                ws_port=ws_port,
                store=store,
                instance=instance,
                http_only=http_only,
                file_path=file_path,
            )
        except OSError as exc:
            last_error = exc
            continue
    raise OSError(
        f"no free HTTP port starting at {preferred_port} — another instance "
        "holds the preferred pair; tried the next ports"
    ) from last_error


def main(argv: list[str] | None = None) -> None:
    """Console-script entry point; the implementation lives in host.cli."""
    from apeSketch.host.cli import main as cli_main

    cli_main(argv)


if __name__ == "__main__":
    main()
