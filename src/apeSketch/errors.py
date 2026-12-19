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
