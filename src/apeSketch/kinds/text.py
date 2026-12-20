"""The ``text`` kind: a text box of rich blocks (paragraphs, lists) of styled runs.

Its export renderers and its drawn box need the text layout
(``apeSketch.textlayout``), which sits above ``types`` and imports this module.
They import it when they run, never at the top of this module.
"""

from __future__ import annotations

import re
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

# A run's colour reaches the board's text editor as a CSS value, so only plain
# colour syntax gets in: #hex (3, 4, 6 or 8 digits), a CSS colour name, or
# rgb()/rgba()/hsl()/hsla() of numbers. Nothing that could close a quote or
# start markup (review finding 7).
RUN_COLOR_RE = re.compile(
    r"(?:#(?:[0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})"
    r"|[a-zA-Z]{3,32}"
    r"|(?:rgba?|hsla?)\(\s*[-+0-9.,%/\sdeg]{1,64}\))"
)


def check_run_color(value: object) -> str:
    """A run's colour, stripped; refuses anything but plain colour syntax."""
    if not isinstance(value, str) or not RUN_COLOR_RE.fullmatch(value.strip()):
        raise ValueError(
            "run color must be #hex, a colour name or rgb()/hsl() of numbers"
        )
    return value.strip()


@dataclass(slots=True)
class TextRun:
    """Styled span inside a text block. Missing fields inherit box defaults.

    ``math`` true makes the run inline math (spec item 11): ``text`` is then a
    Typst math source (what goes between the dollars of ``$...$``), laid out as
    one unbreakable part the size of its render (``apeSketch.mathrender``) and
    drawn from it; ``bold`` and ``italic`` do not apply. Without the ``[math]``
    extra, or for a source that does not render, it is laid out and drawn as
    its source text.
    """

    text: str
    font_size: float | None = None
    bold: bool | None = None
    italic: bool | None = None
    color: str | None = None
    math: bool | None = None

    def to_dict(self) -> dict[str, object]:
        payload: dict[str, object] = {"text": self.text}
        if self.font_size is not None:
            payload["font_size"] = self.font_size
        if self.bold is not None:
            payload["bold"] = self.bold
        if self.italic is not None:
            payload["italic"] = self.italic
        if self.color is not None:
            payload["color"] = self.color
        if self.math:
            payload["math"] = True
        return payload

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> TextRun:
        text = data.get("text", "")
        if not isinstance(text, str):
            raise ValueError("run text must be a string")
        font_size = data.get("font_size")
        bold = data.get("bold")
        italic = data.get("italic")
        color = data.get("color")
        fs: float | None
        if font_size is None:
            fs = None
        elif isinstance(font_size, (int, float)) and float(font_size) > 0:
            fs = float(font_size)
        else:
            raise ValueError("run font_size must be a positive number")
        if bold is not None and not isinstance(bold, bool):
            raise ValueError("run bold must be a bool")
        if italic is not None and not isinstance(italic, bool):
            raise ValueError("run italic must be a bool")
        if color is not None:
            color = check_run_color(color)
        math = data.get("math")
        if math is not None and not isinstance(math, bool):
            raise ValueError("run math must be a bool")
        return cls(
            text=text,
            font_size=fs,
            bold=bold if isinstance(bold, bool) else None,
            italic=italic if isinstance(italic, bool) else None,
            color=color if isinstance(color, str) else None,
            math=True if math else None,
        )


@dataclass(slots=True)
class TextBlock:
    """One paragraph or list item inside a text box."""

    kind: str = "p"  # p | ul | ol
    indent: int = 0
    runs: list[TextRun] = field(default_factory=list[TextRun])

    def copy(self) -> TextBlock:
        """An independent copy, runs included."""
        return replace(self, runs=[replace(run) for run in self.runs])

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "indent": self.indent,
            "runs": [run.to_dict() for run in self.runs],
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> TextBlock:
        kind = data.get("kind", "p")
        indent = data.get("indent", 0)
        runs_raw = data.get("runs", [])
        if not isinstance(kind, str) or kind not in {"p", "ul", "ol"}:
            raise ValueError("block kind must be p, ul, or ol")
        if not isinstance(indent, int) or indent < 0 or indent > 6:
            raise ValueError("block indent must be an int 0..6")
        if not isinstance(runs_raw, list):
            raise ValueError("block runs must be a list")
        runs: list[TextRun] = []
        for item in runs_raw:
            if not isinstance(item, dict):
                raise ValueError("each run must be an object")
            runs.append(TextRun.from_dict({str(k): v for k, v in item.items()}))
        if not runs:
            runs = [TextRun(text="")]
        return cls(kind=kind, indent=indent, runs=runs)


