"""Write ``dimension_cases.json``: length text, dimension geometry and scale bars from
``apeSketch.measure`` (spec item 18).

The board measures with ``static/kinds/measure.js``; this fixture holds the two
together (``tests/test_dimensions.py`` checks Python against it and runs
``dimension_check.mjs`` for the board). Text must match exactly, numbers to
1e-9. Regenerate after a deliberate change to the rules, on both sides at once:

    PYTHONPATH=src python tests/fixtures/make_dimension_cases.py
"""

from __future__ import annotations

import json
import math
import random
from pathlib import Path
from typing import Any

from apeSketch import measure
from apeSketch.kinds._base import BBox

OUT = Path(__file__).with_name("dimension_cases.json")

LENGTHS = [
    0.0,
    0.004,
    0.005,
    0.0049999,
    0.0125,
    0.1,
    0.125,
    0.3048,
    0.5,
    0.995,
    0.9995,
    1.0,
    1.005,
    1.015,
    2.675,
    6.0,
    7.25,
    12.345678,
    99.995,
    100.0,
    1234.5678,
    0.0254,
    0.0127,
    6.096,
    1e-6,
    123456.789,
]


EXTREME_LENGTHS: list[float] = [
    0.0,
    -1.0,
    4503599627370495.0,  # 2**52 - 1 m: the last length shown in digits at 0 decimals
    4503599627370496.0,  # 2**52 m: the first shown as the overflow mark
    4503599627370.4951,  # mm at 0 decimals: just under 2**52 mm
    9007199254740993.0,  # past 2**53
    1152921504606846.976,  # 2**60 / 1000
    123456789012345678.0,
    3e19,
    5e20,
    1e21,
    1e300,
    math.inf,
    -math.inf,
    math.nan,
]
"""Lengths no float shows digit for digit, and the non-numbers (finding: Python and the
board once wrote these differently)."""

EXTREME_SCALES: list[float] = [0.0, -1.0, 1e-300, 1e-11, 1e15, 1e300, math.inf, math.nan]
"""Scale bar inputs that are no scale, or far past the range a scale stores."""


def wire(value: float) -> float | str:
    """``value`` as JSON can hold it: ``"inf"``, ``"-inf"``, ``"nan"`` for the non-finite."""
    if math.isnan(value):
        return "nan"
    if math.isinf(value):
        return "inf" if value > 0 else "-inf"
    return value


def _point(rng: random.Random) -> tuple[float, float]:
    return (
        rng.randint(-2000, 2000) + rng.choice([0.0, 0.5, 0.25, 0.125]),
        rng.randint(-2000, 2000) + rng.choice([0.0, 0.5, 0.75]),
    )


