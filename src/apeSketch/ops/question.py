"""Question ops (spec item 14): ask a question, change it, link answers, record a reading.

``add_question``
    Place a question card (``kinds/question.py``): a prompt (``content`` or
    rich ``blocks``, inline math included) over an answer zone. With no
    ``prompt_height`` the band is as tall as the prompt needs at the card's
    width, measured when the op is read, so the op every board receives
    carries the number; with no ``height`` the zone is ``DEFAULT_ZONE_HEIGHT``.
``set_question``
    Change the prompt, the card (``x``, ``y``, ``width``, ``height``), the
    band (``prompt_height``, which moves the zone's top), the style or the
    ``status``; absent fields stay.
``set_answer_of``
    Link strokes and text boxes to a question (``question_id``), or unlink
    them (``null``), by hand. The host links new ink and text itself
    (``Document._end_stroke`` / ``_add_text``, ``kinds.question.link_answer``).
``set_recognised_text``
    Store what an agent read in a stroke or a group of strokes: the same text
    on each. apeSketch recognises nothing itself; ``null`` clears it.

Moving, erasing, locking, grouping and framing a question are the generic ops
(``ops/structure.py``).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, ClassVar

from apeSketch import limits
from apeSketch.errors import DocumentError
from apeSketch.kinds import question as question_kind
from apeSketch.kinds.question import ANSWER_KINDS, STATUSES, QuestionObject, check_geometry
from apeSketch.kinds.stroke import Stroke
from apeSketch.kinds.text import check_run_color
from apeSketch.ops._base import Footprint, blocks_tuple, register, require_id, require_str
from apeSketch.types import Page, flatten_blocks, parse_blocks

RECOGNISED_TEXT_MAX = 10_000
"""Longest ``recognised_text``, in characters."""


def _number(data: dict[str, Any], key: str) -> float | None:
    if key not in data or data[key] is None:
        return None
    return limits.field(key, data[key])


def _color(value: object) -> str:
    try:
        return check_run_color(value)
    except ValueError as exc:
        raise DocumentError(str(exc).replace("run color", "question color")) from exc


def _status(value: object) -> str:
    if value not in STATUSES:
        raise DocumentError(f"question status must be one of {', '.join(STATUSES)}")
    return str(value)


def _blocks(blocks: tuple[dict[str, Any], ...] | None, content: str) -> list[Any]:
    try:
        return parse_blocks(list(blocks) if blocks is not None else None, content=content)
    except ValueError as exc:
        raise DocumentError(str(exc)) from exc


def _geometry(width: float, height: float, prompt_height: float, font_size: float) -> None:
    try:
        check_geometry(width, height, prompt_height, font_size)
    except ValueError as exc:
        raise DocumentError(str(exc)) from exc


def _question(page: Page, question_id: str) -> QuestionObject:
    found = page.of_kind(QuestionObject).get(question_id)
    if found is None:
        raise DocumentError(f"unknown question {question_id!r}")
    return found


def _ids(data: dict[str, Any], key: str = "ids") -> tuple[str, ...]:
    raw = data.get(key)
    if not isinstance(raw, list) or not raw:
        raise DocumentError(f"{key} must be a non-empty list of ids")
    out: list[str] = []
    for item in raw:  # pyright: ignore[reportUnknownVariableType]
        if not isinstance(item, str):
            raise DocumentError(f"{key} must hold strings")
        out.append(item)
    return tuple(out)


def _clean_ids(name: str, ids: tuple[str, ...]) -> tuple[str, ...]:
    cleaned = tuple(dict.fromkeys(require_id(name, oid) for oid in ids))
    if not cleaned:
        raise DocumentError(f"{name} must name at least one object")
    return cleaned


def _must_be_str(name: str, value: object) -> None:
    """Refuse a non-string field (an op built by hand, not from a payload)."""
    if not isinstance(value, str):
        raise DocumentError(f"{name} must be a string")


@register
@dataclass(frozen=True, slots=True)
class AddQuestion:
    """Place a question card on top of the z-order: the prompt band over the answer zone."""

    kind: ClassVar[str] = "add_question"
    footprint: ClassVar[Footprint] = Footprint(creates="question_id")

    question_id: str
    content: str
    x: float
    y: float
    width: float
    height: float
    prompt_height: float
    font_size: float = question_kind.DEFAULT_FONT_SIZE
    color: str = question_kind.DEFAULT_COLOR
    status: str = "open"
    author: str = ""
    layer: str = "questions"
    page_id: str = "p0"
    blocks: tuple[dict[str, Any], ...] | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "question_id", require_id("question_id", self.question_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        object.__setattr__(self, "layer", self.layer.strip() or "questions")
        _must_be_str("content", self.content)
        for name in ("x", "y", "width", "height", "prompt_height", "font_size"):
            limits.field(name, getattr(self, name))
        _geometry(self.width, self.height, self.prompt_height, self.font_size)
        object.__setattr__(self, "color", _color(self.color))
        object.__setattr__(self, "status", _status(self.status))
        _must_be_str("author", self.author)
        _blocks(self.blocks, self.content)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "op": self.kind,
            "question_id": self.question_id,
            "content": self.content,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "prompt_height": self.prompt_height,
            "font_size": self.font_size,
            "color": self.color,
            "status": self.status,
            "author": self.author,
            "layer": self.layer,
            "page_id": self.page_id,
        }
        if self.blocks is not None:
            payload["blocks"] = list(self.blocks)
        return payload

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> AddQuestion:
        content = data.get("content", "")
        author = data.get("author", "")
        layer = data.get("layer", "questions")
        if not isinstance(content, str):
            raise DocumentError("content must be a string")
        if not isinstance(author, str) or not isinstance(layer, str):
            raise DocumentError("author/layer must be strings")
        blocks = blocks_tuple(data)
        width = _number(data, "width")
        width = question_kind.DEFAULT_WIDTH if width is None else width
        font_size = _number(data, "font_size")
        font_size = question_kind.DEFAULT_FONT_SIZE if font_size is None else font_size
        prompt_height = _number(data, "prompt_height")
        if prompt_height is None:
            if width < question_kind.MIN_WIDTH:
                raise DocumentError(f"question width must be at least {question_kind.MIN_WIDTH:g}")
            if font_size <= 0:
                raise DocumentError("question font_size must be positive")
            prompt_height = question_kind.prompt_height_for(
                _blocks(blocks, content), width, font_size
            )
        height = _number(data, "height")
        if height is None:
            height = prompt_height + question_kind.DEFAULT_ZONE_HEIGHT
        return cls(
            question_id=require_str(data, "question_id"),
            content=content,
            x=_number(data, "x") or 0.0,
            y=_number(data, "y") or 0.0,
            width=width,
            height=height,
            prompt_height=prompt_height,
            font_size=font_size,
            color=data.get("color", question_kind.DEFAULT_COLOR),
            status=data.get("status", "open"),
            author=author,
            layer=layer,
            page_id=page_id,
            blocks=blocks,
        )

    def apply(self, page: Page) -> None:
        blocks = _blocks(self.blocks, self.content)
        page.add(
            QuestionObject(
                question_id=self.question_id,
                content=self.content if self.content else flatten_blocks(blocks),
                x=self.x,
                y=self.y,
                width=self.width,
                height=self.height,
                prompt_height=self.prompt_height,
                font_size=self.font_size,
                color=self.color,
                status=self.status,
                author=self.author,
                layer=self.layer,
                blocks=blocks,
            )
        )


_SET_FIELDS = ("x", "y", "width", "height", "prompt_height", "font_size", "color", "status")


@register
@dataclass(frozen=True, slots=True)
class SetQuestion:
    """Change a question's prompt, card, band, style or status; absent fields stay.

    The card must still leave a zone of ``MIN_ZONE`` below the band once the
    fields are applied, or the op is refused. Refused on a locked question.
    """

    kind: ClassVar[str] = "set_question"
    footprint: ClassVar[Footprint] = Footprint(targets=("question_id",))

    question_id: str
    content: str | None = None
    blocks: tuple[dict[str, Any], ...] | None = None
    x: float | None = None
    y: float | None = None
    width: float | None = None
    height: float | None = None
    prompt_height: float | None = None
    font_size: float | None = None
    color: str | None = None
    status: str | None = None
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "question_id", require_id("question_id", self.question_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        if self.content is not None:
            _must_be_str("content", self.content)
        for name in ("x", "y", "width", "height", "prompt_height", "font_size"):
            value = getattr(self, name)
            if value is not None:
                limits.field(name, value)
        if self.color is not None:
            object.__setattr__(self, "color", _color(self.color))
        if self.status is not None:
            object.__setattr__(self, "status", _status(self.status))
        if self.blocks is not None:
            _blocks(self.blocks, self.content or "")
        if self.content is None and self.blocks is None and all(
            getattr(self, name) is None for name in _SET_FIELDS
        ):
            raise DocumentError(
                "set_question needs content, blocks, x, y, width, height, prompt_height, "
                "font_size, color or status"
            )

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "op": self.kind,
            "question_id": self.question_id,
            "page_id": self.page_id,
        }
        if self.content is not None:
            payload["content"] = self.content
        if self.blocks is not None:
            payload["blocks"] = list(self.blocks)
        for name in _SET_FIELDS:
            value = getattr(self, name)
            if value is not None:
                payload[name] = value
        return payload

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> SetQuestion:
        content = data.get("content")
        if content is not None and not isinstance(content, str):
            raise DocumentError("content must be a string")
        color = data.get("color")
        status = data.get("status")
        return cls(
            question_id=require_str(data, "question_id"),
            content=content,
            blocks=blocks_tuple(data),
            x=_number(data, "x"),
            y=_number(data, "y"),
            width=_number(data, "width"),
            height=_number(data, "height"),
            prompt_height=_number(data, "prompt_height"),
            font_size=_number(data, "font_size"),
            color=color,
            status=status,
            page_id=page_id,
        )

    def apply(self, page: Page) -> None:
        question = _question(page, self.question_id)
        width = self.width if self.width is not None else question.width
        height = self.height if self.height is not None else question.height
        band = self.prompt_height if self.prompt_height is not None else question.prompt_height
        font_size = self.font_size if self.font_size is not None else question.font_size
        _geometry(width, height, band, font_size)
        if self.content is not None or self.blocks is not None:
            content = self.content or ""
            blocks = _blocks(self.blocks, content)
            question.blocks = blocks
            question.content = content if content else flatten_blocks(blocks)
        if self.x is not None:
            question.x = self.x
        if self.y is not None:
            question.y = self.y
        question.width = width
        question.height = height
        question.prompt_height = band
        question.font_size = font_size
        if self.color is not None:
            question.color = self.color
        if self.status is not None:
            question.status = self.status


@register
@dataclass(frozen=True, slots=True)
class SetAnswerOf:
    """Make strokes and text boxes answers of ``question_id``, or of nothing (``None``).

    Every id must be a stroke or a text box on the page, and ``question_id`` a
    question there, or nothing changes. Links ink to a question whatever its
    status. An agent needs ``allow_foreign`` for the person's ink, as for any
    edit of it.
    """

    kind: ClassVar[str] = "set_answer_of"
    footprint: ClassVar[Footprint] = Footprint(targets=("ids",), refs=("question_id",))

    ids: tuple[str, ...]
    question_id: str | None = None
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "ids", _clean_ids("ids", tuple(self.ids)))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        if self.question_id is not None:
            object.__setattr__(self, "question_id", require_id("question_id", self.question_id))

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.kind,
            "ids": list(self.ids),
            "question_id": self.question_id,
            "page_id": self.page_id,
        }

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> SetAnswerOf:
        if "question_id" not in data:
            raise DocumentError("set_answer_of needs question_id (an id, or null to unlink)")
        question_id = data.get("question_id")
        if question_id is not None and not isinstance(question_id, str):
            raise DocumentError("question_id must be a string or null")
        return cls(ids=_ids(data), question_id=question_id, page_id=page_id)

    def apply(self, page: Page) -> None:
        if self.question_id is not None:
            _question(page, self.question_id)
        targets: list[Any] = []
        for oid in self.ids:
            obj = page.get(oid)
            if obj is None:
                raise DocumentError(f"unknown object {oid!r} on page {page.page_id!r}")
            if obj.kind not in ANSWER_KINDS:
                raise DocumentError(
                    f"{obj.kind} {oid!r} cannot answer a question (strokes and text only)"
                )
            targets.append(obj)
        for obj in targets:
            obj.answer_of = self.question_id


@register
@dataclass(frozen=True, slots=True)
class SetRecognisedText:
    """Store ``text``, what an agent read, on each stroke of ``ids``; ``None`` clears it.

    apeSketch runs no recognition: the text is stored as written. Every id
    must be a stroke on the page, or nothing changes.
    """

    kind: ClassVar[str] = "set_recognised_text"
    footprint: ClassVar[Footprint] = Footprint(targets=("ids",))

    ids: tuple[str, ...]
    text: str | None = None
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "ids", _clean_ids("ids", tuple(self.ids)))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        if self.text is not None:
            _must_be_str("text", self.text)
            if len(self.text) > RECOGNISED_TEXT_MAX:
                raise DocumentError(
                    f"recognised text must be at most {RECOGNISED_TEXT_MAX} characters"
                )

    def to_dict(self) -> dict[str, Any]:
        return {"op": self.kind, "ids": list(self.ids), "text": self.text, "page_id": self.page_id}

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> SetRecognisedText:
        if "text" not in data:
            raise DocumentError("set_recognised_text needs text (a string, or null to clear)")
        text = data.get("text")
        if text is not None and not isinstance(text, str):
            raise DocumentError("text must be a string or null")
        return cls(ids=_ids(data), text=text, page_id=page_id)

    def apply(self, page: Page) -> None:
        strokes = page.of_kind(Stroke)
        found: list[Stroke] = []
        for oid in self.ids:
            stroke = strokes.get(oid)
            if stroke is None:
                raise DocumentError(f"unknown stroke {oid!r} on page {page.page_id!r}")
            found.append(stroke)
        for stroke in found:
            stroke.recognised_text = self.text
