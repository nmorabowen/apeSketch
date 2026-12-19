"""Draw a sanitised SVG picture into a PDF as vector paths (spec 1.12).

``draw_svg(pdf, data, x, y, width, height)`` reads an SVG that
``svgsafe.sanitize_svg`` wrote and draws it, stretched to the box, on a
reportlab canvas whose user space is page px with y down (``export.page_to_pdf``
sets that up). It covers what an equation from Typst and a plain line drawing
use: ``<g>``, ``<use>`` of a ``<symbol>`` or a shape, ``<path>`` (every command,
arcs included), ``<rect>``, ``<circle>``, ``<ellipse>``, ``<line>``,
``<polyline>``, ``<polygon>``, transforms, and solid fill and stroke with their
opacity, rule, width, caps, joins and dashes.

It returns ``False``, having drawn nothing, when the picture uses anything else
(text, gradients, patterns, clips, masks, filters, markers, embedded rasters, a
``<style>`` sheet, group opacity, a nested viewport, relative units, an unknown
colour name). The caller then rasterises the picture instead.

Nothing here imports reportlab: the canvas is handed in.
"""

from __future__ import annotations

import base64
import importlib
import math
import re
from dataclasses import dataclass
from typing import Any
from xml.etree import ElementTree as ET

_SVG = "{http://www.w3.org/2000/svg}"
_XLINK_HREF = "{http://www.w3.org/1999/xlink}href"

Matrix = tuple[float, float, float, float, float, float]
"""``(a, b, c, d, e, f)``: x' = a x + c y + e, y' = b x + d y + f (SVG and PDF alike)."""
Segment = tuple[float, ...]
"""``(0, x, y)`` move, ``(1, x, y)`` line, ``(2, x1, y1, x2, y2, x, y)`` cubic, ``(3,)`` close."""
Rgba = tuple[float, float, float, float]

IDENTITY: Matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)

_INHERITED = (
    "fill", "fill-rule", "fill-opacity", "stroke", "stroke-width", "stroke-linecap",
    "stroke-linejoin", "stroke-miterlimit", "stroke-dasharray", "stroke-dashoffset",
    "stroke-opacity", "visibility", "color",
)  # fmt: skip
_OWN = ("opacity", "display", "transform")
_REFUSED_PROPS = ("clip-path", "mask", "filter", "marker-start", "marker-mid", "marker-end")
_SHAPES = ("path", "rect", "circle", "ellipse", "line", "polyline", "polygon")
_SKIPPED = ("defs", "symbol", "title", "desc", "linearGradient", "radialGradient", "pattern",
            "clipPath", "mask", "marker", "filter")  # fmt: skip
_NAMED: dict[str, tuple[int, int, int]] = {
    "black": (0, 0, 0), "white": (255, 255, 255), "red": (255, 0, 0),
    "green": (0, 128, 0), "lime": (0, 255, 0), "blue": (0, 0, 255),
    "yellow": (255, 255, 0), "cyan": (0, 255, 255), "aqua": (0, 255, 255),
    "magenta": (255, 0, 255), "fuchsia": (255, 0, 255), "gray": (128, 128, 128),
    "grey": (128, 128, 128), "silver": (192, 192, 192), "maroon": (128, 0, 0),
    "navy": (0, 0, 128), "olive": (128, 128, 0), "purple": (128, 0, 128),
    "teal": (0, 128, 128), "orange": (255, 165, 0), "darkgray": (169, 169, 169),
    "darkgrey": (169, 169, 169), "lightgray": (211, 211, 211), "lightgrey": (211, 211, 211),
}  # fmt: skip
_NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
_NUM_RE = re.compile(_NUM)
# "\s*(?:,\s*)?" rather than "\s*,?\s*": one way to split a run of spaces (no ReDoS).
_PATH_TOKEN_RE = re.compile(rf"\s*(?:,\s*)?([MmLlHhVvCcSsQqTtAaZz]|{_NUM})")
_TRANSFORM_RE = re.compile(
    r"\s*(?:,\s*)?(matrix|translate|scale|rotate|skewX|skewY)\s*\(([^)]*)\)"
)
_LENGTH_RE = re.compile(rf"({_NUM})\s*(px)?")
_MAX_ITEMS = 100_000


