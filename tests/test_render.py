"""Whole-board export (spec 0.4): content fit, text as laid out, PNG, PDF, HTTP, bundle."""

from __future__ import annotations

import io
import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from apeSketch import export
from apeSketch.assets import AssetStore
from apeSketch.document import Document
from apeSketch.errors import DocumentError, RenderUnavailableError
from apeSketch.export import (
    page_bounds,
    page_to_pdf,
    page_to_png,
    page_to_svg,
    parse_region,
    pixel_size,
    resolve_view,
)
from apeSketch.ops import AddImage, AddText, AppendPoints, BeginStroke, EndStroke
from apeSketch.textlayout import (
    BASELINE_RATIO,
    all_font_file_names,
    draw_lines,
    font_file_bytes,
    layout_text,
    measure_text,
)
from apeSketch.types import InkPoint, Page, StrokeStyle, TextObject, parse_blocks
from livehost import LiveHost

SVG = "{http://www.w3.org/2000/svg}"
FIXTURE = Path(__file__).parent / "fixtures" / "wrap_cases.json"
CASES: list[dict[str, Any]] = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]
BG = (0xF4, 0xF0, 0xE6)

PIL_Image = pytest.importorskip("PIL.Image")
pytest.importorskip("resvg_py")
pytest.importorskip("reportlab")


# ----------------------------------------------------------------------- helpers


def _stroke(doc: Document, sid: str, points: list[tuple[float, float]], **style: Any) -> None:
    doc.apply(BeginStroke(stroke_id=sid, author="t", style=StrokeStyle(**style)))
    doc.apply(
        AppendPoints(
            stroke_id=sid,
            points=tuple(InkPoint(x, y, float(i), 0.5) for i, (x, y) in enumerate(points)),
        )
    )
    doc.apply(EndStroke(stroke_id=sid))


def _text(doc: Document, tid: str, x: float, y: float, w: float, h: float, **kw: Any) -> None:
    doc.apply(AddText(text_id=tid, x=x, y=y, width=w, height=h, **kw))


def _png(data: bytes) -> Any:
    image = PIL_Image.open(io.BytesIO(data))
    image.load()
    return image.convert("RGB")


def _svg_root(svg: str) -> ET.Element:
    return ET.fromstring(svg)


def _view_box(svg: str) -> tuple[float, float, float, float]:
    x, y, w, h = (float(v) for v in _svg_root(svg).attrib["viewBox"].split())
    return x, y, w, h


def _pixels(image: Any) -> list[tuple[int, int, int]]:
    raw = image.convert("RGB").tobytes()
    return list(zip(raw[0::3], raw[1::3], raw[2::3], strict=True))


def _dark(image: Any, box: tuple[int, int, int, int]) -> int:
    """Pixels in ``box`` that are not the page background."""
    crop = image.crop(box)
    return sum(1 for px in _pixels(crop) if px != BG)


def _words_by_line(svg: str, text_id: str) -> dict[int, list[ET.Element]]:
    group = next(
        (g for g in _svg_root(svg).iter(f"{SVG}g") if g.attrib.get("data-text-id") == text_id),
        None,
    )
    if group is None:
        return {}
    lines: dict[int, list[ET.Element]] = {}
    for el in group.iter(f"{SVG}text"):
        if el.attrib.get("data-marker") == "1":
            continue
        lines.setdefault(int(el.attrib["data-line"]), []).append(el)
    return lines


def _lay_text(case: dict[str, Any], *, x: float = 10.0, y: float = 20.0) -> TextObject:
    spec = case["text"]
    probe = TextObject(
        text_id="t1",
        content="",
        x=x,
        y=y,
        width=spec["width"],
        height=10,
        font_size=spec.get("font_size", 28.0),
        bold=spec["bold"],
        italic=spec["italic"],
        blocks=parse_blocks(spec["blocks"]),
    )
    # Tall enough that the box clips nothing: every laid-out line is drawn.
    probe.height = layout_text(probe).text_height + 10
    return probe


def _page_with(text: TextObject) -> Page:
    page = Page(page_id="p0")
    page.texts[text.text_id] = text
    page.z_order.append(text.text_id)
    return page


# -------------------------------------------------------------------------- view


