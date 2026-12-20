"""Live Session: Document authority for LAN clients (ADR 0003, 0004).

One writer at a time (ADR 0016 §9): ``apply``, ``apply_dict``,
``apply_many_dicts`` and ``apply_batch`` each hold the session lock across
the Document change, the revision bump and the broadcast, whatever transport
called them. Listeners therefore see revisions in order. Only in-memory work
happens under the lock; change listeners (autosave) run after it is released.
The math an op carries is rendered before the lock is taken
(``Document.prepare_math``), so a slow equation never holds up other writers.

Agents read two more things here (spec 0.7): ``wait_for_change`` blocks until
the revision moves (a condition of its own, never the write lock), and the
claims store holds the "working here" regions agents show (``claims.py``):
listed in every snapshot and broadcast as ``{"type": "claims"}``; and the
presence store holds agent cursors (``presence.py``), broadcast as
``{"type": "presence"}`` and never part of the Document (spec item 15).
"""

from __future__ import annotations

import hashlib
import json
import secrets
import string
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import Any, cast

from apeSketch.assets import AssetStore
from apeSketch.claims import ClaimStore
from apeSketch.document import Document, DocumentSnapshot
from apeSketch.errors import (
    BatchError,
    DocumentError,
    IdempotencyConflict,
    RenderUnavailableError,
    RevertError,
    StaleError,
)
from apeSketch.historylog import HISTORY_LIMIT_DEFAULT
from apeSketch.mathrender import Pins
from apeSketch.ops import Op, op_from_dict, op_to_dict
from apeSketch.ops.page import PAGE_OPS
from apeSketch.presence import PresenceStore
from apeSketch.textlayout import pages_layout

Listener = Callable[[dict[str, Any]], None]

IDEMPOTENCY_KEYS = 256
"""Committed batches remembered by idempotency key (least recently used go first)."""

AUTHOR_MAX = 120
"""Longest batch author, in characters."""

WAIT_MAX_S = 60.0
"""Longest ``wait_for_change``, in seconds."""

_BATCH_FIELDS = frozenset(
    {"base_revision", "ops", "idempotency_key", "author", "note", "allow_foreign"}
)

_REVERT_FIELDS = frozenset({"rev", "author", "note", "allow_foreign"})

_RESTORE_FIELDS = frozenset({"rev", "page", "author", "note", "allow_foreign"})


def error_response(exc: DocumentError) -> tuple[int, dict[str, Any]]:
    """The HTTP status and JSON body for a refused write, the same on every transport.

    - ``409 {"error": "stale", "revision", "changed", "pages"}``: read again, retry.
    - ``409 {"error": "idempotency_conflict", "idempotency_key"}``: the key was
      used for another batch.
    - ``409 {"error": "revert_refused", "reason", "rev", "revision", "changed",
      "pages", "reverted_by"?}``: a rollback the board refused (``RevertError``:
      ``conflict`` names what a later revision changed, ``no_records`` and
      ``reverted`` say why it cannot be tried again); ``404`` with the same body
      for a revision that does not exist (``unknown``).
    - ``400 {"error": <message>}``, with ``index`` when one op of a batch is at
      fault and ``foreign`` when the batch needs ``allow_foreign``.
    - ``501 {"error", "code": "UNAVAILABLE", "index"?}``: the op needs an extra
      this host lacks (inline math or an equation without ``[math]``).
    """
    if isinstance(exc, StaleError):
        return 409, {
            "error": "stale",
            "revision": exc.revision,
            "changed": list(exc.changed),
            "pages": list(exc.pages),
            "message": str(exc),
        }
    if isinstance(exc, IdempotencyConflict):
        return 409, {
            "error": "idempotency_conflict",
            "idempotency_key": exc.key,
            "message": str(exc),
        }
    if isinstance(exc, RevertError):
        refusal: dict[str, Any] = {
            "error": "revert_refused",
            "reason": exc.reason,
            "rev": exc.rev,
            "revision": exc.revision,
            "changed": list(exc.changed),
            "pages": list(exc.pages),
            "message": str(exc),
        }
        if exc.reverted_by is not None:
            refusal["reverted_by"] = exc.reverted_by
        return (404 if exc.reason == "unknown" else 409), refusal
    body: dict[str, Any] = {"error": str(exc)}
    if isinstance(exc, BatchError):
        if exc.index is not None:
            body["index"] = exc.index
        if exc.foreign:
            body["foreign"] = list(exc.foreign)
    if isinstance(exc, RenderUnavailableError) or isinstance(
        exc.__cause__, RenderUnavailableError
    ):
        # A renderer extra is missing (math without [math]): not the caller's fault.
        body["code"] = "UNAVAILABLE"
        return 501, body
    return 400, body


