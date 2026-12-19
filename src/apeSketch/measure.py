"""Drawing scale and dimensions: the arithmetic both sides share (spec item 18).

Pure numbers, no page and no fonts. ``kinds/scale.py`` and ``kinds/dimension.py``
find the points, boxes and scale factors on their page and call these; the
board does the same with ``static/kinds/measure.js``, which is this module
written again. ``tests/fixtures/dimension_cases.json`` (generated from here by
``tests/fixtures/make_dimension_cases.py``) holds the two together: the text
must match exactly, the geometry to 1e-9. Keep the arithmetic in the same
order on both sides (``math.sqrt`` of a sum of products, never ``hypot``; powers
of ten by repeated multiplication, never ``pow``), so both make the same
floats.

**Length text.** A length in metres is shown in a unit (:data:`UNITS`) at a
precision (decimals, ``0..``:data:`PRECISION_MAX`):

- ``m``, ``cm``, ``mm``: ``"6.00 m"``, ``"600 cm"``, ``"6000 mm"``;
- ``ft-in``: feet and inches, the inches at the precision: ``"19'-8"``,
  ``"19'-8.2"``.

Rounding is half up on the scaled value (``floor(v * 10**p + 0.5)``) and the
digits come from that integer, never from a float formatter, so Python and
JavaScript cannot disagree. A length no float can show digit for digit (its
scaled integer at 0 decimals reaches ``SAFE_INTEGER``, ``2**52``; ``Infinity``)
is shown as ``"∞"`` with its unit (``"∞ m"``, ``"∞'"`` in feet), and ``NaN`` as
``"—"``: the text functions never raise and never print a float's exponent. A
negative length (``-Infinity`` too) is 0. Without a scale a length is shown in page px
(``"412 px"``). A text override replaces the measured text, except that
``<>`` in it stands for the measured text (``"<> typ."`` gives ``"6.00 m typ."``),
as in CAD dimension styles.

**Geometry.** A dimension measures the segment between its two points. Its
line is drawn ``offset`` px off that segment, along the normal ``(uy, -ux)``
(``u`` the unit vector from start to end): for a dimension drawn left to right
a positive offset is above it. Extension lines run from ``EXT_GAP`` px off each
point to ``EXT_OVER`` px past the dimension line. The text sits centred on the
dimension line, turned to it and kept upright (an angle in ``(-90, 90]``
degrees), its baseline ``TEXT_GAP`` px above the line.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from apeSketch import limits
from apeSketch.kinds._base import BBox

Point = tuple[float, float]

UNITS: tuple[str, ...] = ("m", "cm", "mm", "ft-in")
"""The units a length can be shown in."""
DIMENSION_UNITS: tuple[str, ...] = ("auto", *UNITS)
"""A dimension's units: ``auto`` takes its governing scale's."""
UNITS_PER_METRE: dict[str, float] = {"m": 1.0, "cm": 100.0, "mm": 1000.0}
FOOT_M = 0.3048
INCH_M = 0.0254

PRECISION_MAX = 4
"""The most decimals a length is shown with."""
DEFAULT_PRECISION = 2
SAFE_INTEGER = 4503599627370496.0
"""2**52: a scaled value at or past it is shown with no decimals; at 0 decimals, as ``∞``."""
OVERFLOW_TEXT = "\u221e"
"""``∞``: the digits of a length too long to show exactly (or ``Infinity``)."""
NAN_TEXT = "\u2014"
"""``—``: the digits of a length that is not a number."""

PX_PER_M_MIN = limits.PX_PER_M_MIN
"""The smallest scale: 1 px per 100 m. Smaller scales make lengths no float shows exactly."""
PX_PER_M_MAX = limits.SIZE_MAX
"""The largest scale a scale stores (``check_px_per_m``)."""

STYLES: tuple[str, ...] = ("arrow", "tick", "dot")
"""How a dimension line ends."""

EXT_GAP = 4.0
"""Gap between a measured point and its extension line, px."""
EXT_OVER = 6.0
"""How far an extension line reaches past the dimension line, px."""
TEXT_GAP = 3.0
"""Gap between the dimension line and the text's baseline, px."""

