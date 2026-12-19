"""Local mode (ADR 0016 §5): the tools on a board this process opened, no host.

Two shapes, chosen by the command line:

- **library mode** (``--root DIR`` with no live host): the root's session
  library (``sessions/``), as the host would show it. ``session_open`` /
  ``session_new`` / ``session_rename`` work on it; the board starts empty and
  unbound until a session is opened (the first write then creates one, as the
  host's autosave does);
- **file mode** (``--file BOARD``): one board file, any suffix ``substrate``
  reads (``.ape``, ``.ape.json``, ``.apesketch.json``), its schema checked to
  route to apeSketch. ``session_open(path=...)`` moves to another file and
  ``session_new(path=...)`` creates one.

Writes go through ``SketchSession.apply_batch`` (atomic, idempotent, the
actor stamped, ``allow_foreign`` checked) and are saved at once, atomically
and deterministically (``Document.save`` / ``SessionStore.save``).

**Writes are refused (``REFUSED``) while a host owns the board**: a live host
on the root (``instance.live_host``), or a file-bound host (ADR 0013) holding
the file (:func:`file_host`). Reads still work. A file changed on disk by
someone else since it was read is refused too: open it again.

The actor is ``agent:<client>#<n>``, the first ``n`` no author of the open
board uses (no host assigns it here); opening another board may move it on.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any, cast

from apeSketch import export
from apeSketch.agent.bodies import DEFAULT_CLIENT, PageView, ToolError, revert_refusal
from apeSketch.assets import AssetStore
from apeSketch.claims import ClaimError
from apeSketch.document import Document
from apeSketch.errors import DocumentError, RenderUnavailableError
from apeSketch.host.instance import (
    HOST_STAMP_NAME,
    HostStamp,
    InstancePaths,
    live_host,
    pid_alive,
    probe_host,
    read_stamp,
    resolve_instance,
    same_root,
)
from apeSketch.host.session_store import SessionStore
from apeSketch.ops._base import AGENT_PREFIX
from apeSketch.session import SketchSession, error_response
from apeSketch.substrate import (
    READABLE_EXTENSIONS,
    product_from_schema,
    title_from_filename,
)
from apeSketch.textlayout import measure_request, page_layout

PRODUCT = "apeSketch"


# ---------------------------------------------------------------- who holds a file


def desktop_instance_dirs() -> list[Path]:
    """Where the desktop shell keeps its file-bound hosts' roots (ADR 0013).

    ``APESKETCH_USER_DATA`` when set (the shell honours it too), else
    Electron's ``userData`` for the product name ``apeSketch``.
    """
    override = os.environ.get("APESKETCH_USER_DATA", "").strip()
    if override:
        return [Path(override) / "instances"]
    if sys.platform == "win32":
        base = os.environ.get("APPDATA", "")
        return [Path(base) / "apeSketch" / "instances"] if base else []
    if sys.platform == "darwin":
        return [Path.home() / "Library" / "Application Support" / "apeSketch" / "instances"]
    config = os.environ.get("XDG_CONFIG_HOME", "").strip() or str(Path.home() / ".config")
    return [Path(config) / "apeSketch" / "instances"]


def _candidate_stamps(path: Path, roots: Iterable[Path]) -> Iterator[Path]:
    seen: set[str] = set()
    folders = [*roots, path.parent / ".apeSketch"]
    for base in desktop_instance_dirs():
        if base.is_dir():
            folders.extend(child for child in base.iterdir() if child.is_dir())
    for folder in folders:
        stamp = folder / HOST_STAMP_NAME
        key = os.path.normcase(str(stamp))
        if key not in seen and stamp.is_file():
            seen.add(key)
            yield stamp


def file_host(path: str | Path, roots: Iterable[Path] = ()) -> HostStamp | None:
    """The live file-bound host that holds ``path``, if any.

    Looks at the stamps of ``roots``, of ``<file's folder>/.apeSketch`` and of
    the desktop shell's instance roots; a stamp counts when its pid is alive
    and its host answers ``GET /api/host`` naming this file.
    """
    target = Path(path).expanduser().resolve()
    for stamp_path in _candidate_stamps(target, roots):
        stamp = read_stamp(stamp_path)
        if stamp is None or not pid_alive(stamp.pid):
            continue
        info = probe_host(stamp.http_port)
        if info is None or info.get("pid") != stamp.pid:
            continue
        held: object = info.get("file")
        if isinstance(held, str) and held and same_root(Path(held), target):
            return stamp
    return None


# ---------------------------------------------------------------- reading a board file


def read_board(path: Path) -> Document:
    """A board file as a Document; ``ToolError`` naming why it is not one."""
    name = path.name.lower()
    if not any(name.endswith(suffix) for suffix in READABLE_EXTENSIONS):
        raise ToolError(
            "INVALID_ARGUMENT",
            f"{path.name}: a board file ends in {', '.join(READABLE_EXTENSIONS[:3])}",
        )
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ToolError("INVALID_ARGUMENT", f"no file {path}") from None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ToolError("INVALID_ARGUMENT", f"{path} is not a JSON board: {exc}") from None
    if not isinstance(raw, dict):
        raise ToolError("INVALID_ARGUMENT", f"{path} is not a JSON object")
    data = {str(k): v for k, v in cast("dict[object, Any]", raw).items()}
    schema: object = data.get("schema")
    if isinstance(schema, str):
        product = product_from_schema(schema)
        if product is not None and product != PRODUCT:
            raise ToolError(
                "INVALID_ARGUMENT", f"{path} is an {product} document ({schema}), not apeSketch"
            )
    try:
        return Document.from_dict(data)
    except DocumentError as exc:
        raise ToolError("INVALID_ARGUMENT", f"{path}: {exc}") from None


def _signature(path: Path) -> tuple[int, int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


def free_actor(client: str, authors: Iterable[str]) -> str:
    """``agent:<client>#<n>`` with the first ``n`` none of ``authors`` uses."""
    prefix = f"{AGENT_PREFIX}{client}#"
    used = {
        int(name[len(prefix) :])
        for name in authors
        if name.startswith(prefix) and name[len(prefix) :].isdigit()
    }
    n = 1
    while n in used:
        n += 1
    return f"{prefix}{n}"


