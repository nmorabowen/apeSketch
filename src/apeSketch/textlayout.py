"""Text layout by the board's wrap rule, over the shipped font metrics (spec 0.3).

The board (``static/textwrap.js``) and this module implement one rule, written
down in ``AProjects/specs/whiteboard-phases.md``, appendix A, and held together
by ``tests/fixtures/wrap_cases.json`` (``tests/test_textlayout.py`` here,
``tests/fixtures/wrap_harness.html`` in the browser):

- A block's runs are split on whitespace, keeping the separators. A
  non-whitespace part that would push a non-empty line past the block's
  max width starts a new line; whitespace never breaks, and a part wider than
  the whole width sits alone on its line (it overflows).
- Block max width = ``max(8, width - 8 - 18 * indent - (18 if ul/ol))``.
- Line height = 1.25 x the largest font size on the line, never less than the
  box's font size (an empty line takes the box's).
- Content height = ``max(40, 8 + sum(line heights) + 2 per block)``, the height
  ``board.js`` grows a box to after an edit (``MIN_TEXT_SIZE``).
- An inline-math run (``TextRun.math``) is one part that never breaks, as wide
  as its render (``mathrender``). Its baseline sits where a text run of its
  font size has its own (``BASELINE_RATIO`` below the part's top). A line holding
  math rises by ``rise`` (how far the tallest math reaches above its text top)
  and is ``rise + max(1.25 x largest font size, deepest math bottom below the
  text top)`` tall; every part of the line is drawn ``rise`` lower. Math that
  does not render (no ``[math]`` extra, a source Typst refuses) is one part of
  its source text, measured and drawn as text.

Widths are the fonts' advances (``hmtx`` / units per em x font size), no
kerning (the board sets ``fontKerning = "none"``), with standard ligatures
(``liga``) applied inside a run of one font, as Chromium shapes them. The font
stack is ``"Archivo Narrow", "DejaVu Sans"`` with per-glyph fallback (ADR 0016
§4). A character in neither font gets DejaVu's ``.notdef`` advance and is
reported in ``TextLayout.missing``; the browser draws it from a system font,
so its width is not the board's.

Not modelled (outside the fixture, and outside the board's use): complex-script
shaping (Arabic joining, Indic reordering), GPOS mark positioning and
canonical composition of combining marks.
"""

from __future__ import annotations

import functools
import io
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from importlib import resources
from typing import Any

from apeSketch import limits
from apeSketch.geometry import BBox
from apeSketch.kinds import kind_specs
from apeSketch.kinds.shape import ShapeObject, height_for_text, round_up
from apeSketch.types import Page, TextBlock, TextObject, TextRun, parse_blocks

FONT_STACK: tuple[str, str] = ("Archivo Narrow", "DejaVu Sans")
"""CSS font families, first choice first, as ``textwrap.js`` names them."""

DEFAULT_FONT_SIZE = 28.0
DEFAULT_COLOR = "#111111"
LINE_HEIGHT = 1.25
BOX_PADDING = 8.0
"""Left plus right (and top plus bottom) padding of a text box, 4 px each side."""
INDENT_PX = 18.0
MARKER_PX = 18.0
BLOCK_GAP = 2.0
MIN_BLOCK_WIDTH = 8.0
MIN_TEXT_SIZE = 40.0
"""``board.js`` ``MIN_TEXT_SIZE``: the smallest box side, and the floor of content height."""

_FONT_FILES: dict[tuple[bool, bool], tuple[str, str]] = {
    (False, False): ("ArchivoNarrow-Regular.ttf", "DejaVuSans.ttf"),
    (False, True): ("ArchivoNarrow-Italic.ttf", "DejaVuSans-Oblique.ttf"),
    (True, False): ("ArchivoNarrow-Bold.ttf", "DejaVuSans-Bold.ttf"),
    (True, True): ("ArchivoNarrow-BoldItalic.ttf", "DejaVuSans-BoldOblique.ttf"),
}
"""(bold, italic) -> (Archivo Narrow file, DejaVu Sans file) under ``host/static/fonts``."""