def test_content_fit_covers_an_object_outside_the_page() -> None:
    doc = Document()
    _stroke(doc, "near", [(10, 10), (60, 40)], width=2.0)
    _stroke(doc, "far", [(2990, 700), (3000, 760)], width=2.0)
    page = doc.page()

    x, y, w, h = _view_box(page_to_svg(page, fit="content"))
    assert x < 10 and y < 10
    assert x + w > 3000 and y + h > 760
    # The default view is still the page rectangle: the far stroke is out of it.
    assert _view_box(page_to_svg(page)) == (0, 0, 1280, 800)


def test_content_fit_holds_text_the_board_overflows_into() -> None:
    doc = Document()
    # A word far wider than the 60 px box: the measured box is wider than the stored one.
    _text(doc, "t1", 500, 100, 60, 40, content="Reinforcement", font_size=28)
    page = doc.page()
    x, y, w, h = _view_box(page_to_svg(page, fit="content", margin=0))
    need = layout_text(page.texts["t1"]).text_width
    assert w == pytest.approx(need, abs=0.01)
    assert (x, y) == (500, 100)
    assert h >= 40


def test_content_fit_of_an_empty_page_is_the_page_and_margin_is_added() -> None:
    page = Document().page()
    assert _view_box(page_to_svg(page, fit="content")) == (0, 0, 1280, 800)
    doc = Document()
    _stroke(doc, "s", [(100, 100), (200, 100)], width=2.0)
    box = resolve_view(doc.page(), "content", margin=0)
    padded = resolve_view(doc.page(), "content", margin=30)
    assert padded.min_x == box.min_x - 30 and padded.max_y == box.max_y + 30


def test_region_is_the_viewbox_and_scale_only_sets_width_and_height() -> None:
    page = Document().page()
    svg = page_to_svg(page, fit=(100, 50, 400, 200), scale=0.5)
    root = _svg_root(svg)
    assert _view_box(svg) == (100, 50, 400, 200)
    assert (root.attrib["width"], root.attrib["height"]) == ("200", "100")
    rect = root.find(f"{SVG}rect")
    assert rect is not None and (rect.attrib["x"], rect.attrib["width"]) == ("100", "400")


@pytest.mark.parametrize(
    "bad",
    [(0, 0, 0, 10), (0, 0, 10, -1), (0, 0, 10), (0, 0, float("nan"), 1), "everything"],
)
def test_bad_views_are_refused(bad: Any) -> None:
    with pytest.raises(DocumentError):
        resolve_view(Document().page(), bad)


@pytest.mark.parametrize("scale", [0, -1, float("inf"), float("nan")])
def test_bad_scales_are_refused(scale: float) -> None:
    with pytest.raises(DocumentError):
        page_to_svg(Document().page(), scale=scale)


def test_parse_region() -> None:
    assert parse_region("1, 2,3 4.5") == (1, 2, 3, 4.5)
    with pytest.raises(DocumentError):
        parse_region("1,2,3")
    with pytest.raises(DocumentError):
        parse_region("a,b,c,d")


def test_the_page_rectangle_is_the_default_and_the_svg_still_lists_every_object() -> None:
    doc = Document()
    _stroke(doc, "in", [(10, 10), (60, 40)], width=2.0)
    _stroke(doc, "out", [(3000, 10), (3050, 40)], width=2.0)
    svg = page_to_svg(doc.page())
    assert _view_box(svg) == (0, 0, 1280, 800)
    # Outside the view the root <svg> clips it; the elements stay (draw order is checkable).
    assert 'data-stroke-id="in"' in svg and 'data-stroke-id="out"' in svg


# -------------------------------------------------------------------------- text


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_svg_text_has_the_layouts_lines(case: dict[str, Any]) -> None:
    text = _lay_text(case)
    layout = layout_text(text)
    svg = page_to_svg(_page_with(text), fit="content")
    drawn = _words_by_line(svg, "t1")
    # What is written as <text>: every part but rendered inline math (an <image>).
    written = ["".join(r.text for r in line.runs if not r.math) for line in layout.lines]
    blank = [i for i, text in enumerate(written) if not text.strip()]
    # Lines with no visible text (an empty paragraph) draw nothing.
    assert sorted(drawn) == [i for i in range(len(written)) if i not in blank]
    for index, text in enumerate(written):
        if index in blank:
            continue
        # A word with a DejaVu glyph is several elements; the characters still match
        # (math without a render is one element, spaces and all).
        drawn_text = "".join(el.text or "" for el in drawn[index])
        assert "".join(drawn_text.split()) == "".join(text.split()), f"line {index}"


