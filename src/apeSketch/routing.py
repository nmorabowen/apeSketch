"""Connector routing: where a connector's ends sit and the path between them (spec item 8).

Pure geometry over boxes and points, no page and no fonts. ``kinds/connector.py``
looks up the boxes of the objects a connector is bound to and calls
:func:`route`; the board does the same in ``static/kinds/routing.js``, which is
this module written again. ``tests/fixtures/connector_cases.json`` (generated
from here) holds the two together (``tests/test_connectors.py`` runs both).
Keep the arithmetic in the same order on both sides: the fixture compares to
1e-9, and the side choices are exact comparisons of products.

An end is **free** (a point) or **bound** to a box with a ``side`` and an
``anchor``:

``top`` / ``bottom``
    on that edge, ``anchor`` (0..1) of the way from its left end;
``left`` / ``right``
    on that edge, ``anchor`` of the way from its top end;
``auto``
    the side facing the other end (the side the ray from the box centre to the
    other end leaves through), at ``anchor`` along it;
``center``
    a straight route aims at the box centre and stops where it leaves the box
    (the centre itself when the other end is inside the box); an elbow route
    takes ``auto``'s side at its middle.

The other end that ``auto`` faces, and that ``center`` aims at, is the other
end's *reference*: its point when free or on an explicit side, else its box
centre. A ``center`` end then aims at the other end's placed point when that
end is not a straight ``center`` too (two of them aim at each other's centres).

An end bound to an object that is gone or has no box (``EndGeom()`` with neither
``point`` nor ``box``) sits on the other end, or at ``(0, 0)`` when both are.

Routes: ``straight`` is the two end points. ``elbow`` is axis-aligned with one or
two bends. Each end leaves outward from its side (``right`` towards +x, ``top``
towards -y, ...); a free end leaves along the dominant axis towards the other
end. Two horizontal ends that leave in opposite directions turn at the middle
x; two that leave the same way go out to ``ELBOW_GAP`` past the farther one and
come back; two vertical ends likewise in y. A horizontal and a vertical end meet
at one corner. No obstacle avoidance: ends that face away from each other cut
back across (honouring them would take three or four bends). Repeated points
and straight-through corners are dropped; a route always has two points or more.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from apeSketch.kinds._base import BBox

SIDES: tuple[str, ...] = ("top", "right", "bottom", "left", "center", "auto")
"""Where a bound end sits on its object's box."""

EDGES: tuple[str, ...] = ("top", "right", "bottom", "left")
"""The sides that are an edge of the box."""

ROUTES: tuple[str, ...] = ("straight", "elbow")

ELBOW_GAP = 24.0
"""How far past the farther end an elbow goes out when both ends leave the same way."""

Point = tuple[float, float]


@dataclass(frozen=True, slots=True)
class EndGeom:
    """One end, ready to route: free at ``point``, or on ``box`` at ``side`` / ``anchor``.

    With neither, the end is unresolved (bound to an object that is gone).
    """

    point: Point | None = None
    box: BBox | None = None
    side: str = "auto"
    anchor: float = 0.5


@dataclass(frozen=True, slots=True)
class Routed:
    """A routed connector: its points, start first, and the edge each end sits on.

    ``start_side`` / ``end_side`` is the edge (``top``..``left``) a bound end was
    placed on (``auto`` resolved), or ``None`` for a free end and a straight
    ``center`` end.
    """

    points: tuple[Point, ...]
    start_side: str | None = None
    end_side: str | None = None


def box_center(box: BBox) -> Point:
    return ((box.min_x + box.max_x) / 2, (box.min_y + box.max_y) / 2)


def side_point(box: BBox, side: str, anchor: float) -> Point:
    """The point ``anchor`` of the way along ``side`` of ``box`` (the centre for others)."""
    if side == "top":
        return (box.min_x + anchor * (box.max_x - box.min_x), box.min_y)
    if side == "bottom":
        return (box.min_x + anchor * (box.max_x - box.min_x), box.max_y)
    if side == "left":
        return (box.min_x, box.min_y + anchor * (box.max_y - box.min_y))
    if side == "right":
        return (box.max_x, box.min_y + anchor * (box.max_y - box.min_y))
    return box_center(box)


def facing_side(box: BBox, toward: Point) -> str:
    """The edge the ray from the box centre to ``toward`` leaves through (``right`` on a tie)."""
    cx, cy = box_center(box)
    dx = toward[0] - cx
    dy = toward[1] - cy
    w = box.max_x - box.min_x
    h = box.max_y - box.min_y
    if abs(dx) * h >= abs(dy) * w:
        return "right" if dx >= 0 else "left"
    return "bottom" if dy >= 0 else "top"


def clip_point(box: BBox, toward: Point) -> Point:
    """Where the ray from the box centre to ``toward`` leaves the box; the centre when inside."""
    cx, cy = box_center(box)
    dx = toward[0] - cx
    dy = toward[1] - cy
    t = math.inf
    if dx != 0:
        t = ((box.max_x - box.min_x) / 2) / abs(dx)
    if dy != 0:
        t = min(t, ((box.max_y - box.min_y) / 2) / abs(dy))
    if t >= 1:
        return (cx, cy)
    return (cx + dx * t, cy + dy * t)