# JavaScript's ``\s`` (ECMA-262 WhiteSpace + LineTerminator), not Python's: the
# two differ (Python's misses U+FEFF and adds U+001C..U+001F and U+0085).
_JS_SPACE = "\t\n\v\f\r    -     　﻿"
_SPLIT_RE = re.compile(f"([{_JS_SPACE}]+)")
_SPACE_RE = re.compile(f"[{_JS_SPACE}]+")

_CANVAS_TO_SPACE = str.maketrans({"\t": " ", "\n": " ", "\f": " ", "\r": " "})
"""Canvas text preparation turns ASCII whitespace into U+0020 before shaping."""

_IGNORABLE = frozenset(
    [0x00AD, 0x034F, 0x061C, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x180E, 0x3164, 0xFEFF, 0xFFA0]
    + list(range(0x180B, 0x1810))
    + list(range(0x200B, 0x2010))
    + list(range(0x202A, 0x202F))
    + list(range(0x2060, 0x2070))
    + list(range(0xFE00, 0xFE10))
    + list(range(0xFFF0, 0xFFF9))
)
"""Unicode default-ignorable code points: shaped invisible, with zero advance."""


# --------------------------------------------------------------------------- fonts


@dataclass(frozen=True, slots=True)
class _Face:
    """Metrics of one font file: what the layout needs, read once."""

    file: str
    units_per_em: int
    glyph_of: dict[int, str]
    advance: dict[str, int]
    ligatures: dict[str, tuple[tuple[tuple[str, ...], str], ...]]
    """First glyph -> ((following glyphs, ligature glyph), ...) in the font's order."""
    notdef: int


def _font_bytes(name: str) -> bytes:
    path = resources.files("apeSketch").joinpath("host", "static", "fonts", name)
    return path.read_bytes()


def _liga_table(font: Any) -> dict[str, tuple[tuple[tuple[str, ...], str], ...]]:
    """Ligature substitutions of the ``liga`` feature (GSUB lookup type 4, or 7 -> 4)."""
    if "GSUB" not in font:
        return {}
    gsub = font["GSUB"].table
    if gsub.FeatureList is None or gsub.LookupList is None:
        return {}
    lookup_ids: set[int] = set()
    for record in gsub.FeatureList.FeatureRecord:
        if record.FeatureTag == "liga":
            lookup_ids.update(record.Feature.LookupListIndex)
    out: dict[str, list[tuple[tuple[str, ...], str]]] = {}
    for index in sorted(lookup_ids):
        lookup = gsub.LookupList.Lookup[index]
        for sub in lookup.SubTable:
            table = sub.ExtSubTable if lookup.LookupType == 7 else sub
            ligatures = getattr(table, "ligatures", None)
            if not isinstance(ligatures, dict):
                continue
            for first, entries in ligatures.items():  # pyright: ignore[reportUnknownVariableType]
                bucket = out.setdefault(str(first), [])  # pyright: ignore[reportUnknownArgumentType]
                for lig in entries:  # pyright: ignore[reportUnknownVariableType]
                    comps = tuple(str(c) for c in lig.Component)  # pyright: ignore
                    bucket.append((comps, str(lig.LigGlyph)))  # pyright: ignore
    return {k: tuple(v) for k, v in out.items()}


@functools.cache
def _face(name: str) -> _Face:
    from fontTools.ttLib import TTFont  # pyright: ignore[reportMissingTypeStubs]

    font: Any = TTFont(io.BytesIO(_font_bytes(name)))
    cmap: dict[int, str] = {int(k): str(v) for k, v in font.getBestCmap().items()}
    hmtx = font["hmtx"].metrics
    advance: dict[str, int] = {str(g): int(m[0]) for g, m in hmtx.items()}
    return _Face(
        file=name,
        units_per_em=int(font["head"].unitsPerEm),
        glyph_of=cmap,
        advance=advance,
        ligatures=_liga_table(font),
        notdef=advance.get(".notdef", 0),
    )


