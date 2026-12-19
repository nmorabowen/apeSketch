"""Math rendered by Typst on the host (spec 1 item 11, ADR 0016 amendment A1).

The tests that render need the ``[math]`` extra (typst-py) and skip without it;
the source rules, the wrap rule, the refusal without the extra and the
fallback drawing run everywhere.
"""

from __future__ import annotations

import base64
import re
import time
import types
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from apeSketch import mathrender, svgpdf, textlayout
from apeSketch.agent import bodies
from apeSketch.agent.local import LocalBackend
from apeSketch.assets import AssetStore
from apeSketch.document import Document
from apeSketch.errors import BatchError, DocumentError, RenderUnavailableError
from apeSketch.export import page_to_pdf, page_to_svg
from apeSketch.kinds.text import TextRun
from apeSketch.mathrender import MathSourceError, check_source
from apeSketch.ops import AddEquation, AddText, SetEquationSource, op_from_dict, op_to_dict
from apeSketch.session import error_response
from apeSketch.textlayout import BASELINE_RATIO, layout_blocks
from apeSketch.types import EquationObject, parse_blocks
from livehost import LiveHost

HAS_TYPST = mathrender.available()
needs_typst = pytest.mark.skipif(not HAS_TYPST, reason="the [math] extra (typst) is not installed")

FLEXURE = "M_u <= phi M_n"
FRACTION = "M_u = frac(w_u L^2, 8)"
MATRIX = "K = (E A) / L mat(1, -1; -1, 1)"


