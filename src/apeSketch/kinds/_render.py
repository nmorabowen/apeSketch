"""What a kind's export renderers draw into, and the formatting they share.

``export.page_to_svg`` makes one :class:`SvgOut` per page and hands it to each
object's ``KindSpec.svg`` in z-order; ``export.page_to_pdf`` does the same with
a :class:`PdfOut`. PNG is the SVG rasterised, so a kind draws PNG through its
SVG renderer. Nothing here imports the rest of apeSketch.
"""

from __future__ import annotations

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
    picture drawn as pixels sizes them from it.
    """

    pdf: Any
    utils: Any
    assets: Any | None = None
    scale: float = 1.0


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
