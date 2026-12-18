"""One Session host per instance root (ADR 0007).

Preferred ports 9966/9967 are a default, not machine identity.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import ProxyHandler, build_opener

DEFAULT_HOST = "127.0.0.1"
"""Loopback by default (ADR 0016 §6): the LAN is opened by pairing, not at start."""
PAIR_HOST = "0.0.0.0"
"""What ``--pair`` (or ``APESKETCH_PAIR=1``) binds at start."""
DEFAULT_PORT = 9966
HOST_STAMP_NAME = "host.json"
PORT_SEARCH_SPAN = 80


@dataclass(frozen=True)
class InstancePaths:
    root: Path
    sessions: Path
    assets: Path
    perf: Path
    stamp: Path


@dataclass(frozen=True)
class HostStamp:
    pid: int
    http_port: int
    ws_port: int
    root: str
    advertise_host: str
    http_only: bool = False
    #: Local agents write with it (ADR 0016 §6). Only this file carries it,
    #: and ``write_stamp`` makes the file readable by its owner only.
    agent_token: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "pid": self.pid,
            "http_port": self.http_port,
            "ws_port": self.ws_port,
            "root": self.root,
            "advertise_host": self.advertise_host,
            "http_only": self.http_only,
            "agent_token": self.agent_token,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> HostStamp | None:
        pid = data.get("pid")
        http_port = data.get("http_port")
        ws_port = data.get("ws_port", 0)
        root = data.get("root")
        advertise = data.get("advertise_host", "127.0.0.1")
        http_only = data.get("http_only", False)
        agent_token = data.get("agent_token", "")
        if not isinstance(pid, int) or pid <= 0:
            return None
        if not isinstance(http_port, int) or http_port <= 0:
            return None
        if not isinstance(ws_port, int) or ws_port < 0:
            return None
        if not isinstance(root, str) or not root:
            return None
        if not isinstance(advertise, str) or not advertise:
            advertise = "127.0.0.1"
        if not isinstance(http_only, bool):
            http_only = False
        if not isinstance(agent_token, str):
            agent_token = ""
        return cls(
            pid=pid,
            http_port=http_port,
            ws_port=ws_port,
            root=root,
            advertise_host=advertise,
            http_only=http_only,
            agent_token=agent_token,
        )


def _as_path(value: str | Path | None) -> Path | None:
    if value is None:
        return None
    path = Path(value).expanduser()
    return path


def _env_path(name: str) -> Path | None:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return None
    return Path(raw.strip()).expanduser()


def same_root(left: Path, right: Path) -> bool:
    try:
        a = os.path.normcase(str(left.resolve()))
        b = os.path.normcase(str(right.resolve()))
    except OSError:
        a = os.path.normcase(str(left))
        b = os.path.normcase(str(right))
    return a == b


def resolve_instance(
    *,
    root: str | Path | None = None,
    sessions: str | Path | None = None,
    assets: str | Path | None = None,
    cwd: Path | None = None,
) -> InstancePaths:
    """Map CLI / env / workbench folders onto one instance tree."""
    base = (cwd if cwd is not None else Path.cwd()).resolve()
    root_path = _as_path(root) or _env_path("APESKETCH_ROOT")
    sessions_path = _as_path(sessions) or _env_path("APESKETCH_SESSION_SKETCHES")
    assets_path = _as_path(assets) or _env_path("APESKETCH_ASSETS")

    if root_path is None and sessions_path is not None:
        root_path = sessions_path.expanduser().resolve().parent
    if root_path is None:
        root_path = base / ".apeSketch"
    root_path = root_path.expanduser().resolve()

    workbench_files = root_path / "files"
    workbench_pictures = root_path / "pictures"
    if sessions_path is None and workbench_files.is_dir():
        sessions_path = workbench_files
    if assets_path is None and workbench_pictures.is_dir():
        assets_path = workbench_pictures

    if sessions_path is None:
        sessions_path = root_path / "sessions"
    else:
        sessions_path = sessions_path.expanduser().resolve()
    if assets_path is None:
        assets_path = root_path / "assets"
    else:
        assets_path = assets_path.expanduser().resolve()

    return InstancePaths(
        root=root_path,
        sessions=sessions_path,
        assets=assets_path,
        perf=root_path / "perf",
        stamp=root_path / HOST_STAMP_NAME,
    )


#: Largest value either platform treats as a pid (a Windows DWORD; POSIX pid_t
#: is narrower still). A bigger number came from a corrupt stamp, and ctypes
#: would silently wrap it onto an unrelated pid.
_PID_MAX = 0xFFFFFFFF
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_ERROR_ACCESS_DENIED = 5
_STILL_ACTIVE = 259

_kernel32_lib: Any = None


def _kernel32() -> Any:
    """kernel32 with ``use_last_error=True``, so a denied probe is not misread
    through ctypes' own intervening calls. The platform guard lives here, not
    only in the caller: pyright checks this body on every platform."""
    if sys.platform != "win32":
        raise RuntimeError("Windows only")
    global _kernel32_lib
    if _kernel32_lib is None:
        import ctypes
        from ctypes import wintypes

        lib = ctypes.WinDLL("kernel32", use_last_error=True)
        lib.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        lib.OpenProcess.restype = wintypes.HANDLE
        lib.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        lib.GetExitCodeProcess.restype = wintypes.BOOL
        lib.CloseHandle.argtypes = [wintypes.HANDLE]
        lib.CloseHandle.restype = wintypes.BOOL
        _kernel32_lib = lib
    return _kernel32_lib


def _win_pid_alive(pid: int) -> bool:
    """Ask Windows whether ``pid`` is running, without touching the process.

    ``os.kill(pid, 0)`` is not a probe on Windows: signal 0 is
    ``CTRL_C_EVENT``, which CPython routes to ``GenerateConsoleCtrlEvent``. Its
    answer depends on the caller's console, not on the pid: from a terminal
    it fails with WinError 87 for a live host started elsewhere, so the host
    read as dead and a second one took over its root (ADR 0007), and on
    Python 3.11 the failed call falls through to ``TerminateProcess`` and
    kills that host; for the caller's own children it succeeds, dead or not.

    An exited process whose handle someone still holds (a parent's ``Popen``)
    can still be opened, so the exit code decides; a process that exited with
    code 259 (``STILL_ACTIVE``) still reads as alive.
    """
    if sys.platform != "win32":
        raise RuntimeError("Windows only")
    import ctypes
    from ctypes import wintypes

    kernel32 = _kernel32()
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        # Denied means it exists and belongs to someone else.
        return ctypes.get_last_error() == _ERROR_ACCESS_DENIED
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == _STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def pid_alive(pid: int) -> bool:
    """True when ``pid`` looks like a running process. Observes only, never
    signals. Errs toward alive (a process we may not open counts as alive);
    ``live_host`` confirms over HTTP, so a wrong "alive" costs one probe."""
    if pid <= 0 or pid > _PID_MAX:
        return False
    if sys.platform == "win32":
        return _win_pid_alive(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, OverflowError):
        return False
    return True


def read_stamp(path: Path) -> HostStamp | None:
    if not path.is_file():
        return None
    try:
        parsed: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(parsed, dict):
        return None
    return HostStamp.from_dict({str(k): v for k, v in parsed.items()})


def write_stamp(path: Path, stamp: HostStamp) -> None:
    """Write the stamp, readable and writable by its owner only (it holds the agent token).

    POSIX: mode 0600 from creation. Windows: the file's ACL is cut to the
    current user (``restrict_to_owner``) before the token is written into it.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(stamp.to_dict(), indent=2) + "\n").encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o600)
    os.close(fd)
    restrict_to_owner(path)
    # Truncate and write in place: the file keeps the ACL just set.
    with open(path, "r+b") as handle:
        handle.truncate(0)
        handle.write(data)


