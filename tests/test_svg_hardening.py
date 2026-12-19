"""SVG pictures that would break or stall export (review findings 4 and 5).

Finding 4: a number no renderer can draw (``1e999``, ``scale(1e308)`` twice, a
subnormal ``viewBox``) failed the PDF export of the whole page. Finding 5:
patterns nested in patterns, or costly filters, stalled resvg for minutes.
"""

from __future__ import annotations

import io
import time
from dataclasses import dataclass
from pathlib import Path

import pytest

from apeSketch import svgpdf, svgsafe
from apeSketch.assets import AssetStore
from apeSketch.document import Document
from apeSketch.export import page_to_pdf, page_to_png
from apeSketch.ops import AddImage
from apeSketch.svgsafe import SVG_MIME, SvgRefused, sanitize_svg

TYPST_EQUATION = Path(__file__).parent / "fixtures" / "typst_equation.svg"
NS = 'xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"'
BOX = 'viewBox="0 0 10 10"'

# The review's inputs: each passed the sanitiser and failed page_to_pdf.
OVERFLOWING = {
    "coordinate": '<path d="M0 0 L1e999 5" stroke="black"/>',
    "transform": '<path d="M0 0 L5 5" stroke="black" transform="scale(1e308) scale(1e308)"/>',
    "stroke-width": '<path d="M0 0 L5 5" stroke="black" stroke-width="1e999"/>',
    "miterlimit": '<path d="M0 0 L5 5 L0 9" stroke="black" stroke-miterlimit="1e999"/>',
    "dasharray": '<path d="M0 0 L5 5" stroke="black" stroke-dasharray="1e999 1"/>',
    "rotate": '<rect width="5" height="5" transform="rotate(1e308)"/>',
}


def _svg(body: str, attrs: str = BOX) -> bytes:
    return f"<svg {NS} {attrs}>{body}</svg>".encode()


def _clean(body: str, attrs: str = BOX) -> str:
    return sanitize_svg(_svg(body, attrs)).decode("utf-8")


@dataclass
class _Item:
    data: bytes
    mime: str = SVG_MIME


class _RawAssets:
    """An asset store that skips the sanitiser: what svgpdf must survive on its own."""

    def __init__(self, data: bytes) -> None:
        self.item = _Item(data)

    def get(self, asset_id: str) -> _Item:
        del asset_id
        return self.item

    def data_uri(self, asset_id: str) -> str | None:
        del asset_id
        return None


def _one_picture_page() -> Document:
    doc = Document()
    doc.apply(AddImage(image_id="i", asset_id="a", x=10, y=10, width=100, height=100))
    return doc


def _canvas() -> object:
    canvas = pytest.importorskip("reportlab.pdfgen.canvas")
    return canvas.Canvas(io.BytesIO())


# ------------------------------------------------------------ finding 4: the sanitiser


@pytest.mark.parametrize("name", sorted(OVERFLOWING))
def test_sanitiser_drops_numbers_no_renderer_can_draw(name: str) -> None:
    out = _clean(OVERFLOWING[name])
    assert "1e999" not in out and "1e308" not in out
    assert "<path" in out or "<rect" in out  # the element stays, the attribute goes


def test_sanitiser_keeps_ordinary_numbers_and_colours() -> None:
    out = _clean(
        '<path d="M0 0 L1e8 5" stroke="#1e9999" stroke-width="2" transform="scale(1e-30)"/>'
        '<rect width="1" height="1" style="stroke-width:1e999;fill:#2e1234"/>'
    )
    assert 'd="M0 0 L1e8 5"' in out and 'stroke="#1e9999"' in out
    assert 'transform="scale(1e-30)"' in out
    assert 'style="fill:#2e1234"' in out  # the huge declaration is dropped, not the style


def test_sanitiser_drops_a_viewbox_too_small_to_scale() -> None:
    out = _clean('<rect width="5" height="5"/>', 'viewBox="0 0 1e-320 1e-320"')
    assert "viewBox" not in out and 'width="300" height="150"' in out
    out = _clean("", 'width="1e-320" height="1e999"')
    assert 'width="300" height="150"' in out
    assert 'viewBox="0 0 0.001 2"' in _clean("", 'viewBox="0 0 0.001 2"')


def test_the_typst_equation_is_unchanged_and_still_vector() -> None:
    raw = TYPST_EQUATION.read_bytes()
    once = sanitize_svg(raw)
    assert sanitize_svg(once) == once
    assert once.count(b"<use") == 18 and once.count(b"<path") == raw.count(b"<path")
    assert len(svgpdf.plan_svg(once)) == 19
    pdf = _canvas()
    assert svgpdf.draw_svg(pdf, once, 0, 0, 479, 68)


