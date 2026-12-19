"""Document egress: SVG, PNG and PDF render, and the agent bundle.

Reading a Document into files for agents (and humans) lives here so the
Document itself stays a pure op-log state machine. The host's export
endpoints use these functions too: nothing outside this module builds SVG
by hand.

What is drawn, and where (spec 0.4):

- **View.** ``fit="page"`` is the page rectangle (``0 0 width height``),
  ``fit="content"`` the union of every object's box, text measured by
  ``textlayout`` so nothing the board shows is cut, plus ``margin``; a
  ``(x, y, width, height)`` region is that rectangle exactly. ``scale`` sets
  the output's ``width`` / ``height`` (CSS px for SVG, pixels for PNG, 0.75 pt
  per px for PDF) and never the geometry.
- **Ink** is drawn as ``geometry`` measures it (one path, or one segment per
  pressure change), in ``page.z_order``.
- **Text** is drawn line by line from ``textlayout.draw_lines``: the same
  wrapped lines, the same x offset for every part, the board's list markers and
  indents, clipped to the stored box, in the board's font stack
  (``"Archivo Narrow", "DejaVu Sans"``). SVG names the families, and with
  ``embed_fonts=True`` carries the faces it uses as ``@font-face`` data URIs.
  PNG loads the shipped font files into the rasteriser; PDF embeds them.
- **PNG** is the SVG rasterised by ``resvg`` (``resvg-py``, MIT/Apache-2.0).
  **PDF** is *vector*: ``reportlab`` (BSD) draws the same shapes, text and
  images, with the shipped fonts embedded (subset). Both come from the
  ``[render]`` extra and raise ``RenderUnavailableError`` naming it when missing.
  PDF text is placed part by part at the layout's x offsets, so ligatures
  (``ff``, ``ffi``) show as separate letters there.
"""

from __future__ import annotations

import base64
import contextlib
import importlib
import io
import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apeSketch.errors import DocumentError, RenderUnavailableError
from apeSketch.geometry import (
    BBox,
    pressure_varies,
    stroke_tip,
    uniform_stroke_width,
    union_bbox,
    width_at_pressure,
)
from apeSketch.ops import SCHEMA_ID, UNITS
from apeSketch.textlayout import (
    BASELINE_RATIO,
    FONT_STACK,
    all_font_file_names,
    draw_lines,
    font_file_bytes,
    font_file_names,
    font_segments,
    measure_text,
    measured_text_box,
)
from apeSketch.types import ImageObject, Page, Stroke, TextObject

if TYPE_CHECKING:
    from apeSketch.document import Document

Fit = str | Sequence[float]
"""``"page"``, ``"content"`` or a region ``(x, y, width, height)``."""

CONTENT_MARGIN = 24.0
"""Page px added around the content box of ``fit="content"``."""

MAX_RASTER_PIXELS = 50_000_000
"""Largest PNG (width x height) the host renders; a bigger ask is refused."""

PDF_POINTS_PER_PX = 0.75
"""CSS px to PDF points (96 dpi)."""

MAX_PDF_POINTS = 14400.0
"""PDF 1.6 page limit (200 in) on either side."""

BUNDLE_MAX_SIDE = 4096
"""``write_agent_bundle`` shrinks ``board.png`` so neither side exceeds this."""

_CSS_FAMILY = ", ".join(f"'{name}'" for name in FONT_STACK)
_CSS_FALLBACK_FIRST = ", ".join(f"'{name}'" for name in reversed(FONT_STACK))


def page_bounds(page: Page) -> dict[str, float] | None:
    """Tight bounding box over everything on the page; None when empty.

    Uses ``geometry.bbox`` (strokes grown by their drawn width, texts by their
    measured box) so it agrees with what ``fit="content"`` shows.
    """
    box = union_bbox(page.objects(), text_measure=measured_text_box)
    if box is None:
        return None
    return {"min_x": box.min_x, "min_y": box.min_y, "max_x": box.max_x, "max_y": box.max_y}


# --------------------------------------------------------------------------- view


