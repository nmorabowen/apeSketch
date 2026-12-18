"""Shared test fixtures."""

from __future__ import annotations

import os
from pathlib import Path

import pytest


@pytest.fixture
def real_board() -> Path:
    """A private copy of a real board (schema v0, 126 objects on p0).

    The board is never part of the repo. Point ``APESKETCH_REAL_BOARD`` at a
    copied ``document.apesketch.json`` to run the tests that use it; they
    skip when the variable is unset or the file is absent.
    """
    raw = os.environ.get("APESKETCH_REAL_BOARD", "").strip()
    if not raw:
        pytest.skip("APESKETCH_REAL_BOARD is not set")
    path = Path(raw)
    if not path.is_file():
        pytest.skip(f"APESKETCH_REAL_BOARD points at no file: {path}")
    return path
