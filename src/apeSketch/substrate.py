"""Shared ape* document file conventions.

Minimal helpers for the consolidated ape* substrate (ADR 0008). The family
suffix is ``.ape`` (ADR 0014); ``.ape.json`` and ``.apesketch.json`` are read
as legacy names.
Designed to move into a shared package when multiple ape* products import
them; apeSketch is the first consumer.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import time
from pathlib import Path
from typing import Any

APE_FILE_EXTENSION = ".ape"
LEGACY_APE_JSON_EXTENSION = ".ape.json"
LEGACY_SKETCH_EXTENSION = ".apesketch.json"
PLAIN_JSON_EXTENSION = ".json"

#: Every suffix a reader accepts, longest match first so ``x.ape.json`` is
#: stripped as ``.ape.json``, not ``.json`` (ADR 0014 decision 7).
READABLE_EXTENSIONS = (
    LEGACY_APE_JSON_EXTENSION,
    LEGACY_SKETCH_EXTENSION,
    APE_FILE_EXTENSION,
    PLAIN_JSON_EXTENSION,
)

SESSION_DOC_NAME = f"document{APE_FILE_EXTENSION}"
LEGACY_APE_JSON_SESSION_DOC_NAME = f"document{LEGACY_APE_JSON_EXTENSION}"
LEGACY_SESSION_DOC_NAME = f"document{LEGACY_SKETCH_EXTENSION}"
#: Library document names read before the current one, newest first.
LEGACY_SESSION_DOC_NAMES = (LEGACY_APE_JSON_SESSION_DOC_NAME, LEGACY_SESSION_DOC_NAME)


def canonical_json(data: Any) -> str:
    """Deterministic JSON text for anything written to a library or file.

    Sorted keys, two-space indent, real UTF-8 (not ``\\uXXXX`` escapes), one
    trailing newline. Saving an unchanged value twice gives identical bytes,
    so a board kept in git diffs only by what changed. A string that cannot be
    UTF-8 (a lone surrogate from the client) falls back to escapes, which are
    still deterministic. ``NaN`` and ``Infinity`` are not JSON: a value
    holding one raises ``ValueError`` rather than being written.
    """
    text = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False, allow_nan=False)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        text = json.dumps(data, indent=2, sort_keys=True, ensure_ascii=True, allow_nan=False)
    return text + "\n"


def _refuse_constant(name: str) -> object:
    raise ValueError(f"{name} is not a JSON number")


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"{text} is not a finite number")
    return value


def loads_strict(text: str | bytes) -> object:
    """``json.loads`` that refuses ``NaN``, ``Infinity`` and numbers too big for a float.

    Python's ``json`` reads all three (as non-finite floats) though JSON has
    none of them; a request body or WebSocket message carrying one is refused
    with ``ValueError`` (``json.JSONDecodeError`` is one too) before an op sees it.
    """
    return json.loads(text, parse_constant=_refuse_constant, parse_float=_finite_float)


def _replace(source: Path, target: Path) -> None:
    """``os.replace``, retried briefly: on Windows it is refused (access denied)
    while another writer's replace of the same target is in flight."""
    for attempt in range(50):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == 49:
                raise
            time.sleep(0.01)


def write_text_atomic(path: str | Path, text: str) -> None:
    """Write ``text`` as UTF-8 with LF endings on every platform, atomically.

    Bytes go to a sibling temp file that then replaces ``path``, so a reader
    never sees half a file. ``Path.write_text`` is avoided: on Windows it
    turns ``\\n`` into CRLF.
    """
    target = Path(path)
    # A temp name of its own per write: two writers never share one temp file.
    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(text.encode("utf-8"))
        _replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def title_from_filename(filename: str | None) -> str | None:
    """Derive a human title from a document filename stem."""
    if not isinstance(filename, str) or not filename.strip():
        return None
    name = Path(filename.strip()).name
    lowered = name.lower()
    for suffix in READABLE_EXTENSIONS:
        if lowered.endswith(suffix):
            stem = name[: -len(suffix)]
            return stem.strip() or None
    stem = Path(name).stem.strip()
    return stem or None


def title_from_open_request(title: str | None, filename: str | None) -> str:
    if isinstance(title, str) and title.strip():
        return title.strip()
    from_name = title_from_filename(filename)
    return from_name if from_name else "Untitled"


def is_ape_envelope(data: dict[str, Any]) -> bool:
    schema = data.get("schema")
    return isinstance(schema, str) and ".document." in schema


def product_from_schema(schema: str) -> str | None:
    """Return product id from e.g. ``apeSketch.document.v1`` (any version routes alike)."""
    parts = schema.split(".")
    if len(parts) >= 3 and parts[1] == "document":
        return parts[0]
    return None


def export_filename(*, product: str, revision: int, stamp: int | None = None) -> str:
    """Default download name for a document export."""
    if stamp is not None:
        return f"{product.lower()}-{stamp}{APE_FILE_EXTENSION}"
    return f"{product.lower()}-{revision}{APE_FILE_EXTENSION}"