def test_svg_words_sit_at_the_layouts_x_offsets() -> None:
    text = _lay_text(next(c for c in CASES if c["name"] == "mixed runs"))
    layout = layout_text(text)
    drawn = _words_by_line(page_to_svg(_page_with(text), fit="content"), "t1")
    for index, line in enumerate(layout.lines):
        if index not in drawn:
            continue
        run = next(r for r in line.runs if r.text.strip())
        assert float(drawn[index][0].attrib["x"]) == pytest.approx(
            text.x + 4 + run.x, abs=0.01
        )


def test_list_markers_and_indents_follow_the_board() -> None:
    text = TextObject(
        text_id="t1",
        content="",
        x=100,
        y=50,
        width=300,
        height=300,
        font_size=20,
        blocks=parse_blocks(
            [
                {"kind": "ul", "indent": 0, "runs": [{"text": "bullet one"}]},
                {"kind": "ol", "indent": 1, "runs": [{"text": "first"}]},
                {"kind": "ol", "indent": 1, "runs": [{"text": "second"}]},
                {"kind": "ol", "indent": 0, "runs": [{"text": "top"}]},
            ]
        ),
    )
    group = next(
        g for g in _svg_root(page_to_svg(_page_with(text))).iter(f"{SVG}g")
    )
    marks = [el for el in group.iter(f"{SVG}text") if el.attrib.get("data-marker") == "1"]
    assert [m.text for m in marks] == ["•", "1.", "2.", "1."]
    # Marker at the box inset (+ indent); marker font is 0.9 x the box's.
    assert [float(m.attrib["x"]) for m in marks] == [104, 122, 122, 104]
    assert {m.attrib["font-size"] for m in marks} == {"18"}
    first_words = [el for el in group.iter(f"{SVG}text") if el.text in ("bullet", "first")]
    assert [float(el.attrib["x"]) for el in first_words] == [122, 140]


def test_text_is_clipped_to_its_box_and_lines_below_it_are_dropped() -> None:
    doc = Document()
    _text(
        doc, "t1", 50, 50, 120, 60,
        content="one two three four five six seven eight nine ten eleven twelve thirteen",
    )  # fmt: skip
    page = doc.page()
    svg = page_to_svg(page, fit="content")
    root = _svg_root(svg)
    clip = next(root.iter(f"{SVG}clipPath"))
    rect = clip[0]
    assert [rect.attrib[k] for k in ("x", "y", "width", "height")] == ["50", "50", "120", "60"]
    group = next(g for g in root.iter(f"{SVG}g") if g.attrib.get("data-text-id") == "t1")
    assert group.attrib["clip-path"] == f"url(#{clip.attrib['id']})"
    full = layout_text(page.texts["t1"]).lines
    assert len(full) > len({el.attrib["data-line"] for el in group.iter(f"{SVG}text")})


def test_text_baseline_ratio_is_the_fonts_typo_ascent_share() -> None:
    from fontTools.ttLib import TTFont  # pyright: ignore[reportMissingTypeStubs]

    for name in all_font_file_names():
        if not name.startswith("Archivo"):
            continue
        font: Any = TTFont(io.BytesIO(font_file_bytes(name)))
        os2 = font["OS/2"]
        ratio = os2.sTypoAscender / (os2.sTypoAscender - os2.sTypoDescender)
        assert ratio == pytest.approx(BASELINE_RATIO, abs=1e-6), name


def test_fonts_are_named_by_default_and_embedded_only_when_asked() -> None:
    doc = Document()
    _text(doc, "t1", 10, 10, 400, 80, content="plain words", bold=True)
    page = doc.page()
    plain = page_to_svg(page)
    assert "@font-face" not in plain and "base64" not in plain
    assert "font-family=\"'Archivo Narrow', 'DejaVu Sans'\"" in plain

    embedded = page_to_svg(page, embed_fonts=True)
    assert embedded.count("@font-face") == 1  # Archivo Bold only: nothing needs DejaVu
    assert 'font-weight:700' in embedded and "data:font/ttf;base64," in embedded

    doc2 = Document()
    _text(doc2, "t1", 10, 10, 400, 80, content="phi φ and more")
    greek = page_to_svg(doc2.page(), embed_fonts=True)
    assert greek.count("@font-face") == 2  # Archivo Regular + DejaVu Sans for the phi
    assert 'font-family:"DejaVu Sans"' in greek


