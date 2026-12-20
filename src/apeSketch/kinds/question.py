"""The ``question`` kind: a prompt and an answer zone the person writes in (spec item 14).

A question is one card, ``x, y, width, height``. Its top ``prompt_height`` is
the **prompt band**: rich blocks (paragraphs, lists, inline math), laid out as
a text box in the band less ``PAD`` on each side. The rest of the card, below
the band, is the **answer zone**: :meth:`QuestionObject.zone`. The zone is a
rectangle on the page derived from stored numbers only (no text layout), so
the host and the board find the same zone for the same object.

**Answers.** A stroke or a text box is an answer when its ``answer_of`` names
the question. The host links one as part of the revision that makes it
(:func:`link_answer`): when a person's stroke ends (``end_stroke``) or a
person's text box is added (``add_text`` without an ``answer_of``) with its
centre inside the zone of an ``open`` question on the same page. The centre is
the middle of the stroke's points' box (its line width aside, so padding cannot
move it) or of the text's stored box; the zone's edges count as inside. When
zones overlap, the question highest in the z-order wins. An agent's own ink and
text are never linked by the rule (it links with ``set_answer_of``).

Links change only there and through ``set_answer_of``: moving an answer out of
the zone does not unlink it, moving one in does not link it, and erasing the
question leaves its answers' ``answer_of`` in place (no answer is reported for
a question that is not on the page; bringing the question back brings the
links back). So an agent may not ask a new question under an id such links
still name (``Document._refuse_question_rules``): it would take the old
answers. A locked question still takes answers: the lock keeps the card
from changing, and linking changes the answer, not the card.

A text box counts as an answer only once it holds text (:func:`counts_as_answer`):
the empty box a click in the zone makes answers nothing yet.

``answer_of`` sent on a new stroke or text box (``Document._answer_target``):
an agent's must name an open question on the same page, and one the agent
asked unless ``allow_foreign`` names it (questions are for the person); a
person's board sends it on undo and on the eraser's pieces of an answer, and
it is kept while the question is on the page, dropped otherwise.

``status`` is ``open`` (taking answers) or ``answered`` (the asker, or the
person, closed it: ink in the zone is no longer linked). The card shows its
answers whatever its status.

The card keeps the page it is on (``KindSpec.attach``, as connectors do) so its
drawing and agent summary can list its answers.

Board mirror: ``host/static/kinds/question.js`` (``linkAnswer``), the same rule.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, ClassVar

from apeSketch.kinds._base import (
    BBox,
    KindSpec,
    ObjectKind,
    envelope_dict,
    parse_envelope,
    register_kind,
)
from apeSketch.kinds._render import PdfOut, SvgOut, num, pdf_font_name, rgb, xml_escape
from apeSketch.kinds.text import TextBlock, TextObject, flatten_blocks, parse_blocks

STATUSES = ("open", "answered")
"""``open``: ink and text in the zone become answers. ``answered``: closed to new ones."""

PAD = 6.0
"""Inset of the prompt's text box in the band, and of the zone's dashed outline."""
DEFAULT_WIDTH = 480.0
DEFAULT_ZONE_HEIGHT = 200.0
"""The zone's height when ``add_question`` gives no ``height``."""
DEFAULT_FONT_SIZE = 22.0
DEFAULT_COLOR = "#111111"
MIN_WIDTH = 40.0
MIN_PROMPT = 16.0
MIN_ZONE = 20.0

OPEN_COLOR = "#2b5c8a"
"""Border and labels of an open question."""
ANSWERED_COLOR = "#2f7d4f"
"""Border and labels of a question closed as answered."""
BAND_OPACITY = 0.10
LABEL_SIZE = 13.0
HINT = "Write or type your answer here"

ANSWER_KINDS = ("stroke", "text")
"""The kinds that can answer a question."""


