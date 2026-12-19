"""Fixtures for the MCP door's tests (spec 0.7).

``tests/`` goes on ``sys.path`` so these tests import ``livehost`` as the
others do. No test here looks at a real desktop shell's hosts: every test
points ``APESKETCH_USER_DATA`` (where ``file_host`` looks for file-bound
hosts) at an empty folder of its own.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

TESTS = Path(__file__).resolve().parents[1]
if str(TESTS) not in sys.path:
    sys.path.insert(0, str(TESTS))


@pytest.fixture(autouse=True)
def _private_user_data(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("APESKETCH_USER_DATA", str(tmp_path / "user-data"))
