"""Document errors."""

from __future__ import annotations

from collections.abc import Iterable


class DocumentError(ValueError):
    """Invalid ink document state or Op."""


class BatchError(DocumentError):
    """A batch was refused and nothing was applied.

    ``index`` is the position in the batch of the op that failed (``None``
    when the batch as a whole is at fault). ``foreign`` lists the ids of
    other actors' objects an agent touched without naming them in
    ``allow_foreign``.
    """

    def __init__(
        self,
        message: str,
        *,
        index: int | None = None,
        foreign: Iterable[str] = (),
    ) -> None:
        super().__init__(message)
        self.index = index
        self.foreign: tuple[str, ...] = tuple(foreign)


class StaleError(DocumentError):
    """A batch's ``base_revision`` is behind a change to something it reads or writes.

    ``revision`` is the Document's current revision. ``changed`` lists the
    ids the batch touches that changed after its base; ``pages`` the pages it
    touches that changed as a whole (``clear_page``, ``set_background``).
    """

    def __init__(
        self,
        message: str,
        *,
        revision: int,
        changed: Iterable[str] = (),
        pages: Iterable[str] = (),
    ) -> None:
        super().__init__(message)
        self.revision = revision
        self.changed: tuple[str, ...] = tuple(changed)
        self.pages: tuple[str, ...] = tuple(pages)


class IdempotencyConflict(DocumentError):
    """An idempotency key was sent again with a different batch body."""

    def __init__(self, key: str) -> None:
        super().__init__(f"idempotency key {key!r} was already used for a different batch")
        self.key = key


class RenderUnavailableError(DocumentError):
    """A PNG or PDF export was asked for and the ``[render]`` extra is not installed."""


class RevertError(DocumentError):
    """A revision could not be rolled back and nothing was changed.

    ``reason`` says which rule refused it:

    ``unknown``
        No such revision in the log (never committed, live ink, or too old).
    ``no_records``
        The revision is in the log but its before and after records are gone
        (past the bounds of ``apeSketch.history``, or saved by an older version).
    ``reverted``
        The revision was already rolled back, by revision ``reverted_by``.
    ``conflict``
        A later revision changed something this one created, edited or erased,
        or what the rollback would bring back refers to something that no
        longer holds (a frame's child that is gone or in another frame, an end
        bound to an erased object: ``apeSketch.revert``, "References").
        ``changed`` names those ids (for a reference, the object referred to)
        and ``pages`` the pages whose background, name or place changed again;
        ``revision`` is the Document's current revision.
    """

    def __init__(
        self,
        message: str,
        *,
        reason: str,
        rev: int,
        revision: int,
        changed: Iterable[str] = (),
        pages: Iterable[str] = (),
        reverted_by: int | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.rev = rev
        self.revision = revision
        self.changed: tuple[str, ...] = tuple(changed)
        self.pages: tuple[str, ...] = tuple(pages)
        self.reverted_by = reverted_by