_RESTRICTED: set[str] = set()
_CREATE_NO_WINDOW = 0x08000000


def restrict_to_owner(path: Path) -> bool:
    """Make ``path`` readable and writable by the current user only, as far as the OS allows.

    POSIX: ``chmod 600``. Windows: ``icacls`` drops inherited entries and
    grants the current user full control, once per file per process (the
    stamp is rewritten in place, so its ACL stays). Returns False when it
    could not be done; the file is then as private as its folder.
    """
    if sys.platform != "win32":
        try:
            os.chmod(path, 0o600)
        except OSError:
            return False
        return True
    key = os.path.normcase(str(path))
    if key in _RESTRICTED:
        return True
    user = os.environ.get("USERNAME", "")
    domain = os.environ.get("USERDOMAIN", "")
    if not user:
        return False
    principal = f"{domain}\\{user}" if domain else user
    try:
        done = subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", f"{principal}:F"],
            capture_output=True,
            timeout=15,
            check=False,
            creationflags=_CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if done.returncode != 0:
        return False
    _RESTRICTED.add(key)
    return True


#: What a host keeps out of git in its instance root: its own stamp and perf
#: records. Sessions and assets are the work product and stay trackable.
GITIGNORE_NAME = ".gitignore"
GITIGNORE_BODY = f"{HOST_STAMP_NAME}\nperf/\n"


