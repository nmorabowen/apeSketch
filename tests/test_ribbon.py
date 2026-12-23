"""The smooth brush in exports and boxes, and that the board draws the same circles."""

from __future__ import annotations

import io
import json
import math
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

import apeSketch.host
from apeSketch.document import Document
from apeSketch.export import page_to_pdf, page_to_png, page_to_svg
from apeSketch.geometry import bbox, stroke_draw_width, width_at_pressure
from apeSketch.kinds._ribbon import ribbon_circles, ribbon_path, ribbon_radius
from apeSketch.kinds.stroke import stroke_shapes
from apeSketch.types import InkPoint, Page, Stroke, StrokeStyle

NODE = shutil.which("node")
STATIC = Path(apeSketch.host.__file__).parent / "static"
SCRIPT = Path(__file__).parent / "js" / "ribbon_circles.mjs"

Samples = list[tuple[float, float, float, float]]


def _wave(n: int, step: float = 1.4, ms: float = 4.0) -> Samples:
    return [
        (30 + i * step, 60 + 20 * math.sin(i / 9), i * ms, 0.2 + 0.1 * math.sin(i / 5))
        for i in range(n)
    ]


ZIGZAG: Samples = [
    (20 + i * 20.0, 20.0 if i % 2 else 90.0, i * 4.0, 0.3 + i % 3 * 0.05) for i in range(12)
]
SCRIBBLE: Samples = [
    (100 + 40 * math.sin(i / 3), 60 + 30 * math.sin(i / 2.2), i * 4.0, 0.25 + 0.2 * math.sin(i / 7))
    for i in range(200)
]
STROKES: dict[str, Samples] = {
    "slow": _wave(60, step=0.2),
    "fast": _wave(60, step=9.0),
    "zigzag": ZIGZAG,
    "scribble": SCRIBBLE,
    **{f"{n} samples": _wave(n, step=2.5) for n in range(1, 7)},
    "equal timestamps": [(x, y, i // 3 * 12.0, p) for i, (x, y, _, p) in enumerate(_wave(40))],
    "no time": _wave(40, step=4.0, ms=0.0),
    "time runs back": _wave(40, step=4.0, ms=-4.0),
    "negative pressure": [
        (10.0 + i * 10, 20.0, i * 8.0, p) for i, p in enumerate((0.4, 0.3, -1.0, 0.3, 0.3))
    ],
    "at rest": [(10.0, 10.0, i * 4.0, 0.1 + 0.05 * i) for i in range(6)],
    "needle at the lift": [*_wave(30)[:-1], (72.0, 60.0, 116.0, 0.004)],
}


def _stroke(samples: Samples, **style: Any) -> Stroke:
    points = [InkPoint(*s) for s in samples]
    return Stroke(stroke_id="s", points=points, style=StrokeStyle(**{"width": 2.5, **style}))


def _page(stroke: Stroke) -> Page:
    page = Page(page_id="p0", width=300, height=200)
    page.add(stroke)
    return page


def _svg(stroke: Stroke) -> list[str]:
    """The lines of the page's SVG that draw the stroke."""
    return [ln for ln in page_to_svg(_page(stroke)).splitlines() if 'data-stroke-id="s"' in ln]


# ---------------------------------------------------------------- the circles


def test_the_board_draws_the_same_circles() -> None:
    if NODE is None:
        pytest.skip("node is not installed")
    cases = [{"points": s, "width": w} for s in STROKES.values() for w in (0.5, 2.5, 12)]
    done = subprocess.run(
        [NODE, str(SCRIPT), str(STATIC)],
        input=json.dumps(cases),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    names = [f"{name}, width {w}" for name in STROKES for w in (0.5, 2.5, 12)]
    for name, case, board in zip(names, cases, json.loads(done.stdout), strict=True):
        ours = [v for c in ribbon_circles(case["points"], case["width"]) for v in c]
        assert board == pytest.approx(ours, abs=1e-3), name


def test_a_fast_zigzag_keeps_its_corners() -> None:
    circles = ribbon_circles(ZIGZAG, 2.5)
    for x, y, _, _ in ZIGZAG:
        assert min(math.hypot(c.x - x, c.y - y) for c in circles) <= 0.51


def _end_share(last_step: float, ms: float = 4.0) -> float:
    x, samples = 0.0, Samples()
    for i in range(60):
        samples.append((x, 0.0, i * ms, 0.03 if i == 59 else 0.3))
        x += 1.5 if i < 50 else last_step
    circles = ribbon_circles(samples, 2.5)
    return circles[-1].r / circles[len(circles) // 2].r


def test_a_flick_ends_finer_than_a_careful_stop_and_no_timing_is_no_flick() -> None:
    assert _end_share(0.3) > 0.7
    assert _end_share(3.0) < 0.4
    assert _end_share(3.0, ms=0.0) > 0.7


# ---------------------------------------------------------------- which strokes


@pytest.mark.parametrize(
    ("samples", "style", "ribbon"),
    [
        (_wave(30), {}, True),
        ([(0.0, 0.0, 0.0, 0.5), (9.0, 0.0, 9.0, 0.5000001)], {}, True),
        ([(x, y, t, 0.3) for x, y, t, _ in _wave(30)], {}, False),
        (_wave(30), {"tip": "square"}, False),
        (_wave(30), {"tip": "chisel"}, False),
        (_wave(30), {"kind": "fountain"}, False),
        (_wave(30), {"kind": "chalk"}, False),
        (_wave(30), {"dash": "dashed"}, False),
    ],
)
def test_only_a_real_round_pen_draws_a_ribbon(
    samples: Samples, style: dict[str, Any], ribbon: bool
) -> None:
    stroke = _stroke(samples, **style)
    before = list(stroke.points)
    assert any(s.circles for s in stroke_shapes(stroke)) is ribbon
    lines = _svg(stroke)
    if ribbon:
        assert len(lines) == 1
        assert 'data-kind="pen" data-tip="round"' in lines[0]
        assert 'stroke="none"' in lines[0]
    assert stroke.points == before


def test_constant_pressure_exports_as_it_always_did() -> None:
    line = _stroke([(10.0, 10.0, 0.0, 0.5), (60.0, 40.0, 9.0, 0.5)], color="#112233", width=4.0)
    assert _svg(line) == [
        '<path data-stroke-id="s" data-kind="pen" data-tip="round" d="M10.00,10.00 L60.00,40.00" '
        'fill="none" stroke="#112233" stroke-width="4.000" stroke-opacity="1" '
        'stroke-linecap="round" stroke-linejoin="round"/>'
    ]


@pytest.mark.parametrize("extra", [{"dash": "dashed"}, {"head_end": "arrow"}, {"closed": True}])
def test_a_decorated_pen_stroke_is_as_wide_as_its_ribbon(extra: dict[str, Any]) -> None:
    samples = _wave(30)
    mean = sum(s[3] for s in samples) / len(samples)
    (shape,) = stroke_shapes(_stroke(samples, **extra))
    assert shape.width == pytest.approx(2 * ribbon_radius(2.5, mean))
    flat = [(x, y, t, 0.3) for x, y, t, _ in samples]
    (shape,) = stroke_shapes(_stroke(flat, **extra))
    assert shape.width == pytest.approx(width_at_pressure(2.5, 0.3, "pen", "round"))


# ---------------------------------------------------------------- dots


@pytest.mark.parametrize("count", [1, 4])
@pytest.mark.parametrize("kind", ["pen", "fountain", "chalk"])
@pytest.mark.parametrize("tip", ["round", "square", "chisel"])
@pytest.mark.parametrize("extra", [{}, {"head_end": "arrow", "closed": True}])
def test_a_tap_is_a_dot_in_every_export(
    count: int, kind: str, tip: str, extra: dict[str, Any]
) -> None:
    samples = [(50.0, 50.0, i * 4.0, 0.5) for i in range(count)]
    stroke = _stroke(samples, width=8, kind=kind, tip=tip, **extra)
    (line,) = _svg(stroke)
    radius = re.search(r'^<circle .*cx="50.00" cy="50.00" r="([\d.]+)"', line)
    assert radius and float(radius[1]) == pytest.approx(stroke_draw_width(stroke) / 2, abs=1e-3)
    box = bbox(stroke)
    assert box is not None and box.width >= 2 * float(radius[1]) - 1e-3
    assert _dark(page_to_png(_page(stroke)), 50, 50)
    assert _filled_nonzero(page_to_pdf(_page(stroke)))


def test_a_tap_with_changing_pressure_is_as_wide_as_the_hardest_press() -> None:
    taps = [(50.0, 50.0, i * 4.0, p) for i, p in enumerate((0.1, 0.6, 0.2))]
    (dot,) = stroke_shapes(_stroke(taps, kind="fountain"))
    assert 2 * dot.circles[0].r == pytest.approx(width_at_pressure(2.5, 0.6, "fountain", "round"))
    (dot,) = stroke_shapes(_stroke(taps))
    assert dot.circles == (max(ribbon_circles(taps, 2.5), key=lambda c: c.r),)


def test_a_tap_stays_a_dot_after_a_reload() -> None:
    doc = Document()
    doc.apply_dict({"op": "begin_stroke", "stroke_id": "s", "style": {"width": 4}})
    doc.apply_dict({"op": "append_points", "stroke_id": "s", "points": [[50, 50, 0, 0.5]]})
    doc.apply_dict({"op": "end_stroke", "stroke_id": "s"})
    again = Document.from_dict(json.loads(json.dumps(doc.to_dict())))
    assert "<circle data-stroke-id" in page_to_svg(again.page())


# ---------------------------------------------------------------- boxes and files


@pytest.mark.parametrize("name", STROKES)
@pytest.mark.parametrize("width", [0.5, 2.5, 12])
def test_the_box_holds_a_ribbon_at_its_widest(name: str, width: float) -> None:
    pressed = [(x, y, t, 1.0 if i else 0.9) for i, (x, y, t, _) in enumerate(STROKES[name])]
    stroke = _stroke(pressed, width=width)
    box = bbox(stroke)
    assert box is not None
    if len(pressed) > 1:
        assert stroke_draw_width(stroke) == pytest.approx(max(width * 1.15, 0.8))
    for shape in stroke_shapes(stroke):
        for x, y, r in shape.circles:
            assert box.min_x <= x - r + 1e-6 and x + r <= box.max_x + 1e-6
            assert box.min_y <= y - r + 1e-6 and y + r <= box.max_y + 1e-6


@pytest.mark.parametrize("name", ["scribble", "zigzag", "slow", "needle at the lift"])
def test_a_ribbon_has_no_holes_where_it_crosses_itself(name: str) -> None:
    stroke = _stroke(STROKES[name], width=9)
    image = _image(page_to_png(_page(stroke), scale=8))
    for x, y, r in ribbon_circles(STROKES[name], 9):
        for dx, dy in ((0, 0), (0.7, 0), (-0.7, 0), (0, 0.7), (0, -0.7)):
            assert image.getpixel((int((x + dx * r) * 8), int((y + dy * r) * 8))) < 128
    assert _filled_nonzero(page_to_pdf(_page(stroke)))


def test_the_path_keeps_its_precision_far_from_the_origin() -> None:
    far = [(x + 123456.0, y, t, p) for x, y, t, p in _wave(30)]
    start = re.match(r"M([\d.]+) ", ribbon_path(ribbon_circles(far, 2.5)))
    assert start and float(start[1]) == pytest.approx(far[0][0], abs=2)
    assert re.search(r"\.\d\d$", start[1])


def _image(png: bytes) -> Any:
    from PIL import Image

    return Image.open(io.BytesIO(png)).convert("L")


def _dark(png: bytes, x: int, y: int) -> bool:
    return _image(png).getpixel((x, y)) < 200


def _filled_nonzero(pdf: bytes) -> bool:
    """Whether the page's drawing fills with the nonzero rule (``f``), never even-odd (``f*``)."""
    import base64
    import zlib

    code = b""
    for raw in re.findall(rb"stream\r?\n(.*?)endstream", pdf, re.S):
        try:
            code += zlib.decompress(base64.a85decode(raw.strip().removesuffix(b"~>")))
        except (ValueError, zlib.error):
            code += raw
    return bool(re.search(rb"\sf\s", code)) and b" c" in code
