"""Two agents and one table, through the tool bodies (spec item 13).

Cells are addressed by row and column id, so two agents fill one table from one
read; a clash names the part, and ``page_get`` reads its table.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agentkit import ok, refused, stamped_host

from apeSketch.agent.attach import AttachBackend


def _cell(table_id: str, row_id: str, col_id: str, content: str) -> dict[str, Any]:
    return {"op": "set_cell", "table_id": table_id, "row_id": row_id, "col_id": col_id,
            "content": content}  # fmt: skip


def test_two_agents_fill_one_table_from_one_read(tmp_path: Path) -> None:
    with stamped_host(tmp_path / "root"):
        first = AttachBackend(tmp_path / "root", client="a")
        second = AttachBackend(tmp_path / "root", client="b")
        made = ok(first, "apply", base_revision=0, note="a table", ops=[
            {"op": "add_table", "table_id": "", "x": 40, "y": 40, "header_rows": 1,
             "columns": [{"width": 140}, {"width": 80, "align": "right"}],
             "rows": [["Load", "kN"], ["Dead", ""], ["Live", ""]]},
            {"op": "insert_row", "table_id": "$0", "row_id": "", "cells": {"c1": "Wind"}},
            {"op": "set_cell", "table_id": "$0", "row_id": "$1", "col_id": "c2", "content": "7"},
        ])  # fmt: skip
        table_id, wind = made["ids"]["0"], made["ids"]["1"]
        assert table_id.startswith("agent-a-1-") and wind.startswith("agent-a-1-")

        (table,) = ok(second, "page_get")["objects"]
        base = ok(second, "page_get")["revision"]
        assert table["kind"] == "table" and table["author"] == first.actor
        assert [row["id"] for row in table["rows"]] == ["r1", "r2", "r3", wind]
        assert table["rows"][3]["cells"] == {"c1": "Wind", "c2": "7"}

        # The table is the first agent's: the second names it, not the cell.
        error = refused(second, "apply", "REFUSED", base_revision=base,
                        ops=[_cell(table_id, "r2", "c2", "12")])  # fmt: skip
        assert error["foreign"] == [table_id]
        # One read, three batches: a cell each, and a row.
        ok(first, "apply", base_revision=base, ops=[_cell(table_id, "r3", "c2", "5")])
        ok(second, "apply", base_revision=base, allow_foreign=[table_id],
           ops=[_cell(table_id, "r2", "c2", "12")])  # fmt: skip
        ok(second, "apply", base_revision=base, allow_foreign=[table_id],
           ops=[{"op": "insert_row", "table_id": table_id, "row_id": "snow", "before": "r3",
                 "cells": {"c1": "Snow"}}])  # fmt: skip
        # The same cell again from that read: stale, and it says which cell.
        error = refused(first, "apply", "STALE", base_revision=base,
                        ops=[_cell(table_id, "r2", "c2", "13")])  # fmt: skip
        assert error["changed"] == [f"{table_id}/r2/c2"]
        again = ok(first, "page_get", ids=error["changed"])
        assert again["missing"] == [] and [obj["id"] for obj in again["objects"]] == [table_id]
        rows = {row["id"]: row["cells"] for row in again["objects"][0]["rows"]}
        assert list(rows) == ["r1", "r2", "snow", "r3", wind]
        assert rows["r2"]["c2"] == "12" and rows["r3"]["c2"] == "5"

        changes = ok(first, "changes_since", rev=base)
        assert changes["touched"]["p0"] == [
            f"{table_id}/r3/c2", f"{table_id}/r2/c2", f"{table_id}/snow",
        ]  # fmt: skip
        # A cell of a row deleted since: stale on the cell the batch meant to write.
        ok(first, "apply", base_revision=again["revision"],
           ops=[{"op": "delete_row", "table_id": table_id, "row_id": "snow"}])  # fmt: skip
        error = refused(second, "apply", "STALE", base_revision=again["revision"],
                        allow_foreign=[table_id],
                        ops=[_cell(table_id, "snow", "c2", "1")])  # fmt: skip
        assert error["changed"] == [f"{table_id}/snow/c2"]
        assert [obj["id"] for obj in ok(second, "page_get", ids=error["changed"])["objects"]] == [
            table_id
        ]
        assert ok(second, "page_get", ids=["nothing/here"])["missing"] == ["nothing/here"]
