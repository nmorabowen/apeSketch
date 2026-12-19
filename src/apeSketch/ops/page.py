"""Page ops: whole-page state changes."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar

from apeSketch import structure
from apeSketch.errors import DocumentError
from apeSketch.ops._base import Footprint, register, require_id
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