def _faces(bold: bool, italic: bool) -> tuple[_Face, _Face]:
    primary, fallback = _FONT_FILES[(bool(bold), bool(italic))]
    return _face(primary), _face(fallback)


def _run_units(face: _Face, glyphs: list[str]) -> int:
    """Advance of one same-font glyph run, in font units, with ``liga`` applied."""
    total = 0
    i = 0
    n = len(glyphs)
    while i < n:
        glyph = glyphs[i]
        adv = face.advance.get(glyph, face.notdef)
        step = 1
        for comps, lig in face.ligatures.get(glyph, ()):
            k = len(comps)
            if i + 1 + k <= n and tuple(glyphs[i + 1 : i + 1 + k]) == comps:
                adv = face.advance.get(lig, adv)
                step = 1 + k
                break
        total += adv
        i += step
    return total


@functools.lru_cache(maxsize=8192)
def _measure(part: str, font_size: float, bold: bool, italic: bool) -> tuple[float, str]:
    """Width of ``part`` in px and the characters neither font has."""
    primary, fallback = _faces(bold, italic)
    width = 0.0
    missing: list[str] = []
    run_face: _Face | None = None
    run: list[str] = []

    def flush() -> None:
        nonlocal width
        if run_face is not None and run:
            width += _run_units(run_face, run) * font_size / run_face.units_per_em

    for ch in part.translate(_CANVAS_TO_SPACE):
        cp = ord(ch)
        if cp in _IGNORABLE:
            continue
        if cp in primary.glyph_of:
            face, glyph = primary, primary.glyph_of[cp]
        elif cp in fallback.glyph_of:
            face, glyph = fallback, fallback.glyph_of[cp]
        else:
            if ch not in missing:
                missing.append(ch)
            face, glyph = fallback, ".notdef"
        if face is not run_face:
            flush()
            run_face, run = face, []
        run.append(glyph)
    flush()
    return width, "".join(missing)


def font_file_names(bold: bool, italic: bool) -> tuple[str, str]:
    """``(Archivo Narrow file, DejaVu Sans file)`` of a style, under ``host/static/fonts``."""
    return _FONT_FILES[(bool(bold), bool(italic))]


def all_font_file_names() -> tuple[str, ...]:
    """Every font file the layout can draw with (eight: four styles, two families)."""
    return tuple(name for pair in _FONT_FILES.values() for name in pair)


def font_file_bytes(name: str) -> bytes:
    """The bytes of one shipped font file (a name from ``font_file_names``)."""
    return _font_bytes(name)


def font_segments(part: str, *, bold: bool = False, italic: bool = False) -> list[tuple[str, str]]:
    """Split ``part`` into ``(font file, text)`` stretches by the layout's per-glyph fallback.

    A character goes to Archivo Narrow when it has a glyph there, else to DejaVu Sans
    (also for a character in neither, which draws as DejaVu's ``.notdef``). ASCII
    whitespace becomes U+0020 and default-ignorable characters are dropped, as in
    ``measure_text``.
    """
    primary, fallback = _faces(bold, italic)
    out: list[tuple[str, str]] = []
    for ch in part.translate(_CANVAS_TO_SPACE):
        cp = ord(ch)
        if cp in _IGNORABLE:
            continue
        name = primary.file if cp in primary.glyph_of else fallback.file
        if out and out[-1][0] == name:
            out[-1] = (name, out[-1][1] + ch)
        else:
            out.append((name, ch))
    return out


def measure_text(part: str, *, font_size: float, bold: bool = False, italic: bool = False) -> float:
    """Advance width in px of one string in the board's font stack (no wrapping)."""
    return _measure(part, float(font_size), bool(bold), bool(italic))[0]


# -------------------------------------------------------------------------- layout