PDF_RASTER_PX_PER_PT = 4.0
"""Pixels per PDF point when a picture is drawn as pixels (288 dpi)."""
MAX_RASTER_SIDE = 4096


def rasterise_svg(data: bytes, width: float, height: float) -> bytes | None:
    """``data`` as a PNG ``width`` x ``height`` px (each side at most
    ``MAX_RASTER_SIDE``), stretched like the board draws it; ``None`` without
    resvg (the ``[render]`` extra) or when resvg cannot draw it."""
    try:
        resvg: Any = importlib.import_module("resvg_py")  # optional: the [render] extra
    except ImportError:
        return None
    shrink = min(1.0, MAX_RASTER_SIDE / max(width, height, 1.0))
    w = max(1, round(width * shrink))
    h = max(1, round(height * shrink))
    href = "data:image/svg+xml;base64," + base64.b64encode(data).decode("ascii")
    page = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}">'
        f'<image href="{href}" x="0" y="0" width="{w}" height="{h}" '
        f'preserveAspectRatio="none"/></svg>'
    )
    try:
        return bytes(resvg.svg_to_bytes(svg_string=page, skip_system_fonts=True))
    except Exception:  # noqa: BLE001 - a picture resvg refuses is left out, not fatal
        return None


class Unsupported(Exception):
    """The picture uses something this module does not draw."""


@dataclass(slots=True)
class _Item:
    ctm: Matrix
    segments: list[Segment]
    fill: Rgba | None
    even_odd: bool
    stroke: Rgba | None
    width: float
    cap: int
    join: int
    miter: float
    dash: list[float]
    dash_offset: float


def draw_svg(pdf: Any, data: bytes, x: float, y: float, width: float, height: float) -> bool:
    """Draw ``data`` stretched into the box; ``False`` (nothing drawn) if unsupported."""
    try:
        items = plan_svg(data)
    except (Unsupported, ET.ParseError, RecursionError, ValueError, ZeroDivisionError):
        return False
    root_box = _root_box(ET.fromstring(data))
    vx, vy, vw, vh = root_box
    sx, sy = width / vw, height / vh
    pdf.saveState()
    clip = pdf.beginPath()
    clip.rect(x, y, width, height)
    pdf.clipPath(clip, stroke=0, fill=0)
    pdf.transform(sx, 0, 0, sy, x - vx * sx, y - vy * sy)
    for item in items:
        _draw_item(pdf, item)
    pdf.restoreState()
    return True


def plan_svg(data: bytes) -> list[_Item]:
    """Every painted shape of ``data`` with its transform and paint, or ``Unsupported``."""
    root = ET.fromstring(data)
    if root.tag != f"{_SVG}svg":
        raise Unsupported("root is not <svg>")
    _root_box(root)
    by_id: dict[str, ET.Element] = {}
    for el in root.iter():
        el_id = el.get("id")
        if el_id is not None and el_id not in by_id:
            by_id[el_id] = el
    items: list[_Item] = []
    style = {"fill": "black", "stroke": "none"}
    _children(root, IDENTITY, style, by_id, items, depth=0)
    return items


# ------------------------------------------------------------------ walking


def _root_box(root: ET.Element) -> tuple[float, float, float, float]:
    numbers = _NUM_RE.findall(root.get("viewBox", ""))
    if len(numbers) == 4:
        box = tuple(float(n) for n in numbers)
        if box[2] > 0 and box[3] > 0:
            return (box[0], box[1], box[2], box[3])
    return (0.0, 0.0, _length(root.get("width", "300")), _length(root.get("height", "150")))


