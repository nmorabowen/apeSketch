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
comes sooner is kept (``pending``) but not sent, so a loop that reports its
cursor every step cannot flood the boards or slow live ink. The kept position
is not lost: the session flushes it once the interval is over (one timer at a
time, ``SketchSession``), so the last place an agent named always reaches the
boards within ``PRESENCE_MIN_INTERVAL``.

**The label is the agent's words, never its identity.** Control and format
characters (bidi overrides, zero-width marks) are stripped, a label that names
an actor (``agent:x#1``, ``x#1``) other than the agent's own is refused, and
the board always draws the actor beside the label (``claude#1 · reading``), so
no agent can pass for a person or for another agent.

Not thread-safe: ``SketchSession`` guards the store with its write lock.
"""

from __future__ import annotations

import re
import time
import unicodedata
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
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


AGENT_PREFIX = "agent:"

_STRIPPED_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
"""Characters a label loses: controls, format (bidi, zero-width), unassigned, line breaks."""

_ACTOR_TAG = re.compile(r"(?:^|\s)(?:agent:)?[^\s#:]+#\d+(?:\s|$)")
"""What reads as an actor tag: ``agent:claude#1`` or ``claude#1``."""


class PresenceError(DocumentError):
    """A presence request was refused (a bad point, label or lease)."""


def short_actor(actor: str) -> str:
    """``claude#1`` for ``agent:claude#1`` (how the board names an agent)."""
    return actor[len(AGENT_PREFIX) :] if actor.startswith(AGENT_PREFIX) else actor


def clean_label(actor: str, label: object) -> str:
    """The label boards show beside ``actor``: one line, no control or format characters.

    ``actor`` itself when ``label`` is ``None``, empty or the actor's own tag.
    ``PresenceError`` for a label that is not a string, has a line break, is too
    long, or names another actor.
    """
    if label is None:
        return actor
    if not isinstance(label, str):
        raise PresenceError("label must be a string")
    if "\n" in label or "\r" in label:
        raise PresenceError(f"label must be one line of at most {PRESENCE_LABEL_MAX} characters")
    text = "".join(
        " " if ch.isspace() else ch
        for ch in label
        if ch.isspace() or unicodedata.category(ch) not in _STRIPPED_CATEGORIES
    )
    text = " ".join(text.split())
    if len(text) > PRESENCE_LABEL_MAX:
        raise PresenceError(f"label must be one line of at most {PRESENCE_LABEL_MAX} characters")
    if not text:
        return actor
    folded = unicodedata.normalize("NFKC", text).casefold()
    if folded in (actor.casefold(), short_actor(actor).casefold()):
        return actor
    if AGENT_PREFIX in folded or _ACTOR_TAG.search(folded):
        raise PresenceError("label must not name an actor; boards show the actor beside it")
    return text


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
    pending: bool = False
    """The position has not been broadcast yet (it came within the interval)."""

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
        name = clean_label(actor, label)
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
            pending=not send,
        )
        self._cursors[actor] = cursor
        return cursor, send

    def due(self) -> float | None:
        """Seconds until a kept (throttled) position may be broadcast, 0 when it may now;
        ``None`` when no position is waiting."""
        self._prune()
        now = self._clock()
        waits = [
            c.sent + PRESENCE_MIN_INTERVAL - now for c in self._cursors.values() if c.pending
        ]
        return max(0.0, min(waits)) if waits else None

    def delivered(self) -> None:
        """Every cursor was just broadcast: no position is waiting any more.

        A kept position that went out counts as that actor's broadcast (the
        interval starts again from now).
        """
        now = self._clock()
        for actor, cursor in list(self._cursors.items()):
            if cursor.pending:
                self._cursors[actor] = replace(cursor, pending=False, sent=now)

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