BAR_TARGET = 150.0
"""A scale bar is at most this long, px (at least ``BAR_TARGET / 2.5``)."""
BAR_HEIGHT = 22.0
"""The scale bar's box height, px."""
BAR_LINE_Y = 16.0
"""The bar's line, from the top of its box, px."""
BAR_TICK = 6.0
"""The bar's ticks rise this far above its line, px."""
BAR_TEXT_SIZE = 12.0
BAR_TEXT_GAP = 6.0
"""Gap between the bar's end and its label, px."""


# ---------------------------------------------------------------- numbers


def pow10(k: int) -> float:
    """``10**k`` for an integer ``k``, by multiplication (exact up to ``1e22``) or its inverse."""
    out = 1.0
    for _ in range(abs(k)):
        out *= 10.0
    return out if k >= 0 else 1.0 / out


def fixed(value: float, precision: int) -> str:
    """``value`` with ``precision`` decimals, rounded half up, digits from an integer.

    Total: a negative value is 0, ``NaN`` is ``NAN_TEXT`` and a value whose integer
    reaches ``SAFE_INTEGER`` at 0 decimals (``Infinity`` too) is ``OVERFLOW_TEXT``.
    """
    if value != value:  # NaN
        return NAN_TEXT
    value = max(0.0, value)
    scale = pow10(precision)
    scaled = value * scale + 0.5
    if scaled >= SAFE_INTEGER:
        return fixed(value, 0) if precision > 0 else OVERFLOW_TEXT
    n = math.floor(scaled)
    if precision == 0:
        return str(n)
    whole = math.floor(n / scale)
    frac = n - whole * int(scale)
    return f"{whole}.{str(frac).rjust(precision, '0')}"


def format_length(metres: float, units: str, precision: int) -> str:
    """A length in metres as text in ``units`` at ``precision`` (the module's rules)."""
    if metres != metres:  # NaN
        return f"{NAN_TEXT}'" if units == "ft-in" else f"{NAN_TEXT} {_unit(units)}"
    metres = max(0.0, metres)
    if units == "ft-in":
        scale = pow10(precision)
        inches = metres / INCH_M
        scaled = inches * scale + 0.5
        if scaled >= SAFE_INTEGER:
            return format_length(metres, units, 0) if precision > 0 else f"{OVERFLOW_TEXT}'"
        n = math.floor(scaled)
        per_foot = 12 * int(scale)
        feet = math.floor(n / per_foot)
        rest = n - feet * per_foot
        if precision == 0:
            inch = str(rest)
        else:
            whole = math.floor(rest / scale)
            inch = f"{whole}.{str(rest - whole * int(scale)).rjust(precision, '0')}"
        return f"{feet}'-{inch}\""
    factor = UNITS_PER_METRE.get(units, 1.0)
    return f"{fixed(metres * factor, precision)} {_unit(units)}"


def _unit(units: str) -> str:
    return units if units in UNITS_PER_METRE else "m"


def format_px(px: float, precision: int) -> str:
    """A length with no scale, in page px."""
    return f"{fixed(px, precision)} px"


def shown_text(override: str, measured: str) -> str:
    """What a dimension shows: ``override`` when set, with ``<>`` standing for ``measured``."""
    if override == "":
        return measured
    if "<>" in override:
        return override.replace("<>", measured)
    return override


def scaled_length(p1: Point, p2: Point, sx: float, sy: float) -> float:
    """The real length between two page points at ``sx`` / ``sy`` px per metre (x and y)."""
    mx = (p2[0] - p1[0]) / sx
    my = (p2[1] - p1[1]) / sy
    return math.sqrt(mx * mx + my * my)


def page_length(p1: Point, p2: Point) -> float:
    dx = p2[0] - p1[0]
    dy = p2[1] - p1[1]
    return math.sqrt(dx * dx + dy * dy)


def measured_text(
    p1: Point,
    p2: Point,
    factors: tuple[float, float] | None,
    units: str,
    precision: int,
) -> tuple[float | None, str]:
    """``(metres, text)`` between two points: ``metres`` is ``None`` (and the text in px)
    when no scale governs (``factors`` is ``None``)."""
    if factors is None:
        return None, format_px(page_length(p1, p2), precision)
    metres = scaled_length(p1, p2, factors[0], factors[1])
    return metres, format_length(metres, units, precision)


# ---------------------------------------------------------------- points in boxes


def box_point(box: BBox, u: float, v: float) -> Point:
    """The point at fractions ``u`` (left to right) and ``v`` (top to bottom) of ``box``."""
    return (box.min_x + u * (box.max_x - box.min_x), box.min_y + v * (box.max_y - box.min_y))


