"""Asset store and image ops."""

from __future__ import annotations

import base64
import io
import re
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from apeSketch import svgpdf, svgsafe
from apeSketch.assets import AssetStore, asset_id_for
from apeSketch.document import Document
from apeSketch.errors import DocumentError
from apeSketch.export import page_to_pdf, page_to_png, page_to_svg
from apeSketch.ops import AddImage, EraseImage, ReplaceImageSource, SetBackground, SetImageLock
from apeSketch.svgsafe import ATTRIBUTES, ELEMENTS, SvgRefused, sanitize_svg
from livehost import LiveHost


def test_asset_store_roundtrip(tmp_path) -> None:
    store = AssetStore(tmp_path)
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    )
    item = store.put_bytes(png, "image/png")
    got = store.get(item.asset_id)
    assert got is not None
    assert got.data == png
    assert got.mime == "image/png"
    assert store.data_uri(item.asset_id).startswith("data:image/png;base64,")


def test_asset_store_sniffs_png_when_mime_blank(tmp_path) -> None:
    store = AssetStore(tmp_path)
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
    )
    item = store.put_bytes(png, "application/octet-stream")
    assert item.mime == "image/png"


def test_add_and_erase_image_in_document() -> None:
    doc = Document()
    doc.apply(
        AddImage(
            image_id="img1",
            asset_id="a-test",
            x=10,
            y=20,
            width=100,
            height=50,
            author="t",
        )
    )
    page = doc.page()
    assert "img1" in page.images
    assert page.image_order == ["img1"]
    assert page.images["img1"].asset_id == "a-test"

    svg = page_to_svg(page)
    assert 'data-image-id="img1"' in svg
    assert "a-test" in svg

    doc.apply(EraseImage(image_id="img1"))
    assert page.images == {}
    assert page.image_order == []


def test_clear_page_clears_images() -> None:
    from apeSketch.ops import ClearPage

    doc = Document()
    doc.apply(SetBackground(color="#1c211c"))
    doc.apply(
        AddImage(
            image_id="img1",
            asset_id="a-test",
            x=0,
            y=0,
            width=10,
            height=10,
        )
    )
    doc.apply(ClearPage())
    assert doc.page().images == {}
    assert doc.page().image_order == []
    assert doc.page().background == "#1c211c"


def test_transform_image() -> None:
    from apeSketch.ops import TransformImage

    doc = Document()
    doc.apply(
        AddImage(
            image_id="img1",
            asset_id="a-test",
            x=0,
            y=0,
            width=100,
            height=50,
        )
    )
    doc.apply(
        TransformImage(image_id="img1", x=20, y=30, width=80, height=40)
    )
    image = doc.page().images["img1"]
    assert image.x == 20
    assert image.y == 30
    assert image.width == 80
    assert image.height == 40


def test_image_lock_blocks_transform() -> None:
    from apeSketch.errors import DocumentError
    from apeSketch.ops import SetImageLock, TransformImage

    doc = Document()
    doc.apply(
        AddImage(
            image_id="img1",
            asset_id="a-test",
            x=0,
            y=0,
            width=100,
            height=50,
        )
    )
    doc.apply(SetImageLock(image_id="img1", locked=True))
    assert doc.page().images["img1"].locked is True
    with pytest.raises(DocumentError):
        doc.apply(TransformImage(image_id="img1", x=1, y=1, width=10, height=10))
    doc.apply(SetImageLock(image_id="img1", locked=False))
    doc.apply(TransformImage(image_id="img1", x=1, y=1, width=10, height=10))
    assert doc.page().images["img1"].x == 1


# ============================================================ SVG pictures (spec 1.12)

FIXTURES = Path(__file__).parent / "fixtures"
TYPST_EQUATION = FIXTURES / "typst_equation.svg"
PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
NS = 'xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"'


def _svg(body: str, attrs: str = 'width="10" height="10"') -> bytes:
    return f"<svg {NS} {attrs}>{body}</svg>".encode()


def _clean(body: str, attrs: str = 'width="10" height="10"') -> str:
    return sanitize_svg(_svg(body, attrs)).decode("utf-8")