def test_a_character_the_primary_font_lacks_is_its_own_dejavu_element() -> None:
    doc = Document()
    _text(doc, "t1", 10, 10, 400, 80, content="abφcd")
    svg = page_to_svg(doc.page())
    texts = [el for el in _svg_root(svg).iter(f"{SVG}text")]
    assert [el.text for el in texts] == ["ab", "φ", "cd"]
    assert "'DejaVu Sans', 'Archivo Narrow'" in texts[1].attrib["font-family"]
    x_cd = float(texts[2].attrib["x"])
    assert x_cd == pytest.approx(
        float(texts[0].attrib["x"]) + measure_text("abφ", font_size=28), abs=0.01
    )


# --------------------------------------------------------------------------- PNG


def test_png_has_the_requested_pixel_size() -> None:
    page = Document().page()
    assert _png(page_to_png(page)).size == (1280, 800)
    assert _png(page_to_png(page, scale=0.5)).size == (640, 400)
    assert _png(page_to_png(page, scale=1.5)).size == (1920, 1200)
    assert _png(page_to_png(page, fit=(0, 0, 300, 200), scale=2)).size == (600, 400)
    assert pixel_size(resolve_view(page, (0, 0, 300.4, 200.6)), 1) == (300, 201)


def test_png_content_fit_size_follows_the_content() -> None:
    doc = Document()
    _stroke(doc, "a", [(0, 0), (3000, 0)], width=2.0)
    view = resolve_view(doc.page(), "content")
    image = _png(page_to_png(doc.page(), fit="content", scale=0.25))
    assert image.size == pixel_size(view, 0.25)
    assert image.width > 1280 * 0.25  # wider than the page would be


def test_png_has_ink_where_the_ink_is_and_background_elsewhere() -> None:
    doc = Document()
    _stroke(doc, "s", [(100, 100), (300, 100)], color="#000000", width=6.0)
    _text(doc, "t1", 500, 300, 300, 80, content="Hello world", color="#aa0000")
    image = _png(page_to_png(doc.page()))
    assert image.getpixel((200, 100)) == (0, 0, 0)
    assert image.getpixel((200, 400)) == BG
    assert _dark(image, (500, 300, 800, 380)) > 150  # the words, in the text box
    assert _dark(image, (500, 400, 800, 500)) == 0  # nothing below the box
    reds = [
        px
        for px in _pixels(image.crop((500, 300, 800, 380)))
        if px[0] > 120 and px[1] < 60 and px[2] < 60
    ]
    assert reds  # the run colour reaches the pixels


def test_png_text_is_clipped_to_the_box() -> None:
    doc = Document()
    _text(
        doc, "t1", 100, 100, 200, 50,
        content="one two three four five six seven eight nine ten eleven twelve",
    )  # fmt: skip
    image = _png(page_to_png(doc.page()))
    assert _dark(image, (100, 100, 300, 150)) > 100
    assert _dark(image, (100, 151, 300, 400)) == 0


def test_png_region_is_a_crop_of_the_full_render() -> None:
    doc = Document()
    _stroke(doc, "s", [(120, 130), (380, 260)], color="#112233", width=5.0)
    _text(doc, "t1", 150, 150, 260, 120, content="Muro de corte M1 en eje 4")
    page = doc.page()
    full = _png(page_to_png(page))
    region = _png(page_to_png(page, fit=(100, 100, 400, 200)))
    assert region.size == (400, 200)
    crop = full.crop((100, 100, 500, 300))
    from PIL import ImageChops

    diff = ImageChops.difference(crop, region)
    assert diff.getbbox() is None or max(max(px) for px in _pixels(diff)) <= 3


def test_png_scale_draws_the_same_picture_larger() -> None:
    doc = Document()
    _stroke(doc, "s", [(100, 100), (300, 100)], color="#000000", width=8.0)
    page = doc.page()
    big = _png(page_to_png(page, scale=2))
    assert big.getpixel((400, 200)) == (0, 0, 0)  # (200, 100) at 2x
    assert big.getpixel((400, 230)) == BG


