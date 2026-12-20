"""The MCP tool bodies, as plain dicts over a ``Backend``, testable without the SDK.

ADR 0016 §5 on the pattern of ``apeSection.agent``: one set of tool bodies,
two backends (``local.LocalBackend``, ``attach.AttachBackend``), and an MCP
server (``server.py``, the only module that imports ``mcp``) that is a thin
shell over :func:`call`.

**The envelope** is apeSection's: ``{"ok": true, ...result, "revision"}`` or
``{"ok": false, "error": {"code", "message", ...}, "revision"?}``. Codes:

``INVALID_ARGUMENT``
    Fix the call (a bad argument, an unknown tool, an op the Document
    refuses; ``error.index`` names the op of a batch).
``REFUSED``
    The state said no: a local write while a host holds the board, another
    actor's object without ``allow_foreign`` (``error.foreign``), another
    actor's claim, a credential the host refused, a rollback the board cannot
    do (``revert``: ``error.reason`` is ``conflict`` with ``error.changed``,
    ``no_records``, ``reverted`` with ``error.reverted_by``, or ``empty``).
``STALE``
    ``base_revision`` is behind a change to something the batch touches.
    ``error.changed`` lists those ids and ``error.pages`` the pages changed as a
    whole; ``revision`` is the current one. Re-read those, retry.
``DETACHED``
    Attach mode: the host is gone or was restarted (another pid). Nothing
    falls back to local mode; ``reattach`` attaches again as a new actor.
``UNAVAILABLE``
    Not possible here: the PNG renderer is not installed, a save failed.
``INTERNAL``
    A bug in the adapter (as apeSection's ``INTERNAL``).

A ``Backend`` raises :class:`ToolError` (or ``Detached``); the bodies never
raise to the caller.
"""

from __future__ import annotations

import base64
import struct
import urllib.parse
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Protocol, cast

from apeSketch import export, limits
from apeSketch.errors import DocumentError
from apeSketch.geometry import BBox, bbox
from apeSketch.kinds import kind_names, spec_of
from apeSketch.ops import REGISTRY as OP_REGISTRY
from apeSketch.ops._base import part_ancestors
from apeSketch.questions import question_view
from apeSketch.session import WAIT_MAX_S
from apeSketch.types import Page, PageObject

CODES: Final = (
    "INVALID_ARGUMENT",
    "REFUSED",
    "STALE",
    "DETACHED",
    "UNAVAILABLE",
    "INTERNAL",
)

DEFAULT_CLIENT: Final = "mcp"
"""The ``<client>`` of ``agent:<client>#<n>`` when the command line names none."""

RENDER_MAX_SIDE: Final = 4096
"""Longest side of a rendered PNG, in pixels; ``scale`` is lowered to fit."""

RENDER_DEFAULT_SIDE: Final = 1600
"""Longest side when the call names no ``scale``."""

FIND_LIMIT: Final = 200
"""Most objects ``find`` returns."""

Envelope = dict[str, Any]