def _inside(out: str) -> str:
    """The sanitised SVG after its root's start tag (which names the namespaces)."""
    return out.split(">", 1)[1]


def test_the_allowlists_name_no_event_attribute() -> None:
    assert not [a for a in ATTRIBUTES if a.lower().startswith("on")]
    assert not {"script", "foreignObject", "iframe", "embed", "object", "animate", "set",
                "feImage", "a", "switch"} & ELEMENTS


# ---------------------------------------------------------------- stripped


def test_script_and_its_text_are_stripped() -> None:
    out = _clean('<script>alert(1)</script><script xlink:href="http://x/a.js"/>'
                 '<path d="M0 0L5 5"/>')
    assert "script" not in out and "alert" not in out and "http" not in _inside(out)
    assert '<path d="M0 0L5 5"/>' in out


def test_every_on_attribute_is_stripped() -> None:
    out = _clean('<g onclick="alert(1)" ONMOUSEOVER="x()"><path onload="a()" d="M0 0"/></g>',
                 attrs='width="10" height="10" onload="alert(1)"')
    assert "alert" not in out and "on" not in out.replace("xmlns", "")
    assert '<g><path d="M0 0"/></g>' in out


@pytest.mark.parametrize(
    "href",
    ["http://evil.example/x.svg#a", "https://evil.example/a", "//evil.example/a",
     "file:///etc/passwd#a", "javascript:alert(1)", "data:image/svg+xml;base64,PHN2Zy8+",
     "other.svg#a", "#a b", " javascript:alert(1)"],
)
def test_a_use_or_textpath_not_pointing_inside_is_removed(href: str) -> None:
    for attr in (f'xlink:href="{href}"', f'href="{href}"'):
        out = _clean(f'<defs><path id="a" d="M0 0"/></defs><use {attr}/>'
                     f'<text><textPath {attr}>x</textPath></text>')
        assert "<use" not in out and "<textPath" not in out
        assert "evil" not in out and "javascript" not in out and "passwd" not in out


def test_a_link_keeps_its_drawing_but_not_its_target() -> None:
    out = _clean(
        '<a xlink:href="javascript:alert(1)" target="_top"><rect width="4" height="4"/></a>'
    )
    assert "javascript" not in out and "target" not in out
    assert '<g><rect width="4" height="4"/></g>' in out


@pytest.mark.parametrize("tag", ["foreignObject", "iframe", "embed", "object"])
def test_foreign_and_embedding_elements_are_removed_with_content(tag: str) -> None:
    out = _clean(f'<{tag} src="http://x" data="http://x"><div xmlns="http://www.w3.org/1999/xhtml">'
                 f'<img src="http://x/i.png" onerror="alert(1)"/></div></{tag}><circle r="2"/>')
    assert tag not in out and "http://x" not in out and "alert" not in out and "div" not in out
    assert '<circle r="2"/>' in out


def test_animation_that_could_change_a_reference_is_removed() -> None:
    out = _clean('<a><set attributeName="href" to="javascript:alert(1)"/>'
                 '<animate attributeName="xlink:href" values="javascript:alert(1)"/>'
                 '<rect width="1" height="1"><animateTransform attributeName="transform"/>'
                 "</rect></a>")
    assert "javascript" not in out and "animate" not in out and "<set" not in out


@pytest.mark.parametrize(
    "value",
    ["url(http://evil.example/x)", "url('https://evil.example/x')", "url(//evil.example/x)",
     "url(data:image/png;base64,AAAA)", "u\\72l(http://evil.example/x)",
     "image-set('http://evil.example/x' 1x)", "expression(alert(1))", "url(#a) url(http://e/x)"],
)
def test_external_urls_in_style_and_presentation_attributes_are_stripped(value: str) -> None:
    out = _clean(f'<rect width="2" height="2" fill="{value}" style="fill:{value};stroke:red"/>')
    assert "evil" not in out and "http" not in _inside(out) and "expression" not in out
    assert "data:" not in out and "\\" not in out
    assert 'style="stroke:red"' in out