@dataclass(frozen=True, slots=True)
class PlacedRun:
    """One part of a line (a word or a whitespace stretch) in one style.

    The board draws each part with its own ``fillText``; ``x`` is the part's
    offset from the line's origin (the sum of the parts before it), ``width`` its advance.
    """

    text: str
    x: float
    width: float
    font_size: float
    bold: bool
    italic: bool
    color: str
    math: bool = False
    """Inline math drawn from its render: ``text`` is the source."""
    math_height: float = 0.0
    math_baseline: float = 0.0
    """The render's height and baseline (from its top), for ``math`` parts."""


@dataclass(frozen=True, slots=True)
class LineLayout:
    text: str
    width: float
    """Sum of the parts' advances, trailing whitespace included (the board's ``lineWidth``)."""
    height: float
    ink_width: float
    """``width`` without trailing whitespace: how far the line's glyphs reach."""
    runs: tuple[PlacedRun, ...] = ()
    """The parts the line is drawn from, in order (not part of ``to_dict``)."""
    rise: float = 0.0
    """How much lower than the line's top its parts are drawn: room for tall inline math."""

    def to_dict(self) -> dict[str, object]:
        return {"text": self.text, "width": self.width, "height": self.height}


@dataclass(frozen=True, slots=True)
class BlockLayout:
    kind: str
    indent: int
    max_width: float
    lines: tuple[LineLayout, ...]

    @property
    def inset(self) -> float:
        """Distance from the box's left edge to the text (padding, indent, marker)."""
        marker = MARKER_PX if self.kind in ("ul", "ol") else 0.0
        return BOX_PADDING / 2 + INDENT_PX * self.indent + marker

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "indent": self.indent,
            "max_width": self.max_width,
            "lines": [line.to_dict() for line in self.lines],
        }


@dataclass(frozen=True, slots=True)
class TextLayout:
    box_width: float
    blocks: tuple[BlockLayout, ...]
    missing: tuple[str, ...]
    """Characters in neither font (measured with DejaVu's ``.notdef``)."""

    @property
    def lines(self) -> list[LineLayout]:
        return [line for block in self.blocks for line in block.lines]

    @property
    def text_height(self) -> float:
        """``8 + sum(line heights) + 2 per block``: the text's height with padding."""
        y = BOX_PADDING
        for block in self.blocks:
            for line in block.lines:
                y += line.height
            y += BLOCK_GAP
        return y

    @property
    def content_height(self) -> float:
        """The box height the board grows to: ``max(MIN_TEXT_SIZE, text_height)``."""
        return max(MIN_TEXT_SIZE, self.text_height)

    @property
    def text_width(self) -> float:
        """Box width that holds the widest line's glyphs as wrapped (padding included)."""
        widest = 0.0
        for block in self.blocks:
            for line in block.lines:
                widest = max(widest, block.inset + line.ink_width + BOX_PADDING / 2)
        return widest

    def to_dict(self) -> dict[str, object]:
        """The ``POST /api/measure`` answer."""
        return {
            "width": self.text_width,
            "height": self.text_height,
            "content_height": self.content_height,
            "lines": [line.to_dict() for line in self.lines],
            "blocks": [block.to_dict() for block in self.blocks],
            "missing": [f"U+{ord(ch):04X}" for ch in self.missing],
        }


@dataclass(frozen=True, slots=True)
class _Style:
    font_size: float
    bold: bool
    italic: bool
    color: str = DEFAULT_COLOR


def _math_metrics(source: str, font_size: float, color: str) -> tuple[float, float, float] | None:
    """``(width, height, baseline)`` of inline math, or ``None`` to lay it out as text.

    The renderer's numbers (``mathrender.metrics``); ``None`` without the
    ``[math]`` extra or for a source that does not render. The board asks the
    host for the same numbers (``POST /api/math/render``), so both wrap alike.
    """
    from apeSketch import mathrender

    out = mathrender.metrics(source, font_size, color=color)
    return None if out is None else (out.width, out.height, out.baseline)


