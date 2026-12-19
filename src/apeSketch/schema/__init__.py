"""JSON Schemas (draft 2020-12) for the v1 Document and its ops, shipped with the package.

- ``document.v1.json``: a saved Document (``Document.to_dict``).
- ``ops.v1.json``: one op (``ops.op_to_dict``); each op definition carries
  ``examples``.
- ``batch.v1.json``: an atomic batch of ops, as ``POST /api/ops`` and the
  WebSocket ``batch`` message carry it, with its answers, its broadcast and
  the revision records of ``Document.changes_since`` under ``$defs``.
- ``layout.v1.json``: measured text layout (``textlayout``), derived and never
  stored: a snapshot's ``layout`` map and ``POST /api/measure``.
- ``auth.v1.json``: write authentication and pairing: ``POST /api/agents/attach``,
  ``GET /api/pair``, the 401/403 refusals and the ``host.json`` stamp.

``document.v1.json`` and ``batch.v1.json`` refer to ``ops.v1.json`` by its
``$id``. Validators that resolve references (``jsonschema`` with
``referencing``) need them all loaded; see ``all_schemas``. apeSketch does not
depend on a validator at runtime.
"""

from __future__ import annotations

import json
from importlib import resources
from typing import Any

DOCUMENT_SCHEMA = "document.v1.json"
OPS_SCHEMA = "ops.v1.json"
BATCH_SCHEMA = "batch.v1.json"
LAYOUT_SCHEMA = "layout.v1.json"
AUTH_SCHEMA = "auth.v1.json"
_SCHEMAS = (DOCUMENT_SCHEMA, OPS_SCHEMA, BATCH_SCHEMA, LAYOUT_SCHEMA, AUTH_SCHEMA)


def load_schema(name: str) -> dict[str, Any]:
    """Read one shipped schema by file name (``document.v1.json``, ``ops.v1.json``, ...)."""
    if name not in _SCHEMAS:
        raise ValueError(f"unknown schema {name!r}")
    text = resources.files("apeSketch.schema").joinpath(name).read_text(encoding="utf-8")
    data: dict[str, Any] = json.loads(text)
    return data


def all_schemas() -> dict[str, dict[str, Any]]:
    """Every shipped schema keyed by its ``$id``."""
    out: dict[str, dict[str, Any]] = {}
    for name in _SCHEMAS:
        schema = load_schema(name)
        out[str(schema["$id"])] = schema
    return out