def test_fragment_urls_are_kept() -> None:
    body = ('<defs><linearGradient id="g"><stop offset="0" stop-color="red"/></linearGradient>'
            '<clipPath id="c"><rect width="5" height="5"/></clipPath></defs>'
            '<rect width="9" height="9" fill="url(#g)" clip-path="url( \'#c\' )" '
            'style="stroke:url(#g) blue"/>')
    out = _clean(body)
    assert 'fill="url(#g)"' in out and "clip-path=\"url( '#c' )\"" in out
    assert 'style="stroke:url(#g) blue"' in out


def test_style_sheets_keep_safe_rules_only() -> None:
    kept = _clean(
        "<style>/* c */ path { fill: red; behavior: url(x.htc) } .a>.b{stroke:blue}</style>"
    )
    assert "<style>path{fill:red}.a&gt;.b{stroke:blue}</style>" in kept
    for sheet in ("@import url(http://evil.example/x.css);", "@font-face{src:url(http://e/f)}",
                  "p{fill:u\\72l(http://e/x)}", "p{fill:red}</style><script>alert(1)</script>"):
        out = _clean(f"<style><![CDATA[{sheet}]]></style><path d='M0 0'/>")
        assert "<style" not in out and "evil" not in out and "alert" not in out
    out = _clean("<style>p{fill:url(http://e/x);stroke:red}</style>")
    assert "<style>p{stroke:red}</style>" in out


def test_embedded_rasters_are_kept_only_when_they_are_rasters() -> None:
    png = base64.b64encode(PNG_1PX).decode("ascii")
    out = _clean(f'<image width="1" height="1" xlink:href="data:image/png;base64,{png}"/>')
    assert f'xlink:href="data:image/png;base64,{png}"' in out
    for href in ("http://evil.example/x.png", "data:image/svg+xml;base64,PHN2Zy8+",
                 "data:image/png;base64,PHN2Zy8+", "data:text/html;base64,PHN2Zy8+",
                 f"data:image/png,{png}", "/api/asset/a-0123456789abcdef"):
        assert "<image" not in _clean(f'<image width="1" height="1" href="{href}"/>')


def test_editor_metadata_and_other_namespaces_are_dropped() -> None:
    raw = (b'<svg xmlns="http://www.w3.org/2000/svg" '
           b'xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" '
           b'inkscape:version="1.3" width="4" height="4"><metadata><x/></metadata>'
           b'<inkscape:grid/><g inkscape:label="Layer 1"><!-- note --><?pi x?>'
           b'<path d="M0 0"/></g></svg>')
    out = sanitize_svg(raw).decode()
    assert out == ('<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4">'
                   '<g><path d="M0 0"/></g></svg>')


# ---------------------------------------------------------------- refused


@pytest.mark.parametrize(
    "raw",
    [
        b'<?xml version="1.0"?><!DOCTYPE svg PUBLIC "-//W3C//DTD SVG 1.1//EN" '
        b'"http://www.w3.org/Graphics/SVG/1.1/DTD/svg11.dtd"><svg xmlns="http://www.w3.org/2000/svg"/>',
        b'<!DOCTYPE svg [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        b'<svg xmlns="http://www.w3.org/2000/svg"><text>&xxe;</text></svg>',
        b'<!DOCTYPE l [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
        b'<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]>'
        b'<svg xmlns="http://www.w3.org/2000/svg"><text>&c;</text></svg>',
        '<!DOCTYPE svg><svg xmlns="http://www.w3.org/2000/svg"/>'.encode("utf-16"),
    ],
    ids=["public-dtd", "xxe", "billion-laughs", "utf16-doctype"],
)
def test_doctype_and_entities_are_refused(raw: bytes) -> None:
    with pytest.raises(SvgRefused, match="DOCTYPE|entity"):
        sanitize_svg(raw)


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        (b'<svg xmlns="http://www.w3.org/2000/svg"><text>&nbsp;</text></svg>', "well-formed"),
        (b'<svg xmlns="http://www.w3.org/2000/svg"><g></svg>', "well-formed"),
        (b"<html><svg/></html>", "root"),
        (b'<svg xmlns="http://www.w3.org/1999/xhtml"/>', "root"),
        (b"\x1f\x8b\x08\x00compressed", "svgz"),
        (b"", "empty"),
        (b'<svg xmlns="http://www.w3.org/2000/svg"><use xlink:href="#a"/></svg>', "well-formed"),
    ],
)
def test_what_is_not_an_svg_is_refused(raw: bytes, reason: str) -> None:
    with pytest.raises(SvgRefused, match=reason):
        sanitize_svg(raw)


