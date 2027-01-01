"""``brush_cases.json`` is what ``ink.js`` paints today.

The Android app ports the brush (ADR 0017 §5) and is tested against that file,
so a brush change that leaves it behind would let the two drift apart.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

import apeSketch.host

NODE = shutil.which("node")
STATIC = Path(apeSketch.host.__file__).parent / "static"
HERE = Path(__file__).parent


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_brush_fixture_is_current() -> None:
    assert NODE is not None
    done = subprocess.run(
        [NODE, str(HERE / "js" / "brush_cases.mjs"), str(STATIC)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    saved = (HERE / "fixtures" / "brush_cases.json").read_text(encoding="utf-8")
    assert json.loads(done.stdout) == json.loads(saved), "see tests/js/brush_cases.mjs"