def _children(
    el: ET.Element,
    ctm: Matrix,
    style: dict[str, str],
    by_id: dict[str, ET.Element],
    items: list[_Item],
    depth: int,
) -> None:
    for child in el:
        _element(child, ctm, style, by_id, items, depth + 1)


def _element(
    el: ET.Element,
    ctm: Matrix,
    parent_style: dict[str, str],
    by_id: dict[str, ET.Element],
    items: list[_Item],
    depth: int,
) -> None:
    if depth > 200:
        raise Unsupported("nested too deep")
    tag = el.tag.removeprefix(_SVG)
    if tag in _SKIPPED:
        return
    own = _props(el)
    if own.get("display", "").strip() == "none":
        return
    for name in _REFUSED_PROPS:
        if own.get(name, "none").strip() != "none":
            raise Unsupported(name)
    style = {**parent_style, **{k: v for k, v in own.items() if k in _INHERITED}}
    opacity = _number(own.get("opacity", "1"))
    if "transform" in own:
        ctm = _mul(ctm, _transform(own["transform"]))
    if tag == "g":
        if opacity < 1:
            raise Unsupported("group opacity")
        _children(el, ctm, style, by_id, items, depth)
    elif tag == "use":
        target = by_id.get(el.get(_XLINK_HREF, "").removeprefix("#"))
        if target is None:
            return
        if opacity < 1:
            raise Unsupported("use opacity")
        ctm = _mul(ctm, (1, 0, 0, 1, _length(el.get("x", "0")), _length(el.get("y", "0"))))
        if target.tag == f"{_SVG}symbol":
            if target.get("viewBox") is not None:
                raise Unsupported("symbol with a viewBox")
            sym = _props(target)
            if "transform" in sym or _number(sym.get("opacity", "1")) < 1:
                raise Unsupported("styled symbol")
            sym_style = {**style, **{k: v for k, v in sym.items() if k in _INHERITED}}
            _children(target, ctm, sym_style, by_id, items, depth)
        else:
            _element(target, ctm, style, by_id, items, depth)
    elif tag in _SHAPES:
        _shape(el, tag, ctm, style, opacity, items)
    else:
        raise Unsupported(f"<{tag}>")


def _props(el: ET.Element) -> dict[str, str]:
    known = (*_INHERITED, *_OWN, *_REFUSED_PROPS)
    props = {k: v for k, v in el.attrib.items() if k in known}
    for decl in el.get("style", "").split(";"):
        name, _, value = decl.partition(":")
        name = name.strip()
        if name in known:
            props[name] = value.strip()
        elif name in ("paint-order", "vector-effect") and value.strip() not in ("normal", "none"):
            raise Unsupported(name)
    for name in ("paint-order", "vector-effect"):
        if el.get(name, "normal").strip() not in ("normal", "none"):
            raise Unsupported(name)
    return props


# ------------------------------------------------------------------ shapes


def _shape(
    el: ET.Element,
    tag: str,
    ctm: Matrix,
    style: dict[str, str],
    opacity: float,
    items: list[_Item],
) -> None:
    if style.get("visibility", "visible").strip() in ("hidden", "collapse"):
        return
    fill = _paint(style.get("fill", "black"), style, "fill-opacity")
    stroke = _paint(style.get("stroke", "none"), style, "stroke-opacity")
    if tag in ("line", "polyline"):
        fill = None if tag == "line" else fill
    if fill is None and stroke is None:
        return
    if opacity < 1:
        if fill is not None and stroke is not None:
            raise Unsupported("element opacity with fill and stroke")
        fill = None if fill is None else (*fill[:3], fill[3] * opacity)
        stroke = None if stroke is None else (*stroke[:3], stroke[3] * opacity)
    segments = _geometry(el, tag)
    if not segments:
        return
    if len(items) >= _MAX_ITEMS:
        raise Unsupported("too many shapes")
    dash_raw = style.get("stroke-dasharray", "none").strip()
    dash = [] if dash_raw == "none" else [_length(v) for v in re.split(r"[\s,]+", dash_raw) if v]
    if dash and len(dash) % 2:
        dash = dash * 2
    if any(v < 0 for v in dash) or (dash and sum(dash) == 0):
        dash = []
    items.append(
        _Item(
            ctm=ctm,
            segments=segments,
            fill=fill,
            even_odd=style.get("fill-rule", "nonzero").strip() == "evenodd",
            stroke=stroke,
            width=_length(style.get("stroke-width", "1")),
            cap={"butt": 0, "round": 1, "square": 2}.get(
                style.get("stroke-linecap", "butt").strip(), 0
            ),
            join={"miter": 0, "round": 1, "bevel": 2}.get(
                style.get("stroke-linejoin", "miter").strip(), 0
            ),
            miter=_number(style.get("stroke-miterlimit", "4")),
            dash=dash,
            dash_offset=_length(style.get("stroke-dashoffset", "0")),
        )
    )


