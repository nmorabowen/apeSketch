"""View suggestion ops (spec item 19, ``kinds/viewsuggestion.py``): offer a region, dismiss it.

Neither op touches a camera: a suggestion is an object, and the board moves
its own view only when the person asks. ``add_view_suggestion`` stamps
``created`` when the op is read, so the op the host broadcasts carries it and
every board and a replay agree. Moving, erasing, locking and restacking are
the generic ops.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, ClassVar

from apeSketch.errors import DocumentError
from apeSketch.kinds.viewsuggestion import MAX_LABEL, ViewSuggestionObject
from apeSketch.ops._base import Footprint, finite, register, require_id, require_str
from apeSketch.types import Page


def _suggestion(page: Page, suggestion_id: str) -> ViewSuggestionObject:
    found = page.of_kind(ViewSuggestionObject).get(suggestion_id)
    if found is None:
        raise DocumentError(f"unknown view suggestion {suggestion_id!r}")
    return found


@register
@dataclass(frozen=True, slots=True)
class AddViewSuggestion:
    """Suggest a region of the page to look at, with a short reason."""

    kind: ClassVar[str] = "add_view_suggestion"
    footprint: ClassVar[Footprint] = Footprint(creates="suggestion_id")

    suggestion_id: str
    x: float
    y: float
    width: float
    height: float
    label: str = ""
    created: float = 0.0
    author: str = ""
    layer: str = "suggestions"
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "suggestion_id", require_id("suggestion_id", self.suggestion_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        object.__setattr__(self, "layer", self.layer.strip() or "suggestions")
        for name in ("x", "y", "width", "height", "created"):
            finite(name, getattr(self, name))
        if self.width <= 0 or self.height <= 0:
            raise DocumentError("view suggestion width/height must be positive")
        if len(self.label) > MAX_LABEL:
            raise DocumentError(f"view suggestion label is longer than {MAX_LABEL} characters")

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.kind,
            "suggestion_id": self.suggestion_id,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "label": self.label,
            "created": self.created,
            "author": self.author,
            "layer": self.layer,
            "page_id": self.page_id,
        }

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> AddViewSuggestion:
        label = data.get("label", "")
        author = data.get("author", "")
        layer = data.get("layer", "suggestions")
        if not isinstance(label, str) or not isinstance(author, str) or not isinstance(layer, str):
            raise DocumentError("label/author/layer must be strings")
        for key in ("x", "y", "width", "height"):
            if key not in data:
                raise DocumentError(f"add_view_suggestion needs {key}")
        created = data.get("created")
        return cls(
            suggestion_id=require_str(data, "suggestion_id"),
            x=finite("x", data["x"]),
            y=finite("y", data["y"]),
            width=finite("width", data["width"]),
            height=finite("height", data["height"]),
            label=label,
            created=finite("created", created) if created is not None else round(time.time(), 3),
            author=author,
            layer=layer,
            page_id=page_id,
        )

    def apply(self, page: Page) -> None:
        page.add(
            ViewSuggestionObject(
                suggestion_id=self.suggestion_id,
                x=self.x,
                y=self.y,
                width=self.width,
                height=self.height,
                label=self.label,
                author=self.author,
                created=self.created,
                layer=self.layer,
            )
        )


@register
@dataclass(frozen=True, slots=True)
class DismissViewSuggestion:
    """Hide a suggestion for everyone (``dismissed: false`` shows it again: the undo)."""

    kind: ClassVar[str] = "dismiss_view_suggestion"
    footprint: ClassVar[Footprint] = Footprint(targets=("suggestion_id",))

    suggestion_id: str
    dismissed: bool = True
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "suggestion_id", require_id("suggestion_id", self.suggestion_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.kind,
            "suggestion_id": self.suggestion_id,
            "dismissed": self.dismissed,
            "page_id": self.page_id,
        }

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> DismissViewSuggestion:
        dismissed = data.get("dismissed", True)
        if not isinstance(dismissed, bool):
            raise DocumentError("dismissed must be a bool")
        return cls(
            suggestion_id=require_str(data, "suggestion_id"), dismissed=dismissed, page_id=page_id
        )

    def apply(self, page: Page) -> None:
        _suggestion(page, self.suggestion_id).dismissed = self.dismissed