def test_png_draws_images_from_the_asset_store(tmp_path: Path) -> None:
    red = PIL_Image.new("RGB", (8, 8), (255, 0, 0))
    buf = io.BytesIO()
    red.save(buf, "PNG")
    assets = AssetStore(tmp_path / "assets")
    stored = assets.put_bytes(buf.getvalue(), "image/png")
    doc = Document()
    doc.apply(AddImage(image_id="i1", asset_id=stored.asset_id, x=50, y=60, width=100, height=80))
    page = doc.page()
    image = _png(page_to_png(page, assets=assets))
    assert image.getpixel((100, 100)) == (255, 0, 0)
    assert image.getpixel((200, 100)) == BG


def test_png_over_the_pixel_limit_is_refused() -> None:
    with pytest.raises(DocumentError, match="limit"):
        page_to_png(Document().page(), scale=100)


def test_png_without_the_extra_names_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "resvg_py", None)
    with pytest.raises(RenderUnavailableError, match=r"apeSketch\[render\]"):
        page_to_png(Document().page())
    assert not export.png_available()


def test_pdf_without_the_extra_names_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "reportlab.pdfgen.canvas", None)
    with pytest.raises(RenderUnavailableError, match="render"):
        page_to_pdf(Document().page())


# --------------------------------------------------------------------------- PDF


def _pages(pdf: bytes) -> int:
    return len(re.findall(rb"/Type\s*/Page\b(?!s)", pdf))


def test_pdf_opens_with_one_page_of_the_views_size() -> None:
    doc = Document()
    _stroke(doc, "s", [(10, 10), (200, 120)], width=3.0)
    _text(doc, "t1", 50, 50, 300, 80, content="Muro de corte φ 12")
    pdf = page_to_pdf(doc.page())
    assert pdf.startswith(b"%PDF-")
    assert pdf.rstrip().endswith(b"%%EOF")
    assert _pages(pdf) == 1
    box = re.search(rb"/MediaBox\s*\[\s*0\s+0\s+([0-9.]+)\s+([0-9.]+)\s*\]", pdf)
    assert box is not None
    assert (float(box.group(1)), float(box.group(2))) == pytest.approx((960.0, 600.0))
    # Vector: text is a font resource, not a picture.
    assert b"ArchivoNarrow" in pdf and b"DejaVuSans" in pdf
    assert b"/Subtype /Image" not in pdf


def test_pdf_is_deterministic_and_follows_fit_and_scale() -> None:
    doc = Document()
    _stroke(doc, "far", [(2990, 700), (3000, 760)], width=2.0)
    page = doc.page()
    assert page_to_pdf(page) == page_to_pdf(page)
    wide = page_to_pdf(page, fit="content", scale=0.5)
    box = re.search(rb"/MediaBox\s*\[\s*0\s+0\s+([0-9.]+)\s+([0-9.]+)\s*\]", wide)
    assert box is not None
    view = resolve_view(page, "content")
    assert float(box.group(1)) == pytest.approx(view.width * 0.375, abs=0.01)


def test_pdf_places_images(tmp_path: Path) -> None:
    buf = io.BytesIO()
    PIL_Image.new("RGB", (8, 8), (0, 0, 255)).save(buf, "PNG")
    assets = AssetStore(tmp_path / "assets")
    stored = assets.put_bytes(buf.getvalue(), "image/png")
    doc = Document()
    doc.apply(AddImage(image_id="i1", asset_id=stored.asset_id, x=5, y=5, width=50, height=50))
    assert b"/Subtype /Image" in page_to_pdf(doc.page(), assets=assets)


def test_pdf_over_the_page_limit_is_refused() -> None:
    with pytest.raises(DocumentError, match="limit"):
        page_to_pdf(Document().page(), scale=100)


# ----------------------------------------------------------------------- bundle