def _finite(value: float, what: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise DocumentError(f"{what} must be a finite number")
    return number


def check_scale(scale: float) -> float:
    """``scale`` as a positive finite float, else ``DocumentError``."""
    value = _finite(scale, "scale")
    if value <= 0:
        raise DocumentError("scale must be greater than 0")
    return value


def resolve_view(page: Page, fit: Fit = "page", *, margin: float = CONTENT_MARGIN) -> BBox:
    """The page-space rectangle an export shows.

    ``"content"`` falls back to the page rectangle when the page is empty.
    """
    if isinstance(fit, str):
        if fit == "page":
            return BBox(0.0, 0.0, float(page.width), float(page.height))
        if fit == "content":
            box = union_bbox(page.objects(), text_measure=measured_text_box)
            if box is None:
                return BBox(0.0, 0.0, float(page.width), float(page.height))
            pad = max(0.0, _finite(margin, "margin"))
            return BBox(box.min_x - pad, box.min_y - pad, box.max_x + pad, box.max_y + pad)
        raise DocumentError(f"fit must be 'page', 'content' or a region, not {fit!r}")
    values = [_finite(v, "region") for v in fit]
    if len(values) != 4:
        raise DocumentError("region must be x, y, width, height")
    x, y, w, h = values
    if w <= 0 or h <= 0:
        raise DocumentError("region width and height must be greater than 0")
    return BBox(x, y, x + w, y + h)


def pixel_size(view: BBox, scale: float) -> tuple[int, int]:
    """Output size in whole pixels of ``view`` at ``scale`` (at least 1 x 1)."""
    return max(1, round(view.width * scale)), max(1, round(view.height * scale))


def parse_region(raw: str) -> tuple[float, float, float, float]:
    """``"x,y,w,h"`` as a region tuple; ``DocumentError`` when it is not four numbers."""
    parts = [p for p in re.split(r"[,\s]+", raw.strip()) if p]
    try:
        x, y, w, h = (float(p) for p in parts)
    except ValueError:
        raise DocumentError("region must be four numbers: x,y,width,height") from None
    return x, y, w, h


def _num(value: float) -> str:
    """A compact decimal: at most 2 places, no trailing zeros."""
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _svg_color(value: str) -> str:
    """A stroke colour safe for an SVG attribute: ``#rgb``/``#rrggbb``/``#rrggbbaa`` or black."""
    return value.strip() if _COLOR_RE.match(value.strip()) else "#000000"


def _xml_escape(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


# ---------------------------------------------------------------------------- ink


@dataclass(frozen=True, slots=True)
class _Shape:
    """One thing the ink draws: a stroked polyline or a filled quad."""

    stroke_id: str
    kind: str
    tip: str
    points: tuple[tuple[float, float], ...]
    color: str
    opacity: str
    filled: bool = False
    width: float = 0.0
    cap: str = "round"
    join: str = "round"


def _stroke_shapes(stroke: Stroke) -> list[_Shape]:
    tip = stroke_tip(stroke)
    kind = stroke.style.kind or "pen"
    opacity = "0.7" if kind == "chalk" else "1"
    cap = "butt" if tip == "chisel" else ("square" if tip == "square" else "round")
    join = "miter" if tip == "square" else "round"
    color = stroke.style.color
    sid = stroke.stroke_id
    pts = stroke.points
    if not pressure_varies(stroke) or len(pts) < 2:
        return [
            _Shape(
                sid,
                kind,
                tip,
                tuple((p.x, p.y) for p in pts),
                color,
                opacity,
                width=uniform_stroke_width(stroke),
                cap=cap,
                join=join,
            )
        ]
    out: list[_Shape] = []
    for a, b in zip(pts, pts[1:], strict=False):
        width = width_at_pressure(stroke.style.width, (a.pressure + b.pressure) * 0.5, kind, tip)
        if tip == "chisel":
            length = math.hypot(b.x - a.x, b.y - a.y) or 1.0
            nx = (-(b.y - a.y) / length) * width * 0.55
            ny = ((b.x - a.x) / length) * width * 0.55
            quad = (
                (a.x - nx, a.y - ny),
                (a.x + nx, a.y + ny),
                (b.x + nx, b.y + ny),
                (b.x - nx, b.y - ny),
            )
            out.append(_Shape(sid, kind, tip, quad, color, opacity, filled=True))
        else:
            out.append(
                _Shape(
                    sid, kind, tip, ((a.x, a.y), (b.x, b.y)), color, opacity,
                    width=width, cap=cap, join=join,
                )
            )  # fmt: skip
    return out


def _append_stroke_svg(parts: list[str], stroke: Stroke) -> None:
    for shape in _stroke_shapes(stroke):
        head = (
            f'<path data-stroke-id="{_xml_escape(shape.stroke_id)}" '
            f'data-kind="{_xml_escape(shape.kind)}" data-tip="{_xml_escape(shape.tip)}"'
        )
        if shape.filled:
            pts = [f"{x:.2f},{y:.2f}" for x, y in shape.points]
            d = f"M{pts[0]} L{pts[1]} L{pts[2]} L{pts[3]} Z"
            parts.append(
                f'{head} d="{d}" fill="{_svg_color(shape.color)}" stroke="none" '
                f'fill-opacity="{shape.opacity}"/>'
            )
            continue
        d = " ".join(
            f"{'M' if i == 0 else 'L'}{x:.2f},{y:.2f}" for i, (x, y) in enumerate(shape.points)
        )
        parts.append(
            f'{head} d="{d}" fill="none" stroke="{_svg_color(shape.color)}" '
            f'stroke-width="{shape.width:.3f}" stroke-opacity="{shape.opacity}" '
            f'stroke-linecap="{_xml_escape(shape.cap)}" '
            f'stroke-linejoin="{_xml_escape(shape.join)}"/>'
        )


# --------------------------------------------------------------------------- text


def _append_text_svg(
    parts: list[str], text: TextObject, index: int, fonts: set[str]
) -> None:
    lines = draw_lines(text)
    body: list[str] = []
    for line_no, line in enumerate(lines):
        placed = list(line.runs)
        if line.marker is not None:
            placed.insert(0, line.marker)
        for head in placed:
            if not head.text.strip():
                continue
            marked = ' data-marker="1"' if head is line.marker else ""
            baseline = line.top + BASELINE_RATIO * head.font_size
            # One element per word and font stretch, each at its layout x, as the board
            # draws it. Not one per line: resvg kerns (it ignores font-kerning) and falls
            # back for a whole element, so a long element would drift from the layout
            # and draw a line with one Greek letter all in DejaVu.
            x = head.x
            for name, segment in font_segments(head.text, bold=head.bold, italic=head.italic):
                fonts.add(name)
                family = _CSS_FAMILY if name.startswith("Archivo") else _CSS_FALLBACK_FIRST
                body.append(
                    f'<text data-line="{line_no}"{marked} '
                    f'x="{_num(x)}" y="{_num(baseline)}" '
                    f'fill="{_xml_escape(head.color)}" '
                    f'font-size="{_num(head.font_size)}" '
                    f'font-weight="{"700" if head.bold else "400"}" '
                    f'font-style="{"italic" if head.italic else "normal"}" '
                    f'font-family="{family}" font-kerning="none">'
                    f"{_xml_escape(segment)}</text>"
                )
                x += measure_text(
                    segment, font_size=head.font_size, bold=head.bold, italic=head.italic
                )
    if not body:
        # Nothing to see (empty, or below its box): the id stays in the draw order.
        parts.append(f'<g data-text-id="{_xml_escape(text.text_id)}"/>')
        return
    clip = f"ape-clip-{index}"
    parts.append(
        f'<clipPath id="{clip}"><rect x="{_num(text.x)}" y="{_num(text.y)}" '
        f'width="{_num(text.width)}" height="{_num(text.height)}"/></clipPath>'
    )
    parts.append(f'<g data-text-id="{_xml_escape(text.text_id)}" clip-path="url(#{clip})">')
    parts.extend(body)
    parts.append("</g>")


def _font_face_css(files: set[str]) -> str:
    rules: list[str] = []
    for bold in (False, True):
        for italic in (False, True):
            for family, name in zip(FONT_STACK, font_file_names(bold, italic), strict=True):
                if name not in files:
                    continue
                data = base64.b64encode(font_file_bytes(name)).decode("ascii")
                rules.append(
                    f'@font-face{{font-family:"{family}";'
                    f"font-style:{'italic' if italic else 'normal'};"
                    f"font-weight:{700 if bold else 400};"
                    f'src:url(data:font/ttf;base64,{data}) format("truetype")}}'
                )
    return "".join(rules)


# ------------------------------------------------------------------------- images


def _append_image_svg(parts: list[str], image: ImageObject, *, assets: Any | None) -> None:
    href = None
    if assets is not None and hasattr(assets, "data_uri"):
        href = assets.data_uri(image.asset_id)
    if not href:
        href = f"/api/asset/{image.asset_id}"
    parts.append(
        f'<image data-image-id="{_xml_escape(image.image_id)}" '
        f'data-asset-id="{_xml_escape(image.asset_id)}" '
        f'href="{_xml_escape(href)}" x="{image.x:.2f}" y="{image.y:.2f}" '
        f'width="{image.width:.2f}" height="{image.height:.2f}" '
        f'preserveAspectRatio="none"/>'
    )


# --------------------------------------------------------------------------- SVG


def page_to_svg(
    page: Page,
    *,
    assets: Any | None = None,
    fit: Fit = "page",
    scale: float = 1.0,
    margin: float = CONTENT_MARGIN,
    embed_fonts: bool = False,
) -> str:
    """Render one page as standalone SVG, every object in ``page.z_order`` (bottom first).

    ``fit`` picks the view (see the module docstring); ``scale`` multiplies the
    ``width`` / ``height`` attributes only. ``assets`` may provide
    ``data_uri(asset_id)`` to inline images; otherwise image hrefs point at the
    host's ``/api/asset/`` route. ``embed_fonts`` adds the faces the text uses as
    ``@font-face`` data URIs so the file draws the same without the fonts installed.
    """
    view = resolve_view(page, fit, margin=margin)
    factor = check_scale(scale)
    return _build_svg(
        page,
        view,
        (view.width * factor, view.height * factor),
        assets=assets,
        embed_fonts=embed_fonts,
    )


def _build_svg(
    page: Page,
    view: BBox,
    size: tuple[float, float],
    *,
    assets: Any | None,
    embed_fonts: bool,
    stretch: bool = False,
) -> str:
    """The SVG of ``view`` drawn ``size`` wide and high (``stretch``: fill it exactly)."""
    fill = ' preserveAspectRatio="none"' if stretch else ""
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{_num(size[0])}" '
        f'height="{_num(size[1])}" '
        f'viewBox="{_num(view.min_x)} {_num(view.min_y)} {_num(view.width)} {_num(view.height)}"'
        f"{fill}>",
        f'<rect x="{_num(view.min_x)}" y="{_num(view.min_y)}" width="{_num(view.width)}" '
        f'height="{_num(view.height)}" fill="{_xml_escape(page.background)}"/>',
    ]
    fonts: set[str] = set()
    clips = 0
    for obj in page.objects():
        if isinstance(obj, ImageObject):
            _append_image_svg(parts, obj, assets=assets)
        elif isinstance(obj, TextObject):
            _append_text_svg(parts, obj, clips, fonts)
            clips += 1
        elif obj.points:
            _append_stroke_svg(parts, obj)
    if embed_fonts and fonts:
        parts.insert(1, f"<style>{_font_face_css(fonts)}</style>")
    parts.append("</svg>")
    return "\n".join(parts)


# --------------------------------------------------------------------------- PNG


def _require(module: str, what: str) -> Any:
    try:
        return importlib.import_module(module)
    except ImportError:
        raise RenderUnavailableError(
            f"{what} export needs the 'render' extra: pip install 'apeSketch[render]'"
        ) from None


def render_available() -> bool:
    """True when both the PNG and the PDF backends of the ``[render]`` extra import."""
    for name in ("resvg_py", "reportlab"):
        try:
            importlib.import_module(name)
        except ImportError:
            return False
    return True


def png_available() -> bool:
    try:
        importlib.import_module("resvg_py")
    except ImportError:
        return False
    return True


def page_to_png(
    page: Page,
    *,
    assets: Any | None = None,
    fit: Fit = "page",
    scale: float = 1.0,
    margin: float = CONTENT_MARGIN,
) -> bytes:
    """Rasterise the page to PNG: ``round(width * scale)`` x ``round(height * scale)`` pixels.

    The SVG of ``page_to_svg`` is drawn by resvg with the shipped font files loaded
    (system fonts are skipped, so the output does not depend on the machine).
    ``DocumentError`` when the image would exceed ``MAX_RASTER_PIXELS``;
    ``RenderUnavailableError`` when the ``[render]`` extra is missing.
    """
    resvg = _require("resvg_py", "PNG")
    view = resolve_view(page, fit, margin=margin)
    factor = check_scale(scale)
    width, height = pixel_size(view, factor)
    if width * height > MAX_RASTER_PIXELS:
        raise DocumentError(
            f"PNG of {width} x {height} px is over the {MAX_RASTER_PIXELS} px limit; "
            "lower the scale or crop with a region"
        )
    # Whole-pixel width and height in the SVG itself: the PNG is exactly that size.
    svg = _build_svg(page, view, (width, height), assets=assets, embed_fonts=False, stretch=True)
    with contextlib.ExitStack() as stack:
        files = [
            str(stack.enter_context(resources.as_file(_font_resource(name))))
            for name in all_font_file_names()
        ]
        data = resvg.svg_to_bytes(
            svg_string=svg,
            font_files=files,
            skip_system_fonts=True,
        )
    return bytes(data)


def _font_resource(name: str) -> Any:
    return resources.files("apeSketch").joinpath("host", "static", "fonts", name)


# --------------------------------------------------------------------------- PDF

_COLOR_RE = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")


def _rgb(color: str) -> tuple[float, float, float]:
    match = _COLOR_RE.match(color.strip())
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


def _pdf_font_name(file: str) -> str:
    return "apeSketch-" + file.removesuffix(".ttf")


_PDF_CAP = {"butt": 0, "round": 1, "square": 2}
_PDF_JOIN = {"miter": 0, "round": 1}


def page_to_pdf(
    page: Page,
    *,
    assets: Any | None = None,
    fit: Fit = "page",
    scale: float = 1.0,
    margin: float = CONTENT_MARGIN,
) -> bytes:
    """Draw the page as a one-page *vector* PDF (reportlab, fonts embedded).

    Strokes are paths, images are placed as images, text is real text in the
    shipped fonts, clipped to its box. The page is the view at ``scale * 0.75``
    points per page px. Output is deterministic (``invariant`` mode: no dates).
    """
    rl_canvas = _require("reportlab.pdfgen.canvas", "PDF")
    pdfmetrics = _require("reportlab.pdfbase.pdfmetrics", "PDF")
    ttfonts = _require("reportlab.pdfbase.ttfonts", "PDF")
    utils = _require("reportlab.lib.utils", "PDF")
    view = resolve_view(page, fit, margin=margin)
    factor = check_scale(scale)
    unit = PDF_POINTS_PER_PX * factor
    w_pt, h_pt = view.width * unit, view.height * unit
    if max(w_pt, h_pt) > MAX_PDF_POINTS:
        raise DocumentError(
            f"PDF page of {_num(w_pt)} x {_num(h_pt)} pt is over the {_num(MAX_PDF_POINTS)} pt "
            "limit; lower the scale or crop with a region"
        )
    for name in all_font_file_names():
        reg = _pdf_font_name(name)
        if reg not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(ttfonts.TTFont(reg, io.BytesIO(font_file_bytes(name))))
    buf = io.BytesIO()
    pdf = rl_canvas.Canvas(buf, pagesize=(w_pt, h_pt), invariant=1, pageCompression=1)
    pdf.setTitle("apeSketch board")
    pdf.setCreator("apeSketch")
    # Page px space, y down, origin at the view's top-left.
    pdf.translate(0, h_pt)
    pdf.scale(unit, -unit)
    pdf.translate(-view.min_x, -view.min_y)
    pdf.setFillColorRGB(*_rgb(page.background))
    pdf.rect(view.min_x, view.min_y, view.width, view.height, stroke=0, fill=1)
    for obj in page.objects():
        if isinstance(obj, ImageObject):
            _pdf_image(pdf, utils, obj, assets)
        elif isinstance(obj, TextObject):
            _pdf_text(pdf, obj)
        elif obj.points:
            _pdf_stroke(pdf, obj)
    pdf.showPage()
    pdf.save()
    return buf.getvalue()


def _pdf_stroke(pdf: Any, stroke: Stroke) -> None:
    for shape in _stroke_shapes(stroke):
        alpha = float(shape.opacity)
        pdf.saveState()
        if shape.filled:
            pdf.setFillColorRGB(*_rgb(shape.color))
            pdf.setFillAlpha(alpha)
            path = pdf.beginPath()
            path.moveTo(*shape.points[0])
            for point in shape.points[1:]:
                path.lineTo(*point)
            path.close()
            pdf.drawPath(path, stroke=0, fill=1)
        elif len(shape.points) >= 2:
            pdf.setStrokeColorRGB(*_rgb(shape.color))
            pdf.setStrokeAlpha(alpha)
            pdf.setLineWidth(shape.width)
            pdf.setLineCap(_PDF_CAP[shape.cap])
            pdf.setLineJoin(_PDF_JOIN[shape.join])
            path = pdf.beginPath()
            path.moveTo(*shape.points[0])
            for point in shape.points[1:]:
                path.lineTo(*point)
            pdf.drawPath(path, stroke=1, fill=0)
        pdf.restoreState()


def _pdf_text(pdf: Any, text: TextObject) -> None:
    lines = draw_lines(text)
    if not lines:
        return
    pdf.saveState()
    clip = pdf.beginPath()
    clip.rect(text.x, text.y, text.width, text.height)
    pdf.clipPath(clip, stroke=0, fill=0)
    for line in lines:
        placed = list(line.runs)
        if line.marker is not None:
            placed.insert(0, line.marker)
        for run in placed:
            if not run.text.strip():
                continue
            pdf.setFillColorRGB(*_rgb(run.color))
            baseline = line.top + BASELINE_RATIO * run.font_size
            x = run.x
            for name, segment in font_segments(run.text, bold=run.bold, italic=run.italic):
                reg = _pdf_font_name(name)
                pdf.saveState()
                pdf.translate(x, baseline)
                pdf.scale(1, -1)  # the page space is y-down; text must not mirror
                pdf.setFont(reg, run.font_size)
                pdf.drawString(0, 0, segment)
                pdf.restoreState()
                x += pdf.stringWidth(segment, reg, run.font_size)
    pdf.restoreState()


def _pdf_image(pdf: Any, utils: Any, image: ImageObject, assets: Any | None) -> None:
    item = assets.get(image.asset_id) if assets is not None and hasattr(assets, "get") else None
    if item is None:
        return
    try:
        reader = utils.ImageReader(io.BytesIO(item.data))
    except Exception:  # an image reportlab/Pillow cannot decode is left out, not fatal
        return
    pdf.saveState()
    pdf.translate(image.x, image.y + image.height)
    pdf.scale(1, -1)
    pdf.drawImage(reader, 0, 0, width=image.width, height=image.height, mask="auto")
    pdf.restoreState()


# ------------------------------------------------------------------------- bundle


def write_agent_bundle(
    document: Document, out_dir: str | Path, *, assets: Any | None = None
) -> dict[str, Any]:
    """Write the board for agents: ``ink.json``, ``board.svg``, ``board.png``, ``manifest.json``.

    The picture shows the whole content (``fit="content"``: objects outside the
    page rectangle included), and ``manifest["view"]`` gives its page-space
    rectangle so a pixel maps back to page coordinates. ``board.png`` is written
    when the ``[render]`` extra is installed (at most ``BUNDLE_MAX_SIDE`` px a side);
    without it the bundle is the SVG alone.
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    revision, page = document.page_snapshot()
    ink_path = out / "ink.json"
    svg_path = out / "board.svg"
    png_path = out / "board.png"
    manifest_path = out / "manifest.json"

    view = resolve_view(page, "content")
    bundle_scale = min(1.0, BUNDLE_MAX_SIDE / max(view.width, view.height))
    ink = {
        "schema": SCHEMA_ID,
        "units": UNITS,
        "revision": revision,
        "page": page.to_dict(),
        "stroke_count": len(page.strokes),
        "image_count": len(page.images),
        "text_count": len(page.texts),
        "bounds": page_bounds(page),
    }
    ink_path.write_text(json.dumps(ink, indent=2), encoding="utf-8")
    svg_path.write_text(
        page_to_svg(page, assets=assets, fit="content", embed_fonts=True), encoding="utf-8"
    )
    manifest: dict[str, Any] = {
        "revision": revision,
        "page_id": page.page_id,
        "page_size": {"width": page.width, "height": page.height},
        "stroke_count": len(page.strokes),
        "image_count": len(page.images),
        "text_count": len(page.texts),
        "view": view.to_dict(),
        "ink": str(ink_path.name),
        "board": str(svg_path.name),
        "board_format": "svg",
    }
    if png_available():
        png_path.write_bytes(
            page_to_png(page, assets=assets, fit="content", scale=bundle_scale)
        )
        manifest["board_png"] = str(png_path.name)
        manifest["board_png_scale"] = bundle_scale
    elif png_path.exists():
        png_path.unlink()  # a stale picture of an older revision would mislead
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return manifest