def _geometry(el: ET.Element, tag: str) -> list[Segment]:
    def g(name: str) -> float:
        return _length(el.get(name, "0"))

    if tag == "path":
        return path_segments(el.get("d", ""))
    if tag == "rect":
        x, y, w, h = g("x"), g("y"), g("width"), g("height")
        if w <= 0 or h <= 0:
            return []
        rx_raw, ry_raw = el.get("rx"), el.get("ry")
        rx = _length(rx_raw) if rx_raw is not None else None
        ry = _length(ry_raw) if ry_raw is not None else None
        rx = ry if rx is None else rx
        ry = rx if ry is None else ry
        rx, ry = min(rx or 0.0, w / 2), min(ry or 0.0, h / 2)
        if rx <= 0 or ry <= 0:
            return [(0, x, y), (1, x + w, y), (1, x + w, y + h), (1, x, y + h), (3,)]
        return path_segments(
            f"M{x + rx},{y} H{x + w - rx} A{rx},{ry} 0 0 1 {x + w},{y + ry} V{y + h - ry} "
            f"A{rx},{ry} 0 0 1 {x + w - rx},{y + h} H{x + rx} A{rx},{ry} 0 0 1 {x},{y + h - ry} "
            f"V{y + ry} A{rx},{ry} 0 0 1 {x + rx},{y} Z"
        )
    if tag in ("circle", "ellipse"):
        cx, cy = g("cx"), g("cy")
        rx, ry = (g("r"), g("r")) if tag == "circle" else (g("rx"), g("ry"))
        if rx <= 0 or ry <= 0:
            return []
        return path_segments(
            f"M{cx - rx},{cy} A{rx},{ry} 0 1 0 {cx + rx},{cy} A{rx},{ry} 0 1 0 {cx - rx},{cy} Z"
        )
    if tag == "line":
        return [(0, g("x1"), g("y1")), (1, g("x2"), g("y2"))]
    numbers = [float(n) for n in _NUM_RE.findall(el.get("points", ""))]
    pairs = list(zip(numbers[0::2], numbers[1::2], strict=False))
    if len(pairs) < 2:
        return []
    segments: list[Segment] = [(0, *pairs[0]), *((1, px, py) for px, py in pairs[1:])]
    if tag == "polygon":
        segments.append((3,))
    return segments


