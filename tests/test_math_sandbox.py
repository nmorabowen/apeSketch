"""The math sandbox (ADR 0016 A1): the source allowlist, the compiling child, the lock rule.

A review found that ``_`` let a source reach the standard library
(``x_std.eval(...)``: in Typst math ``_`` is the subscript operator, not part
of a name), so a math source could run code, loop for ever holding the
renderer, allocate without bound, try the package index and leak host paths,
and every render ran under the Document lock. These tests pin each fix:

- the scanner reads sources as Typst's math lexer does and allows only the
  math functions, operators and symbols (``mathrender.ALLOWED_NAMES``);
- the compile runs in a child process with a time limit (killed), a memory
  cap, a deep stack, no network and no host paths in its messages;
- ``Document`` renders before it takes its lock, and caps the math per op.

The tests that compile need the ``[math]`` extra; the scanner and the caps
run everywhere.
"""

from __future__ import annotations

import os
import re
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from typing import Any

import pytest

from apeSketch import mathrender, mathworker, tablelayout
from apeSketch.document import Document
from apeSketch.errors import BatchError, DocumentError
from apeSketch.mathrender import MathSourceError, check_source
from apeSketch.session import SketchSession

HAS_TYPST = mathrender.available()
needs_typst = pytest.mark.skipif(not HAS_TYPST, reason="the [math] extra (typst) is not installed")

LOOP = "let n = 0; for i in range(20000) { for j in range(20000) { n += 1 } }; n"


def _fresh(tag: str = "x") -> str:
    """A source no cache has seen: math with a unique quoted word."""
    return f'x + "{tag}-{uuid.uuid4().hex}"'


def _text_op(text_id: str, source: str, **extra: Any) -> dict[str, Any]:
    return {
        "op": "add_text",
        "text_id": text_id,
        "content": f"${source}$",
        "x": 0,
        "y": 0,
        "width": 300,
        "height": 40,
        "blocks": [{"kind": "p", "indent": 0, "runs": [{"text": source, "math": True}]}],
        **extra,
    }


# ------------------------------------------------------------------ the scanner