def ensure_gitignore(root: Path) -> bool:
    """Write ``<root>/.gitignore`` when the root has none; never touch one.

    Returns True when this call created it. A ``.gitignore`` the owner (or an
    earlier run) left there is theirs, so it is left alone even if it does not
    list ``host.json``. Creation is exclusive, so two hosts racing do not
    clobber each other. LF endings on every platform.
    """
    root.mkdir(parents=True, exist_ok=True)
    try:
        with open(root / GITIGNORE_NAME, "xb") as handle:
            handle.write(GITIGNORE_BODY.encode("utf-8"))
    except FileExistsError:
        return False
    return True


def clear_stamp(path: Path) -> None:
    _RESTRICTED.discard(os.path.normcase(str(path)))
    try:
        path.unlink()
    except OSError:
        return


def pair_requested(env: dict[str, str] | None = None) -> bool:
    """``APESKETCH_PAIR=1`` (or true/yes/on): start with the LAN open, as ``--pair``."""
    raw = (os.environ if env is None else env).get("APESKETCH_PAIR", "")
    return raw.strip().lower() in ("1", "true", "yes", "on")


def detect_lan_ip() -> str:
    """This machine's address on the default route, or ``127.0.0.1`` with no network.

    Nothing is sent: connecting a UDP socket only picks the interface.
    """
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return str(sock.getsockname()[0])
    except OSError:
        return "127.0.0.1"


_LOCAL_OPENER = build_opener(ProxyHandler({}))


def probe_host(port: int, *, timeout: float = 0.6) -> dict[str, Any] | None:
    url = f"http://127.0.0.1:{port}/api/host"
    try:
        with _LOCAL_OPENER.open(url, timeout=timeout) as response:
            parsed: object = json.loads(response.read().decode("utf-8"))
    except (URLError, TimeoutError, OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(parsed, dict):
        return None
    return {str(k): v for k, v in parsed.items()}


def wait_until_up(port: int, *, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if probe_host(port, timeout=0.25) is not None:
            return True
        time.sleep(0.02)
    return False


def live_host(paths: InstancePaths) -> HostStamp | None:
    """Return the stamp if this instance already has a answering host."""
    stamp = read_stamp(paths.stamp)
    if stamp is None or not pid_alive(stamp.pid):
        return None
    info = probe_host(stamp.http_port)
    if info is None:
        return None
    remote_root = info.get("root")
    if not isinstance(remote_root, str) or not remote_root:
        return None
    if not same_root(Path(remote_root), paths.root):
        return None
    return stamp


def port_in_use(host: str, port: int) -> bool:
    probe_host_name = host if host not in ("", "0.0.0.0") else "127.0.0.1"
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.25)
        return sock.connect_ex((probe_host_name, port)) == 0


def iter_http_ports(preferred: int, *, span: int = PORT_SEARCH_SPAN) -> Iterator[int]:
    if preferred == 0:
        yield 0
        return
    yield from range(preferred, preferred + span, 2)


def iter_ws_ports(preferred: int, *, span: int = PORT_SEARCH_SPAN) -> Iterator[int]:
    if preferred == 0:
        yield 0
        return
    yield preferred
    for port in range(preferred + 1, preferred + span):
        if port != preferred:
            yield port
