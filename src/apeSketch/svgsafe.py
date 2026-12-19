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
  ``MAX_SVG_DEPTH``;
- references that loop, or that expand to more than ``MAX_USE_EXPANSION`` drawn
  elements: every ``<use>``, every ``url(#id)`` to a pattern, marker, mask,
  clip path or filter (``fill``, ``stroke``, ``marker-*``, ``clip-path``,
  ``mask``, ``filter``, from an attribute, a ``style`` or a ``<style>`` sheet)
  and every pattern or gradient ``href`` counts. A ``fill`` / ``stroke`` /
  marker reference costs the target once per element under it (they are
  inherited), ``marker-mid`` once per vertex. Patterns and markers drawn
  inside one another more than ``MAX_PAINT_NESTING`` deep are refused too;
- more than ``MAX_FILTER_PRIMITIVES`` filter primitives, or more than
  ``MAX_FILTER_WORK`` once every reference is expanded.

Expensive numbers are capped, not refused: ``feTurbulence numOctaves`` at
``MAX_TURBULENCE_OCTAVES``, ``feMorphology radius`` at ``MAX_MORPHOLOGY_RADIUS``,
``stdDeviation`` at ``MAX_BLUR_DEVIATION``; an ``feConvolveMatrix`` of an
``order`` above ``MAX_CONVOLVE_ORDER`` is removed.

Removed (the element and everything inside it): every element not on
``ELEMENTS``, so ``<script>``, ``<foreignObject>``, ``<iframe>``, ``<embed>``,
``<object>``, ``<animate>``, ``<set>``, ``<animateMotion>``,
``<animateTransform>``, ``<feImage>``, ``<metadata>`` and anything outside the
SVG namespace (editor data, XHTML). ``<a>`` and ``<switch>`` become ``<g>``,
keeping their children. Comments and processing instructions go too.

Removed (the attribute): every attribute not on ``ATTRIBUTES``, so every
``on*`` handler; any value with a backslash (a CSS escape can spell ``url``),
a function other than those on ``FUNCTIONS``, or a ``url(...)`` that is not
``url(#id)``; a geometry, transform, stroke, filter or path-data value
holding a number that is not finite or is larger than ``MAX_SVG_NUMBER``
(``NUMERIC``), and a ``viewBox`` narrower or lower than ``MIN_SVG_VIEWBOX``.
``style`` keeps only the declarations whose property is on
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
"""Elements drawn once every ``<use>`` and every pattern, marker, mask, clip path
and filter reference is expanded (a "use bomb" or nested patterns multiply)."""
MAX_PAINT_NESTING = 2
"""Patterns or markers drawn inside one another (a pattern in a pattern is 2)."""
MAX_FILTER_PRIMITIVES = 200
"""Filter primitives (``feBlend``, ``feGaussianBlur``...) in the document."""
MAX_FILTER_WORK = 1_000
"""Filter primitives run once every reference is expanded."""
MAX_TURBULENCE_OCTAVES = 4
"""``feTurbulence numOctaves`` above this is lowered to it (cost grows with each)."""
MAX_MORPHOLOGY_RADIUS = 10.0
"""``feMorphology radius`` above this is lowered to it (cost grows with its square)."""
MAX_BLUR_DEVIATION = 100.0
"""``stdDeviation`` above this is lowered to it."""
MAX_CONVOLVE_ORDER = 5
"""An ``feConvolveMatrix`` with a larger ``order`` is removed."""
MAX_SVG_NUMBER = 1e9
"""Largest magnitude a number in a ``NUMERIC`` value may have (no renderer
overflows on it); a value with a bigger or non-finite one is dropped."""
MIN_SVG_VIEWBOX = 1e-4
"""Smallest positive ``viewBox`` width or height (a smaller one is dropped: its
scale would overflow)."""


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

NUMERIC: frozenset[str] = frozenset(
    {
        "x", "y", "x1", "y1", "x2", "y2", "cx", "cy", "r", "rx", "ry", "fx", "fy", "fr",
        "d", "points", "width", "height", "viewBox", "pathLength", "dx", "dy", "rotate",
        "textLength", "startOffset", "markerWidth", "markerHeight", "refX", "refY",
        "offset", "opacity", "fill-opacity", "stroke-opacity", "stop-opacity",
        "flood-opacity", "stroke-width", "stroke-miterlimit", "stroke-dasharray",
        "stroke-dashoffset", "transform", "transform-origin", "gradientTransform",
        "patternTransform", "font-size", "letter-spacing", "word-spacing", "baseline-shift",
        "stdDeviation", "radius", "k1", "k2", "k3", "k4", "baseFrequency", "numOctaves",
        "seed", "order", "kernelMatrix", "divisor", "bias", "targetX", "targetY",
        "kernelUnitLength", "surfaceScale", "diffuseConstant", "specularConstant",
        "specularExponent", "azimuth", "elevation", "z", "pointsAtX", "pointsAtY",
        "pointsAtZ", "limitingConeAngle", "scale", "amplitude", "exponent", "slope",
        "intercept", "tableValues", "values",
    }
)  # fmt: skip
"""Attributes and properties whose numbers must be finite and at most
``MAX_SVG_NUMBER`` (none of them holds a colour, so ``#1e999`` is never read)."""

_FILTER_CAPS: dict[str, tuple[str, float]] = {
    "feTurbulence": ("numOctaves", MAX_TURBULENCE_OCTAVES),
    "feMorphology": ("radius", MAX_MORPHOLOGY_RADIUS),
    "feGaussianBlur": ("stdDeviation", MAX_BLUR_DEVIATION),
    "feDropShadow": ("stdDeviation", MAX_BLUR_DEVIATION),
}
_FILTER_PRIMITIVES: frozenset[str] = frozenset(
    tag for tag in ELEMENTS if tag.startswith("fe")
) - {"feFuncA", "feFuncB", "feFuncG", "feFuncR", "feMergeNode", "feDistantLight",
     "fePointLight", "feSpotLight"}  # fmt: skip
_REF_PROPS: frozenset[str] = frozenset(
    {"fill", "stroke", "marker-start", "marker-mid", "marker-end", "clip-path", "mask", "filter"}
)
_INHERITED_REFS: frozenset[str] = frozenset({"fill", "stroke", "marker-start", "marker-end"})
_CONTENT_SERVERS: frozenset[str] = frozenset({"pattern", "marker", "mask", "clipPath", "filter"})
"""Elements whose content is drawn again for every element that references them."""
_NESTING_SERVERS: frozenset[str] = frozenset({"pattern", "marker"})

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
_URL_ID_RE = re.compile(r"""url\(\s*['"]?#([A-Za-z_][\w.:-]*)""")
_SUBJECT_SPLIT_RE = re.compile(r"[\s>+~]+")
_PSEUDO_RE = re.compile(r"::?[\w-]+(?:\([^)]*\))?")
_COMPOUND_RE = re.compile(r"(\*|[A-Za-z][\w-]*)?((?:[.#][\w-]+)*)")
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
    nodes = _walk(root)
    for node in nodes:
        for name, value in node.attrs:
            if name == "id" and value not in by_id:
                by_id[value] = node
            elif name == "xlink:href":
                xlink = True
    primitives = sum(1 for node in nodes if node.tag in _FILTER_PRIMITIVES)
    if primitives > MAX_FILTER_PRIMITIVES:
        raise SvgRefused(f"SVG has more than {MAX_FILTER_PRIMITIVES} filter primitives")
    _check_expansion(root, by_id, _SheetRefs(nodes, by_id))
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
        if local in NUMERIC and not numbers_ok(value):
            continue
        if local == "viewBox" and not _viewbox_ok(value):
            continue
        if safe_value(value):
            kept.append((local, value))
    if tag in _FILTER_CAPS:
        capped, limit = _FILTER_CAPS[tag]
        kept = [(k, _cap(v, limit) if k == capped else v) for k, v in kept]
    if tag == "feConvolveMatrix":
        orders = [float(n) for k, v in kept if k == "order" for n in _NUMBER_RE.findall(v)]
        if any(n > MAX_CONVOLVE_ORDER for n in orders):
            return None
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


def numbers_ok(value: str) -> bool:
    """Whether every number in ``value`` is finite and at most ``MAX_SVG_NUMBER``."""
    # "not <=" so NaN fails too; float() of a too-long exponent is inf, never an error.
    return all(abs(float(n)) <= MAX_SVG_NUMBER for n in _NUMBER_RE.findall(value))


def _viewbox_ok(value: str) -> bool:
    numbers = [float(n) for n in _NUMBER_RE.findall(value)]
    return len(numbers) != 4 or not any(0 < v < MIN_SVG_VIEWBOX for v in numbers[2:])


def _cap(value: str, limit: float) -> str:
    """``value``'s numbers, each lowered to ``limit`` (``value`` itself when none is above)."""
    numbers = [float(n) for n in _NUMBER_RE.findall(value)]
    if all(n <= limit for n in numbers):
        return value
    return " ".join(_num(min(n, limit)) for n in numbers)


def clean_style(value: str) -> str:
    """A ``style`` attribute with only allowed, safe declarations (maybe empty)."""
    decls: list[str] = []
    for chunk in value.split(";"):
        name, sep, val = chunk.partition(":")
        name = name.strip().lower()
        val = val.strip()
        if (
            sep
            and val
            and name in CSS_PROPERTIES
            and safe_value(val)
            and (name not in NUMERIC or numbers_ok(val))
        ):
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
    if factor is None or not 0 < number <= MAX_SVG_NUMBER:
        return None
    size = _num(number * factor)
    return None if size == "0" else size  # too small to show as a 4-decimal px size


def _num(value: float) -> str:
    text = f"{value:.4f}".rstrip("0").rstrip(".")
    return text or "0"


class _SheetRefs:
    """The ``url(#id)`` references of the document's ``<style>`` sheets, by what
    they select.

    A selector is read by its subject's id, else its first class, else its tag;
    the rest of it is ignored, so a rule may be taken to reach more elements
    than it does, never fewer. Only references to an element of
    ``_CONTENT_SERVERS`` are kept (the others cost nothing to expand).
    """

    def __init__(self, nodes: list[_Node], by_id: dict[str, _Node]) -> None:
        self.by_key: dict[tuple[str, str], set[tuple[str, int]]] = {}
        self.nodes: dict[int, _Node] = {}
        for node in nodes:
            if node.tag != "style":
                continue
            sheet = "".join(c for c in node.children if isinstance(c, str))
            for rule in sheet.split("}")[:-1]:
                selectors, _, body = rule.partition("{")
                refs = [
                    (prop, target)
                    for prop, ref in _decl_refs(body)
                    if (target := by_id.get(ref)) is not None and target.tag in _CONTENT_SERVERS
                ]
                if not refs:
                    continue
                for selector in selectors.split(","):
                    slot = self.by_key.setdefault(_selector_key(selector), set())
                    for prop, target in refs:
                        self.nodes[id(target)] = target
                        slot.add((prop, id(target)))

    def refs(self, node: _Node) -> list[tuple[str, _Node]]:
        """``(property, target)`` for every sheet reference that may reach ``node``."""
        if not self.by_key:
            return []
        keys = [("*", ""), ("tag", node.tag)]
        for name, value in node.attrs:
            if name == "id":
                keys.append(("id", value))
            elif name == "class":
                keys.extend(("class", c) for c in value.split())
        found: set[tuple[str, int]] = set()
        for key in keys:
            found |= self.by_key.get(key, set())
        return [(prop, self.nodes[target]) for prop, target in sorted(found)]


def _selector_key(selector: str) -> tuple[str, str]:
    parts = _SUBJECT_SPLIT_RE.split(selector.strip())
    subject = _PSEUDO_RE.sub("", parts[-1] if parts else "")
    match = _COMPOUND_RE.fullmatch(subject)
    if match is None:
        return ("*", "")  # an attribute selector or anything else: every element
    tag, rest = match.group(1), match.group(2)
    if ids := re.findall(r"#([\w-]+)", rest):
        return ("id", ids[0])
    if classes := re.findall(r"\.([\w-]+)", rest):
        return ("class", classes[0])
    if tag and tag != "*":
        return ("tag", tag)
    return ("*", "")


def _decl_refs(body: str) -> list[tuple[str, str]]:
    """``(property, id)`` for each ``url(#id)`` of a reference property in ``body``."""
    refs: list[tuple[str, str]] = []
    for decl in body.split(";"):
        prop, _, value = decl.partition(":")
        prop = prop.strip()
        if prop in _REF_PROPS:
            refs.extend((prop, ref) for ref in _URL_ID_RE.findall(value))
    return refs


@dataclass(slots=True)
class _Edges:
    content: list[_Node]  # children, the <use> target, the href'd pattern or gradient
    each_element: list[_Node]  # fill, stroke, marker-start / -end: once per element
    each_vertex: list[_Node]  # marker-mid: once per vertex
    once: list[_Node]  # clip-path, mask, filter: once

    def all(self) -> list[_Node]:
        return [*self.content, *self.each_element, *self.each_vertex, *self.once]


@dataclass(slots=True)
class _Cost:
    drawn: int  # elements drawn, every reference expanded
    elements: int  # elements under it (itself included), <use> expanded
    vertices: int  # path, line and polygon vertices under it, at most
    filters: int  # filter primitives run
    nesting: int  # patterns / markers drawn inside one another


def _check_expansion(root: _Node, by_id: dict[str, _Node], sheet: _SheetRefs) -> None:
    """Refuse reference loops and pictures that expand past the limits."""
    costs: dict[int, _Cost] = {}
    pending: dict[int, _Edges] = {}
    edge_count = 0
    stack: list[tuple[_Node, bool]] = [(root, False)]
    while stack:
        node, done = stack.pop()
        key = id(node)
        if done:
            cost = _cost(node, pending.pop(key), costs)
            if cost.drawn > MAX_USE_EXPANSION:
                raise SvgRefused(
                    f"SVG expands to more than {MAX_USE_EXPANSION} elements through "
                    "<use> and pattern, marker, mask, clip or filter references"
                )
            if cost.filters > MAX_FILTER_WORK:
                raise SvgRefused(
                    f"SVG runs more than {MAX_FILTER_WORK} filter primitives once expanded"
                )
            if cost.nesting > MAX_PAINT_NESTING:
                raise SvgRefused(
                    f"SVG nests patterns or markers more than {MAX_PAINT_NESTING} deep"
                )
            costs[key] = cost
            continue
        if key in costs:
            continue
        if key in pending:
            raise SvgRefused("SVG references form a loop")
        edges = _edges(node, by_id, sheet)
        pending[key] = edges
        targets = edges.all()
        # Each edge draws at least one element: their count is bounded by the same limit.
        edge_count += len(targets)
        if edge_count > MAX_USE_EXPANSION:
            raise SvgRefused(
                f"SVG expands to more than {MAX_USE_EXPANSION} elements through references"
            )
        stack.append((node, True))
        stack.extend((t, False) for t in targets if id(t) not in costs)


def _cost(node: _Node, edges: _Edges, costs: dict[int, _Cost]) -> _Cost:
    content = [costs[id(t)] for t in edges.content]
    elements = 1 + sum(c.elements for c in content)
    vertices = _vertices(node) + sum(c.vertices for c in content)
    drawn = 1 + sum(c.drawn for c in content)
    filters = sum(c.filters for c in content)
    if node.tag == "filter":
        filters += sum(1 for c in node.children if isinstance(c, _Node))
    nesting = max((c.nesting for c in content), default=0)
    for targets, times in (
        (edges.each_element, elements),
        (edges.each_vertex, max(1, vertices)),
        (edges.once, 1),
    ):
        for target in targets:
            ref = costs[id(target)]
            drawn += times * ref.drawn
            filters += times * ref.filters
            nesting = max(nesting, ref.nesting + (target.tag in _NESTING_SERVERS))
    return _Cost(drawn, elements, vertices, filters, nesting)


def _vertices(node: _Node) -> int:
    if node.tag == "line":
        return 2
    if node.tag not in ("path", "polyline", "polygon"):
        return 0
    data = next((v for k, v in node.attrs if k in ("d", "points")), "")
    count = len(_NUMBER_RE.findall(data))  # a vertex has at least one number
    return count if node.tag == "path" else count // 2


def _edges(node: _Node, by_id: dict[str, _Node], sheet: _SheetRefs) -> _Edges:
    edges = _Edges([c for c in node.children if isinstance(c, _Node)], [], [], [])
    named: list[tuple[str, str]] = []
    for name, value in node.attrs:
        if name == "xlink:href" and node.tag in FRAGMENT_HREF and node.tag != "textPath":
            if (target := by_id.get(value[1:])) is not None:
                edges.content.append(target)
        elif name == "style":
            named.extend(_decl_refs(value))
        elif name in _REF_PROPS:
            named.extend((name, ref) for ref in _URL_ID_RE.findall(value))
    refs = [(prop, t) for prop, ref in named if (t := by_id.get(ref)) is not None]
    refs.extend(sheet.refs(node))
    for prop, target in refs:
        if target.tag not in _CONTENT_SERVERS:
            continue  # a gradient, or nothing a renderer would draw
        if prop == "marker-mid":
            edges.each_vertex.append(target)
        elif prop in _INHERITED_REFS:
            edges.each_element.append(target)
        else:
            edges.once.append(target)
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
