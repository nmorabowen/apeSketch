"""The smooth brush: a pen stroke as one ribbon, a line of circles filled as one shape.

The same arithmetic as the board's ``ribbon.js`` for a finished stroke; its
numbers are in ``brush.js`` and ``tests/test_ribbon.py`` compares the two. Each
sample is averaged with as many after it as before it and never moves more than
``MAX_SHIFT_PX``, a curve runs through the result, and the ends narrow by how
fast the pen was there. Display only: the Document keeps the raw samples.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterator, Sequence
from typing import Any, NamedTuple

from apeSketch.kinds._render import num

WINDOW = 4
"""Samples averaged on each side."""
MAX_SHIFT_PX = 0.5
FULL_PRESSURE = 0.45
"""The press that gives the full width."""
WIDEST = 1.15
"""Full width of a ribbon, as a share of the nominal width."""
SPEED_SAMPLES = 4
"""How many steps between samples give the speed at an end."""
START_SHARE = 0.7
"""A pen lands blunter than it leaves."""
STEP_PX = 1.5
MAX_SPLITS = 8
MIN_RADIUS = 0.4
SLOW = 0.08
FAST = 0.6
"""Speeds (px/ms) of a careful stop and of a flick."""
SHORTEST_PX = 2.5
LONGEST_PX = 12.0

Sample = tuple[float, float, float, float]
"""``x, y, t, pressure``."""


class Circle(NamedTuple):
    x: float
    y: float
    r: float


def ribbon_radius(width: float, pressure: float) -> float:
    """Radius at ``pressure``, away from the ends."""
    q = min(1.0, max(pressure, 0.0) / FULL_PRESSURE) ** 0.8
    return width / 2 * (0.25 + 0.9 * q)


def ribbon_widest(width: float) -> float:
    """The widest a ribbon of nominal ``width`` can be."""
    return max(width * WIDEST, 2 * MIN_RADIUS)


def ribbon_circles(samples: Sequence[Sample], width: float) -> list[Circle]:
    """The circles whose hull, one to the next, is the finished stroke."""
    raw = list(samples)
    if not raw:
        return []
    if len(raw) > 1:
        # The pen's last report before the lift has almost no pressure: a needle on the tip.
        x, y, t, pressure = raw[-1]
        raw[-1] = (x, y, t, max(pressure, raw[-2][3]))
    n = len(raw)
    knots = [_knot(raw, i) for i in range(n)]
    length = [0.0]
    for a, b in zip(knots, knots[1:], strict=False):
        length.append(length[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
    total = length[-1]
    head = _taper(_speed(raw[: SPEED_SAMPLES + 1]) * START_SHARE, total / 3)
    foot = _taper(_speed(raw[-SPEED_SAMPLES - 1 :]), total / 3)
    out: list[Circle] = []

    def push(x: float, y: float, pressure: float, along: float) -> None:
        share = min(head(along), foot(total - along))
        out.append(Circle(x, y, max(ribbon_radius(width, pressure) * share, MIN_RADIUS)))

    for i, b in enumerate(knots):
        if i > 0:
            a = knots[i - 1]
            step = math.hypot(b[0] - a[0], b[1] - a[1])
            splits = min(MAX_SPLITS, max(1, math.ceil(step / STEP_PX)))
            if splits > 1:
                curve = _curve(knots[max(i - 2, 0)], a, b, knots[min(i + 1, n - 1)])
                for s in range(1, splits):
                    u = s / splits
                    x, y = curve(u)
                    push(x, y, a[2] + (b[2] - a[2]) * u, length[i - 1] + step * u)
        push(b[0], b[1], b[2], length[i])
    return out


def _knot(raw: list[Sample], i: int) -> tuple[float, float, float]:
    """``x, y, pressure`` of sample ``i`` averaged with its neighbours, as many on each side."""
    reach = min(WINDOW, i, len(raw) - 1 - i)
    x = y = p = total = 0.0
    for j in range(-reach, reach + 1):
        w = reach + 1 - abs(j)
        sx, sy, _, sp = raw[i + j]
        x += sx * w
        y += sy * w
        p += sp * w
        total += w
    sx, sy = raw[i][:2]
    dx = x / total - sx
    dy = y / total - sy
    k = min(1.0, MAX_SHIFT_PX / max(math.hypot(dx, dy), 1e-9))
    return sx + dx * k, sy + dy * k, p / total


def _speed(samples: list[Sample]) -> float:
    """Page px a millisecond along ``samples``; 0 when their times say nothing."""
    span = samples[-1][2] - samples[0][2]
    if span <= 0:
        return 0.0
    path = sum(
        math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(samples, samples[1:], strict=False)
    )
    return path / max(span, 1.0)


def _taper(speed: float, room: float) -> Callable[[float], float]:
    """The share of the width at a distance from an end the pen passed at ``speed``."""
    flick = math.sqrt(max(0.0, min(1.0, (speed - SLOW) / (FAST - SLOW))))
    length = min(SHORTEST_PX + (LONGEST_PX - SHORTEST_PX) * flick, room)
    thin = 0.8 - 0.65 * flick

    def share(distance: float) -> float:
        if length < 0.5 or distance >= length:
            return 1.0
        return thin + (1 - thin) * math.sin(math.pi / 2 * max(distance, 0.0) / length)

    return share


def _curve(
    p0: Sequence[float], p1: Sequence[float], p2: Sequence[float], p3: Sequence[float]
) -> Callable[[float], tuple[float, float]]:
    """Centripetal Catmull-Rom from ``p1`` to ``p2``, at 0..1."""
    t1 = max(math.sqrt(math.hypot(p1[0] - p0[0], p1[1] - p0[1])), 1e-6)
    t2 = t1 + max(math.sqrt(math.hypot(p2[0] - p1[0], p2[1] - p1[1])), 1e-6)
    t3 = t2 + max(math.sqrt(math.hypot(p3[0] - p2[0], p3[1] - p2[1])), 1e-6)

    def at(u: float) -> tuple[float, float]:
        t = t1 + u * (t2 - t1)

        def mix(a: float, b: float, ta: float, tb: float) -> float:
            return a if tb - ta < 1e-9 else a + (b - a) * ((t - ta) / (tb - ta))

        def axis(k: int) -> float:
            ab = mix(p0[k], p1[k], 0.0, t1)
            bc = mix(p1[k], p2[k], t1, t2)
            cd = mix(p2[k], p3[k], t2, t3)
            return mix(mix(ab, bc, 0.0, t2), mix(bc, cd, t1, t3), t1, t2)

        return axis(0), axis(1)

    return at


# ---------------------------------------------------------------- drawing

# The ribbon is drawn as few closed outlines: up one side of a run of circles,
# round the last, back down the other side, round the first. A run ends where the
# next piece would fold its outline over, so every outline winds the same way and
# with the nonzero rule overlaps leave no holes.

SAME_PX = 0.03
"""A circle this close to the one before it is not drawn (a pen at rest)."""
SMOOTH_TURN = 0.3
"""Radians: a sharper corner ends the run."""

Point = tuple[float, float]


class _Piece(NamedTuple):
    """The ribbon between two circles: its direction, length, and how it narrows."""

    ux: float
    uy: float
    d: float
    cos: float
    """Of the angle from the direction to where the outer tangents touch."""


def _piece(a: Circle, b: Circle) -> _Piece | None:
    """``None`` when one circle holds the other."""
    d = math.hypot(b.x - a.x, b.y - a.y)
    if d <= abs(a.r - b.r) + 1e-4:
        return None
    return _Piece((b.x - a.x) / d, (b.y - a.y) / d, d, (a.r - b.r) / d)


def _runs(circles: Sequence[Circle]) -> Iterator[list[Circle]]:
    """Runs of circles that one outline goes around; a run of one is a full circle."""
    run = [circles[0]]
    before: _Piece | None = None
    for b in circles[1:]:
        a = run[-1]
        if math.hypot(b.x - a.x, b.y - a.y) + abs(a.r - b.r) < SAME_PX:
            continue
        piece = _piece(a, b)
        if piece is None:
            if len(run) > 1 or a.r > b.r:
                yield run
            run = [b]
        elif before is None or _runs_on(before, piece, max(run[-2].r, a.r, b.r)):
            run.append(b)
        else:
            yield run
            run = [a, b]
        before = piece
    yield run


def _runs_on(p: _Piece, q: _Piece, r: float) -> bool:
    """Whether two pieces up to ``r`` in radius can share the corners between them."""
    turn = abs(math.atan2(p.ux * q.uy - p.uy * q.ux, p.ux * q.ux + p.uy * q.uy))
    shift = r * (turn / 2 + max(abs(p.cos), abs(q.cos)))
    return turn < SMOOTH_TURN and shift < 0.45 * min(p.d, q.d)


def _sides(run: list[Circle]) -> tuple[list[Point], list[Point], _Piece, _Piece]:
    """The corners along both sides of a run, and its first and last piece."""
    pieces = [p for a, b in zip(run, run[1:], strict=False) if (p := _piece(a, b))]
    left: list[Point] = []
    right: list[Point] = []
    for i, (x, y, r) in enumerate(run):
        if 0 < i < len(run) - 1:
            ux, uy = pieces[i - 1].ux + pieces[i].ux, pieces[i - 1].uy + pieces[i].uy
            k = r / math.hypot(ux, uy)
            cos, sin = 0.0, k
        else:
            ux, uy, _, cos = pieces[0 if i == 0 else -1]
            cos, sin = r * cos, r * math.sqrt(1 - cos * cos)
        left.append((x + cos * ux + sin * uy, y + cos * uy - sin * ux))
        right.append((x + cos * ux - sin * uy, y + cos * uy + sin * ux))
    return left, right, pieces[0], pieces[-1]


def ribbon_path(circles: Sequence[Circle]) -> str:
    """The ribbon as one SVG path, to fill with the (default) nonzero rule."""
    out: list[str] = []
    at = (0, 0)  # where the path is, in 0.01 px: relative steps are exact, no drift

    def hundredths(value: int) -> str:
        return num(value / 100)

    def to(command: str, x: float, y: float) -> None:
        nonlocal at
        new = (round(x * 100), round(y * 100))
        old = (0, 0) if command == "M" else at
        out.append(f"{command}{hundredths(new[0] - old[0])} {hundredths(new[1] - old[1])}")
        at = new

    def cap(c: Circle, ux: float, uy: float, end: Point) -> None:
        # In two arcs: the centre of one near half a circle shifts when its ends are rounded.
        arc = f"a{c.r:.2f} {c.r:.2f} 0 0 1 "
        to(arc, c.x + c.r * ux, c.y + c.r * uy)
        to(arc, *end)

    for run in _runs(circles):
        if len(run) == 1:
            (c,) = run
            to("M", c.x - c.r, c.y)
            cap(c, 0, -1, (c.x + c.r, c.y))
            cap(c, 0, 1, (c.x - c.r, c.y))
        else:
            left, right, first, last = _sides(run)
            to("M", *left[0])
            for point in left[1:]:
                to("l", *point)
            cap(run[-1], last.ux, last.uy, right[-1])
            for point in right[-2::-1]:
                to("l", *point)
            cap(run[0], -first.ux, -first.uy, left[0])
        out.append("z")
    return "".join(out)


def ribbon_to_pdf(circles: Sequence[Circle], path: Any) -> None:
    """Add the ribbon to a reportlab ``path``; draw it with ``fillMode=1`` (nonzero)."""

    def cap(c: Circle, start: float, extent: float) -> None:
        path.arcTo(c.x - c.r, c.y - c.r, c.x + c.r, c.y + c.r, start, extent)

    for run in _runs(circles):
        if len(run) == 1:
            path.circle(*run[0])
            continue
        left, right, first, last = _sides(run)
        path.moveTo(*left[0])
        for point in left[1:]:
            path.lineTo(*point)
        half = math.degrees(math.acos(last.cos))
        cap(run[-1], math.degrees(math.atan2(last.uy, last.ux)) - half, 2 * half)
        for point in right[-2::-1]:
            path.lineTo(*point)
        half = math.degrees(math.acos(first.cos))
        cap(run[0], math.degrees(math.atan2(first.uy, first.ux)) + half, 360 - 2 * half)
        path.close()