def test_size_and_nesting_are_capped() -> None:
    with pytest.raises(SvgRefused, match="elements"):
        sanitize_svg(_svg("<g/>" * (svgsafe.MAX_SVG_ELEMENTS + 1)))
    deep = svgsafe.MAX_SVG_DEPTH
    with pytest.raises(SvgRefused, match="deep"):
        sanitize_svg(_svg("<g>" * deep + "</g>" * deep))
    sanitize_svg(_svg("<g>" * (deep - 1) + "</g>" * (deep - 1)))


def test_hostile_values_take_linear_time() -> None:
    """Long runs that would make a backtracking regex quadratic finish at once."""
    n = 400_000
    started = time.perf_counter()
    out = _clean(
        f'<rect width="1{" " * n}x" height="2" fill="{"a" * n}" style="fill:{"b" * n}"/>'
        f"<style>{'/*' * n}</style><path d=\"M0 0{' ' * n}!\"/>"
    )
    assert "<rect" in out and "<style" not in out  # an unclosed comment is no sheet
    with pytest.raises(svgpdf.Unsupported):
        svgpdf.path_segments("M0 0" + " " * n + "!")
    with pytest.raises(svgpdf.Unsupported):
        svgpdf.plan_svg(_svg(f'<path d="M0 0" transform="scale(1){" " * n}!"/>'))
    with pytest.raises(svgpdf.Unsupported):
        svgpdf.plan_svg(_svg(f'<path d="M0 0" stroke-width="1{" " * n}x"/>'))
    assert time.perf_counter() - started < 5
    with pytest.raises(SvgRefused, match="bytes"):
        sanitize_svg(_svg(" " * svgsafe.MAX_SVG_BYTES))


def test_use_loops_and_use_bombs_are_refused() -> None:
    with pytest.raises(SvgRefused, match="loop"):
        sanitize_svg(
            _svg('<g id="a"><use xlink:href="#b"/></g><g id="b"><use xlink:href="#a"/></g>')
        )
    with pytest.raises(SvgRefused, match="loop"):
        sanitize_svg(_svg('<g id="a"><use href="#a"/></g>'))
    levels = ['<path id="l0" d="M0 0"/>']
    for i in range(1, 7):  # 10**6 paths once expanded
        uses = "".join(f'<use xlink:href="#l{i - 1}"/>' for _ in range(10))
        levels.append(f'<g id="l{i}">{uses}</g>')
    with pytest.raises(SvgRefused, match="expands"):
        sanitize_svg(_svg("<defs>" + "".join(levels) + "</defs>"))


# ---------------------------------------------------------------- kept