def path_segments(d: str) -> list[Segment]:
    """SVG path data as absolute moves, lines, cubics and closes (arcs as cubics)."""
    tokens = _path_tokens(d)
    out: list[Segment] = []
    pos = 0
    cx = cy = sx = sy = 0.0
    last_c: tuple[float, float] | None = None  # last cubic control (S)
    last_q: tuple[float, float] | None = None  # last quadratic control (T)
    cmd = ""

    def num() -> float:
        nonlocal pos
        if pos >= len(tokens) or tokens[pos].isalpha():
            raise Unsupported("path data ends early")
        pos += 1
        return float(tokens[pos - 1])

    def flag() -> float:
        nonlocal pos
        if pos >= len(tokens) or tokens[pos][:1] not in ("0", "1"):
            raise Unsupported("bad arc flag")
        tok = tokens[pos]
        if len(tok) > 1:  # "01" is two flags with no separator
            tokens[pos] = tok[1:]
        else:
            pos += 1
        return float(tok[0])

    while pos < len(tokens):
        if tokens[pos].isalpha():
            cmd = tokens[pos]
            pos += 1
        elif not cmd or cmd in "Zz":
            raise Unsupported("path data without a command")
        rel = cmd.islower()
        op = cmd.upper()
        ox, oy = (cx, cy) if rel else (0.0, 0.0)
        if op == "Z":
            out.append((3,))
            cx, cy = sx, sy
            last_c = last_q = None
            continue
        if op == "M":
            cx, cy = ox + num(), oy + num()
            sx, sy = cx, cy
            out.append((0, cx, cy))
            cmd = "l" if rel else "L"
            last_c = last_q = None
            continue
        if op in "LHV":
            if op == "L":
                cx, cy = ox + num(), oy + num()
            elif op == "H":
                cx = ox + num()
            else:
                cy = oy + num()
            out.append((1, cx, cy))
            last_c = last_q = None
            continue
        if op in "CS":
            if op == "C":
                x1, y1 = ox + num(), oy + num()
            else:
                x1, y1 = (2 * cx - last_c[0], 2 * cy - last_c[1]) if last_c else (cx, cy)
            x2, y2 = ox + num(), oy + num()
            x, y = ox + num(), oy + num()
            out.append((2, x1, y1, x2, y2, x, y))
            cx, cy, last_c, last_q = x, y, (x2, y2), None
            continue
        if op in "QT":
            if op == "Q":
                qx, qy = ox + num(), oy + num()
            else:
                qx, qy = (2 * cx - last_q[0], 2 * cy - last_q[1]) if last_q else (cx, cy)
            x, y = ox + num(), oy + num()
            out.append(
                (2, cx + 2 / 3 * (qx - cx), cy + 2 / 3 * (qy - cy),
                 x + 2 / 3 * (qx - x), y + 2 / 3 * (qy - y), x, y)
            )  # fmt: skip
            cx, cy, last_q, last_c = x, y, (qx, qy), None
            continue
        # A
        rx, ry, phi = num(), num(), num()
        large, sweep = flag(), flag()
        x, y = ox + num(), oy + num()
        out.extend(_arc(cx, cy, rx, ry, phi, bool(large), bool(sweep), x, y))
        cx, cy = x, y
        last_c = last_q = None
    if out and out[0][0] != 0:
        raise Unsupported("path data must start with a move")
    return out


def _path_tokens(d: str) -> list[str]:
    tokens: list[str] = []
    pos = 0
    while pos < len(d):
        match = _PATH_TOKEN_RE.match(d, pos)
        if match is None:
            if d[pos:].strip(" \t\r\n,") == "":
                break
            raise Unsupported("bad path data")
        tokens.append(match.group(1))
        pos = match.end()
    return tokens


