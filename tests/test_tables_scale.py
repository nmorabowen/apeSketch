"""Tables at scale, and the ids around them (review of Phase 1 items 8 and 13).

- An op that erases nothing never routes a connector, so a connector bound to
  a big table no longer makes every unrelated op lay the table out
  (``Document._dispatch``, ``structure.pin_bindings(only=...)``; the board's
  ``structure.js`` ``pinErased``).
- A table's layout is cached until the table changes (``tablelayout.cached_layout``).
- A table holds at most ``MAX_CELLS`` cells.
- A host-assigned row or column id is free in its own table, after a reload too.
- No object or group id holds ``/`` (the journal's part separator); an old
  file's are renamed as it loads.
- ``insert_column`` stores no blank cell.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import pytest

from apeSketch import tablelayout, textlayout
from apeSketch.document import Document
from apeSketch.errors import BatchError, DocumentError, StaleError
from apeSketch.kinds import table as table_kind
from apeSketch.kinds.table import PART_ID_RE, TableObject
from apeSketch.ops._base import REGISTRY, part_tag
from apeSketch.tablelayout import cached_layout, layout_table, table_layout_entry
from apeSketch.textlayout import pages_layout

STATIC = Path(textlayout.__file__).parent / "host" / "static"
AGENT = "agent:claude#1"


def _big_table_doc(rows: int = 200, columns: int = 50, connectors: int = 6) -> Document:
    """A table of ``rows`` x ``columns`` cells with some text, and connectors bound to it."""
    doc = Document()
    grid = [[f"cell {r},{c} with words" for c in range(columns)] for r in range(rows)]
    doc.apply_dict({"op": "add_table", "table_id": "t", "rows": grid, "columns": columns})
    for i in range(connectors):
        doc.apply_dict(
            {
                "op": "add_connector",
                "connector_id": f"k{i}",
                "start": {"object_id": "t"},
                "end": {"x": -100.0, "y": float(10 * i)},
            }
        )
    return doc


@pytest.fixture
def layout_calls(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Each full table layout, by table id (``tablelayout.layout_table``)."""
    calls: list[str] = []
    real = tablelayout.layout_table

    def counted(table: TableObject, reuse: Any = None) -> Any:
        calls.append(table.table_id)
        return real(table, reuse)

    monkeypatch.setattr(tablelayout, "layout_table", counted)
    return calls


# ---------------------------------------------------------------- A: pins only for erases


def test_an_unrelated_op_lays_out_no_bound_table(layout_calls: list[str]) -> None:
    doc = _big_table_doc()
    layout_calls.clear()
    doc.apply_dict({"op": "add_text", "text_id": "x", "content": "hi", "width": 100, "height": 30})
    doc.apply_batch(
        [
            {"op": "add_text", "text_id": f"b{i}", "content": "hi", "width": 100, "height": 30}
            for i in range(10)
        ],
        base_revision=doc.revision,
    )
    doc.apply_dict({"op": "set_text_content", "text_id": "x", "content": "edited"})
    assert layout_calls == []


def test_an_unrelated_op_stays_fast_beside_a_big_bound_table() -> None:
    # Was 2.6 s for one add_text with 6 connectors bound to a 200 x 50 table.
    doc = _big_table_doc()
    best = float("inf")
    for i in range(5):
        start = time.perf_counter()
        doc.apply_dict(
            {"op": "add_text", "text_id": f"x{i}", "content": "hi", "width": 100, "height": 30}
        )
        best = min(best, time.perf_counter() - start)
    assert best < 0.05


def test_erasing_a_bound_table_still_frees_every_end_where_it_was_drawn() -> None:
    doc = _big_table_doc(rows=20, columns=5)
    page_layout = pages_layout(doc.pages())["p0"]
    drawn = {f"k{i}": page_layout[f"k{i}"]["points"][0] for i in range(6)}
    doc.apply_dict({"op": "erase", "ids": ["t"]})
    for cid, point in drawn.items():
        start = doc.page().connectors[cid].start
        assert start.object_id is None
        assert (start.x, start.y) == pytest.approx(tuple(point))