def internal_response() -> tuple[int, dict[str, Any]]:
    """The status and body for an exception nobody expected: nothing of it reaches the client.

    The host logs the traceback; the client gets the same words on every transport
    (``500``, ``code: INTERNAL``), never a traceback or a path of this machine.
    """
    return 500, {
        "error": "internal error",
        "code": "INTERNAL",
        "message": "the host could not process this request (see its log)",
    }


def _fingerprint(body: Mapping[str, Any]) -> str:
    try:
        canonical = json.dumps(body, sort_keys=True, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise BatchError(f"batch is not JSON: {exc}") from exc
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _copy_result(result: dict[str, Any]) -> dict[str, Any]:
    return {**result, "ids": dict(result["ids"])}


def _room_code(length: int = 6) -> str:
    alphabet = string.ascii_uppercase + string.digits
    # Avoid ambiguous characters.
    alphabet = alphabet.replace("O", "").replace("0", "").replace("I", "").replace("1", "")
    return "".join(secrets.choice(alphabet) for _ in range(length))


class SketchSession:
    """Owns one Document. Clients submit Ops; listeners get broadcasts."""

    def __init__(
        self,
        document: Document | None = None,
        *,
        assets: AssetStore | None = None,
    ) -> None:
        self.document = document if document is not None else Document()
        self.assets = assets if assets is not None else AssetStore()
        self.room_code = _room_code()
        self.token = secrets.token_urlsafe(16)
        self._listeners: list[Listener] = []
        self._change_listeners: list[Listener] = []
        self.session_id: str | None = None
        self.session_title: str = "Untitled"
        # The write lock: Document change + revision bump + broadcast, as one step.
        self._lock = threading.RLock()
        # idempotency_key -> (fingerprint of the batch body, the result returned).
        self._idempotent: OrderedDict[str, tuple[str, dict[str, Any]]] = OrderedDict()
        # Claims (display only); guarded by the write lock.
        self.claim_store = ClaimStore()
        # Agent cursors (display only, spec item 15); guarded by the write lock.
        self.presence = PresenceStore()
        # The one pending flush of a throttled cursor position (presence.py), or None.
        self._presence_timer: threading.Timer | None = None
        # Wakes wait_for_change: its own lock, so a waiter never holds the write lock.
        self._changed = threading.Condition(threading.Lock())
        self._epoch = 0

    def subscribe(self, listener: Listener) -> None:
        with self._lock:
            self._listeners.append(listener)

    def attach(self, listener: Listener) -> dict[str, Any]:
        """Subscribe ``listener`` and return the snapshot it starts from.

        Subscribing and copying the state happen under the write lock, so the
        listener gets every revision after the snapshot's ``rev`` exactly once
        and none at or before it. The message is built from the copy after the
        lock is released.
        """
        with self._lock:
            self._listeners.append(listener)
            captured = self._capture()
        return self._build_snapshot(captured)

    def unsubscribe(self, listener: Listener) -> None:
        with self._lock:
            self._listeners = [item for item in self._listeners if item is not listener]

    def on_change(self, listener: Listener) -> None:
        """Notify after the document mutates (for autosave, etc.)."""
        self._change_listeners.append(listener)

    def _wake(self) -> None:
        """Wake every ``wait_for_change``: a revision committed or the board was replaced."""
        with self._changed:
            self._epoch += 1
            self._changed.notify_all()

    def wait_for_change(self, rev: int, timeout: float) -> dict[str, Any]:
        """Block until the revision is not ``rev`` (or the board is replaced), or ``timeout``.

        ``timeout`` is capped at ``WAIT_MAX_S``. Returns ``{"revision",
        "changed", "timed_out", "session_id"}``; ``changed`` is true when the
        revision differs from ``rev`` or another board was loaded meanwhile.
        Waits on its own condition: the write lock is never held while waiting.
        """
        limit = min(max(0.0, float(timeout)), WAIT_MAX_S)
        deadline = time.monotonic() + limit
        with self._changed:
            start = self._epoch
            while self.document.revision == rev and self._epoch == start:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._changed.wait(remaining)
            replaced = self._epoch != start and self.document.revision == rev
        current = self.document.revision
        changed = current != rev or replaced
        return {
            "revision": current,
            "changed": changed,
            "timed_out": not changed,
            "session_id": self.session_id,
        }

    def _notify_change(self) -> None:
        self._wake()
        message = {
            "type": "change",
            "rev": self.document.revision,
            "session_id": self.session_id,
        }
        for listener in list(self._change_listeners):
            listener(message)

    def _broadcast(self, message: dict[str, Any], exclude: Listener | None = None) -> None:
        """Hand ``message`` to every listener. Call with the write lock held."""
        for listener in list(self._listeners):
            if exclude is not None and listener is exclude:
                continue
            try:
                listener(message)
            except Exception:
                # The revision is committed; a listener that died (a closed
                # WebSocket loop, say) must not keep it from the others.
                continue

    def apply(
        self, op: Op, *, exclude: Listener | None = None, credit: str = ""
    ) -> dict[str, Any]:
        """Apply one op; ``credit`` names the sender in the revision when the op has no author."""
        with self.document.prepare_math((op,)), self._lock:
            self.document.apply(op, credit=credit)
            message = {
                "type": "op",
                "rev": self.document.revision,
                "op": op_to_dict(op),
            }
            self._broadcast(message, exclude)
            if isinstance(op, PAGE_OPS):
                self._drop_claims_of_deleted_pages()
        self._notify_change()
        return message

    def apply_dict(
        self, data: dict[str, Any], *, exclude: Listener | None = None, credit: str = ""
    ) -> dict[str, Any]:
        return self.apply(op_from_dict(data), exclude=exclude, credit=credit)

    def apply_many_dicts(
        self,
        items: list[dict[str, Any]],
        *,
        exclude: Listener | None = None,
        credit: str = "",
    ) -> dict[str, Any]:
        """Apply several ops as one atomic batch: all of them or none.

        This is the path of a client's ``ops`` message. The batch is one
        revision and one ``batch`` broadcast; it names no base revision, so it
        is never refused as stale.
        """
        if not items:
            return {"type": "ops", "rev": self.document.revision, "ops": []}
        with self._prepare_batch_math(items), self._lock:
            message = self._commit_batch(items, exclude=exclude, credit=credit)[0]
        self._notify_change()
        return {"type": "ops", "rev": message["rev"], "ops": message["ops"]}

    def apply_batch(
        self,
        ops: Sequence[Op | Mapping[str, Any]],
        *,
        base_revision: int | None = None,
        idempotency_key: str | None = None,
        author: str = "",
        note: str = "",
        allow_foreign: Collection[str] = (),
        exclude: Listener | None = None,
    ) -> dict[str, Any]:
        """Commit ``ops`` as one revision with one ``batch`` broadcast, or nothing.

        Returns ``{"rev", "ids", "applied"}``: the new revision, the
        host-assigned ids keyed by op index (as a string, as in JSON), and the
        number of ops. See ``Document.apply_batch`` for ids, ``base_revision``,
        ``allow_foreign`` and the refusals.

        With an ``idempotency_key``, sending the same batch again returns the
        first result and applies nothing; the same key with another body is an
        :class:`IdempotencyConflict`. Only committed batches are remembered, so
        a batch refused as stale may be retried under its key with a new base.
        """
        wire = [dict(op) if isinstance(op, Mapping) else op_to_dict(op) for op in ops]
        fingerprint = ""
        if idempotency_key is not None:
            fingerprint = _fingerprint(
                {
                    "base_revision": base_revision,
                    "ops": wire,
                    "author": author,
                    "note": note,
                    "allow_foreign": sorted(allow_foreign),
                }
            )
        with self._prepare_batch_math(wire), self._lock:
            if idempotency_key is not None:
                seen = self._idempotent.get(idempotency_key)
                if seen is not None:
                    if seen[0] != fingerprint:
                        raise IdempotencyConflict(idempotency_key)
                    self._idempotent.move_to_end(idempotency_key)
                    return _copy_result(seen[1])
            result = self._commit_batch(
                wire,
                base_revision=base_revision,
                author=author,
                note=note,
                allow_foreign=allow_foreign,
                exclude=exclude,
            )[1]
            if idempotency_key is not None:
                self._idempotent[idempotency_key] = (fingerprint, result)
                while len(self._idempotent) > IDEMPOTENCY_KEYS:
                    self._idempotent.popitem(last=False)
        self._notify_change()
        return _copy_result(result)

    def apply_batch_payload(
        self, payload: Mapping[str, Any], *, exclude: Listener | None = None
    ) -> dict[str, Any]:
        """Apply a ``POST /api/ops`` body (the WebSocket ``batch`` message carries the same).

        ``{base_revision, ops, idempotency_key, author?, note?, allow_foreign?}``;
        the first three are required. Refusals are :class:`DocumentError`
        subclasses; :func:`error_response` turns one into a status and body.
        """
        unknown = sorted(set(payload) - _BATCH_FIELDS)
        if unknown:
            raise BatchError(f"unknown batch field(s): {', '.join(unknown)}")
        base_revision: object = payload.get("base_revision")
        if not isinstance(base_revision, int) or isinstance(base_revision, bool):
            raise BatchError("base_revision must be an int: the revision you read")
        key: object = payload.get("idempotency_key")
        if not isinstance(key, str) or key.strip() == "" or len(key) > 200:
            raise BatchError("idempotency_key must be a non-empty string of at most 200 characters")
        ops_raw: object = payload.get("ops")
        if not isinstance(ops_raw, list) or not ops_raw:
            raise BatchError("ops must be a non-empty list")
        ops: list[dict[str, Any]] = []
        for index, item in enumerate(cast("list[object]", ops_raw)):
            if not isinstance(item, dict):
                raise BatchError("each op must be an object", index=index)
            ops.append({str(k): v for k, v in cast("dict[object, Any]", item).items()})
        author: object = payload.get("author", "")
        note: object = payload.get("note", "")
        if not isinstance(author, str) or not isinstance(note, str):
            raise BatchError("author and note must be strings")
        if len(author) > AUTHOR_MAX:
            raise BatchError(f"author must be at most {AUTHOR_MAX} characters")
        allow_raw: object = payload.get("allow_foreign", [])
        if not isinstance(allow_raw, list):
            raise BatchError("allow_foreign must be a list of ids")
        allow_foreign: list[str] = []
        for item in cast("list[object]", allow_raw):
            if not isinstance(item, str):
                raise BatchError("allow_foreign must be a list of ids")
            allow_foreign.append(item)
        return self.apply_batch(
            ops,
            base_revision=base_revision,
            idempotency_key=key,
            author=author.strip(),
            note=note,
            allow_foreign=allow_foreign,
            exclude=exclude,
        )

    def _prepare_batch_math(self, ops: Sequence[Op | Mapping[str, Any]]) -> Pins:
        """``Document.prepare_math`` for a batch: too much math is a :class:`BatchError`."""
        try:
            return self.document.prepare_math(ops)
        except DocumentError as exc:
            raise BatchError(str(exc)) from exc

    def _commit_batch(
        self,
        ops: Sequence[Op | Mapping[str, Any]],
        *,
        base_revision: int | None = None,
        author: str = "",
        note: str = "",
        allow_foreign: Collection[str] = (),
        exclude: Listener | None = None,
        credit: str = "",
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Apply and broadcast one batch; the write lock must be held.

        Returns the ``batch`` message that went out and the caller's result.
        """
        result = self.document.apply_batch(
            ops,
            base_revision=base_revision,
            author=author,
            note=note,
            allow_foreign=allow_foreign,
            credit=credit,
        )
        message: dict[str, Any] = {
            "type": "batch",
            "rev": result.rev,
            "author": result.revision.author,
            "note": result.revision.note,
            "ops": [op_to_dict(op) for op in result.ops],
        }
        self._broadcast(message, exclude)
        # A claim "expires with the batch": the actor's claims on the pages it
        # just changed end with this commit (ADR 0016 §9).
        touched = {*result.revision.touched, *result.revision.pages}
        released = self.claim_store.release_committed(result.revision.author, touched)
        # Every claim and cursor on a page the batch took away ends too, whether
        # or not the author held one there; the boards hear of both at once.
        dropped = bool(result.revision.pages) and self._drop_claims_of_deleted_pages(False)
        if released or dropped:
            self._broadcast_claims()
        response: dict[str, Any] = {
            "rev": result.rev,
            "ids": {str(index): obj_id for index, obj_id in result.ids.items()},
            "applied": len(result.ops),
        }
        return message, response

    # ---- rolling a revision back (ADR 0016 A2)

    def revert(
        self,
        rev: int,
        *,
        author: str = "",
        note: str = "",
        allow_foreign: Collection[str] = (),
    ) -> dict[str, Any]:
        """Roll revision ``rev`` back as one new revision (``Document.revert_batch``).

        Returns ``{"rev", "reverted", "applied", "touched"}``: the new revision,
        the one it rolled back, how many inverse ops ran and the ids they
        touched per page. Refusals are ``RevertError`` and ``BatchError``
        (``foreign``); nothing is changed or broadcast then.

        Boards hear of it in one of two ways, never as a snapshot (a snapshot
        drops a stroke or text edit in progress and the device's undo history).
        A rollback that only takes away what its revision created (the usual
        agent batch) goes out as an ordinary ``batch`` of registered ops
        (``RevertResult.wire``: an ``erase``). Any other puts object states
        back, which no wire op can say (``apeSketch.revert``), so it goes out
        as one ``rollback`` message: for each page it changed, the objects it
        left in a new state, the ids it removed and the draw order
        (``revert.rollback_patch``), which a board applies in place like any
        remote change.
        """
        with self._lock:
            result = self.document.revert_batch(
                rev, author=author, note=note, allow_foreign=allow_foreign
            )
            # As for a batch, the actor's claims on the pages it changed end with
            # the commit (ADR 0016 §9).
            touched = {*result.revision.touched, *result.revision.pages}
            released = self.claim_store.release_committed(result.revision.author, touched)
            # A page op rolled back may take a page away: its claims end with it.
            dropped = bool(result.revision.pages) and self._drop_claims_of_deleted_pages(False)
            if result.wire is None:
                self._broadcast(
                    {
                        "type": "rollback",
                        "rev": result.rev,
                        "author": result.revision.author,
                        "note": result.revision.note,
                        "reverts": result.reverted,
                        "pages": list(result.patch),
                        # Pages it added, renamed, moved or took away (spec item 17).
                        **({"structure": list(result.structure)} if result.structure else {}),
                    }
                )
            else:
                self._broadcast(
                    {
                        "type": "batch",
                        "rev": result.rev,
                        "author": result.revision.author,
                        "note": result.revision.note,
                        "ops": [op_to_dict(op) for op in result.wire],
                    }
                )
            if released or dropped:
                self._broadcast_claims()
            response: dict[str, Any] = {
                "rev": result.rev,
                "reverted": result.reverted,
                "applied": len(result.ops),
                "touched": {
                    page_id: list(ids) for page_id, ids in result.revision.touched.items()
                },
            }
        self._notify_change()
        return response

    def revert_payload(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Apply a ``POST /api/revert`` body: ``{rev, author?, note?, allow_foreign?}``."""
        unknown = sorted(set(payload) - _REVERT_FIELDS)
        if unknown:
            raise BatchError(f"unknown revert field(s): {', '.join(unknown)}")
        rev: object = payload.get("rev")
        if not isinstance(rev, int) or isinstance(rev, bool):
            raise BatchError("rev must be an int: the revision to roll back")
        author: object = payload.get("author", "")
        note: object = payload.get("note", "")
        if not isinstance(author, str) or not isinstance(note, str):
            raise BatchError("author and note must be strings")
        if len(author) > AUTHOR_MAX:
            raise BatchError(f"author must be at most {AUTHOR_MAX} characters")
        allow_raw: object = payload.get("allow_foreign", [])
        if not isinstance(allow_raw, list):
            raise BatchError("allow_foreign must be a list of ids")
        allow_foreign: list[str] = []
        for item in cast("list[object]", allow_raw):
            if not isinstance(item, str):
                raise BatchError("allow_foreign must be a list of ids")
            allow_foreign.append(item)
        return self.revert(
            rev, author=author.strip(), note=note, allow_foreign=allow_foreign
        )

    # ---- the log and restoring a page (ADR 0016 A2, spec item 16)

    def restore(
        self,
        rev: int,
        *,
        page_id: str | None = None,
        author: str = "",
        note: str = "",
        allow_foreign: Collection[str] = (),
    ) -> dict[str, Any]:
        """Make a page look as it did after revision ``rev``, as one new revision.

        ``Document.restore_batch``; returns ``{"rev", "restored", "page",
        "applied", "touched"}``. Boards hear of it as a rollback: an ``erase``
        batch when the restore only takes away what was added since, else one
        ``rollback`` message the board applies in place (never a snapshot).
        """
        with self._lock:
            result = self.document.restore_batch(
                rev, page_id=page_id, author=author, note=note, allow_foreign=allow_foreign
            )
            touched = {*result.revision.touched, *result.revision.pages}
            released = self.claim_store.release_committed(result.revision.author, touched)
            if result.wire is None:
                self._broadcast(
                    {
                        "type": "rollback",
                        "rev": result.rev,
                        "author": result.revision.author,
                        "note": result.revision.note,
                        "reverts": result.reverted,
                        # A restore, not an undo: boards word it so.
                        "restore": True,
                        "pages": list(result.patch),
                    }
                )
                if released:
                    self._broadcast_claims()
            else:
                self._broadcast(
                    {
                        "type": "batch",
                        "rev": result.rev,
                        "author": result.revision.author,
                        "note": result.revision.note,
                        "ops": [op_to_dict(op) for op in result.wire],
                    }
                )
                if released:
                    self._broadcast_claims()
            response: dict[str, Any] = {
                "rev": result.rev,
                "restored": result.reverted,
                "page": result.revision.pages[0],
                "applied": len(result.ops),
                "touched": {
                    page_id: list(ids) for page_id, ids in result.revision.touched.items()
                },
            }
        self._notify_change()
        return response

    def restore_payload(self, payload: Mapping[str, Any]) -> dict[str, Any]:
        """Apply a ``POST /api/history/restore`` body: ``{rev, page?, author?, note?, ...}``."""
        unknown = sorted(set(payload) - _RESTORE_FIELDS)
        if unknown:
            raise BatchError(f"unknown restore field(s): {', '.join(unknown)}")
        rev: object = payload.get("rev")
        if not isinstance(rev, int) or isinstance(rev, bool):
            raise BatchError("rev must be an int: the revision to restore the page to")
        page: object = payload.get("page")
        if page is not None and (not isinstance(page, str) or not page):
            raise BatchError("page must be a page id")
        author: object = payload.get("author", "")
        note: object = payload.get("note", "")
        if not isinstance(author, str) or not isinstance(note, str):
            raise BatchError("author and note must be strings")
        if len(author) > AUTHOR_MAX:
            raise BatchError(f"author must be at most {AUTHOR_MAX} characters")
        allow_raw: object = payload.get("allow_foreign", [])
        if not isinstance(allow_raw, list):
            raise BatchError("allow_foreign must be a list of ids")
        allow_foreign: list[str] = []
        for item in cast("list[object]", allow_raw):
            if not isinstance(item, str):
                raise BatchError("allow_foreign must be a list of ids")
            allow_foreign.append(item)
        return self.restore(
            rev, page_id=page, author=author.strip(), note=note, allow_foreign=allow_foreign
        )

    def history(
        self, *, page_id: str | None = None, limit: int | None = None, before: int | None = None
    ) -> dict[str, Any]:
        """The recorded revisions newest first (``history_page``), with the session id."""
        out = self.document.history_page(
            page_id=page_id,
            limit=HISTORY_LIMIT_DEFAULT if limit is None else limit,
            before=before,
        )
        out["session_id"] = self.session_id
        return out

    def purge_history(self) -> dict[str, Any]:
        """Forget the board's history for good (``Document.purge_history``); the board stays.

        For a person only: the host refuses an agent (``POST /api/history/purge``).
        Boards hear ``history_purged`` and drop their own undo history, which
        holds the same erased objects. The caller saves at once, so the file
        loses them too.
        """
        with self._lock:
            gone = self.document.purge_history()
            revision = self.document.revision
            self._broadcast({"type": "history_purged", "rev": revision})
        self._notify_change()
        return {"purged": gone, "revision": revision, "session_id": self.session_id}

    # ---- claims (display only; ADR 0016 §9)

    def claim(
        self,
        actor: str,
        *,
        page_id: str | None = None,
        region: object,
        ttl: object = None,
        note: object = "",
    ) -> dict[str, Any]:
        """Show ``actor`` working in ``region`` of a page until the lease ends.

        Never enforced: nothing reads a claim but the agents and the board.
        Raises ``ClaimError`` for a bad region, lease or note.
        """
        with self._lock:
            pid = page_id if page_id is not None else self.document.active_page_id
            self.document.page(pid)  # an unknown page is refused, not claimed
            claim = self.claim_store.add(actor, page_id=pid, region=region, ttl=ttl, note=note)
            self._broadcast_claims()
            return claim.to_dict(time.monotonic())

    def release_claim(self, claim_id: object, actor: str) -> dict[str, Any]:
        """End one of ``actor``'s claims; ``ClaimError`` when unknown or another's."""
        with self._lock:
            claim = self.claim_store.release(claim_id, actor)
            self._broadcast_claims()
            return {"released": claim.claim_id}

    def claims(self, page_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            return self.claim_store.live(page_id)

    def _drop_claims_of_deleted_pages(self, broadcast: bool = True) -> bool:
        """End the claims on pages the board no longer has. Call with the write lock held.

        Cursors on those pages end too, and the boards hear of it at once.
        """
        pages = self.document.page_ids()
        if self.presence.keep_pages(pages):
            self._broadcast_presence()
        dropped = self.claim_store.keep_pages(pages)
        if dropped and broadcast:
            self._broadcast_claims()
        return dropped

    def _broadcast_claims(self) -> None:
        """Send every live claim to the listeners. Call with the write lock held."""
        self._broadcast({"type": "claims", "claims": self.claim_store.live()})

    # ---- presence (display only; spec item 15)

    def set_presence(
        self,
        actor: str,
        *,
        page_id: str | None = None,
        x: object,
        y: object,
        label: object = None,
        ttl: object = None,
    ) -> dict[str, Any]:
        """Show ``actor``'s cursor at ``(x, y)`` of a page until it lapses.

        Returns ``{"shown", "throttled", "expires_in"}``. A cursor sent within
        ``PRESENCE_MIN_INTERVAL`` of the last broadcast is kept but not sent at
        once (``throttled``): a one-shot timer sends it when the interval is
        over, unless another broadcast carries it first. Raises
        ``PresenceError`` for a bad point, label or lease.
        """
        with self._lock:
            pid = page_id if page_id is not None else self.document.active_page_id
            self.document.page(pid)  # an unknown page is refused, not shown
            cursor, send = self.presence.put(actor, page_id=pid, x=x, y=y, label=label, ttl=ttl)
            if send:
                self._broadcast_presence()
            else:
                self._schedule_presence_flush()
            return {
                "shown": True,
                "throttled": not send,
                "expires_in": cursor.to_dict(time.monotonic())["expires_in"],
            }

    def clear_presence(self, actor: str) -> dict[str, Any]:
        """End ``actor``'s cursor now (an agent that is done)."""
        with self._lock:
            had = self.presence.clear(actor)
            if had:
                self._broadcast_presence()
            return {"cleared": had}

    def presence_cursors(self, page_id: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            return self.presence.live(page_id)

    def presence_message(self) -> dict[str, Any]:
        """Every live cursor as a ``presence`` message (what a new client is sent)."""
        with self._lock:
            return {"type": "presence", "cursors": self.presence.live()}

    def _broadcast_presence(self) -> None:
        """Send every live cursor to the listeners. Call with the write lock held."""
        self._broadcast({"type": "presence", "cursors": self.presence.live()})
        self.presence.delivered()

    def _schedule_presence_flush(self) -> None:
        """Start the timer that sends a throttled position, unless one is running.

        Call with the write lock held. At most one timer per session, a daemon.
        """
        if self._presence_timer is not None:
            return
        wait = self.presence.due()
        if wait is None:
            return
        timer = threading.Timer(wait, self._flush_presence)
        timer.daemon = True
        self._presence_timer = timer
        timer.start()

    def _flush_presence(self) -> None:
        """The timer: broadcast the cursors if a kept position still waits."""
        with self._lock:
            self._presence_timer = None
            wait = self.presence.due()
            if wait is None:
                return
            if wait > 0:  # a later throttled position; its own turn comes
                self._schedule_presence_flush()
                return
            self._broadcast_presence()

    def _capture(self) -> tuple[DocumentSnapshot, str | None, str, list[dict[str, Any]]]:
        """The state a snapshot message is built from. Call under the write lock."""
        return (
            self.document.snapshot(),
            self.session_id,
            self.session_title,
            self.claim_store.live(),
        )

    @staticmethod
    def _build_snapshot(
        captured: tuple[DocumentSnapshot, str | None, str, list[dict[str, Any]]],
    ) -> dict[str, Any]:
        snapshot, session_id, title, claims = captured
        message: dict[str, Any] = {
            "type": "snapshot",
            "rev": snapshot.revision,
            # The board does not need the revision log; a saved file has it.
            "document": snapshot.to_dict(history=False),
            # Measured text bounds (spec 0.3); derived, never stored in the Document.
            "layout": pages_layout(snapshot.pages.values()),
            # "Working here" regions of agents (display only, spec 0.7).
            "claims": claims,
        }
        if session_id is not None:
            message["session"] = {"id": session_id, "title": title}
        return message

    def snapshot_message(self) -> dict[str, Any]:
        """A full snapshot. The write lock is held to copy the state, not to serialise it."""
        with self._lock:
            captured = self._capture()
        return self._build_snapshot(captured)

    def broadcast_snapshot(self) -> dict[str, Any]:
        with self._lock:
            message = self.snapshot_message()
            self._broadcast(message)
            return message

    def replace_document(
        self,
        document: Document,
        *,
        session_id: str | None = None,
        session_title: str = "Untitled",
    ) -> dict[str, Any]:
        """Swap the live Document and push a full snapshot to clients."""
        with self._lock:
            self.document = document
            self.session_id = session_id
            self.session_title = session_title.strip() or "Untitled"
            # A key names a batch on the board it was sent to; claims too.
            self._idempotent.clear()
            self.claim_store.clear()
            had_cursors = self.presence.clear_all()
            message = self.broadcast_snapshot()
            if had_cursors:
                self._broadcast_presence()
        self._wake()
        return message

    def bind_session(self, session_id: str | None, title: str = "Untitled") -> None:
        self.session_id = session_id
        self.session_title = title.strip() or "Untitled"

    def pair_info(self, *, host: str, port: int, scheme: str = "ws") -> dict[str, Any]:
        ws_url = f"{scheme}://{host}:{port}/ws?room={self.room_code}&token={self.token}"
        return {
            "room": self.room_code,
            "token": self.token,
            "ws": ws_url,
            "board": f"http://{host}:{port}/",
            "pair": f"http://{host}:{port}/pair",
        }

    def authorize(self, room: str, token: str) -> None:
        if room != self.room_code or token != self.token:
            raise DocumentError("invalid room or token")