@dataclass(slots=True)
class QuestionObject:
    """A question card: the prompt band on top, the answer zone below it."""

    KIND: ClassVar[ObjectKind] = "question"

    question_id: str
    content: str
    x: float
    y: float
    width: float
    height: float
    prompt_height: float
    font_size: float = DEFAULT_FONT_SIZE
    color: str = DEFAULT_COLOR
    status: str = "open"
    author: str = ""
    layer: str = "questions"
    locked: bool = False
    blocks: list[TextBlock] = field(default_factory=list[TextBlock])
    z: int = 0
    group_id: str | None = None
    page: Any = field(default=None, compare=False, repr=False)
    """The page the card is on (``KindSpec.attach``): where its answers are read."""

    def __post_init__(self) -> None:
        if not self.blocks:
            self.blocks = parse_blocks(None, content=self.content)

    @property
    def id(self) -> str:
        return self.question_id

    @property
    def kind(self) -> ObjectKind:
        return self.KIND

    def copy(self) -> QuestionObject:
        """An independent copy (blocks included); the page is set again where it lands."""
        return replace(self, blocks=[block.copy() for block in self.blocks])

    def zone(self) -> tuple[float, float, float, float]:
        """The answer zone ``(x, y, width, height)``: the card below the prompt band."""
        return (self.x, self.y + self.prompt_height, self.width, self.height - self.prompt_height)

    def prompt_box(self) -> tuple[float, float, float, float]:
        """The text box the prompt is laid out in: the band less ``PAD`` on each side."""
        return (
            self.x + PAD,
            self.y + PAD,
            max(1.0, self.width - 2 * PAD),
            max(1.0, self.prompt_height - 2 * PAD),
        )

    def to_dict(self) -> dict[str, object]:
        return {
            **envelope_dict(self.question_id, self.KIND, z=self.z, group_id=self.group_id),
            "question_id": self.question_id,
            "content": self.content,
            "blocks": [block.to_dict() for block in self.blocks],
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
            "locked": self.locked,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> QuestionObject:
        question_id, z, group_id = parse_envelope(data, kind=cls.KIND, legacy_key="question_id")
        content = data.get("content", "")
        if not isinstance(content, str):
            raise ValueError("question content must be a string")
        numbers = {
            name: data.get(name, default)
            for name, default in (
                ("x", 0.0),
                ("y", 0.0),
                ("width", DEFAULT_WIDTH),
                ("height", 0.0),
                ("prompt_height", 0.0),
                ("font_size", DEFAULT_FONT_SIZE),
            )
        }
        for name, value in numbers.items():
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"question {name} must be a number")
        color = data.get("color", DEFAULT_COLOR)
        status = data.get("status", "open")
        author = data.get("author", "")
        layer = data.get("layer", "questions")
        locked = data.get("locked", False)
        if not isinstance(color, str) or color.strip() == "":
            raise ValueError("question color must be a non-empty string")
        if status not in STATUSES:
            raise ValueError(f"question status must be one of {', '.join(STATUSES)}")
        if not isinstance(author, str) or not isinstance(layer, str):
            raise ValueError("author/layer must be strings")
        if not isinstance(locked, bool):
            raise ValueError("locked must be a bool")
        blocks = parse_blocks(data.get("blocks"), content=content)
        geometry = {name: float(value) for name, value in numbers.items()}  # pyright: ignore[reportArgumentType]
        check_geometry(
            geometry["width"], geometry["height"], geometry["prompt_height"], geometry["font_size"]
        )
        return cls(
            question_id=question_id,
            content=content if content else flatten_blocks(blocks),
            x=geometry["x"],
            y=geometry["y"],
            width=geometry["width"],
            height=geometry["height"],
            prompt_height=geometry["prompt_height"],
            font_size=geometry["font_size"],
            color=color.strip(),
            status=str(status),
            author=author,
            layer=layer or "questions",
            locked=locked,
            blocks=blocks,
            z=z,
            group_id=group_id,
        )


def check_geometry(width: float, height: float, prompt_height: float, font_size: float) -> None:
    """Refuse (``ValueError``) a card too narrow, a band too short or a zone too small."""
    if width < MIN_WIDTH:
        raise ValueError(f"question width must be at least {MIN_WIDTH:g}")
    if font_size <= 0:
        raise ValueError("question font_size must be positive")
    if prompt_height < MIN_PROMPT:
        raise ValueError(f"question prompt_height must be at least {MIN_PROMPT:g}")
    if height - prompt_height < MIN_ZONE:
        raise ValueError(
            f"question height must leave an answer zone of at least {MIN_ZONE:g} "
            "below the prompt (height - prompt_height)"
        )


# ---------------------------------------------------------------- answers


