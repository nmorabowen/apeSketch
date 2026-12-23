"""The Typst math worker: a child process that compiles, killed when it overruns (ADR 0016 A1).

:mod:`apeSketch.mathrender` never runs Typst in the host process. It hands each
compile to one long-lived child, ``python -I mathworker.py``, through
:class:`Worker`, and gets SVG pages or Typst's message back. The child is the
sandbox's last wall; the scanner (``mathrender.check_source``) is the first.

- **Time.** :meth:`Worker.compile` waits ``timeout`` seconds for the answer,
  then kills the child (``TerminateProcess`` / ``SIGKILL``). A runaway
  compile cannot be stopped from inside Typst, but its process can: the
  renderer's lock is free the moment the call returns, and the next compile
  starts a fresh child. The child runs at the host's priority: the limits are
  wall-clock, and below normal a busy PC gave it no processor time at all, so
  it never started and every equation failed.
- **Memory.** On Windows the child runs in a Job Object whose
  ``ProcessMemoryLimit`` is ``memory`` bytes: an allocation past it fails and
  Typst aborts. The job is also ``KILL_ON_JOB_CLOSE`` (the child dies with the
  host) and allows one active process (the child cannot start others). On
  every platform the child also watches its own memory (private bytes on
  Windows, resident set on Linux, peak RSS on macOS) every
  ``WATCH_INTERVAL`` seconds and exits ``EXIT_MEMORY`` past ``memory``; on a
  platform with no reading it runs uncapped. Either way a crash is the
  child's, never the host's.
- **Stack.** Typst lays nested math out recursively; ``frac(`` nested 200
  deep overflows a default thread stack and took the host process down. The
  child compiles on a thread with a ``STACK_BYTES`` stack and gives the
  threads Typst starts ``RUST_STACK_BYTES`` (``RUST_MIN_STACK``), so every
  source the scanner allows (at most 2000 characters; Typst's parser stops
  nesting at depth 256) has room; if one still overflows, only the child dies.
- **Network.** typst-py has no offline switch: a ``@preview`` package import
  downloads from the package index. The child's environment points every
  HTTP(S) proxy variable at ``127.0.0.1:9`` (nothing listens; the connection
  is refused at once, nothing leaves the machine) and its package folders
  are an empty temporary folder. Sources cannot name a package anyway: the
  scanner refuses ``#`` and every name outside the math allowlist.
- **Files and inputs.** The child's project root and working folder are that
  same empty folder, ``sys.inputs`` is empty, system fonts are not loaded
  (Typst's bundled fonts only), and ``-I`` keeps the environment's
  ``PYTHON*`` variables, the user site and the working folder off its import
  path. It imports nothing from apeSketch: only the standard library and
  ``typst``, whose folder the parent passes in.

The protocol is one JSON object per line: ``{"doc": "<typst document>"}`` in,
``{"ok": true, "pages": ["<svg>", ...]}`` or ``{"ok": false, "message",
"hints"}`` out, after one ``{"ready": true}`` when the compiler is warm.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import IO, Any, Final, cast

STACK_BYTES: Final = 64 * 1024 * 1024
"""Stack of the child's compile thread (committed on Windows: it counts against ``memory``)."""

RUST_STACK_BYTES: Final = 64 * 1024 * 1024
"""Stack of the threads Typst starts itself (``RUST_MIN_STACK``; reserved, not committed).

Typst lays pages out on threads of its own: with Rust's 2 MiB default, a
two-page render of ``frac(`` nested 222 deep overflows one even when the
calling thread has room.
"""

WATCH_INTERVAL: Final = 0.02
"""Seconds between the child's own memory readings."""

EXIT_MEMORY: Final = 86
"""The child's exit code when its own memory watch stopped it."""

DEAD_PROXY: Final = "http://127.0.0.1:9"
"""Where the child's HTTP(S) proxy variables point: a refused connection."""

_PROXY_VARS: Final = ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY")

_WARMUP: Final = b"#set page(width: auto, height: auto, margin: 0pt)\n$x$\n"


class WorkerError(Exception):
    """The worker gave no answer: it timed out, crashed, would not start or answered too much."""


class WorkerTimeout(WorkerError):
    """The compile overran its time and the child was killed."""