@pytest.mark.parametrize(
    ("source", "why"),
    [
        # The review's reproductions: `_` is the subscript operator, so these
        # all reached `std` before.
        ('x_std.read("a.txt")', "'std'"),
        ('x_std.eval("1+1")', "'std'"),
        ('_std.eval("2+3")', "'std'"),
        ('1_std.eval("1")', "'std'"),
        ("x_std.sys.inputs", "'std'"),
        ('x_std.eval("repr(sys.inputs)")', "'std'"),
        ('x__std.eval("1")', "'std'"),
        ('x^std.eval("1")', "'std'"),
        ('x_(std).eval("1")', "'std'"),
        (f'x_std.eval("{LOOP}")', "'std'"),
        ('x_std.eval("str(\\"a\\" * 300000000)")', "'std'"),
        ('x_std.eval("import \\"@preview/x:0.0.1\\": *")', "'std'"),
        ('1std.eval("1")', "'std'"),
        ('2.5std.eval("1")', "'std'"),
        ("std", "'std'"),
        ("std: 1", "'std'"),
        ("mat(std: 1)", "'std'"),
        # Every route outside math, by name, even where Typst has no such name.
        ('eval("1")', "'eval'"),
        ('read("a")', "'read'"),
        ("sys.inputs", "'sys'"),
        ("calc.pow(2, 3)", "'calc'"),
        ('json("x")', "'json'"),
        ('csv("x")', "'csv'"),
        ('yaml("x")', "'yaml'"),
        ('toml("x")', "'toml'"),
        ('xml("x")', "'xml'"),
        ('cbor("x")', "'cbor'"),
        ('plugin("x")', "'plugin'"),
        ('image("C:/secret.png")', "'image'"),
        ("import x", "'import'"),
        ("include x", "'include'"),
        ("query(x)", "'query'"),
        ('state("x")', "'state'"),
        ("counter(x)", "'counter'"),
        ("context x", "'context'"),
        ("here()", "'here'"),
        ("math.frac(1, 2)", "'math'"),
        ("sym.alpha", "'sym'"),
        ('text(font: "x", "a")', "'text'"),
        ("equation(x)", "'equation'"),
        ('link("https://example.com")', "'link'"),
        ("f(eval: 1)", "'eval'"),
        # Fields: only a symbol's variants, plain letters, never a denied name.
        ('alpha.std.eval("1")', "'std'"),
        ('arrow.r.eval("1")', "'eval'"),
        ("frac.with(1)", "field of 'frac'"),
        ("sin.body", "field of 'sin'"),
        ("control.std", "'std'"),
        ("arrow.r\u00e9", "unknown symbol variant"),
        # Lookalikes are refused, never read as the name they resemble.
        ("\uff53\uff54\uff44", "not a Typst math function"),  # fullwidth std
        ("\uff45\uff56\uff41\uff4c", "not a Typst math function"),  # fullwidth eval
        ("std\u0301", "not a Typst math function"),  # combining acute
        ("s\u0301td", "not a Typst math function"),
        ("\u0455td", "not a Typst math function"),  # Cyrillic dze
        ("\u017ftd", "not a Typst math function"),  # long s (NFKC: s)
        ("x\u00b7std", "not a Typst math function"),  # middle dot: an identifier character
        ("s\u200btd", "'td'"),  # zero-width space splits, as in Typst
        ('\u0663std.eval("1")', "'std'"),  # Arabic-Indic three: a number first
        ('alpha.\uff53\uff54\uff44("1")', "unknown symbol variant"),
        # Escapes: an escape is one character of text, never a name's start.
        ("\\u{73}td", "'td'"),
        ("x\\std", "'td'"),
        ("\\u{73", "malformed"),
        ("\\u{zz", "malformed"),
        ("a\\\x00", "control character"),
        # Code, nesting, comments, raw: as before.
        ('#eval("1")', "code (#)"),
        ('f(#read("x"))', "code (#)"),
        ('[#read("x")]', "code (#)"),
        ('[std.eval("1")]', "'std'"),
        ('a $ #read("x") $', "bare $"),
        ('a // hidden "\n#read("x")', "comment"),
        ("a /* b */", "comment"),
        ("`raw`", "raw text"),
        ('"unclosed', "unclosed string"),
        ('"a\\"', "unclosed string"),
        # A name Typst would not know either: refused with a hint.
        ("nosuchthing(x)", "not a Typst math function or symbol"),
        ("x2", "not a Typst math function or symbol"),
        ("true", "not a Typst math function or symbol"),
    ],
)
def test_bypasses_are_refused_before_typst(source: str, why: str) -> None:
    with pytest.raises(MathSourceError) as caught:
        check_source(source)
    assert why in str(caught.value)


@pytest.mark.parametrize(
    "source",
    [
        "M_u <= phi M_n",
        "M_u = frac(w_u L^2, 8)",
        "K = (E A) / L mat(1, -1; -1, 1)",
        "sum_(i=1)^n x_i",
        "f'_c",
        "A_(s,min) >= 0.0018 b h",
        "x_1 + 2x + 3.14",
        "arrow.r.long",
        "a dots.c b",
        "x arrow.r.double y",
        'mat(delim: "[", 1, 2; 3, 4)',
        'vec(1, 2, delim: "[")',
        'cases(x &"if" y > 0, -x &"otherwise")',
        "lim_(x -> 0) sin(x) / x",
        "integral_0^1 f(x) dif x",
        "bold(F) = m bold(a)",
        "upright(d) x",
        "attach(x, t: 2, b: 1)",
        "RR, NN, ZZ",
        "alpha beta gamma Delta Omega",
        "sqrt(x) + root(3, x)",
        "abs(x) + norm(v) + floor(x) + ceil(x)",
        "lr(( frac(a, b) ))",
        "cancel(x) + overbrace(a + b, n)",
        'op("argmax", limits: x)',
        '"std.eval(\\"#$\\") is text" + x',
        "a \\$ b \\# c \\u{3b1}",
        "\u03b1 + \u03b2",  # Greek letters typed directly: one letter each
        "x\ny",
    ],
)
def test_math_still_passes(source: str) -> None:
    assert check_source(source) == source


