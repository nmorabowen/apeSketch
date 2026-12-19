"""Claims: "working here" regions an agent shows on a page (ADR 0016 §9, spec 0.7).

A claim names its actor, a page, a rectangle, a one-line note and a lease
(``ttl`` seconds, at most ``CLAIM_TTL_MAX``). Claims **show, they do not
block**: the Document never reads them, nothing is refused because of one,
and the person can always draw over one. Other agents see them in
``page_get`` and should keep out; the board draws each as a dashed, labelled
rectangle.

A claim ends when its lease runs out, when its actor releases it, or when its
actor's next batch on that page commits (``ClaimStore.release_committed``):
"expires with the batch (or a short lease)". Claims are not Document state:
they are not saved, not in history, and a session switch drops them.

Not thread-safe: ``SketchSession`` guards the store with its write lock.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from apeSketch import limits
from apeSketch.errors import DocumentError

CLAIM_TTL_MAX = 600.0
"""Longest lease, in seconds."""

CLAIM_TTL_DEFAULT = 120.0
"""Lease when the claim names none."""

CLAIM_NOTE_MAX = 120
"""Longest claim note, in characters (one line)."""

CLAIMS_PER_ACTOR = 16
"""Live claims one actor may hold; the oldest goes when a new one would pass it."""


class ClaimError(DocumentError):
    """A claim request was refused. ``forbidden`` when it was someone else's claim."""

    def __init__(self, message: str, *, forbidden: bool = False) -> None:
        super().__init__(message)
        self.forbidden = forbidden


@dataclass(frozen=True, slots=True)
class Claim:
    claim_id: str
    actor: str
    page_id: str
    x: float
    y: float
    width: float
    height: float
    note: str
    ttl: float
    deadline: float
    """``time.monotonic()`` when the lease ends."""

    def to_dict(self, now: float) -> dict[str, Any]:
        return {
            "claim_id": self.claim_id,
            "actor": self.actor,
            "page_id": self.page_id,
            "region": {"x": self.x, "y": self.y, "width": self.width, "height": self.height},
            "note": self.note,
            "ttl": self.ttl,
            # Relative, so a tablet whose clock differs still drops it on time.
            "expires_in": round(max(0.0, self.deadline - now), 3),
        }


def _number(value: object, what: str, limit: float = limits.WIRE_NUMBER_MAX) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ClaimError(f"{what} must be a number")
    try:
        return limits.finite(what, value, limit)  # never OverflowError (a huge integer)
    except DocumentError as exc:
        raise ClaimError(str(exc)) from exc


def parse_region(raw: object) -> tuple[float, float, float, float]:
    """``{x, y, width, height}`` (or ``[x, y, w, h]``) as numbers, width and height > 0."""
    values: list[object]
    if isinstance(raw, Mapping):
        fields = cast("Mapping[object, object]", raw)
        values = [fields.get(key) for key in ("x", "y", "width", "height")]
    elif isinstance(raw, (list, tuple)):
        values = list(cast("Sequence[object]", raw))
    else:
        raise ClaimError("region must be {x, y, width, height}")
    if len(values) != 4:
        raise ClaimError("region must be {x, y, width, height}")
    x, y = (_number(v, "region", limits.COORD_MAX) for v in values[:2])
    w, h = (_number(v, "region", limits.SIZE_MAX) for v in values[2:])
    if w <= 0 or h <= 0:
        raise ClaimError("region width and height must be greater than 0")
    return x, y, w, h


class ClaimStore:
    """The live claims of one session, by id."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._claims: dict[str, Claim] = {}
        self._seq = 0

    def _prune(self) -> bool:
        now = self._clock()
        gone = [cid for cid, claim in self._claims.items() if claim.deadline <= now]
        for cid in gone:
            del self._claims[cid]
        return bool(gone)

    def add(
        self,
        actor: str,
        *,
        page_id: str,
        region: object,
        ttl: object = None,
        note: object = "",
    ) -> Claim:
        if not actor:
            raise ClaimError("a claim needs an actor")
        if not page_id:
            raise ClaimError("page_id must be a non-empty string")
        x, y, w, h = parse_region(region)
        lease = CLAIM_TTL_DEFAULT if ttl is None else _number(ttl, "ttl")
        if not 0 < lease <= CLAIM_TTL_MAX:
            raise ClaimError(f"ttl must be more than 0 and at most {CLAIM_TTL_MAX:g} seconds")
        if not isinstance(note, str):
            raise ClaimError("note must be a string")
        note = note.strip()
        if "\n" in note or "\r" in note or len(note) > CLAIM_NOTE_MAX:
            raise ClaimError(f"note must be one line of at most {CLAIM_NOTE_MAX} characters")
        self._prune()
        mine = [claim for claim in self._claims.values() if claim.actor == actor]
        for old in mine[: max(0, len(mine) - CLAIMS_PER_ACTOR + 1)]:
            del self._claims[old.claim_id]
        self._seq += 1
        claim = Claim(
            claim_id=f"claim-{self._seq}",
            actor=actor,
            page_id=page_id,
            x=x,
            y=y,
            width=w,
            height=h,
            note=note,
            ttl=lease,
            deadline=self._clock() + lease,
        )
        self._claims[claim.claim_id] = claim
        return claim

    def release(self, claim_id: object, actor: str) -> Claim:
        """End ``claim_id``; only its actor may. ``ClaimError`` naming why not."""
        if not isinstance(claim_id, str) or not claim_id:
            raise ClaimError("claim_id must be a non-empty string")
        self._prune()
        claim = self._claims.get(claim_id)
        if claim is None:
            raise ClaimError(f"no live claim {claim_id!r} (released, or its lease ended)")
        if claim.actor != actor:
            raise ClaimError(
                f"claim {claim_id!r} is {claim.actor}'s, not yours", forbidden=True
            )
        del self._claims[claim_id]
        return claim

    def release_committed(self, actor: str, pages: Collection[str]) -> list[Claim]:
        """End ``actor``'s claims on ``pages``: its batch there committed."""
        if not actor or not pages:
            return []
        done = [c for c in self._claims.values() if c.actor == actor and c.page_id in pages]
        for claim in done:
            del self._claims[claim.claim_id]
        return done

    def keep_pages(self, pages: Collection[str]) -> bool:
        """End every claim on a page not in ``pages`` (it was deleted); True when any went."""
        gone = [cid for cid, claim in self._claims.items() if claim.page_id not in pages]
        for cid in gone:
            del self._claims[cid]
        return bool(gone)

    def clear(self) -> bool:
        had = bool(self._claims)
        self._claims.clear()
        return had

    def live(self, page_id: str | None = None) -> list[dict[str, Any]]:
        """The live claims (of ``page_id``, or all), oldest first, as dicts."""
        self._prune()
        now = self._clock()
        return [
            claim.to_dict(now)
            for claim in self._claims.values()
            if page_id is None or claim.page_id == page_id
        ]

    def prune(self) -> bool:
        """Drop expired claims; True when any went."""
        return self._prune()