class ToolError(Exception):
    """A refused call: its code, message and any detail (``changed``, ``index``, ...)."""

    def __init__(self, code: str, message: str, **detail: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail


class Detached(ToolError):  # noqa: N818 - the code's name, as in apeSection
    """Attach mode: no host, or not the one attached to."""

    def __init__(self, message: str) -> None:
        super().__init__("DETACHED", message)


def failure(code: str, message: str, **detail: Any) -> Envelope:
    """``{"ok": false, "error": {"code", "message", ...detail}}``, ``revision`` on top if known."""
    error: dict[str, Any] = {"code": code, "message": message}
    revision = detail.pop("revision", None)
    error.update(detail)
    envelope: Envelope = {"ok": False, "error": error}
    if revision is not None:
        envelope["revision"] = revision
    return envelope


def revert_refusal(data: Mapping[str, Any], message: str) -> ToolError:
    """A refused rollback (``session.error_response``'s ``revert_refused`` body) as a tool error.

    ``INVALID_ARGUMENT`` for a revision that does not exist; otherwise
    ``REFUSED`` with the reason and what it names (``changed``, ``reverted_by``).
    """
    reason = str(data.get("reason") or "")
    if reason == "unknown":
        return ToolError("INVALID_ARGUMENT", message, revision=data.get("revision"))
    detail: dict[str, Any] = {"reason": reason, "revision": data.get("revision")}
    if data.get("changed"):
        detail["changed"] = data["changed"]
    if data.get("pages"):
        detail["pages"] = data["pages"]
    if data.get("reverted_by") is not None:
        detail["reverted_by"] = data["reverted_by"]
    return ToolError("REFUSED", message, **detail)


@dataclass(frozen=True, slots=True)
class PageView:
    """One page as a backend read it: a private copy, its text layout and claims."""

    revision: int
    page: Page
    layout: Mapping[str, Mapping[str, Any]]
    """``{text_id: textlayout entry}`` (``bbox``, ``lines``, ``overflow``, ...)."""
    claims: Sequence[Mapping[str, Any]] = ()
    session: Mapping[str, Any] = field(default_factory=dict[str, Any])
    pages: Sequence[Mapping[str, Any]] = ()
    """Every page of the board in order: ``{page_id, name, objects}`` (spec item 17)."""
    default_page: str = ""
    """The page an agent reads when it names none (the Document's ``active_page_id``)."""


class Backend(Protocol):
    """Where the tool bodies' reads and writes go: a board file here, or a live host."""

    mode: str
    actor: str

    def describe(self) -> dict[str, Any]: ...

    def sessions(self) -> dict[str, Any]: ...

    def open_session(
        self, session_id: str | None, path: str | None, *, switch_board: bool
    ) -> dict[str, Any]: ...

    def new_session(
        self, title: str | None, path: str | None, *, switch_board: bool
    ) -> dict[str, Any]: ...

    def save_session(self, title: str | None) -> dict[str, Any]: ...

    def rename_session(self, session_id: str | None, title: str) -> dict[str, Any]: ...

    def read_page(self, page_id: str | None) -> PageView: ...

    def render_png(
        self, page_id: str, region: tuple[float, float, float, float], scale: float
    ) -> tuple[bytes, int]: ...

    def apply(self, body: dict[str, Any]) -> dict[str, Any]: ...

    def revert(self, body: dict[str, Any]) -> dict[str, Any]: ...

    def history(
        self, page_id: str | None, limit: int | None, before: int | None
    ) -> dict[str, Any]: ...

    def restore(self, body: dict[str, Any]) -> dict[str, Any]: ...

    def changes_since(self, rev: int) -> dict[str, Any]: ...

    def wait_for_change(self, rev: int, timeout: float) -> dict[str, Any]: ...

    def measure(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def claim(
        self, page_id: str | None, region: dict[str, float], ttl: float | None, note: str
    ) -> dict[str, Any]: ...

    def release(self, claim_id: str) -> dict[str, Any]: ...

    def presence(self, body: dict[str, Any]) -> dict[str, Any]: ...

    def reattach(self) -> dict[str, Any]: ...


# ---------------------------------------------------------------- argument checks


class _Args:
    """The arguments of one call, read by name; every refusal is ``INVALID_ARGUMENT``."""

    def __init__(self, tool: str, raw: object, known: Sequence[str]) -> None:
        if raw is None:
            raw = {}
        if not isinstance(raw, Mapping):
            raise ToolError("INVALID_ARGUMENT", f"{tool}: the arguments must be an object")
        self.tool = tool
        self.values: dict[str, object] = {
            str(k): v for k, v in cast("Mapping[object, object]", raw).items()
        }
        unknown = sorted(set(self.values) - set(known))
        if unknown:
            raise ToolError(
                "INVALID_ARGUMENT",
                f"{tool}: unknown argument(s) {', '.join(unknown)}; it takes "
                f"{', '.join(known) or 'none'}",
            )

    def _bad(self, name: str, what: str) -> ToolError:
        return ToolError("INVALID_ARGUMENT", f"{self.tool}: {name} must be {what}")

    def str_or_none(self, name: str) -> str | None:
        value = self.values.get(name)
        if value is None:
            return None
        if not isinstance(value, str) or not value.strip():
            raise self._bad(name, "a non-empty string")
        return value.strip()

    def text(self, name: str, default: str = "") -> str:
        value = self.values.get(name, default)
        if value is None:
            return default
        if not isinstance(value, str):
            raise self._bad(name, "a string")
        return value

    def required_str(self, name: str) -> str:
        value = self.str_or_none(name)
        if value is None:
            raise self._bad(name, "given (a non-empty string)")
        return value

    def flag(self, name: str, default: bool = False) -> bool:
        value = self.values.get(name, default)
        if not isinstance(value, bool):
            raise self._bad(name, "true or false")
        return value

    def int_(self, name: str, *, required: bool = False) -> int | None:
        value = self.values.get(name)
        if value is None:
            if required:
                raise self._bad(name, "given (an integer)")
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise self._bad(name, "a non-negative integer")
        return value

    def number(self, name: str, default: float | None = None) -> float | None:
        value = self.values.get(name)
        if value is None:
            return default
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise self._bad(name, "a number")
        try:
            return limits.finite(name, value)
        except DocumentError:
            raise self._bad(name, "a finite number") from None

    def region(self, name: str) -> dict[str, float] | None:
        value = self.values.get(name)
        if value is None:
            return None
        if not isinstance(value, Mapping):
            raise self._bad(name, "{x, y, width, height}")
        fields = cast("Mapping[object, object]", value)
        out: dict[str, float] = {}
        for key in ("x", "y", "width", "height"):
            item = fields.get(key)
            if isinstance(item, bool) or not isinstance(item, (int, float)):
                raise self._bad(name, "{x, y, width, height} of numbers")
            try:
                out[key] = limits.finite(key, item, limits.limit_for(key))
            except DocumentError:
                raise self._bad(name, "{x, y, width, height} of finite numbers") from None
        if out["width"] <= 0 or out["height"] <= 0:
            raise self._bad(name, "a region with width and height greater than 0")
        return out

    def str_list(self, name: str) -> list[str] | None:
        value = self.values.get(name)
        if value is None:
            return None
        if not isinstance(value, list):
            raise self._bad(name, "a list of strings")
        items = cast("list[object]", value)
        if not all(isinstance(item, str) for item in items):
            raise self._bad(name, "a list of strings")
        return cast("list[str]", items)

    def ops(self, name: str) -> list[dict[str, Any]]:
        value = self.values.get(name)
        if not isinstance(value, list) or not value:
            raise self._bad(name, "a non-empty list of op objects")
        out: list[dict[str, Any]] = []
        for index, item in enumerate(cast("list[object]", value)):
            if not isinstance(item, Mapping):
                raise ToolError(
                    "INVALID_ARGUMENT", f"{self.tool}: op {index} is not an object", index=index
                )
            out.append({str(k): v for k, v in cast("Mapping[object, Any]", item).items()})
        return out


# ---------------------------------------------------------------- page summaries


def _box(box: BBox | None) -> dict[str, float] | None:
    return None if box is None else box.to_dict()


def object_box(obj: PageObject, layout: Mapping[str, Mapping[str, Any]]) -> BBox | None:
    """The object's box as the board shows it: by its measured layout box when it has one."""
    entry = layout.get(obj.id)
    raw: object = entry.get("bbox") if entry is not None else None
    if isinstance(raw, Mapping):
        box = cast("Mapping[str, float]", raw)
        return BBox.from_rect(box["x"], box["y"], box["width"], box["height"])
    return bbox(obj)


def object_summary(
    obj: PageObject, layout: Mapping[str, Mapping[str, Any]], *, full: bool = False
) -> dict[str, Any]:
    """What ``page_get`` and ``find`` say about one object."""
    out: dict[str, Any] = {
        "id": obj.id,
        "kind": obj.kind,
        "author": obj.author,
        "z": obj.z,
        "layer": obj.layer,
        "locked": obj.locked,
        "bbox": _box(object_box(obj, layout)),
    }
    if obj.group_id is not None:
        out["group_id"] = obj.group_id
    summary = spec_of(obj).summary
    if summary is not None:
        out.update(summary(obj, layout.get(obj.id, {})))
    if full:
        out["object"] = obj.to_dict()
    return out


def _page_header(view: PageView) -> dict[str, Any]:
    page = view.page
    return {
        "page_id": page.page_id,
        "name": page.name,
        "width": page.width,
        "height": page.height,
        "background": page.background,
    }


def page_list(pages: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The pages in order, each with its place (``index``, from 0) and a deep link."""
    return [
        {**dict(page), "index": n, "link": deep_link(str(page.get("page_id", "")))}
        for n, page in enumerate(pages)
    ]


def deep_link(
    page_id: str,
    *,
    object_id: str | None = None,
    region: tuple[float, float, float, float] | None = None,
) -> str:
    """The board link that opens ``page_id`` (and selects an object or frames a region).

    ``/#page=<id>&obj=<id>&region=x,y,w,h``: a fragment, so the board reads it
    and no server ever sees it. Prefix it with the board's address.
    """
    parts = [("page", page_id)]
    if object_id:
        parts.append(("obj", object_id))
    if region is not None:
        parts.append(("region", ",".join(f"{v:g}" for v in region)))
    return "/#" + urllib.parse.urlencode(parts, safe=",")


# ---------------------------------------------------------------- the tools


@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]
    run: Callable[[Backend, _Args], Envelope]

    @property
    def known(self) -> tuple[str, ...]:
        props: object = self.input_schema.get("properties", {})
        return tuple(cast("dict[str, object]", props)) if isinstance(props, dict) else ()

    def to_dict(self) -> dict[str, Any]:
        """The MCP ``Tool`` as a plain dict (MCP's camelCase keys)."""
        return {
            "name": self.name,
            "description": self.description,
            "inputSchema": self.input_schema,
        }


def _schema(properties: dict[str, Any], required: Sequence[str] = ()) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }
    if required:
        schema["required"] = list(required)
    return schema


_REGION = {
    "type": "object",
    "description": "page rectangle in page px",
    "properties": {
        "x": {"type": "number"},
        "y": {"type": "number"},
        "width": {"type": "number", "exclusiveMinimum": 0},
        "height": {"type": "number", "exclusiveMinimum": 0},
    },
    "required": ["x", "y", "width", "height"],
}
_PAGE = {"type": "string", "description": "page id; the active page when absent"}


def _ok(result: Mapping[str, Any]) -> Envelope:
    return {"ok": True, **result}


def _session_list(backend: Backend, args: _Args) -> Envelope:
    del args
    result = backend.sessions()
    return _ok({**result, "agent": backend.describe()})


def _session_open(backend: Backend, args: _Args) -> Envelope:
    session_id, path = args.str_or_none("id"), args.str_or_none("path")
    if (session_id is None) == (path is None):
        raise ToolError("INVALID_ARGUMENT", "session_open: give id or path, not both")
    return _ok(
        backend.open_session(session_id, path, switch_board=args.flag("switch_board"))
    )


def _session_new(backend: Backend, args: _Args) -> Envelope:
    return _ok(
        backend.new_session(
            args.str_or_none("title"),
            args.str_or_none("path"),
            switch_board=args.flag("switch_board"),
        )
    )


def _session_save(backend: Backend, args: _Args) -> Envelope:
    return _ok(backend.save_session(args.str_or_none("title")))


def _session_rename(backend: Backend, args: _Args) -> Envelope:
    return _ok(backend.rename_session(args.str_or_none("id"), args.required_str("title")))


def _page_get(backend: Backend, args: _Args) -> Envelope:
    ids = args.str_list("ids")
    full = args.flag("full")
    view = backend.read_page(args.str_or_none("page"))
    objects: list[dict[str, Any]] = []
    # STALE may name a part of an object ("<table>/<row>/<column>"): read its object.
    wanted = {_owner(view.page, obj_id) for obj_id in ids} if ids is not None else None
    for obj in view.page.objects():
        if wanted is not None and obj.id not in wanted:
            continue
        objects.append(object_summary(obj, view.layout, full=full))
    result: dict[str, Any] = {
        "revision": view.revision,
        "page": _page_header(view),
        "pages": page_list(view.pages),
        "session": dict(view.session),
        "objects": objects,
        "claims": [dict(claim) for claim in view.claims],
        "actor": backend.actor,
    }
    if wanted is not None:
        # Erased since: asked for, no longer on the page.
        result["missing"] = sorted(wanted - {obj["id"] for obj in objects})
    return _ok(result)


def _pages(backend: Backend, args: _Args) -> Envelope:
    del args
    view = backend.read_page(None)
    return _ok(
        {
            "revision": view.revision,
            "pages": page_list(view.pages),
            "default_page": view.default_page or view.page.page_id,
        }
    )


def _owner(page: Page, obj_id: str) -> str:
    """``obj_id``, or the object it is a part of when it names one on the page."""
    if page.get(obj_id) is not None:
        return obj_id
    holders = part_ancestors(obj_id)
    return holders[0] if holders and page.get(holders[0]) is not None else obj_id


def _kind_choices() -> str:
    """``"stroke, image or text"``: the registered kinds, for a message."""
    names = kind_names()
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} or {names[-1]}"


def _intersects(box: BBox | None, region: dict[str, float]) -> bool:
    if box is None:
        return False
    other = BBox.from_rect(region["x"], region["y"], region["width"], region["height"])
    return box.intersects(other)


def _find(backend: Backend, args: _Args) -> Envelope:
    text = args.str_or_none("text")
    kind = args.str_or_none("kind")
    author = args.str_or_none("author")
    region = args.region("region")
    limit = args.int_("limit") or FIND_LIMIT
    if kind is not None and kind not in kind_names():
        raise ToolError("INVALID_ARGUMENT", f"find: kind must be {_kind_choices()}")
    view = backend.read_page(args.str_or_none("page"))
    needle = text.casefold() if text is not None else None
    found: list[dict[str, Any]] = []
    total = 0
    for obj in view.page.objects():
        if kind is not None and obj.kind != kind:
            continue
        if author is not None and obj.author != author:
            continue
        if needle is not None:
            search = spec_of(obj).search_text
            haystack = search(obj) if search is not None else None
            if haystack is None or needle not in haystack.casefold():
                continue
        if region is not None and not _intersects(object_box(obj, view.layout), region):
            continue
        total += 1
        if len(found) < min(limit, FIND_LIMIT):
            found.append(object_summary(obj, view.layout))
    return _ok(
        {
            "revision": view.revision,
            "page_id": view.page.page_id,
            "objects": found,
            "total": total,
            "truncated": total > len(found),
        }
    )


def png_size(data: bytes) -> tuple[int, int]:
    """Width and height of a PNG, from its IHDR chunk."""
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ToolError("INTERNAL", "the renderer did not return a PNG")
    width, height = struct.unpack(">II", data[16:24])
    return int(width), int(height)


def _render(backend: Backend, args: _Args) -> Envelope:
    fit = args.str_or_none("fit") or "content"
    margin = args.number("margin", export.CONTENT_MARGIN)
    assert margin is not None
    if margin < 0:
        raise ToolError("INVALID_ARGUMENT", "render: margin must be >= 0")
    scale = args.number("scale")
    max_side = args.int_("max_side") or RENDER_MAX_SIDE
    max_side = min(max_side, RENDER_MAX_SIDE)
    region_arg = args.region("region")
    object_id = args.str_or_none("object_id")
    view = backend.read_page(args.str_or_none("page"))
    page = view.page
    if fit == "region":
        if region_arg is None:
            raise ToolError("INVALID_ARGUMENT", "render: fit=region needs region")
        rect = BBox.from_rect(
            region_arg["x"], region_arg["y"], region_arg["width"], region_arg["height"]
        )
    elif fit == "object":
        if object_id is None:
            raise ToolError("INVALID_ARGUMENT", "render: fit=object needs object_id")
        obj = page.get(object_id)
        if obj is None:
            raise ToolError(
                "INVALID_ARGUMENT", f"render: no object {object_id!r} on page {page.page_id!r}"
            )
        box = object_box(obj, view.layout)
        if box is None:
            raise ToolError("INVALID_ARGUMENT", f"render: {object_id!r} has nothing to draw")
        rect = BBox(box.min_x - margin, box.min_y - margin, box.max_x + margin, box.max_y + margin)
    elif fit in ("content", "page"):
        try:
            rect = export.resolve_view(page, fit, margin=margin)
        except ValueError as exc:
            raise ToolError("INVALID_ARGUMENT", f"render: {exc}") from None
    else:
        raise ToolError("INVALID_ARGUMENT", "render: fit must be content, page, region or object")
    longest = max(rect.width, rect.height)
    if scale is None:
        scale = min(1.0, RENDER_DEFAULT_SIDE / longest) if longest > 0 else 1.0
    if scale <= 0:
        raise ToolError("INVALID_ARGUMENT", "render: scale must be greater than 0")
    capped = longest * scale > max_side
    if capped:
        scale = max_side / longest
    region = (rect.min_x, rect.min_y, rect.width, rect.height)
    png, revision = backend.render_png(page.page_id, region, scale)
    width_px, height_px = png_size(png)
    per_px_x = rect.width / width_px
    per_px_y = rect.height / height_px
    return _ok(
        {
            "revision": revision,
            "page_id": page.page_id,
            "mime": "image/png",
            "width": width_px,
            "height": height_px,
            "scale": scale,
            "scale_capped": capped,
            "view": rect.to_dict(),
            "pixel_to_page": {
                "x0": rect.min_x,
                "y0": rect.min_y,
                "page_per_px_x": per_px_x,
                "page_per_px_y": per_px_y,
                "rule": "page_x = x0 + px * page_per_px_x; page_y = y0 + py * page_per_px_y",
            },
            "png_base64": base64.b64encode(png).decode("ascii"),
        }
    )


def _apply(backend: Backend, args: _Args) -> Envelope:
    ops = args.ops("ops")
    base = args.int_("base_revision", required=True)
    note = args.text("note")
    if "\n" in note or "\r" in note:
        raise ToolError("INVALID_ARGUMENT", "apply: note must be one line")
    allow = args.str_list("allow_foreign") or []
    key = args.str_or_none("idempotency_key") or f"{backend.actor}:{uuid.uuid4().hex}"
    for index, op in enumerate(ops):
        kind = op.get("op")
        if not isinstance(kind, str) or kind not in OP_REGISTRY:
            raise ToolError(
                "INVALID_ARGUMENT",
                f"apply: op {index} names no known op ({kind!r}); "
                f"known: {', '.join(sorted(OP_REGISTRY))}",
                index=index,
            )
    body: dict[str, Any] = {
        "base_revision": base,
        "ops": ops,
        "idempotency_key": key,
        "note": note,
        "allow_foreign": allow,
    }
    result = backend.apply(body)
    return _ok({**result, "revision": result.get("rev"), "idempotency_key": key})


def _revert(backend: Backend, args: _Args) -> Envelope:
    rev = args.int_("rev", required=True)
    note = args.text("note")
    if "\n" in note or "\r" in note:
        raise ToolError("INVALID_ARGUMENT", "revert: note must be one line")
    body: dict[str, Any] = {
        "rev": rev,
        "note": note,
        "allow_foreign": args.str_list("allow_foreign") or [],
    }
    result = backend.revert(body)
    return _ok({**result, "revision": result.get("rev")})


def _history(backend: Backend, args: _Args) -> Envelope:
    result = backend.history(
        args.str_or_none("page"), args.int_("limit"), args.int_("before")
    )
    return _ok({**result, "revision": result.get("revision")})


def _restore(backend: Backend, args: _Args) -> Envelope:
    rev = args.int_("rev", required=True)
    note = args.text("note")
    if "\n" in note or "\r" in note:
        raise ToolError("INVALID_ARGUMENT", "restore: note must be one line")
    body: dict[str, Any] = {
        "rev": rev,
        "note": note,
        "allow_foreign": args.str_list("allow_foreign") or [],
    }
    page = args.str_or_none("page")
    if page is not None:
        body["page"] = page
    result = backend.restore(body)
    return _ok({**result, "revision": result.get("rev")})


def _changes_since(backend: Backend, args: _Args) -> Envelope:
    rev = args.int_("rev", required=True)
    assert rev is not None
    result = backend.changes_since(rev)
    revisions = cast("list[dict[str, Any]]", result.get("revisions", []))
    touched: dict[str, dict[str, None]] = {}
    authors: dict[str, None] = {}
    for record in revisions:
        authors[str(record.get("author", ""))] = None
        for page_id, ids in cast("dict[str, list[str]]", record.get("touched", {})).items():
            touched.setdefault(page_id, {}).update(dict.fromkeys(ids))
    return _ok(
        {
            **result,
            "authors": [name for name in authors if name],
            "touched": {page_id: list(ids) for page_id, ids in touched.items()},
        }
    )


def _wait_for_change(backend: Backend, args: _Args) -> Envelope:
    rev = args.int_("rev", required=True)
    assert rev is not None
    timeout = args.number("timeout", 30.0)
    assert timeout is not None
    if timeout < 0 or timeout > WAIT_MAX_S:
        raise ToolError(
            "INVALID_ARGUMENT", f"wait_for_change: timeout must be 0 to {WAIT_MAX_S:g} seconds"
        )
    result = backend.wait_for_change(rev, timeout)
    if result.get("changed"):
        # Spec item 14: a question asked or answered meanwhile is named here,
        # so an agent waiting for an answer needs no second call to see it.
        try:
            events = backend.changes_since(rev).get("questions")
        except ToolError:
            events = None
        if events:
            result = {**result, "questions": events}
    return _ok(result)


def _questions(backend: Backend, args: _Args) -> Envelope:
    view = backend.read_page(args.str_or_none("page"))
    wanted = args.str_or_none("id")
    found = [
        question_view(view.page, q)
        for q in view.page.questions.values()
        if wanted is None or q.question_id == wanted
    ]
    if wanted is not None and not found:
        raise ToolError(
            "INVALID_ARGUMENT", f"questions: no question {wanted!r} on page {view.page.page_id!r}"
        )
    return _ok({"revision": view.revision, "page_id": view.page.page_id, "questions": found})


def _measure(backend: Backend, args: _Args) -> Envelope:
    payload = {k: v for k, v in args.values.items() if v is not None}
    return _ok(backend.measure(payload))


def _claim(backend: Backend, args: _Args) -> Envelope:
    region = args.region("region")
    if region is None:
        raise ToolError("INVALID_ARGUMENT", "claim: region is required")
    ttl = args.number("ttl")
    note = args.text("note")
    return _ok(backend.claim(args.str_or_none("page"), region, ttl, note))


def _release(backend: Backend, args: _Args) -> Envelope:
    return _ok(backend.release(args.required_str("claim_id")))


def _presence(backend: Backend, args: _Args) -> Envelope:
    if args.flag("clear"):
        given = args.values
        extra = sorted(name for name in given if name != "clear" and given[name] is not None)
        if extra:
            raise ToolError("INVALID_ARGUMENT", f"presence: clear takes no {', '.join(extra)}")
        return _ok(backend.presence({"clear": True}))
    x, y = args.number("x"), args.number("y")
    if x is None or y is None:
        raise ToolError("INVALID_ARGUMENT", "presence: x and y are required (or clear: true)")
    body: dict[str, Any] = {"x": x, "y": y}
    page = args.str_or_none("page")
    if page is not None:
        body["page_id"] = page
    label = args.str_or_none("label")
    if label is not None:
        body["label"] = label
    ttl = args.number("ttl")
    if ttl is not None:
        body["ttl"] = ttl
    return _ok(backend.presence(body))


def _reattach(backend: Backend, args: _Args) -> Envelope:
    del args
    return _ok(backend.reattach())


_SWITCH = {
    "type": "boolean",
    "description": "attach mode: must be true; this replaces the board the person sees",
}

TOOLS: Final[tuple[ToolSpec, ...]] = (
    ToolSpec(
        "session_list",
        "List the saved sessions (library mode) or the open file, the active one, and who "
        "you are (mode, actor).",
        _schema({}),
        _session_list,
    ),
    ToolSpec(
        "session_open",
        "Open a saved session by id, or a board file (.ape, .ape.json, .apesketch.json) by "
        "path. In attach mode this switches the person's board: only when asked, with "
        "switch_board=true.",
        _schema(
            {
                "id": {"type": "string"},
                "path": {"type": "string"},
                "switch_board": _SWITCH,
            }
        ),
        _session_open,
    ),
    ToolSpec(
        "session_new",
        "Start an empty board: a library session (title), or in local file mode a new file "
        "(path). Attach mode needs switch_board=true.",
        _schema(
            {
                "title": {"type": "string"},
                "path": {"type": "string"},
                "switch_board": _SWITCH,
            }
        ),
        _session_new,
    ),
    ToolSpec(
        "session_save",
        "Save the board now (atomic, deterministic). apply already saves in local mode and "
        "the host autosaves; use this to set a title or flush.",
        _schema({"title": {"type": "string"}}),
        _session_save,
    ),
    ToolSpec(
        "session_rename",
        "Rename a library session (the active one when id is absent).",
        _schema({"id": {"type": "string"}, "title": {"type": "string"}}, ["title"]),
        _session_rename,
    ),
    ToolSpec(
        "page_get",
        "Read a page: revision, every object (id, kind, author, z, bbox as drawn; text with "
        "content, measured lines, content_height and overflow) and the live claims. Pass "
        "ids to re-read only those (after STALE); full=true adds each object's whole dict.",
        _schema(
            {
                "page": _PAGE,
                "ids": {"type": "array", "items": {"type": "string"}},
                "full": {"type": "boolean"},
            }
        ),
        _page_get,
    ),
    ToolSpec(
        "pages",
        "List the board's pages in order: page_id, name, how many objects, index and a deep "
        "link (/#page=<id>; add &obj=<id> or &region=x,y,w,h). default_page is the page "
        "read when a tool names none. Pages are changed with the ops add_page, rename_page, "
        "move_page and delete_page; ops on an unknown page are refused.",
        _schema({}),
        _pages,
    ),
    ToolSpec(
        "render",
        "Render a page to PNG and look at it. fit=content (default), page, region (with "
        "region) or object (with object_id, plus margin). Returns the image and "
        "pixel_to_page, which maps a pixel back to page coordinates.",
        _schema(
            {
                "page": _PAGE,
                "fit": {"type": "string", "enum": ["content", "page", "region", "object"]},
                "region": _REGION,
                "object_id": {"type": "string"},
                "scale": {"type": "number", "exclusiveMinimum": 0},
                "margin": {"type": "number", "minimum": 0},
                "max_side": {"type": "integer", "minimum": 16, "maximum": RENDER_MAX_SIDE},
            }
        ),
        _render,
    ),
    ToolSpec(
        "apply",
        "Commit ops as one batch, all or none, based on base_revision (the revision you "
        "read). Ids: send \"\" to have one assigned (returned in ids, by op index) and "
        "\"$k\" to name the object op k created. Another actor's object needs its id in "
        "allow_foreign. STALE names the changed ids: re-read them and retry.",
        _schema(
            {
                "ops": {"type": "array", "items": {"type": "object"}, "minItems": 1},
                "base_revision": {"type": "integer", "minimum": 0},
                "note": {"type": "string", "maxLength": 200},
                "allow_foreign": {"type": "array", "items": {"type": "string"}},
                "idempotency_key": {"type": "string"},
            },
            ["ops", "base_revision"],
        ),
        _apply,
    ),
    ToolSpec(
        "revert",
        "Roll one revision back as a new revision (rev: from apply's result or "
        "changes_since). What it created goes, what it edited or erased is as before; "
        "later ink and objects stay. Your own revisions need nothing more; another "
        "actor's needs the changed ids in allow_foreign. REFUSED with reason conflict "
        "names the ids a later revision changed; no_records: too old to roll back.",
        _schema(
            {
                "rev": {"type": "integer", "minimum": 1},
                "note": {"type": "string", "maxLength": 180},
                "allow_foreign": {"type": "array", "items": {"type": "string"}},
            },
            ["rev"],
        ),
        _revert,
    ),
    ToolSpec(
        "history",
        "The board's revision log, newest first: rev, author, note, time (null when the "
        "host did not see it made), the ids each touched per page, and whether it can be "
        "reverted (revertible) or a page restored to it (restorable). page keeps the "
        "revisions that touched that page; before (a rev, the answer's next_before) pages "
        "back. Use it to find the rev for revert or restore.",
        _schema(
            {
                "page": _PAGE,
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                "before": {"type": "integer", "minimum": 1},
            }
        ),
        _history,
    ),
    ToolSpec(
        "restore",
        "Make one page look as it did right after revision rev, as ONE new revision "
        "(history is not rewritten; revert it to undo the restore). Every recorded "
        "revision after rev that changed the page is undone, newest first: ink and edits "
        "of the person's and other agents' included, so every object whose state changes "
        "that you did not create must be in allow_foreign (the refusal lists them). "
        "page defaults to the active page. REFUSED reason no_records names the revision "
        "whose records are gone; empty: nothing to restore.",
        _schema(
            {
                "rev": {"type": "integer", "minimum": 1},
                "page": _PAGE,
                "note": {"type": "string", "maxLength": 180},
                "allow_foreign": {"type": "array", "items": {"type": "string"}},
            },
            ["rev"],
        ),
        _restore,
    ),
    ToolSpec(
        "find",
        "Find objects on a page by text substring (case-insensitive), kind, author or a "
        "region their drawn box touches.",
        _schema(
            {
                "page": _PAGE,
                "text": {"type": "string"},
                "kind": {"type": "string", "enum": list(kind_names())},
                "author": {"type": "string"},
                "region": _REGION,
                "limit": {"type": "integer", "minimum": 1, "maximum": FIND_LIMIT},
            }
        ),
        _find,
    ),
    ToolSpec(
        "changes_since",
        "What changed after revision rev: each revision's author, note and touched ids, "
        "merged touched ids per page, and the authors; questions lists each question asked "
        "or answered since (answered, answers, changed, by). complete=false: read the page "
        "again.",
        _schema({"rev": {"type": "integer", "minimum": 0}}, ["rev"]),
        _changes_since,
    ),
    ToolSpec(
        "wait_for_change",
        f"Block until the revision is no longer rev (the person drew, another agent wrote), "
        f"or timeout seconds (at most {WAIT_MAX_S:g}). Then changes_since(rev); a question "
        f"answered meanwhile is already listed in questions.",
        _schema(
            {
                "rev": {"type": "integer", "minimum": 0},
                "timeout": {"type": "number", "minimum": 0, "maximum": WAIT_MAX_S},
            },
            ["rev"],
        ),
        _wait_for_change,
    ),
    ToolSpec(
        "questions",
        "Read the questions on a page (or one, by id) and their answers: the person's "
        "strokes and text boxes linked to each (answer_of), typed text, any recognised "
        "text, and answer_region (render it with fit=region to read the handwriting). Ask "
        "with an add_question op; wait_for_change names questions answered meanwhile.",
        _schema({"page": _PAGE, "id": {"type": "string"}}),
        _questions,
    ),
    ToolSpec(
        "measure",
        "Measure text before placing it: {content | blocks, width, font_size?, bold?, "
        "italic?} -> width, height, content_height and the wrapped lines, as the board "
        "wraps them. Use content_height as the text box height.",
        _schema(
            {
                "content": {"type": "string"},
                "blocks": {"type": "array", "items": {"type": "object"}},
                "width": {"type": "number", "exclusiveMinimum": 0},
                "font_size": {"type": "number", "exclusiveMinimum": 0},
                "bold": {"type": "boolean"},
                "italic": {"type": "boolean"},
            },
            ["width"],
        ),
        _measure,
    ),
    ToolSpec(
        "claim",
        "Show that you are working in a region (a dashed, labelled box on the board). "
        "Display only, never enforced. It ends when your next batch on that page commits, "
        "when you release it, or after ttl seconds (default 120, at most 600).",
        _schema(
            {
                "page": _PAGE,
                "region": _REGION,
                "ttl": {"type": "number", "exclusiveMinimum": 0, "maximum": 600},
                "note": {"type": "string", "maxLength": 120},
            },
            ["region"],
        ),
        _claim,
    ),
    ToolSpec(
        "release",
        "End one of your claims.",
        _schema({"claim_id": {"type": "string"}}, ["claim_id"]),
        _release,
    ),
    ToolSpec(
        "presence",
        "Show where you are working: your cursor (a point and a short label) on the board, "
        "for a few seconds. Send it again to keep it there or to move it (at most ten a "
        "second reach the boards; more are kept, not sent). It is not part of the board: "
        "nothing is saved, exported or put in the history. For an area use claim. "
        "clear: true ends it now.",
        _schema(
            {
                "page": _PAGE,
                "x": {"type": "number", "description": "page px"},
                "y": {"type": "number", "description": "page px"},
                "label": {"type": "string", "maxLength": 40},
                "ttl": {"type": "number", "exclusiveMinimum": 0, "maximum": 30},
                "clear": {"type": "boolean"},
            },
            [],
        ),
        _presence,
    ),
    ToolSpec(
        "reattach",
        "Attach mode, after DETACHED: attach to the host of the root again (a new actor). "
        "Re-read the page before writing.",
        _schema({}),
        _reattach,
    ),
)

TOOLS_BY_NAME: Final[dict[str, ToolSpec]] = {spec.name: spec for spec in TOOLS}


def tools() -> list[dict[str, Any]]:
    """Every tool as a plain MCP ``Tool`` dict, in order."""
    return [spec.to_dict() for spec in TOOLS]


def call(backend: Backend, name: str, arguments: object) -> Envelope:
    """Run one tool; always an envelope, never an exception."""
    spec = TOOLS_BY_NAME.get(name)
    if spec is None:
        return failure(
            "INVALID_ARGUMENT",
            f"no tool {name[:64]!r}; the tools are {', '.join(TOOLS_BY_NAME)}",
        )
    try:
        return spec.run(backend, _Args(name, arguments, spec.known))
    except ToolError as exc:
        return failure(exc.code, f"{exc.message}", **exc.detail)
    except Exception as exc:
        return failure("INTERNAL", f"{name} failed inside the agent: {type(exc).__name__}: {exc}")