def test_the_allowlist_is_typsts_math_scope_and_refuses_the_rest() -> None:
    assert mathrender.ALLOWED_NAMES.isdisjoint(mathrender.DENIED_NAMES)
    for name in ("std", "sys", "eval", "read", "import", "include", "plugin", "json", "csv"):
        assert name in mathrender.DENIED_NAMES
    for name in ("yaml", "toml", "xml", "cbor", "image", "query", "state", "counter", "context"):
        assert name in mathrender.DENIED_NAMES
    for name in ("frac", "sqrt", "mat", "alpha", "sum", "arrow", "sin", "quad", "RR"):
        assert name in mathrender.ALLOWED_NAMES


@needs_typst
def test_every_allowed_name_is_in_typsts_math_scope() -> None:
    """The allowlist names only what Typst's math scope has (no stale or invented names)."""
    unknown: list[str] = []
    for name in sorted(mathrender.ALLOWED_NAMES):
        try:
            mathrender.render(name, 20)
        except MathSourceError as exc:
            if "unknown variable" in str(exc):
                unknown.append(name)
    assert unknown == []


# ------------------------------------------------------------- the child process


@pytest.fixture
def renderer() -> Iterator[mathrender._Renderer]:  # pyright: ignore[reportPrivateUsage]
    """A renderer of its own (its own child), so these tests never disturb the shared one."""
    own = mathrender._Renderer()  # pyright: ignore[reportPrivateUsage]
    assert own.available()
    yield own
    own.close()


def _raw(renderer: Any, document: str, timeout: float) -> list[bytes]:
    """Compile a raw Typst document in the child, as if a source had slipped past the scanner."""
    renderer.available()
    return renderer._compile(document.encode(), timeout)  # pyright: ignore[reportPrivateUsage]


@needs_typst
def test_the_compile_runs_in_another_process(renderer: Any) -> None:
    renderer.render("x^2", 20.0, "#111111", False)
    worker = renderer._worker  # pyright: ignore[reportPrivateUsage]
    proc = worker._proc  # pyright: ignore[reportPrivateUsage]
    assert proc is not None and proc.pid != os.getpid()
    if os.name == "nt":
        assert worker.capped  # inside the memory-capped Job Object
    env = mathworker.child_environment()
    assert env["HTTPS_PROXY"] == env["https_proxy"] == mathworker.DEAD_PROXY
    assert not any(
        key.upper().startswith(("PYTHON", "TYPST_")) and key != "PYTHONIOENCODING" for key in env
    )


@needs_typst
@pytest.mark.skipif(os.name != "nt", reason="Windows priority classes")
def test_the_child_runs_at_the_hosts_priority(renderer: Any) -> None:
    """Below normal, a busy PC gave the child no time: it never started, no equation rendered."""
    import ctypes

    renderer.render("x^2", 20.0, "#111111", False)
    child = renderer._worker._proc  # pyright: ignore[reportPrivateUsage]
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetPriorityClass.argtypes = [ctypes.c_void_p]
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    host = kernel32.GetPriorityClass(kernel32.GetCurrentProcess())
    assert host != 0
    assert kernel32.GetPriorityClass(int(child._handle)) == host


@needs_typst
def test_a_runaway_compile_is_killed_and_the_renderer_is_free_at_once(renderer: Any) -> None:
    renderer.render("x", 20.0, "#111111", False)  # warm
    started = time.monotonic()
    with pytest.raises(mathrender._TimedOut):  # pyright: ignore[reportPrivateUsage]
        _raw(renderer, f"#{{ {LOOP} }}", 0.5)
    assert time.monotonic() - started < 3.0
    # The lock is free and a fresh child answers (the review: every later render was "busy").
    started = time.monotonic()
    out = renderer.render("y^3", 20.0, "#111111", False)
    assert out.width > 0 and time.monotonic() - started < 3.0
    assert renderer._worker.starts == 2  # pyright: ignore[reportPrivateUsage]