def answer_point(obj: Any) -> tuple[float, float] | None:
    """Where an answer candidate is judged: the centre of its points' box, or of its box.

    ``None`` for a kind that cannot answer, or a stroke with no points.
    """
    kind = getattr(obj, "kind", None)
    if kind == "stroke":
        points = obj.points
        if not points:
            return None
        xs = [p.x for p in points]
        ys = [p.y for p in points]
        return ((min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2)
    if kind == "text":
        return (obj.x + obj.width / 2, obj.y + obj.height / 2)
    return None


def zone_contains(question: QuestionObject, x: float, y: float) -> bool:
    """Whether ``(x, y)`` lies in the question's answer zone, its edges included."""
    zx, zy, zw, zh = question.zone()
    return zx <= x <= zx + zw and zy <= y <= zy + zh


def question_at(page: Any, x: float, y: float) -> QuestionObject | None:
    """The open question whose zone holds ``(x, y)``, the highest in the z-order; else ``None``."""
    questions: Mapping[str, QuestionObject] = page.by_kind.get(QuestionObject.KIND, {})
    found = [
        q for q in questions.values() if q.status == "open" and zone_contains(q, x, y)
    ]
    if not found:
        return None
    if len(found) == 1:
        return found[0]
    order = {oid: n for n, oid in enumerate(page.z_order)}
    return max(found, key=lambda q: order.get(q.question_id, -1))


def link_answer(page: Any, obj: Any) -> str | None:
    """Link a person's new stroke or text box to the open question it was written in.

    Sets ``obj.answer_of`` and returns the question id, or returns ``None`` and
    changes nothing: ``obj`` already answers something, is an agent's, cannot
    answer, or its centre is in no open zone (:func:`question_at`).
    """
    if getattr(obj, "answer_of", None) is not None:
        return None
    if str(getattr(obj, "author", "")).startswith("agent:"):
        return None
    point = answer_point(obj)
    if point is None:
        return None
    question = question_at(page, *point)
    if question is None:
        return None
    obj.answer_of = question.question_id
    return question.question_id


def counts_as_answer(obj: Any) -> bool:
    """Whether a linked stroke or text box counts as an answer: a text box once it holds text.

    A person who clicks in a zone gets an empty text box linked to the
    question; it answers nothing until they type in it (and stops when they
    empty it again). The link itself stays.
    """
    if getattr(obj, "kind", None) == "text":
        return str(getattr(obj, "content", "")).strip() != ""
    return True


def linked_to(page: Any, question_id: str) -> bool:
    """Whether any stroke or text box on ``page`` names ``question_id`` in ``answer_of``."""
    return any(
        getattr(obj, "answer_of", None) == question_id
        for kind in ANSWER_KINDS
        for obj in page.by_kind.get(kind, {}).values()
    )


def answers_of(page: Any, question_id: str) -> list[Any]:
    """The objects on ``page`` that answer ``question_id``, bottom of the z-order first.

    An empty text box linked to it is not one yet (:func:`counts_as_answer`).
    """
    if page is None:
        return []
    found: dict[str, Any] = {}
    for kind in ANSWER_KINDS:
        for oid, obj in page.by_kind.get(kind, {}).items():
            if getattr(obj, "answer_of", None) == question_id and counts_as_answer(obj):
                found[oid] = obj
    if len(found) < 2:
        return list(found.values())
    return [found[oid] for oid in page.z_order if oid in found]


# ---------------------------------------------------------------- boxes and layout


def question_bbox(question: QuestionObject) -> BBox:
    """The card."""
    return BBox.from_rect(question.x, question.y, question.width, question.height)


def prompt_text(question: QuestionObject) -> TextObject:
    """The prompt as the text box it is laid out and drawn as."""
    x, y, width, height = question.prompt_box()
    return TextObject(
        text_id=question.question_id,
        content=question.content,
        x=x,
        y=y,
        width=width,
        height=height,
        font_size=question.font_size,
        color=question.color,
        blocks=question.blocks,
    )


def prompt_height_for(blocks: Sequence[TextBlock], width: float, font_size: float) -> float:
    """The band height that holds ``blocks`` in a card ``width`` wide: what ``add_question``
    gives a question that names no ``prompt_height`` (rounded up to 1/100 px)."""
    import math

    from apeSketch.textlayout import layout_blocks

    inner = max(1.0, width - 2 * PAD)
    laid = layout_blocks(list(blocks), width=inner, font_size=font_size)
    return max(MIN_PROMPT, math.ceil((laid.text_height + 2 * PAD) * 100) / 100)


def layout_entry(question: QuestionObject) -> dict[str, object]:
    """The card's ``layout`` entry: the prompt's lines, the band height it needs, overflow."""
    from apeSketch.textlayout import layout_text

    text = prompt_text(question)
    laid = layout_text(text)
    entry: dict[str, object] = {
        "bbox": question_bbox(question).to_dict(),
        "lines": max(1, len(laid.lines)),
        "content_height": laid.text_height + 2 * PAD,
        "overflow": laid.text_height > text.height or laid.text_width > text.width,
    }
    if laid.missing:
        entry["missing"] = [f"U+{ord(ch):04X}" for ch in laid.missing]
    return entry


def _accent(question: QuestionObject) -> str:
    return ANSWERED_COLOR if question.status == "answered" else OPEN_COLOR


def card_label(question: QuestionObject) -> str | None:
    """The zone's label: ``Answered``, the number of answers, or the hint; ``None`` for none."""
    count = len(answers_of(question.page, question.question_id))
    if question.status == "answered":
        return "Answered" if not count else f"Answered ({count})"
    if count:
        return "1 answer" if count == 1 else f"{count} answers"
    return HINT if question.page is not None else None


# ---------------------------------------------------------------- drawing


def _label_svg(text: str, x: float, y: float, color: str, out: SvgOut) -> list[str]:
    from apeSketch.textlayout import FONT_STACK, font_segments, measure_text

    css_family = ", ".join(f"'{name}'" for name in FONT_STACK)
    css_fallback_first = ", ".join(f"'{name}'" for name in reversed(FONT_STACK))
    parts: list[str] = []
    for name, segment in font_segments(text, italic=True):
        out.fonts.add(name)
        family = css_family if name.startswith("Archivo") else css_fallback_first
        parts.append(
            f'<text x="{num(x)}" y="{num(y)}" fill="{xml_escape(color)}" '
            f'font-size="{num(LABEL_SIZE)}" font-weight="400" font-style="italic" '
            f'font-family="{family}" font-kerning="none">{xml_escape(segment)}</text>'
        )
        x += measure_text(segment, font_size=LABEL_SIZE, italic=True)
    return parts


def _zone_outline(question: QuestionObject) -> tuple[float, float, float, float] | None:
    zx, zy, zw, zh = question.zone()
    if zw <= 4 * PAD or zh <= 4 * PAD:
        return None
    return (zx + PAD, zy + PAD, zw - 2 * PAD, zh - 2 * PAD)


def question_svg(question: QuestionObject, out: SvgOut) -> None:
    """The card, its band, the prompt (as a text box), the dashed zone and its label."""
    from apeSketch.kinds.text import lines_svg
    from apeSketch.textlayout import draw_lines

    accent = _accent(question)
    qid = xml_escape(question.question_id)
    x, y, w, h = question.x, question.y, question.width, question.height
    band = question.prompt_height
    parts = [
        f'<g data-question-id="{qid}" data-status="{question.status}">',
        f'<rect x="{num(x)}" y="{num(y)}" width="{num(w)}" height="{num(h)}" '
        f'fill="#ffffff" stroke="{accent}" stroke-width="2"/>',
        f'<rect x="{num(x)}" y="{num(y)}" width="{num(w)}" height="{num(band)}" '
        f'fill="{accent}" fill-opacity="{BAND_OPACITY}" stroke="none"/>',
        f'<line x1="{num(x)}" y1="{num(y + band)}" x2="{num(x + w)}" y2="{num(y + band)}" '
        f'stroke="{accent}" stroke-width="1.5"/>',
    ]
    outline = _zone_outline(question)
    if outline is not None:
        ox, oy, ow, oh = outline
        parts.append(
            f'<rect x="{num(ox)}" y="{num(oy)}" width="{num(ow)}" height="{num(oh)}" '
            f'fill="none" stroke="{accent}" stroke-width="1" stroke-opacity="0.55" '
            f'stroke-dasharray="6 4"/>'
        )
        label = card_label(question)
        if label:
            parts.extend(_label_svg(label, ox + PAD, oy + PAD + LABEL_SIZE * 0.9, accent, out))
    text = prompt_text(question)
    body = lines_svg(draw_lines(text), out)
    if body:
        clip = f"ape-clip-{out.take_clip()}"
        parts.append(
            f'<clipPath id="{clip}"><rect x="{num(text.x)}" y="{num(text.y)}" '
            f'width="{num(text.width)}" height="{num(text.height)}"/></clipPath>'
        )
        parts.append(f'<g clip-path="url(#{clip})">')
        parts.extend(body)
        parts.append("</g>")
    parts.append("</g>")
    out.parts.extend(parts)


def question_pdf(question: QuestionObject, out: PdfOut) -> None:
    from apeSketch.kinds.text import lines_pdf
    from apeSketch.textlayout import draw_lines, font_segments

    pdf = out.pdf
    accent = rgb(_accent(question))
    x, y, w, h = question.x, question.y, question.width, question.height
    band = question.prompt_height
    pdf.saveState()
    pdf.setStrokeColorRGB(*accent)
    pdf.setFillColorRGB(1, 1, 1)
    pdf.setLineWidth(2)
    pdf.rect(x, y, w, h, stroke=1, fill=1)
    r, g, b = accent
    # The band's tint over white, without needing transparency.
    pdf.setFillColorRGB(
        1 - BAND_OPACITY * (1 - r), 1 - BAND_OPACITY * (1 - g), 1 - BAND_OPACITY * (1 - b)
    )
    pdf.rect(x + 1, y + 1, w - 2, band - 1, stroke=0, fill=1)
    pdf.setLineWidth(1.5)
    pdf.line(x, y + band, x + w, y + band)
    outline = _zone_outline(question)
    if outline is not None:
        ox, oy, ow, oh = outline
        pdf.setLineWidth(1)
        pdf.setDash([6, 4])
        pdf.rect(ox, oy, ow, oh, stroke=1, fill=0)
        pdf.setDash([])
        label = card_label(question)
        if label:
            pdf.setFillColorRGB(*accent)
            lx = ox + PAD
            baseline = oy + PAD + LABEL_SIZE * 0.9
            for name, segment in font_segments(label, italic=True):
                reg = pdf_font_name(name)
                pdf.saveState()
                pdf.translate(lx, baseline)
                pdf.scale(1, -1)
                pdf.setFont(reg, LABEL_SIZE)
                pdf.drawString(0, 0, segment)
                pdf.restoreState()
                lx += pdf.stringWidth(segment, reg, LABEL_SIZE)
    text = prompt_text(question)
    lines = draw_lines(text)
    if lines:
        clip = pdf.beginPath()
        clip.rect(text.x, text.y, text.width, text.height)
        pdf.clipPath(clip, stroke=0, fill=0)
        lines_pdf(lines, pdf)
    pdf.restoreState()


# ---------------------------------------------------------------- agents


def _box_dict(rect: tuple[float, float, float, float]) -> dict[str, float]:
    x, y, width, height = rect
    return {"x": x, "y": y, "width": width, "height": height}


def answer_region(question: QuestionObject, answers: Sequence[Any]) -> dict[str, float]:
    """The zone grown to hold every answer's box: the region to render to read them."""
    from apeSketch.geometry import bbox

    zx, zy, zw, zh = question.zone()
    region = BBox.from_rect(zx, zy, zw, zh)
    for obj in answers:
        box = bbox(obj)
        if box is not None:
            region = region.union(box)
    return region.to_dict()


def question_summary(question: QuestionObject, layout: Mapping[str, Any]) -> dict[str, Any]:
    """The prompt, status, card and zone, and the answers on the page now."""
    answers = answers_of(question.page, question.question_id)
    out: dict[str, Any] = {
        "content": question.content,
        "status": question.status,
        "box": _box_dict((question.x, question.y, question.width, question.height)),
        "prompt_height": question.prompt_height,
        "zone": _box_dict(question.zone()),
        "font_size": question.font_size,
        "answered": bool(answers),
        "answers": [obj.id for obj in answers],
        "answer_region": answer_region(question, answers),
        "lines": layout.get("lines"),
        "overflow": layout.get("overflow"),
    }
    if "missing" in layout:
        out["missing"] = layout["missing"]
    return out


def question_text(question: QuestionObject) -> str:
    return question.content


def question_attach(question: QuestionObject, page: Any) -> None:
    question.page = page


QUESTION = register_kind(
    KindSpec(
        name=QuestionObject.KIND,
        cls=QuestionObject,
        collection="questions",
        id_field="question_id",
        from_dict=QuestionObject.from_dict,
        bbox=question_bbox,
        svg=question_svg,
        pdf=question_pdf,
        summary=question_summary,
        search_text=question_text,
        layout=layout_entry,
        attach=question_attach,
    )
)