def _arc(
    x1: float, y1: float, rx: float, ry: float, phi_deg: float,
    large: bool, sweep: bool, x2: float, y2: float,
) -> list[Segment]:  # fmt: skip
    """An elliptical arc as cubics (SVG 1.1 implementation notes, F.6)."""
    if x1 == x2 and y1 == y2:
        return []
    rx, ry = abs(rx), abs(ry)
    if rx == 0 or ry == 0:
        return [(1, x2, y2)]
    phi = math.radians(phi_deg % 360)
    cos, sin = math.cos(phi), math.sin(phi)
    dx, dy = (x1 - x2) / 2, (y1 - y2) / 2
    x1p, y1p = cos * dx + sin * dy, -sin * dx + cos * dy
    lam = (x1p / rx) ** 2 + (y1p / ry) ** 2
    if lam > 1:
        rx, ry = rx * math.sqrt(lam), ry * math.sqrt(lam)
    num = rx * rx * ry * ry - rx * rx * y1p * y1p - ry * ry * x1p * x1p
    den = rx * rx * y1p * y1p + ry * ry * x1p * x1p
    coef = math.sqrt(max(0.0, num / den)) * (-1 if large == sweep else 1)
    cxp, cyp = coef * rx * y1p / ry, -coef * ry * x1p / rx
    cx = cos * cxp - sin * cyp + (x1 + x2) / 2
    cy = sin * cxp + cos * cyp + (y1 + y2) / 2

    def angle(ux: float, uy: float, vx: float, vy: float) -> float:
        return math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)

    theta = angle(1, 0, (x1p - cxp) / rx, (y1p - cyp) / ry)
    delta = angle((x1p - cxp) / rx, (y1p - cyp) / ry, (-x1p - cxp) / rx, (-y1p - cyp) / ry)
    if not sweep and delta > 0:
        delta -= 2 * math.pi
    elif sweep and delta < 0:
        delta += 2 * math.pi
    n = max(1, math.ceil(abs(delta) / (math.pi / 2) - 1e-9))
    step = delta / n
    t = 4 / 3 * math.tan(step / 4)

    def point(ux: float, uy: float) -> tuple[float, float]:
        return (cx + rx * ux * cos - ry * uy * sin, cy + rx * ux * sin + ry * uy * cos)

    out: list[Segment] = []
    for i in range(n):
        a1 = theta + i * step
        a2 = a1 + step
        p1 = point(math.cos(a1) - t * math.sin(a1), math.sin(a1) + t * math.cos(a1))
        p2 = point(math.cos(a2) + t * math.sin(a2), math.sin(a2) - t * math.cos(a2))
        p3 = (x2, y2) if i == n - 1 else point(math.cos(a2), math.sin(a2))
        out.append((2, *p1, *p2, *p3))
    return out


# ------------------------------------------------------------------ values


def _transform(value: str) -> Matrix:
    m = IDENTITY
    pos = 0
    value = value.strip()
    while pos < len(value):
        match = _TRANSFORM_RE.match(value, pos)
        if match is None:
            if value[pos:].strip(" \t\r\n,") == "":
                break
            raise Unsupported("bad transform")
        name = match.group(1)
        args = [float(n) for n in _NUM_RE.findall(match.group(2))]
        m = _mul(m, _one_transform(name, args))
        pos = match.end()
    return m


def _one_transform(name: str, a: list[float]) -> Matrix:
    if name == "matrix" and len(a) == 6:
        return (a[0], a[1], a[2], a[3], a[4], a[5])
    if name == "translate" and len(a) in (1, 2):
        return (1, 0, 0, 1, a[0], a[1] if len(a) == 2 else 0.0)
    if name == "scale" and len(a) in (1, 2):
        return (a[0], 0, 0, a[1] if len(a) == 2 else a[0], 0, 0)
    if name == "rotate" and len(a) in (1, 3):
        r = math.radians(a[0])
        rot: Matrix = (math.cos(r), math.sin(r), -math.sin(r), math.cos(r), 0, 0)
        if len(a) == 1:
            return rot
        return _mul(_mul((1, 0, 0, 1, a[1], a[2]), rot), (1, 0, 0, 1, -a[1], -a[2]))
    if name == "skewX" and len(a) == 1:
        return (1, 0, math.tan(math.radians(a[0])), 1, 0, 0)
    if name == "skewY" and len(a) == 1:
        return (1, math.tan(math.radians(a[0])), 0, 1, 0, 0)
    raise Unsupported(f"bad {name}()")