def blocks_from_plain_content(content: str) -> list[TextBlock]:
    """Legacy plain content → one paragraph block per line."""
    lines = content.split("\n") if content else [""]
    return [TextBlock(kind="p", indent=0, runs=[TextRun(text=line)]) for line in lines]


def run_plain(run: TextRun) -> str:
    """A run as plain text: its text, or ``$source$`` for inline math."""
    return f"${run.text}$" if run.math else run.text


def math_sources(blocks: Sequence[TextBlock]) -> list[str]:
    """The source of every inline-math run in ``blocks``, in order."""
    return [run.text for block in blocks for run in block.runs if run.math]


def flatten_blocks(blocks: list[TextBlock]) -> str:
    lines: list[str] = []
    for block in blocks:
        lines.append("".join(run_plain(run) for run in block.runs))
    return "\n".join(lines)


def parse_blocks(raw: object | None, *, content: str = "") -> list[TextBlock]:
    if raw is None:
        return blocks_from_plain_content(content)
    if not isinstance(raw, list):
        raise ValueError("blocks must be a list")
    if not raw:
        return blocks_from_plain_content(content)
    blocks: list[TextBlock] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("each block must be an object")
        blocks.append(TextBlock.from_dict({str(k): v for k, v in item.items()}))
    return blocks


@dataclass(slots=True)
class TextObject:
    """Text box on the page: geometry is a window; typography lives in blocks."""

    KIND: ClassVar[ObjectKind] = "text"

    text_id: str
    content: str
    x: float
    y: float
    width: float
    height: float
    font_size: float = 28.0
    color: str = "#111111"
    bold: bool = False
    italic: bool = False
    author: str = ""
    layer: str = "text"
    locked: bool = False
    blocks: list[TextBlock] = field(default_factory=list[TextBlock])
    z: int = 0
    group_id: str | None = None
    answer_of: str | None = None
    """The question this text answers (spec item 14, ``kinds/question.py``), or ``None``."""

    def __post_init__(self) -> None:
        if not self.blocks:
            self.blocks = blocks_from_plain_content(self.content)

    @property
    def id(self) -> str:
        return self.text_id

    @property
    def kind(self) -> ObjectKind:
        return self.KIND

    def copy(self) -> TextObject:
        """An independent copy, blocks and runs included."""
        return replace(self, blocks=[block.copy() for block in self.blocks])

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            **envelope_dict(self.text_id, self.KIND, z=self.z, group_id=self.group_id),
            "text_id": self.text_id,
            "content": self.content,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "font_size": self.font_size,
            "color": self.color,
            "bold": self.bold,
            "italic": self.italic,
            "author": self.author,
            "layer": self.layer,
            "locked": self.locked,
            "blocks": [block.to_dict() for block in self.blocks],
        }
        # Only when set: a board with no questions saves byte for byte as before.
        if self.answer_of is not None:
            out["answer_of"] = self.answer_of
        return out

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> TextObject:
        text_id, z, group_id = parse_envelope(data, kind=cls.KIND, legacy_key="text_id")
        content = data.get("content", "")
        if not isinstance(content, str):
            raise ValueError("content must be a string")
        x = data.get("x", 0.0)
        y = data.get("y", 0.0)
        width = data.get("width", 200.0)
        height = data.get("height", 40.0)
        font_size = data.get("font_size", 28.0)
        color = data.get("color", "#111111")
        bold = data.get("bold", False)
        italic = data.get("italic", False)
        author = data.get("author", "")
        layer = data.get("layer", "text")
        locked = data.get("locked", False)
        if not all(isinstance(v, (int, float)) for v in (x, y, width, height, font_size)):
            raise ValueError("text geometry must be numbers")
        if float(width) <= 0 or float(height) <= 0 or float(font_size) <= 0:
            raise ValueError("text width/height/font_size must be positive")
        if not isinstance(color, str) or color == "":
            raise ValueError("color must be a non-empty string")
        if not isinstance(bold, bool) or not isinstance(italic, bool):
            raise ValueError("bold/italic must be bools")
        if not isinstance(author, str) or not isinstance(layer, str):
            raise ValueError("author/layer must be strings")
        if not isinstance(locked, bool):
            raise ValueError("locked must be a bool")
        blocks = parse_blocks(data.get("blocks"), content=content)
        answer_of = data.get("answer_of")
        if answer_of is not None and (not isinstance(answer_of, str) or answer_of == ""):
            raise ValueError("answer_of must be null or a non-empty string")
        return cls(
            text_id=text_id,
            content=content if content else flatten_blocks(blocks),
            x=float(x),
            y=float(y),
            width=float(width),
            height=float(height),
            font_size=float(font_size),
            color=color,
            bold=bold,
            italic=italic,
            author=author,
            layer=layer or "text",
            locked=locked,
            blocks=blocks,
            z=z,
            group_id=group_id,
            answer_of=answer_of,
        )