class WorkerCrashed(WorkerError):
    """The child died while compiling: its memory cap, a stack overflow or an abort."""

    def __init__(self, message: str, *, memory: bool = False) -> None:
        super().__init__(message)
        self.memory = memory


class WorkerStartError(WorkerError):
    """The child could not start or warm its compiler."""


class WorkerTooBig(WorkerError):
    """The compile's answer is larger than the worker may send."""


class CompileError(Exception):
    """Typst refused the document: its message and hints, as Typst wrote them."""

    def __init__(self, message: str, hints: list[str]) -> None:
        super().__init__(message)
        self.message = message
        self.hints = hints


# ------------------------------------------------------------------ the parent


class Worker:
    """One child process, started on first use and again after it is killed.

    Not thread-safe: the caller serialises :meth:`compile` (the renderer's
    compile lock).
    """

    def __init__(
        self,
        typst_dir: str,
        *,
        memory: int,
        max_page_bytes: int,
        start_timeout: float,
    ) -> None:
        self._typst_dir = typst_dir
        self._memory = memory
        self._max_page_bytes = max_page_bytes
        self._start_timeout = start_timeout
        self._proc: subprocess.Popen[bytes] | None = None
        self._answers: queue.Queue[Any] | None = None
        self._job: _Job | None = None
        self._root: str | None = None
        self.capped = False
        """Whether the running child is inside the memory-capped Job Object (Windows)."""
        self.starts = 0
        """Children started so far (one, plus one per kill or crash)."""

    @property
    def root(self) -> str | None:
        """The child's empty project folder (its path is scrubbed from messages)."""
        return self._root

    def compile(
        self, document: bytes, timeout: float, *, start_timeout: float | None = None
    ) -> list[bytes]:
        """The SVG pages of ``document``, or :class:`CompileError` / :class:`WorkerError`.

        ``timeout`` counts from the moment the request is sent to a warm child;
        starting one has its own limit (``start_timeout``, else the worker's).
        """
        self._ensure_started(self._start_timeout if start_timeout is None else start_timeout)
        proc, answers = self._proc, self._answers
        assert proc is not None and answers is not None and proc.stdin is not None
        line = json.dumps({"doc": document.decode("utf-8")}).encode("utf-8") + b"\n"
        try:
            proc.stdin.write(line)
            proc.stdin.flush()
        except OSError:
            self._stop()
            raise WorkerCrashed("the math renderer stopped before it read the source") from None
        try:
            answer = answers.get(timeout=timeout)
        except queue.Empty:
            self._stop()
            raise WorkerTimeout(f"took longer than {timeout:g} s") from None
        if answer is None:
            memory = self._exit_code() == EXIT_MEMORY
            self._stop()
            raise WorkerCrashed("the math renderer stopped while rendering", memory=memory)
        if answer is _TOO_BIG:
            self._stop()
            raise WorkerTooBig("the render is too large")
        if not isinstance(answer, dict):
            self._stop()
            raise WorkerCrashed("the math renderer answered nonsense")
        reply: dict[str, Any] = answer  # pyright: ignore[reportUnknownVariableType]
        if reply.get("too_big"):
            raise WorkerTooBig("the render is too large")
        if reply.get("ok") is True:
            pages: Any = reply.get("pages")
            if not isinstance(pages, list):
                raise WorkerCrashed("the math renderer answered nonsense")
            return [str(page).encode("utf-8") for page in cast("list[object]", pages)]
        raw_hints: Any = reply.get("hints") or []
        hints: list[str] = []
        if isinstance(raw_hints, list):
            hints = [str(hint) for hint in cast("list[object]", raw_hints)]
        if reply.get("fatal"):
            self._stop()  # Typst itself failed: a fresh child for the next source
        raise CompileError(str(reply.get("message", "")), hints)

    def close(self) -> None:
        """Stop the child (if any) and remove its folder."""
        self._stop()
        if self._root is not None:
            shutil.rmtree(self._root, ignore_errors=True)
            self._root = None

    # ---- internals

    def _ensure_started(self, start_timeout: float) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        self._stop()
        if self._root is None or not os.path.isdir(self._root):
            self._root = tempfile.mkdtemp(prefix="apesketch-math-")
        root = self._root
        args = [
            interpreter(),
            "-I",  # no PYTHON* variables, no user site, no working folder on the path
            "-S",  # no site-packages either: the stdlib, and typst from the folder passed in
            os.path.abspath(__file__),
            self._typst_dir,
            root,
            str(self._memory),
            str(self._max_page_bytes),
        ]
        flags = 0
        if sys.platform == "win32":
            flags = subprocess.CREATE_NO_WINDOW
        try:
            proc = subprocess.Popen(
                args,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                cwd=root,
                env=child_environment(),
                creationflags=flags,
                close_fds=True,
            )
        except OSError as exc:
            raise WorkerStartError(f"the math renderer could not start ({exc.strerror})") from None
        self.starts += 1
        self._proc = proc
        capped = sys.platform == "win32" and self._memory > 0
        self._job = _Job.capture(proc, self._memory) if capped else None
        self.capped = self._job is not None
        answers: queue.Queue[Any] = queue.Queue()
        self._answers = answers
        assert proc.stdout is not None
        limit = 4 * self._max_page_bytes + 65536  # two pages, JSON-escaped
        threading.Thread(
            target=_read_answers,
            args=(proc.stdout, answers, limit),
            name="apesketch-math-reader",
            daemon=True,
        ).start()
        try:
            ready = answers.get(timeout=start_timeout)
        except queue.Empty:
            ready = None
        if not (isinstance(ready, dict) and ready.get("ready") is True):  # pyright: ignore[reportUnknownMemberType]
            self._stop()
            raise WorkerStartError("the math renderer could not start")

    def _exit_code(self) -> int | None:
        """The child's exit code once it has ended (it closed its pipe), else ``None``."""
        proc = self._proc
        if proc is None:
            return None
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=1.0)
        return proc.returncode

    def _stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None:
            with contextlib.suppress(OSError):
                proc.kill()
            with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                proc.wait(timeout=5.0)
            for stream in (proc.stdin, proc.stdout):
                if stream is not None:
                    with contextlib.suppress(OSError):
                        stream.close()
        job, self._job = self._job, None
        if job is not None:
            job.close()
        self._answers = None
        self.capped = False


