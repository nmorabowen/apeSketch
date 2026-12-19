"""Text layout over the shipped fonts (spec 0.3): fixture parity, measure, snapshot."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from apeSketch import textlayout
from apeSketch.document import Document
from apeSketch.geometry import BBox, bbox
from apeSketch.host.instance import resolve_instance
from apeSketch.host.server import SessionHttpServer, bind_http
from apeSketch.host.session_store import SessionStore
from apeSketch.ops import AddText
from apeSketch.session import SketchSession
from apeSketch.textlayout import (
    DEFAULT_FONT_SIZE,
    MIN_TEXT_SIZE,
    layout_blocks,
    layout_text,
    measure_request,
    measure_text,
    measured_text_box,
    pages_layout,
)
from apeSketch.types import TextBlock, TextObject, TextRun, parse_blocks

FIXTURE = Path(__file__).parent / "fixtures" / "wrap_cases.json"
CASES: list[dict[str, Any]] = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]
PROBES: dict[str, dict[str, float]] = json.loads(FIXTURE.read_text(encoding="utf-8"))[
    "probes_100px"
]
WIDTH_TOL = 0.01


def _text(width: float, content: str = "", **kw: Any) -> TextObject:
    return TextObject(text_id="t1", content=content, x=10, y=20, width=width, height=40, **kw)


# ----------------------------------------------------------------- fixture parity


def test_fixture_has_thirty_five_cases() -> None:
    # 30 of text alone, 5 with inline math (spec item 11).
    assert len(CASES) == 35
    assert len({c["id"] for c in CASES}) == 35
    assert sum(1 for c in CASES if _has_math(c)) == 5


def _has_math(case: dict[str, Any]) -> bool:
    return any(r.get("math") for b in case["text"]["blocks"] for r in b["runs"])


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_wrap_matches_the_board(case: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    spec = case["text"]
    expected = case["expected"]
    # Inline math: the case's renders, as the harness files them for textwrap.js;
    # a math run not listed has no render (laid out as its source).
    renders = {
        (m["source"], float(m["font_size"]), m["color"]): (m["width"], m["height"], m["baseline"])
        for m in case.get("math", [])
    }
    monkeypatch.setattr(
        textlayout,
        "_math_metrics",
        lambda source, font_size, color: renders.get((source, float(font_size), color)),
    )
    layout = layout_blocks(
        parse_blocks(spec["blocks"]),
        width=spec["width"],
        font_size=spec.get("font_size", DEFAULT_FONT_SIZE),
        bold=spec["bold"],
        italic=spec["italic"],
    )
    assert len(layout.blocks) == len(expected["blocks"])
    for got, want in zip(layout.blocks, expected["blocks"], strict=True):
        assert got.max_width == want["max_width"]
        assert [line.text for line in got.lines] == [line["text"] for line in want["lines"]]
        for line, ref in zip(got.lines, want["lines"], strict=True):
            assert line.height == ref["height"]
            assert line.width == pytest.approx(ref["width"], abs=WIDTH_TOL)
    assert layout.content_height == expected["content_height"]
    assert layout.missing == ()


@pytest.mark.parametrize("face", ["Regular", "Italic", "Bold", "BoldItalic"])
def test_advances_match_the_browser_probes(face: str) -> None:
    bold = face.startswith("Bold")
    italic = face.endswith("Italic")
    for sample, width in PROBES[face].items():
        got = measure_text(sample, font_size=100, bold=bold, italic=italic)
        assert got == pytest.approx(width, abs=1e-4)


# ------------------------------------------------------------------- the rule


def test_fallback_glyph_comes_from_dejavu() -> None:
    # Archivo Narrow has no phi; DejaVu Sans's advance is 1351/2048 em.
    assert measure_text("φ", font_size=2048) == pytest.approx(1351)


def test_standard_ligatures_are_applied_within_archivo() -> None:
    # Archivo Narrow Regular: f = 228 units, the f_f ligature 442 (not 456).
    assert measure_text("ff", font_size=1000) == pytest.approx(442)
    assert measure_text("f f", font_size=1000) == pytest.approx(
        2 * 228 + measure_text(" ", font_size=1000)
    )
    # Bold's ligatures keep the components' advance.
    assert measure_text("ff", font_size=1000, bold=True) == pytest.approx(
        2 * measure_text("f", font_size=1000, bold=True)
    )


def test_glyph_in_neither_font_is_measured_as_notdef_and_reported() -> None:
    layout = layout_blocks(parse_blocks(None, content="a \u4e2d"), width=400)
    assert layout.missing == ("\u4e2d",)
    notdef = 1229 * 28 / 2048  # DejaVu Sans .notdef advance
    width = measure_text("a ", font_size=28) + notdef
    assert layout.lines[0].width == pytest.approx(width)
    assert layout.to_dict()["missing"] == ["U+4E2D"]


def test_canvas_whitespace_and_ignorables() -> None:
    space = measure_text(" ", font_size=20)
    assert measure_text("\t", font_size=20) == pytest.approx(space)
    assert measure_text("​", font_size=20) == 0.0
    # U+FEFF is whitespace in JavaScript (a break opportunity), unlike Python's \s.
    layout = layout_blocks(parse_blocks(None, content="aaaa﻿bbbb"), width=8 + 30, font_size=20)
    assert [line.text for line in layout.lines] == ["aaaa﻿", "bbbb"]


def test_whitespace_never_breaks_and_long_words_overflow() -> None:
    layout = layout_blocks(parse_blocks(None, content="Supercalifragilistico   x"), width=60)
    assert [line.text for line in layout.lines] == ["Supercalifragilistico   ", "x"]
    first = layout.lines[0]
    assert first.width > first.ink_width > layout.blocks[0].max_width


def test_line_height_tracks_the_largest_run() -> None:
    block = TextBlock(runs=[TextRun(text="a "), TextRun(text="B", font_size=40)])
    layout = layout_blocks([block], width=400, font_size=16)
    assert [line.height for line in layout.lines] == [50.0]
    empty = layout_blocks([TextBlock(runs=[])], width=400, font_size=16)
    assert [line.height for line in empty.lines] == [20.0]
    assert empty.text_height == 8 + 20 + 2
    assert empty.content_height == MIN_TEXT_SIZE


def test_list_blocks_reserve_marker_and_indent() -> None:
    blocks = [TextBlock(kind="ul", indent=2, runs=[TextRun(text="x")])]
    layout = layout_blocks(blocks, width=200)
    assert layout.blocks[0].max_width == 200 - 8 - 36 - 18
    assert layout.blocks[0].inset == 4 + 36 + 18


def test_layout_text_uses_the_box_defaults() -> None:
    text = _text(300, "Muro M1", font_size=22, bold=True)
    plain = layout_blocks(parse_blocks(None, content="Muro M1"), width=300, font_size=22)
    assert layout_text(text).lines[0].width > plain.lines[0].width


# ------------------------------------------------------------- bounds and seam


def test_measured_box_grows_to_the_content() -> None:
    lorem = " ".join(["palabra"] * 40)
    text = _text(120, lorem, font_size=20)
    layout = layout_text(text)
    box = measured_text_box(text)
    assert box == BBox.from_rect(10, 20, 120, layout.text_height)
    assert layout.text_height > text.height
    assert bbox(text, text_measure=measured_text_box) == box
    short = _text(300, "corto", font_size=20)  # 8 + 25 + 2 = 35 <= 40
    assert measured_text_box(short) == BBox.from_rect(10, 20, 300, 40)


def _session_with_texts() -> SketchSession:
    session = SketchSession()
    session.apply(AddText(text_id="t-fit", content="corto", x=0, y=0, width=300, height=60))
    session.apply(
        AddText(
            text_id="t-over",
            content=" ".join(["palabra"] * 30),
            x=10,
            y=400,
            width=160,
            height=40,
            font_size=20,
        )
    )
    return session


def test_snapshot_carries_layout_outside_the_document() -> None:
    session = _session_with_texts()
    message = session.snapshot_message()
    layout = message["layout"]
    assert set(layout) == {"p0"}
    fit, over = layout["p0"]["t-fit"], layout["p0"]["t-over"]
    assert fit == {
        "bbox": {"x": 0.0, "y": 0.0, "width": 300.0, "height": 60.0},
        "lines": 1,
        "content_height": 8 + 35 + 2,
        "overflow": False,
    }
    assert over["overflow"] is True
    assert over["lines"] > 3
    assert over["bbox"]["height"] == over["content_height"] > 40
    assert "layout" not in message["document"]
    assert "layout" not in json.loads(session.document.to_json())


def test_pages_layout_covers_every_page() -> None:
    doc = Document()
    doc.apply_dict({"op": "add_page", "page_id": "p1"})
    doc.apply(AddText(text_id="a", content="x", x=0, y=0, width=50, height=50, page_id="p1"))
    assert pages_layout(doc.pages()) == {
        "p0": {},
        "p1": {
            "a": {
                "bbox": {"x": 0.0, "y": 0.0, "width": 50.0, "height": 50.0},
                "lines": 1,
                "content_height": 8 + 35 + 2,
                "overflow": False,
            }
        },
    }


# ---------------------------------------------------------------- measure input


def test_measure_request_content_and_blocks_agree() -> None:
    by_content = measure_request({"content": "uno dos\ntres", "width": 60, "font_size": 20})
    by_blocks = measure_request(
        {
            "blocks": [
                {"kind": "p", "indent": 0, "runs": [{"text": "uno dos"}]},
                {"kind": "p", "indent": 0, "runs": [{"text": "tres"}]},
            ],
            "width": 60,
            "font_size": 20,
        }
    )
    assert by_content.to_dict() == by_blocks.to_dict()
    out = by_content.to_dict()
    assert [line["text"] for line in out["lines"]] == ["uno ", "dos", "tres"]  # type: ignore[index]
    assert out["height"] == 8 + 3 * 25 + 2 * 2
    assert out["content_height"] == out["height"]
    assert out["missing"] == []


@pytest.mark.parametrize(
    "payload",
    [
        {"width": 100},
        {"content": "x"},
        {"content": 3, "width": 100},
        {"content": "x", "width": 0},
        {"content": "x", "width": -5},
        {"content": "x", "width": True},
        {"content": "x", "width": "100"},
        {"content": "x", "width": float("inf")},
        {"content": "x", "width": 100, "font_size": 0},
        {"content": "x", "width": 100, "bold": "yes"},
        {"blocks": "p", "width": 100},
        {"blocks": [{"kind": "h1", "runs": []}], "width": 100},
    ],
)
def test_measure_request_refuses_bad_input(payload: dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        measure_request(payload)


# ----------------------------------------------------------------- HTTP and schema

_OPENER = build_opener(ProxyHandler({}))


@pytest.fixture
def http(tmp_path: Path) -> Iterator[SessionHttpServer]:
    paths = resolve_instance(root=tmp_path)
    server = bind_http(
        "127.0.0.1",
        0,
        _session_with_texts(),
        advertise_host="127.0.0.1",
        ws_port=0,
        store=SessionStore(paths.sessions),
        instance=paths,
        http_only=True,
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def _call(server: SessionHttpServer, path: str, body: bytes | None = None) -> tuple[int, Any]:
    port = int(server.server_address[1])
    req = Request(
        f"http://127.0.0.1:{port}{path}",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST" if body is not None else "GET",
    )
    try:
        with _OPENER.open(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


def test_http_measure_and_snapshot(http: SessionHttpServer) -> None:
    status, out = _call(
        http, "/api/measure", json.dumps({"content": "Muro M1", "width": 200}).encode()
    )
    assert status == 200
    assert out == measure_request({"content": "Muro M1", "width": 200}).to_dict()
    status, snap = _call(http, "/api/snapshot")
    assert status == 200
    assert snap["layout"]["p0"]["t-over"]["overflow"] is True


@pytest.mark.parametrize("body", [b"{}", b"[1]", b"not json", b'{"content": "x", "width": -1}'])
def test_http_measure_bad_input_is_400(http: SessionHttpServer, body: bytes) -> None:
    status, out = _call(http, "/api/measure", body)
    assert status == 400
    assert out["error"]


def test_static_text_files_are_served_with_cors(http: SessionHttpServer) -> None:
    port = int(http.server_address[1])
    for path in ("/textwrap.js", "/brand/fonts/DejaVuSans.ttf", "/fonts/ArchivoNarrow-Italic.ttf"):
        with _OPENER.open(f"http://127.0.0.1:{port}{path}", timeout=5) as resp:
            assert resp.status == 200
            assert resp.headers["Access-Control-Allow-Origin"] == "*"


def _layout_validator(definition: str) -> Any:
    jsonschema = pytest.importorskip("jsonschema")
    referencing = pytest.importorskip("referencing")
    from apeSketch.schema import LAYOUT_SCHEMA, all_schemas, load_schema

    registry: Any = referencing.Registry().with_resources(
        (uri, referencing.Resource.from_contents(s)) for uri, s in all_schemas().items()
    )
    root = load_schema(LAYOUT_SCHEMA)
    cls = jsonschema.validators.validator_for(root)
    cls.check_schema(root)
    schema = {"$ref": f"{root['$id']}#/$defs/{definition}"}
    return cls(schema, registry=registry)


def test_layout_schema_validates_snapshot_and_measure() -> None:
    snapshot = _session_with_texts().snapshot_message()["layout"]
    snapshot["p0"]["t-x"] = {**snapshot["p0"]["t-fit"], "missing": ["U+1F600"]}
    assert list(_layout_validator("snapshot_layout").iter_errors(snapshot)) == []
    request_validator = _layout_validator("measure_request")
    response_validator = _layout_validator("measure_response")
    from apeSketch.schema import LAYOUT_SCHEMA, load_schema

    examples = load_schema(LAYOUT_SCHEMA)["$defs"]["measure_request"]["examples"]
    for example in examples:
        assert list(request_validator.iter_errors(example)) == []
        response = measure_request(example).to_dict()
        assert list(response_validator.iter_errors(response)) == []
    assert list(request_validator.iter_errors({"width": 10})) != []
    assert list(_layout_validator("snapshot_layout").iter_errors({"p0": {"t": {}}})) != []


# -------------------------------------------------------------------- real board


def test_real_board_lays_out(real_board: Path) -> None:
    doc = Document.from_json(real_board.read_text(encoding="utf-8"))
    layout = pages_layout(doc.pages())
    texts = doc.page("p0").texts
    assert texts
    assert set(layout["p0"]) == set(texts)
    for tid, entry in layout["p0"].items():
        text = texts[tid]
        assert entry["lines"] >= 1  # type: ignore[operator]
        box = entry["bbox"]
        assert box["width"] >= text.width - 1e-9  # type: ignore[index]
        assert box["height"] >= text.height - 1e-9  # type: ignore[index]