# ---------------------------------------------------------------- boxes


def stored_text_box(text: TextObject) -> BBox:
    """The text box as stored (the window the board clips text to)."""
    return BBox.from_rect(text.x, text.y, text.width, text.height)


def layout_entry(text: TextObject) -> dict[str, object]:
    """The text's ``layout`` entry (``textlayout.text_layout_entry``)."""
    from apeSketch.textlayout import text_layout_entry

    return text_layout_entry(text)


def measured_box(text: TextObject) -> BBox:
    """The stored box grown to hold the laid-out text (``textlayout.measured_text_box``)."""
    from apeSketch.textlayout import measured_text_box

    return measured_text_box(text)


# ---------------------------------------------------------------- drawing


def lines_svg(lines: Sequence[Any], out: SvgOut) -> list[str]:
    """SVG ``<text>`` elements for laid-out lines (``textlayout.DrawnLine``), none for blank ones.

    Shared by the text box and the shape: one element per word and font stretch, each at
    its layout x, as the board draws it.
    """
    from apeSketch.textlayout import BASELINE_RATIO, FONT_STACK, font_segments, measure_text

    css_family = ", ".join(f"'{name}'" for name in FONT_STACK)
    css_fallback_first = ", ".join(f"'{name}'" for name in reversed(FONT_STACK))
    body: list[str] = []
    for line_no, line in enumerate(lines):
        placed = list(line.runs)
        if line.marker is not None:
            placed.insert(0, line.marker)
        for head in placed:
            if not head.text.strip():
                continue
            marked = ' data-marker="1"' if head is line.marker else ""
            baseline = line.top + getattr(line, "rise", 0.0) + BASELINE_RATIO * head.font_size
            if getattr(head, "math", False):
                image = math_image_svg(head, baseline, line_no)
                if image is not None:
                    body.append(image)
                    continue
            # One element per word and font stretch, each at its layout x, as the board
            # draws it. Not one per line: resvg kerns (it ignores font-kerning) and falls
            # back for a whole element, so a long element would drift from the layout
            # and draw a line with one Greek letter all in DejaVu.
            x = head.x
            for name, segment in font_segments(head.text, bold=head.bold, italic=head.italic):
                out.fonts.add(name)
                family = css_family if name.startswith("Archivo") else css_fallback_first
                body.append(
                    f'<text data-line="{line_no}"{marked} '
                    f'x="{num(x)}" y="{num(baseline)}" '
                    f'fill="{xml_escape(head.color)}" '
                    f'font-size="{num(head.font_size)}" '
                    f'font-weight="{"700" if head.bold else "400"}" '
                    f'font-style="{"italic" if head.italic else "normal"}" '
                    f'font-family="{family}" font-kerning="none">'
                    f"{xml_escape(segment)}</text>"
                )
                x += measure_text(
                    segment, font_size=head.font_size, bold=head.bold, italic=head.italic
                )
    return body


def text_svg(text: TextObject, out: SvgOut) -> None:
    """Line by line from ``textlayout.draw_lines``, clipped to the stored box."""
    from apeSketch.textlayout import draw_lines

    index = out.take_clip()
    body = lines_svg(draw_lines(text), out)
    if not body:
        # Nothing to see (empty, or below its box): the id stays in the draw order.
        out.parts.append(f'<g data-text-id="{xml_escape(text.text_id)}"/>')
        return
    clip = f"ape-clip-{index}"
    out.parts.append(
        f'<clipPath id="{clip}"><rect x="{num(text.x)}" y="{num(text.y)}" '
        f'width="{num(text.width)}" height="{num(text.height)}"/></clipPath>'
    )
    out.parts.append(f'<g data-text-id="{xml_escape(text.text_id)}" clip-path="url(#{clip})">')
    out.parts.extend(body)
    out.parts.append("</g>")