def _run_style(run: TextRun, base: _Style) -> _Style:
    return _Style(
        font_size=run.font_size if run.font_size is not None else base.font_size,
        bold=run.bold if run.bold is not None else base.bold,
        italic=run.italic if run.italic is not None else base.italic,
        color=run.color if run.color is not None else base.color,
    )


def _wrap_block(
    block: TextBlock, base: _Style, max_width: float, missing: dict[str, None]
) -> tuple[LineLayout, ...]:
    lines: list[LineLayout] = []
    parts: list[str] = []
    placed: list[PlacedRun] = []
    line_width = 0.0
    ink_width = 0.0
    line_height = base.font_size
    rise = 0.0  # tallest math above its text top
    below = 0.0  # deepest math bottom below the text top

    def push_line() -> None:
        nonlocal parts, placed, line_width, ink_width, line_height, rise, below
        lines.append(
            LineLayout(
                "".join(parts),
                line_width,
                rise + max(line_height * LINE_HEIGHT, below),
                ink_width,
                tuple(placed),
                rise,
            )
        )
        parts, placed, line_width, ink_width, line_height = [], [], 0.0, 0.0, base.font_size
        rise, below = 0.0, 0.0

    runs = block.runs if block.runs else [TextRun(text="")]
    for raw in runs:
        style = _run_style(raw, base)
        if raw.math:
            # One unbreakable part: the render, or (no render) the source as text.
            part = raw.text
            if not part:
                continue
            found = _math_metrics(part, style.font_size, style.color)
            if found is None:
                w, lacking = _measure(part, style.font_size, False, False)
                for ch in lacking:
                    missing.setdefault(ch, None)
                run = PlacedRun(part, line_width, w, style.font_size, False, False, style.color)
            else:
                w, height, base_y = found
                run = PlacedRun(
                    part, line_width, w, style.font_size, False, False, style.color,
                    True, height, base_y,
                )  # fmt: skip
            if parts and line_width + w > max_width:
                push_line()
                run = replace(run, x=0.0)
            if found is not None:
                text_base = BASELINE_RATIO * style.font_size
                rise = max(rise, found[2] - text_base)
                below = max(below, text_base + (found[1] - found[2]))
            parts.append(part)
            placed.append(run)
            line_width += w
            ink_width = line_width
            line_height = max(line_height, style.font_size)
            continue
        for part in _SPLIT_RE.split(raw.text):
            if not part:
                continue
            w, lacking = _measure(part, style.font_size, style.bold, style.italic)
            for ch in lacking:
                missing.setdefault(ch, None)
            space = _SPACE_RE.fullmatch(part) is not None
            if parts and line_width + w > max_width and not space:
                push_line()
            parts.append(part)
            placed.append(
                PlacedRun(
                    part, line_width, w, style.font_size, style.bold, style.italic, style.color
                )
            )
            line_width += w
            if not space:
                ink_width = line_width
            line_height = max(line_height, style.font_size)
    push_line()
    return tuple(lines)


def block_max_width(block: TextBlock, width: float) -> float:
    """Wrap width of a block in a box ``width`` wide."""
    marker = MARKER_PX if block.kind in ("ul", "ol") else 0.0
    return max(MIN_BLOCK_WIDTH, width - BOX_PADDING - INDENT_PX * block.indent - marker)


def layout_blocks(
    blocks: Sequence[TextBlock],
    *,
    width: float,
    font_size: float = DEFAULT_FONT_SIZE,
    bold: bool = False,
    italic: bool = False,
    color: str = DEFAULT_COLOR,
) -> TextLayout:
    """Lay out ``blocks`` in a box ``width`` wide with the box's default style."""
    base = _Style(float(font_size), bool(bold), bool(italic), color)
    missing: dict[str, None] = {}
    laid: list[BlockLayout] = []
    for block in blocks:
        max_w = block_max_width(block, width)
        lines = _wrap_block(block, base, max_w, missing)
        laid.append(BlockLayout(block.kind, block.indent, max_w, lines))
    return TextLayout(box_width=float(width), blocks=tuple(laid), missing=tuple(missing))


