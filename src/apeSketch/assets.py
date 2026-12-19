"""Binary asset store for board images (kept out of the ops log).

Rasters (PNG, JPEG, GIF, WebP) are stored as sent once their bytes are seen to
be that format. SVG is stored only as ``svgsafe.sanitize_svg`` rewrites it, and
its id is the hash of those sanitised bytes; an SVG read back from disk goes
through the sanitiser again, so a file dropped into the folder by hand is never
served as it is.
"""

from __future__ import annotations

import base64
import hashlib
import re
import threading
from dataclasses import dataclass
from pathlib import Path

from apeSketch.errors import DocumentError
from apeSketch.svgsafe import SVG_MIME, looks_like_svg, sanitize_svg

ASSET_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
"""Every asset id form the store writes (``a-<token_urlsafe>``). No dot, slash,
backslash or glob character, so an id can never name a file outside the
asset folder."""


def is_asset_id(value: object) -> bool:
    """Whether ``value`` is a well-formed asset id (see ``ASSET_ID_RE``)."""
    return isinstance(value, str) and ASSET_ID_RE.match(value) is not None


MAX_ASSET_BYTES = 8 * 1024 * 1024
RASTER_MIME = frozenset({"image/png", "image/jpeg", "image/webp", "image/gif"})
ALLOWED_MIME = {*RASTER_MIME, "image/jpg", SVG_MIME}


@dataclass(frozen=True, slots=True)
class StoredAsset:
    asset_id: str
    mime: str
    data: bytes


def asset_id_for(data: bytes) -> str:
    """Content-addressed id: ``a-`` plus the first 16 hex digits of SHA-256.

    The same bytes always get the same id, so a board kept in git does not
    grow a copy per upload. Older stores hold random ``a-<token>`` ids; those
    files keep resolving by name (``AssetStore.get`` never parses an id).
    """
    return f"a-{hashlib.sha256(data).hexdigest()[:16]}"


class AssetStore:
    """In-memory asset store with optional disk mirror under ``root``."""

    def __init__(self, root: Path | None = None) -> None:
        self._root = root
        self._lock = threading.Lock()
        self._items: dict[str, StoredAsset] = {}
        if self._root is not None:
            self._root.mkdir(parents=True, exist_ok=True)

    def put_bytes(self, data: bytes, mime: str) -> StoredAsset:
        """Store ``data``; its format comes from its bytes when they show one.

        A raster is kept as sent. An SVG (declared, or bytes that read as
        markup) is kept as ``sanitize_svg`` rewrites it, or refused with the
        sanitiser's reason. Bytes declared as a raster that are not one are
        refused.
        """
        if not data:
            raise DocumentError("empty asset")
        if len(data) > MAX_ASSET_BYTES:
            raise DocumentError(f"asset exceeds {MAX_ASSET_BYTES} bytes")
        mime_norm = _normalize_mime(mime)
        sniffed = _sniff_mime(data)
        if sniffed:
            mime_norm = sniffed
        elif mime_norm == SVG_MIME or looks_like_svg(data):
            data = sanitize_svg(data)
            mime_norm = SVG_MIME
        elif mime_norm in RASTER_MIME:
            raise DocumentError(f"the data is not a {mime_norm} image")
        if mime_norm not in ALLOWED_MIME:
            raise DocumentError(f"unsupported image type {mime!r}")
        asset_id = asset_id_for(data)
        with self._lock:
            # Same bytes, same id: keep what is there and write nothing.
            existing = self._items.get(asset_id) or self._read_disk(asset_id)
            if existing is not None:
                self._items[asset_id] = existing
                return existing
            item = StoredAsset(asset_id=asset_id, mime=mime_norm, data=data)
            self._items[asset_id] = item
            if self._root is not None:
                path = self._root / f"{asset_id}{_ext_for_mime(mime_norm)}"
                path.write_bytes(data)
                meta = self._root / f"{asset_id}.mime"
                meta.write_text(mime_norm, encoding="utf-8")
        return item

    def put_base64(self, data_b64: str, mime: str) -> StoredAsset:
        try:
            raw = base64.b64decode(data_b64, validate=False)
        except Exception as exc:  # noqa: BLE001 — surface as DocumentError
            raise DocumentError("invalid base64 asset data") from exc
        return self.put_bytes(raw, mime)

    def get(self, asset_id: str) -> StoredAsset | None:
        if not is_asset_id(asset_id):
            return None
        with self._lock:
            item = self._items.get(asset_id)
            if item is not None:
                return item
        item = self._read_disk(asset_id)
        if item is not None:
            with self._lock:
                self._items[asset_id] = item
        return item

    def _read_disk(self, asset_id: str) -> StoredAsset | None:
        """The asset stored under ``asset_id`` on disk, whatever its id's form.

        Only an allowed image type is read; an SVG is sanitised again (it may
        not have been written by this store), and one the sanitiser refuses
        reads as missing.
        """
        if not is_asset_id(asset_id):
            return None
        if self._root is None:
            return None
        for path in self._root.glob(f"{asset_id}.*"):
            if path.suffix == ".mime":
                continue
            mime_path = self._root / f"{asset_id}.mime"
            mime = (
                mime_path.read_text(encoding="utf-8").strip()
                if mime_path.is_file()
                else _mime_for_ext(path.suffix)
            )
            mime = _normalize_mime(mime)
            if mime not in ALLOWED_MIME:
                return None
            data = path.read_bytes()
            if mime == SVG_MIME:
                try:
                    data = sanitize_svg(data)
                except DocumentError:
                    return None
            return StoredAsset(asset_id=asset_id, mime=mime, data=data)
        return None

    def ids_on_disk(self) -> list[str]:
        """Every ``a-*`` asset id with a file under the root, sorted.

        Only names this store writes count; anything else in the folder is
        not ours and is never listed (so a clean-up cannot touch it).
        """
        if self._root is None:
            return []
        ids = {
            p.name.split(".", 1)[0]
            for p in self._root.iterdir()
            if p.is_file() and p.name.startswith("a-")
        }
        return sorted(ids)

    def files_for(self, asset_id: str) -> list[Path]:
        """The data and ``.mime`` files that make up ``asset_id`` on disk."""
        if not is_asset_id(asset_id):
            return []
        if self._root is None:
            return []
        return sorted(self._root.glob(f"{asset_id}.*"))

    def forget(self, asset_id: str) -> None:
        """Drop ``asset_id`` from the in-memory cache (after its files go)."""
        with self._lock:
            self._items.pop(asset_id, None)

    def data_uri(self, asset_id: str) -> str | None:
        item = self.get(asset_id)
        if item is None:
            return None
        encoded = base64.b64encode(item.data).decode("ascii")
        return f"data:{item.mime};base64,{encoded}"


def _normalize_mime(mime: str) -> str:
    value = mime.strip().lower()
    if ";" in value:
        value = value.split(";", 1)[0].strip()
    if value == "image/jpg":
        return "image/jpeg"
    return value


def _sniff_mime(data: bytes) -> str | None:
    if len(data) >= 8 and data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(data) >= 3 and data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 6 and data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _ext_for_mime(mime: str) -> str:
    return {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/webp": ".webp",
        "image/gif": ".gif",
        SVG_MIME: ".svg",
    }.get(mime, ".bin")


def _mime_for_ext(ext: str) -> str:
    return {
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".webp": "image/webp",
        ".gif": "image/gif",
        ".svg": SVG_MIME,
    }.get(ext.lower(), "application/octet-stream")