def _math_render(run: Any) -> Any:
    """The render of an inline-math part (``PlacedRun.math``), or ``None`` (then: text)."""
    from apeSketch import mathrender

    return mathrender.metrics(run.text, run.font_size, color=run.color)


def math_image_svg(run: Any, baseline: float, line_no: int) -> str | None:
    """An inline-math part as an SVG ``<image>`` of its render, its baseline on ``baseline``.

    Vector: the render's SVG as a ``data:`` URI, as pictures are embedded
    (``kinds.image``), so its glyph ids stay inside it. ``None`` when it does
    not render here (it is then drawn as its source text).
    """
    import base64

    out = _math_render(run)
    if out is None:
        return None
    data = base64.b64encode(out.svg).decode("ascii")
    return (
        f'<image data-line="{line_no}" data-math="1" data-asset-id="{out.asset_id}" '
        f'x="{num(run.x)}" y="{num(baseline - run.math_baseline)}" '
        f'width="{num(run.width)}" height="{num(run.math_height)}" '
        f'preserveAspectRatio="none" href="data:image/svg+xml;base64,{data}"/>'
    )


def lines_pdf(lines: Sequence[Any], pdf: Any) -> None:
    """Draw laid-out lines (``textlayout.DrawnLine``) on a reportlab canvas, y down."""
    from apeSketch import svgpdf
    from apeSketch.textlayout import BASELINE_RATIO, font_segments

    for line in lines:
        placed = list(line.runs)
        if line.marker is not None:
            placed.insert(0, line.marker)
        for run in placed:
            if not run.text.strip():
                continue
            baseline = line.top + getattr(line, "rise", 0.0) + BASELINE_RATIO * run.font_size
            if getattr(run, "math", False):
                out = _math_render(run)
                if out is not None and svgpdf.draw_svg(
                    pdf, out.svg, run.x, baseline - run.math_baseline, run.width, run.math_height
                ):
                    continue
            pdf.setFillColorRGB(*rgb(run.color))
            x = run.x
            for name, segment in font_segments(run.text, bold=run.bold, italic=run.italic):
                reg = pdf_font_name(name)
                pdf.saveState()
                pdf.translate(x, baseline)
                pdf.scale(1, -1)  # the page space is y-down; text must not mirror
                pdf.setFont(reg, run.font_size)
                pdf.drawString(0, 0, segment)
                pdf.restoreState()
                x += pdf.stringWidth(segment, reg, run.font_size)


def text_pdf(text: TextObject, out: PdfOut) -> None:
    from apeSketch.textlayout import draw_lines

    lines = draw_lines(text)
    if not lines:
        return
    pdf = out.pdf
    pdf.saveState()
    clip = pdf.beginPath()
    clip.rect(text.x, text.y, text.width, text.height)
    pdf.clipPath(clip, stroke=0, fill=0)
    lines_pdf(lines, pdf)
    pdf.restoreState()


# ---------------------------------------------------------------- agents


def text_summary(text: TextObject, layout: Mapping[str, Any]) -> dict[str, Any]:
    """Content, stored box and the measured layout (lines, overflow) of the snapshot."""
    out: dict[str, Any] = {
        "content": text.content,
        "box": {"x": text.x, "y": text.y, "width": text.width, "height": text.height},
        "font_size": text.font_size,
        "lines": layout.get("lines"),
        "content_height": layout.get("content_height"),
        "overflow": layout.get("overflow"),
    }
    if "missing" in layout:
        out["missing"] = layout["missing"]
    if text.answer_of is not None:
        out["answer_of"] = text.answer_of
    return out


def text_content(text: TextObject) -> str:
    return text.content


TEXT = register_kind(
    KindSpec(
        name=TextObject.KIND,
        cls=TextObject,
        collection="texts",
        id_field="text_id",
        from_dict=TextObject.from_dict,
        bbox=stored_text_box,
        drawn_bbox=measured_box,
        svg=text_svg,
        pdf=text_pdf,
        summary=text_summary,
        search_text=text_content,
        layout=layout_entry,
    )
)
