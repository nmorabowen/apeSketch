"""``python -m apeSketch.agent``: the MCP server over stdio (ADR 0016 §5, spec 0.7).

::

    python -m apeSketch.agent [--root DIR | --file BOARD] [--client NAME] [--assets DIR]

- ``--root DIR`` (default: the instance root ``python -m apeSketch`` would use,
  ``APESKETCH_ROOT`` or ``./.apeSketch``): **attach mode** when a live host
  answers for the root (``host.json``, ``instance.live_host``), else **local
  mode** on the root's session library;
- ``--file BOARD``: attach mode on the file-bound host that holds ``BOARD``
  (ADR 0013), when one is live; else local mode on the file;
- ``--client NAME``: the ``<client>`` of the actor ``agent:<client>#<n>``
  (default ``mcp``); in attach mode the host assigns ``#<n>``.

The mode is decided once, at start. A host that goes away later is
``DETACHED`` (attach mode) or makes local writes ``REFUSED`` (local mode);
neither switches mode silently.

Exit codes: 0 when the client hung up; 1 when the board or host could not be
opened (the reason on stderr); 2 for a usage error or a missing ``mcp``
package (the ``[mcp]`` extra).
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from apeSketch.agent.attach import AttachBackend
from apeSketch.agent.bodies import DEFAULT_CLIENT, Backend, ToolError
from apeSketch.agent.local import LocalBackend, file_host
from apeSketch.host.auth import CLIENT_PATTERN
from apeSketch.host.instance import live_host, resolve_instance

EXIT_OK: Final = 0
EXIT_FAILED: Final = 1
EXIT_USAGE: Final = 2

PROG: Final = "python -m apeSketch.agent"


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        prog=PROG, description="Serve an apeSketch board to an agent as MCP tools over stdio."
    )
    where = result.add_mutually_exclusive_group()
    where.add_argument(
        "--root", help="instance root: attach to its live host, else its session library"
    )
    where.add_argument(
        "--file", help="a board file (.ape, .ape.json, .apesketch.json): its host, else the file"
    )
    result.add_argument(
        "--client",
        default=DEFAULT_CLIENT,
        help=f"who you are: the actor is agent:<client>#<n> (default {DEFAULT_CLIENT})",
    )
    result.add_argument("--assets", help="local mode: the asset folder images are read from")
    return result


def _note(message: str) -> None:
    print(f"apeSketch.agent: {message}", file=sys.stderr, flush=True)


def backend(
    root: str | None, file: str | None, client: str, assets: str | None = None
) -> Backend:
    """The backend the command line asks for; ``ToolError`` / ``ValueError`` naming why not."""
    if file is not None:
        stamp = file_host(file)
        if stamp is not None:
            return AttachBackend(stamp.root, client=client)
        if not Path(file).expanduser().is_file():
            raise ValueError(f"--file {file}: no such file")
        return LocalBackend(file=file, client=client, assets=assets)
    paths = resolve_instance(root=root)
    if live_host(paths) is not None:
        return AttachBackend(paths.root, client=client)
    return LocalBackend(root=paths.root, client=client, assets=assets)


def main(argv: Sequence[str] | None = None) -> int:
    try:
        args = parser().parse_args(argv)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else EXIT_USAGE
    if not CLIENT_PATTERN.match(args.client):
        _note("usage error: --client must be 1-40 letters, digits, '.', '_' or '-'")
        return EXIT_USAGE
    if importlib.util.find_spec("mcp") is None:
        _note("the MCP server needs the mcp package: pip install 'apeSketch[mcp]'")
        return EXIT_USAGE
    try:
        chosen = backend(args.root, args.file, args.client, args.assets)
    except ToolError as exc:
        _note(f"{exc.code}: {exc.message}")
        return EXIT_FAILED
    except (OSError, ValueError) as exc:
        _note(str(exc))
        return EXIT_FAILED
    described = chosen.describe()
    _note(f"{described['mode']} mode as {chosen.actor}")

    from apeSketch import __version__
    from apeSketch.agent.server import run_stdio

    try:
        run_stdio(chosen, version=__version__)
    except Exception as exc:
        _note(f"the server stopped: {type(exc).__name__}: {exc}")
        return EXIT_FAILED
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
