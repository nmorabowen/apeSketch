"""Attach mode (ADR 0016 §5, §9): the tools drive the live host of an instance root.

``AttachBackend(root)``:

- reads ``<root>/host.json`` (``instance.read_stamp``) for the port, the pid
  and the ``agent_token``; checks ``GET /api/host`` names that root and pid;
- ``POST /api/agents/attach`` once per connection, with the agent token and
  ``{client}``: the host assigns the actor ``agent:<client>#<n>``, its id tag
  and its token. Every write then sends ``X-ApeSketch-Actor`` and
  ``Authorization: Bearer <actor token>``, and the host stamps the actor as
  the author;
- **checks ``GET /api/host`` root and pid before every call.** A host that is
  gone, or answers with another pid (it was restarted: the actor and its
  token died with it), is ``DETACHED`` and the call is not sent. Nothing ever
  falls back to local mode. Attaching again is the caller's choice: the
  ``reattach`` tool (a new actor; re-read before writing), or a restart of the
  MCP server.

Only ``127.0.0.1`` is spoken to, with no proxy and no redirect followed.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Final, cast

from apeSketch.agent.bodies import (
    DEFAULT_CLIENT,
    Detached,
    PageView,
    ToolError,
    revert_refusal,
)
from apeSketch.agent.local import read_board
from apeSketch.host.instance import InstancePaths, read_stamp, resolve_instance, same_root
from apeSketch.types import Page

HOST: Final = "127.0.0.1"
ACTOR_HEADER: Final = "X-ApeSketch-Actor"
TIMEOUT: Final = 30.0

Fetch = Callable[
    [str, str, Mapping[str, str], bytes | None, float], tuple[int, dict[str, str], bytes]
]
"""``fetch(method, path, headers, body, timeout) -> (status, headers, body)``; ``OSError``
when nothing answers."""

_SURPRISES: Final = (OSError, http.client.HTTPException, ValueError)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: object,
        code: int,
        msg: str,
        headers: object,
        newurl: str,
    ) -> None:
        del req, fp, code, msg, headers, newurl


def urllib_fetch(port: int) -> Fetch:
    """A ``Fetch`` to ``127.0.0.1:<port>`` over urllib: no proxy, no redirect."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    base = f"http://{HOST}:{port}"

    def fetch(
        method: str, path: str, headers: Mapping[str, str], body: bytes | None, timeout: float
    ) -> tuple[int, dict[str, str], bytes]:
        request = urllib.request.Request(
            base + path, data=body, headers=dict(headers), method=method
        )
        try:
            with opener.open(request, timeout=timeout) as response:
                return int(response.status), dict(response.headers.items()), response.read()
        except urllib.error.HTTPError as exc:
            with exc:
                return int(exc.code), dict(exc.headers.items()), exc.read()

    return fetch


def _json(body: bytes) -> dict[str, Any] | None:
    try:
        parsed: object = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    return {str(k): v for k, v in cast("dict[object, Any]", parsed).items()}


def http_error(status: int, body: dict[str, Any] | None, what: str) -> ToolError:
    """A host's refusal as a tool error (the codes of ``bodies``)."""
    data = body or {}
    message = str(data.get("message") or data.get("error") or f"HTTP {status}")
    if status == 409 and data.get("error") == "stale":
        return ToolError(
            "STALE",
            message,
            revision=data.get("revision"),
            changed=data.get("changed", []),
            pages=data.get("pages", []),
        )
    if data.get("error") == "revert_refused":
        return revert_refusal(data, message)
    if status in (401, 403):
        return ToolError("REFUSED", f"{what}: the host refused ({status}): {message}")
    if status == 501:
        extra: dict[str, Any] = {"index": data["index"]} if "index" in data else {}
        return ToolError("UNAVAILABLE", f"{what}: {message}", **extra)
    detail: dict[str, Any] = {}
    if "index" in data:
        detail["index"] = data["index"]
    if data.get("foreign"):
        return ToolError("REFUSED", f"{what}: {message}", foreign=data["foreign"], **detail)
    if status >= 500:
        return ToolError("UNAVAILABLE", f"{what}: the host failed ({status}): {message}")
    return ToolError("INVALID_ARGUMENT", f"{what}: {message}", **detail)