# ---------------------------------------------------------------- the dimension's drawing


@dataclass(frozen=True, slots=True)
class DimGeom:
    """Where a dimension draws: its line ``a``-``b``, the extension lines (``ext``: pairs
    of points, none when the offset is too small), its unit direction and normal, and
    the text's anchor (the line's midpoint) and upright angle in radians."""

    a: Point
    b: Point
    ext: tuple[tuple[Point, Point], ...]
    ux: float
    uy: float
    nx: float
    ny: float
    mid: Point
    angle: float


def dimension_geometry(p1: Point, p2: Point, offset: float) -> DimGeom:
    """The dimension line ``offset`` px off ``p1``-``p2`` (the module's rules)."""
    dx = p2[0] - p1[0]
    dy = p2[1] - p1[1]
    length = math.sqrt(dx * dx + dy * dy)
    if length > 0:
        ux = dx / length
        uy = dy / length
    else:
        ux = 1.0
        uy = 0.0
    nx = uy
    ny = -ux
    a = (p1[0] + offset * nx, p1[1] + offset * ny)
    b = (p2[0] + offset * nx, p2[1] + offset * ny)
    ext: tuple[tuple[Point, Point], ...] = ()
    if abs(offset) > EXT_GAP:
        sign = 1.0 if offset > 0 else -1.0
        near = sign * EXT_GAP
        far = offset + sign * EXT_OVER
        ext = tuple(
            ((p[0] + near * nx, p[1] + near * ny), (p[0] + far * nx, p[1] + far * ny))
            for p in (p1, p2)
        )
    angle = math.atan2(uy, ux)
    if angle > math.pi / 2 or angle <= -math.pi / 2:
        angle = angle + math.pi if angle <= 0 else angle - math.pi
    mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    return DimGeom(a=a, b=b, ext=ext, ux=ux, uy=uy, nx=nx, ny=ny, mid=mid, angle=angle)


def end_size(width: float) -> float:
    """The size of a dimension's arrowhead, tick or dot for a line ``width`` px wide."""
    return 4.0 + 3.0 * width


def text_corners(geom: DimGeom, text_width: float, size: float) -> tuple[Point, ...]:
    """The four corners of the text's box on the page (turned with the text)."""
    c = math.cos(geom.angle)
    s = math.sin(geom.angle)
    top = -TEXT_GAP - size
    bottom = -TEXT_GAP + 0.3 * size
    out: list[Point] = []
    for lx, ly in (
        (-text_width / 2, top),
        (text_width / 2, top),
        (text_width / 2, bottom),
        (-text_width / 2, bottom),
    ):
        out.append((geom.mid[0] + lx * c - ly * s, geom.mid[1] + lx * s + ly * c))
    return tuple(out)


# ---------------------------------------------------------------- scale bar


@dataclass(frozen=True, slots=True)
class Bar:
    """A scale bar: ``length_px`` long on the page for ``value`` display units (``label``)."""

    length_px: float
    value: float
    label: str


def nice_bar(px_per_m: float, units: str) -> Bar:
    """The longest 1, 2 or 5 times a power of ten of the display unit no longer than
    ``BAR_TARGET`` px (feet for ``ft-in``), from ``1e-15`` to ``5e15`` units.

    Total: a scale that is not a positive finite number gives an empty bar labelled
    ``NAN_TEXT``.
    """
    unit_m = FOOT_M if units == "ft-in" else 1.0 / UNITS_PER_METRE.get(units, 1.0)
    per_unit = px_per_m * unit_m
    if not (per_unit > 0 and per_unit < math.inf):
        return Bar(length_px=0.0, value=0.0, label=_bar_label(NAN_TEXT, units))
    target = BAR_TARGET / per_unit
    k = 0
    while k < 15 and pow10(k + 1) <= target:
        k += 1
    while k > -15 and pow10(k) > target:
        k -= 1
    base = pow10(k)
    mult = 1
    for m in (2, 5):
        if m * base <= target:
            mult = m
    value = mult * base
    decimals = max(0, -k)
    return Bar(
        length_px=value * per_unit, value=value, label=_bar_label(fixed(value, decimals), units)
    )


def _bar_label(shown: str, units: str) -> str:
    return f"{shown}'" if units == "ft-in" else f"{shown} {units}"
