"""Host lifecycle: argument parsing, startup, attach, banner, shutdown.

``python -m apeSketch`` and the ``apeSketch`` console script land here
(via the compatibility re-export in ``apeSketch.host.server``).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import threading
import webbrowser
from collections.abc import Callable
from pathlib import Path
from typing import cast
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener

from apeSketch.assets import AssetStore
from apeSketch.document import Document
from apeSketch.errors import DocumentError
from apeSketch.host.asset_gc import gc_assets
from apeSketch.host.instance import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    PAIR_HOST,
    HostStamp,
    InstancePaths,
    clear_stamp,
    detect_lan_ip,
    ensure_gitignore,
    live_host,
    pair_requested,
    resolve_instance,
    wait_until_up,
    write_stamp,
)
from apeSketch.host.server import SessionHttpServer, bind_http
from apeSketch.host.session_store import SessionStore
from apeSketch.host.ws import serve_ws
from apeSketch.session import SketchSession
from apeSketch.substrate import title_from_filename


def _lan_ip() -> str:
    return detect_lan_ip()


def _resolve_startup_document(
    store: SessionStore,
    *,
    load: str | None,
    resume: bool,
) -> tuple[Document, str | None, str]:
    """Return (document, session_id, title) for host startup."""
    if load:
        candidate = Path(load)
        if candidate.is_file():
            return Document.load(candidate), None, candidate.stem
        meta, doc = store.load(load)
        return doc, meta.id, meta.title
    if resume:
        latest = store.latest()
        if latest is not None:
            meta, doc = store.load(latest.id)
            return doc, meta.id, meta.title
    return Document(), None, "Untitled"


def _open_bound_file(raw: str) -> tuple[Document, Path, str]:
    """Open ``raw`` for a file-bound host (ADR 0013); create it when missing."""
    path = Path(raw).expanduser().resolve()
    if path.is_file():
        document = Document.load(path)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        document = Document()
        document.save(path)
    return document, path, title_from_filename(path.name) or "Untitled"


def _exit_when_stdin_closes(on_close: Callable[[], None]) -> None:
    """Run ``on_close`` then exit once the parent closes our stdin (ADR 0013)."""

    def watch() -> None:
        try:
            while sys.stdin.buffer.read(4096):
                pass
        except (OSError, ValueError):
            pass
        try:
            on_close()
        finally:
            os._exit(0)

    threading.Thread(target=watch, name="apesketch-stdin-lifeline", daemon=True).start()


def write_live_stamp(
    paths: InstancePaths,
    http: SessionHttpServer,
    *,
    advertise_host: str,
) -> None:
    write_stamp(
        paths.stamp,
        HostStamp(
            pid=os.getpid(),
            http_port=int(http.server_address[1]),
            ws_port=int(http.ws_port),
            root=str(paths.root),
            advertise_host=advertise_host,
            http_only=http.http_only,
            agent_token=http.auth.agent_token,
        ),
    )


def _print_banner(
    session: SketchSession,
    paths: InstancePaths,
    *,
    advertise_host: str,
    http_port: int,
    http_only: bool,
    file_path: Path | None = None,
    pairing: bool = False,
) -> None:
    # The board on this machine is loopback; the LAN is open only while
    # pairing is on (ADR 0016 §6). The token is never printed.
    board_url = f"http://127.0.0.1:{http_port}/"
    print(f"apeSketch board    {board_url}", flush=True)
    print(f"apeSketch instance {paths.root}", flush=True)
    print(f"apeSketch pair     http://127.0.0.1:{http_port}/pair", flush=True)
    if pairing:
        print(f"apeSketch lan      http://{advertise_host}:{http_port}/ (pairing on)", flush=True)
    else:
        print("apeSketch lan      off (open /pair, or POST /api/pair/start, to pair)", flush=True)
    print(f"apeSketch room     {session.room_code}", flush=True)
    if file_path is not None:
        print(f"apeSketch file     {file_path}", flush=True)
    elif session.session_id:
        print(
            f"apeSketch session  {session.session_id} · {session.session_title}",
            flush=True,
        )
    else:
        print(f"apeSketch sessions {paths.sessions}", flush=True)
    if http_only:
        print("apeSketch mode     HTTP only (no WS)", flush=True)


def request_pairing(stamp: HostStamp, *, on: bool = True) -> dict[str, object] | None:
    """Ask a live host to start (or stop) pairing, with the agent token from its stamp."""
    if not stamp.agent_token:
        return None
    route = "start" if on else "stop"
    request = Request(
        f"http://127.0.0.1:{stamp.http_port}/api/pair/{route}",
        data=b"{}",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {stamp.agent_token}",
        },
        method="POST",
    )
    try:
        with build_opener(ProxyHandler({})).open(request, timeout=10) as response:
            parsed: object = json.loads(response.read().decode("utf-8"))
    except (URLError, TimeoutError, OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(parsed, dict):
        return None
    return {str(k): v for k, v in cast("dict[object, object]", parsed).items()}


def _attach_existing(
    stamp: HostStamp, paths: InstancePaths, *, no_browser: bool, pair: bool = False
) -> None:
    print(f"apeSketch attach   http://127.0.0.1:{stamp.http_port}/", flush=True)
    print(f"apeSketch instance {paths.root}", flush=True)
    print(f"apeSketch pid      {stamp.pid}", flush=True)
    if pair:
        info = request_pairing(stamp)
        if info is None:
            print("apeSketch lan      could not start pairing on the live host", flush=True)
        else:
            host, port = info.get("lan_host"), info.get("lan_http_port")
            print(f"apeSketch lan      http://{host}:{port}/ (pairing on)", flush=True)
    if not no_browser:
        webbrowser.open(f"http://127.0.0.1:{stamp.http_port}/")


def gc_assets_main(argv: list[str]) -> int:
    """``apeSketch gc-assets``: list or remove assets no saved session uses.

    Returns the exit code: 0 done, 2 refused (a live host on the root, or a
    document that cannot be read). ``--dry-run`` removes nothing and is
    allowed beside a live host.
    """
    parser = argparse.ArgumentParser(
        prog="apeSketch gc-assets",
        description="Remove assets that no session document in the root's library references.",
    )
    parser.add_argument("--root", default=None, help="instance directory")
    parser.add_argument("--sessions", default=None, help="session library directory")
    parser.add_argument("--assets", default=None, help="asset directory")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="print what would be removed and remove nothing",
    )
    parser.add_argument(
        "--also",
        action="append",
        default=[],
        metavar="PATH",
        help="also count the images of this document file or folder as in use "
        "(a --file board kept outside the library); repeatable",
    )
    args = parser.parse_args(argv)
    paths = resolve_instance(root=args.root, sessions=args.sessions, assets=args.assets)
    if not args.dry_run and live_host(paths) is not None:
        print(
            f"apeSketch gc-assets: a host is running on {paths.root}; its board may use "
            "images no autosave has written yet. Stop it, or pass --dry-run.",
            file=sys.stderr,
        )
        return 2
    try:
        report = gc_assets(
            paths.sessions,
            paths.assets,
            dry_run=args.dry_run,
            also=[Path(p) for p in args.also],
        )
    except DocumentError as exc:
        print(f"apeSketch gc-assets: {exc}; nothing removed.", file=sys.stderr)
        return 2
    verb = "remove" if report.removed else "would remove"
    for asset_id in report.stale:
        print(f"{verb} {asset_id}")
    print(
        f"apeSketch gc-assets: {report.documents} documents, "
        f"{len(report.referenced)} assets in use, "
        f"{len(report.stale)} unreferenced ({report.stale_bytes} bytes) "
        f"{'removed' if report.removed else 'would be removed (dry run)'}",
        flush=True,
    )
    return 0


def main(argv: list[str] | None = None) -> None:
    args_in = list(sys.argv[1:] if argv is None else argv)
    if args_in and args_in[0] == "gc-assets":
        code = gc_assets_main(args_in[1:])
        if code:
            raise SystemExit(code)
        return
    parser = argparse.ArgumentParser(description="apeSketch ink Session host")
    parser.add_argument(
        "--host",
        default=None,
        help=f"bind address (default {DEFAULT_HOST}; {PAIR_HOST} with --pair)",
    )
    parser.add_argument(
        "--pair",
        action="store_true",
        help=f"start with pairing on: listen on the LAN ({PAIR_HOST}) so a tablet can "
        "join; also APESKETCH_PAIR=1. Without it the host is loopback only until "
        "POST /api/pair/start (the board's Pair tablet button)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_PORT,
        help="preferred HTTP port (0 = ephemeral; busy preferred pair uses the next)",
    )
    parser.add_argument("--ws-port", type=int, default=None, help="defaults to HTTP port + 1")
    parser.add_argument("--root", default=None, help="instance directory (sessions/assets/perf)")
    parser.add_argument("--sessions", default=None, help="session library directory")
    parser.add_argument("--assets", default=None, help="asset directory")
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument(
        "--http-only",
        action="store_true",
        help="serve HTTP board without WebSocket (POST /api/op only)",
    )
    parser.add_argument(
        "--load",
        default=None,
        help="open a saved session id or a document path (.ape, .ape.json, ...)",
    )
    parser.add_argument(
        "--file",
        default=None,
        help="bind the board to this .ape file: open it (or create it) "
        "and save every change back to it",
    )
    parser.add_argument(
        "--exit-with-stdin",
        action="store_true",
        help="save and exit when stdin closes (for a parent app such as the "
        "desktop shell)",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="open the most recently updated saved session",
    )
    args = parser.parse_args(args_in)
    if args.file and (args.load or args.resume):
        parser.error("--file cannot be combined with --load or --resume")
    pair = bool(args.pair) or pair_requested()
    bind = args.host if args.host else (PAIR_HOST if pair else DEFAULT_HOST)

    # Workbench may assign server.SESSIONS_DIR / server.ASSET_DIR before main().
    from apeSketch.host import server as server_mod

    paths = resolve_instance(
        root=args.root,
        sessions=args.sessions or server_mod.SESSIONS_DIR,
        assets=args.assets or server_mod.ASSET_DIR,
    )
    existing = live_host(paths)
    if existing is not None:
        _attach_existing(existing, paths, no_browser=args.no_browser, pair=pair)
        return

    ensure_gitignore(paths.root)
    store = SessionStore(paths.sessions)
    file_path: Path | None = None
    if args.file:
        document, file_path, session_title = _open_bound_file(args.file)
        session_id = None
    else:
        document, session_id, session_title = _resolve_startup_document(
            store,
            load=args.load,
            resume=args.resume,
        )
    session = SketchSession(document, assets=AssetStore(paths.assets))
    session.bind_session(session_id, session_title)
    advertise = _lan_ip()
    planned_ws = args.ws_port if args.ws_port is not None else (
        0 if args.port == 0 else args.port + 1
    )

    http = bind_http(
        bind,
        args.port,
        session,
        advertise_host=advertise,
        ws_port=planned_ws,
        store=store,
        instance=paths,
        http_only=args.http_only,
        file_path=file_path,
    )
    http_port = int(http.server_address[1])
    if args.ws_port is None:
        http.ws_port = 0 if args.port == 0 else http_port + 1
    _thread = threading.Thread(target=http.serve_forever, daemon=True)
    _thread.start()
    if not wait_until_up(http_port):
        http.shutdown()
        http.server_close()
        raise OSError(f"apeSketch HTTP host did not answer on port {http_port}")
    write_live_stamp(paths, http, advertise_host=advertise)
    _print_banner(
        session,
        paths,
        advertise_host=advertise,
        http_port=http_port,
        http_only=args.http_only,
        file_path=file_path,
        pairing=http.auth.lan_open,
    )

    if not args.no_browser:
        webbrowser.open(f"http://127.0.0.1:{http_port}/")

    # The stdin lifeline can stop the host while the WS is still binding;
    # the lock keeps a late on_ws_bound from rewriting a cleared stamp.
    stamp_lock = threading.Lock()
    stopping = False

    def shutdown() -> None:
        nonlocal stopping
        with stamp_lock:
            if stopping:
                return
            stopping = True
            http.flush_autosave()
            clear_stamp(paths.stamp)
        http.shutdown()
        http.server_close()

    if args.exit_with_stdin:
        _exit_when_stdin_closes(shutdown)

    if args.http_only:
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
        finally:
            shutdown()
        return

    def on_ws_bound(bound: int) -> None:
        with stamp_lock:
            if stopping:
                return
            http.ws_port = bound
            write_live_stamp(paths, http, advertise_host=advertise)
        # The room code and token stay off stdout (launchers log it).
        print(f"apeSketch ws       ws://127.0.0.1:{bound}/ws", flush=True)

    try:
        asyncio.run(
            serve_ws(
                session,
                bind,
                http.ws_port,
                on_bound=on_ws_bound,
                auth=http.auth,
                control=http.ws_control,
            )
        )
    except KeyboardInterrupt:
        pass
    finally:
        shutdown()


if __name__ == "__main__":
    main()