def build() -> dict[str, Any]:
    rng = random.Random(18)
    formats: list[dict[str, Any]] = []
    for metres in LENGTHS:
        for units in measure.UNITS:
            for precision in range(measure.PRECISION_MAX + 1):
                formats.append(
                    {
                        "metres": metres,
                        "units": units,
                        "precision": precision,
                        "text": measure.format_length(metres, units, precision),
                    }
                )
    pxs = [
        {"px": px, "precision": p, "text": measure.format_px(px, p)}
        for px in (0.0, 0.5, 1.5, 2.5, 99.4999, 412.0, 1000.25)
        for p in (0, 1, 2)
    ]
    shown = [
        {"override": o, "measured": m, "text": measure.shown_text(o, m)}
        for o, m in (
            ("", "6.00 m"),
            ("<> typ.", "6.00 m"),
            ("L = <>", "19'-8\""),
            ("<> / <>", "3 mm"),
            ("see note", "6.00 m"),
        )
    ]
    lengths: list[dict[str, Any]] = []
    geoms: list[dict[str, Any]] = []
    for i in range(300):
        p1 = _point(rng)
        p2 = p1 if i % 37 == 0 else _point(rng)
        if i % 11 == 0:
            p2 = (p1[0], p2[1])
        if i % 13 == 0:
            p2 = (p2[0], p1[1])
        factors = None
        if i % 5:
            sx = rng.choice([0.5, 10.0, 33.333, 50.0, 96.0, 1.0 / 0.3048, 1234.5])
            sy = sx if i % 3 else sx * rng.choice([0.5, 1.25, 2.0])
            factors = (sx, sy)
        units = measure.UNITS[i % len(measure.UNITS)]
        precision = i % (measure.PRECISION_MAX + 1)
        metres, text = measure.measured_text(p1, p2, factors, units, precision)
        lengths.append(
            {
                "p1": list(p1),
                "p2": list(p2),
                "factors": None if factors is None else list(factors),
                "units": units,
                "precision": precision,
                "metres": metres,
                "text": text,
            }
        )
        offset = rng.choice([0.0, 2.0, -4.0, 4.5, 20.0, -35.25, 60.0])
        width = rng.choice([1.0, 1.25, 2.0])
        style = measure.STYLES[i % len(measure.STYLES)]
        g = measure.dimension_geometry(p1, p2, offset)
        geoms.append(
            {
                "p1": list(p1),
                "p2": list(p2),
                "offset": offset,
                "a": list(g.a),
                "b": list(g.b),
                "ext": [[list(p), list(q)] for p, q in g.ext],
                "u": [g.ux, g.uy],
                "n": [g.nx, g.ny],
                "mid": list(g.mid),
                "angle": g.angle,
                "corners": [list(c) for c in measure.text_corners(g, 48.5, 14.0)],
                "style": style,
                "width": width,
                "marks": _marks(style, width, g),
            }
        )
    bars = [
        {
            "px_per_m": ppm,
            "units": units,
            **_bar(measure.nice_bar(ppm, units)),
        }
        for ppm in (0.01, 0.37, 1.0, 3.0, 10.0, 33.3333, 50.0, 96.0, 100.0, 250.0, 1000.0, 1e6)
        for units in measure.UNITS
    ]
    extremes = [
        {
            "metres": wire(metres),
            "units": units,
            "precision": precision,
            "text": measure.format_length(metres, units, precision),
        }
        for metres in EXTREME_LENGTHS
        for units in measure.UNITS
        for precision in range(measure.PRECISION_MAX + 1)
    ]
    extremes_px = [
        {"px": wire(px), "precision": p, "text": measure.format_px(px, p)}
        for px in EXTREME_LENGTHS
        for p in (0, 2)
    ]
    extreme_bars = [
        {"px_per_m": wire(ppm), "units": units, **_bar(measure.nice_bar(ppm, units))}
        for ppm in EXTREME_SCALES
        for units in measure.UNITS
    ]
    extreme_lengths = []
    for factors in ((1e-11, 1e-11), (1e15, 1e15), (1e-11, 1e15), (1e-9, 3e-9)):
        spans = (((0.0, 0.0), (2e7, 2e7)), ((-1e7, 5.0), (1e7, -5.0)), ((1.0, 1.0), (1.5, 1.0)))
        for p1, p2 in spans:
            for units in measure.UNITS:
                metres, text = measure.measured_text(p1, p2, factors, units, 2)
                extreme_lengths.append({
                    "p1": list(p1), "p2": list(p2), "factors": list(factors), "units": units,
                    "precision": 2, "metres": wire(metres) if metres is not None else None,
                    "text": text,
                })  # fmt: skip
    box = BBox(-120.5, 40.0, 380.25, 290.0)
    points = [
        {"box": [box.min_x, box.min_y, box.max_x, box.max_y], "u": u, "v": v,
         "point": list(measure.box_point(box, u, v))}
        for u in (0.0, 0.1, 0.5, 0.333, 1.0)
        for v in (0.0, 0.25, 0.5, 1.0)
    ]  # fmt: skip
    return {
        "formats": formats,
        "px": pxs,
        "shown": shown,
        "lengths": lengths,
        "geometry": geoms,
        "bars": bars,
        "box_points": points,
        "extremes": extremes,
        "extremes_px": extremes_px,
        "extreme_bars": extreme_bars,
        "extreme_lengths": extreme_lengths,
    }


def _bar(bar: measure.Bar) -> dict[str, Any]:
    return {"length_px": wire(bar.length_px), "value": wire(bar.value), "label": bar.label}


def _marks(style: str, width: float, g: measure.DimGeom) -> list[dict[str, Any]]:
    """The end marks as ``kinds/dimension.py`` draws them (``measure.js`` ``endMarks``)."""
    from apeSketch.kinds.dimension import (  # pyright: ignore[reportPrivateUsage]
        DimEnd,
        DimensionObject,
        _ends,
    )

    dim = DimensionObject(
        dimension_id="d", start=DimEnd.free(0, 0), end=DimEnd.free(1, 0), style=style, width=width
    )
    return [
        {"shape": shape, "points": [list(p) for p in pts], "r": r}
        for shape, pts, r in _ends(dim, g)
    ]


if __name__ == "__main__":
    data = build()
    parts = []
    for key, rows in data.items():
        body = ",\n".join(
            json.dumps(row, separators=(",", ":"), allow_nan=False) for row in rows
        )
        parts.append(f'"{key}": [\n{body}\n]')
    OUT.write_text("{\n" + ",\n".join(parts) + "\n}\n", encoding="utf-8")
    print(f"wrote {OUT}")
