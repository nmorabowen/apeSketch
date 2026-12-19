"""Write ``connector_cases.json``: connector routes from ``apeSketch.routing`` (spec item 8).

The board routes connectors with ``static/kinds/routing.js``; this fixture holds
the two together (``tests/test_connectors.py`` checks Python against it and runs
``connector_check.mjs`` for the board). Regenerate after a deliberate change to
the routing rules, on both sides at once:

    PYTHONPATH=src python tests/fixtures/make_connector_cases.py
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Any

from apeSketch.kinds._base import BBox
from apeSketch.routing import ROUTES, SIDES, EndGeom, length, midpoint, route

OUT = Path(__file__).with_name("connector_cases.json")


def _end_json(end: EndGeom) -> dict[str, Any]:
    if end.box is not None:
        b = end.box
        return {
            "box": [b.min_x, b.min_y, b.max_x, b.max_y],
            "side": end.side,
            "anchor": end.anchor,
        }
    if end.point is not None:
        return {"point": list(end.point)}
    return {}


def _box(rng: random.Random) -> BBox:
    x = rng.randint(-300, 600) + rng.choice([0.0, 0.5, 0.25])
    y = rng.randint(-300, 600) + rng.choice([0.0, 0.5])
    w = rng.choice([1.0, 40.0, 80.0, 120.5, 200.0, 333.25])
    h = rng.choice([1.0, 30.0, 60.0, 90.75, 150.0])
    return BBox(x, y, x + w, y + h)


def _cases() -> list[tuple[EndGeom, EndGeom]]:
    rng = random.Random(20261218)
    a = BBox(0.0, 0.0, 100.0, 60.0)
    pairs: list[tuple[EndGeom, EndGeom]] = []
    # Every side against every side, the second box in each direction.
    for other in (
        BBox(300.0, 200.0, 400.0, 260.0),
        BBox(-250.0, 10.0, -150.0, 50.0),
        BBox(20.0, -300.0, 90.0, -200.0),
        BBox(30.0, 20.0, 70.0, 40.0),  # inside the first
        BBox(100.0, 0.0, 200.0, 60.0),  # touching
        BBox(150.0, 30.0, 250.0, 90.0),  # a tie on the diagonal from the centre
    ):
        for sa in SIDES:
            for sb in SIDES:
                pairs.append((EndGeom(box=a, side=sa, anchor=0.5), EndGeom(box=other, side=sb)))
    # Free ends in every direction, against each side, and two free ends.
    for point in ((400.0, 30.0), (-200.0, 30.0), (50.0, 400.0), (50.0, -400.0), (50.0, 30.0),
                  (250.0, 190.0), (100.0, 60.0)):  # fmt: skip
        for side in SIDES:
            pairs.append((EndGeom(box=a, side=side, anchor=0.3), EndGeom(point=point)))
            pairs.append((EndGeom(point=point), EndGeom(box=a, side=side, anchor=0.8)))
    pairs.append((EndGeom(point=(1.0, 2.0)), EndGeom(point=(301.5, -40.25))))
    pairs.append((EndGeom(point=(5.0, 5.0)), EndGeom(point=(5.0, 5.0))))
    # Ends bound to an object that is gone.
    pairs.append((EndGeom(), EndGeom(point=(10.0, 20.0))))
    pairs.append((EndGeom(box=a, side="auto"), EndGeom()))
    pairs.append((EndGeom(box=a, side="center"), EndGeom()))
    pairs.append((EndGeom(), EndGeom()))
    # Anchors at the corners and between.
    for anchor in (0.0, 0.25, 1.0, 0.1):
        for side in ("top", "right", "bottom", "left", "auto"):
            pairs.append(
                (EndGeom(box=a, side=side, anchor=anchor), EndGeom(box=_box(rng), side="auto"))
            )
    # Random boxes and sides.
    for _ in range(100):
        pairs.append(
            (
                EndGeom(box=_box(rng), side=rng.choice(SIDES), anchor=rng.choice([0.5, 0.2, 0.75])),
                EndGeom(box=_box(rng), side=rng.choice(SIDES), anchor=rng.choice([0.5, 0.4, 1.0])),
            )
        )
    return pairs


def build() -> dict[str, Any]:
    cases: list[dict[str, Any]] = []
    for start, end in _cases():
        for kind in ROUTES:
            result = route(start, end, kind)
            cases.append(
                {
                    "start": _end_json(start),
                    "end": _end_json(end),
                    "route": kind,
                    "points": [list(p) for p in result.points],
                    "start_side": result.start_side,
                    "end_side": result.end_side,
                    "length": length(result.points),
                    "midpoint": list(midpoint(result.points)),
                }
            )
    return {"cases": cases}


def end_geom(raw: dict[str, Any]) -> EndGeom:
    """An ``EndGeom`` from its fixture form (used by the tests too)."""
    if "box" in raw:
        return EndGeom(box=BBox(*raw["box"]), side=raw["side"], anchor=raw["anchor"])
    if "point" in raw:
        return EndGeom(point=(raw["point"][0], raw["point"][1]))
    return EndGeom()


if __name__ == "__main__":
    rows = ",\n".join(json.dumps(case, separators=(",", ":")) for case in build()["cases"])
    OUT.write_text('{"cases": [\n' + rows + "\n]}\n", encoding="utf-8")
    print(f"wrote {OUT}")
