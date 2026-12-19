"""What a kind's export renderers draw into, and the formatting they share.

``export.page_to_svg`` makes one :class:`SvgOut` per page and hands it to each
object's ``KindSpec.svg`` in z-order; ``export.page_to_pdf`` does the same with
a :class:`PdfOut`. PNG is the SVG rasterised, so a kind draws PNG through its
SVG renderer. Nothing here imports the rest of apeSketch.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

COLOR_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")

PDF_CAP = {"butt": 0, "round": 1, "square": 2}
PDF_JOIN = {"miter": 0, "round": 1}


@dataclass(slots=True)
class SvgOut:
    """One SVG being built: append elements to ``parts``.

    ``assets`` may provide ``data_uri(asset_id)``. A renderer adds to ``fonts``
    the font files its text uses (``embed_fonts`` embeds them).
    """

    parts: list[str]
    assets: Any | None = None
    fonts: set[str] = field(default_factory=set[str])
    clips: int = 0

    def take_clip(self) -> int:
        """A number for a ``clipPath`` id unique in this SVG (``ape-clip-<n>``)."""
        n = self.clips
        self.clips += 1
        return n


@dataclass(slots=True)
class PdfOut:
    """One PDF page being drawn: a reportlab canvas in page px, y down.

    ``utils`` is ``reportlab.lib.utils``; ``assets`` may provide ``get(asset_id)``.
    ``scale`` is the export's scale (output size per page px, 1 = 0.75 pt): a
    picture drawn as pixels sizes them from it. ``raster_deadline`` is the
    ``time.monotonic()`` by which every picture drawn as pixels must be done
    (``None``: no page budget); one that would end later is drawn as a box.
    """

    pdf: Any
    utils: Any
    assets: Any | None = None
    scale: float = 1.0
    raster_deadline: float | None = None


def num(value: float) -> str:
    """A compact decimal: at most 2 places, no trailing zeros."""
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def xml_escape(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def svg_color(value: str) -> str:
    """A colour safe for an SVG attribute: ``#rgb``/``#rrggbb``/``#rrggbbaa`` or black."""
    return value.strip() if COLOR_RE.match(value.strip()) else "#000000"


def rgb(color: str) -> tuple[float, float, float]:
    """``#rgb`` / ``#rrggbb`` / ``#rrggbbaa`` as 0..1 floats (alpha dropped); black otherwise."""
    match = COLOR_RE.match(color.strip())
    if match is None:
        return (0.0, 0.0, 0.0)
    digits = match.group(1)
    if len(digits) == 3:
        digits = "".join(ch * 2 for ch in digits)
    return (
        int(digits[0:2], 16) / 255.0,
        int(digits[2:4], 16) / 255.0,
        int(digits[4:6], 16) / 255.0,
    )


def pdf_font_name(file: str) -> str:
    """The name a shipped font file is registered under in reportlab."""
    return "apeSketch-" + file.removesuffix(".ttf")


# ---------------------------------------------------------- line styles, heads

DASHES = ("solid", "dashed", "dotted", "dashdot")
HEADS = ("none", "arrow", "triangle", "dot", "bar")
HEAD_SCALE = 4.0
"""A head is this many stroke widths long (and arrow/triangle that wide / 2 each side)."""


def dash_array(dash: str, width: float) -> tuple[float, ...]:
    """The on/off lengths of ``dash`` for a line ``width`` wide; empty means solid.

    The lengths scale with the width (floored at 1 so a hairline still shows
    its pattern). ``dotted`` is round dots: draw it with a round cap.
    """
    w = max(width, 1.0)
    if dash == "dashed":
        return (4.0 * w, 3.0 * w)
    if dash == "dotted":
        return (0.01, 2.0 * w)
    if dash == "dashdot":
        return (4.0 * w, 2.0 * w, 0.01, 2.0 * w)
    return ()


@dataclass(frozen=True, slots=True)
class HeadPart:
    """One drawn piece of a head: ``open`` (stroked polyline), ``filled`` (polygon), ``circle``.

    A ``circle`` has one point, its centre, and radius ``r``.
    """

    shape: str
    points: tuple[tuple[float, float], ...]
    r: float = 0.0


def head_size(width: float) -> float:
    """The length of a head on a line ``width`` wide."""
    return HEAD_SCALE * max(width, 1.5)


def head_parts(
    head: str, x: float, y: float, dx: float, dy: float, width: float
) -> list[HeadPart]:
    """The pieces of ``head`` at the end point ``(x, y)``; ``(dx, dy)`` points out of the line.

    ``dx, dy`` need not be unit length; a zero vector or ``head == "none"``
    gives nothing. The head's tip is at ``(x, y)`` (``dot`` and ``bar`` are
    centred on the tip and a half-length behind it respectively). Strokes are
    drawn solid with the line's colour; ``filled`` and ``circle`` are filled.
    """
    norm = math.hypot(dx, dy)
    if head == "none" or norm < 1e-9:
        return []
    ux, uy = dx / norm, dy / norm
    nx, ny = -uy, ux
    size = head_size(width)
    half = size / 2.0
    bx, by = x - ux * size, y - uy * size
    wing_a = (bx + nx * half, by + ny * half)
    wing_b = (bx - nx * half, by - ny * half)
    if head == "arrow":
        return [HeadPart("open", (wing_a, (x, y), wing_b))]
    if head == "triangle":
        return [HeadPart("filled", (wing_a, (x, y), wing_b))]
    if head == "dot":
        return [HeadPart("circle", ((x - ux * half, y - uy * half),), r=half * 0.8)]
    if head == "bar":
        return [HeadPart("open", ((x + nx * half, y + ny * half), (x - nx * half, y - ny * half)))]
    return []


def end_direction(
    points: list[tuple[float, float]], at_start: bool
) -> tuple[float, float, float, float] | None:
    """``(x, y, dx, dy)`` at the first (or last) point, pointing out of the line.

    The direction comes from the nearest point at least 1 unit away, else the
    farthest one; ``None`` when every point coincides.
    """
    if len(points) < 2:
        return None
    seq = points if at_start else points[::-1]
    x, y = seq[0]
    best: tuple[float, float] | None = None
    best_d = 0.0
    for px, py in seq[1:]:
        d = math.hypot(px - x, py - y)
        if d >= 1.0:
            best, best_d = (px, py), d
            break
        if d > best_d:
            best, best_d = (px, py), d
    if best is None or best_d < 1e-9:
        return None
    return (x, y, x - best[0], y - best[1])
