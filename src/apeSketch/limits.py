"""Numeric limits for everything a client can put on a board, in one place.

A number a client sends is finite and bounded before any object keeps it. An
unbounded finite number is not safe: ``1e308`` is finite, yet two of them sum to
``Infinity`` in a layout, and ``Infinity`` is not JSON, so the one snapshot every
board receives would not parse. The bounds keep every derived number (a table's
width, a connector's route, a text box) finite with room to spare.

====================  ==========  =====================================================
Constant              Value       Applies to
====================  ==========  =====================================================
``COORD_MAX``         ``1e7``     a coordinate or a move: ``x``, ``y``, ``dx``, ``dy``
                                  (``|v| <= COORD_MAX``), also each ink point's x and y
``SIZE_MAX``          ``1e6``     a size or a line width: ``width``, ``height``,
                                  ``label_width``, ``stroke_width`` (``v <= SIZE_MAX``)
``FONT_SIZE_MAX``     ``1000``    ``font_size``, ``label_size``
``WIRE_NUMBER_MAX``   ``1e15``    any other number in an op (an ink point's time, an
                                  opacity, a revision): finite, ``|v| <= WIRE_NUMBER_MAX``
``SIZE_MIN``          ``1e-3``    the smallest positive ``width``, ``height``,
                                  ``ref_width``, ``ref_height`` (``LOWER_KEYS``)
``PX_PER_M_MIN``      ``0.01``    the smallest ``px_per_m`` (a drawing scale)
====================  ==========  =====================================================

The lower end of each range stays with the op that owns the field (a width is
positive, an opacity is 0 to 1); this module closes the top, and refuses what is
not a number a float can hold (``NaN``, ``Infinity``, a JSON integer past
``1.8e308``, which ``float()`` raises ``OverflowError`` on). It also closes the
bottom of the few fields another number is divided by: a box's size is at least
``SIZE_MIN`` (a drawing scale bound to a picture divides by the picture's size,
and ``1e-318`` made that ``Infinity``), and ``px_per_m`` at least
``PX_PER_M_MIN``. A size of 0 or less is still the op's to refuse, in its words.

Three entry points use the same table, keyed by the wire field name
(:func:`limit_for`):

- :func:`check_wire_numbers` refuses an op whose numbers are out of range
  (``ops.op_from_dict``, the one place every op from a client passes).
- :func:`repair_numbers` clamps instead of refusing, for a saved file written
  before these bounds (``Document.from_dict``): an old board still opens.
- :func:`safe_dumps` serialises a message with ``allow_nan=False``; should a bad
  number ever reach it (a layout bug, a hand-edited file) the number becomes 0 and
  the host logs it, so no board is left without state.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Mapping
from typing import Any, Final, cast

from apeSketch.errors import DocumentError

COORD_MAX: Final = 1e7
"""Largest coordinate or move, in board px (about 1000 pages of 10 000 px)."""
SIZE_MAX: Final = 1e6
"""Largest width, height or line width, in board px."""
FONT_SIZE_MAX: Final = 1000.0
"""Largest font size, in board px (a table's ``font_size`` already stops here)."""
WIRE_NUMBER_MAX: Final = 1e15
"""Largest magnitude of any number in an op (room for a millisecond timestamp)."""
SIZE_MIN: Final = 1e-3
"""Smallest positive width or height, in board px (any ratio of two sizes stays in 1e-9..1e9)."""
PX_PER_M_MIN: Final = 0.01
"""Smallest drawing scale, page px per metre (1 px per 100 m; ``measure.PX_PER_M_MIN``)."""
MAX_DEPTH: Final = 64
"""Deepest nesting of an op or a saved page that is walked."""

COORD_KEYS: Final = frozenset({"x", "y", "dx", "dy"})
SIZE_KEYS: Final = frozenset(
    {
        "width",
        "height",
        "label_width",
        "stroke_width",
        "prompt_height",
        "offset",
        "px_per_m",
        "ref_width",
        "ref_height",
    }
)
FONT_KEYS: Final = frozenset({"font_size", "label_size", "text_size"})
LOWER_KEYS: Final = {
    "width": SIZE_MIN,
    "height": SIZE_MIN,
    "ref_width": SIZE_MIN,
    "ref_height": SIZE_MIN,
    "px_per_m": PX_PER_M_MIN,
}
"""Fields with a positive floor: a positive number below it is refused (repaired on load)."""

log = logging.getLogger("apeSketch")


def limit_for(key: str) -> float:
    """The largest magnitude a number under the wire field ``key`` may have."""
    if key in COORD_KEYS:
        return COORD_MAX
    if key in SIZE_KEYS:
        return SIZE_MAX
    if key in FONT_KEYS:
        return FONT_SIZE_MAX
    return WIRE_NUMBER_MAX


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def below_floor(key: str, value: object) -> bool:
    """Whether ``value`` is a positive number under the floor of field ``key`` (``LOWER_KEYS``)."""
    floor = LOWER_KEYS.get(key)
    return floor is not None and _is_number(value) and 0 < cast("float", value) < floor


def clamp_coord(value: float) -> float:
    """``value`` inside ``±COORD_MAX`` (``NaN`` is 0): a position derived by division stays
    one a saved file loads back unchanged."""
    if value != value:  # NaN
        return 0.0
    return max(-COORD_MAX, min(COORD_MAX, value))


def out_of_range(value: object, limit: float) -> bool:
    """Whether the number ``value`` is not finite or is past ``limit``.

    Compares without converting, so a JSON integer too big for a float (which
    ``float()`` refuses with ``OverflowError``) is simply out of range.
    """
    if isinstance(value, float):
        return not math.isfinite(value) or abs(value) > limit
    return abs(cast("int", value)) > limit


# ---------------------------------------------------------------- the shared checks


def finite(name: str, value: object, limit: float = WIRE_NUMBER_MAX) -> float:
    """``value`` as a float: a number (not a bool) that is finite and at most ``limit`` in size.

    ``DocumentError`` otherwise, never ``OverflowError`` (a huge JSON integer).
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DocumentError(f"{name} must be a number")
    if out_of_range(value, limit):
        if isinstance(value, float) and not math.isfinite(value):
            raise DocumentError(f"{name} must be finite")
        raise DocumentError(f"{name} must be a finite number of at most {limit:g} in size")
    return float(value)


def coord(name: str, value: object) -> float:
    """A coordinate or move: finite, ``|v| <= COORD_MAX``."""
    return finite(name, value, COORD_MAX)


def size(name: str, value: object) -> float:
    """A size or line width: finite, ``|v| <= SIZE_MAX`` (its sign is the op's to judge)."""
    return finite(name, value, SIZE_MAX)


def font_size(name: str, value: object) -> float:
    """A font size: finite, ``|v| <= FONT_SIZE_MAX`` (its sign is the op's to judge)."""
    return finite(name, value, FONT_SIZE_MAX)


def point_values(point: object) -> list[float]:
    """The numbers of an ink point ``[x, y, t, pressure]``: x and y are coordinates."""
    if not isinstance(point, (list, tuple)):
        raise DocumentError("each point must be a list of numbers")
    return [
        finite("point", v, COORD_MAX if index < 2 else WIRE_NUMBER_MAX)
        for index, v in enumerate(cast("list[object]", point))
    ]


def field(name: str, value: object) -> float:
    """``value`` as the number the wire field ``name`` holds (:func:`limit_for`)."""
    return finite(name, value, limit_for(name))


# ---------------------------------------------------------------- an op from the wire


def check_wire_numbers(data: object, *, key: str = "", depth: int = 0) -> None:
    """Refuse a wire op (or any part of one) holding a number out of range.

    Walks every nested object and list; each number is judged by the field name
    it sits under (:func:`limit_for`). The numbers of an ink point ``[x, y, t,
    pressure]`` are judged as ``x``, ``y`` and anything. ``DocumentError`` names the
    field.
    """
    if depth > MAX_DEPTH:
        raise DocumentError("op is nested too deeply")
    if isinstance(data, Mapping):
        for k, v in cast("Mapping[object, object]", data).items():
            check_wire_numbers(v, key=str(k), depth=depth + 1)
        return
    if isinstance(data, list):
        items = cast("list[object]", data)
        if key == "points":
            for point in items:
                _check_point(point)
            return
        for item in items:
            check_wire_numbers(item, key=key, depth=depth + 1)
        return
    if _is_number(data) and out_of_range(data, limit_for(key)):
        _refuse(key or "number", data)
    if below_floor(key, data):
        raise DocumentError(f"{key} must be at least {LOWER_KEYS[key]:g}")


def _refuse(name: str, value: object) -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise DocumentError(f"{name} must be finite")
    limit = limit_for(name)
    raise DocumentError(f"{name} must be a finite number of at most {limit:g} in size")


def _check_point(point: object) -> None:
    if not isinstance(point, (list, tuple)):
        return  # the op names what is wrong with a malformed point
    for index, value in enumerate(cast("list[object]", point)):
        if _is_number(value) and out_of_range(value, COORD_MAX if index < 2 else WIRE_NUMBER_MAX):
            _refuse("x" if index == 0 else "y" if index == 1 else "point", value)


# ---------------------------------------------------------------- a saved file


def _clamp(value: object, limit: float, key: str) -> float | int:
    """``value`` inside ``±limit``; a NaN becomes 0 (a size, 1: it must stay positive)."""
    if isinstance(value, float) and math.isnan(value):
        return 1.0 if key in SIZE_KEYS or key in FONT_KEYS else 0.0
    if isinstance(value, float):
        return max(-limit, min(limit, value))
    return int(max(-limit, min(limit, cast("int", value))))


def repair_numbers(data: Any, *, key: str = "", depth: int = 0) -> Any:
    """``data`` with every out-of-range number clamped; ``data`` itself when none is.

    For a saved file written before these bounds: each number is judged by its
    field name as in :func:`check_wire_numbers` and, instead of refusing, pulled
    to the nearest bound (``NaN`` to 0, or to 1 for a size); a positive size under its
    floor (``LOWER_KEYS``) is raised to it. Nothing is changed in place: a changed
    list or object is a copy. Strings and the rest pass through.
    """
    if depth > MAX_DEPTH:
        return data
    if isinstance(data, Mapping):
        source = cast("Mapping[object, object]", data)
        fixed: dict[object, object] | None = None
        for k, v in source.items():
            if isinstance(v, (Mapping, list)) or _is_number(v):
                new = repair_numbers(v, key=str(k), depth=depth + 1)
                if new is not v:
                    if fixed is None:
                        fixed = dict(source)
                    fixed[k] = new
        return fixed if fixed is not None else source
    if isinstance(data, list):
        items = cast("list[object]", data)
        out: list[object] | None = None
        for index, item in enumerate(items):
            new = item
            if key == "points" and isinstance(item, list):
                new = _repair_point(cast("list[object]", item))
            elif isinstance(item, (Mapping, list)) or _is_number(item):
                new = repair_numbers(item, key=key, depth=depth + 1)
            if new is not item:
                if out is None:
                    out = list(items)
                out[index] = new
        return out if out is not None else items
    if _is_number(data):
        limit = limit_for(key)
        if out_of_range(data, limit):
            return _clamp(data, limit, key)
        if below_floor(key, data):
            return LOWER_KEYS[key]
    return data


def _repair_point(point: list[object]) -> list[object]:
    out: list[object] | None = None
    for index, value in enumerate(point):
        if _is_number(value):
            limit = COORD_MAX if index < 2 else WIRE_NUMBER_MAX
            if out_of_range(value, limit):
                if out is None:
                    out = list(point)
                out[index] = _clamp(value, limit, "x")
    return out if out is not None else point


# ---------------------------------------------------------------- a message to a board


def _sanitise(value: object) -> object:
    if isinstance(value, float):
        return value if math.isfinite(value) else 0.0
    if isinstance(value, dict):
        return {k: _sanitise(v) for k, v in cast("dict[object, object]", value).items()}
    if isinstance(value, (list, tuple)):
        return [_sanitise(v) for v in cast("list[object]", value)]
    return value


def safe_dumps(payload: object, **kwargs: Any) -> str:
    """``json.dumps`` that can never emit ``NaN`` or ``Infinity``.

    Every board parses what the host sends with a strict ``JSON.parse``: one
    ``Infinity`` in a snapshot would leave it with no state. A payload holding a
    non-finite number is logged and sent with each such number as 0.
    """
    try:
        return json.dumps(payload, allow_nan=False, **kwargs)
    except ValueError as exc:
        if "Out of range float" not in str(exc):
            raise
        log.error("a message held a non-finite number; sent with it as 0 (%s)", exc)
        return json.dumps(_sanitise(payload), allow_nan=False, **kwargs)
