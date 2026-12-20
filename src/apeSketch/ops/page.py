"""Page ops: whole-page state changes."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, ClassVar

from apeSketch import structure
from apeSketch.errors import DocumentError
from apeSketch.ops._base import (
    UNSAFE_ID_CHARS,
    Footprint,
    register,
    require_id,
    require_new_id,
)
from apeSketch.types import Page


@register
@dataclass(frozen=True, slots=True)
class ClearPage:
    """Erase every object on the page except the locked ones (owner decision, spec item 10).

    What stays: each locked object, and each child a locked frame holds (a
    locked frame's lock protects its membership). The rest goes, whoever drew
    it; an agent needs ``allow_foreign`` for every other actor's object that
    goes, not for what stays. The footprint names what goes (``expand``), and
    the page counts as changed as a whole.
    """

    kind: ClassVar[str] = "clear_page"
    footprint: ClassVar[Footprint] = Footprint(whole_page=True, every_object=True, erases=True)

    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))

    def expand(self, page: Page) -> tuple[str, ...]:
        keep = structure.kept_by_clear(page)
        return tuple(oid for oid in page.z_order if oid not in keep)

    def to_dict(self) -> dict[str, Any]:
        return {"op": self.kind, "page_id": self.page_id}

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> ClearPage:
        return cls(page_id=page_id)


@register
@dataclass(frozen=True, slots=True)
class SetBackground:
    kind: ClassVar[str] = "set_background"
    footprint: ClassVar[Footprint] = Footprint(whole_page=True)

    color: str
    page_id: str = "p0"

    def __post_init__(self) -> None:
        color = self.color.strip()
        if color == "":
            raise DocumentError("background color must be non-empty")
        object.__setattr__(self, "color", color)
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))

    def to_dict(self) -> dict[str, Any]:
        return {"op": self.kind, "color": self.color, "page_id": self.page_id}

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> SetBackground:
        color = data.get("color")
        if not isinstance(color, str):
            raise DocumentError("color must be a string")
        return cls(color=color, page_id=page_id)


# ------------------------------------------------------------ the pages of a board (spec item 17)

PAGE_ID_MAX = 64
"""Longest id a new page may take."""

PAGE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
"""What the id of a new page looks like: it goes in deep links and in the board's maps.

A page saved before the rule keeps its id (any non-empty string without
``/``): it loads, and every op may still name it.
"""

PAGE_NAME_MAX = 80
"""Longest page name, in characters. A name is one line."""

MAX_PAGES = 200
"""Most pages one board holds."""


def page_name(value: object) -> str:
    """A page name from the wire: a string of one line, at most ``PAGE_NAME_MAX`` characters.

    Control characters (but the line breaks, which refuse it) and
    bidirectional overrides are dropped: a name is shown in every board's page
    strip, and an override there would reverse the text after it
    (``static/pages.js`` ``cleanPageName`` drops the same).
    """
    if not isinstance(value, str):
        raise DocumentError("name must be a string")
    name = value.strip()
    if "\n" not in name and "\r" not in name:
        name = UNSAFE_ID_CHARS.sub("", name).strip()
    if "\n" in name or "\r" in name or len(name) > PAGE_NAME_MAX:
        raise DocumentError(f"name must be one line of at most {PAGE_NAME_MAX} characters")
    return name


def page_position(value: object) -> int:
    """A place in the page order, counted from 0; past the end means the end."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise DocumentError("position must be a non-negative integer")
    return min(value, MAX_PAGES)


def _explicit_page(data: dict[str, Any], page_id: str, kind: str) -> str:
    if "page_id" not in data:
        raise DocumentError(f"{kind} needs page_id")
    return page_id


@register
@dataclass(frozen=True, slots=True)
class AddPage:
    """Add an empty page ``page_id`` at ``position`` in the page order (``None``: the end).

    It takes the size and background of the board's default page (the
    Document's ``active_page_id``). Refused when ``page_id`` is a page already.
    Which page a device shows is the device's own (ADR 0006): nothing here
    moves anyone to the new page.
    """

    kind: ClassVar[str] = "add_page"
    footprint: ClassVar[Footprint] = Footprint(whole_page=True)

    page_id: str
    name: str = ""
    position: int | None = None

    def __post_init__(self) -> None:
        page_id = require_id("page_id", self.page_id)
        if PAGE_ID_RE.fullmatch(page_id) is None:
            raise DocumentError(
                f"page_id of a new page must be at most {PAGE_ID_MAX} letters, digits, _ or - "
                f"starting with a letter or digit (so without '/'), not {page_id!r}"
            )
        require_new_id("page_id", page_id)
        object.__setattr__(self, "page_id", page_id)
        object.__setattr__(self, "name", page_name(self.name))
        if self.position is not None:
            object.__setattr__(self, "position", page_position(self.position))

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"op": self.kind, "page_id": self.page_id, "name": self.name}
        if self.position is not None:
            out["position"] = self.position
        return out

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> AddPage:
        position: object = data.get("position")
        return cls(
            page_id=_explicit_page(data, page_id, cls.kind),
            name=page_name(data.get("name", "")),
            position=None if position is None else page_position(position),
        )


@register
@dataclass(frozen=True, slots=True)
class RenamePage:
    """Give page ``page_id`` the name ``name`` (``""``: no name)."""

    kind: ClassVar[str] = "rename_page"
    footprint: ClassVar[Footprint] = Footprint(whole_page=True)

    name: str
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        object.__setattr__(self, "name", page_name(self.name))

    def to_dict(self) -> dict[str, Any]:
        return {"op": self.kind, "page_id": self.page_id, "name": self.name}

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> RenamePage:
        return cls(name=page_name(data.get("name")), page_id=page_id)


@register
@dataclass(frozen=True, slots=True)
class MovePage:
    """Move page ``page_id`` to ``position`` in the page order (past the end: the end)."""

    kind: ClassVar[str] = "move_page"
    footprint: ClassVar[Footprint] = Footprint(whole_page=True)

    position: int
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        object.__setattr__(self, "position", page_position(self.position))

    def to_dict(self) -> dict[str, Any]:
        return {"op": self.kind, "page_id": self.page_id, "position": self.position}

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> MovePage:
        return cls(position=page_position(data.get("position")), page_id=page_id)


@register
@dataclass(frozen=True, slots=True)
class DeletePage:
    """Take page ``page_id`` off the board.

    Refused while the page holds objects, unless ``force``: then everything on
    it goes with it, as an erase would take it (a locked object refuses, and
    an agent needs ``allow_foreign`` for every object it did not create).
    Refused for the board's last page. A device showing the page moves to
    another one; the Document's default page moves to the page that takes its
    place. Rolled back like any revision (``revert_batch``): the page comes
    back where it was, with its name, background and objects.
    """

    kind: ClassVar[str] = "delete_page"
    footprint: ClassVar[Footprint] = Footprint(whole_page=True, every_object=True, erases=True)

    page_id: str
    force: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))

    def expand(self, page: Page) -> tuple[str, ...]:
        # Without force nothing is erased: the op refuses a page that holds anything.
        return tuple(page.z_order) if self.force else ()

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"op": self.kind, "page_id": self.page_id}
        if self.force:
            out["force"] = True
        return out

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> DeletePage:
        force: object = data.get("force", False)
        if not isinstance(force, bool):
            raise DocumentError("force must be a boolean")
        return cls(page_id=_explicit_page(data, page_id, cls.kind), force=force)


PAGE_OPS: tuple[type, ...] = (AddPage, RenamePage, MovePage, DeletePage)
"""Ops that change the pages of a board rather than what is on one."""