# ------------------------------------------------------------ finding 4: svgpdf alone


@pytest.mark.parametrize("name", sorted(OVERFLOWING))
def test_svgpdf_refuses_what_it_cannot_draw_without_touching_the_canvas(name: str) -> None:
    raw = _svg(OVERFLOWING[name])  # not sanitised: svgpdf must hold on its own
    with pytest.raises(svgpdf.Unsupported):
        svgpdf.plan_svg(raw)
    pdf = _canvas()
    before = (list(pdf._code), len(pdf.state_stack))  # type: ignore[attr-defined]
    assert not svgpdf.draw_svg(pdf, raw, 0, 0, 100, 100)
    assert (list(pdf._code), len(pdf.state_stack)) == before  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "body, attrs",
    [
        ('<rect width="5" height="5"/>', 'viewBox="0 0 1e-320 1e-320"'),
        ('<rect width="5" height="5"/>', 'width="1e-320" height="5"'),
        ('<g transform="scale(1e8)">' * 40 + '<rect width="5" height="5"/>' + "</g>" * 40, BOX),
        ('<path d="M0 0 A1e-300 1e-300 0 0 1 5 5" stroke="black"/>', BOX),
        ('<rect width="5" height="5" transform="skewX(90)"/>', BOX),
        ('<rect width="5" height="5" fill="rgb(nan,0,0)"/>', BOX),
    ],
)
def test_svgpdf_checks_composed_values_before_drawing(body: str, attrs: str) -> None:
    for data in (_svg(body, attrs), sanitize_svg(_svg(body, attrs))):
        try:
            items = svgpdf.plan_svg(data)
        except svgpdf.Unsupported:
            continue
        for item in items:  # whatever it plans is drawable
            assert all(abs(v) <= svgpdf.MAX_MATRIX for v in item.ctm)
            assert all(abs(v) <= svgpdf.MAX_MATRIX for seg in item.segments for v in seg[1:])


def test_a_failure_while_drawing_leaves_the_canvas_as_it_was() -> None:
    canvas = pytest.importorskip("reportlab.pdfgen.canvas")

    class Failing(canvas.Canvas):
        def drawPath(self, *args: object, **kwargs: object) -> None:  # noqa: N802
            super().drawPath(*args, **kwargs)
            raise OverflowError("cannot convert float infinity to integer")

    pdf = Failing(io.BytesIO())
    pdf.setFillColorRGB(0.2, 0.3, 0.4)
    before = (list(pdf._code), len(pdf.state_stack), pdf._fillColorObj)
    data = sanitize_svg(_svg('<rect width="5" height="5" fill="red"/>'))
    assert not svgpdf.draw_svg(pdf, data, 0, 0, 10, 10)
    assert (list(pdf._code), len(pdf.state_stack), pdf._fillColorObj) == before


def test_the_reviews_picture_no_longer_fails_the_page(tmp_path: Path) -> None:
    pytest.importorskip("reportlab")
    store = AssetStore(tmp_path)
    raw = _svg('<path d="M0 0 L1e999 5" stroke="black"/>')
    asset = store.put_bytes(raw, "image/svg+xml").asset_id
    doc = Document()
    doc.apply(AddImage(image_id="i", asset_id=asset, x=0, y=0, width=100, height=100))
    assert page_to_pdf(doc.page(), assets=store).startswith(b"%PDF-")