def layout_text(text: TextObject) -> TextLayout:
    """Layout of a placed text box (its blocks, width and default style)."""
    return layout_blocks(
        text.blocks,
        width=text.width,
        font_size=text.font_size,
        bold=text.bold,
        italic=text.italic,
        color=text.color or DEFAULT_COLOR,
    )


BASELINE_RATIO = 1035 / 1347
"""Baseline below the line's top, in font sizes, for the board's ``textBaseline = "top"``.

Chromium puts the alphabetic baseline at typoAscender / (typoAscender - typoDescender)
of the em box below the top: 1035 / 1347 for Archivo Narrow, every face (measured with
``TextMetrics.alphabeticBaseline`` at 100 px: 76.84; ``tests/test_render.py`` checks the
ratio against the shipped font files). The first font of the stack sets it for a line.
"""

MARKER_SCALE = 0.9
"""A list marker is drawn at this fraction of the box's font size."""


@dataclass(frozen=True, slots=True)
class DrawnLine:
    """One line as the board paints it (``drawTextObject`` in ``board.js``)."""

    top: float
    """``y`` of the board's ``fillText(..., x, y)`` with ``textBaseline = "top"``."""
    height: float
    runs: tuple[PlacedRun, ...]
    """The line's parts, ``x`` absolute in page space."""
    marker: PlacedRun | None = None
    """The list marker of a block's first line, ``x`` absolute."""
    rise: float = 0.0
    """Parts (and the marker) are drawn this much below ``top`` (``LineLayout.rise``)."""


def draw_lines(text: TextObject) -> list[DrawnLine]:
    """Where the board paints each line of ``text`` (before clipping to the box).

    Mirrors ``drawTextObject``: lines start at ``y + 4`` and stack by line height
    plus 2 per block; a line is skipped when its top lies below the box bottom;
    list markers are numbered per indent level, drawn at 0.9 x the box's font size
    in the box's colour at the block's indent, and only the first line of a block
    is moved past the marker's 18 px (a wrapped line starts at the indent).
    """
    return _place_lines(
        layout_text(text),
        left=text.x,
        top=text.y,
        bottom=text.y + text.height,
        box_size=text.font_size or DEFAULT_FONT_SIZE,
        color=text.color or DEFAULT_COLOR,
    )


_ALIGN_FACTOR = {"left": 0.0, "center": 0.5, "right": 1.0}


def _place_lines(
    layout: TextLayout,
    *,
    left: float,
    top: float,
    bottom: float,
    box_size: float,
    color: str,
    align: str = "left",
) -> list[DrawnLine]:
    """``layout``'s lines placed from ``(left, top)``: the paint of ``draw_lines``.

    ``align`` shifts each line right by that share of the room its block leaves
    (the block's max width less the line's glyphs): 0, a half, or all of it.
    """
    factor = _ALIGN_FACTOR[align]
    out: list[DrawnLine] = []
    counters: dict[int, int] = {}
    y = top + BOX_PADDING / 2
    for block in layout.blocks:
        marker_text = ""
        if block.kind == "ul":
            marker_text = "\u2022"
        elif block.kind == "ol":
            counters[block.indent] = counters.get(block.indent, 0) + 1
            for deeper in [k for k in counters if k > block.indent]:
                del counters[deeper]
            marker_text = f"{counters[block.indent]}."
        x0 = left + BOX_PADDING / 2 + INDENT_PX * block.indent
        for line in block.lines:
            if y > bottom:
                break
            x = x0 + factor * max(0.0, block.max_width - line.ink_width)
            marker: PlacedRun | None = None
            if marker_text:
                size = box_size * MARKER_SCALE
                marker = PlacedRun(
                    marker_text,
                    x,
                    measure_text(marker_text, font_size=size),
                    size,
                    False,
                    False,
                    color,
                )
                x += MARKER_PX
                marker_text = ""
            runs = tuple(replace(run, x=x + run.x) for run in line.runs)
            out.append(
                DrawnLine(top=y, height=line.height, runs=runs, marker=marker, rise=line.rise)
            )
            y += line.height
        y += BLOCK_GAP
    return out


