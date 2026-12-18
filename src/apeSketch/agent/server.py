"""The MCP server over a ``Backend``: the only module that imports ``mcp`` (ADR 0016 §5).

``build_server(backend)`` is an MCP SDK low-level ``Server`` with two
handlers, each a thin shell over ``apeSketch.agent.bodies``:

- ``tools/list`` lists ``bodies.tools()``;
- ``tools/call`` runs ``bodies.call`` in a worker thread (a call may wait on
  the host, or block up to 60 s in ``wait_for_change``) and answers
  :func:`reply`: the envelope as ``structuredContent`` and as JSON text, a
  tool error (``isError``) for every failure envelope, as apeSection does.
  ``render``'s PNG goes out as an image content block, not in the JSON.

``serve_stdio(server)`` serves one client over stdin and stdout.

The SDK is the 2.x line (``[mcp]`` extra ``mcp>=2.0,<3``): its low-level
server takes its handlers in the constructor (``on_list_tools``,
``on_call_tool``) and its types are snake_case pydantic models, so this
module does not run on 1.x. apeSection pins 1.x for a reason of its own
(Starlette's ``TestClient`` under ``httpx2``), which apeSketch does not have.
"""

# ``mcp`` is an optional extra: where it is not installed (the system Python pyright may
# resolve against) its names are unknown, and only this module would say so.
# pyright: reportMissingImports=false, reportUnknownMemberType=false
# pyright: reportUnknownVariableType=false, reportUnknownParameterType=false
# pyright: reportUnknownArgumentType=false

from __future__ import annotations

import json
from typing import Any, Final

import anyio
import anyio.to_thread
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from apeSketch.agent.bodies import Backend, Envelope, call, tools

SERVER_NAME: Final = "apeSketch"

INSTRUCTIONS: Final = (
    "apeSketch's shared whiteboard (ADR 0016). Every reply is an envelope: "
    "{ok: true, ...result, revision} or {ok: false, error: {code, message, ...}}; a failure "
    "is a tool error. Codes: INVALID_ARGUMENT (fix the call), REFUSED (the state said no), "
    "STALE (re-read error.changed, retry), DETACHED (host gone or restarted: reattach), "
    "UNAVAILABLE. Read page_get, plan, then one apply with base_revision; render and look. "
    "See SKILL.md in apeSketch.agent."
)


def reply(envelope: Envelope) -> types.CallToolResult:
    """The ``CallToolResult`` of one envelope; ``render``'s PNG as an image block."""
    data = dict(envelope)
    png: object = data.pop("png_base64", None)
    text = json.dumps(data, ensure_ascii=False, allow_nan=False)
    content: list[types.TextContent | types.ImageContent] = [
        types.TextContent(type="text", text=text)
    ]
    if isinstance(png, str):
        content.append(types.ImageContent(type="image", data=png, mime_type="image/png"))
    return types.CallToolResult(
        content=list(content),
        structured_content=data,
        is_error=data.get("ok") is not True,
    )


def build_server(backend: Backend, *, version: str = "") -> Server[Any]:
    """An MCP server whose tools are ``bodies.TOOLS`` over ``backend``."""

    async def list_tools(
        ctx: Any, params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        del ctx, params
        return types.ListToolsResult(
            tools=[types.Tool.model_validate(tool) for tool in tools()]
        )

    async def call_tool(ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        del ctx
        arguments: object = params.arguments if params.arguments is not None else {}
        envelope = await anyio.to_thread.run_sync(call, backend, params.name, arguments)
        return reply(envelope)

    return Server(
        SERVER_NAME,
        version=version,
        instructions=INSTRUCTIONS,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
    )


async def serve_stdio(server: Server[Any]) -> None:
    """Serve ``server`` to one client over stdin and stdout, until it hangs up."""
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def run_stdio(backend: Backend, *, version: str = "") -> None:
    anyio.run(serve_stdio, build_server(backend, version=version))