_TOO_BIG: Final = object()


def _read_answers(stream: IO[bytes], answers: queue.Queue[Any], limit: int) -> None:
    """Put each answer line on ``answers``; ``None`` at the end (the child exited)."""
    try:
        while True:
            line = stream.readline(limit + 1)
            if not line:
                break
            if len(line) > limit or not line.endswith(b"\n"):
                answers.put(_TOO_BIG)
                break
            try:
                answers.put(json.loads(line))
            except ValueError:
                break
    except (OSError, ValueError):
        pass
    finally:
        answers.put(None)


def interpreter() -> str:
    """The Python the child runs on.

    A Windows venv's ``python.exe`` is a launcher that starts the base
    interpreter as a second process; the job allows one process and a kill
    must reach the compiler, so the child is the base interpreter itself (it
    needs only the standard library and the typst folder it is given).
    """
    base: Any = getattr(sys, "_base_executable", None)
    if sys.platform == "win32" and isinstance(base, str) and base and os.path.isfile(base):
        return base
    return sys.executable


def child_environment() -> dict[str, str]:
    """The child's environment: the host's, offline, without Python or Typst settings."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith(("PYTHON", "TYPST_"))
        and key.upper() not in (*_PROXY_VARS, "NO_PROXY")
    }
    for name in _PROXY_VARS:
        env[name] = DEAD_PROXY
        env[name.lower()] = DEAD_PROXY
    env["NO_PROXY"] = ""
    env["no_proxy"] = ""
    env["PYTHONIOENCODING"] = "utf-8"
    env["RUST_MIN_STACK"] = str(RUST_STACK_BYTES)
    return env


class _Job:
    """A Windows Job Object holding one child: memory cap, one process, dies with the host."""

    def __init__(self, handle: int) -> None:
        self._handle = handle

    @classmethod
    def capture(cls, proc: subprocess.Popen[bytes], memory: int) -> _Job | None:
        """Put ``proc`` in a new capped job; ``None`` where Windows refuses (then uncapped)."""
        try:
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownVariableType]
            kernel32.CreateJobObjectW.restype = ctypes.c_void_p  # pyright: ignore[reportUnknownMemberType]
            kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]  # pyright: ignore[reportUnknownMemberType]
            kernel32.SetInformationJobObject.argtypes = [  # pyright: ignore[reportUnknownMemberType]
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.c_uint32,
            ]
            kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]  # pyright: ignore[reportUnknownMemberType]
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]  # pyright: ignore[reportUnknownMemberType]
            handle = kernel32.CreateJobObjectW(None, None)  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
            if not handle:
                return None
            info = _extended_limits()
            info.BasicLimitInformation.LimitFlags = (
                _JOB_OBJECT_LIMIT_PROCESS_MEMORY
                | _JOB_OBJECT_LIMIT_ACTIVE_PROCESS
                | _JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
                | _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            )
            info.BasicLimitInformation.ActiveProcessLimit = 1
            info.ProcessMemoryLimit = memory
            ok = kernel32.SetInformationJobObject(  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
                handle,
                _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.addressof(info),
                ctypes.sizeof(info),
            )
            process_handle: Any = getattr(proc, "_handle", None)
            if (
                not ok
                or process_handle is None
                or not kernel32.AssignProcessToJobObject(  # pyright: ignore[reportUnknownMemberType]
                    handle, int(process_handle)
                )
            ):
                kernel32.CloseHandle(handle)  # pyright: ignore[reportUnknownMemberType]
                return None
            return cls(int(handle))  # pyright: ignore[reportUnknownArgumentType]
        except (OSError, AttributeError, ValueError, TypeError):
            return None

    def close(self) -> None:
        try:
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownVariableType]
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]  # pyright: ignore[reportUnknownMemberType]
            kernel32.CloseHandle(self._handle)  # pyright: ignore[reportUnknownMemberType]
        except (OSError, AttributeError):
            pass


_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION: Final = 9
_JOB_OBJECT_LIMIT_ACTIVE_PROCESS: Final = 0x00000008
_JOB_OBJECT_LIMIT_PROCESS_MEMORY: Final = 0x00000100
_JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION: Final = 0x00000400
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: Final = 0x00002000


def _extended_limits() -> Any:
    """A zeroed ``JOBOBJECT_EXTENDED_LIMIT_INFORMATION``."""
    import ctypes

    class _Basic(ctypes.Structure):
        _fields_ = [  # noqa: RUF012 (ctypes reads it as a class attribute)
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        ]

    class _Io(ctypes.Structure):
        _fields_ = [  # noqa: RUF012
            (name, ctypes.c_uint64)
            for name in (
                "ReadOperationCount",
                "WriteOperationCount",
                "OtherOperationCount",
                "ReadTransferCount",
                "WriteTransferCount",
                "OtherTransferCount",
            )
        ]

    class _Extended(ctypes.Structure):
        _fields_ = [  # noqa: RUF012
            ("BasicLimitInformation", _Basic),
            ("IoInfo", _Io),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    return _Extended()


# ------------------------------------------------------------------- the child


def _memory_now() -> int | None:
    """This process's memory in bytes, or ``None`` where it cannot be read."""
    if sys.platform == "win32":
        try:
            import ctypes

            class _Counters(ctypes.Structure):
                _fields_ = [  # noqa: RUF012
                    ("cb", ctypes.c_uint32),
                    ("PageFaultCount", ctypes.c_uint32),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                    ("PrivateUsage", ctypes.c_size_t),
                ]

            counters = _Counters()
            counters.cb = ctypes.sizeof(counters)
            psapi = ctypes.WinDLL("psapi")  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownVariableType]
            kernel32 = ctypes.WinDLL("kernel32")  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownVariableType]
            kernel32.GetCurrentProcess.restype = ctypes.c_void_p  # pyright: ignore[reportUnknownMemberType]
            psapi.GetProcessMemoryInfo.argtypes = [  # pyright: ignore[reportUnknownMemberType]
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_uint32,
            ]
            ok = psapi.GetProcessMemoryInfo(  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
                kernel32.GetCurrentProcess(),  # pyright: ignore[reportUnknownMemberType]
                ctypes.addressof(counters),
                counters.cb,
            )
            return int(counters.PrivateUsage) if ok else None
        except (OSError, AttributeError, ValueError):
            return None
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/self/statm", encoding="ascii") as handle:
                resident = int(handle.read().split()[1])
            return resident * os.sysconf("SC_PAGE_SIZE")
        except (OSError, ValueError, IndexError):
            return None
    try:
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return int(peak) if sys.platform == "darwin" else int(peak) * 1024
    except (ImportError, OSError, ValueError):
        return None


