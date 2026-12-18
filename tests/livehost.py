"""A throwaway in-process host for tests: real HTTP and WebSocket servers on ephemeral ports.

It runs this tree's code (no subprocess), under a root the test owns, and
never touches a default instance. Use it as a context manager::

    with LiveHost(tmp_path / "root") as host:
        status, body = host.post("/api/ops", {...})
        with host.ws() as client:
            client.send({"type": "op", "op": {...}})

Writes are authenticated (ADR 0016 §6). By default a request carries the room
token, as the board does; a body whose author is an agent (``"agent:a#1"``)
is sent as that actor, which the helper grants in-process as
``POST /api/agents/attach`` would. ``token=None`` sends no credential.
"""

from __future__ import annotations

import asyncio
import json
import queue
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import ProxyHandler, Request, build_opener

from websockets.exceptions import ConnectionClosed
from websockets.sync.client import ClientConnection, connect

from apeSketch.assets import AssetStore
from apeSketch.document import Document
from apeSketch.host.instance import resolve_instance
from apeSketch.host.server import bind_http
from apeSketch.host.session_store import SessionStore
from apeSketch.host.ws import serve_ws
from apeSketch.ops._base import is_agent
from apeSketch.session import SketchSession

_OPENER = build_opener(ProxyHandler({}))
ROOM = object()
"""``token=ROOM`` (the default): send the room token."""


class WsClient:
    """A WebSocket client of the host: JSON in, JSON out.

    Like a browser, it reads whatever arrives as it arrives (a thread fills
    an inbox), so a test that is busy sending never stalls the host's sender.
    """

    def __init__(self, connection: ClientConnection) -> None:
        self._connection = connection
        self._inbox: queue.Queue[dict[str, Any]] = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()
        self.snapshot: dict[str, Any] = self.recv()
        assert self.snapshot["type"] == "snapshot"

    def _pump(self) -> None:
        try:
            for raw in self._connection:
                self._inbox.put(json.loads(raw))
        except ConnectionClosed:
            pass

    def send(self, message: dict[str, Any]) -> None:
        self._connection.send(json.dumps(message))

    def recv(self, timeout: float = 5.0) -> dict[str, Any]:
        try:
            return self._inbox.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError(f"no WebSocket message within {timeout} s") from None

    def recv_until(self, done: Any, timeout: float = 10.0) -> list[dict[str, Any]]:
        """Every message up to and including the first one ``done(message)`` accepts."""
        seen: list[dict[str, Any]] = []
        while True:
            message = self.recv(timeout=timeout)
            seen.append(message)
            if done(message):
                return seen

    def close(self) -> None:
        self._connection.close()