def test_agent_bundle_holds_the_whole_board(tmp_path: Path) -> None:
    doc = Document()
    _stroke(doc, "near", [(10, 10), (60, 40)], width=2.0)
    _stroke(doc, "far", [(2990, 700), (3000, 760)], width=2.0)
    _text(doc, "t1", 100, 300, 200, 60, content="note")
    out = tmp_path / "bundle"
    manifest = doc.to_agent_bundle(out)
    assert manifest["stroke_count"] == 2 and manifest["text_count"] == 1
    view = manifest["view"]
    assert view["x"] < 10 and view["x"] + view["width"] > 3000
    image = _png((out / "board.png").read_bytes())
    view_box = resolve_view(doc.page(), "content")
    assert image.size == pixel_size(view_box, manifest["board_png_scale"])
    assert manifest["board_png"] == "board.png"
    svg = (out / "board.svg").read_text(encoding="utf-8")
    assert _view_box(svg)[2] > 3000 and "@font-face" in svg
    ink = json.loads((out / "ink.json").read_text(encoding="utf-8"))
    assert ink["text_count"] == 1
    bounds = ink["bounds"]
    assert bounds["max_x"] > 3000  # the far stroke, grown by half its width
    assert bounds == page_bounds(doc.page())


def test_agent_bundle_without_the_extra_is_the_svg_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "resvg_py", None)
    out = tmp_path / "bundle"
    out.mkdir()
    (out / "board.png").write_bytes(b"stale")
    manifest = Document().to_agent_bundle(out)
    assert "board_png" not in manifest
    assert not (out / "board.png").exists()
    assert (out / "board.svg").is_file()


def test_page_bounds_uses_geometry_boxes() -> None:
    doc = Document()
    _stroke(doc, "s", [(100, 100), (200, 100)], width=10.0, kind="pen")
    box = page_bounds(doc.page())
    assert box is not None
    assert box["min_x"] < 100 and box["max_x"] > 200  # grown by the drawn width
    assert page_bounds(Document().page()) is None


# ------------------------------------------------------------------------- HTTP

_OPENER = build_opener(ProxyHandler({}))


def _get(host: LiveHost, path: str) -> tuple[int, dict[str, str], bytes]:
    request = Request(f"http://127.0.0.1:{host.http_port}{path}", method="GET")
    try:
        with _OPENER.open(request, timeout=30) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read()


def _seed(host: LiveHost) -> None:
    for op in (
        {"op": "begin_stroke", "stroke_id": "s1", "style": {"color": "#000000", "width": 6}},
        {
            "op": "append_points", "stroke_id": "s1",
            "points": [[100, 100, 0, 0.5], [300, 100, 5, 0.5]],
        },
        {"op": "end_stroke", "stroke_id": "s1"},
        {"op": "begin_stroke", "stroke_id": "far", "style": {"color": "#000000", "width": 6}},
        {
            "op": "append_points", "stroke_id": "far",
            "points": [[2990, 700, 0, 0.5], [3000, 760, 5, 0.5]],
        },
        {"op": "end_stroke", "stroke_id": "far"},
        {
            "op": "add_text", "text_id": "t1", "content": "Hello world", "x": 500, "y": 300,
            "width": 300, "height": 80,
        },
    ):  # fmt: skip
        status, body = host.post("/api/op", op)
        assert status == 200, body