def _watch_memory(limit: int) -> None:
    while True:
        used = _memory_now()
        if used is None:
            return  # no reading here: the child runs uncapped (Windows has its job)
        if used > limit:
            os._exit(EXIT_MEMORY)
        time.sleep(WATCH_INTERVAL)


def _send(out: IO[bytes], message: dict[str, Any]) -> None:
    out.write(json.dumps(message).encode("utf-8") + b"\n")
    out.flush()


def _serve(typst_dir: str, root: str, max_page_bytes: int, inp: IO[bytes], out: IO[bytes]) -> None:
    if typst_dir:
        sys.path.insert(0, typst_dir)
    typst: Any = importlib.import_module("typst")  # the child's only non-stdlib import

    fonts: Any = typst.Fonts(include_system_fonts=False, include_embedded_fonts=True)
    compiler: Any = typst.Compiler(
        root=root,
        font_paths=fonts,
        ignore_system_fonts=True,
        sys_inputs={},
        package_path=root,
        package_cache_path=root,
    )
    compiler.compile(input=_WARMUP, format="svg")
    _send(out, {"ready": True})
    for line in inp:
        try:
            document = str(json.loads(line)["doc"]).encode("utf-8")
        except (ValueError, KeyError, TypeError):
            return
        try:
            result: Any = compiler.compile(input=document, format="svg")
        except typst.TypstError as exc:
            error: Any = exc
            hints: list[object] = list(getattr(error, "hints", None) or [])
            _send(
                out,
                {
                    "ok": False,
                    "message": str(getattr(error, "message", "") or error),
                    "hints": [str(hint) for hint in hints],
                },
            )
            continue
        except BaseException as exc:  # a Typst panic arrives as a BaseException
            failure = f"Typst failed ({type(exc).__name__})"
            _send(out, {"ok": False, "fatal": True, "message": failure})
            return
        pages: list[Any] = list(result) if isinstance(result, list) else [result]  # pyright: ignore[reportUnknownArgumentType]
        if any(len(page) > max_page_bytes for page in pages):
            _send(out, {"ok": False, "too_big": True})
            continue
        _send(out, {"ok": True, "pages": [bytes(page).decode("utf-8") for page in pages]})