@needs_typst
def test_a_timed_out_source_is_refused_for_a_while_and_others_render(
    renderer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    slow = _fresh("slow")
    real = mathrender._document  # pyright: ignore[reportPrivateUsage]

    def document(source: str, size: float, color: str, display: bool) -> bytes:
        if source == slow:
            return f"#{{ {LOOP} }}\n#pagebreak()\nx\n".encode()
        return real(source, size, color, display)

    monkeypatch.setattr(mathrender, "_document", document)
    monkeypatch.setattr(mathrender, "RENDER_TIMEOUT", 0.5)
    before = renderer.generation
    with pytest.raises(MathSourceError, match="longer than 0.5 s"):
        renderer.render(slow, 20.0, "#111111", False)
    assert renderer.generation > before  # a passing failure: cached layouts measure again
    started = time.monotonic()
    with pytest.raises(MathSourceError, match="longer than"):
        renderer.render(slow, 20.0, "#111111", False)
    assert time.monotonic() - started < 0.2  # remembered: not tried again
    assert renderer.render(_fresh(), 20.0, "#111111", False).width > 0


@needs_typst
def test_memory_is_capped_and_the_host_survives(renderer: Any) -> None:
    with pytest.raises(MathSourceError, match="stopped the renderer"):
        _raw(renderer, '#let s = "a" * 900000000\n#s.len()\n', 20.0)
    with pytest.raises(MathSourceError, match="stopped the renderer"):
        _raw(renderer, '#let s = "a" * 300000000\n#let t = s + s\n#t.len()\n', 20.0)
    assert renderer.render(_fresh(), 20.0, "#111111", False).width > 0


@needs_typst
def test_deep_nesting_renders_in_the_child() -> None:
    """``frac(`` nested 222 deep overflowed a default stack and took the host process down."""
    source = "frac(" * 222 + "x" + ", y)" * 222
    assert len(source) <= mathrender.MAX_SOURCE_CHARS
    out = mathrender.render(source, 20)
    assert out.height > out.width


@needs_typst
def test_packages_are_not_downloaded(renderer: Any) -> None:
    with pytest.raises(MathSourceError) as caught:
        _raw(renderer, '#import "@preview/zz-not-a-real-pkg-9q:0.0.1": *\n', 20.0)
    message = str(caught.value)
    assert "failed to download package" in message
    assert re.search(r"refused|10061|111", message)  # the dead proxy, nothing left the machine
    with pytest.raises(MathSourceError, match="package not found"):
        _raw(renderer, '#import "@local/x:0.0.1": *\n', 5.0)


@needs_typst
def test_messages_carry_no_host_path(renderer: Any) -> None:
    with pytest.raises(MathSourceError) as caught:
        _raw(renderer, '#read("a.txt")\n', 5.0)
    message = str(caught.value)
    root = renderer._worker.root  # pyright: ignore[reportPrivateUsage]
    assert "file not found" in message and "<path>" in message
    assert root not in message and tempfile.gettempdir() not in message
    assert not re.search(r"[A-Za-z]:\\|\\\\\?\\", message)


@pytest.mark.parametrize(
    "text",
    [
        r"file not found (searched at \\?\C:\Users\me\AppData\Local\Temp\apesketch-math-x\a.txt)",
        r"file not found (searched at C:/Users/me/a.txt)",
        r"file not found (searched at /tmp/apesketch-math-x/a.txt)",
        r"file not found (searched at /home/me/a b.txt)",
        r"cannot read \\server\share\x.typ",
    ],
)
def test_paths_are_scrubbed(text: str) -> None:
    out = mathrender.scrub_paths(text)
    assert "<path>" in out
    assert not re.search(r"Users|apesketch-math|/tmp|/home|server", out)


def test_messages_without_paths_are_kept() -> None:
    for text in ("unknown variable: x", "expected integer, found content", "1/2/3 is a fraction"):
        assert mathrender.scrub_paths(text) == text


# ------------------------------------------------------------------ the lock rule


@pytest.fixture
def compiles(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, float]]:
    """Every compile of the shared renderer: (how deep in ``locked()``, its time limit)."""
    seen: list[tuple[int, float]] = []
    real = mathrender._RENDERER._compile  # pyright: ignore[reportPrivateUsage]

    def spy(document: bytes, timeout: float) -> list[bytes]:
        seen.append((mathrender._LOCAL.locked, timeout))  # pyright: ignore[reportPrivateUsage]
        return real(document, timeout)

    monkeypatch.setattr(mathrender._RENDERER, "_compile", spy)  # pyright: ignore[reportPrivateUsage]
    return seen