class LiveHost:
    def __init__(
        self,
        root: Path,
        *,
        document: Document | None = None,
        ws: bool = True,
        bind: str = "127.0.0.1",
    ) -> None:
        self.paths = resolve_instance(root=root)
        self.session = SketchSession(
            document if document is not None else Document(),
            assets=AssetStore(self.paths.assets),
        )
        self._with_ws = ws
        self.ws_port = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ws_task: asyncio.Task[None] | None = None
        self._ws_thread: threading.Thread | None = None
        self.bind = bind
        self.http = bind_http(
            bind,
            0,
            self.session,
            advertise_host="127.0.0.1",
            ws_port=0,
            store=SessionStore(self.paths.sessions),
            instance=self.paths,
            http_only=not ws,
        )
        self.http_port = int(self.http.server_address[1])
        self.auth = self.http.auth

    # ---- lifecycle

    def __enter__(self) -> LiveHost:
        # A short poll so shutdown() returns at once.
        threading.Thread(
            target=self.http.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        ).start()
        if self._with_ws:
            bound = threading.Event()

            def on_bound(port: int) -> None:
                self.ws_port = port
                self.http.ws_port = port
                bound.set()

            def run() -> None:
                loop = asyncio.new_event_loop()
                self._loop = loop
                self._ws_task = loop.create_task(
                    serve_ws(
                        self.session,
                        self.bind,
                        0,
                        on_bound=on_bound,
                        auth=self.http.auth,
                        control=self.http.ws_control,
                    )
                )
                try:
                    loop.run_until_complete(self._ws_task)
                except asyncio.CancelledError:
                    pass
                finally:
                    loop.close()

            self._ws_thread = threading.Thread(target=run, daemon=True)
            self._ws_thread.start()
            assert bound.wait(10), "the WebSocket server did not bind"
        return self

    def __exit__(self, *exc: object) -> None:
        if self._loop is not None and self._ws_task is not None:
            self._loop.call_soon_threadsafe(self._ws_task.cancel)
        if self._ws_thread is not None:
            self._ws_thread.join(10)
        self.http.flush_autosave()
        self.http.shutdown()
        self.http.server_close()

    # ---- HTTP

    def credentials(self, body: object, token: object = ROOM) -> dict[str, str]:
        """The headers a request sends: an agent author's actor, else ``token``."""
        author: object = body.get("author") if isinstance(body, dict) else None
        if token is ROOM and isinstance(author, str) and is_agent(author):
            return {
                "X-ApeSketch-Actor": author,
                "Authorization": f"Bearer {self.auth.grant(author)}",
            }
        if token is ROOM:
            return {"X-ApeSketch-Token": self.session.token}
        if isinstance(token, str):
            return {"Authorization": f"Bearer {token}"}
        return {}

    def raw(
        self,
        method: str,
        path: str,
        body: object | None = None,
        *,
        token: object = ROOM,
        headers: dict[str, str] | None = None,
        address: str = "127.0.0.1",
        port: int | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        """One request; the status, the response headers and the body bytes."""
        data = None if body is None else json.dumps(body).encode("utf-8")
        sent = {"Content-Type": "application/json", **self.credentials(body, token)}
        sent.update(headers or {})
        req = Request(
            f"http://{address}:{port or self.http_port}{path}",
            data=data,
            headers=sent,
            method=method,
        )
        try:
            with _OPENER.open(req, timeout=10) as resp:
                return resp.status, dict(resp.headers.items()), resp.read()
        except HTTPError as exc:
            return exc.code, dict(exc.headers.items()), exc.read()

    def request(
        self,
        method: str,
        path: str,
        body: object | None = None,
        *,
        token: object = ROOM,
        headers: dict[str, str] | None = None,
        address: str = "127.0.0.1",
        port: int | None = None,
    ) -> tuple[int, dict[str, Any]]:
        status, _, raw = self.raw(
            method, path, body, token=token, headers=headers, address=address, port=port
        )
        return status, json.loads(raw.decode("utf-8"))

    def post(self, path: str, body: object, **kwargs: Any) -> tuple[int, dict[str, Any]]:
        return self.request("POST", path, body, **kwargs)

    def get(self, path: str, **kwargs: Any) -> tuple[int, dict[str, Any]]:
        return self.request("GET", path, **kwargs)

    # ---- WebSocket

    def ws_url(
        self, *, actor: str | None = None, address: str = "127.0.0.1", port: int | None = None
    ) -> str:
        """The URL a client joins: the room, or an agent actor (granted in-process)."""
        base = f"ws://{address}:{port or self.ws_port}/ws"
        if actor is not None:
            # Percent-encoded: "#" would start a fragment.
            return f"{base}?actor={quote(actor, safe='')}&token={self.auth.grant(actor)}"
        return f"{base}?room={self.session.room_code}&token={self.session.token}"

    @contextmanager
    def ws(self, *, actor: str | None = None, url: str | None = None) -> Iterator[WsClient]:
        with connect(
            url or self.ws_url(actor=actor), proxy=None, open_timeout=10
        ) as connection:
            yield WsClient(connection)