def _quiet_crashes() -> None:
    """Windows: a crash ends the child at once (no error dialog, no crash report to wait for)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32")  # pyright: ignore[reportAttributeAccessIssue, reportUnknownMemberType, reportUnknownVariableType]
        # SEM_FAILCRITICALERRORS | SEM_NOGPFAULTERRORBOX | SEM_NOOPENFILEERRORBOX
        kernel32.SetErrorMode(0x0001 | 0x0002 | 0x8000)  # pyright: ignore[reportUnknownMemberType]
        # WER_FAULT_REPORTING_FLAG_NOHEAP | WER_FAULT_REPORTING_NO_UI
        kernel32.WerSetFlags(0x1 | 0x20)  # pyright: ignore[reportUnknownMemberType]
    except (OSError, AttributeError):
        pass


def _child_main(argv: list[str]) -> int:
    typst_dir, root, memory, max_page_bytes = argv[1], argv[2], int(argv[3]), int(argv[4])
    inp, out = sys.stdin.buffer, sys.stdout.buffer
    sys.stdout = sys.stderr  # nothing but answers on the pipe
    _quiet_crashes()
    if memory > 0:
        threading.Thread(target=_watch_memory, args=(memory,), daemon=True).start()
    threading.stack_size(STACK_BYTES)
    failed: list[BaseException] = []

    def run() -> None:
        try:
            _serve(typst_dir, root, max_page_bytes, inp, out)
        except BaseException as exc:
            failed.append(exc)

    server = threading.Thread(target=run, name="apesketch-math-compile")
    server.start()
    server.join()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(_child_main(sys.argv))