def test_http_svg_default_is_the_page_and_keeps_its_headers(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", ws=False) as host:
        _seed(host)
        status, headers, body = _get(host, "/api/export/svg")
        assert status == 200
        assert headers["Content-Type"] == "image/svg+xml; charset=utf-8"
        disposition = headers["Content-Disposition"]
        assert re.fullmatch(r'attachment; filename="apesketch-\d+\.svg"', disposition)
        svg = body.decode("utf-8")
        assert _view_box(svg) == (0, 0, 1280, 800)
        assert 'data-stroke-id="s1"' in svg


def test_http_svg_fit_region_scale_and_fonts(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", ws=False) as host:
        _seed(host)
        _, _, body = _get(host, "/api/export/svg?fit=content&margin=0")
        x, _y, w, _h = _view_box(body.decode("utf-8"))
        assert x < 100 and x + w > 3000
        _, _, body = _get(host, "/api/export/svg?region=10,20,300,100&scale=2")
        svg = body.decode("utf-8")
        assert _view_box(svg) == (10, 20, 300, 100)
        assert _svg_root(svg).attrib["width"] == "600"
        _, _, body = _get(host, "/api/export/svg?embed_fonts=1")
        assert b"@font-face" in body


def test_http_png_and_pdf(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", ws=False) as host:
        _seed(host)
        status, headers, body = _get(host, "/api/export/png?scale=0.5")
        assert status == 200 and headers["Content-Type"] == "image/png"
        assert headers["Content-Disposition"].endswith('.png"')
        image = _png(body)
        assert image.size == (640, 400)
        assert image.getpixel((100, 50)) == (0, 0, 0)  # the stroke at (200, 100), half size

        _, _, body = _get(host, "/api/export/png?fit=content")
        assert _png(body).width > 2900

        _, _, body = _get(host, "/api/export/png?region=90,90,220,20")
        assert _png(body).size == (220, 20)

        status, headers, body = _get(host, "/api/export/pdf?fit=content&scale=0.25")
        assert status == 200 and headers["Content-Type"] == "application/pdf"
        assert headers["Content-Disposition"].endswith('.pdf"')
        assert body.startswith(b"%PDF-") and _pages(body) == 1


@pytest.mark.parametrize(
    "query",
    [
        "fit=sideways",
        "region=1,2,3",
        "region=0,0,0,10",
        "scale=abc",
        "scale=-1",
        "page=nope",
    ],
)
def test_http_bad_queries_are_400(tmp_path: Path, query: str) -> None:
    with LiveHost(tmp_path / "root", ws=False) as host:
        for fmt in ("svg", "png", "pdf"):
            status, _, body = _get(host, f"/api/export/{fmt}?{query}")
            assert status == 400, (fmt, query)
            assert "error" in json.loads(body)


def test_http_png_oversize_is_400(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", ws=False) as host:
        status, _, body = _get(host, "/api/export/png?scale=50")
        assert status == 400 and "limit" in json.loads(body)["error"]


def test_http_png_without_the_extra_is_501(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with LiveHost(tmp_path / "root", ws=False) as host:
        monkeypatch.setitem(sys.modules, "resvg_py", None)
        status, _, body = _get(host, "/api/export/png")
        assert status == 501 and "render" in json.loads(body)["error"]
        status, _, _ = _get(host, "/api/export/svg")
        assert status == 200  # SVG needs no extra


# ----------------------------------------------------------------- a real board


def test_real_board_renders_and_wraps_like_the_board(real_board: Path, tmp_path: Path) -> None:
    doc = Document.load(real_board)
    page = doc.page()
    svg = page_to_svg(page, fit="content")
    # Every text on the board: same lines (words) as the layout, none lost.
    for tid, text in page.texts.items():
        layout = layout_text(text)
        drawn = _words_by_line(svg, tid) if layout.lines and text.height > 0 else {}
        for index, line in enumerate(layout.lines):
            if index not in drawn:
                continue  # below the box (clipped) or blank
            drawn_text = "".join(el.text or "" for el in drawn[index])
            assert drawn_text == "".join(line.text.split()), (tid, index)
    view = resolve_view(page, "content")
    image = _png(page_to_png(page, fit="content", scale=0.5))
    assert image.size == pixel_size(view, 0.5)
    assert _dark(image, (0, 0, image.width, image.height)) > image.width * image.height * 0.02
    pdf = page_to_pdf(page, fit="content", scale=0.25)
    assert pdf.startswith(b"%PDF-") and _pages(pdf) == 1


def test_a_text_with_nothing_to_draw_keeps_its_place_in_the_draw_order() -> None:
    doc = Document()
    _text(doc, "empty", 10, 10, 100, 40, content="")
    svg = page_to_svg(doc.page())
    assert '<g data-text-id="empty"/>' in svg
    assert _words_by_line(svg, "empty") == {}


def test_a_wrapped_list_line_starts_at_the_indent_like_the_board() -> None:
    text = TextObject(
        text_id="t1",
        content="",
        x=0,
        y=0,
        width=120,
        height=300,
        font_size=20,
        blocks=parse_blocks(
            [{"kind": "ul", "indent": 0, "runs": [{"text": "alpha beta gamma delta"}]}]
        ),
    )
    assert len(layout_text(text).lines) >= 2
    lines = draw_lines(text)
    assert lines[0].marker is not None and lines[1].marker is None
    assert lines[0].runs[0].x == 4 + 18  # past the marker
    assert lines[1].runs[0].x == 4  # drawTextObject moves only a block's first line
    assert lines[1].top == pytest.approx(lines[0].top + lines[0].height)
