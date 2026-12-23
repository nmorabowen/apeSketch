"""The page bar and page list (``tests/js/page_bar.mjs``, under node).

With many pages the bar used to scroll its own buttons out of reach and cut
the names; the list finds a page by name or number and drags pages into order.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

import apeSketch.host

NODE = shutil.which("node")
STATIC = Path(apeSketch.host.__file__).parent / "static"
SCRIPT = Path(__file__).parent / "js" / "page_bar.mjs"

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


@pytest.fixture(scope="module")
def bar() -> dict[str, Any]:
    assert NODE is not None
    done = subprocess.run(
        [NODE, str(SCRIPT), str(STATIC)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout)
    return result


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ("empty", ["p0", "p1", "p2", "p3", "p4"]),
        ("no_accents", ["p1"]),
        ("words_in_any_order", ["p3"]),
        ("number", ["p4"]),
        ("symbols", ["p4"]),
        ("nothing", []),
    ],
)
def test_the_search_finds_pages(bar: dict[str, Any], case: str, expected: list[str]) -> None:
    assert bar["search"][case] == expected


def test_previous_and_next_stop_at_the_ends(bar: dict[str, Any]) -> None:
    assert bar["step"] == ["c", "a", None, None, None]


def test_a_dropped_page_lands_where_the_line_showed(bar: dict[str, Any]) -> None:
    start = ["a", "b", "c", "d"]
    assert len(bar["drops"]) == 20
    for drop in bar["drops"]:
        pid, before = drop["pid"], drop["before"]
        want = start
        if before != pid:
            want = [p for p in start if p != pid]
            want.insert(len(want) if before is None else want.index(before), pid)
        assert drop["order"] == want, drop
        assert drop["sent"] == (want != start), drop