def test_erasing_an_unrelated_object_leaves_bound_ends_bound(layout_calls: list[str]) -> None:
    doc = _big_table_doc(rows=20, columns=5)
    doc.apply_dict({"op": "add_text", "text_id": "x", "content": "hi", "width": 100, "height": 30})
    layout_calls.clear()
    doc.apply_dict({"op": "erase", "ids": ["x"]})
    assert layout_calls == []
    assert all(c.start.object_id == "t" for c in doc.page().connectors.values())


def test_the_board_erases_what_the_host_erases() -> None:
    """structure.js ERASES lists exactly the ops that can take objects off a page."""
    source = (STATIC / "kinds" / "structure.js").read_text(encoding="utf-8")
    block = source.split("export const ERASES = Object.freeze({")[1].split("\n});")[0]
    board = set(re.findall(r"^  (\w+): ", block, flags=re.MULTILINE))
    host = {
        kind
        for kind, cls in REGISTRY.items()
        if cls.footprint.erases or callable(getattr(cls, "erased", None))
    }
    assert board == host


# ---------------------------------------------------------------- A/B: the layout cache


def test_a_snapshot_lays_out_an_unchanged_table_once(layout_calls: list[str]) -> None:
    doc = _big_table_doc(rows=30, columns=10, connectors=0)
    layout_calls.clear()
    first = pages_layout(doc.snapshot().pages.values())
    second = pages_layout(doc.snapshot().pages.values())
    assert layout_calls == ["t"]
    assert first == second


TABLE_EDITS: list[dict[str, Any]] = [
    {
        "op": "set_cell",
        "table_id": "t",
        "row_id": "r2",
        "col_id": "c2",
        "content": "a much longer text " * 6,
    },
    {
        "op": "insert_row",
        "table_id": "t",
        "row_id": "new",
        "before": "r1",
        "cells": {"c1": "x\ny\nz"},
    },
    {"op": "delete_row", "table_id": "t", "row_id": "r3"},
    {
        "op": "insert_column",
        "table_id": "t",
        "col_id": "nc",
        "width": 40,
        "cells": {"r1": "wrapped words here"},
    },
    {"op": "delete_column", "table_id": "t", "col_id": "c3"},
    {"op": "set_column", "table_id": "t", "col_id": "c1", "width": 30},
    {
        "op": "set_table_style",
        "table_id": "t",
        "font_size": 22,
        "cell_padding": 9,
        "header_rows": 2,
    },
    {"op": "set_table_style", "table_id": "t", "text_color": "#aa0000", "header_rows": 0},
    {"op": "set_cell", "table_id": "t", "row_id": "r2", "col_id": "c2", "content": "short"},
    {"op": "set_column", "table_id": "t", "col_id": "nc", "width": 400},
    {"op": "move", "ids": ["t"], "dx": 15, "dy": -4},
]


@pytest.mark.parametrize("batched", [False, True])
def test_the_cached_layout_follows_every_table_op(batched: bool) -> None:
    doc = Document()
    doc.apply_dict(
        {
            "op": "add_table",
            "table_id": "t",
            "rows": [[f"{r}{c}" for c in range(4)] for r in range(5)],
            "columns": 4,
        }
    )
    for op in TABLE_EDITS:
        pages_layout(doc.snapshot().pages.values())  # fill the shared slot
        if batched:
            doc.apply_batch([op], base_revision=doc.revision)
        else:
            doc.apply_dict(op)
        table = doc.page().tables["t"]
        fresh = layout_table(table)
        cached = cached_layout(table)
        assert (cached.col_x, cached.row_y) == (fresh.col_x, fresh.row_y), op["op"]
        assert cached.cells == fresh.cells, op["op"]
        snap = pages_layout(doc.snapshot().pages.values())["p0"]["t"]
        assert snap["row_y"] == list(fresh.row_y), op["op"]
        assert snap["bbox"]["x"] == table.x, op["op"]