def _authors(document: Document) -> list[str]:
    names = [record.author for record in document.changes_since(0).revisions]
    for page in document.pages():
        names.extend(obj.author for obj in page.objects())
    return names


def document_error(exc: DocumentError) -> ToolError:
    """A Document refusal as a tool error, with the same detail as the host's answer."""
    status, body = error_response(exc)
    if body.get("error") == "revert_refused":
        return revert_refusal(body, str(exc))
    if status == 409 and body.get("error") == "stale":
        return ToolError(
            "STALE",
            str(body.get("message", exc)),
            revision=body.get("revision"),
            changed=body.get("changed", []),
            pages=body.get("pages", []),
        )
    detail: dict[str, Any] = {}
    if "index" in body:
        detail["index"] = body["index"]
    if status == 501:
        return ToolError("UNAVAILABLE", str(exc), **detail)
    if body.get("foreign"):
        return ToolError("REFUSED", str(exc), foreign=body["foreign"], **detail)
    return ToolError("INVALID_ARGUMENT", str(exc), **detail)


class LocalBackend:
    """The tools on a board opened here (library or file mode)."""

    mode = "local"

    def __init__(
        self,
        *,
        root: str | Path | None = None,
        file: str | Path | None = None,
        client: str = DEFAULT_CLIENT,
        assets: str | Path | None = None,
    ) -> None:
        if (root is None) == (file is None):
            raise ValueError("LocalBackend needs a root or a file")
        self.client = client
        self.paths: InstancePaths | None = None
        self.store: SessionStore | None = None
        self.file: Path | None = None
        self._signature: tuple[int, int] | None = None
        if root is not None:
            self.paths = resolve_instance(root=root)
            self.store = SessionStore(self.paths.sessions)
            store_dir: Path | None = Path(assets) if assets is not None else self.paths.assets
            document = Document()
            title = "Untitled"
        else:
            assert file is not None
            self.file = Path(file).expanduser().resolve()
            document = read_board(self.file)
            self._signature = _signature(self.file)
            title = title_from_filename(self.file.name) or "Untitled"
            store_dir = Path(assets) if assets is not None else None
        self.session = SketchSession(document, assets=AssetStore(store_dir))
        self.session.bind_session(None, title)
        self.actor = free_actor(client, _authors(document))

    # ---- guards

    def holder(self) -> str | None:
        """Why this board may not be written here now (a host holds it), or None."""
        if self.paths is not None:
            stamp = live_host(self.paths)
            if stamp is not None:
                return (
                    f"a host is live on {self.paths.root} (pid {stamp.pid}, port "
                    f"{stamp.http_port}); write through it: restart the agent, it attaches"
                )
        if self.file is not None:
            roots = [self.paths.root] if self.paths is not None else []
            stamp = file_host(self.file, roots)
            if stamp is not None:
                return (
                    f"a file-bound host (pid {stamp.pid}, port {stamp.http_port}) holds "
                    f"{self.file}; write through it: restart the agent with --root {stamp.root}"
                )
        return None

    def _writable(self) -> None:
        reason = self.holder()
        if reason is not None:
            raise ToolError("REFUSED", f"read-only here: {reason}")
        if self.file is not None and _signature(self.file) != self._signature:
            raise ToolError(
                "REFUSED",
                f"{self.file} changed on disk since it was read; session_open it again",
            )

    def _save(self) -> dict[str, Any]:
        session = self.session
        try:
            if self.file is not None:
                session.document.save(self.file)
                self._signature = _signature(self.file)
                return {"file": str(self.file), "revision": session.document.revision}
            assert self.store is not None
            if session.session_id is None:
                meta = self.store.create(session.document, title=session.session_title)
            else:
                meta = self.store.save(
                    session.session_id, session.document, title=session.session_title
                )
            session.bind_session(meta.id, meta.title)
            return {"session": meta.to_dict(), "revision": session.document.revision}
        except OSError as exc:
            raise ToolError(
                "UNAVAILABLE",
                f"the save failed ({exc}); the change is in memory: session_save to retry",
            ) from None

    def _replace(self, document: Document, *, session_id: str | None, title: str) -> None:
        self.session.replace_document(document, session_id=session_id, session_title=title)
        authors = _authors(document)
        if self.actor in authors:
            self.actor = free_actor(self.client, authors)

    # ---- Backend

    def describe(self) -> dict[str, Any]:
        out: dict[str, Any] = {"mode": self.mode, "actor": self.actor}
        if self.paths is not None:
            out["root"] = str(self.paths.root)
        if self.file is not None:
            out["file"] = str(self.file)
        out["read_only"] = self.holder()
        return out

    def _active(self) -> dict[str, Any]:
        session = self.session
        return {
            "id": session.session_id,
            "title": session.session_title,
            "file": str(self.file) if self.file is not None else None,
            "revision": session.document.revision,
        }

    def sessions(self) -> dict[str, Any]:
        listed: list[dict[str, Any]] = []
        if self.store is not None:
            listed = [meta.to_dict() for meta in self.store.list()]
        elif self.file is not None:
            listed = [{"path": str(self.file), "title": self.session.session_title}]
        return {"active": self._active(), "sessions": listed}

    def open_session(
        self, session_id: str | None, path: str | None, *, switch_board: bool
    ) -> dict[str, Any]:
        del switch_board  # nobody else sees this board
        if session_id is not None:
            if self.store is None:
                raise ToolError(
                    "INVALID_ARGUMENT", "file mode has no library: session_open(path=...)"
                )
            try:
                meta, document = self.store.load(session_id)
            except DocumentError as exc:
                raise ToolError("INVALID_ARGUMENT", str(exc)) from None
            self._replace(document, session_id=meta.id, title=meta.title)
            return {"active": self._active(), "actor": self.actor}
        assert path is not None
        target = Path(path).expanduser().resolve()
        document = read_board(target)
        if self.store is not None:
            # Library mode: the file comes in as a new session, as the host's open does.
            self._writable()
            title = title_from_filename(target.name) or "Untitled"
            meta = self.store.create(document, title=title)
            self._replace(document, session_id=meta.id, title=meta.title)
        else:
            self.file = target
            self._signature = _signature(target)
            title = title_from_filename(target.name) or "Untitled"
            self._replace(document, session_id=None, title=title)
        return {"active": self._active(), "actor": self.actor}

    def new_session(
        self, title: str | None, path: str | None, *, switch_board: bool
    ) -> dict[str, Any]:
        del switch_board
        document = Document()
        if self.store is not None:
            if path is not None:
                raise ToolError("INVALID_ARGUMENT", "library mode: session_new takes a title")
            self._writable()
            meta = self.store.create(document, title=title or "Untitled")
            self._replace(document, session_id=meta.id, title=meta.title)
            return {"active": self._active(), "actor": self.actor}
        if path is None:
            raise ToolError("INVALID_ARGUMENT", "file mode: session_new needs the new file's path")
        target = Path(path).expanduser().resolve()
        if target.exists():
            raise ToolError("REFUSED", f"{target} exists; session_open it instead")
        if not any(target.name.lower().endswith(s) for s in READABLE_EXTENSIONS[:3]):
            raise ToolError("INVALID_ARGUMENT", f"{target.name}: name a .ape file")
        stamp = file_host(target)
        if stamp is not None:
            raise ToolError("REFUSED", f"a file-bound host (pid {stamp.pid}) holds {target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        self.file = target
        self._signature = None
        self._replace(
            document, session_id=None, title=title or title_from_filename(target.name) or "Untitled"
        )
        return {"active": self._active(), "actor": self.actor, **self._save()}

    def save_session(self, title: str | None) -> dict[str, Any]:
        self._writable()
        if title is not None:
            self.session.session_title = title
        return self._save()

    def rename_session(self, session_id: str | None, title: str) -> dict[str, Any]:
        if self.store is None:
            raise ToolError(
                "REFUSED", "a file board's title is its file name; rename the file instead"
            )
        self._writable()
        sid = session_id or self.session.session_id
        if sid is None:
            raise ToolError("INVALID_ARGUMENT", "no session is open: give its id")
        try:
            meta = self.store.rename(sid, title)
        except DocumentError as exc:
            raise ToolError("INVALID_ARGUMENT", str(exc)) from None
        if sid == self.session.session_id:
            self.session.bind_session(meta.id, meta.title)
        return {"session": meta.to_dict()}

    def read_page(self, page_id: str | None) -> PageView:
        session = self.session
        try:
            revision, page = session.document.page_snapshot(page_id)
        except DocumentError as exc:
            raise ToolError("INVALID_ARGUMENT", str(exc)) from None
        return PageView(
            revision=revision,
            page=page,
            layout=page_layout(page),
            claims=session.claims(page.page_id),
            session=self._active(),
            pages=session.document.page_index(),
            default_page=session.document.active_page_id,
        )

    def render_png(
        self, page_id: str, region: tuple[float, float, float, float], scale: float
    ) -> tuple[bytes, int]:
        try:
            revision, page = self.session.document.page_snapshot(page_id)
            return (
                export.page_to_png(page, assets=self.session.assets, fit=region, scale=scale),
                revision,
            )
        except RenderUnavailableError as exc:
            raise ToolError("UNAVAILABLE", str(exc)) from None
        except DocumentError as exc:
            raise ToolError("INVALID_ARGUMENT", str(exc)) from None

    def apply(self, body: dict[str, Any]) -> dict[str, Any]:
        self._writable()
        try:
            result = self.session.apply_batch_payload({**body, "author": self.actor})
        except DocumentError as exc:
            raise document_error(exc) from None
        saved = self._save()
        return {**result, "saved": saved}

    def revert(self, body: dict[str, Any]) -> dict[str, Any]:
        self._writable()
        try:
            result = self.session.revert_payload({**body, "author": self.actor})
        except DocumentError as exc:
            raise document_error(exc) from None
        saved = self._save()
        return {**result, "saved": saved}

    def history(
        self, page_id: str | None, limit: int | None, before: int | None
    ) -> dict[str, Any]:
        try:
            return self.session.history(page_id=page_id, limit=limit, before=before)
        except DocumentError as exc:
            raise document_error(exc) from None

    def restore(self, body: dict[str, Any]) -> dict[str, Any]:
        self._writable()
        try:
            result = self.session.restore_payload({**body, "author": self.actor})
        except DocumentError as exc:
            raise document_error(exc) from None
        saved = self._save()
        return {**result, "saved": saved}

    def changes_since(self, rev: int) -> dict[str, Any]:
        out = self.session.document.changes_since(rev).to_dict()
        out["session_id"] = self.session.session_id
        return out

    def wait_for_change(self, rev: int, timeout: float) -> dict[str, Any]:
        return self.session.wait_for_change(rev, timeout)

    def measure(self, payload: dict[str, Any]) -> dict[str, Any]:
        try:
            return measure_request(payload).to_dict()
        except (DocumentError, ValueError) as exc:
            raise ToolError("INVALID_ARGUMENT", f"measure: {exc}") from None

    def claim(
        self, page_id: str | None, region: dict[str, float], ttl: float | None, note: str
    ) -> dict[str, Any]:
        try:
            return self.session.claim(
                self.actor, page_id=page_id, region=region, ttl=ttl, note=note
            )
        except DocumentError as exc:
            raise ToolError("INVALID_ARGUMENT", str(exc)) from None

    def release(self, claim_id: str) -> dict[str, Any]:
        try:
            return self.session.release_claim(claim_id, self.actor)
        except ClaimError as exc:
            raise ToolError("REFUSED" if exc.forbidden else "INVALID_ARGUMENT", str(exc)) from None

    def presence(self, body: dict[str, Any]) -> dict[str, Any]:
        """Local mode has no board to show it on: checked like any cursor, shown to nobody."""
        try:
            if body.get("clear"):
                return self.session.clear_presence(self.actor)
            return self.session.set_presence(
                self.actor,
                page_id=body.get("page_id"),
                x=body.get("x"),
                y=body.get("y"),
                label=body.get("label"),
                ttl=body.get("ttl"),
            )
        except DocumentError as exc:
            raise ToolError("INVALID_ARGUMENT", str(exc)) from None

    def reattach(self) -> dict[str, Any]:
        raise ToolError("REFUSED", "local mode is attached to nothing")