@pytest.mark.parametrize("name", sorted(OVERFLOWING))
def test_an_unsanitised_picture_never_fails_the_page(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("reportlab")
    boxes: list[tuple[float, ...]] = []
    real = svgpdf.draw_placeholder

    def placeholder(pdf: object, *box: float) -> None:
        boxes.append(box)
        real(pdf, *box)

    monkeypatch.setattr(svgpdf, "draw_placeholder", placeholder)
    monkeypatch.setattr(svgpdf, "rasterise_svg", lambda *a, **k: None)
    pdf = page_to_pdf(_one_picture_page().page(), assets=_RawAssets(_svg(OVERFLOWING[name])))
    assert pdf.startswith(b"%PDF-")
    assert boxes == [(10.0, 10.0, 100.0, 100.0)]  # neither paths nor pixels: a box


# ------------------------------------------------------------ finding 5: expansion


def _nested_patterns(levels: int, n: int) -> bytes:
    parts = [f'<svg {NS} viewBox="0 0 1000 1000"><defs>']
    for k in range(levels):
        paint = f"url(#p{k + 1})" if k + 1 < levels else "black"
        rects = "".join(
            f'<rect x="{i}" y="{j}" width="0.9" height="0.9" fill="{paint}"/>'
            for i in range(n)
            for j in range(n)
        )
        parts.append(
            f'<pattern id="p{k}" width="{n}" height="{n}" patternUnits="userSpaceOnUse">'
            f"{rects}</pattern>"
        )
    parts.append('</defs><rect width="1000" height="1000" fill="url(#p0)"/></svg>')
    return "".join(parts).encode()


def test_the_reviews_nested_patterns_are_refused_at_once() -> None:
    started = time.perf_counter()
    for levels in (4, 5):  # 72 s and over 280 s in resvg before
        with pytest.raises(SvgRefused, match="expands"):
            sanitize_svg(_nested_patterns(levels, 10))
    with pytest.raises(SvgRefused, match="nests patterns"):
        sanitize_svg(_nested_patterns(3, 2))
    assert time.perf_counter() - started < 2
    sanitize_svg(_nested_patterns(2, 10))  # a pattern in a pattern is fine


def test_an_inherited_pattern_costs_once_per_element() -> None:
    pattern = (
        '<pattern id="p" width="10" height="10" patternUnits="userSpaceOnUse">'
        + '<rect width="1" height="1"/>' * 1000
        + "</pattern>"
    )
    rects = '<rect width="1" height="1"/>' * 300
    with pytest.raises(SvgRefused, match="expands"):
        sanitize_svg(_svg(f'<defs>{pattern}</defs><g fill="url(#p)">{rects}</g>'))
    with pytest.raises(SvgRefused, match="expands"):  # through a <use> of a symbol
        sanitize_svg(
            _svg(f'<defs>{pattern}<symbol id="s">{rects}</symbol></defs>'
                 '<use xlink:href="#s" style="stroke:url(#p)"/>')
        )
    with pytest.raises(SvgRefused, match="expands"):  # through a <style> sheet
        sanitize_svg(
            _svg(f'<style>.hatch{{fill:url(#p)}}</style><defs>{pattern}</defs>'
                 f'<g class="hatch">{rects}</g>')
        )
    few = '<rect width="1" height="1"/>' * 100
    sanitize_svg(_svg(f'<defs>{pattern}</defs><g fill="url(#p)">{few}</g>'))


def test_marker_mid_costs_once_per_vertex() -> None:
    marker = '<marker id="m">' + '<circle r="1"/>' * 100 + "</marker>"
    points = " ".join(f"{i} {i % 7}" for i in range(5000))
    line = f'<polyline points="{points}"'
    with pytest.raises(SvgRefused, match="expands"):
        sanitize_svg(_svg(f'<defs>{marker}</defs>{line} marker-mid="url(#m)"/>'))
    sanitize_svg(_svg(f'<defs>{marker}</defs>{line} marker-end="url(#m)"/>'))


def test_reference_loops_are_refused() -> None:
    loops = [
        '<pattern id="p"><rect width="1" height="1" fill="url(#p)"/></pattern>',
        '<linearGradient id="a" xlink:href="#b"/><linearGradient id="b" xlink:href="#a"/>',
        '<clipPath id="c"><rect width="1" height="1" clip-path="url(#d)"/></clipPath>'
        '<mask id="d"><rect width="1" height="1" style="clip-path:url(#c)"/></mask>',
    ]
    for body in loops:
        with pytest.raises(SvgRefused, match="loop"):
            sanitize_svg(_svg(f"<defs>{body}</defs>"))


def test_gradients_cost_nothing_extra() -> None:
    gradient = '<linearGradient id="g">' + '<stop offset="0"/>' * 10 + "</linearGradient>"
    rects = '<rect width="1" height="1" fill="url(#g)"/>' * 30_000
    sanitize_svg(_svg(f"<defs>{gradient}</defs>{rects}"))


# ------------------------------------------------------------ finding 5: filters


def test_costly_filter_numbers_are_capped() -> None:
    out = _clean(
        '<filter id="f"><feTurbulence baseFrequency="0.9" numOctaves="1000000"/>'
        '<feMorphology radius="100000 3"/><feGaussianBlur stdDeviation="1e6"/>'
        '<feConvolveMatrix order="9" kernelMatrix="1"/><feConvolveMatrix order="3"/></filter>'
    )
    assert f'numOctaves="{svgsafe.MAX_TURBULENCE_OCTAVES}"' in out
    assert 'radius="10 3"' in out and 'stdDeviation="100"' in out
    assert out.count("<feConvolveMatrix") == 1 and 'order="3"' in out
    assert sanitize_svg(out.encode()) == out.encode()  # capping is idempotent


def test_filter_primitives_are_bounded() -> None:
    many = "<filter>" + "<feOffset/>" * (svgsafe.MAX_FILTER_PRIMITIVES + 1) + "</filter>"
    with pytest.raises(SvgRefused, match="filter primitives"):
        sanitize_svg(_svg(many))
    filtered = '<rect width="1" height="1" filter="url(#f)"/>' * (svgsafe.MAX_FILTER_WORK + 1)
    with pytest.raises(SvgRefused, match="filter primitives once expanded"):
        sanitize_svg(_svg(f'<filter id="f"><feOffset/></filter>{filtered}'))


# ------------------------------------------------------------ finding 5: the time guard

_SLOW = _svg(
    '<filter id="f" x="0" y="0" width="1" height="1">'
    '<feTurbulence baseFrequency="0.05" numOctaves="4"/></filter>'
    + '<rect width="1000" height="1000" filter="url(#f)"/>' * 40,
    'width="1000" height="1000"',
)


def test_resvg_in_a_child_draws_the_same_pixels() -> None:
    resvg = pytest.importorskip("resvg_py")
    svg = sanitize_svg(TYPST_EQUATION.read_bytes()).decode("utf-8")
    here = bytes(resvg.svg_to_bytes(svg_string=svg, skip_system_fonts=True))
    assert svgpdf.run_resvg(resvg, 30.0, svg_string=svg, skip_system_fonts=True) == here
    with pytest.raises(svgpdf.RasterFailed):
        svgpdf.run_resvg(resvg, 30.0, svg_string="<not svg", skip_system_fonts=True)


def test_rasterising_a_slow_picture_is_stopped() -> None:
    pytest.importorskip("resvg_py")
    started = time.perf_counter()
    assert svgpdf.rasterise_svg(sanitize_svg(_SLOW), 1000, 1000, timeout=0.5) is None
    assert time.perf_counter() - started < 5
    assert svgpdf.rasterise_svg(sanitize_svg(_SLOW), 10, 10, timeout=0.0) is None


def test_pdf_draws_a_box_for_a_picture_too_slow_to_rasterise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("reportlab")
    pytest.importorskip("resvg_py")
    monkeypatch.setattr(svgpdf, "RASTER_TIMEOUT", 0.5)
    boxes: list[tuple[float, ...]] = []
    monkeypatch.setattr(svgpdf, "draw_placeholder", lambda pdf, *box: boxes.append(box))
    store = AssetStore(tmp_path)
    asset = store.put_bytes(_SLOW, "image/svg+xml").asset_id
    doc = Document()
    doc.apply(AddImage(image_id="i", asset_id=asset, x=0, y=0, width=1000, height=1000))
    started = time.perf_counter()
    assert page_to_pdf(doc.page(), assets=store).startswith(b"%PDF-")
    assert time.perf_counter() - started < 10
    assert boxes == [(0.0, 0.0, 1000.0, 1000.0)]


def test_pdf_pictures_share_one_raster_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("reportlab")
    pytest.importorskip("resvg_py")
    monkeypatch.setattr(svgpdf, "RASTER_BUDGET", 0.0)
    boxes: list[tuple[float, ...]] = []
    monkeypatch.setattr(svgpdf, "draw_placeholder", lambda pdf, *box: boxes.append(box))
    store = AssetStore(tmp_path)
    asset = store.put_bytes(_svg('<text x="1" y="8">T</text>'), "image/svg+xml").asset_id
    doc = Document()
    for i in range(3):
        doc.apply(AddImage(image_id=f"i{i}", asset_id=asset, x=20 * i, y=0, width=10, height=10))
    page_to_pdf(doc.page(), assets=store)
    assert len(boxes) == 3  # the budget is spent: no picture is even tried


def test_png_draws_a_box_for_a_picture_too_slow_to_rasterise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("resvg_py")
    from PIL import Image

    monkeypatch.setattr(svgpdf, "RASTER_TIMEOUT", 0.5)
    store = AssetStore(tmp_path)
    slow = store.put_bytes(_SLOW, "image/svg+xml").asset_id
    eq = store.put_bytes(TYPST_EQUATION.read_bytes(), "image/svg+xml").asset_id
    doc = Document()
    doc.apply(AddImage(image_id="slow", asset_id=slow, x=0, y=0, width=1000, height=1000))
    doc.apply(AddImage(image_id="eq", asset_id=eq, x=0, y=1000, width=479, height=68))
    started = time.perf_counter()
    png = page_to_png(doc.page(), assets=store, fit=(0, 0, 1000, 1068), scale=0.5)
    assert time.perf_counter() - started < 10
    image = Image.open(io.BytesIO(png)).convert("RGB")
    assert image.getpixel((125, 250)) == (238, 238, 238)  # the placeholder's grey
    equation = image.crop((0, 500, 240, 534)).convert("L")
    assert min(equation.get_flattened_data()) < 64  # the quick picture is still drawn