def test_a_copy_shares_the_layout_until_one_side_changes() -> None:
    doc = _big_table_doc(rows=4, columns=3, connectors=0)
    live = doc.page().tables["t"]
    copy = live.copy()
    assert copy.layout_slot is live.layout_slot
    before = cached_layout(live)
    assert cached_layout(copy) is before
    doc.apply_dict(
        {"op": "set_cell", "table_id": "t", "row_id": "r1", "col_id": "c1", "content": "x " * 80}
    )
    assert live.layout_slot is not copy.layout_slot
    assert cached_layout(copy) is before
    assert cached_layout(live).row_y != before.row_y


def test_after_one_cell_changes_only_that_cell_is_laid_out_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    doc = _big_table_doc(rows=100, columns=100, connectors=0)
    pages_layout(doc.snapshot().pages.values())
    measured: list[str] = []
    real = tablelayout.layout_cell

    def counted(table: TableObject, cell: Any, width: float, header: bool) -> Any:
        measured.append(cell.plain())
        return real(table, cell, width, header)

    monkeypatch.setattr(tablelayout, "layout_cell", counted)
    edits = [
        {"op": "set_cell", "table_id": "t", "row_id": "r5", "col_id": "c7", "content": "new"},
        {"op": "set_cell", "table_id": "t", "row_id": "r6", "col_id": "c7", "content": "also"},
    ]
    doc.apply_batch(edits, base_revision=doc.revision)
    pages_layout(doc.snapshot().pages.values())
    assert sorted(measured) == ["also", "new"]


def test_the_layout_entry_is_unchanged_by_the_cache() -> None:
    doc = _big_table_doc(rows=6, columns=4, connectors=0)
    table = doc.page().tables["t"]
    first = table_layout_entry(table)
    table.layout_slot = table_kind.LayoutSlot()
    assert table_layout_entry(table) == first


# ---------------------------------------------------------------- B: at most MAX_CELLS


def test_a_table_holds_at_most_max_cells() -> None:
    assert table_kind.MAX_CELLS == 10_000
    doc = Document()
    with pytest.raises(DocumentError, match="at most 10000 cells"):
        doc.apply_dict({"op": "add_table", "table_id": "big", "rows": 101, "columns": 100})
    with pytest.raises(DocumentError, match="at most 10000 cells"):
        doc.apply_dict({"op": "add_table", "table_id": "big", "rows": 1000, "columns": 200})
    doc.apply_dict({"op": "add_table", "table_id": "sq", "rows": 100, "columns": 100})
    doc.apply_dict({"op": "add_table", "table_id": "tall", "rows": 1000, "columns": 10})
    with pytest.raises(DocumentError, match="100 x 101 would be 10100"):
        doc.apply_dict({"op": "insert_column", "table_id": "sq", "col_id": "more"})
    with pytest.raises(DocumentError, match="101 x 100"):
        doc.apply_dict({"op": "insert_row", "table_id": "sq", "row_id": "more"})
    with pytest.raises(BatchError, match="at most 10000 cells"):
        doc.apply_batch(
            [{"op": "insert_row", "table_id": "sq", "row_id": ""}],
            author=AGENT,
            allow_foreign=["sq"],
        )
    assert len(doc.page().tables["sq"].rows) == 100


def test_a_saved_table_past_the_bound_still_loads() -> None:
    doc = Document()
    doc.apply_dict({"op": "add_table", "table_id": "t", "rows": 100, "columns": 100})
    saved = json.loads(doc.to_json())
    table = saved["pages"]["p0"]["tables"]["t"]
    table["rows"].append({"id": "extra", "cells": {}})
    loaded = Document.from_json(json.dumps(saved))
    assert len(loaded.page().tables["t"].rows) == 101


def test_the_board_module_states_the_same_cell_bound() -> None:
    board = (STATIC / "kinds" / "table.js").read_text(encoding="utf-8")
    assert f"export const MAX_CELLS = {table_kind.MAX_CELLS};" in board


# ---------------------------------------------------------------- C: assigned part ids


