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
- **Ink** is drawn as ``geometry`` measures it, in ``page.z_order``: a filled
  ribbon for a real pen's round tip (``kinds/_ribbon.py``), a circle for a tap,
  else one path, or one segment per pressure change.
- **Frames** draw their border and title band; a *collapsed* frame draws only
  the band and hides its children (``structure.drawn_objects``), in the
  view, the bounds and every format.
- **Text** is drawn line by line from ``textlayout.draw_lines``: the same
  wrapped lines, the same x offset for every part, the board's list markers and
  indents, clipped to the stored box, in the board's font stack
  (``"Archivo Narrow", "DejaVu Sans"``). SVG names the families, and with
  ``embed_fonts=True`` carries the faces it uses as ``@font-face`` data URIs.
  PNG loads the shipped font files into the rasteriser; PDF embeds them.
- **PNG** is the SVG rasterised by ``resvg`` (``resvg-py``, MIT/Apache-2.0).
  A page holding SVG pictures is rasterised in a child process stopped after
  ``svgpdf.RASTER_TIMEOUT`` seconds (resvg holds the GIL: no thread can stop
  it); past that, each picture that cannot be drawn in time alone becomes a
  placeholder box. A page without SVG pictures is drawn in this process. PDF
  draws an SVG picture it cannot draw as paths as pixels, under the same
  timeout and a page budget of ``svgpdf.RASTER_BUDGET`` seconds, else as a box.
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
import time
from collections.abc import Sequence
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any

from apeSketch import svgpdf
from apeSketch.errors import DocumentError, RenderUnavailableError
from apeSketch.geometry import BBox, drawn_union_bbox
from apeSketch.kinds import kind_specs, spec_of
from apeSketch.kinds._render import PdfOut, SvgOut, num, pdf_font_name, rgb, xml_escape
from apeSketch.ops import SCHEMA_ID, UNITS
from apeSketch.structure import drawn_objects
from apeSketch.svgsafe import SVG_MIME
from apeSketch.textlayout import (
    FONT_STACK,
    all_font_file_names,
    font_file_bytes,
    font_file_names,
)
from apeSketch.types import Page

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

_num = num
_xml_escape = xml_escape


def page_bounds(page: Page) -> dict[str, float] | None:
    """Tight bounding box over everything on the page; None when empty.

    Uses ``geometry.drawn_bbox`` (strokes grown by their drawn width, texts by
    their measured box) so it agrees with what ``fit="content"`` shows.
    """
    box = drawn_union_bbox(drawn_objects(page))
    if box is None:
        return None
    return {"min_x": box.min_x, "min_y": box.min_y, "max_x": box.max_x, "max_y": box.max_y}


# --------------------------------------------------------------------------- view


def _finite(value: float, what: str) -> float:
    try:
        number = float(value)
    except OverflowError:  # a huge JSON integer
        raise DocumentError(f"{what} must be a finite number") from None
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
            box = drawn_union_bbox(drawn_objects(page))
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


# --------------------------------------------------------------------------- text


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
    out = SvgOut(parts=parts, assets=assets)
    for obj in drawn_objects(page):
        render = spec_of(obj).svg
        if render is not None:
            render(obj, out)
    if embed_fonts and out.fonts:
        parts.insert(1, f"<style>{_font_face_css(out.fonts)}</style>")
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
    size = (width, height)
    svg = _build_svg(page, view, size, assets=assets, embed_fonts=False, stretch=True)
    pictures = _svg_pictures(page, assets)
    with contextlib.ExitStack() as stack:
        files = [
            str(stack.enter_context(resources.as_file(_font_resource(name))))
            for name in all_font_file_names()
        ]
        args: dict[str, Any] = {"font_files": files, "skip_system_fonts": True}
        if not pictures:  # only what apeSketch draws itself: no guard needed
            return bytes(resvg.svg_to_bytes(svg_string=svg, **args))
        try:
            return svgpdf.run_resvg(resvg, svgpdf.RASTER_TIMEOUT, svg_string=svg, **args)
        except svgpdf.RasterTimeout:
            pass
        except svgpdf.RasterFailed as exc:
            raise DocumentError(f"PNG render failed: {exc}") from None
        # Too slow: find the pictures too slow on their own and draw boxes for them
        # (within RASTER_BUDGET; those it leaves untried get boxes too).
        deadline = time.monotonic() + svgpdf.RASTER_BUDGET
        slow: set[str] = set()
        for asset_id, (data, w, h) in pictures.items():
            timeout = min(svgpdf.RASTER_TIMEOUT, deadline - time.monotonic())
            if svgpdf.rasterise_svg(data, w * factor, h * factor, timeout=timeout) is None:
                slow.add(asset_id)
        slow = slow or set(pictures)
        boxed = _Placeholders(assets, slow)
        svg = _build_svg(page, view, size, assets=boxed, embed_fonts=False, stretch=True)
        try:
            return svgpdf.run_resvg(resvg, svgpdf.RASTER_TIMEOUT, svg_string=svg, **args)
        except (svgpdf.RasterTimeout, svgpdf.RasterFailed) as exc:
            raise DocumentError(f"PNG render failed: {exc}") from None