def test_what_drawings_need_is_kept() -> None:
    body = (
        '<defs><symbol id="s" overflow="visible"><path d="M0 0h4v4z"/></symbol>'
        '<radialGradient id="r" xlink:href="#g" cx=".5" gradientTransform="rotate(10)"/>'
        '<linearGradient id="g"><stop offset="1" stop-opacity=".5"/></linearGradient>'
        '<clipPath id="c" clipPathUnits="objectBoundingBox"><circle r=".5"/></clipPath>'
        '<marker id="m" markerWidth="4" orient="auto"><path d="M0 0L4 2z"/></marker>'
        '<filter id="f"><feGaussianBlur stdDeviation="2"/></filter></defs>'
        '<g transform="translate(1 2) scale(2)" opacity=".8">'
        '<use xlink:href="#s" x="3"/><line x1="0" x2="5" marker-end="url(#m)"/>'
        '<text x="1" y="9" font-family="Archivo Narrow" xml:space="preserve">'
        'M<tspan dy="2">u</tspan> = 3</text>'
        '<rect width="3" height="3" fill="url(#r)" clip-path="url(#c)" filter="url(#f)"/>'
        '<polygon points="0,0 1,1 2,0"/><ellipse rx="1" ry="2"/><polyline points="0 0 1 1"/></g>'
    )
    out = _clean(body, attrs='viewBox="0 0 10 10"')
    for piece in ('<symbol id="s" overflow="visible">', '<use x="3" xlink:href="#s"/>',
                  'xlink:href="#g"', 'gradientTransform="rotate(10)"', '<clipPath id="c"',
                  'marker-end="url(#m)"', '<feGaussianBlur stdDeviation="2"/>',
                  'xml:space="preserve">M<tspan dy="2">u</tspan> = 3</text>',
                  'transform="translate(1 2) scale(2)"', "<polygon", "<ellipse", "<polyline"):
        assert piece in out, piece


def test_the_root_gets_a_size_in_px() -> None:
    root = _clean("", 'viewBox="0 0 30 20"')
    assert root.endswith('viewBox="0 0 30 20" width="30" height="20"/>')
    assert 'width="40" height="20"' in _clean("", 'width="30pt" height="15pt"')
    assert 'width="96" height="150"' in _clean("", 'width="1in" height="100%"')
    assert 'width="300" height="150"' in _clean("", "")
    sizes = _clean("", 'width="50%" height="2em" viewBox="0 0 8 6"')
    assert 'width="8" height="6"' in sizes


def test_sanitising_twice_changes_nothing() -> None:
    raw = _svg('<a href="#x"><style>p{fill:red}</style><rect style="fill: blue ; stroke : url(#g)" '
               'width="1" height="1" onclick="x()"/></a><text>a &amp; b &lt; c</text>',
               'width="3mm" height="10"')
    once = sanitize_svg(raw)
    assert sanitize_svg(once) == once
    typst = sanitize_svg(TYPST_EQUATION.read_bytes())
    assert sanitize_svg(typst) == typst


def test_a_typst_equation_keeps_its_meaning() -> None:
    raw = TYPST_EQUATION.read_bytes()
    out = sanitize_svg(raw).decode("utf-8")

    def parts(text: str) -> tuple[list[str], list[str], list[str]]:
        return (re.findall(r'<path[^>]* d="([^"]*)"', text),
                re.findall(r'transform="([^"]*)"', text),
                re.findall(r'href="(#[^"]*)"', text))

    assert parts(out) == parts(raw.decode("utf-8"))
    assert out.count("<symbol") == raw.count(b"<symbol") == 16
    assert out.count("<use") == raw.count(b"<use") == 18
    # Same size, in px: 359.08pt x 51.3pt.
    assert 'width="478.7685" height="68.3947"' in out


def test_a_typst_equation_renders_the_same_pixels() -> None:
    resvg = pytest.importorskip("resvg_py")
    from PIL import Image, ImageChops

    raw = TYPST_EQUATION.read_bytes()
    before = resvg.svg_to_bytes(svg_string=raw.decode(), dpi=96.0, skip_system_fonts=True)
    after = resvg.svg_to_bytes(svg_string=sanitize_svg(raw).decode(), skip_system_fonts=True)
    a = Image.open(io.BytesIO(bytes(before)))
    b = Image.open(io.BytesIO(bytes(after)))
    assert a.size == b.size == (479, 68)
    assert ImageChops.difference(a, b).getbbox() is None


# ---------------------------------------------------------------- the asset store