def test_an_assigned_row_id_is_free_after_a_reload() -> None:
    doc = Document()
    doc.apply_batch([{"op": "add_table", "table_id": "t", "rows": 1, "columns": 1}], author=AGENT)
    first = doc.apply_batch([{"op": "insert_row", "table_id": "t", "row_id": ""}], author=AGENT)
    reloaded = Document.from_json(doc.to_json())
    for _ in range(3):
        result = reloaded.apply_batch(
            [{"op": "insert_row", "table_id": "t", "row_id": ""}], author=AGENT
        )
        assert result.ids[0] != first.ids[0]
    ids = [row.id for row in reloaded.page().tables["t"].rows]
    assert len(ids) == len(set(ids)) == 5


def test_an_assigned_id_skips_a_row_named_like_it() -> None:
    doc = Document()
    doc.apply_dict({"op": "add_table", "table_id": "t", "rows": 1, "columns": 1})
    doc.apply_dict({"op": "insert_row", "table_id": "t", "row_id": "h-1"})
    doc.apply_dict({"op": "insert_column", "table_id": "t", "col_id": "h-2"})
    result = doc.apply_batch([{"op": "insert_row", "table_id": "t", "row_id": ""}])
    assert result.ids == {0: "h-3"}


def test_an_assigned_id_skips_ids_the_batch_names() -> None:
    doc = Document()
    result = doc.apply_batch(
        [
            {
                "op": "add_table",
                "table_id": "t",
                "rows": [{"id": "h-1"}],
                "columns": [{"id": "h-2"}],
            },
            {"op": "insert_row", "table_id": "$0", "row_id": ""},
            {"op": "insert_column", "table_id": "$0", "col_id": "h-3"},
            {"op": "insert_column", "table_id": "$0", "col_id": ""},
        ]
    )
    assert result.ids[1] not in {"h-1", "h-2", "h-3"}
    assert result.ids[3] not in {"h-1", "h-2", "h-3", result.ids[1]}


def test_a_long_actor_tag_still_gives_a_valid_part_id() -> None:
    long_a = "agent:" + "x" * 80 + "#1"
    long_b = "agent:" + "x" * 80 + "#2"
    assert part_tag(long_a) != part_tag(long_b)
    doc = Document()
    doc.apply_batch([{"op": "add_table", "table_id": "t", "rows": 1, "columns": 1}], author=long_a)
    for author in (long_a, long_b):
        result = doc.apply_batch(
            [{"op": "insert_row", "table_id": "t", "row_id": ""}],
            author=author,
            allow_foreign=["t"],
        )
        assert PART_ID_RE.fullmatch(result.ids[0]) is not None
        assert len(result.ids[0]) <= 64


# ---------------------------------------------------------------- D: no "/" in an object id


@pytest.mark.parametrize(
    "op",
    [
        {"op": "add_text", "text_id": "notes/1", "content": "x", "width": 10, "height": 10},
        {
            "op": "add_shape",
            "shape_id": "a/b",
            "shape": "rect",
            "x": 0,
            "y": 0,
            "width": 9,
            "height": 9,
        },
        {"op": "group", "group_id": "g/1", "ids": ["a"]},
        {"op": "move", "ids": ["a/b"], "dx": 1, "dy": 1},
    ],
)
def test_an_op_refuses_a_slash_in_an_object_or_group_id(op: dict[str, Any]) -> None:
    doc = Document()
    with pytest.raises(DocumentError, match="must not contain '/'"):
        doc.apply_dict(op)


def _old_file_with_slash_ids() -> str:
    """A saved file from before the rule: a text, a framed text, a connector and a group."""
    doc = Document()
    doc.apply_batch(
        [
            {"op": "add_text", "text_id": "notes", "content": "n", "width": 100, "height": 30},
            {
                "op": "add_text",
                "text_id": "notes2",
                "content": "notes2",
                "width": 100,
                "height": 30,
            },
            {"op": "add_text", "text_id": "notes-2", "content": "taken", "width": 50, "height": 30},
            {
                "op": "add_frame",
                "frame_id": "f",
                "x": 0,
                "y": 0,
                "width": 500,
                "height": 500,
                "children": ["notes2"],
            },
            {
                "op": "add_connector",
                "connector_id": "k",
                "start": {"object_id": "notes2"},
                "end": {"x": 900, "y": 900},
            },
            {"op": "group", "group_id": "g", "ids": ["notes", "notes2"]},
        ]
    )
    saved = doc.to_json()
    return saved.replace('"notes2"', '"notes/2"').replace('"g"', '"g/1"')


