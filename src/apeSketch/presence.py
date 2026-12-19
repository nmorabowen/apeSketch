"""Presence: where an agent is on the page right now (ADR 0016 §9, spec item 15).

An agent shows a **cursor**: a point on a page and a short label. Boards draw
it on their overlay for a few seconds, then drop it unless the agent sends it
again. Like a claim it is only shown: the Document never reads it, so it is
never saved, never in history, never in an export, and a session switch drops
it. (An agent's *region* is a claim, ``apeSketch.claims``: reuse it, there is
no second kind of region.)

A cursor lives ``PRESENCE_TTL`` seconds (the agent may ask for up to
``PRESENCE_TTL_MAX``) and ends sooner when its agent clears it. An agent may
send at most one broadcast per ``PRESENCE_MIN_INTERVAL``: a position that
comes sooner is kept (the next broadcast carries it) but not sent, so a loop
that reports its cursor every step cannot flood the boards or slow live ink.

Not thread-safe: ``SketchSession`` guards the store with its write lock.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import Any

from apeSketch import limits
from apeSketch.errors import DocumentError

PRESENCE_TTL = 5.0
"""Seconds a cursor stays when the agent names no lease."""

PRESENCE_TTL_MAX = 30.0
"""Longest lease an agent may ask for, in seconds."""

PRESENCE_MIN_INTERVAL = 0.1
"""Seconds between two broadcasts for one actor (10 a second at most)."""

PRESENCE_LABEL_MAX = 40
"""Longest cursor label, in characters (one line)."""


class PresenceError(DocumentError):
    """A presence request was refused (a bad point, label or lease)."""


@dataclass(frozen=True, slots=True)
class Cursor:
    actor: str
    page_id: str
    x: float
    y: float
    label: str
    deadline: float
    """``time.monotonic()`` when the cursor lapses."""
    sent: float
    """``time.monotonic()`` of the last broadcast that carried it."""

    def to_dict(self, now: float) -> dict[str, Any]:
        return {
            "actor": self.actor,
            "label": self.label,
            "page_id": self.page_id,
            "x": self.x,
            "y": self.y,
            # Relative, so a tablet whose clock differs still drops it on time.
            "expires_in": round(max(0.0, self.deadline - now), 3),
        }


def _coordinate(value: object, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PresenceError(f"{what} must be a number")
    try:
        return limits.finite(what, value, limits.COORD_MAX)
    except DocumentError as exc:
        raise PresenceError(str(exc)) from exc


class PresenceStore:
    """The live cursors of one session, one per actor."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._cursors: dict[str, Cursor] = {}

    def _prune(self) -> bool:
        now = self._clock()
        gone = [actor for actor, cursor in self._cursors.items() if cursor.deadline <= now]
        for actor in gone:
            del self._cursors[actor]
        return bool(gone)

    def put(
        self,
        actor: str,
        *,
        page_id: str,
        x: object,
        y: object,
        label: object = None,
        ttl: object = None,
    ) -> tuple[Cursor, bool]:
        """Show ``actor`` at ``(x, y)``; ``(cursor, send)``, ``send`` false when throttled.

        The cursor is stored either way, so a later broadcast shows it where
        the agent last said. ``PresenceError`` for a bad point, label or lease.
        """
        if not actor:
            raise PresenceError("a cursor needs an actor")
        px, py = _coordinate(x, "x"), _coordinate(y, "y")
        name = actor if label is None else label
        if not isinstance(name, str):
            raise PresenceError("label must be a string")
        name = name.strip() or actor
        if "\n" in name or "\r" in name or len(name) > PRESENCE_LABEL_MAX:
            raise PresenceError(
                f"label must be one line of at most {PRESENCE_LABEL_MAX} characters"
            )
        lease = PRESENCE_TTL
        if ttl is not None:
            if isinstance(ttl, bool) or not isinstance(ttl, (int, float)):
                raise PresenceError("ttl must be a number")
            lease = float(ttl)
            if not 0 < lease <= PRESENCE_TTL_MAX:
                raise PresenceError(
                    f"ttl must be more than 0 and at most {PRESENCE_TTL_MAX:g} seconds"
                )
        now = self._clock()
        self._prune()
        before = self._cursors.get(actor)
        send = before is None or now - before.sent >= PRESENCE_MIN_INTERVAL
        cursor = Cursor(
            actor=actor,
            page_id=page_id,
            x=px,
            y=py,
            label=name,
            deadline=now + lease,
            sent=now if send else (before.sent if before is not None else now),
        )
        self._cursors[actor] = cursor
        return cursor, send

    def clear(self, actor: str) -> bool:
        """End ``actor``'s cursor; true when it had one."""
        self._prune()
        return self._cursors.pop(actor, None) is not None

    def keep_pages(self, pages: Collection[str]) -> bool:
        """End the cursors on pages not in ``pages`` (deleted, spec item 17); true if any."""
        gone = [actor for actor, cursor in self._cursors.items() if cursor.page_id not in pages]
        for actor in gone:
            del self._cursors[actor]
        return bool(gone)

    def clear_all(self) -> bool:
        had = bool(self._cursors)
        self._cursors.clear()
        return had

    def live(self, page_id: str | None = None) -> list[dict[str, Any]]:
        """The live cursors (of ``page_id``, or all), oldest first, as dicts."""
        self._prune()
        now = self._clock()
        return [
            cursor.to_dict(now)
            for cursor in self._cursors.values()
            if page_id is None or cursor.page_id == page_id
        ]