place_lines = _place_lines
"""The line placement shared by text boxes, shapes and table cells (``tablelayout``)."""


# ---------------------------------------------------------------------- shapes


def shape_inner_width(shape: ShapeObject) -> float:
    """Width of the rectangle a shape's text wraps in (``kinds.shape.inner_rect``)."""
    return shape.inner_rect()[2]


def layout_shape(shape: ShapeObject) -> TextLayout:
    """Layout of a shape's body: its blocks wrapped to the inner rectangle, with its defaults."""
    return layout_blocks(
        shape.blocks,
        width=shape_inner_width(shape),
        font_size=shape.font_size,
        bold=shape.bold,
        italic=shape.italic,
        color=shape.text_color or DEFAULT_COLOR,
    )


def shape_required_height(shape: ShapeObject) -> float:
    """The box height whose inner rectangle holds the text; 0 for a shape with no text.

    ``kinds.shape.height_for_text(shape, text_height)`` rounded up to 1/100 px.
    ``auto_grow`` raises the stored height to it, never lowers it.
    """
    if not shape.has_text():
        return 0.0
    return round_up(height_for_text(shape.shape, layout_shape(shape).text_height))


def grow_shape(shape: ShapeObject) -> None:
    """The ``auto_grow`` rule: raise ``height`` to ``shape_required_height``, never lower it."""
    if shape.auto_grow:
        shape.height = max(shape.height, shape_required_height(shape))


def shape_draw_lines(shape: ShapeObject) -> list[DrawnLine]:
    """Where the board paints each line of a shape's text (before clipping to its box).

    Lines are laid out as in a text box, in the inner rectangle: the block starts at
    the rectangle's top (``valign`` top), centred in it (``middle``) or at its bottom,
    never above the top when the text is taller than the rectangle; ``align`` shifts
    each line horizontally (``_place_lines``).
    """
    layout = layout_shape(shape)
    ix, iy, _iw, ih = shape.inner_rect()
    room = max(0.0, ih - layout.text_height)
    offset = {"top": 0.0, "middle": room / 2, "bottom": room}[shape.valign]
    return _place_lines(
        layout,
        left=ix,
        top=iy + offset,
        bottom=shape.y + shape.height,
        box_size=shape.font_size or DEFAULT_FONT_SIZE,
        color=shape.text_color or DEFAULT_COLOR,
        align=shape.align,
    )


def shape_layout_entry(shape: ShapeObject) -> dict[str, object]:
    """One shape's entry in the snapshot ``layout`` map.

    ``bbox`` is the stored box grown to the required height (the stored box, when
    ``auto_grow`` has done its work: with it off, the room the text would need).
    ``inner`` is the stored box's inner rectangle, where the text is drawn, and
    ``overflow`` says the text is taller than it, or a word wider than it.
    """
    layout = layout_shape(shape)
    required = shape_required_height(shape)
    box = BBox.from_rect(shape.x, shape.y, shape.width, max(shape.height, required))
    ix, iy, iw, ih = shape.inner_rect()
    entry: dict[str, object] = {
        "bbox": box.to_dict(),
        "inner": {"x": ix, "y": iy, "width": iw, "height": ih},
        "lines": len(layout.lines),
        "content_height": required,
        "overflow": shape.has_text() and (layout.text_height > ih or layout.text_width > iw),
    }
    if layout.missing:
        entry["missing"] = [f"U+{ord(ch):04X}" for ch in layout.missing]
    return entry


