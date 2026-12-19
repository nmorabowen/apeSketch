"""Typst math rendered on the host: one renderer for the board, the layout and export.

ADR 0016 amendment A1, spec item 11. A math source is Typst math, the text
between the dollars of ``$ ... $`` without them. :func:`render` turns a source
at a font size into a vector SVG (glyph outlines, no ``<text>``), sanitised by
``svgsafe.sanitize_svg`` and identified by the hash of those bytes, as the
asset store would name it (``assets.asset_id_for``), with its size and
**baseline**:

``width``, ``height``
    The SVG's size in page px. The page is sized to the equation's frame; one
    Typst point is one board px, so a source at ``font_size`` 28 has the size
    of 28 px text.
``baseline``
    Distance from the top of the SVG down to the equation's baseline. Typst
    lays the equation out inline (``math.equation(block: false)``), in a line
    whose text top and bottom edges are the glyph bounds, so the line, and the
    page, is exactly the equation's frame. A second page lays out the same
    frame, hidden, after a zero-width box ``STRUT`` points tall sitting on the
    baseline: that line is ``STRUT`` above the baseline (the box is taller than
    anything in the equation) plus the equation's descent below it, so its
    height minus ``STRUT`` is the descent, and ``height - descent`` is the
    baseline. One compile gives both pages; no query, no second document.

Inline math (``TextRun.math``) is drawn in text style (``math.inline``), a
display equation (the ``equation`` kind) in display style (``math.display``):
big operators with limits above and below, full-size fractions.

**Sources are math only.** :func:`check_source` refuses, before Typst sees
it, anything that could leave math mode or reach outside it:

- ``#`` outside a string (code mode: ``#read``, ``#import``, ``#image``...);
- ``$`` outside a string (it would end the equation and open markup);
- the identifier ``std`` (the one name in math scope that reaches the whole
  standard library: ``std.read``, ``std.eval``, ``std.image``...);
- comments (``//``, ``/*``: a comment can hide a quote from this scanner) and
  backticks (raw text);
- control characters other than newline and tab, and more than
  ``MAX_SOURCE_CHARS`` characters.

A backslash escapes the next character (``\\$`` is a dollar sign, ``\\#`` a hash
sign), as in Typst; strings (``"..."``) are text and may hold anything.
Typst's own limits bound the rest: its parser refuses nesting past its maximum
depth, and with no code there are no loops. Defence in depth: the compiler's
project root and package folders are an empty temporary folder, so a file or
package path names nothing, and only Typst's bundled fonts are loaded (no
system fonts: every machine renders alike). A compile runs in a worker thread
(Typst releases the GIL) and is abandoned after ``RENDER_TIMEOUT`` seconds; a
picture wider or taller than ``MAX_SIDE`` px, or an SVG over
``MAX_SVG_BYTES``, is refused.

Without the ``[math]`` extra (``typst``, Apache-2.0) :func:`available` is
false, :func:`render` raises :class:`MathUnavailableError` and
:func:`metrics` returns ``None``: math ops are refused (``UNAVAILABLE``) and
existing math draws as its source text.

Renders are cached by ``(source, font_size, color, display)``: the compiler
stays warm (Typst memoises layout across compiles) and a repeated render is a
dict lookup.
"""

from __future__ import annotations

import importlib
import re
import tempfile
import threading
from collections import OrderedDict
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass
from typing import Any, Final, cast

from apeSketch.assets import asset_id_for
from apeSketch.errors import DocumentError, RenderUnavailableError
from apeSketch.svgsafe import SVG_MIME, sanitize_svg

MAX_SOURCE_CHARS: Final = 2000
"""Longest math source, in characters."""

MIN_FONT_SIZE: Final = 1.0
MAX_FONT_SIZE: Final = 400.0
"""The font sizes a source may be rendered at, in px."""

MAX_SIDE: Final = 8000.0
"""Widest or tallest rendered equation, in px."""

MAX_SVG_BYTES: Final = 2 * 1024 * 1024
"""Largest SVG a render may produce."""

RENDER_TIMEOUT: Final = 5.0
"""Seconds a compile may take before the render is refused."""

STRUT: Final = 100_000.0
"""Height in pt of the zero-width box the baseline page measures against."""

CACHE_SIZE: Final = 512
"""Renders kept in memory."""

DEFAULT_COLOR: Final = "#111111"

EXTRA_HINT: Final = "math needs the [math] extra (pip install 'apeSketch[math]', the typst package)"


class MathUnavailableError(RenderUnavailableError):
    """Math was asked for and the ``[math]`` extra (``typst``) is not installed."""


