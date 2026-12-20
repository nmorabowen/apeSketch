"""WebSocket bridge: LAN clients speak Ops to the SketchSession (ADR 0004).

Only the protocol lives here — session authority stays in
:class:`apeSketch.session.SketchSession`. A connection is admitted with the
room code and room token, the agent token, or an attached actor and its
token (``?actor=&token=``); see :mod:`apeSketch.host.auth` (ADR 0016 §6).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from typing import Any, cast
from urllib.parse import parse_qs, urlparse

from apeSketch.errors import DocumentError
from apeSketch.host.auth import AuthError, Caller, HostAuth, is_local_request
from apeSketch.host.instance import iter_ws_ports
from apeSketch.limits import safe_dumps
from apeSketch.ops._base import is_agent
from apeSketch.session import SketchSession, error_response, internal_response
from apeSketch.substrate import loads_strict

log = logging.getLogger("apeSketch")

CLOSE_UNAUTHORIZED = 4401
CLOSE_LAN_CLOSED = 4403


class WsControl:
    """Open and close the WebSocket's LAN listener from another thread (pairing).

    ``serve_ws`` binds it to its event loop. ``open_lan`` adds a listener on
    one address beside the loopback one, on the same port when it is free;
    ``close_lan`` closes it and the connections it accepted.
    ``drop_lan_clients`` closes every connection from a LAN peer (pairing
    turned off while the host listens on ``0.0.0.0``).
    """

    def __init__(self) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self.port = 0
        self._handler: Callable[[Any], Any] | None = None
        self._lan: Any = None
        self._lan_port = 0
        self._clients: dict[Any, bool] = {}

    @property
    def bound(self) -> bool:
        return self.loop is not None and self._handler is not None

    def bind(
        self, loop: asyncio.AbstractEventLoop, handler: Callable[[Any], Any], port: int
    ) -> None:
        self.loop, self._handler, self.port = loop, handler, port

    def _run(self, coro: Any, timeout: float = 10.0) -> Any:
        if self.loop is None:
            raise OSError("the WebSocket server is not running")
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def open_lan(self, host: str, port: int) -> int:
        """Listen on ``host`` too; return the port (``port`` if free, else an ephemeral one)."""
        return int(self._run(self._open(host, port)))

    def close_lan(self) -> None:
        if self.loop is not None and self._lan is not None:
            self._run(self._close())

    def drop_lan_clients(self) -> None:
        if self.loop is not None:
            self._run(self._drop())

    async def _open(self, host: str, port: int) -> int:
        from websockets.asyncio.server import serve

        if self._lan is not None:
            return self._lan_port
        assert self._handler is not None
        last: OSError | None = None
        for candidate in dict.fromkeys((port, 0)):
            try:
                server = await serve(self._handler, host, candidate)
            except OSError as exc:
                last = exc
                continue
            sockets = list(getattr(server, "sockets", None) or [])
            self._lan = server
            self._lan_port = int(sockets[0].getsockname()[1]) if sockets else candidate
            return self._lan_port
        raise OSError(f"no WebSocket port on {host}") from last

    async def _close(self) -> None:
        server, self._lan = self._lan, None
        if server is not None:
            server.close()
            await server.wait_closed()

    async def _drop(self) -> None:
        for websocket, local in list(self._clients.items()):
            if not local:
                await websocket.close(code=CLOSE_LAN_CLOSED, reason="pairing is off")

    def track(self, websocket: Any, local: bool) -> None:
        self._clients[websocket] = local

    def forget(self, websocket: Any) -> None:
        self._clients.pop(websocket, None)


def _peer(websocket: Any) -> tuple[str, str | None]:
    remote: object = getattr(websocket, "remote_address", None)
    peer = ""
    if isinstance(remote, (tuple, list)) and remote:
        peer = str(cast("tuple[object, ...]", remote)[0])
    request = getattr(websocket, "request", None)
    headers: object = getattr(request, "headers", None)
    host: object = None
    if isinstance(headers, Mapping):
        host = cast("Mapping[str, object]", headers).get("Host")
    return peer, host if isinstance(host, str) else None


async def handle_client(
    websocket: Any,
    session: SketchSession,
    auth: HostAuth | None = None,
    control: WsControl | None = None,
) -> None:
    request = getattr(websocket, "request", None)
    path = getattr(request, "path", "") if request is not None else ""
    query = parse_qs(urlparse(path).query)
    room = (query.get("room") or [""])[0]
    token = (query.get("token") or [""])[0]
    actor = (query.get("actor") or [""])[0]
    if auth is None:
        # No host credentials given (an embedder): the room code and token only.
        auth = HostAuth(session, lan_open=True)
    peer, host_header = _peer(websocket)
    local = is_local_request(peer, host_header)
    if not local and not auth.lan_open:
        await websocket.close(code=CLOSE_LAN_CLOSED, reason="pairing is off")
        return
    try:
        caller = auth.ws_caller(room, token, actor or None)
    except AuthError:
        await websocket.close(code=CLOSE_UNAUTHORIZED, reason="unauthorized")
        return
    if control is not None:
        control.track(websocket, local)
    # The name a person's board gave in its hello: the revision author of its
    # ops that carry none of their own (an edit, a page op, an undo batch).
    credit = {"name": ""}

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    def on_message(message: dict[str, Any]) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, message)

    def refusal(exc: DocumentError | AuthError) -> dict[str, Any]:
        # ``message`` is what older clients read; the rest is the HTTP body.
        if isinstance(exc, AuthError):
            return {"type": "error", "status": exc.status, **exc.body()}
        status, body = error_response(exc)
        return {"type": "error", "message": str(exc), "status": status, **body}

    # Subscribing and taking the snapshot are one step, so this client gets
    # every revision after the snapshot once (ADR 0016 §9).
    from websockets.exceptions import ConnectionClosed

    snapshot = session.attach(on_message)
    try:
        await websocket.send(safe_dumps(snapshot))
        cursors = session.presence_message()
        if cursors["cursors"]:
            await websocket.send(safe_dumps(cursors))  # agents already at work (spec item 15)

        async def sender() -> None:
            while True:
                message = await queue.get()
                await websocket.send(safe_dumps(message))

        async def handle_message(raw: str | bytes) -> None:
            try:
                # NaN / Infinity are refused here, as on HTTP (substrate.loads_strict).
                parsed_msg: object = loads_strict(raw)
            except ValueError:
                await websocket.send(safe_dumps({"type": "error", "message": "invalid json"}))
                return
            if not isinstance(parsed_msg, dict):
                await websocket.send(
                    safe_dumps({"type": "error", "message": "object required"})
                )
                return
            msg_type = parsed_msg.get("type")
            if msg_type == "hello":
                # A person names themself; an agent: author needs its actor.
                hello = cast("dict[str, object]", parsed_msg)
                try:
                    auth.check_author(caller, hello.get("author"))
                except AuthError as exc:
                    await websocket.send(safe_dumps(refusal(exc)))
                    return
                credit["name"] = _hello_name(hello.get("author"))
                return
            if msg_type == "op":
                op_payload = parsed_msg.get("op")
                if not isinstance(op_payload, dict):
                    await websocket.send(
                        safe_dumps({"type": "error", "message": "op payload required"})
                    )
                    return
                try:
                    _apply_one(
                        session, auth, caller, {str(k): v for k, v in op_payload.items()},
                        exclude=on_message, credit=credit["name"],
                    )
                except AuthError as exc:
                    await websocket.send(safe_dumps(refusal(exc)))
                except DocumentError as exc:
                    await websocket.send(safe_dumps({"type": "error", "message": str(exc)}))
                return
            if msg_type == "ops":
                ops_payload = parsed_msg.get("ops")
                if not isinstance(ops_payload, list) or not ops_payload:
                    await websocket.send(
                        safe_dumps({"type": "error", "message": "ops array required"})
                    )
                    return
                batch: list[dict[str, Any]] = []
                for item in ops_payload:
                    if not isinstance(item, dict):
                        message = {"type": "error", "message": "ops entries must be objects"}
                        await websocket.send(safe_dumps(message))
                        batch = []
                        break
                    batch.append({str(k): v for k, v in item.items()})
                if not batch:
                    return
                try:
                    # Atomic: all of the ops or none, one batch broadcast.
                    if caller.actor is not None:
                        session.apply_batch(batch, author=caller.actor, exclude=on_message)
                    else:
                        auth.check_ops(caller, batch, session.document.may_restore)
                        session.apply_many_dicts(
                            batch, exclude=on_message, credit=credit["name"]
                        )
                except (AuthError, DocumentError) as exc:
                    await websocket.send(safe_dumps(refusal(exc)))
                return
            if msg_type == "batch":
                # The POST /api/ops body. The sender gets the batch
                # broadcast like everyone else, then its result.
                fields = cast("dict[object, Any]", parsed_msg)
                body: dict[str, Any] = {
                    str(k): v for k, v in fields.items() if k != "type"
                }
                key: object = body.get("idempotency_key")
                reply: dict[str, Any]
                try:
                    result = session.apply_batch_payload(
                        auth.stamp_batch(caller, body, session.document.may_restore)
                    )
                    reply = {"type": "batch_result", "idempotency_key": key, **result}
                except (AuthError, DocumentError) as exc:
                    reply = {**refusal(exc), "idempotency_key": key}
                # Through the queue, so it follows the broadcast it caused.
                loop.call_soon(queue.put_nowait, reply)
                return
            if "op" in parsed_msg:
                try:
                    _apply_one(
                        session, auth, caller, {str(k): v for k, v in parsed_msg.items()},
                        exclude=on_message, credit=credit["name"],
                    )
                except AuthError as exc:
                    await websocket.send(safe_dumps(refusal(exc)))
                except DocumentError as exc:
                    await websocket.send(safe_dumps({"type": "error", "message": str(exc)}))
                return
            await websocket.send(safe_dumps({"type": "error", "message": "unknown message"}))

        async def receiver() -> None:
            async for raw in websocket:
                try:
                    await handle_message(raw)
                except Exception as exc:
                    if isinstance(exc, ConnectionClosed):
                        raise
                    # One bad message never ends the connection: log it here, tell
                    # this client (no traceback, no host path), keep reading.
                    log.exception("websocket message failed")
                    status, body = internal_response()
                    await websocket.send(safe_dumps({"type": "error", "status": status, **body}))

        # Either side ending ends the connection: a client that left must not
        # keep its listener (and a growing queue) subscribed to the session.
        tasks = [asyncio.ensure_future(sender()), asyncio.ensure_future(receiver())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            outcomes = await asyncio.gather(*tasks, return_exceptions=True)
        for outcome in outcomes:
            if isinstance(outcome, Exception) and not isinstance(outcome, ConnectionClosed):
                raise outcome
    finally:
        session.unsubscribe(on_message)
        if control is not None:
            control.forget(websocket)


def _apply_one(
    session: SketchSession,
    auth: HostAuth,
    caller: Caller,
    op: dict[str, Any],
    *,
    exclude: Callable[[dict[str, Any]], None] | None = None,
    credit: str = "",
) -> dict[str, Any]:
    """One op from a client. An attached agent's op is a batch of one under its actor,
    so the author is stamped and ``allow_foreign`` applies (ADR 0016 §9)."""
    if caller.actor is not None:
        return session.apply_batch([op], author=caller.actor, exclude=exclude)
    auth.check_ops(caller, [op], session.document.may_restore)
    return session.apply_dict(op, exclude=exclude, credit=credit)


HELLO_NAME_MAX = 64
"""Longest board name kept from a hello, in characters."""


def _hello_name(author: object) -> str:
    """The name a person's board gave in its hello, or "" (not a string, an agent's).

    One line of printable characters, at most :data:`HELLO_NAME_MAX`. An
    ``agent:`` name is never a person's: ``check_author`` refused any other
    agent's, and an attached agent's own ops are already its batches.
    """
    if not isinstance(author, str) or is_agent(author):
        return ""
    name = "".join(ch for ch in author if ch.isprintable()).strip()
    return name[:HELLO_NAME_MAX]


async def serve_ws(
    session: SketchSession,
    host: str,
    port: int,
    *,
    on_bound: Callable[[int], None] | None = None,
    auth: HostAuth | None = None,
    control: WsControl | None = None,
) -> None:
    try:
        from websockets.asyncio.server import serve
    except ImportError as exc:
        raise SystemExit("WebSocket host requires: pip install apeSketch") from exc

    async def handler(websocket: Any) -> None:
        await handle_client(websocket, session, auth, control)

    last_error: OSError | None = None
    for candidate in iter_ws_ports(port):
        try:
            async with serve(handler, host, candidate) as server:
                sockets = getattr(server, "sockets", None) or []
                bound = int(sockets[0].getsockname()[1]) if sockets else int(candidate)
                if control is not None:
                    control.bind(asyncio.get_running_loop(), handler, bound)
                if on_bound is not None:
                    on_bound(bound)
                await asyncio.Future()
                return
        except OSError as exc:
            last_error = exc
            continue
    raise OSError(f"no free WebSocket port starting at {port}") from last_error