PLACEHOLDER_SVG_URI = "data:image/svg+xml;base64," + base64.b64encode(
    b'<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100" viewBox="0 0 100 100" '
    b'preserveAspectRatio="none"><rect width="100" height="100" fill="#eeeeee" '
    b'stroke="#999999" stroke-width="2"/><path d="M0 0L100 100M100 0L0 100" '
    b'stroke="#999999" stroke-width="1"/></svg>'
).decode("ascii")
"""What a picture that cannot be rasterised in time is drawn as (a grey box with a cross)."""


def _svg_pictures(page: Page, assets: Any | None) -> dict[str, tuple[bytes, float, float]]:
    """``asset_id -> (svg bytes, largest drawn width, height)`` of the page's SVG pictures."""
    get = getattr(assets, "get", None)
    found: dict[str, tuple[bytes, float, float]] = {}
    if get is None:
        return found
    for obj in drawn_objects(page):
        asset_id = getattr(obj, "asset_id", None)
        if not isinstance(asset_id, str):
            continue
        item = get(asset_id)
        if item is None or getattr(item, "mime", None) != SVG_MIME:
            continue
        _, w, h = found.get(asset_id, (b"", 0.0, 0.0))
        width, height = float(getattr(obj, "width", 0.0)), float(getattr(obj, "height", 0.0))
        found[asset_id] = (item.data, max(w, width), max(h, height))
    return found


class _Placeholders:
    """``assets`` with the pictures in ``boxed`` drawn as ``PLACEHOLDER_SVG_URI``."""

    def __init__(self, assets: Any, boxed: set[str]) -> None:
        self.assets = assets
        self.boxed = boxed

    def data_uri(self, asset_id: str) -> str | None:
        if asset_id in self.boxed:
            return PLACEHOLDER_SVG_URI
        data_uri = getattr(self.assets, "data_uri", None)
        return None if data_uri is None else data_uri(asset_id)

    def get(self, asset_id: str) -> Any:
        return self.assets.get(asset_id)


def _font_resource(name: str) -> Any:
    return resources.files("apeSketch").joinpath("host", "static", "fonts", name)


# --------------------------------------------------------------------------- PDF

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
    return pages_to_pdf([page], assets=assets, fit=fit, scale=scale, margin=margin)


def pages_to_pdf(
    pages: Sequence[Page],
    *,
    assets: Any | None = None,
    fit: Fit = "page",
    scale: float = 1.0,
    margin: float = CONTENT_MARGIN,
) -> bytes:
    """Draw several pages as one *vector* PDF, a PDF page each, in order (spec item 17).

    Each page is drawn as :func:`page_to_pdf` draws it, ``fit`` and ``scale``
    applied to each (a region crops every page alike). Every PDF page is
    checked against ``MAX_PDF_POINTS`` before anything is drawn.
    """
    if not pages:
        raise DocumentError("a PDF needs at least one page")
    rl_canvas = _require("reportlab.pdfgen.canvas", "PDF")
    pdfmetrics = _require("reportlab.pdfbase.pdfmetrics", "PDF")
    ttfonts = _require("reportlab.pdfbase.ttfonts", "PDF")
    utils = _require("reportlab.lib.utils", "PDF")
    factor = check_scale(scale)
    unit = PDF_POINTS_PER_PX * factor
    views = [resolve_view(page, fit, margin=margin) for page in pages]
    for view in views:
        w_pt, h_pt = view.width * unit, view.height * unit
        if max(w_pt, h_pt) > MAX_PDF_POINTS:
            raise DocumentError(
                f"PDF page of {_num(w_pt)} x {_num(h_pt)} pt is over the "
                f"{_num(MAX_PDF_POINTS)} pt limit; lower the scale or crop with a region"
            )
    for name in all_font_file_names():
        reg = pdf_font_name(name)
        if reg not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(ttfonts.TTFont(reg, io.BytesIO(font_file_bytes(name))))
    buf = io.BytesIO()
    first = views[0]
    pdf = rl_canvas.Canvas(
        buf, pagesize=(first.width * unit, first.height * unit), invariant=1, pageCompression=1
    )
    pdf.setTitle("apeSketch board")
    pdf.setCreator("apeSketch")
    deadline = time.monotonic() + svgpdf.RASTER_BUDGET
    for page, view in zip(pages, views, strict=True):
        w_pt, h_pt = view.width * unit, view.height * unit
        pdf.setPageSize((w_pt, h_pt))
        # Page px space, y down, origin at the view's top-left.
        pdf.translate(0, h_pt)
        pdf.scale(unit, -unit)
        pdf.translate(-view.min_x, -view.min_y)
        pdf.setFillColorRGB(*rgb(page.background))
        pdf.rect(view.min_x, view.min_y, view.width, view.height, stroke=0, fill=1)
        out = PdfOut(pdf=pdf, utils=utils, assets=assets, scale=factor, raster_deadline=deadline)
        for obj in drawn_objects(page):
            render = spec_of(obj).pdf
            if render is not None:
                render(obj, out)
        pdf.showPage()
    pdf.save()
    return buf.getvalue()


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
    counts = {f"{spec.name}_count": len(page.by_kind[spec.name]) for spec in kind_specs()}
    ink = {
        "schema": SCHEMA_ID,
        "units": UNITS,
        "revision": revision,
        "page": page.to_dict(),
        **counts,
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
        **counts,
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
