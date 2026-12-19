"""The ``view_suggestion`` kind: "look here", a region of a page offered to the person.

An agent (or a person) suggests where to look: a page, a region ``x, y, width,
height`` and a short reason. It is a Document object, so agents, history and
rollback see it, and the board draws it as a small chip. **Nothing here moves a
camera**: the camera is the client's (ADR 0006), no op or broadcast carries one,
and the board animates its own view only when the person clicks the chip or a
list entry. Dismissing a suggestion hides it for everyone; it stays in the
Document (``dismissed``), so history keeps it and a rollback can bring it back.

Export: a suggestion is working chrome, not drawing. It has no ``svg`` or
``pdf`` drawer and no ``drawn_bbox``, so it enters neither SVG, PNG nor PDF and
does not stretch ``fit="content"``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, ClassVar

from apeSketch.kinds._base import (
    BBox,
    KindSpec,
    ObjectKind,
    envelope_dict,
    parse_envelope,
    register_kind,
)

MAX_LABEL = 200
"""Longest label, in characters: a chip, not a paragraph."""


def _no_box(_obj: object) -> BBox | None:
    return None


@dataclass(slots=True)
class ViewSuggestionObject:
    """A region of the page worth looking at, with the reason."""

    KIND: ClassVar[ObjectKind] = "view_suggestion"

    suggestion_id: str
    x: float
    y: float
    width: float
    height: float
    label: str = ""
    author: str = ""
    created: float = 0.0
    dismissed: bool = False
    layer: str = "suggestions"
    locked: bool = False
    z: int = 0
    group_id: str | None = None

    @property
    def id(self) -> str:
        return self.suggestion_id

    @property
    def kind(self) -> ObjectKind:
        return self.KIND

    def copy(self) -> ViewSuggestionObject:
        """An independent copy."""
        return replace(self)

    def to_dict(self) -> dict[str, object]:
        return {
            **envelope_dict(self.suggestion_id, self.KIND, z=self.z, group_id=self.group_id),
            "suggestion_id": self.suggestion_id,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "label": self.label,
            "author": self.author,
            "created": self.created,
            "dismissed": self.dismissed,
            "layer": self.layer,
            "locked": self.locked,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ViewSuggestionObject:
        suggestion_id, z, group_id = parse_envelope(data, kind=cls.KIND, legacy_key="suggestion_id")
        numbers = [data.get(k, d) for k, d in (("x", 0.0), ("y", 0.0), ("width", 1.0),
                                                ("height", 1.0), ("created", 0.0))]
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in numbers):
            raise ValueError("view_suggestion x/y/width/height/created must be numbers")
        x, y, width, height, created = (float(v) for v in numbers)  # pyright: ignore[reportArgumentType]
        if width <= 0 or height <= 0:
            raise ValueError("view_suggestion width/height must be positive")
        label = data.get("label", "")
        author = data.get("author", "")
        layer = data.get("layer", "suggestions")
        dismissed = data.get("dismissed", False)
        locked = data.get("locked", False)
        if not isinstance(label, str) or not isinstance(author, str) or not isinstance(layer, str):
            raise ValueError("label/author/layer must be strings")
        if not isinstance(dismissed, bool) or not isinstance(locked, bool):
            raise ValueError("dismissed/locked must be bools")
        return cls(
            suggestion_id=suggestion_id,
            x=x,
            y=y,
            width=width,
            height=height,
            label=label[:MAX_LABEL],
            author=author,
            created=created,
            dismissed=dismissed,
            layer=layer or "suggestions",
            locked=locked,
            z=z,
            group_id=group_id,
        )


def view_suggestion_bbox(obj: ViewSuggestionObject) -> BBox:
    """The suggested region (hit regions, ``find(region=...)``, the agent's ``box``)."""
    return BBox.from_rect(obj.x, obj.y, obj.width, obj.height)


def view_suggestion_summary(obj: ViewSuggestionObject, layout: Mapping[str, Any]) -> dict[str, Any]:
    del layout
    return {
        "label": obj.label,
        "region": {"x": obj.x, "y": obj.y, "width": obj.width, "height": obj.height},
        "created": obj.created,
        "dismissed": obj.dismissed,
    }


VIEW_SUGGESTION = register_kind(
    KindSpec(
        name=ViewSuggestionObject.KIND,
        cls=ViewSuggestionObject,
        collection="view_suggestions",
        id_field="suggestion_id",
        from_dict=ViewSuggestionObject.from_dict,
        bbox=view_suggestion_bbox,
        drawn_bbox=_no_box,  # not drawing: never stretches fit="content"
        svg=None,
        pdf=None,
        summary=view_suggestion_summary,
        search_text=lambda obj: obj.label or None,
    )
)
