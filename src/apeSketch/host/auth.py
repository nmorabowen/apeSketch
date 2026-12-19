"""Who may write to the host, and as whom (ADR 0016, "What changes" §6 and §9).

Three secrets open a write, on HTTP and on the WebSocket alike:

- the **room token** (``SketchSession.token``): the board on this machine
  reads it from ``GET /api/pair`` (loopback only); a paired tablet reads it
  from the QR URL's fragment;
- the **agent token**, made here at host start and written only to the
  instance's ``host.json`` stamp, for local agents;
- a **per-actor token**, returned by ``POST /api/agents/attach`` (which needs
  the agent token) with the actor ``agent:<client>#<n>`` it stands for.

The host stamps a verified actor as the author of what it writes. Anyone
else may name any author except an ``agent:`` one.

Reads stay open to loopback peers. While pairing is on, a LAN peer reads
with a token too, and while it is off a LAN peer gets nothing (``lan_open``).
"""

from __future__ import annotations

import hmac
import ipaddress
import re
import secrets
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, cast

from apeSketch.errors import DocumentError
from apeSketch.ops._base import AGENT_PREFIX, actor_tag, is_agent
from apeSketch.session import SketchSession

TOKEN_HEADER = "X-ApeSketch-Token"
ACTOR_HEADER = "X-ApeSketch-Actor"

LOCAL_HOST_NAMES = frozenset({"127.0.0.1", "localhost", "::1"})
"""``Host`` header names a loopback peer may use and still count as local.

Anything else from a loopback peer (a DNS-rebinding page whose name now
points at 127.0.0.1) is treated as a LAN peer."""

CLIENT_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")
"""What an agent may call itself in ``POST /api/agents/attach``."""

CallerKind = Literal["room", "agent", "actor"]


class AuthError(Exception):
    """A refused request: 401 (no valid credential) or 403 (not allowed)."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status

    def body(self) -> dict[str, Any]:
        code = "unauthorized" if self.status == 401 else "forbidden"
        return {"error": code, "message": str(self)}


def unauthorized(what: str = "a write") -> AuthError:
    return AuthError(
        401,
        f"{what} needs the room token or the agent token "
        f"(Authorization: Bearer <token>, or {TOKEN_HEADER})",
    )


@dataclass(frozen=True, slots=True)
class Caller:
    """Who a request is from. ``actor`` is set only for an attached agent."""

    kind: CallerKind
    actor: str | None = None


class MayRestore(Protocol):
    """``Document.may_restore``: whether an op of ``batch`` only brings back what was erased."""

    def __call__(self, data: Mapping[str, Any], batch: Sequence[object] | None = None) -> bool: ...


def is_loopback(address: str) -> bool:
    """Whether ``address`` (a peer IP, v4 or v6) is this machine's loopback."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return ip.ipv4_mapped.is_loopback
    return ip.is_loopback


def host_header_name(header: str | None) -> str | None:
    """The host name of a ``Host`` header (``"[::1]:9966"`` gives ``"::1"``)."""
    if header is None:
        return None
    value = header.strip().lower()
    if value.startswith("["):
        end = value.find("]")
        return value[1:end] if end > 0 else value
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def is_local_request(peer: str, host_header: str | None) -> bool:
    """A loopback peer that addressed the host by a loopback name (or sent no ``Host``)."""
    if not is_loopback(peer):
        return False
    name = host_header_name(host_header)
    return name is None or name in LOCAL_HOST_NAMES


def bearer(headers: Mapping[str, str] | Any) -> str | None:
    """The token of a request: ``Authorization: Bearer <t>`` or ``X-ApeSketch-Token``."""
    raw: object = headers.get("Authorization")
    if isinstance(raw, str):
        scheme, _, value = raw.strip().partition(" ")
        if scheme.lower() == "bearer" and value.strip():
            return value.strip()
    token: object = headers.get(TOKEN_HEADER)
    if isinstance(token, str) and token.strip():
        return token.strip()
    return None


def _same(given: str, expected: str) -> bool:
    return hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))