def test_an_old_file_with_slash_ids_loads_renamed_with_its_references() -> None:
    doc = Document.from_json(_old_file_with_slash_ids())
    page = doc.page()
    renamed = "notes-2-2"  # "notes-2" was taken
    assert renamed in page.texts and "notes/2" not in page.texts
    assert page.texts[renamed].content == "notes/2"  # text is never rewritten
    assert page.z_order.count(renamed) == 1
    assert page.connectors["k"].start.object_id == renamed
    assert page.frames["f"].children == [renamed]
    assert {o.group_id for o in page.objects()} == {"g-1", None}
    # ...and it can be edited, moved and erased again.
    doc.apply_dict({"op": "move", "ids": [renamed], "dx": 1, "dy": 1})
    doc.apply_dict({"op": "erase", "ids": [renamed]})
    assert page.connectors["k"].start.object_id is None


def test_an_edit_of_a_renamed_object_read_before_a_person_edit_is_stale() -> None:
    """A lost update when ``notes/1`` was read as a part of ``notes`` (review s1)."""
    saved = _old_file_with_slash_ids()
    doc = Document.from_json(saved)
    base = doc.revision
    doc.apply_dict({"op": "set_text_content", "text_id": "notes-2-2", "content": "person edit"})
    with pytest.raises(StaleError):
        doc.apply_batch(
            [
                {"op": "add_text", "text_id": "notes-3", "content": "x", "width": 10, "height": 10},
                {"op": "set_text_content", "text_id": "notes-2-2", "content": "agent"},
            ],
            base_revision=base,
            author=AGENT,
            allow_foreign=["notes-2-2"],
        )
    assert doc.page().texts["notes-2-2"].content == "person edit"


def test_moving_an_object_does_not_stale_a_renamed_one_beneath_its_name() -> None:
    """A false STALE when ``a/b`` was read as a part of ``a`` (review s1)."""
    doc = Document()
    doc.apply_dict({"op": "add_text", "text_id": "a", "content": "x", "width": 10, "height": 10})
    doc.apply_dict({"op": "add_text", "text_id": "ab", "content": "y", "width": 10, "height": 10})
    doc = Document.from_json(doc.to_json().replace('"ab"', '"a/b"'))
    assert set(doc.page().texts) == {"a", "a-b"}
    base = doc.revision
    doc.apply_dict({"op": "move", "ids": ["a"], "dx": 5, "dy": 5})
    doc.apply_batch(
        [{"op": "set_text_content", "text_id": "a-b", "content": "z"}],
        base_revision=base,
    )
    assert doc.page().texts["a-b"].content == "z"


def test_a_file_with_no_slash_ids_loads_unchanged() -> None:
    fixture = Path(__file__).parent / "fixtures" / "pre_phase1_board.json"
    raw = fixture.read_text(encoding="utf-8")
    doc = Document.from_json(raw)
    again = Document.from_json(doc.to_json())
    assert again.to_json() == doc.to_json()


# ---------------------------------------------------------------- E: insert_column and blank cells


def test_insert_column_stores_no_blank_cell() -> None:
    doc = Document()
    doc.apply_dict({"op": "add_table", "table_id": "t", "rows": 2, "columns": 1})
    doc.apply_dict(
        {
            "op": "insert_column",
            "table_id": "t",
            "col_id": "c9",
            "cells": {"r1": "", "r2": {"content": "", "fill": None}},
        }
    )
    table = doc.page().tables["t"]
    assert [dict(row.cells) for row in table.rows] == [{}, {}]
    loaded = Document.from_json(doc.to_json()).page().tables["t"]
    assert loaded == table
