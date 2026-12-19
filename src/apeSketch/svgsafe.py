"""Make an SVG picture safe to store, serve and draw (spec 1.12).

``sanitize_svg(data) -> bytes`` parses the SVG and writes a new one that holds
only what is on the allowlists below. Anything it cannot make safe is refused
with :class:`SvgRefused` (a ``DocumentError``), naming the reason. Every SVG the
asset store keeps has been through it, and so will every equation Typst renders
(spec 1.11), so the rules are the same for a pasted drawing and for math.

Refused outright:

- a DOCTYPE, an entity or notation declaration (no XXE, no "billion laughs":
  the parser never expands an entity it was not born knowing), an undefined
  entity, markup that is not well-formed XML, a compressed ``.svgz``;
- a root element that is not ``<svg>``;
- more than ``MAX_SVG_BYTES`` bytes or ``MAX_SVG_ELEMENTS`` elements, nesting deeper than
  ``MAX_SVG_DEPTH``, ``<use>`` references that loop, or that expand to more
  than ``MAX_USE_EXPANSION`` drawn elements.

Removed (the element and everything inside it): every element not on
``ELEMENTS``, so ``<script>``, ``<foreignObject>``, ``<iframe>``, ``<embed>``,
``<object>``, ``<animate>``, ``<set>``, ``<animateMotion>``,
``<animateTransform>``, ``<feImage>``, ``<metadata>`` and anything outside the
SVG namespace (editor data, XHTML). ``<a>`` and ``<switch>`` become ``<g>``,
keeping their children. Comments and processing instructions go too.

Removed (the attribute): every attribute not on ``ATTRIBUTES``, so every
``on*`` handler; any value with a backslash (a CSS escape can spell ``url``),
a function other than those on ``FUNCTIONS``, or a ``url(...)`` that is not
``url(#id)``. ``style`` keeps only the declarations whose property is on
``ATTRIBUTES`` and whose value passes the same test. ``href`` / ``xlink:href``
is kept only as a same-document ``#fragment`` on ``<use>``, ``<textPath>``,
gradients and patterns (a ``<use>`` or ``<textPath>`` pointing anywhere else
is removed), and on ``<image>`` only as a ``data:image/{png,jpeg,gif,webp}``
base64 URI whose bytes really are that format (else the image is removed).
A ``<style>`` sheet is kept only if it has no at-rule (``@import``,
``@font-face``), no backslash and no markup, and is rewritten from its rules
with each declaration filtered as ``style`` is.

The output is UTF-8 with the SVG namespace (and ``xlink`` when a reference
needs it), ``href`` always written as ``xlink:href``. The root always has a
``width`` and ``height`` (from ``viewBox`` when missing or a percentage), so a
browser knows the picture's size. ``sanitize_svg`` is idempotent: its output
passes through it unchanged.
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass, field
from xml.parsers import expat

from apeSketch.errors import DocumentError

SVG_MIME = "image/svg+xml"
SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
XML_NS = "http://www.w3.org/XML/1998/namespace"

MAX_SVG_BYTES = 8 * 1024 * 1024
"""Input size (the asset store's own cap)."""
MAX_SVG_ELEMENTS = 100_000
"""Elements in the input, kept or not."""
MAX_SVG_DEPTH = 64
"""Elements nested inside one another."""
MAX_USE_EXPANSION = 250_000
"""Elements drawn once every ``<use>`` is expanded (a "use bomb" multiplies)."""


class SvgRefused(DocumentError):
    """An SVG the sanitiser will not store; the message says why."""


ELEMENTS: frozenset[str] = frozenset(
    {
        # structure
        "svg", "g", "defs", "symbol", "use", "title", "desc", "style",
        # shapes
        "path", "rect", "circle", "ellipse", "line", "polyline", "polygon",
        # text
        "text", "tspan", "textPath",
        # paint servers, clipping, masking, markers
        "linearGradient", "radialGradient", "stop", "pattern",
        "clipPath", "mask", "marker",
        # embedded rasters (data: URIs only, checked below)
        "image",
        # filters: every primitive but feImage, which loads a picture
        "filter", "feBlend", "feColorMatrix", "feComponentTransfer", "feComposite",
        "feConvolveMatrix", "feDiffuseLighting", "feDisplacementMap", "feDistantLight",
        "feDropShadow", "feFlood", "feFuncA", "feFuncB", "feFuncG", "feFuncR",
        "feGaussianBlur", "feMerge", "feMergeNode", "feMorphology", "feOffset",
        "fePointLight", "feSpecularLighting", "feSpotLight", "feTile", "feTurbulence",
    }
)  # fmt: skip
"""Elements kept (in the SVG namespace, or no namespace at all)."""

UNWRAP: dict[str, str] = {"a": "g", "switch": "g"}
"""Elements kept as another: a link loses its target, a switch shows every child."""

TEXT_ELEMENTS: frozenset[str] = frozenset({"text", "tspan", "textPath", "title", "desc", "style"})
"""Elements whose character data is kept (whitespace elsewhere is dropped)."""

FRAGMENT_HREF: frozenset[str] = frozenset(
    {"use", "textPath", "linearGradient", "radialGradient", "pattern"}
)
"""Elements whose ``href`` may name an element of the same document."""

_HREF_REQUIRED: frozenset[str] = frozenset({"use", "textPath", "image"})

_PRESENTATION: frozenset[str] = frozenset(
    {
        "alignment-baseline", "baseline-shift", "clip", "clip-path", "clip-rule", "color",
        "color-interpolation", "color-interpolation-filters", "color-rendering", "direction",
        "display", "dominant-baseline", "fill", "fill-opacity", "fill-rule", "filter",
        "flood-color", "flood-opacity", "font-family", "font-size", "font-size-adjust",
        "font-stretch", "font-style", "font-variant", "font-weight", "image-rendering",
        "isolation", "letter-spacing", "lighting-color", "marker-end", "marker-mid",
        "marker-start", "mask", "mask-type", "mix-blend-mode", "opacity", "overflow",
        "paint-order", "shape-rendering", "stop-color", "stop-opacity", "stroke",
        "stroke-dasharray", "stroke-dashoffset", "stroke-linecap", "stroke-linejoin",
        "stroke-miterlimit", "stroke-opacity", "stroke-width", "text-anchor",
        "text-decoration", "text-rendering", "transform", "transform-origin",
        "unicode-bidi", "vector-effect", "visibility", "white-space", "word-spacing",
        "writing-mode",
    }
)  # fmt: skip

CSS_PROPERTIES: frozenset[str] = _PRESENTATION | {"font", "transform-box", "d"}
"""Properties kept in ``style`` attributes and ``<style>`` sheets."""

ATTRIBUTES: frozenset[str] = _PRESENTATION | frozenset(
    {
        # core
        "id", "class", "style", "lang",
        # geometry and viewports
        "x", "y", "x1", "y1", "x2", "y2", "cx", "cy", "r", "rx", "ry", "fx", "fy", "fr",
        "d", "points", "width", "height", "viewBox", "preserveAspectRatio", "pathLength",
        # text
        "dx", "dy", "rotate", "textLength", "lengthAdjust", "startOffset", "method",
        "spacing", "side",
        # gradients, patterns, clips, masks, markers
        "gradientUnits", "gradientTransform", "spreadMethod", "offset", "patternUnits",
        "patternContentUnits", "patternTransform", "clipPathUnits", "maskUnits",
        "maskContentUnits", "markerWidth", "markerHeight", "markerUnits", "refX", "refY",
        "orient",
        # filters
        "filterUnits", "primitiveUnits", "in", "in2", "result", "stdDeviation", "edgeMode",
        "mode", "type", "values", "operator", "k1", "k2", "k3", "k4", "radius",
        "tableValues", "slope", "intercept", "amplitude", "exponent", "baseFrequency",
        "numOctaves", "seed", "stitchTiles", "order", "kernelMatrix", "divisor", "bias",
        "targetX", "targetY", "preserveAlpha", "kernelUnitLength", "surfaceScale",
        "diffuseConstant", "specularConstant", "specularExponent", "azimuth", "elevation",
        "z", "pointsAtX", "pointsAtY", "pointsAtZ", "limitingConeAngle", "scale",
        "xChannelSelector", "yChannelSelector",
    }
)  # fmt: skip
"""Attributes kept (no namespace). ``href`` and ``xml:space`` are handled apart."""

FUNCTIONS: frozenset[str] = frozenset(
    {
        "url", "rgb", "rgba", "hsl", "hsla", "hwb", "lab", "lch", "oklab", "oklch",
        "calc", "min", "max", "clamp", "var",
        "matrix", "translate", "translatex", "translatey", "scale", "scalex", "scaley",
        "rotate", "skewx", "skewy",
    }
)  # fmt: skip
"""Functions a value may call (lower case); ``url`` only as ``url(#id)``."""

# Starts only at a word boundary, so a long run of letters is scanned once (no ReDoS).
_FUNC_RE = re.compile(r"(?<![A-Za-z0-9_-])([A-Za-z_-][A-Za-z0-9_-]*)\s*\(")
_URL_FRAGMENT_RE = re.compile(r"""url\(\s*(['"]?)#[A-Za-z_][\w.:-]*\1\s*\)""", re.IGNORECASE)
_FRAGMENT_RE = re.compile(r"#[A-Za-z_][\w.:-]*")
_DATA_RASTER_RE = re.compile(
    r"data:image/(png|jpeg|jpg|gif|webp);base64,([A-Za-z0-9+/=\s]+)", re.IGNORECASE
)
_DECL_RE = re.compile(rb"<!\s*(DOCTYPE|ENTITY|ATTLIST|ELEMENT|NOTATION)", re.IGNORECASE)
_SELECTOR_RE = re.compile(r"""[\w\s.#,>+~:*\[\]="'()|^$-]+""")
_NUMBER_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")
_RASTER_MAGIC: dict[str, tuple[bytes, ...]] = {
    "png": (b"\x89PNG\r\n\x1a\n",),
    "jpeg": (b"\xff\xd8\xff",),
    "gif": (b"GIF87a", b"GIF89a"),
}


# ------------------------------------------------------------------ public API


def looks_like_svg(data: bytes) -> bool:
    """Whether ``data`` reads as XML markup that may be an SVG (not a raster)."""
    head = data[:4096]
    if head.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            text = head.decode("utf-16")
        except UnicodeDecodeError:
            return False
    else:
        text = head.removeprefix(b"\xef\xbb\xbf").decode("utf-8", errors="replace")
    text = text.lstrip()
    return text.startswith("<") and ("<svg" in text or text.startswith("<?xml"))


def sanitize_svg(data: bytes) -> bytes:
    """``data`` rewritten as a safe SVG (UTF-8), or :class:`SvgRefused`.

    See the module docstring for the rules. The result is deterministic and
    ``sanitize_svg(sanitize_svg(x)) == sanitize_svg(x)``.
    """
    if not data:
        raise SvgRefused("empty SVG")
    if len(data) > MAX_SVG_BYTES:
        raise SvgRefused(f"SVG exceeds {MAX_SVG_BYTES} bytes")
    if data.startswith(b"\x1f\x8b"):
        raise SvgRefused("compressed SVG (.svgz) is not accepted; send the plain SVG")
    if _DECL_RE.search(data):
        raise SvgRefused("SVG with a DOCTYPE or entity declaration is refused")
    root = _Builder().parse(data)
    _fix_root_size(root)
    by_id: dict[str, _Node] = {}
    xlink = False
    for node in _walk(root):
        for name, value in node.attrs:
            if name == "id" and value not in by_id:
                by_id[value] = node
            elif name == "xlink:href":
                xlink = True
    _check_expansion(root, by_id)
    out: list[str] = []
    _write(root, out, xlink=xlink)
    return "".join(out).encode("utf-8")


# ------------------------------------------------------------------ the tree


@dataclass(slots=True)
class _Node:
    tag: str
    attrs: list[tuple[str, str]]
    children: list[_Node | str] = field(default_factory=list["_Node | str"])


def _walk(root: _Node) -> list[_Node]:
    """Every element under ``root`` (itself included), document order."""
    found: list[_Node] = []
    stack = [root]
    while stack:
        node = stack.pop()
        found.append(node)
        stack.extend(reversed([c for c in node.children if isinstance(c, _Node)]))
    return found


class _Builder:
    """Expat handlers that build the kept tree, dropping what is not allowed."""

    def __init__(self) -> None:
        self.root: _Node | None = None
        self.stack: list[_Node] = []
        self.skipping = 0
        self.depth = 0
        self.count = 0

    def parse(self, data: bytes) -> _Node:
        parser = expat.ParserCreate(namespace_separator=" ")
        parser.ordered_attributes = True
        parser.buffer_text = True
        parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
        parser.StartDoctypeDeclHandler = self._refuse_declaration
        parser.EntityDeclHandler = self._refuse_declaration
        parser.UnparsedEntityDeclHandler = self._refuse_declaration
        parser.NotationDeclHandler = self._refuse_declaration
        parser.ExternalEntityRefHandler = self._refuse_declaration
        parser.StartElementHandler = self._start
        parser.EndElementHandler = self._end
        parser.CharacterDataHandler = self._text
        try:
            parser.Parse(data, True)
        except expat.ExpatError as exc:
            raise SvgRefused(f"not well-formed SVG: {expat.errors.messages[exc.code]}") from None
        if self.root is None:
            raise SvgRefused("no <svg> element")
        return self.root

    def _refuse_declaration(self, *args: object) -> int:
        del args
        raise SvgRefused("SVG with a DOCTYPE or entity declaration is refused")

    def _start(self, name: str, attrs: list[str]) -> None:
        self.count += 1
        if self.count > MAX_SVG_ELEMENTS:
            raise SvgRefused(f"SVG has more than {MAX_SVG_ELEMENTS} elements")
        self.depth += 1
        if self.depth > MAX_SVG_DEPTH:
            raise SvgRefused(f"SVG nests elements more than {MAX_SVG_DEPTH} deep")
        if self.skipping:
            self.skipping += 1
            return
        ns, _, local = name.rpartition(" ")
        is_root = self.root is None
        if is_root and (ns not in ("", SVG_NS) or local != "svg"):
            raise SvgRefused("the root element must be <svg> in the SVG namespace")
        tag = UNWRAP.get(local, local)
        node = None
        if ns in ("", SVG_NS) and tag in ELEMENTS:
            pairs = list(zip(attrs[::2], attrs[1::2], strict=True))
            node = _element(tag, pairs)
        if node is None:
            self.skipping = 1
            return
        if is_root:
            self.root = node
        else:
            self.stack[-1].children.append(node)
        self.stack.append(node)

    def _end(self, name: str) -> None:
        del name
        self.depth -= 1
        if self.skipping:
            self.skipping -= 1
            return
        node = self.stack.pop()
        if node.tag == "style":
            sheet = clean_stylesheet("".join(c for c in node.children if isinstance(c, str)))
            node.children = [sheet] if sheet else []
            if not sheet and self.stack:
                siblings = self.stack[-1].children
                siblings[:] = [c for c in siblings if c is not node]

    def _text(self, text: str) -> None:
        if self.skipping or not self.stack:
            return
        node = self.stack[-1]
        if node.tag not in TEXT_ELEMENTS:
            return
        if node.children and isinstance(node.children[-1], str):
            node.children[-1] += text
        else:
            node.children.append(text)


# ------------------------------------------------------------------ attributes


def _element(tag: str, pairs: list[tuple[str, str]]) -> _Node | None:
    """The kept element, or ``None`` when it must go (a bad or missing reference)."""
    kept: list[tuple[str, str]] = []
    href: str | None = None
    xlink_href: str | None = None
    for name, value in pairs:
        ns, _, local = name.rpartition(" ")
        if local == "href" and ns in ("", XLINK_NS):
            if ns:
                xlink_href = value
            else:
                href = value
            continue
        if ns == XML_NS and local == "space" and value in ("default", "preserve"):
            kept.append(("xml:space", value))
            continue
        if ns or local not in ATTRIBUTES:
            continue
        if local == "style":
            style = clean_style(value)
            if style:
                kept.append(("style", style))
            continue
        if safe_value(value):
            kept.append((local, value))
    target = href if href is not None else xlink_href
    if target is not None:
        target = target.strip()
        if tag in FRAGMENT_HREF and _FRAGMENT_RE.fullmatch(target):
            kept.append(("xlink:href", target))
        elif tag == "image" and (raster := clean_data_raster(target)) is not None:
            kept.append(("xlink:href", raster))
        elif tag in _HREF_REQUIRED:
            return None
    elif tag in _HREF_REQUIRED:
        return None
    return _Node(tag, kept)


def safe_value(value: str) -> bool:
    """Whether an attribute or CSS value can fetch nothing and run nothing."""
    if "\\" in value or "<" in value:
        return False
    for match in _FUNC_RE.finditer(value):
        name = match.group(1).lower()
        if name not in FUNCTIONS:
            return False
        if name == "url" and not _URL_FRAGMENT_RE.match(value, match.start()):
            return False
    return True


def clean_style(value: str) -> str:
    """A ``style`` attribute with only allowed, safe declarations (maybe empty)."""
    decls: list[str] = []
    for chunk in value.split(";"):
        name, sep, val = chunk.partition(":")
        name = name.strip().lower()
        val = val.strip()
        if sep and val and name in CSS_PROPERTIES and safe_value(val):
            decls.append(f"{name}:{val}")
    return ";".join(decls)


def clean_stylesheet(text: str) -> str:
    """A ``<style>`` sheet rewritten from its safe rules, or ``""`` to drop it."""
    text = _strip_comments(text)
    if "@" in text or "\\" in text or "<" in text or "/*" in text:
        return ""
    rules: list[str] = []
    pieces = text.split("}")
    if pieces[-1].strip():
        return ""  # text after the last rule: not a sheet we understand
    for piece in pieces[:-1]:
        selector, sep, body = piece.partition("{")
        selector = " ".join(selector.split())
        if not sep or "{" in body or not selector or not _SELECTOR_RE.fullmatch(selector):
            return ""
        decls = clean_style(body)
        if decls:
            rules.append(f"{selector}{{{decls}}}")
    return "".join(rules)


def _strip_comments(text: str) -> str:
    """``text`` without ``/* ... */`` comments; an unclosed one runs to the end."""
    out: list[str] = []
    pos = 0
    while (start := text.find("/*", pos)) != -1:
        out.append(text[pos:start])
        end = text.find("*/", start + 2)
        if end == -1:
            return "".join(out)
        pos = end + 2
    out.append(text[pos:])
    return "".join(out)


def clean_data_raster(href: str) -> str | None:
    """A ``data:image/...;base64`` URI whose bytes are that raster format, else ``None``."""
    match = _DATA_RASTER_RE.fullmatch(href)
    if match is None:
        return None
    fmt = match.group(1).lower()
    fmt = "jpeg" if fmt == "jpg" else fmt
    payload = "".join(match.group(2).split())
    try:
        raw = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        return None
    if fmt == "webp":
        ok = len(raw) >= 12 and raw.startswith(b"RIFF") and raw[8:12] == b"WEBP"
    else:
        ok = raw.startswith(_RASTER_MAGIC[fmt])
    return f"data:image/{fmt};base64,{payload}" if ok else None


# ------------------------------------------------------------------ root, limits


def _fix_root_size(root: _Node) -> None:
    """Give the root a ``width`` and ``height`` in px.

    An absolute unit (``pt``, ``mm``...) becomes px at CSS's fixed ratio, the
    same size: every renderer then agrees on it (resvg reads ``pt`` as 0 px).
    Missing, a percentage or a relative unit: the ``viewBox`` size, else
    300 x 150 (a browser's default).
    """
    attrs = dict(root.attrs)
    numbers = _NUMBER_RE.findall(attrs.get("viewBox", ""))
    box = [float(n) for n in numbers] if len(numbers) == 4 else None
    if box is not None and (box[2] <= 0 or box[3] <= 0):
        box = None
    fallback = {"width": "300", "height": "150"}
    if box is not None:
        fallback = {"width": _num(box[2]), "height": _num(box[3])}
    for name in ("width", "height"):
        size = _px(attrs.get(name, "")) or fallback[name]
        if name in attrs:
            root.attrs = [(k, size if k == name else v) for k, v in root.attrs]
        else:
            root.attrs.append((name, size))


_LENGTH_RE = re.compile(r"([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*([a-zA-Z]*)")
_PX_PER_UNIT = {
    "": 1.0, "px": 1.0, "pt": 96 / 72, "pc": 16.0, "in": 96.0,
    "cm": 96 / 2.54, "mm": 96 / 25.4, "q": 96 / 101.6,
}  # fmt: skip


def _px(value: str) -> str | None:
    """An absolute, positive length as a px number, else ``None``."""
    match = _LENGTH_RE.fullmatch(value.strip())
    if match is None:
        return None
    factor = _PX_PER_UNIT.get(match.group(2).lower())
    number = float(match.group(1))
    if factor is None or number <= 0:
        return None
    return _num(number * factor)


def _num(value: float) -> str:
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return text or "0"


def _check_expansion(root: _Node, by_id: dict[str, _Node]) -> None:
    """Refuse ``<use>`` loops and pictures that expand past ``MAX_USE_EXPANSION``."""
    cost: dict[int, int] = {}
    entered: set[int] = set()
    stack: list[tuple[_Node, bool]] = [(root, False)]
    while stack:
        node, done = stack.pop()
        key = id(node)
        edges = _edges(node, by_id)
        if done:
            total = 1 + sum(cost[id(e)] for e in edges)
            if total > MAX_USE_EXPANSION:
                raise SvgRefused(
                    f"SVG expands to more than {MAX_USE_EXPANSION} elements through <use>"
                )
            cost[key] = total
            continue
        if key in cost:
            continue
        if key in entered:
            raise SvgRefused("SVG <use> references form a loop")
        entered.add(key)
        stack.append((node, True))
        stack.extend((e, False) for e in edges if id(e) not in cost)


def _edges(node: _Node, by_id: dict[str, _Node]) -> list[_Node]:
    edges = [c for c in node.children if isinstance(c, _Node)]
    if node.tag == "use":
        for name, value in node.attrs:
            if name == "xlink:href" and (target := by_id.get(value[1:])) is not None:
                edges.append(target)
    return edges


# ------------------------------------------------------------------ output


def _attr(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("\t", "&#9;")
        .replace("\n", "&#10;")
        .replace("\r", "&#13;")
    )


def _chars(value: str) -> str:
    return value.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _write(node: _Node, out: list[str], *, xlink: bool = False, root: bool = True) -> None:
    out.append(f"<{node.tag}")
    if root:
        out.append(f' xmlns="{SVG_NS}"')
        if xlink:
            out.append(f' xmlns:xlink="{XLINK_NS}"')
    for name, value in node.attrs:
        out.append(f' {name}="{_attr(value)}"')
    if not node.children:
        out.append("/>")
        return
    out.append(">")
    for child in node.children:
        if isinstance(child, str):
            out.append(_chars(child))
        else:
            _write(child, out, root=False)
    out.append(f"</{node.tag}>")
