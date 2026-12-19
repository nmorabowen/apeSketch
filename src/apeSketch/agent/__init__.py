"""``apeSketch.agent``: the MCP door for agents that *use* a board (ADR 0016 §5, spec 0.7).

On the pattern of ``apeSection.agent``:

- ``bodies``: the tool bodies as plain dicts over a ``Backend``, testable
  without the SDK, and the error codes (``INVALID_ARGUMENT``, ``REFUSED``,
  ``STALE``, ``DETACHED``, ``UNAVAILABLE``);
- ``local``: ``LocalBackend``, a board file or a root's library opened here,
  read-only while a host holds it;
- ``attach``: ``AttachBackend``, the live host of a root, checked by root and
  pid on every call;
- ``server``: the MCP server over stdio, the only module that imports ``mcp``
  (the ``[mcp]`` extra);
- ``__main__``: ``python -m apeSketch.agent [--root DIR | --file BOARD] [--client NAME]``.

``SKILL.md`` beside this file tells an agent how to work on a board.
Importing this package does not import ``mcp``.
"""

from __future__ import annotations

from apeSketch.agent.attach import AttachBackend
from apeSketch.agent.bodies import (
    CODES,
    TOOLS,
    Backend,
    Detached,
    PageView,
    ToolError,
    call,
    failure,
    tools,
)
from apeSketch.agent.local import LocalBackend, file_host

__all__ = [
    "CODES",
    "TOOLS",
    "AttachBackend",
    "Backend",
    "Detached",
    "LocalBackend",
    "PageView",
    "ToolError",
    "call",
    "failure",
    "file_host",
    "tools",
]
