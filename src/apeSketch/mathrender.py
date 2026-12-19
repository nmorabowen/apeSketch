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

**Sources are math only.** :func:`check_source` reads a source the way Typst's
math lexer does and refuses, before Typst sees it, anything that could leave
math or reach past it. In math an identifier is two or more letters or digits
(``_`` and ``^`` are the sub- and superscript operators, so ``x_std`` is ``x``,
``_``, ``std``); a single letter is text; a number is text. Every identifier
must be on an **allowlist** (:data:`ALLOWED_NAMES`): the math functions
(``frac``, ``sqrt``, ``mat``, ``cases``, ``lr``, ``bold``...), the operators
and spacings (``sin``, ``lim``, ``quad``...) and the symbols (``alpha``,
``sum``, ``RR``, ``arrow``...), Typst 0.15's math scope less what reaches
outside it. Refused anywhere, even as a field: :data:`DENIED_NAMES` (``std``,
``sys``, ``eval``, ``read``, ``import``, ``include``, ``plugin``, the data
loaders, ``image``, ``query``, ``state``, ``counter``, ``context``, ``text``,
``equation``...). A field (``arrow.r.long``) is a symbol's variant: the base
must be a symbol and each field plain ASCII letters. A named argument
(``mat(delim: "[", ...)``: the name directly before ``:``) must be one of the
math functions' parameter names (:data:`NAMED_ARGUMENTS`). Words go in quotes
(``"kN"``): a string is text and may hold anything. Also refused: ``#``
outside a string (code mode), ``$`` outside a string (it would end the
equation), comments (``//``, ``/*``), backticks, a malformed ``\\u{...}``,
control characters other than newline and tab, and more than
``MAX_SOURCE_CHARS`` characters. A backslash escapes the next character, as in
Typst. Lookalikes are refused, not read: ``ｓｔｄ`` (fullwidth), ``std`` with a
combining mark or any other non-ASCII identifier is not on the allowlist. With
no code there are no loops, no files and no packages; Typst's parser refuses
nesting past its maximum depth.

**The compile runs in a child process** (:mod:`apeSketch.mathworker`), never
in the host: killed after ``RENDER_TIMEOUT`` seconds (the renderer is free
again at once), memory-capped at ``WORKER_MEMORY`` bytes (a Job Object on
Windows, the child's own watch elsewhere), a deep stack, no network (dead
proxy) and an empty project and package folder, Typst's bundled fonts only. A
compile that times out is refused, and the same source is refused without
trying for ``TIMEOUT_MEMORY`` seconds; one that crashes the child is refused
for good. A picture wider or taller than ``MAX_SIDE`` px, or an SVG over
``MAX_SVG_BYTES``, is refused. Messages never carry a host path.

**Never under the Document lock.** ``Document`` renders the math an op or a
batch carries *before* it takes its lock (:func:`prepare`: at most
``MAX_OP_MATH_SOURCES`` distinct sources, ``MAX_OP_MATH_CHARS`` characters and
``MATH_OP_BUDGET`` seconds of compiling), and the answers, renders or refusals,
are pinned to the thread until the op is applied, so the op reads them back
under the lock without compiling. What the op asks for that was not pinned (a
layout at a size no one predicted) compiles under the lock with the short
``LOCKED_RENDER_TIMEOUT`` (:func:`locked`): only sources that already
compiled reach that point, so it is bounded and rare.

Without the ``[math]`` extra (``typst``, Apache-2.0) :func:`available` is
false, :func:`render` raises :class:`MathUnavailableError` and
:func:`metrics` returns ``None``: math ops are refused (``UNAVAILABLE``) and
existing math draws as its source text.

Renders are cached by ``(source, font_size, color, display)``: the child's
compiler stays warm (Typst memoises layout across compiles) and a repeated
render is a dict lookup.
"""

from __future__ import annotations

import functools
import importlib.util
import os
import re
import threading
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final, cast

from apeSketch import mathworker
from apeSketch.assets import asset_id_for
from apeSketch.errors import DocumentError, RenderUnavailableError
from apeSketch.svgsafe import SVG_MIME, SvgRefused, sanitize_svg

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
"""Seconds a compile may take before it is killed and the render refused."""

LOCKED_RENDER_TIMEOUT: Final = 1.0
"""Seconds a compile may take while the caller holds the Document lock."""

TIMEOUT_MEMORY: Final = 300.0
"""Seconds a source that timed out is refused without trying again."""

WORKER_MEMORY: Final = 512 * 1024 * 1024
"""Memory the compiling child may commit, in bytes (it starts near 140 MiB)."""

WORKER_START_TIMEOUT: Final = 30.0
"""Seconds the child may take to start and warm its compiler."""

MAX_OP_MATH_SOURCES: Final = 256
"""Distinct math sources one op or batch may carry."""

MAX_OP_MATH_CHARS: Final = 100_000
"""Characters of distinct math source one op or batch may carry."""

MATH_OP_BUDGET: Final = 30.0
"""Seconds of compiling one op or batch may cost before it is refused."""

REQUIRE_SIZE: Final = 20.0
"""The size :func:`require` renders at to check that a source compiles."""

STRUT: Final = 100_000.0
"""Height in pt of the zero-width box the baseline page measures against."""

CACHE_SIZE: Final = 512
"""Renders kept in memory."""

DEFAULT_COLOR: Final = "#111111"

EXTRA_HINT: Final = "math needs the [math] extra (pip install 'apeSketch[math]', the typst package)"


class MathUnavailableError(RenderUnavailableError):
    """Math was asked for and the ``[math]`` extra (``typst``) is not installed."""


class MathSourceError(DocumentError):
    """A math source was refused: not math only, or Typst could not compile it."""


class _TransientError(Exception):
    """The renderer was busy or could not start: not the source's fault, not remembered."""


class _TimedOut(Exception):
    """The compile overran its time: remembered for a while when the limit was the full one."""


# --------------------------------------------------------------------- the source

# Typst 0.15's math scope (``dictionary(math)``, checked against the 0.15.1
# compiler typst-py 0.15.2 embeds), less what is refused below. Symbols are
# inert values; ``control`` and ``gender`` (symbol modules), ``equation`` and
# ``text`` (elements with non-math settings) and the ``image`` symbol are left
# out on purpose. A newer Typst's new names stay refused until added here.
_SYMBOLS: Final = frozenset(
    """
    AA Alpha BB Beta CC Chi DD Delta Digamma EE Epsilon Eta FF GG Gamma HH II Im Iota JJ
    KK Kappa LL Lambda MM Mu NN Nu OO Omega Omicron PP Phi Pi Psi QQ RR Re Rho SS Sha
    Sigma TT Tau Theta UU Upsilon VV WW XX Xi YY ZZ Zeta acute afghani aleph alpha amp
    and angle angstrom angzarr approx arrow arrowhead arrows ast asymp at backslash bag
    baht ballot bar because beta beth bitcoin bot bowtie brace bracket breve bullet
    caret caron cc cedi ceil cent checkmark chevron chi circle co colon comma complement
    compose convolve copyleft copyright corner crossmark currency dagger daleth dash
    degree delta diaer diameter diamond die digamma div divides dollar dong dorome dot
    dotless dots dram earth ell ellipse emptyset epsilon eq equiv errorbar eta euro excl
    exists fence flat floor floral forall forces frown gamma gimel gradient grave gt
    guarani harpoon harpoons hash hat hexa hourglass hryvnia hyph in infinity
    integral inter interleave interrobang iota join jupiter kappa kip lambda laplace
    lari lat lira lozenge lrm lt macron maltese manat mapsfrom mapsto mars mercury minus
    miny models mu multimap mustache nabla naira natural neptune not note nothing nu
    numero omega omicron oo or original parallel parallelogram paren partial pataca pee
    penta percent permille permyriad perp peso phi pi pilcrow planck plus pound power
    prec prime product prop psi qed quest quote ratio rect refmark rest rho riel riyal
    rlm ruble rupee saturn section semi sha sharp shekel shell sigma slash smash smile
    smt som space spacebar square star subset succ suit sum sun supset tack taka taman
    tau tenge therefore theta tilde times tiny togrog top trademark triangle underscore
    union upsilon uranus venus without wj won wreath xi xor yen yuan zero zeta zwj zwnj
    zws
    """.split()
)

_FUNCTIONS: Final = frozenset(
    """
    lr mid attach stretch scripts limits accent underline overline underbrace overbrace
    underbracket overbracket underparen overparen undershell overshell cancel frac binom
    vec mat cases root class op primes abs norm round sqrt upright bold italic serif sans
    scr cal frak mono bb display inline script sscript
    """.split()
)

_OPERATORS: Final = frozenset(
    """
    arccos arcsin arctan arg cos cosh cot coth csc csch ctg deg det dif Dif dim exp gcd
    hom id im inf ker lcm lg lim liminf limsup ln log max min mod Pr sec sech sin sinc
    sinh sup tan tanh tg tr thin med thick quad wide
    """.split()
)

ALLOWED_NAMES: Final = _SYMBOLS | _FUNCTIONS | _OPERATORS
"""Every identifier a source may use: Typst's math functions, operators and symbols."""

NAMED_ARGUMENTS: Final = frozenset(
    """
    accent align angle annotation augment b base bl body br count cramped cross delim
    denom dotless gap index inline inverted length limits lower num radicand reverse
    size stroke style t tl tr upper
    """.split()
)
"""Parameter names of the math functions: a name directly before ``:`` may be one."""

DENIED_NAMES: Final = frozenset(
    """
    std sys eval read import include plugin json csv yaml toml xml cbor image query state
    counter context here locate metadata math sym calc emoji text equation link page
    document figure footnote cite bibliography set show let module selector target repr
    panic assert html pdf datetime
    """.split()
)
"""Names refused wherever they appear (identifier, field or argument name)."""

assert ALLOWED_NAMES.isdisjoint(DENIED_NAMES) and NAMED_ARGUMENTS.isdisjoint(DENIED_NAMES)


def _is_word(ch: str) -> bool:
    """Whether ``ch`` can be part of a math identifier (a superset of Typst's, less ``_``).

    Wider than Typst on purpose: a word the scanner reads as longer than Typst
    would is not on the allowlist and is refused, never let through.
    """
    if ch == "_":
        return False
    if ch.isalnum():
        return True
    category = unicodedata.category(ch)
    return category[0] in "LMN" or category == "Pc" or ("a" + ch).isidentifier()


def _is_numeric(ch: str) -> bool:
    """Whether ``ch`` is part of a number for Typst's math lexer (Rust ``char::is_numeric``)."""
    return ch.isdigit() or unicodedata.category(ch) in ("Nd", "Nl", "No")


def _check_char(ch: str) -> None:
    if ord(ch) < 32 and ch not in "\n\t":
        raise MathSourceError(f"math source has a control character (U+{ord(ch):04X})")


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
    problem = _scan(source)
    if problem is not None:
        raise MathSourceError(problem)
    return source


@functools.lru_cache(maxsize=4096)
def _scan(source: str) -> str | None:
    """Why ``source`` is refused, or ``None``; remembered (layout checks the same sources often)."""
    try:
        _scan_tokens(source)
    except MathSourceError as exc:
        return str(exc)
    return None


def _scan_tokens(source: str) -> None:
    i = 0
    n = len(source)
    while i < n:
        ch = source[i]
        _check_char(ch)
        if ch == "\\":
            i = _skip_escape(source, i)
        elif ch == '"':
            i = _skip_string(source, i)
        elif ch == "#":
            raise MathSourceError("math source may not use code (#): write math only")
        elif ch == "$":
            raise MathSourceError(r"math source may not hold a bare $ (write \$ for a dollar sign)")
        elif ch == "`":
            raise MathSourceError("math source may not hold raw text (`)")
        elif ch == "/" and i + 1 < n and source[i + 1] in "/*":
            raise MathSourceError("math source may not hold comments (// or /*)")
        elif _is_word(ch):
            i = _check_word(source, i)
        else:
            i += 1


def _skip_escape(source: str, i: int) -> int:
    """Past a backslash escape at ``i``: ``\\u{hex}``, or the one character after it."""
    n = len(source)
    if source.startswith("u{", i + 1):
        j = i + 3
        while j < n and source[j].isascii() and source[j].isalnum():
            j += 1
        if j >= n or source[j] != "}":
            raise MathSourceError("math source has a malformed \\u{...} escape")
        return j + 1
    if i + 1 < n:
        _check_char(source[i + 1])
    return i + 2


def _skip_string(source: str, i: int) -> int:
    """Past the string opening at ``i`` (a backslash escapes, as in Typst)."""
    n = len(source)
    j = i + 1
    escaped = False
    while j < n:
        ch = source[j]
        _check_char(ch)
        if ch == '"' and not escaped:
            return j + 1
        escaped = ch == "\\" and not escaped
        j += 1
    raise MathSourceError("math source has an unclosed string")


def _check_word(source: str, i: int) -> int:
    """Check the word at ``i`` (and its fields); the index after it."""
    n = len(source)
    j = i
    while j < n and _is_word(source[j]):
        j += 1
    word = source[i:j]
    k = 0
    while k < len(word) and _is_numeric(word[k]):
        k += 1  # Typst reads a number first; letters after it start a new token
    name = word[k:]
    if len(name) < 2:
        return j  # a number, a letter, or both: text
    segments = [name]
    while (
        j + 1 < n
        and source[j] == "."
        and _is_word(source[j + 1])
        and not _is_numeric(source[j + 1])
    ):
        end = j + 1
        while end < n and _is_word(source[end]):
            end += 1
        segments.append(source[j + 1 : end])
        j = end
    _check_name(segments, named=j < n and source[j] == ":")
    return j


def _check_name(segments: list[str], *, named: bool) -> None:
    for segment in segments:
        if segment in DENIED_NAMES:
            raise MathSourceError(f"math source may not use {segment!r}: it reaches outside math")
    base = segments[0]
    if len(segments) > 1:
        if base not in _SYMBOLS:
            raise MathSourceError(
                f"math source may not take a field of {base!r} "
                "(only a symbol's variants, as in arrow.r)"
            )
        for segment in segments[1:]:
            if not (segment.isascii() and segment.isalpha()):
                raise MathSourceError(
                    f"math source has an unknown symbol variant {'.'.join(segments)!r}"
                )
        return
    if named and base in NAMED_ARGUMENTS:
        return
    if base not in ALLOWED_NAMES:
        raise MathSourceError(
            f"math source uses {base!r}, which is not a Typst math function or symbol "
            f'(put words in quotes: "{base}")'
        )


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

_Key = tuple[str, float, str, bool]
"""A render's cache key: ``(source, font_size, #hex colour, display)``."""

Request = tuple[str, float, "str | None", bool]
"""A render to make ahead: ``(source, font_size, colour or None, display)``."""


class _Local(threading.local):
    """Per thread: the answers :func:`prepare` pinned, and how deep in :func:`locked`."""

    def __init__(self) -> None:
        self.pins: dict[_Key, MathRender | str] = {}
        self.locked = 0


_LOCAL = _Local()


class Pins:
    """The renders one :func:`prepare` pinned to this thread; ``with`` releases them."""

    def __init__(self, keys: list[_Key]) -> None:
        self._keys = keys

    def __enter__(self) -> Pins:
        return self

    def __exit__(self, *_exc: object) -> None:
        for key in self._keys:
            _LOCAL.pins.pop(key, None)
        self._keys = []


class _Renderer:
    """The render cache and the child process that compiles (``mathworker.Worker``)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._compile_lock = threading.Lock()
        self._cache: OrderedDict[_Key, MathRender] = OrderedDict()
        # (source, size, display) -> (message, refused until; None: for good)
        self._errors: OrderedDict[tuple[str, float, bool], tuple[str, float | None]] = OrderedDict()
        self._missing = False
        self._typst_dir: str | None = None
        self._worker: mathworker.Worker | None = None
        self.generation = 0
        """Bumped by every failure that may pass (see :func:`generation`)."""

    def _bump(self) -> None:
        with self._lock:
            self.generation += 1

    def available(self) -> bool:
        if self._missing:
            return False
        if self._typst_dir is None:
            with self._lock:
                if self._typst_dir is None and not self._missing:
                    found = _typst_dir()
                    if found is None:
                        self._missing = True
                    else:
                        self._typst_dir = found
        return not self._missing

    def render(self, source: str, font_size: float, color: str, display: bool) -> MathRender:
        check_source(source)
        size = check_font_size(font_size)
        hex_color = typst_color(color)
        key = (source, size, hex_color, display)
        pinned = _LOCAL.pins.get(key)
        if isinstance(pinned, MathRender):
            return pinned
        if isinstance(pinned, str):
            raise MathSourceError(pinned)
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None:
                self._cache.move_to_end(key)
                return hit
            failed = self._failure((source, size, display))
        if failed is not None:
            raise MathSourceError(failed)
        if not self.available():
            raise MathUnavailableError(EXTRA_HINT)
        under_lock = _LOCAL.locked > 0
        timeout = LOCKED_RENDER_TIMEOUT if under_lock else RENDER_TIMEOUT
        try:
            pages = self._compile(_document(source, size, hex_color, display), timeout)
            out = _measured(source, size, hex_color, display, pages)
        except _TransientError as exc:
            self._bump()
            raise MathSourceError(str(exc)) from None
        except _TimedOut as exc:
            self._bump()
            if not under_lock:  # the short limit is the caller's, not the source's fault
                self._remember((source, size, display), str(exc), TIMEOUT_MEMORY)
            raise MathSourceError(str(exc)) from None
        except MathSourceError as exc:
            self._remember((source, size, display), str(exc), None)
            raise
        with self._lock:
            self._cache[key] = out
            while len(self._cache) > CACHE_SIZE:
                self._cache.popitem(last=False)
        return out

    def prepare(self, requests: list[Request]) -> Pins:
        """Render ``requests`` now and pin each answer to this thread (see :func:`prepare`)."""
        distinct: dict[_Key, None] = {}
        for source, size, color, display in requests:
            try:
                checked = check_font_size(size)
            except MathSourceError:
                continue  # the op refuses its own size
            distinct[(source, checked, typst_color(color or DEFAULT_COLOR), bool(display))] = None
        sources = {key[0] for key in distinct}
        if len(sources) > MAX_OP_MATH_SOURCES:
            raise MathSourceError(
                f"an op or batch may carry at most {MAX_OP_MATH_SOURCES} distinct math "
                f"sources ({len(sources)} here); send it in parts"
            )
        chars = sum(len(source) for source in sources)
        if chars > MAX_OP_MATH_CHARS:
            raise MathSourceError(
                f"an op or batch may carry at most {MAX_OP_MATH_CHARS} characters of math "
                f"({chars} here); send it in parts"
            )
        if not distinct or _LOCAL.locked > 0 or not self.available():
            return Pins([])  # nothing to make, too late to make it, or refused UNAVAILABLE
        added: list[_Key] = []
        started = time.monotonic()
        try:
            for key in distinct:
                if key in _LOCAL.pins:
                    continue
                if time.monotonic() - started > MATH_OP_BUDGET:
                    raise MathSourceError(
                        f"the math in this op or batch took more than {MATH_OP_BUDGET:g} s "
                        "to render; send it in parts"
                    )
                try:
                    answer: MathRender | str = self.render(*key)
                except MathSourceError as exc:
                    answer = str(exc)
                _LOCAL.pins[key] = answer
                added.append(key)
        except BaseException:
            Pins(added).__exit__(None, None, None)
            raise
        return Pins(added)

    def close(self) -> None:
        """Stop the child process (tests; the host's ends with it)."""
        with self._compile_lock:
            worker, self._worker = self._worker, None
            if worker is not None:
                worker.close()

    def _failure(self, key: tuple[str, float, bool]) -> str | None:
        """The remembered refusal of ``key``, if it still stands. Call under ``_lock``."""
        found = self._errors.get(key)
        if found is None:
            return None
        message, until = found
        if until is not None and time.monotonic() >= until:
            del self._errors[key]
            return None
        return message

    def _remember(self, key: tuple[str, float, bool], message: str, ttl: float | None) -> None:
        with self._lock:
            self._errors[key] = (message, None if ttl is None else time.monotonic() + ttl)
            self._errors.move_to_end(key)
            while len(self._errors) > CACHE_SIZE:
                self._errors.popitem(last=False)

    def _compile(self, document: bytes, timeout: float) -> list[bytes]:
        under_lock = _LOCAL.locked > 0
        # A compile in progress ends (or is killed) within RENDER_TIMEOUT.
        wait = LOCKED_RENDER_TIMEOUT if under_lock else RENDER_TIMEOUT + 1.0
        if not self._compile_lock.acquire(timeout=wait):
            raise _TransientError("the math renderer is busy; try again")
        try:
            worker = self._worker
            if worker is None:
                assert self._typst_dir is not None
                worker = mathworker.Worker(
                    self._typst_dir,
                    memory=WORKER_MEMORY,
                    max_page_bytes=MAX_SVG_BYTES,
                    start_timeout=WORKER_START_TIMEOUT,
                )
                self._worker = worker
            try:
                result = worker.compile(
                    document,
                    timeout,
                    start_timeout=min(WORKER_START_TIMEOUT, 5.0) if under_lock else None,
                )
            except mathworker.CompileError as exc:
                raise MathSourceError(_compiler_message(exc, worker.root)) from None
            except mathworker.WorkerTimeout:
                raise _TimedOut(f"math source took longer than {timeout:g} s to render") from None
            except mathworker.WorkerTooBig:
                raise MathSourceError(
                    f"math renders to more than {MAX_SVG_BYTES} bytes of SVG"
                ) from None
            except mathworker.WorkerCrashed as exc:
                limit = "memory" if exc.memory else "memory or stack"
                raise MathSourceError(
                    f"math source stopped the renderer (it ran past the {limit} limit)"
                ) from None
            except mathworker.WorkerError as exc:
                raise _TransientError(f"{exc}; try again") from None
        finally:
            self._compile_lock.release()
        if len(result) != 2:
            raise MathSourceError("math source must be one equation")
        return result


def _typst_dir() -> str | None:
    """The folder ``typst`` imports from (the child's only import path), or ``None``."""
    try:
        spec = importlib.util.find_spec("typst")
    except (ImportError, ValueError):
        return None
    if spec is None:
        return None
    locations = list(spec.submodule_search_locations or [])
    if locations:
        return os.path.dirname(os.path.abspath(locations[0]))
    if spec.origin:
        return os.path.dirname(os.path.abspath(spec.origin))
    return None


_PATH_RES: Final = (
    re.compile(r"\\\\\?\\[^\s()\"'`]+"),  # \\?\C:\...
    re.compile(r"\\\\[^\s()\"'`\\]+\\[^\s()\"'`]*"),  # \\server\share\...
    re.compile(r"\b[A-Za-z]:[\\/][^\s()\"'`]*"),  # C:\... or C:/...
    re.compile(r"(?<![\w.])/(?:[^\s/()\"'`]+/)+[^\s()\"'`]*"),  # /a/b/...
)


def scrub_paths(text: str, root: str | None = None) -> str:
    """``text`` with every host path in it replaced by ``<path>``."""
    if root:
        for form in {root, root.replace("\\", "/"), "\\\\?\\" + root}:
            text = text.replace(form, "<path>")
    for pattern in _PATH_RES:
        text = pattern.sub("<path>", text)
    return text


def _compiler_message(exc: mathworker.CompileError, root: str | None) -> str:
    message = scrub_paths(exc.message.strip() or "Typst refused it", root)
    hints = [scrub_paths(str(hint), root) for hint in exc.hints]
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
    # The root's size in px, one per Typst point (Typst writes pt). An empty
    # equation (``thin``, ``zws``) is one self-closing <svg/>.
    head_end = pages[0].index(b">")
    if pages[0][head_end - 1 : head_end] == b"/":
        head_end -= 1
    head = _ROOT_SIZE_RE.sub(b"", pages[0][:head_end])
    head += f' width="{width!r}" height="{height!r}"'.encode()
    try:
        svg = sanitize_svg(head + pages[0][head_end:])
    except SvgRefused as exc:
        raise MathSourceError(f"the math render was refused: {exc}") from None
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


def generation() -> int:
    """A number that changes whenever a render failed for a reason that may pass.

    The renderer was busy, a compile timed out, or the child could not start:
    asked again later, the same source may render. A refusal the source
    earns (it does not compile, it crashed the child, it is too big) does not
    change it. A layout cached from math metrics (``tablelayout``) keys on
    this, so a cell laid out as text during a passing failure is measured
    again, never kept that way.
    """
    return _RENDERER.generation


def require(source: str) -> None:
    """Refuse a source a math op carries: unavailable, not math only, or not compiling."""
    check_source(source)
    if not available():
        raise MathUnavailableError(EXTRA_HINT)
    render(source, REQUIRE_SIZE)


def prepare(requests: Iterable[Request]) -> Pins:
    """Make the renders ``requests`` name now, before the caller takes a lock.

    Each answer, the render or the refusal's message, is pinned to this thread
    until the returned :class:`Pins` is released (``with``), so the op that
    asks for it under the lock reads it back without compiling. Refuses
    (:class:`MathSourceError`) more than ``MAX_OP_MATH_SOURCES`` distinct
    sources, more than ``MAX_OP_MATH_CHARS`` characters of them, or more than
    ``MATH_OP_BUDGET`` seconds of compiling. Already under :func:`locked`, or
    without the extra, it renders nothing.
    """
    return _RENDERER.prepare(list(requests))


class _Locked:
    def __enter__(self) -> None:
        _LOCAL.locked += 1

    def __exit__(self, *_exc: object) -> None:
        _LOCAL.locked -= 1


def locked() -> _Locked:
    """``with``: this thread holds the Document lock; a render it was not given compiles short."""
    return _Locked()


def _math_runs(value: object, depth: int = 0) -> list[tuple[str, Mapping[str, object]]]:
    """Every inline-math run (``{"text", "math": true}``) in wire data, with the run itself."""
    found: list[tuple[str, Mapping[str, object]]] = []
    if depth > 8:
        return found
    if isinstance(value, Mapping):
        entry: Mapping[str, object] = value  # pyright: ignore[reportUnknownVariableType]
        if entry.get("math") is True and isinstance(entry.get("text"), str):
            found.append((str(entry["text"]), entry))
        for name, item in entry.items():
            if name != "points" and isinstance(item, (Mapping, list, tuple)):  # ink holds no text
                found.extend(_math_runs(cast(object, item), depth + 1))
    elif isinstance(value, (list, tuple)):
        items: list[object] = list(value)  # pyright: ignore[reportUnknownArgumentType]
        if items and isinstance(items[0], (Mapping, list, tuple)):
            for item in items:
                found.extend(_math_runs(item, depth + 1))
    return found


def run_sources(value: object, depth: int = 0) -> list[str]:
    """The source of every inline-math run (``{"text", "math": true}``) in wire data.

    Walks dicts and lists of dicts (an op's ``blocks``, a connector's label),
    nothing else: a list of points is skipped at its first element.
    """
    return [source for source, _run in _math_runs(value, depth)]


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def op_requests(
    op: object,
    equation: Callable[[str, str], object] | None = None,
    classes: Mapping[str, object] | None = None,
) -> list[Request]:
    """The renders applying ``op`` (an op, or its wire dict) will ask for, to :func:`prepare`.

    Every inline-math run at :data:`REQUIRE_SIZE` (what :func:`require_op`
    checks) and at the size and colour its layout will most likely use (the
    run's, else its box's: the op's ``font_size`` and ``text_color`` or
    ``color``, else the op class's defaults from ``classes``, the op
    registry); an equation op's check and its display render.
    ``equation(page_id, equation_id)`` looks up the equation a
    ``set_equation_source`` changes (read without a lock: a guess is only a
    cache warm). Pen ops ask nothing.
    """
    if isinstance(op, Mapping):
        data: Mapping[str, object] = op  # pyright: ignore[reportUnknownVariableType]
        cls = classes.get(str(data.get("op"))) if classes is not None else None
        if getattr(getattr(cls, "footprint", None), "pen", False):
            return []
        defaults: object = getattr(cls, "__dataclass_fields__", None)
        if isinstance(defaults, Mapping):
            fields_of = cast("Mapping[str, Any]", defaults)
            missing = {
                name: fields_of[name].default
                for name in ("font_size", "text_color", "color")
                if name in fields_of and name not in data
            }
            data = {**data, **missing}
    else:
        footprint: object = getattr(type(op), "footprint", None)
        fields: object = getattr(op, "__dataclass_fields__", None)
        if getattr(footprint, "pen", False) or not isinstance(fields, Mapping):
            return []
        names = [str(name) for name in cast("Mapping[object, object]", fields)]
        data = {name: getattr(op, name, None) for name in names}
        data = {**data, "op": getattr(type(op), "kind", None)}
    out: list[Request] = []
    box_size = _number(data.get("font_size"))
    box_color = _text(data.get("text_color")) or _text(data.get("color"))
    for source, run in _math_runs(data):
        out.append((source, REQUIRE_SIZE, None, False))
        size = _number(run.get("font_size")) or box_size
        if size is not None:
            out.append((source, size, _text(run.get("color")) or box_color, False))
    kind = data.get("op")
    if kind in ("add_equation", "set_equation_source"):
        out.extend(_equation_requests(data, kind == "add_equation", equation))
    return out


def _equation_requests(
    data: Mapping[str, object], adding: bool, equation: Callable[[str, str], object] | None
) -> list[Request]:
    from apeSketch.kinds import equation as equation_kind  # kinds import mathrender lazily too

    source = _text(data.get("source"))
    size = _number(data.get("font_size"))
    color = _text(data.get("color"))
    if adding:
        if source is None:
            return []
        return [
            (source, REQUIRE_SIZE, None, False),
            (source, size or equation_kind.DEFAULT_FONT_SIZE, color or DEFAULT_COLOR, True),
        ]
    current: object = None
    if equation is not None and (source is None or size is None or color is None):
        page_id = _text(data.get("page_id")) or "p0"
        equation_id = _text(data.get("equation_id"))
        current = equation(page_id, equation_id) if equation_id else None
    source = source or _text(getattr(current, "source", None))
    if source is None:
        return []
    out: list[Request] = [(source, REQUIRE_SIZE, None, False)]
    if size is not None:  # a new size without a box: read (default colour) or applied
        out.append((source, size, color or DEFAULT_COLOR, True))
    applied = size or _number(getattr(current, "font_size", None))
    if applied is not None:
        out.append((source, applied, color or _text(getattr(current, "color", None)), True))
    return out


def require_op(op: object) -> None:
    """Refuse an op whose text holds inline math that cannot be rendered here.

    ``Document`` calls this for every op it applies: a run marked ``math``
    must be math only and compile, and the ``[math]`` extra must be there
    (else ``UNAVAILABLE``). Ops with no math runs pass untouched. Under the
    Document lock the answers come from :func:`prepare`.
    """
    fields = getattr(op, "__dataclass_fields__", None)
    if not fields:
        return
    for name in fields:
        value = getattr(op, name, None)
        if name != "points" and isinstance(value, (Mapping, list, tuple)):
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