class AttachBackend:
    """The tools on the live host of ``root``."""

    mode = "attach"

    def __init__(
        self,
        root: str | Path,
        *,
        client: str = DEFAULT_CLIENT,
        fetch: Callable[[int], Fetch] = urllib_fetch,
    ) -> None:
        self.paths: InstancePaths = resolve_instance(root=root)
        self.client = client
        self._make_fetch = fetch
        self.pid = 0
        self.port = 0
        self.actor = ""
        self.tag = ""
        self._token = ""
        self._fetch: Fetch | None = None
        self.attach()

    # ---- attach and identity

    def _where(self) -> str:
        return f"{HOST}:{self.port} (root {self.paths.root})"

    def attach(self) -> dict[str, Any]:
        """Find the host of the root, check it, and get an actor; ``Detached`` naming why not."""
        stamp = read_stamp(self.paths.stamp)
        if stamp is None:
            raise Detached(f"no host stamp at {self.paths.stamp}: no host runs on this root")
        if not stamp.agent_token:
            raise Detached(f"{self.paths.stamp} carries no agent_token (an older host)")
        self.port = stamp.http_port
        self._fetch = self._make_fetch(stamp.http_port)
        info = self._identity()
        if info.get("pid") != stamp.pid:
            raise Detached(
                f"the host on {self._where()} is pid {info.get('pid')}, but host.json names "
                f"{stamp.pid}: the stamp is stale"
            )
        status, _, raw = self._send(
            "POST",
            "/api/agents/attach",
            {"Authorization": f"Bearer {stamp.agent_token}"},
            {"client": self.client},
        )
        answer = _json(raw)
        if status != 200 or answer is None:
            raise Detached(f"POST /api/agents/attach on {self._where()} answered {status}")
        actor, tag, token = answer.get("actor"), answer.get("tag"), answer.get("token")
        if not (isinstance(actor, str) and isinstance(tag, str) and isinstance(token, str)):
            raise Detached(f"{self._where()} answered attach without actor, tag and token")
        self.pid = stamp.pid
        self.actor, self.tag, self._token = actor, tag, token
        return {"actor": actor, "tag": tag, "pid": self.pid, "port": self.port}

    def _identity(self) -> dict[str, Any]:
        status, _, raw = self._send("GET", "/api/host", {}, None, timeout=5.0)
        info = _json(raw)
        if status != 200 or info is None:
            raise Detached(f"{self._where()} answered GET /api/host with {status}")
        remote: object = info.get("root")
        if not isinstance(remote, str) or not same_root(Path(remote), self.paths.root):
            raise Detached(f"the host on {self._where()} serves another root ({remote!r})")
        return info

    def _check(self) -> None:
        """Before every call: the same host (root and pid) as at attach."""
        info = self._identity()
        if info.get("pid") != self.pid:
            raise Detached(
                f"the host of {self.paths.root} is now pid {info.get('pid')}, not {self.pid}: "
                "it was restarted and your actor is gone. Call reattach (a new actor), then "
                "read the page again"
            )

    # ---- HTTP

    def _send(
        self,
        method: str,
        path: str,
        headers: Mapping[str, str],
        body: object | None,
        *,
        timeout: float = TIMEOUT,
    ) -> tuple[int, dict[str, str], bytes]:
        if self._fetch is None:
            raise Detached("not attached")
        data = None if body is None else json.dumps(body).encode("utf-8")
        sent = {"Content-Type": "application/json", **headers}
        try:
            status, got, raw = self._fetch(method, path, sent, data, timeout)
        except _SURPRISES as exc:
            raise Detached(
                f"no host answers on {self._where()} ({type(exc).__name__}: {exc})"
            ) from None
        if 300 <= status < 400:
            raise Detached(f"{self._where()} answered {path} with a redirect ({status})")
        return status, got, raw

    def _credentials(self) -> dict[str, str]:
        return {ACTOR_HEADER: self.actor, "Authorization": f"Bearer {self._token}"}

    def _call(
        self, method: str, path: str, body: object | None = None, *, timeout: float = TIMEOUT
    ) -> tuple[dict[str, str], bytes]:
        """Check the host, send one request as the actor, refuse a non-200 by its code."""
        self._check()
        status, headers, raw = self._send(
            method, path, self._credentials(), body, timeout=timeout
        )
        if status != 200:
            raise http_error(status, _json(raw), f"{method} {path.split('?')[0]}")
        return headers, raw

    def _call_json(
        self, method: str, path: str, body: object | None = None, *, timeout: float = TIMEOUT
    ) -> dict[str, Any]:
        _, raw = self._call(method, path, body, timeout=timeout)
        answer = _json(raw)
        if answer is None:
            raise ToolError("INTERNAL", f"{method} {path} answered with no JSON object")
        return answer

    # ---- Backend

    def describe(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "actor": self.actor,
            "tag": self.tag,
            "root": str(self.paths.root),
            "host": {"pid": self.pid, "port": self.port},
        }

    def sessions(self) -> dict[str, Any]:
        data = self._call_json("GET", "/api/sessions")
        active = {
            "id": data.get("active_id"),
            "title": data.get("title"),
            "file": data.get("file"),
            "revision": data.get("revision"),
        }
        return {"active": active, "sessions": data.get("sessions", [])}

    def _switch(self, switch_board: bool, what: str) -> None:
        if not switch_board:
            raise ToolError(
                "REFUSED",
                f"{what} replaces the board the person sees on the host; do it only when "
                "asked, with switch_board=true",
            )

    def open_session(
        self, session_id: str | None, path: str | None, *, switch_board: bool
    ) -> dict[str, Any]:
        self._switch(switch_board, "session_open")
        if session_id is not None:
            data = self._call_json("POST", "/api/sessions/load", {"id": session_id})
        else:
            assert path is not None
            target = Path(path).expanduser().resolve()
            document = read_board(target)  # the same checks as local mode, here
            data = self._call_json(
                "POST",
                "/api/sessions/open",
                {"document": document.to_dict(), "filename": target.name},
            )
        return {"active": data.get("session"), "revision": data.get("revision")}

    def new_session(
        self, title: str | None, path: str | None, *, switch_board: bool
    ) -> dict[str, Any]:
        if path is not None:
            raise ToolError(
                "INVALID_ARGUMENT", "attach mode: session_new makes a library session (title)"
            )
        self._switch(switch_board, "session_new")
        body = {"title": title} if title is not None else {}
        data = self._call_json("POST", "/api/sessions/new", body)
        return {"active": data.get("session"), "revision": data.get("revision")}

    def save_session(self, title: str | None) -> dict[str, Any]:
        body = {"title": title} if title is not None else {}
        data = self._call_json("POST", "/api/sessions/save", body)
        return {
            "active": {"id": data.get("active_id"), "title": data.get("title")},
            "file": data.get("file"),
            "revision": data.get("revision"),
        }

    def rename_session(self, session_id: str | None, title: str) -> dict[str, Any]:
        sid = session_id
        if sid is None:
            sid = self.sessions()["active"].get("id")
            if not isinstance(sid, str):
                raise ToolError(
                    "INVALID_ARGUMENT", "the host's board is not a library session: give id"
                )
        data = self._call_json("POST", "/api/sessions/rename", {"id": sid, "title": title})
        return {"session": data.get("session")}

    def read_page(self, page_id: str | None) -> PageView:
        snap = self._call_json("GET", "/api/snapshot")
        document = cast("dict[str, Any]", snap.get("document") or {})
        pages = cast("dict[str, Any]", document.get("pages") or {})
        pid = page_id or str(document.get("active_page_id") or "p0")
        raw = pages.get(pid)
        if not isinstance(raw, dict):
            raise ToolError("INVALID_ARGUMENT", f"unknown page {pid!r}")
        try:
            page = Page.from_dict(cast("dict[str, object]", raw))
        except ValueError as exc:
            raise ToolError("INTERNAL", f"the host's page {pid!r} does not read: {exc}") from None
        layout_all = cast("dict[str, Any]", snap.get("layout") or {})
        claims: list[dict[str, Any]] = []
        for claim in cast("list[object]", snap.get("claims") or []):
            if isinstance(claim, dict):
                item = cast("dict[str, Any]", claim)
                if item.get("page_id") == pid:
                    claims.append(item)
        return PageView(
            revision=int(snap.get("rev", 0)),
            page=page,
            layout=cast("dict[str, dict[str, Any]]", layout_all.get(pid) or {}),
            claims=claims,
            session=cast("dict[str, Any]", snap.get("session") or {}),
            pages=_page_index(document, pages),
            default_page=str(document.get("active_page_id") or ""),
        )

    def render_png(
        self, page_id: str, region: tuple[float, float, float, float], scale: float
    ) -> tuple[bytes, int]:
        query = urllib.parse.urlencode(
            {
                "page": page_id,
                "region": ",".join(repr(v) for v in region),
                "scale": repr(scale),
            }
        )
        headers, raw = self._call("GET", f"/api/export/png?{query}", timeout=120.0)
        revision = 0
        for key, value in headers.items():
            if key.lower() == "x-apesketch-revision" and value.isdigit():
                revision = int(value)
        return raw, revision

    def apply(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._call_json("POST", "/api/ops", body)

    def revert(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._call_json("POST", "/api/revert", body)

    def history(
        self, page_id: str | None, limit: int | None, before: int | None
    ) -> dict[str, Any]:
        query = {
            key: str(value)
            for key, value in (("page", page_id), ("limit", limit), ("before", before))
            if value is not None
        }
        suffix = f"?{urllib.parse.urlencode(query)}" if query else ""
        return self._call_json("GET", f"/api/history{suffix}")

    def restore(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._call_json("POST", "/api/history/restore", body)

    def changes_since(self, rev: int) -> dict[str, Any]:
        return self._call_json("GET", f"/api/changes?since={rev}")

    def wait_for_change(self, rev: int, timeout: float) -> dict[str, Any]:
        query = urllib.parse.urlencode({"rev": rev, "timeout": repr(timeout)})
        return self._call_json("GET", f"/api/wait?{query}", timeout=timeout + 15.0)

    def measure(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._call_json("POST", "/api/measure", payload)

    def claim(
        self, page_id: str | None, region: dict[str, float], ttl: float | None, note: str
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"region": region, "note": note}
        if page_id is not None:
            body["page_id"] = page_id
        if ttl is not None:
            body["ttl"] = ttl
        return self._call_json("POST", "/api/claims", body)

    def release(self, claim_id: str) -> dict[str, Any]:
        return self._call_json("POST", "/api/claims/release", {"claim_id": claim_id})

    def presence(self, body: dict[str, Any]) -> dict[str, Any]:
        return self._call_json("POST", "/api/presence", body)

    def reattach(self) -> dict[str, Any]:
        previous = self.actor
        found = self.attach()
        return {**found, "previous_actor": previous}


def _page_index(document: dict[str, Any], pages: dict[str, Any]) -> list[dict[str, Any]]:
    """The snapshot's pages in order (``page_order``, else as listed): id, name, objects."""
    raw: object = document.get("page_order")
    named = [pid for pid in cast("list[object]", raw) if isinstance(pid, str)] if isinstance(
        raw, list
    ) else []
    order = list(dict.fromkeys([*(pid for pid in named if pid in pages), *pages]))
    out: list[dict[str, Any]] = []
    for pid in order:
        page: object = pages.get(pid)
        fields = cast("dict[str, Any]", page) if isinstance(page, dict) else {}
        z_order: object = fields.get("z_order")
        name: object = fields.get("name", "")
        out.append(
            {
                "page_id": pid,
                "name": name if isinstance(name, str) else "",
                "objects": len(cast("list[object]", z_order)) if isinstance(z_order, list) else 0,
            }
        )
    return out