def _mul(m: Matrix, n: Matrix) -> Matrix:
    """``m`` then ``n`` in the child's frame: the matrix product ``m · n``."""
    a, b, c, d, e, f = m
    a2, b2, c2, d2, e2, f2 = n
    return (
        a * a2 + c * b2,
        b * a2 + d * b2,
        a * c2 + c * d2,
        b * c2 + d * d2,
        a * e2 + c * f2 + e,
        b * e2 + d * f2 + f,
    )


def _number(value: str) -> float:
    match = _LENGTH_RE.fullmatch(value.strip())
    if match is None or match.group(2):
        raise Unsupported(f"not a number: {value!r}")
    return float(match.group(1))


def _length(value: str) -> float:
    match = _LENGTH_RE.fullmatch(value.strip())
    if match is None:
        raise Unsupported(f"not a px length: {value!r}")
    return float(match.group(1))


def _paint(value: str, style: dict[str, str], opacity_prop: str) -> Rgba | None:
    value = value.strip()
    if value == "currentColor":
        value = style.get("color", "black").strip()
    if value in ("none", "transparent"):
        return None
    r, g, b, a = _color(value)
    a *= max(0.0, min(1.0, _number(style.get(opacity_prop, "1"))))
    return None if a <= 0 else (r, g, b, a)


def _color(value: str) -> Rgba:
    v = value.strip().lower()
    if v.startswith("#"):
        digits = v[1:]
        if len(digits) in (3, 4):
            digits = "".join(ch * 2 for ch in digits)
        if len(digits) in (6, 8) and all(ch in "0123456789abcdef" for ch in digits):
            channels = [int(digits[i : i + 2], 16) / 255 for i in range(0, len(digits), 2)]
            alpha = channels[3] if len(channels) == 4 else 1.0
            return (channels[0], channels[1], channels[2], alpha)
        raise Unsupported(f"colour {value!r}")
    match = re.fullmatch(r"rgba?\(([^)]*)\)", v)
    if match is not None:
        parts = [p for p in re.split(r"[\s,/]+", match.group(1).strip()) if p]
        if len(parts) in (3, 4):
            rgb = [_channel(p) for p in parts[:3]]
            alpha = 1.0
            if len(parts) == 4:
                alpha = float(parts[3][:-1]) / 100 if parts[3].endswith("%") else float(parts[3])
            return (rgb[0], rgb[1], rgb[2], max(0.0, min(1.0, alpha)))
        raise Unsupported(f"colour {value!r}")
    named = _NAMED.get(v)
    if named is None:
        raise Unsupported(f"colour {value!r}")
    return (named[0] / 255, named[1] / 255, named[2] / 255, 1.0)


def _channel(part: str) -> float:
    value = float(part[:-1]) / 100 if part.endswith("%") else float(part) / 255
    return max(0.0, min(1.0, value))


# ------------------------------------------------------------------ drawing


def _draw_item(pdf: Any, item: _Item) -> None:
    pdf.saveState()
    pdf.transform(*item.ctm)
    path = pdf.beginPath()
    for seg in item.segments:
        kind = seg[0]
        if kind == 0:
            path.moveTo(seg[1], seg[2])
        elif kind == 1:
            path.lineTo(seg[1], seg[2])
        elif kind == 2:
            path.curveTo(*seg[1:])
        else:
            path.close()
    if item.fill is not None:
        pdf.setFillColorRGB(*item.fill[:3])
        pdf.setFillAlpha(item.fill[3])
    if item.stroke is not None:
        pdf.setStrokeColorRGB(*item.stroke[:3])
        pdf.setStrokeAlpha(item.stroke[3])
        pdf.setLineWidth(item.width)
        pdf.setLineCap(item.cap)
        pdf.setLineJoin(item.join)
        pdf.setMiterLimit(item.miter)
        if item.dash:
            pdf.setDash(item.dash, item.dash_offset)
    pdf.drawPath(
        path,
        stroke=int(item.stroke is not None),
        fill=int(item.fill is not None),
        fillMode=0 if item.even_odd else 1,
    )
    pdf.restoreState()