def _reference(end: EndGeom) -> Point | None:
    if end.box is None:
        return end.point
    if end.side in EDGES:
        return side_point(end.box, end.side, end.anchor)
    return box_center(end.box)


def _place(end: EndGeom, other: Point | None, route: str) -> tuple[Point | None, str | None]:
    """The end's point and edge, or ``(None, None)`` for a straight ``center`` (clipped later)."""
    if end.box is None:
        return end.point, None
    if end.side in EDGES:
        return side_point(end.box, end.side, end.anchor), end.side
    if end.side == "auto" or route == "elbow":
        side = facing_side(end.box, other if other is not None else box_center(end.box))
        anchor = end.anchor if end.side == "auto" else 0.5
        return side_point(end.box, side, anchor), side
    return None, None


def _outward(side: str | None, here: Point, there: Point) -> str:
    """The way an end leaves: its edge, or for a free end the dominant way towards ``there``."""
    if side in EDGES:
        assert side is not None
        return side
    dx = there[0] - here[0]
    dy = there[1] - here[1]
    if abs(dx) >= abs(dy):
        return "right" if dx >= 0 else "left"
    return "bottom" if dy >= 0 else "top"


def simplify(points: Sequence[Point]) -> tuple[Point, ...]:
    """``points`` without repeats and straight-through corners; two points at least."""
    out: list[Point] = []
    for p in points:
        if out and p == out[-1]:
            continue
        if len(out) >= 2:
            a, b = out[-2], out[-1]
            if (a[0] == b[0] == p[0]) or (a[1] == b[1] == p[1]):
                out[-1] = p
                continue
        out.append(p)
    if len(out) == 1:
        out.append(out[0])
    return tuple(out)


def elbow(a: Point, out_a: str, b: Point, out_b: str) -> tuple[Point, ...]:
    """Axis-aligned path from ``a`` to ``b``, each leaving the way its edge faces (``out_*``)."""
    h_a = out_a in ("left", "right")
    h_b = out_b in ("left", "right")
    if h_a and h_b:
        if out_a != out_b:
            x = (a[0] + b[0]) / 2
        elif out_a == "right":
            x = max(a[0], b[0]) + ELBOW_GAP
        else:
            x = min(a[0], b[0]) - ELBOW_GAP
        return simplify([a, (x, a[1]), (x, b[1]), b])
    if not h_a and not h_b:
        if out_a != out_b:
            y = (a[1] + b[1]) / 2
        elif out_a == "bottom":
            y = max(a[1], b[1]) + ELBOW_GAP
        else:
            y = min(a[1], b[1]) - ELBOW_GAP
        return simplify([a, (a[0], y), (b[0], y), b])
    if h_a:
        return simplify([a, (b[0], a[1]), b])
    return simplify([a, (a[0], b[1]), b])


def route(start: EndGeom, end: EndGeom, kind: str = "straight") -> Routed:
    """Place both ends (see the module doc) and route between them."""
    ref_a = _reference(start)
    ref_b = _reference(end)
    pa, sa = _place(start, ref_b, kind)
    pb, sb = _place(end, ref_a, kind)
    # A straight `center` end aims at the other end as placed, or at its reference
    # when that end aims too (both read before either is clipped).
    aim_a = pb if pb is not None else ref_b
    aim_b = pa if pa is not None else ref_a
    if pa is None and start.box is not None:
        pa = clip_point(start.box, aim_a if aim_a is not None else box_center(start.box))
    if pb is None and end.box is not None:
        pb = clip_point(end.box, aim_b if aim_b is not None else box_center(end.box))
    if pa is None and pb is None:
        pa = pb = (0.0, 0.0)
    elif pa is None:
        pa = pb
    elif pb is None:
        pb = pa
    assert pa is not None and pb is not None
    if kind == "elbow":
        points = elbow(pa, _outward(sa, pa, pb), pb, _outward(sb, pb, pa))
    else:
        points = simplify([pa, pb])
    return Routed(points=points, start_side=sa, end_side=sb)


# ---------------------------------------------------------------- along the route


def length(points: Sequence[Point]) -> float:
    """Total length of the polyline (``sqrt``, as the board computes it)."""
    total = 0.0
    for a, b in zip(points, points[1:], strict=False):
        dx = b[0] - a[0]
        dy = b[1] - a[1]
        total += math.sqrt(dx * dx + dy * dy)
    return total


def midpoint(points: Sequence[Point]) -> Point:
    """The point halfway along the polyline (where a label is centred)."""
    total = length(points)
    if total == 0:
        return points[0]
    half = total / 2
    walked = 0.0
    for a, b in zip(points, points[1:], strict=False):
        dx = b[0] - a[0]
        dy = b[1] - a[1]
        seg = math.sqrt(dx * dx + dy * dy)
        if seg > 0 and walked + seg >= half:
            t = (half - walked) / seg
            return (a[0] + dx * t, a[1] + dy * t)
        walked += seg
    return points[-1]


def points_box(points: Sequence[Point]) -> BBox:
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return BBox(min(xs), min(ys), max(xs), max(ys))