@needs_typst
def test_the_document_never_compiles_under_its_lock(compiles: list[tuple[int, float]]) -> None:
    doc = Document()
    doc.apply_dict(_text_op("t1", _fresh(), font_size=24, color="#1a4f8a"))
    doc.apply_dict(
        {"op": "add_equation", "equation_id": "e1", "source": _fresh("y"), "x": 0, "y": 0}
    )
    doc.apply_dict({"op": "set_equation_source", "equation_id": "e1", "font_size": 40})
    doc.apply_dict({"op": "set_equation_source", "equation_id": "e1", "source": _fresh("z")})
    doc.apply_batch(
        [
            _text_op("", _fresh("a")),
            {"op": "add_equation", "equation_id": "", "source": _fresh("b"), "x": 0, "y": 0},
            {
                "op": "add_shape",
                "shape_id": "",
                "shape": "rect",
                "x": 0,
                "y": 0,
                "width": 200,
                "height": 80,
                "blocks": [{"kind": "p", "runs": [{"text": _fresh("c"), "math": True}]}],
            },
        ],
        author="agent:a#1",
    )
    session = SketchSession()
    session.apply_dict(_text_op("t2", _fresh("d"), font_size=18))
    session.apply_batch([_text_op("t3", _fresh("e"))], author="human")
    # An undo restoring an agent's erased math replays it on a scratch copy.
    restored = _text_op("t4", _fresh("f"), author="agent:a#1")
    doc.apply_dict(restored)
    doc.apply_dict({"op": "erase_text", "text_id": "t4"})
    mathrender._RENDERER._cache.clear()  # pyright: ignore[reportPrivateUsage]
    before = len(compiles)
    assert doc.may_restore(restored)
    assert len(compiles) > before
    assert compiles, "the ops rendered nothing"
    assert [entry for entry in compiles if entry[0] != 0] == []


@needs_typst
def test_a_slow_equation_holds_up_its_own_writer_only(monkeypatch: pytest.MonkeyPatch) -> None:
    session = SketchSession()
    slow = _fresh("slow")
    real = mathrender._RENDERER._compile  # pyright: ignore[reportPrivateUsage]

    def compile_slowly(document: bytes, timeout: float) -> list[bytes]:
        if slow.encode() in document:
            time.sleep(1.5)
        return real(document, timeout)

    monkeypatch.setattr(mathrender._RENDERER, "_compile", compile_slowly)  # pyright: ignore[reportPrivateUsage]
    done: dict[str, float] = {}
    started = time.monotonic()

    def write_slow() -> None:
        session.apply_dict(_text_op("slow", slow))
        done["slow"] = time.monotonic() - started

    writer = threading.Thread(target=write_slow)
    writer.start()
    time.sleep(0.2)
    session.apply_dict(
        {
            "op": "add_text",
            "text_id": "plain",
            "content": "hola",
            "x": 0,
            "y": 0,
            "width": 90,
            "height": 30,
        }
    )
    done["plain"] = time.monotonic() - started
    writer.join()
    assert done["plain"] < 1.0 < done["slow"]  # the plain op did not wait for the render


@needs_typst
def test_a_render_missed_under_the_lock_compiles_short(compiles: list[tuple[int, float]]) -> None:
    with mathrender.locked():
        mathrender.render(_fresh(), 20)
    assert compiles == [(1, mathrender.LOCKED_RENDER_TIMEOUT)]


