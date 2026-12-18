"""The MCP server through the ``mcp`` package's own client (spec 0.7).

In memory: the tools are listed, a call round-trips with the envelope as
``structuredContent``, a failure is a tool error, ``render`` answers an image
block. Over real stdio: ``python -m apeSketch.agent --file`` serves this
tree's code. Skips when ``mcp`` (the ``[mcp]`` extra) is not installed.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

if importlib.util.find_spec("mcp") is None:  # pragma: no cover - dev installs mcp
    pytest.skip("the mcp package is not installed (the [mcp] extra)", allow_module_level=True)

import anyio
from agentkit import text_op
from mcp import Client, ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from apeSketch.agent import __main__ as entry
from apeSketch.agent import bodies
from apeSketch.agent.local import LocalBackend
from apeSketch.agent.server import build_server
from apeSketch.document import Document

SRC = Path(__file__).resolve().parents[2] / "src"
HAS_PNG = importlib.util.find_spec("resvg_py") is not None


def _board(tmp_path: Path) -> LocalBackend:
    path = tmp_path / "board.ape"
    Document().save(path)
    return LocalBackend(file=path, client="srv")


def test_lists_the_tools_and_round_trips_a_call(tmp_path: Path) -> None:
    backend = _board(tmp_path)

    async def scenario() -> dict[str, Any]:
        async with Client(build_server(backend)) as client:
            listed = await client.list_tools()
            names = [tool.name for tool in listed.tools]
            assert names == [spec.name for spec in bodies.TOOLS]
            done = await client.call_tool(
                "apply", {"ops": [text_op("via mcp", 0, 0, 120, 40)], "base_revision": 0}
            )
            assert done.is_error is False
            structured = done.structured_content
            assert structured is not None and structured["ok"] is True
            text = done.content[0]
            assert json.loads(getattr(text, "text"))["rev"] == 1
            stale = await client.call_tool(
                "apply", {"ops": [text_op("x", 0, 0, 90, 40)], "base_revision": 7}
            )
            assert stale.is_error is True
            assert stale.structured_content is not None
            return stale.structured_content

    error = anyio.run(scenario)
    assert error["error"]["code"] == "STALE" and error["revision"] == 1
    assert backend.session.document.revision == 1


@pytest.mark.skipif(not HAS_PNG, reason="the [render] extra is not installed")
def test_render_answers_an_image_block(tmp_path: Path) -> None:
    backend = _board(tmp_path)
    bodies.call(
        backend, "apply", {"ops": [text_op("look", 10, 10, 120, 40)], "base_revision": 0}
    )

    async def scenario() -> Any:
        async with Client(build_server(backend)) as client:
            return await client.call_tool("render", {"fit": "content"})

    shot = anyio.run(scenario)
    kinds = [block.type for block in shot.content]
    assert kinds == ["text", "image"]
    assert getattr(shot.content[1], "mime_type") == "image/png"
    assert shot.structured_content is not None
    assert "png_base64" not in shot.structured_content
    assert shot.structured_content["pixel_to_page"]["page_per_px_x"] > 0


def test_python_m_apesketch_agent_serves_over_stdio(tmp_path: Path) -> None:
    path = tmp_path / "board.ape"
    Document().save(path)
    env = {
        **os.environ,
        "PYTHONPATH": str(SRC),
        "APESKETCH_USER_DATA": str(tmp_path / "user-data"),
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "apeSketch.agent", "--file", str(path), "--client", "stdio"],
        env=env,
    )

    async def scenario() -> tuple[list[str], dict[str, Any]]:
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                listed = await session.list_tools()
                done = await session.call_tool(
                    "apply", {"ops": [text_op("stdio", 0, 0, 90, 40)], "base_revision": 0}
                )
                assert done.structured_content is not None
                return [tool.name for tool in listed.tools], done.structured_content

    names, done = anyio.run(scenario)
    assert "wait_for_change" in names and done["ok"] is True
    saved = Document.load(path)
    (obj,) = saved.page().objects()
    assert obj.author == "agent:stdio#1"


def test_entry_point_usage_and_failures(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert entry.main(["--client", "bad name!"]) == entry.EXIT_USAGE
    assert entry.main(["--file", str(tmp_path / "missing.ape")]) == entry.EXIT_FAILED
    assert "no such file" in capsys.readouterr().err
    assert entry.main(["--root", "a", "--file", "b"]) == entry.EXIT_USAGE