class HostAuth:
    """The host's credentials, its attached actors and whether the LAN is open."""

    def __init__(
        self,
        session: SketchSession,
        *,
        lan_open: bool = False,
        agent_token: str | None = None,
    ) -> None:
        self.session = session
        self.agent_token = agent_token or secrets.token_urlsafe(24)
        #: LAN peers are served (pairing is on). Loopback peers always are.
        self.lan_open = lan_open
        self._lock = threading.Lock()
        self._actors: dict[str, str] = {}

    # ---- credentials

    def caller(self, token: str | None, actor: str | None = None) -> Caller:
        """Who sent ``token`` (and the ``X-ApeSketch-Actor`` header, if any).

        Raises :class:`AuthError`: 401 without a valid token; 403 for an actor
        this host did not assign, or a token that is not that actor's.
        """
        if actor:
            with self._lock:
                expected = self._actors.get(actor)
            if expected is None:
                raise AuthError(
                    403,
                    f"actor {actor!r} was not assigned by this host; "
                    "POST /api/agents/attach first",
                )
            if not token:
                raise unauthorized()
            if not _same(token, expected):
                raise AuthError(403, f"the token is not the token of {actor}")
            return Caller("actor", actor)
        if not token:
            raise unauthorized()
        if _same(token, self.session.token):
            return Caller("room")
        if _same(token, self.agent_token):
            return Caller("agent")
        found = self._actor_of(token)
        if found is not None:
            return Caller("actor", found)
        raise AuthError(401, "unknown token")

    def ws_caller(self, room: str, token: str, actor: str | None = None) -> Caller:
        """The WebSocket form: the room token also needs the room code, as before."""
        if not actor and token and _same(token, self.session.token):
            if room != self.session.room_code:
                raise AuthError(401, "invalid room or token")
            return Caller("room")
        return self.caller(token or None, actor or None)

    def reads(self, token: str | None) -> bool:
        """Whether ``token`` lets a LAN peer read (any token this host issued)."""
        if not token:
            return False
        try:
            self.caller(token)
        except AuthError:
            return False
        return True

    def _actor_of(self, token: str) -> str | None:
        with self._lock:
            items = list(self._actors.items())
        found: str | None = None
        for actor, expected in items:
            if _same(token, expected):
                found = actor
        return found

    # ---- actors

    def attach(self, client: object) -> dict[str, str]:
        """Assign a new actor ``agent:<client>#<n>`` and its token.

        ``<n>`` is one more than any number this host gave ``client`` or any
        ``agent:<client>#<n>`` that authored an object or a revision of the
        live board, so an actor is never handed to two agents, even across a
        host restart.
        """
        if not isinstance(client, str) or not CLIENT_PATTERN.match(client):
            raise DocumentError(
                "client must be 1-40 letters, digits, '.', '_' or '-', starting with "
                "a letter or digit"
            )
        prefix = f"{AGENT_PREFIX}{client}#"
        with self._lock:
            used = _numbers(prefix, [*self._actors, *self._board_authors()])
            actor = f"{prefix}{max(used, default=0) + 1}"
            token = secrets.token_urlsafe(24)
            self._actors[actor] = token
        return {"actor": actor, "tag": actor_tag(actor), "token": token}

    def grant(self, actor: str) -> str:
        """Register ``actor`` as assigned and return its token (in-process callers, tests)."""
        if not is_agent(actor):
            raise ValueError(f"{actor!r} is not an agent actor")
        with self._lock:
            token = self._actors.get(actor)
            if token is None:
                token = secrets.token_urlsafe(24)
                self._actors[actor] = token
        return token

    def actors(self) -> list[str]:
        with self._lock:
            return sorted(self._actors)

    def _board_authors(self) -> list[str]:
        # The recorded log and its records too, not only the journal and the page: an
        # actor that still owns a revision which can be rolled back is never handed out
        # again (the new agent would roll it back as its own).
        return sorted(self.session.document.authors())

    # ---- authors

    def stamp_batch(
        self,
        caller: Caller,
        payload: Mapping[str, Any],
        may_restore: MayRestore | None = None,
    ) -> dict[str, Any]:
        """A batch body with the verified author: the actor's, or a checked claim."""
        body = dict(payload)
        author: object = body.get("author", "")
        if isinstance(author, str):
            # Normalise once, here: nothing downstream may change the author
            # after this check (a leading space once smuggled "agent:" past it).
            author = author.strip()
            body["author"] = author
        if caller.actor is not None:
            if author in ("", None):
                body["author"] = caller.actor
            elif author != caller.actor:
                raise AuthError(
                    403, f"author {author!r} is not your actor {caller.actor!r}"
                )
            return body
        if isinstance(author, str) and is_agent(author):
            raise _claim(author)
        ops: object = body.get("ops")
        if isinstance(ops, list):
            self.check_ops(caller, cast("list[object]", ops), may_restore)
        return body

    def check_ops(
        self,
        caller: Caller,
        ops: Iterable[object],
        may_restore: MayRestore | None = None,
    ) -> None:
        """Refuse an op that names an ``agent:`` author it was not verified as.

        One exception, ``may_restore``: an op that only re-creates an object the
        document erased, with the id and the author it had (a person's undo of
        erasing an agent's object). It is handed the whole message too: an undo
        brings an object back and then its group, frame and lock, and the
        objects of a deleted page after the ``add_page`` that makes it again.
        """
        batch = list(ops)
        for op in batch:
            if not isinstance(op, dict):
                continue
            data = cast("dict[str, Any]", op)
            author: object = data.get("author")
            if isinstance(author, str) and is_agent(author) and author != caller.actor:
                if may_restore is not None and may_restore(data, batch):
                    continue
                raise _claim(author)

    def check_author(self, caller: Caller, author: object) -> None:
        """Refuse a self-declared ``agent:`` author (a WebSocket ``hello``)."""
        if isinstance(author, str) and is_agent(author) and author != caller.actor:
            raise _claim(author)


def _claim(author: str) -> AuthError:
    return AuthError(
        403,
        f"author {author!r} is an agent actor; attach (POST /api/agents/attach) "
        f"and send its token with {ACTOR_HEADER}",
    )


def _numbers(prefix: str, names: Iterable[str]) -> list[int]:
    out: list[int] = []
    for name in names:
        if name.startswith(prefix) and name[len(prefix) :].isdigit():
            out.append(int(name[len(prefix) :]))
    return out
