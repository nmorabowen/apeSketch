"""Find and remove assets that no saved session references.

``python -m apeSketch gc-assets`` lands here. An asset is kept when any image
on any page of any document in the instance's session library names it.
Documents are found by every suffix ``substrate`` reads, so a library that
still holds ``.ape.json`` or ``.apesketch.json`` files is scanned in full.

Two ways a "stale" asset is not stale are the caller's to rule out, so this
module reports them instead of guessing: a host that is running (its board
may hold an image that no autosave has written yet) and a document bound to
the host with ``--file`` that lives outside the library. The CLI refuses the
first and offers ``--also`` for the second.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from apeSketch.assets import AssetStore
from apeSketch.errors import DocumentError
from apeSketch.substrate import (
    APE_FILE_EXTENSION,
    LEGACY_APE_JSON_EXTENSION,
    LEGACY_SKETCH_EXTENSION,
    PLAIN_JSON_EXTENSION,
    is_ape_envelope,
)

_DOCUMENT_SUFFIXES = (LEGACY_APE_JSON_EXTENSION, LEGACY_SKETCH_EXTENSION, APE_FILE_EXTENSION)


@dataclass(frozen=True)
class GcReport:
    documents: int
    referenced: tuple[str, ...]
    stale: tuple[str, ...]
    stale_bytes: int
    removed: bool


def _candidate_documents(base: Path) -> Iterable[Path]:
    if base.is_file():
        yield base
        return
    if not base.is_dir():
        return
    for path in sorted(base.rglob("*")):
        if path.is_file() and path.name.lower().endswith(
            (*_DOCUMENT_SUFFIXES, PLAIN_JSON_EXTENSION)
        ):
            yield path


def _as_object(value: object) -> dict[str, Any] | None:
    """``value`` as a JSON object with string keys, or ``None`` if it is not one."""
    if not isinstance(value, dict):
        return None
    return {str(k): v for k, v in cast("dict[object, Any]", value).items()}


def _read_json_object(path: Path) -> dict[str, Any]:
    try:
        parsed: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DocumentError(f"cannot read {path}: {exc}") from exc
    data = _as_object(parsed)
    if data is None:
        raise DocumentError(f"cannot read {path}: JSON root is not an object")
    return data


def _image_asset_ids(data: dict[str, Any]) -> set[str]:
    """Asset ids the document's images name: page state first, else the op log."""
    found: set[str] = set()
    pages = _as_object(data.get("pages"))
    if pages is not None:
        for page_raw in pages.values():
            images = _as_object((_as_object(page_raw) or {}).get("images")) or {}
            for image_raw in images.values():
                asset_id = (_as_object(image_raw) or {}).get("asset_id")
                if isinstance(asset_id, str):
                    found.add(asset_id)
        return found
    ops: object = data.get("ops")
    if isinstance(ops, list):
        for op_raw in cast("list[object]", ops):
            op = _as_object(op_raw) or {}
            if op.get("op") in ("add_image", "replace_image_source") and isinstance(
                op.get("asset_id"), str
            ):
                found.add(op["asset_id"])
    return found


def referenced_asset_ids(
    sessions_dir: Path, also: Iterable[Path] = ()
) -> tuple[set[str], int]:
    """(asset ids referenced, documents scanned) under ``sessions_dir`` and ``also``.

    A document that cannot be read raises ``DocumentError``: a clean-up that
    skipped one would delete what that document uses. A plain ``.json`` is a
    document only when it carries the ape envelope (``meta.json`` does not).
    """
    refs: set[str] = set()
    scanned = 0
    for base in (sessions_dir, *also):
        for path in _candidate_documents(base):
            if base.is_dir() and not path.name.lower().endswith(_DOCUMENT_SUFFIXES):
                # A stray .json in the library: only the ape envelope counts,
                # and one that does not parse is not ours to block on.
                try:
                    data = _read_json_object(path)
                except DocumentError:
                    continue
                if not is_ape_envelope(data):
                    continue
            else:
                data = _read_json_object(path)
            refs |= _image_asset_ids(data)
            scanned += 1
    return refs, scanned


def gc_assets(
    sessions_dir: Path,
    assets_dir: Path,
    *,
    dry_run: bool,
    also: Iterable[Path] = (),
) -> GcReport:
    """Report (and unless ``dry_run``, delete) assets nothing references."""
    refs, scanned = referenced_asset_ids(sessions_dir, also)
    store = AssetStore(assets_dir) if assets_dir.is_dir() else None
    on_disk = store.ids_on_disk() if store is not None else []
    stale = tuple(sid for sid in on_disk if sid not in refs)
    stale_bytes = 0
    if store is not None:
        for sid in stale:
            files = store.files_for(sid)
            stale_bytes += sum(p.stat().st_size for p in files)
            if not dry_run:
                for path in files:
                    path.unlink()
                store.forget(sid)
    kept = tuple(sorted(sid for sid in on_disk if sid in refs))
    return GcReport(
        documents=scanned,
        referenced=kept,
        stale=stale,
        stale_bytes=stale_bytes,
        removed=not dry_run,
    )