def test_the_store_keeps_the_sanitised_svg_under_its_hash(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    raw = _svg('<script>alert(1)</script><path d="M0 0L9 9" onclick="x()"/>')
    item = store.put_bytes(raw, "image/svg+xml")
    assert item.mime == "image/svg+xml"
    assert item.data == sanitize_svg(raw) and b"script" not in item.data
    assert item.asset_id == asset_id_for(item.data)
    assert (tmp_path / f"{item.asset_id}.svg").read_bytes() == item.data
    assert AssetStore(tmp_path).get(item.asset_id) == item
    assert store.data_uri(item.asset_id).startswith("data:image/svg+xml;base64,")
    # The same picture sent again, raw or already clean, is the same asset.
    assert store.put_bytes(item.data, "image/svg+xml").asset_id == item.asset_id


def test_markup_sent_under_a_raster_type_is_still_sanitised(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    for raw in (b'\xef\xbb\xbf<?xml version="1.0"?>' + _svg("<script>alert(1)</script>"),
                b"\n  " + _svg("<script>alert(1)</script>")):
        for mime in ("image/png", "application/octet-stream", ""):
            item = store.put_bytes(raw, mime)
            assert item.mime == "image/svg+xml" and b"script" not in item.data


def test_the_store_refuses_bad_svgs_and_fake_rasters(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    with pytest.raises(DocumentError, match="DOCTYPE"):
        store.put_bytes(b"<!DOCTYPE svg><svg xmlns='http://www.w3.org/2000/svg'/>", "image/svg+xml")
    with pytest.raises(DocumentError, match="not a image/png"):
        store.put_bytes(b"MZ\x90\x00 not a picture", "image/png")
    with pytest.raises(DocumentError, match="unsupported"):
        store.put_bytes(b"plain text", "text/html")
    assert store.ids_on_disk() == []


def test_a_file_dropped_into_the_folder_is_never_served_as_it_is(tmp_path: Path) -> None:
    (tmp_path / "a-planted.svg").write_bytes(_svg('<script>alert(1)</script><circle r="1"/>'))
    (tmp_path / "a-doctype.svg").write_bytes(b"<!DOCTYPE svg><svg/>")
    (tmp_path / "a-page.html").write_bytes(b"<script>alert(1)</script>")
    (tmp_path / "a-typed.bin").write_bytes(b"<script>alert(1)</script>")
    (tmp_path / "a-typed.mime").write_text("text/html", encoding="utf-8")
    store = AssetStore(tmp_path)
    planted = store.get("a-planted")
    assert planted is not None and planted.mime == "image/svg+xml"
    assert b"script" not in planted.data and b"<circle" in planted.data
    for asset_id in ("a-doctype", "a-page", "a-typed"):
        assert store.get(asset_id) is None


# ---------------------------------------------------------------- serving


@pytest.fixture
def live(tmp_path: Path) -> Iterator[LiveHost]:
    with LiveHost(tmp_path / "root") as host:
        yield host


def test_svg_assets_are_served_so_they_can_run_nothing(live: LiveHost) -> None:
    raw = _svg('<script>alert(1)</script><rect width="5" height="5" onload="x()"/>')
    status, stored = live.post("/api/asset", {"mime": "image/svg+xml",
                                              "data_base64": base64.b64encode(raw).decode()})
    assert status == 200 and stored["mime"] == "image/svg+xml"
    status, headers, body = live.raw("GET", stored["url"])
    assert status == 200
    assert headers["Content-Type"] == "image/svg+xml"
    assert headers["X-Content-Type-Options"] == "nosniff"
    csp = headers["Content-Security-Policy"]
    assert "default-src 'none'" in csp and "style-src 'unsafe-inline'" in csp and "sandbox" in csp
    assert "script-src" not in csp
    assert body == sanitize_svg(raw) and b"alert" not in body
    # Rasters get the same walls.
    status, png = live.post("/api/asset", {"mime": "image/png",
                                           "data_base64": base64.b64encode(PNG_1PX).decode()})
    status, headers, _ = live.raw("GET", png["url"])
    assert headers["Content-Type"] == "image/png" and headers["X-Content-Type-Options"] == "nosniff"


def test_an_svg_the_sanitiser_refuses_is_a_400_naming_why(live: LiveHost) -> None:
    raw = b'<!DOCTYPE svg [<!ENTITY x SYSTEM "file:///c:/windows/win.ini">]><svg>&x;</svg>'
    status, refused = live.post("/api/asset", {"mime": "image/svg+xml",
                                               "data_base64": base64.b64encode(raw).decode()})
    assert status == 400 and "DOCTYPE" in refused["error"]
    assert live.session.assets.ids_on_disk() == []


# ---------------------------------------------------------------- replace_image_source


def _page_with_pictures() -> Document:
    doc = Document()
    doc.apply(AddImage(image_id="i-low", asset_id="a-low", x=0, y=0, width=10, height=10))
    doc.apply(AddImage(image_id="i-mid", asset_id="a-old", x=5, y=6, width=70, height=80,
                       author="agent:claude", layer="plans"))
    doc.apply(AddImage(image_id="i-top", asset_id="a-top", x=1, y=1, width=10, height=10))
    return doc


def test_replace_keeps_id_geometry_z_and_author() -> None:
    doc = _page_with_pictures()
    page = doc.page()
    before = page.images["i-mid"].to_dict()
    order = list(page.z_order)
    doc.apply(ReplaceImageSource(image_id="i-mid", asset_id="a-new"))
    after = page.images["i-mid"].to_dict()
    assert after.pop("asset_id") == "a-new"
    assert before.pop("asset_id") == "a-old"
    assert after == before  # id, x, y, width, height, z, author, layer, lock
    assert page.z_order == order
    assert doc.changes_since(3).touched() == {"p0": ("i-mid",)}


def test_replace_is_refused_on_a_locked_or_unknown_image() -> None:
    doc = _page_with_pictures()
    doc.apply(SetImageLock(image_id="i-mid", locked=True))
    with pytest.raises(DocumentError, match="locked"):
        doc.apply(ReplaceImageSource(image_id="i-mid", asset_id="a-new"))
    assert doc.page().images["i-mid"].asset_id == "a-old"
    assert doc.page().images["i-mid"].locked is True
    with pytest.raises(DocumentError, match="unknown image"):
        doc.apply(ReplaceImageSource(image_id="i-none", asset_id="a-new"))
    for bad in ("../host", "a.svg", ""):
        with pytest.raises(DocumentError):
            ReplaceImageSource(image_id="i-mid", asset_id=bad)


def test_replace_is_undone_by_replacing_back() -> None:
    doc = _page_with_pictures()
    doc.apply(ReplaceImageSource(image_id="i-mid", asset_id="a-new"))
    doc.apply_dict({"op": "replace_image_source", "image_id": "i-mid", "asset_id": "a-old"})
    assert doc.page().images["i-mid"].asset_id == "a-old"


def test_the_board_undoes_replace_with_the_old_asset() -> None:
    source = (Path(__file__).parents[1] / "src/apeSketch/host/static/kinds/image.js").read_text(
        encoding="utf-8"
    )
    invert = source[source.index("invert: {"):source.index("applicable: {")]
    assert re.search(r"replace_image_source\(op, page, pageId\)[\s\S]*?asset_id: im\.asset_id",
                     invert)
    assert "replace_image_source(op, page)" in source[source.index("applicable: {"):]


def test_an_agent_replaces_only_its_own_pictures() -> None:
    doc = _page_with_pictures()
    op = {"op": "replace_image_source", "image_id": "i-low", "asset_id": "a-new"}
    with pytest.raises(DocumentError, match="allow_foreign"):
        doc.apply_batch([op], author="agent:claude#1", base_revision=doc.revision)
    doc.apply_batch([op], author="agent:claude#1", base_revision=doc.revision,
                    allow_foreign=["i-low"])
    assert doc.page().images["i-low"].asset_id == "a-new"


# ---------------------------------------------------------------- export


def _svg_board(tmp_path: Path) -> tuple[Document, AssetStore, str, str]:
    store = AssetStore(tmp_path)
    eq = store.put_bytes(TYPST_EQUATION.read_bytes(), "image/svg+xml").asset_id
    texty = store.put_bytes(_svg('<text x="1" y="8">T</text>', 'viewBox="0 0 10 10"'),
                            "image/svg+xml").asset_id
    doc = Document()
    doc.apply(AddImage(image_id="i-eq", asset_id=eq, x=10, y=10, width=479, height=68))
    doc.apply(AddImage(image_id="i-eq2", asset_id=eq, x=10, y=100, width=240, height=34))
    doc.apply(AddImage(image_id="i-text", asset_id=texty, x=300, y=100, width=40, height=40))
    return doc, store, eq, texty


def test_svg_export_embeds_each_picture_whole_as_vector(tmp_path: Path) -> None:
    doc, store, eq, _ = _svg_board(tmp_path)
    svg = page_to_svg(doc.page(), assets=store)
    hrefs = re.findall(
        r'<image data-image-id="(i-[a-z0-9]+)"[^>]* href="data:image/svg\+xml;base64,([^"]+)"', svg
    )
    assert [h[0] for h in hrefs] == ["i-eq", "i-eq2", "i-text"]
    stored = store.get(eq)
    assert stored is not None
    assert base64.b64decode(hrefs[0][1]) == stored.data
    # The pictures' own ids stay inside their own documents: none reach the page.
    assert "<symbol" not in svg and 'id="g' not in svg


def test_png_export_draws_svg_pictures(tmp_path: Path) -> None:
    pytest.importorskip("resvg_py")
    from PIL import Image

    doc, store, _, _ = _svg_board(tmp_path)
    doc.apply(SetBackground(color="#ffffff"))
    png = page_to_png(doc.page(), assets=store, fit=(10, 10, 479, 68))
    image = Image.open(io.BytesIO(png)).convert("L")
    assert image.size == (479, 68)
    dark = sum(1 for value in image.get_flattened_data() if value < 128)
    assert dark > 1500


def test_pdf_export_draws_paths_and_falls_back_to_pixels(tmp_path: Path) -> None:
    pytest.importorskip("reportlab")
    pytest.importorskip("resvg_py")
    doc, store, eq, texty = _svg_board(tmp_path)
    vector_only = Document()
    vector_only.apply(AddImage(image_id="i-eq", asset_id=eq, x=0, y=0, width=479, height=68))
    pdf = page_to_pdf(vector_only.page(), assets=store, fit="content")
    assert b"/Subtype /Image" not in pdf
    stored = store.get(eq)
    assert stored is not None
    assert len(svgpdf.plan_svg(stored.data)) == 19  # 18 glyphs and the fraction bar
    mixed = page_to_pdf(doc.page(), assets=store, fit="content")
    assert b"/Subtype /Image" in mixed  # the picture with text, as pixels
    stored = store.get(texty)
    assert stored is not None
    with pytest.raises(svgpdf.Unsupported):
        svgpdf.plan_svg(stored.data)


def test_svg_path_data_becomes_moves_lines_and_cubics() -> None:
    segs = svgpdf.path_segments("M1,2 l3 4h1v-1Z m1 1 q1 1 2 0 t2 0 c0 1 1 1 1 0 s1 -1 1 0")
    kinds = [s[0] for s in segs]
    assert kinds == [0, 1, 1, 1, 3, 0, 2, 2, 2, 2]
    assert segs[1] == (1, 4.0, 6.0) and segs[3] == (1, 5.0, 5.0)
    assert segs[5] == (0, 2.0, 3.0)  # relative to the closed subpath's start
    assert segs[-1][-2:] == (8.0, 3.0)
    # Packed arc flags ("a1 1 0 01 2 0") and a half-circle that ends where it should.
    arc = svgpdf.path_segments("M0 0a1 1 0 01 2 0")
    assert [s[0] for s in arc] == [0, 2, 2] and arc[-1][-2:] == (2.0, 0.0)
    assert max(abs(s[4]) for s in arc[1:]) == pytest.approx(1.0, abs=0.01)
    with pytest.raises(svgpdf.Unsupported):
        svgpdf.path_segments("M0 0 L1")
    with pytest.raises(svgpdf.Unsupported):
        svgpdf.path_segments("10 10")
