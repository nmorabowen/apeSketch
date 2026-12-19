"""Write ``connector_label_cases.json``: connector labels with inline math, laid out by Python.

Run from the repo root after changing the label layout (``kinds/connector.py``
``label_layout`` / ``label_box`` / ``label_lines``)::

    PYTHONPATH=src python tests/fixtures/make_connector_label_cases.py

Each case is a label (blocks, size, colour, wrap width), the route points it
sits on, the math renders its inline math gets (``math``: invented, plausible
numbers, handed to textlayout here and filed in textwrap.js's math table by
``connector_label_check.mjs``, so neither side needs typst), the width of every
text part Python measured (``widths``: the checker's stand-in canvas answers
``measureText`` from them, so the comparison is of the label layout, not of
font measuring, which ``wrap_cases.json`` holds), and what Python draws
(``expected``: the label box, each line's top, rise and parts, list markers).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from apeSketch import textlayout
from apeSketch.kinds.connector import (
    ConnectorEnd,
    ConnectorObject,
    label_box,
    label_layout,
    label_lines,
)
from apeSketch.types import parse_blocks

OUT = Path(__file__).with_name("connector_label_cases.json")


def P(*runs: dict[str, Any], kind: str = "p", indent: int = 0) -> dict[str, Any]:
    return {"kind": kind, "indent": indent, "runs": list(runs)}


def T(text: str, **style: Any) -> dict[str, Any]:
    return {"text": text, **style}


def M(text: str, **style: Any) -> dict[str, Any]:
    return {"text": text, "math": True, **style}


def R(source: str, font_size: float, color: str, w: float, h: float, base: float) -> dict[str, Any]:
    return {
        "source": source,
        "font_size": font_size,
        "color": color,
        "width": w,
        "height": h,
        "baseline": base,
    }


INK = "#111111"
CASES: list[dict[str, Any]] = [
    {
        "name": "math mid label",
        "label": {"blocks": [P(T("Corte "), M("V_u <= phi V_n"), T(" en el apoyo"))]},
        "points": [[0, 0], [300, 0]],
        "math": [R("V_u <= phi V_n", 16, INK, 78.4, 15.2, 11.1)],
    },
    {
        "name": "tall math raises its line and wraps",
        "label": {
            "blocks": [P(T("Carga distribuida "), M("w = frac(P, L)"), T(" sobre toda la viga"))],
            "width": 140,
        },
        "points": [[40, 20], [40, 220], [260, 220]],
        "math": [R("w = frac(P, L)", 16, INK, 46.0, 19.5, 14.0)],
    },
    {
        "name": "math without a render is its source",
        "label": {"blocks": [P(T("sin render "), M("x_(i+1) = x_i - f(x_i)"))], "width": 150},
        "points": [[0, 0], [120, 90]],
        "math": [],
    },
    {
        "name": "list with styled math",
        "label": {
            "blocks": [
                P(T("Verificar:")),
                P(T("flexion "), M("M_u <= phi M_n", font_size=20, color="#1a4f8a"), kind="ul"),
                P(T("cortante "), M("V_u <= phi V_n"), kind="ol", indent=1),
            ],
            "size": 14,
            "color": "#333333",
            "width": 180,
        },
        "points": [[0, 0], [0, 160]],
        "math": [
            R("M_u <= phi M_n", 20, "#1a4f8a", 100.1, 18.7, 13.66),
            R("V_u <= phi V_n", 14, "#333333", 68.6, 13.3, 9.71),
        ],
    },
    {
        "name": "math wider than the wrap width keeps whole",
        "label": {"blocks": [P(T("K "), M("K = mat(k, -k; -k, k)"), T(" ok"))], "width": 60},
        "points": [[10, 10], [210, 60]],
        "math": [R("K = mat(k, -k; -k, k)", 16, INK, 94.1, 28.7, 18.3)],
    },
    {
        "name": "bold label size 22 with two math runs",
        "label": {
            "blocks": [P(T("Se cumple ", bold=True), M("phi M_n"), T(" y "), M("phi V_n"))],
            "size": 22,
            "width": 220,
        },
        "points": [[-50, 30], [150, 30]],
        "math": [R("phi M_n", 22, INK, 44.2, 17.6, 15.9), R("phi V_n", 22, INK, 42.8, 17.6, 15.9)],
    },
]


def _connector(case: dict[str, Any]) -> ConnectorObject:
    label = case["label"]
    return ConnectorObject(
        connector_id="c",
        start=ConnectorEnd.free(*case["points"][0]),
        end=ConnectorEnd.free(*case["points"][-1]),
        label_blocks=list(parse_blocks(label["blocks"])),
        label_size=float(label.get("size", 16)),
        label_color=label.get("color", INK),
        label_width=float(label.get("width", 200)),
    )


def _case(index: int, case: dict[str, Any]) -> dict[str, Any]:
    renders = {
        (m["source"], float(m["font_size"]), m["color"]): (m["width"], m["height"], m["baseline"])
        for m in case["math"]
    }
    real = textlayout._math_metrics  # pyright: ignore[reportPrivateUsage]
    textlayout._math_metrics = lambda source, font_size, color: renders.get(  # pyright: ignore[reportPrivateUsage]
        (source, float(font_size), color)
    )
    try:
        conn = _connector(case)
        points = tuple((float(x), float(y)) for x, y in case["points"])
        layout = label_layout(conn)
        box = label_box(points, layout)
        lines = label_lines(conn, points)
    finally:
        textlayout._math_metrics = real  # pyright: ignore[reportPrivateUsage]
    assert box is not None
    widths: dict[tuple[str, float, bool, bool], float] = {}
    for line in layout.lines:
        for run in line.runs:
            if not run.math:
                widths[(run.text, run.font_size, run.bold, run.italic)] = run.width
    label = case["label"]
    return {
        "id": f"l{index:02d}",
        "name": case["name"],
        "connector": {
            "label_blocks": label["blocks"],
            "label_size": float(label.get("size", 16)),
            "label_color": label.get("color", INK),
            "label_width": float(label.get("width", 200)),
        },
        "points": case["points"],
        "math": case["math"],
        "widths": [
            {"text": t, "font_size": fs, "bold": b, "italic": i, "width": w}
            for (t, fs, b, i), w in widths.items()
        ],
        "expected": {
            "box": [box.min_x, box.min_y, box.max_x, box.max_y],
            "lines": [
                {
                    "top": line.top,
                    "rise": line.rise,
                    "runs": [
                        {"text": r.text, "x": r.x, "width": r.width, "math": r.math}
                        for r in line.runs
                    ],
                    "marker": None
                    if line.marker is None
                    else {"text": line.marker.text, "x": line.marker.x},
                }
                for line in lines
            ],
        },
    }


def build() -> dict[str, Any]:
    return {
        "about": "Connector labels with inline math as Python lays them out "
        "(tests/fixtures/make_connector_label_cases.py); "
        "tests/fixtures/connector_label_check.mjs checks the board against them.",
        "cases": [_case(i + 1, case) for i, case in enumerate(CASES)],
    }


def main() -> None:
    OUT.write_text(json.dumps(build(), indent=1) + "\n", encoding="utf-8")
    print(f"wrote {OUT} ({len(CASES)} cases)")


if __name__ == "__main__":
    main()