class _TransientError(Exception):
    """The renderer was busy or ran out of time: not the source's fault, not cached."""


class MathSourceError(DocumentError):
    """A math source was refused: not math only, or Typst could not compile it."""


# --------------------------------------------------------------------- the source

_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_FORBIDDEN_IDENTS: Final = frozenset({"std"})


def check_source(source: object) -> str:
    """``source`` if it is a math-only Typst source, else :class:`MathSourceError`.

    The rules are in the module docstring. Leading and trailing whitespace is
    kept as given (it does not change the render).
    """
    if not isinstance(source, str):
        raise MathSourceError("math source must be a string")
    if not source.strip():
        raise MathSourceError("math source is empty")
    if len(source) > MAX_SOURCE_CHARS:
        raise MathSourceError(f"math source exceeds {MAX_SOURCE_CHARS} characters")
    i = 0
    n = len(source)
    in_string = False
    while i < n:
        ch = source[i]
        if ord(ch) < 32 and ch not in "\n\t":
            raise MathSourceError(f"math source has a control character (U+{ord(ch):04X})")
        if ch == "\\":
            i += 2  # an escape: the next character is literal
            continue
        if in_string:
            if ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
        elif ch == "#":
            raise MathSourceError("math source may not use code (#): write math only")
        elif ch == "$":
            raise MathSourceError(r"math source may not hold a bare $ (write \$ for a dollar sign)")
        elif ch == "`":
            raise MathSourceError("math source may not hold raw text (`)")
        elif ch == "/" and i + 1 < n and source[i + 1] in "/*":
            raise MathSourceError("math source may not hold comments (// or /*)")
        elif ch.isalpha() or ch == "_":
            match = _IDENT_RE.match(source, i)
            if match is not None:
                if match.group(0) in _FORBIDDEN_IDENTS:
                    raise MathSourceError(
                        f"math source may not use {match.group(0)!r} (the standard library)"
                    )
                i = match.end()
                continue
        i += 1
    if in_string:
        raise MathSourceError("math source has an unclosed string")
    return source


# ---------------------------------------------------------------------- colours

_HEX_RE = re.compile(r"#([0-9a-fA-F]{3,4}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})")
_RGB_RE = re.compile(r"rgba?\(\s*([^)]*)\)", re.IGNORECASE)
_NAMED: Final = {
    "black": "#000000", "white": "#ffffff", "red": "#ff0000", "green": "#008000",
    "blue": "#0000ff", "yellow": "#ffff00", "orange": "#ffa500", "purple": "#800080",
    "gray": "#808080", "grey": "#808080", "brown": "#a52a2a", "navy": "#000080",
    "teal": "#008080", "maroon": "#800000", "olive": "#808000", "silver": "#c0c0c0",
    "lime": "#00ff00", "aqua": "#00ffff", "cyan": "#00ffff", "fuchsia": "#ff00ff",
    "magenta": "#ff00ff", "darkred": "#8b0000", "darkblue": "#00008b",
    "darkgreen": "#006400", "crimson": "#dc143c",
}  # fmt: skip


def typst_color(value: str | None) -> str:
    """A run or equation colour as ``#rrggbb`` / ``#rrggbbaa`` for Typst's ``rgb``.

    ``#hex`` (3, 4, 6 or 8 digits), ``rgb()`` / ``rgba()`` of numbers or
    percentages, or a common CSS colour name; anything else is the default
    text colour.
    """
    text = (value or "").strip()
    match = _HEX_RE.fullmatch(text)
    if match is not None:
        digits = match.group(1).lower()
        if len(digits) in (3, 4):
            digits = "".join(ch * 2 for ch in digits)
        return "#" + digits
    match = _RGB_RE.fullmatch(text)
    if match is not None:
        parts = [p for p in re.split(r"[\s,/]+", match.group(1).strip()) if p]
        if len(parts) in (3, 4):
            try:
                channels = [_channel(p) for p in parts[:3]]
                alpha = _alpha(parts[3]) if len(parts) == 4 else 255
            except ValueError:
                return DEFAULT_COLOR
            out = "#" + "".join(f"{c:02x}" for c in channels)
            return out if alpha == 255 else out + f"{alpha:02x}"
    return _NAMED.get(text.lower(), DEFAULT_COLOR)


def _channel(part: str) -> int:
    value = float(part[:-1]) * 2.55 if part.endswith("%") else float(part)
    return max(0, min(255, round(value)))


def _alpha(part: str) -> int:
    value = float(part[:-1]) / 100 if part.endswith("%") else float(part)
    return max(0, min(255, round(value * 255)))


# ------------------------------------------------------------------------ render