def label_draw_lines(
    layout: TextLayout,
    *,
    left: float,
    top: float,
    width: float,
    box_size: float,
    color: str,
) -> list[DrawnLine]:
    """A box-less label's lines (a connector's), each centred in a box ``width`` wide.

    ``layout`` is the label wrapped at its own wrap width; ``width`` is the box
    that holds it as wrapped (``layout.text_width``). Each block is centred on
    that box's width less its padding, indent and marker, as ``_place_lines``
    centres a shape's text on its block width.
    """
    blocks = tuple(
        replace(block, max_width=max(MIN_BLOCK_WIDTH, width - block.inset - BOX_PADDING / 2))
        for block in layout.blocks
    )
    return _place_lines(
        replace(layout, blocks=blocks),
        left=left,
        top=top,
        bottom=float("inf"),
        box_size=box_size,
        color=color,
        align="center",
    )


def _measured_box(text: TextObject, layout: TextLayout) -> BBox:
    return BBox.from_rect(
        text.x,
        text.y,
        max(text.width, layout.text_width),
        max(text.height, layout.text_height),
    )


def measured_text_box(text: TextObject) -> BBox:
    """The stored box grown to hold the laid-out text (``geometry.bbox``'s ``text_measure``).

    The board clips text to the stored box; this box is what the text needs, so
    an overflowing text reports the room its content takes.
    """
    return _measured_box(text, layout_text(text))


def text_overflows(text: TextObject, layout: TextLayout) -> bool:
    """True when the board clips some of the text (too tall, or a word too wide)."""
    return layout.text_height > text.height or layout.text_width > text.width


def text_layout_entry(text: TextObject) -> dict[str, object]:
    """One text's entry in the snapshot ``layout`` map."""
    layout = layout_text(text)
    box = _measured_box(text, layout)
    overflow = text_overflows(text, layout)
    entry: dict[str, object] = {
        "bbox": box.to_dict(),
        "lines": len(layout.lines),
        "content_height": layout.content_height,
        "overflow": overflow,
    }
    if layout.missing:
        entry["missing"] = [f"U+{ord(ch):04X}" for ch in layout.missing]
    return entry


def page_layout(page: Page) -> dict[str, dict[str, object]]:
    """``{object_id: entry}`` for every object on ``page`` whose kind lays out text.

    Each kind's ``KindSpec.layout`` builds its entries (text boxes today).
    """
    entries: dict[str, dict[str, object]] = {}
    for spec in kind_specs():
        if spec.layout is None:
            continue
        for oid, obj in page.by_kind[spec.name].items():
            entries[oid] = spec.layout(obj)
    return entries


def pages_layout(pages: Iterable[Page]) -> dict[str, dict[str, dict[str, object]]]:
    """``{page_id: {text_id: entry}}``: the snapshot's top-level ``layout`` map."""
    return {page.page_id: page_layout(page) for page in pages}


def _number(payload: Mapping[str, object], key: str, default: float | None) -> float:
    value = payload.get(key, default)
    if value is None:
        raise ValueError(f"{key} is required")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{key} must be a number")
    limit = limits.limit_for(key)
    if not value > 0 or value > limit:  # no float(): an integer may be past its range
        raise ValueError(f"{key} must be a positive number of at most {limit:g}")
    return float(value)


def _flag(payload: Mapping[str, object], key: str) -> bool:
    value = payload.get(key, False)
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be a bool")
    return value


def measure_request(payload: Mapping[str, object]) -> TextLayout:
    """Lay out a ``POST /api/measure`` body; ``ValueError`` names what is wrong.

    ``{blocks? | content?, width, font_size?, bold?, italic?}``: ``blocks`` as in
    ``add_text`` (used when non-empty), else ``content`` split into paragraphs
    on newlines. One of the two is required.
    """
    blocks_raw = payload.get("blocks")
    content = payload.get("content")
    if blocks_raw is None and content is None:
        raise ValueError("blocks or content is required")
    if content is not None and not isinstance(content, str):
        raise ValueError("content must be a string")
    blocks = parse_blocks(blocks_raw, content=content or "")
    return layout_blocks(
        blocks,
        width=_number(payload, "width", None),
        font_size=_number(payload, "font_size", DEFAULT_FONT_SIZE),
        bold=_flag(payload, "bold"),
        italic=_flag(payload, "italic"),
    )