@needs_typst
def test_pinned_answers_are_read_back_without_compiling(compiles: list[tuple[int, float]]) -> None:
    good, bad = _fresh(), "frac(" + _fresh()
    with mathrender.prepare([(good, 20.0, None, False), (bad, 20.0, None, False)]):
        compiled = len(compiles)
        with mathrender.locked():
            assert mathrender.render(good, 20).width > 0
            with pytest.raises(MathSourceError, match="unclosed delimiter"):
                mathrender.render(bad, 20)
        assert len(compiles) == compiled  # under the lock: from the pins only
    assert mathrender._LOCAL.pins == {}  # pyright: ignore[reportPrivateUsage]


def test_math_per_op_is_capped() -> None:
    doc = Document()
    many = [f'x + "{index}"' for index in range(mathrender.MAX_OP_MATH_SOURCES + 1)]
    runs = [{"text": source, "math": True} for source in many]
    op = _text_op("t", "x")
    op["blocks"] = [{"kind": "p", "runs": runs}]
    with pytest.raises(BatchError, match=f"at most {mathrender.MAX_OP_MATH_SOURCES} distinct"):
        doc.apply_batch([op], author="human")
    with pytest.raises(DocumentError, match="distinct math sources"):
        doc.apply_dict(op)
    long_runs = [{"text": f'x + "{index:04d}{"a" * 1990}"', "math": True} for index in range(51)]
    op["blocks"] = [{"kind": "p", "runs": long_runs}]
    with pytest.raises(BatchError, match="characters of math"):
        doc.apply_batch([op], author="human")
    assert doc.page().texts == {} and doc.revision == 0


@needs_typst
def test_math_per_op_has_a_time_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    real = mathrender._RENDERER._compile  # pyright: ignore[reportPrivateUsage]

    def compile_slowly(document: bytes, timeout: float) -> list[bytes]:
        time.sleep(0.1)
        return real(document, timeout)

    monkeypatch.setattr(mathrender._RENDERER, "_compile", compile_slowly)  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(mathrender, "MATH_OP_BUDGET", 0.15)
    op = _text_op("t", "x")
    op["blocks"] = [{"kind": "p", "runs": [{"text": _fresh(), "math": True} for _ in range(4)]}]
    with pytest.raises(BatchError, match="took more than 0.15 s"):
        Document().apply_batch([op], author="human")


@needs_typst
def test_a_passing_failure_is_not_kept_in_a_tables_layout(monkeypatch: pytest.MonkeyPatch) -> None:
    source = _fresh("t")
    doc = Document()
    doc.apply_dict(
        {
            "op": "add_table",
            "table_id": "tb",
            "x": 0,
            "y": 0,
            "columns": [{"id": "c1", "width": 300}],
            "rows": [
                {
                    "id": "r1",
                    "cells": {
                        "c1": {"blocks": [{"kind": "p", "runs": [{"text": source, "math": True}]}]}
                    },
                }
            ],
        }
    )
    table = doc.page().tables["tb"]
    real: Callable[[bytes, float], list[bytes]] = mathrender._RENDERER._compile  # pyright: ignore[reportPrivateUsage]
    busy = [True]

    def flaky(document: bytes, timeout: float) -> list[bytes]:
        if busy[0]:
            raise mathrender._TransientError("the math renderer is busy; try again")  # pyright: ignore[reportPrivateUsage]
        return real(document, timeout)

    def math_parts() -> list[bool]:
        laid = tablelayout.cached_layout(table).cells[("r1", "c1")]
        return [run.math for line in laid.lines for run in line.runs]

    # Clear what the op itself rendered at the table's size, then fail once.
    mathrender._RENDERER._cache.clear()  # pyright: ignore[reportPrivateUsage]
    table.touch()
    monkeypatch.setattr(mathrender._RENDERER, "_compile", flaky)  # pyright: ignore[reportPrivateUsage]
    assert math_parts() == [False]  # laid out as its source text while busy
    busy[0] = False
    assert math_parts() == [True]  # measured again: the busy answer was not kept