@dataclass(frozen=True, slots=True)
class MathRender:
    """One rendered source: its sanitised SVG, the SVG's asset id, size and baseline (px)."""

    source: str
    font_size: float
    color: str
    display: bool
    width: float
    height: float
    baseline: float
    svg: bytes
    asset_id: str

    def metrics(self) -> dict[str, Any]:
        """``{asset_id, width, height, baseline}``: what the board needs to lay out and draw it."""
        return {
            "asset_id": self.asset_id,
            "width": self.width,
            "height": self.height,
            "baseline": self.baseline,
        }


def js_number(value: float) -> str:
    """``value`` as JavaScript's ``String(number)`` writes it (``28``, ``21.5``)."""
    number = float(value)
    if number.is_integer() and abs(number) < 1e21:
        return str(int(number))
    return repr(number)


def math_key(source: str, font_size: float, color: str | None, display: bool = False) -> str:
    """The key the board (``textwrap.js`` ``mathKey``) and the host file a render under."""
    style = "display" if display else "inline"
    return f"{style}|{js_number(font_size)}|{color or ''}|{source}"


def check_font_size(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MathSourceError("math font_size must be a number")
    try:
        size = float(value)
    except OverflowError:  # a JSON integer past the range of a float
        size = float("inf")
    if not MIN_FONT_SIZE <= size <= MAX_FONT_SIZE:
        raise MathSourceError(
            f"math font_size must be between {MIN_FONT_SIZE:g} and {MAX_FONT_SIZE:g}"
        )
    return size


_VIEWBOX_RE = re.compile(
    rb'viewBox="\s*([-+0-9.eE]+)[\s,]+([-+0-9.eE]+)[\s,]+([-+0-9.eE]+)[\s,]+([-+0-9.eE]+)\s*"'
)
_ROOT_SIZE_RE = re.compile(rb'\s(width|height)="[^"]*"')


class _Renderer:
    """The warm Typst compiler, its worker thread and the render cache."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._compile_lock = threading.Lock()
        self._cache: OrderedDict[tuple[str, float, str, bool], MathRender] = OrderedDict()
        self._errors: OrderedDict[tuple[str, float, bool], str] = OrderedDict()
        self._compiler: Any = None
        self._typst: Any = None
        self._missing = False
        self._pool: ThreadPoolExecutor | None = None
        self._root: tempfile.TemporaryDirectory[str] | None = None

    def available(self) -> bool:
        return self._load() is not None

    def _load(self) -> Any:
        if self._compiler is not None:
            return self._compiler
        if self._missing:
            return None
        with self._lock:
            if self._compiler is not None or self._missing:
                return self._compiler
            try:
                typst: Any = importlib.import_module("typst")  # the [math] extra
            except ImportError:
                self._missing = True
                return None
            # An empty folder is the project root and the package folders: a
            # path in a source names nothing (sources cannot reach them anyway).
            self._root = tempfile.TemporaryDirectory(prefix="apesketch-math-")
            fonts: Any = typst.Fonts(include_system_fonts=False, include_embedded_fonts=True)
            self._typst = typst
            self._compiler = typst.Compiler(
                root=self._root.name,
                font_paths=fonts,
                ignore_system_fonts=True,
                package_path=self._root.name,
                package_cache_path=self._root.name,
            )
            self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="apesketch-math")
            return self._compiler

    def render(self, source: str, font_size: float, color: str, display: bool) -> MathRender:
        check_source(source)
        size = check_font_size(font_size)
        hex_color = typst_color(color)
        key = (source, size, hex_color, display)
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None:
                self._cache.move_to_end(key)
                return hit
            failed = self._errors.get((source, size, display))
        if failed is not None:
            raise MathSourceError(failed)
        compiler = self._load()
        if compiler is None:
            raise MathUnavailableError(EXTRA_HINT)
        try:
            pages = self._compile(compiler, _document(source, size, hex_color, display))
        except _TransientError as exc:
            raise MathSourceError(str(exc)) from None
        except MathSourceError as exc:
            with self._lock:
                self._errors[(source, size, display)] = str(exc)
                while len(self._errors) > CACHE_SIZE:
                    self._errors.popitem(last=False)
            raise
        out = _measured(source, size, hex_color, display, pages)
        with self._lock:
            self._cache[key] = out
            while len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)
        return out

    def _compile(self, compiler: Any, document: bytes) -> list[bytes]:
        pool = self._pool
        assert pool is not None
        if not self._compile_lock.acquire(timeout=RENDER_TIMEOUT):
            raise _TransientError("the math renderer is busy; try again")
        released = False
        try:
            future = pool.submit(compiler.compile, input=document, format="svg")
            try:
                result = future.result(timeout=RENDER_TIMEOUT)
            except FutureTimeout:
                # Typst cannot be stopped from here: the lock stays held until
                # the abandoned compile ends, so the next render waits for it.
                future.add_done_callback(lambda _f: self._compile_lock.release())
                released = True
                raise _TransientError(
                    f"math source took longer than {RENDER_TIMEOUT:g} s to render"
                ) from None
            except self._typst.TypstError as exc:
                raise MathSourceError(_compiler_message(exc)) from None
        finally:
            if not released:
                self._compile_lock.release()
        if not isinstance(result, list) or len(result) != 2:  # pyright: ignore[reportUnknownArgumentType]
            raise MathSourceError("math source must be one equation")
        return [bytes(page) for page in result]  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]


def _compiler_message(exc: Exception) -> str:
    message = str(getattr(exc, "message", "") or exc).strip()
    raw_hints: list[Any] = list(getattr(exc, "hints", None) or [])
    hints = [str(h) for h in raw_hints]
    text = f"math source does not compile: {message}"
    if hints:
        text += " (hint: " + "; ".join(hints) + ")"
    return text


def _document(source: str, size: float, color: str, display: bool) -> bytes:
    style = "display" if display else "inline"
    # The source goes between the dollars of its own equation, a newline before
    # the closing one (a trailing comment cannot reach it; check_source refuses
    # comments anyway). Its body is then set in the chosen style, inline.
    return (
        "#set page(width: auto, height: auto, margin: 0pt, fill: none)\n"
        f'#set text(size: {size!r}pt, fill: rgb("{color}"), '
        'top-edge: "bounds", bottom-edge: "bounds")\n'
        f"#let apesketch-body = ${source}\n$.body\n"
        f"#let apesketch-math = math.equation(block: false, math.{style}(apesketch-body))\n"
        "#apesketch-math\n"
        "#pagebreak()\n"
        f"#box(width: 0pt, height: {STRUT!r}pt)#hide(apesketch-math)\n"
    ).encode()


def _viewbox(svg: bytes) -> tuple[float, float]:
    match = _VIEWBOX_RE.search(svg)
    if match is None:
        raise MathSourceError("the math render has no viewBox")
    return float(match.group(3)), float(match.group(4))


def _measured(
    source: str, size: float, color: str, display: bool, pages: list[bytes]
) -> MathRender:
    width, height = _viewbox(pages[0])
    _strut_w, strut_h = _viewbox(pages[1])
    if not (0 < width <= MAX_SIDE and 0 < height <= MAX_SIDE):
        raise MathSourceError(
            f"math renders {width:.0f} x {height:.0f} px, more than {MAX_SIDE:.0f} px a side"
        )
    if len(pages[0]) > MAX_SVG_BYTES:
        raise MathSourceError(f"math renders to more than {MAX_SVG_BYTES} bytes of SVG")
    descent = max(0.0, strut_h - STRUT)
    baseline = min(height, max(0.0, height - descent))
    # The root's size in px, one per Typst point (Typst writes pt).
    head_end = pages[0].index(b">")
    head = _ROOT_SIZE_RE.sub(b"", pages[0][:head_end])
    head += f' width="{width!r}" height="{height!r}"'.encode()
    svg = sanitize_svg(head + pages[0][head_end:])
    return MathRender(
        source=source,
        font_size=size,
        color=color,
        display=display,
        width=round(width, 4),
        height=round(height, 4),
        baseline=round(baseline, 4),
        svg=svg,
        asset_id=asset_id_for(svg),
    )


_RENDERER = _Renderer()


def available() -> bool:
    """Whether the ``[math]`` extra is installed (Typst can render)."""
    return _RENDERER.available()


def render(
    source: str, font_size: float, *, color: str | None = None, display: bool = False
) -> MathRender:
    """Render ``source`` (Typst math) at ``font_size`` px; cached.

    :class:`MathSourceError` for a refused source or one Typst cannot compile
    (the message carries the compiler's), :class:`MathUnavailableError`
    without the ``[math]`` extra.
    """
    return _RENDERER.render(source, float(font_size), color or DEFAULT_COLOR, bool(display))


def metrics(
    source: str, font_size: float, *, color: str | None = None, display: bool = False
) -> MathRender | None:
    """The render, or ``None`` when math is unavailable or the source fails.

    The layout uses this: ``None`` lays the source out as plain text, which is
    how it is then drawn.
    """
    try:
        return render(source, font_size, color=color, display=display)
    except DocumentError:
        return None


def require(source: str) -> None:
    """Refuse a source a math op carries: unavailable, not math only, or not compiling."""
    check_source(source)
    if not available():
        raise MathUnavailableError(EXTRA_HINT)
    render(source, 20.0)


def run_sources(value: object, depth: int = 0) -> list[str]:
    """The source of every inline-math run (``{"text", "math": true}``) in wire data.

    Walks dicts and lists of dicts (an op's ``blocks``, a connector's label),
    nothing else: a list of points is skipped at its first element.
    """
    found: list[str] = []
    if depth > 8:
        return found
    if isinstance(value, Mapping):
        entry: Mapping[str, object] = value  # pyright: ignore[reportUnknownVariableType]
        if entry.get("math") is True and isinstance(entry.get("text"), str):
            found.append(str(entry["text"]))
        for item in entry.values():
            if isinstance(item, (Mapping, list, tuple)):
                found.extend(run_sources(cast(object, item), depth + 1))
    elif isinstance(value, (list, tuple)):
        items: list[object] = list(value)  # pyright: ignore[reportUnknownArgumentType]
        if items and isinstance(items[0], (Mapping, list, tuple)):
            for item in items:
                found.extend(run_sources(item, depth + 1))
    return found


def require_op(op: object) -> None:
    """Refuse an op whose text holds inline math that cannot be rendered here.

    ``Document`` calls this for every op it applies: a run marked ``math``
    must be math only and compile, and the ``[math]`` extra must be there
    (else ``UNAVAILABLE``). Ops with no math runs pass untouched.
    """
    fields = getattr(op, "__dataclass_fields__", None)
    if not fields:
        return
    for name in fields:
        value = getattr(op, name, None)
        if isinstance(value, (Mapping, list, tuple)):
            for source in run_sources(cast(object, value)):
                require(source)


def store_render(store: Any, out: MathRender) -> str:
    """Put a render's SVG in ``store`` (an ``AssetStore``); its id (the render's)."""
    item = store.put_bytes(out.svg, SVG_MIME)
    return str(item.asset_id)


def render_request(payload: Mapping[str, object], store: Any | None) -> dict[str, Any]:
    """Answer ``POST /api/math/render``.

    ``{items: [{source, font_size?, color?, display?}, ...]}`` (at most
    ``MAX_REQUEST_ITEMS``), or one such item as the body. Each answer is
    ``{key, asset_id, width, height, baseline}`` or ``{key, error}``; the SVGs
    go into ``store``. ``ValueError`` for a malformed body.

    Without the extra the answer is still 200, ``{"available": false, "code":
    "UNAVAILABLE", "error", "items": [{key, error}, ...]}``: the board asks on
    every load, and a refused request would be a console error each time. Math
    *ops* are refused ``UNAVAILABLE`` (501) as before.
    """
    raw = payload.get("items")
    items: list[object] = list(raw) if isinstance(raw, list) else [dict(payload)]  # pyright: ignore[reportUnknownArgumentType]
    if not items or len(items) > MAX_REQUEST_ITEMS:
        raise ValueError(f"items must hold 1 to {MAX_REQUEST_ITEMS} entries")
    can_render = available()
    answers: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, Mapping):
            raise ValueError("each item must be an object")
        entry: Mapping[str, object] = item  # pyright: ignore[reportUnknownVariableType]
        source = entry.get("source")
        size = entry.get("font_size", 28)
        color = entry.get("color")
        display = entry.get("display", False)
        if not isinstance(source, str):
            raise ValueError("source must be a string")
        if color is not None and not isinstance(color, str):
            raise ValueError("color must be a string")
        if not isinstance(display, bool):
            raise ValueError("display must be a bool")
        if isinstance(size, bool) or not isinstance(size, (int, float)):
            raise ValueError("font_size must be a number")
        try:
            size_px = float(size)
        except OverflowError:  # a JSON integer past the range of a float
            raise ValueError("font_size is out of range") from None
        key = math_key(source, size_px, color, display)
        if not can_render:
            answers.append({"key": key, "error": EXTRA_HINT})
            continue
        try:
            out = render(source, size_px, color=color, display=display)
        except MathUnavailableError:
            raise
        except DocumentError as exc:
            answers.append({"key": key, "error": str(exc)})
            continue
        if store is not None:
            store_render(store, out)
        answers.append({"key": key, **out.metrics()})
    if not can_render:
        return {"available": False, "code": "UNAVAILABLE", "error": EXTRA_HINT, "items": answers}
    return {"available": True, "items": answers}


MAX_REQUEST_ITEMS: Final = 200
"""Most sources one ``POST /api/math/render`` may ask for."""