@pytest.fixture
def no_math(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A host without the [math] extra: a renderer that finds no typst."""
    renderer = mathrender._Renderer()  # pyright: ignore[reportPrivateUsage]
    renderer._missing = True  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(mathrender, "_RENDERER", renderer)
    yield


def _math_text(text_id: str, source: str, *, width: float = 400, font_size: float = 24) -> AddText:
    blocks = (
        {
            "kind": "p",
            "indent": 0,
            "runs": [
                {"text": "Se verifica "},
                {"text": source, "math": True},
                {"text": " en la base."},
            ],
        },
    )
    return AddText(
        text_id=text_id,
        content=f"Se verifica ${source}$ en la base.",
        x=10,
        y=10,
        width=width,
        height=80,
        font_size=font_size,
        blocks=blocks,
    )


# ------------------------------------------------------------------ sources


@pytest.mark.parametrize(
    "source",
    [
        FLEXURE,
        FRACTION,
        MATRIX,
        'x "#std $ // in a string" y',
        "a \\$ b \\# c",
        "sum_(i=1)^n x_i",
        "f'_c",
    ],
)
def test_math_sources_pass_the_check(source: str) -> None:
    assert check_source(source) == source


@pytest.mark.parametrize(
    ("source", "why"),
    [
        ('#read("/etc/passwd")', "#"),
        ('#import "@preview/cetz:0.3.0"', "#"),
        ('#image("C:/secret.png")', "#"),
        ("#let x = 1", "#"),
        ('std.read("host.json")', "std"),
        ('std . eval("1")', "std"),
        ('a $ #read("x") $', "bare $"),
        ('a // hidden "\n#read("x")', "comment"),
        ("a /* b */", "comment"),
        ("`raw`", "raw text"),
        ("x\x00y", "control character"),
        ("", "empty"),
        ("   ", "empty"),
        ("x" * (mathrender.MAX_SOURCE_CHARS + 1), "exceeds"),
        ('"unclosed', "string"),
    ],
)
def test_hostile_or_malformed_sources_are_refused_before_typst(source: str, why: str) -> None:
    with pytest.raises(MathSourceError) as caught:
        check_source(source)
    assert why in str(caught.value)


def test_a_source_is_refused_whatever_the_op() -> None:
    with pytest.raises(DocumentError):
        AddEquation(equation_id="eq", source='#read("x")', x=0, y=0)
    with pytest.raises(DocumentError):
        SetEquationSource(equation_id="eq", source='std.read("x")')


def test_font_size_and_box_are_bounded() -> None:
    with pytest.raises(DocumentError):
        AddEquation(equation_id="eq", source="x", x=0, y=0, font_size=10_000)
    with pytest.raises(DocumentError):
        AddEquation(equation_id="eq", source="x", x=0, y=0, width=10)  # width without height


# --------------------------------------------------------------- round trip


def test_equation_and_inline_math_round_trip() -> None:
    eq = EquationObject(
        equation_id="eq-1",
        source=MATRIX,
        x=5,
        y=6,
        width=180,
        height=70,
        font_size=30,
        color="#1a4f8a",
        author="human",
    )
    data = eq.to_dict()
    assert data["source"] == MATRIX
    assert EquationObject.from_dict(data) == eq
    run = TextRun(text=FLEXURE, math=True)
    assert run.to_dict()["math"] is True
    assert TextRun.from_dict(run.to_dict()) == run
    assert "math" not in TextRun(text="plain").to_dict()
    op = AddEquation(equation_id="eq-1", source=FRACTION, x=1, y=2, width=90, height=40)
    assert op_from_dict(op_to_dict(op)) == op


@needs_typst
def test_an_equation_survives_a_save_and_load(tmp_path: Path) -> None:
    doc = Document()
    doc.apply(AddEquation(equation_id="eq-1", source=FRACTION, x=10, y=20))
    doc.apply(_math_text("t-1", FLEXURE))
    path = tmp_path / "board.ape"
    doc.save(path)
    again = Document.load(path)
    eq = again.page().equations["eq-1"]
    assert eq.source == FRACTION
    natural = mathrender.render(FRACTION, 28, display=True)
    assert (eq.width, eq.height) == (natural.width, natural.height)
    runs = again.page().texts["t-1"].blocks[0].runs
    assert [r.math for r in runs] == [None, True, None]
    assert runs[1].text == FLEXURE


# ------------------------------------------------------------------- render


@needs_typst
def test_bad_typst_is_refused_with_the_compilers_message() -> None:
    with pytest.raises(MathSourceError, match="does not compile: unclosed delimiter"):
        mathrender.render("frac(a", 20)
    doc = Document()
    with pytest.raises(DocumentError, match="unclosed delimiter"):
        doc.apply(AddEquation(equation_id="eq", source="frac(a", x=0, y=0, width=9, height=9))
    with pytest.raises(DocumentError, match="unknown variable"):
        doc.apply(_math_text("t", "nosuchthing(x)"))
    assert doc.page().equations == {} and doc.page().texts == {}


@needs_typst
def test_the_same_source_gives_the_same_asset(tmp_path: Path) -> None:
    first = mathrender.render(MATRIX, 28, display=True)
    fresh = mathrender._Renderer()  # pyright: ignore[reportPrivateUsage]  # no cache
    second = fresh.render(MATRIX, 28.0, mathrender.DEFAULT_COLOR, True)
    assert first.svg == second.svg and first.asset_id == second.asset_id
    store = AssetStore(tmp_path)
    assert mathrender.store_render(store, first) == first.asset_id
    stored = store.get(first.asset_id)
    assert stored is not None and stored.data == first.svg  # already sanitised: unchanged
    other = mathrender.render(MATRIX, 30, display=True)
    assert other.asset_id != first.asset_id


@needs_typst
def test_renders_are_vector_svg_with_bundled_fonts_only() -> None:
    out = mathrender.render(FRACTION, 28, display=True)
    assert out.svg.startswith(b"<svg") and b"<path" in out.svg
    assert b"<text" not in out.svg and b"<image" not in out.svg and b"<script" not in out.svg
    assert f'width="{out.width!r}"'.encode() in out.svg[: out.svg.index(b">")]
    assert len(svgpdf.plan_svg(out.svg)) > 5  # draws as PDF paths
    # Display style: the fraction is taller than in text style.
    assert out.height > mathrender.render(FRACTION, 28).height


@needs_typst
def test_baseline_is_where_typst_sets_the_glyphs() -> None:
    # Typst's SVG places an equation's first glyph run at the baseline
    # (matrix(1 0 0 -1 x baseline); scripts get their own). The strut page must agree.
    for source in ("a", "p", "x_2", "y^2 + p", "A_s f_y"):
        out = mathrender.render(source, 100)
        first = re.search(rb"matrix\(1 0 0 -1 [-0-9.]+ ([-0-9.]+)\)", out.svg)
        assert first is not None, source
        assert abs(float(first.group(1)) - out.baseline) < 0.15, (source, out.baseline)
    a = mathrender.render("a", 100)
    p = mathrender.render("p", 100)
    assert a.height - a.baseline < 2  # no descender
    assert p.height - p.baseline > 15  # a descender
    frac = mathrender.render("frac(1, 2)", 100, display=True)
    assert 0.3 * frac.height < frac.baseline < 0.7 * frac.height  # on the math axis


@needs_typst
def test_inline_math_shares_the_texts_baseline_in_export(tmp_path: Path) -> None:
    doc = Document()
    doc.apply(_math_text("t-1", FRACTION))
    svg = page_to_svg(doc.page(), assets=AssetStore(tmp_path))
    out = mathrender.render(FRACTION, 24, color="#111111")
    image = re.search(r'<image data-line="0" data-math="1"[^>]* y="([-0-9.]+)"', svg)
    assert image is not None
    text_y = re.search(r'<text data-line="0"[^>]* y="([-0-9.]+)"[^>]*>Se</text>', svg)
    assert text_y is not None  # a text's y is its baseline
    assert float(image.group(1)) + out.baseline == pytest.approx(float(text_y.group(1)), abs=0.01)


def test_render_timings_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    """A compile that overruns RENDER_TIMEOUT is refused, and the refusal is not cached."""

    class FakeError(Exception):
        pass

    class SlowCompiler:
        calls = 0

        def compile(self, *, input: bytes, format: str) -> list[bytes]:  # noqa: A002
            SlowCompiler.calls += 1
            time.sleep(0.3)
            raise FakeError("never reached")

    monkeypatch.setattr(mathrender, "RENDER_TIMEOUT", 0.05)
    renderer = mathrender._Renderer()  # pyright: ignore[reportPrivateUsage]
    renderer._compiler = SlowCompiler()  # pyright: ignore[reportPrivateUsage]
    renderer._typst = types.SimpleNamespace(TypstError=FakeError)  # pyright: ignore[reportPrivateUsage]
    renderer._pool = ThreadPoolExecutor(max_workers=1)  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(MathSourceError, match="longer than"):
        renderer.render("x", 20.0, "#111111", False)
    time.sleep(0.4)  # the abandoned compile ends and frees the renderer
    with pytest.raises(MathSourceError, match="longer than"):
        renderer.render("x", 20.0, "#111111", False)
    assert SlowCompiler.calls == 2  # tried again: a time-out is not the source's fault
    renderer._pool.shutdown(wait=True)  # pyright: ignore[reportPrivateUsage]


@needs_typst
def test_deep_nesting_and_huge_renders_are_refused() -> None:
    with pytest.raises(MathSourceError, match="depth"):
        mathrender.render("(" * 450 + "x" + ")" * 450, 20)
    with pytest.raises(MathSourceError, match="px a side"):
        mathrender.render("x " * 990, 400)
    with pytest.raises(MathSourceError, match="px a side"):
        mathrender.render("mat(" + ";".join(["x"] * 900) + ")", 400)
    # Math scope has no file functions: `image` is the symbol, the path a string.
    out = mathrender.render('image("tests/fixtures/typst_equation.svg")', 20)
    assert b"<image" not in out.svg
    for name in ("read", "eval", "json", "plugin", "sys", "link"):
        with pytest.raises(MathSourceError, match="unknown variable"):
            mathrender.render(f'{name}("x")', 20)


# --------------------------------------------------------------- wrap rule


def _fake_metrics(
    monkeypatch: pytest.MonkeyPatch, table: dict[str, tuple[float, float, float]]
) -> None:
    monkeypatch.setattr(
        textlayout, "_math_metrics", lambda source, font_size, color: table.get(source)
    )


def test_inline_math_is_one_unbreakable_part(monkeypatch: pytest.MonkeyPatch) -> None:
    _fake_metrics(monkeypatch, {"a + b + c + d": (150.0, 20.0, 15.0)})
    blocks = parse_blocks(
        [
            {
                "kind": "p",
                "indent": 0,
                "runs": [
                    {"text": "uno dos "},
                    {"text": "a + b + c + d", "math": True},
                    {"text": " tres"},
                ],
            }
        ]
    )
    layout = layout_blocks(blocks, width=120, font_size=20)
    texts = [line.text for line in layout.lines]
    # Wider than the box: alone on its line, whole, never split at its spaces.
    assert texts == ["uno dos ", "a + b + c + d ", "tres"]
    math_line = layout.blocks[0].lines[1]
    assert math_line.runs[0].math and math_line.runs[0].width == 150.0


def test_tall_inline_math_lowers_its_line(monkeypatch: pytest.MonkeyPatch) -> None:
    fs = 20.0
    text_base = BASELINE_RATIO * fs
    _fake_metrics(monkeypatch, {"frac(a, b)": (30.0, 40.0, 26.0)})
    blocks = parse_blocks(
        [{"kind": "p", "indent": 0, "runs": [{"text": "x "}, {"text": "frac(a, b)", "math": True}]}]
    )
    line = layout_blocks(blocks, width=400, font_size=fs).blocks[0].lines[0]
    assert line.rise == pytest.approx(26.0 - text_base)
    assert line.height == pytest.approx(line.rise + max(1.25 * fs, text_base + 14.0))


def test_math_without_a_render_wraps_as_its_source(no_math: None) -> None:
    blocks = parse_blocks(
        [{"kind": "p", "indent": 0, "runs": [{"text": "a "}, {"text": "x + y", "math": True}]}]
    )
    layout = layout_blocks(blocks, width=400, font_size=20)
    line = layout.blocks[0].lines[0]
    assert line.text == "a x + y" and not line.runs[-1].math
    assert line.width == pytest.approx(textlayout.measure_text("a x + y", font_size=20))


def test_the_board_wraps_math_like_the_host() -> None:
    # The fixture's math cases run through textwrap.js (wrap_harness.html) and
    # textlayout.py (test_textlayout.py) against the same renders.
    import json

    fixture = Path(__file__).parent / "fixtures" / "wrap_cases.json"
    cases = json.loads(fixture.read_text(encoding="utf-8"))["cases"]
    with_math = [
        c for c in cases if any(r.get("math") for b in c["text"]["blocks"] for r in b["runs"])
    ]
    assert len(with_math) == 5
    board = (Path(mathrender.__file__).parent / "host" / "static" / "textwrap.js").read_text(
        encoding="utf-8"
    )
    assert "export const BASELINE_RATIO = 1035 / 1347;" in board
    assert textlayout.BASELINE_RATIO == 1035 / 1347
    # The key the board files renders under is the host's.
    assert mathrender.math_key("x", 22.0, "#111111") == "inline|22|#111111|x"
    assert mathrender.math_key("x", 22.5, None, True) == "display|22.5||x"
    assert (
        '`${display ? "display" : "inline"}|${Number(fontSize)}|${color || ""}|${source}`' in board
    )


# -------------------------------------------------------- without the extra


def test_math_ops_are_unavailable_without_the_extra(no_math: None, tmp_path: Path) -> None:
    doc = Document()
    with pytest.raises(RenderUnavailableError):
        doc.apply(AddEquation(equation_id="eq", source=FLEXURE, x=0, y=0, width=99, height=20))
    with pytest.raises(BatchError) as caught:
        doc.apply_batch(
            [
                {
                    "op": "add_text",
                    "text_id": "t",
                    "content": "",
                    "x": 0,
                    "y": 0,
                    "width": 90,
                    "height": 40,
                },
                {
                    "op": "set_text_content",
                    "text_id": "t",
                    "content": "$x$",
                    "blocks": [{"kind": "p", "indent": 0, "runs": [{"text": "x", "math": True}]}],
                },
            ],
            author="human",
            base_revision=doc.revision,
        )
    status, body = error_response(caught.value)
    assert status == 501 and body["code"] == "UNAVAILABLE" and body["index"] == 1
    # Plain text still goes through.
    doc.apply(AddText(text_id="t-plain", content="sin math $5", x=0, y=0, width=90, height=40))
    # An agent sees UNAVAILABLE.
    path = tmp_path / "board.ape"
    Document().save(path)
    agent = LocalBackend(file=path, client="test")
    envelope = bodies.call(
        agent,
        "apply",
        {
            "ops": [{"op": "add_equation", "equation_id": "eq", "source": FLEXURE, "x": 0, "y": 0}],
            "base_revision": 0,
        },
    )
    assert envelope["ok"] is False and envelope["error"]["code"] == "UNAVAILABLE"


def test_existing_math_draws_as_its_source_without_the_extra(no_math: None, tmp_path: Path) -> None:
    doc = Document()
    page = doc.page()
    page.add(EquationObject(equation_id="eq-1", source=FRACTION, x=10, y=10, width=120, height=40))
    page.add(parse_text_with_math())
    svg = page_to_svg(page, assets=AssetStore(tmp_path))
    assert 'data-equation-id="eq-1"' in svg and "M_u = frac(w_u L^2, 8)" in svg
    assert "data:image/svg+xml" not in svg
    assert "x_1" in svg  # the inline source, as text
    pytest.importorskip("reportlab")
    pdf = page_to_pdf(page, assets=AssetStore(tmp_path), fit="content")
    assert pdf.startswith(b"%PDF")


def parse_text_with_math() -> Any:
    from apeSketch.types import TextObject

    blocks = parse_blocks(
        [{"kind": "p", "indent": 0, "runs": [{"text": "con "}, {"text": "x_1", "math": True}]}]
    )
    return TextObject(
        text_id="t-1", content="con $x_1$", x=10, y=80, width=300, height=40, blocks=blocks
    )


def test_the_render_endpoint_is_unavailable_without_the_extra(
    no_math: None, tmp_path: Path
) -> None:
    with LiveHost(tmp_path / "root") as host:
        # A 200 that says so: the board asks on every load (no console error each time).
        status, body = host.post("/api/math/render", {"items": [{"source": "x"}]})
        assert status == 200 and body["available"] is False and body["code"] == "UNAVAILABLE"
        assert body["items"] == [
            {"key": "inline|28|#111111|x".replace("#111111", ""), "error": mathrender.EXTRA_HINT}
        ]
        # The ops are refused, 501 UNAVAILABLE.
        status, body = host.post(
            "/api/ops",
            {
                "ops": [{"op": "add_equation", "equation_id": "e", "source": "x", "x": 0, "y": 0}],
                "base_revision": 0,
                "idempotency_key": "k-1",
            },
        )
        assert status == 501 and body["code"] == "UNAVAILABLE"


# ------------------------------------------------------------------ the host


@needs_typst
def test_the_render_endpoint_answers_metrics_and_stores_the_svg(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root") as host:
        status, body = host.post(
            "/api/math/render",
            {
                "items": [
                    {"source": FLEXURE, "font_size": 22, "color": "#111111"},
                    {"source": FRACTION, "font_size": 28, "display": True},
                    {"source": "frac(a", "font_size": 20},
                ]
            },
        )
        assert status == 200
        first, second, bad = body["items"]
        out = mathrender.render(FLEXURE, 22)
        assert first == {"key": "inline|22|#111111|" + FLEXURE, **out.metrics()}
        assert second["key"].startswith("display|28|")
        assert "unclosed delimiter" in bad["error"]
        status, headers, raw = host.raw("GET", f"/api/asset/{first['asset_id']}")
        assert status == 200 and headers["Content-Type"] == "image/svg+xml" and raw == out.svg
        # A write: no token, no render.
        status, _ = host.post("/api/math/render", {"source": "x"}, token=None)
        assert status in (401, 403)
        status, _ = host.post("/api/math/render", {"items": "nope"})
        assert status == 400


@needs_typst
def test_ops_fill_the_natural_box_and_keep_an_authors_scale() -> None:
    doc = Document()
    doc.apply_batch(
        [{"op": "add_equation", "equation_id": "eq", "source": FLEXURE, "x": 0, "y": 0}],
        author="human",
        base_revision=0,
    )
    eq = doc.page().equations["eq"]
    natural = mathrender.render(FLEXURE, 28, display=True)
    assert (eq.width, eq.height) == (natural.width, natural.height)
    doc.apply(
        SetEquationSource(equation_id="eq", width=natural.width * 2, height=natural.height * 2)
    )
    doc.apply(
        SetEquationSource(equation_id="eq", source=FRACTION, font_size=28, width=10, height=5)
    )
    assert (doc.page().equations["eq"].width, doc.page().equations["eq"].height) == (10, 5)
    doc.apply(SetEquationSource(equation_id="eq", source=MATRIX))
    again = mathrender.render(MATRIX, 28, display=True)
    assert doc.page().equations["eq"].width == again.width


# ------------------------------------------------------------------ export


@needs_typst
def test_export_embeds_math_as_vector(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    doc = Document()
    doc.apply(AddEquation(equation_id="eq-k", source=MATRIX, x=10, y=10))
    doc.apply(_math_text("t-1", FLEXURE))
    page = doc.page()
    svg = page_to_svg(page, assets=store)
    display = mathrender.render(MATRIX, 28, display=True)
    hrefs = re.findall(
        r'<image data-equation-id="eq-k"[^>]* href="data:image/svg\+xml;base64,([^"]+)"', svg
    )
    assert len(hrefs) == 1 and base64.b64decode(hrefs[0]) == display.svg
    inline = re.findall(
        r'<image data-line="\d+" data-math="1"[^>]* href="data:image/svg\+xml;base64,([^"]+)"', svg
    )
    assert len(inline) == 1 and base64.b64decode(inline[0]) == mathrender.render(FLEXURE, 24).svg
    assert FLEXURE not in svg.replace("data-", "")  # drawn, not written out
    pytest.importorskip("reportlab")
    pdf = page_to_pdf(page, assets=store, fit="content")
    assert b"/Subtype /Image" not in pdf  # glyph outlines as paths, no pixels
    plain = Document()
    plain.apply(
        AddText(
            text_id="t-1",
            content="Se verifica  en la base.",
            x=10,
            y=10,
            width=400,
            height=80,
            font_size=24,
        )
    )
    assert len(pdf) > len(page_to_pdf(plain.page(), assets=store, fit="content")) + 1000


def test_schema_and_skill_document_math() -> None:
    root = Path(mathrender.__file__).parent
    skill = (root / "agent" / "SKILL.md").read_text(encoding="utf-8")
    for needle in (
        "add_equation",
        "set_equation_source",
        '"math": true',
        "M_u <= phi M_n",
        "frac(",
        "mat(",
        "UNAVAILABLE",
    ):
        assert needle in skill, needle
