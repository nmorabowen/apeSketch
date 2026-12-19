"""Tables (spec item 13): the kind, its layout, its ops, and several writers on one table.

The layout rule is written twice (``tablelayout.py`` and ``static/kinds/table.js``);
``tests/fixtures/table_cases.json`` holds the two together: the Python side must
produce it exactly, and the board's module, run under node, must reproduce it.
Regenerate it after a deliberate change with ``APESKETCH_WRITE_TABLE_FIXTURE=1``.
"""

from __future__ import annotations

import copy
import io
import json
import os
import re
import shutil
import subprocess
import threading
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from apeSketch import mathrender, textlayout
from apeSketch.agent.bodies import object_summary
from apeSketch.assets import AssetStore
from apeSketch.document import Document
from apeSketch.errors import BatchError, DocumentError, RenderUnavailableError, StaleError
from apeSketch.export import page_to_pdf, page_to_png, page_to_svg
from apeSketch.geometry import bbox, drawn_bbox
from apeSketch.history import History, make_revision
from apeSketch.kinds import kind_spec
from apeSketch.kinds import table as table_kind
from apeSketch.kinds.table import TableObject, parse_cell, parse_grid
from apeSketch.ops import op_from_dict, op_to_dict
from apeSketch.ops._base import (
    REGISTRY,
    Footprint,
    OpIds,
    edited_ids,
    op_ids,
    part_ancestors,
    part_id,
)
from apeSketch.schema import (
    BATCH_SCHEMA,
    DOCUMENT_SCHEMA,
    LAYOUT_SCHEMA,
    OPS_SCHEMA,
    all_schemas,
    load_schema,
)
from apeSketch.tablelayout import draw_cells, layout_table, table_layout_entry
from apeSketch.textlayout import page_layout
from livehost import LiveHost

STATIC = Path(textlayout.__file__).parent / "host" / "static"
FIXTURES = Path(__file__).parent / "fixtures"
FIXTURE = FIXTURES / "table_cases.json"
SVG = "{http://www.w3.org/2000/svg}"
A = "agent:a#1"
B = "agent:b#2"
TABLE_OPS = (
    "add_table",
    "set_cell",
    "insert_row",
    "delete_row",
    "insert_column",
    "delete_column",
    "set_column",
    "set_table_style",
)


def _p(*runs: Any, kind: str = "p", indent: int = 0) -> dict[str, Any]:
    return {
        "kind": kind,
        "indent": indent,
        "runs": [{"text": run} if isinstance(run, str) else run for run in runs],
    }


def _math(source: str) -> dict[str, Any]:
    return {"text": source, "math": True}


def _table(table_id: str = "tb", **fields: Any) -> dict[str, Any]:
    """An ``add_table`` op: columns ``c1`` (100) and ``c2`` (80, right), 3 rows, 1 header."""
    op: dict[str, Any] = {
        "op": "add_table",
        "table_id": table_id,
        "x": 10,
        "y": 20,
        "columns": [{"id": "c1", "width": 100}, {"id": "c2", "width": 80, "align": "right"}],
        "rows": [
            {"id": "r1", "cells": {"c1": "Item", "c2": "Qty"}},
            {"id": "r2", "cells": {"c1": "Bolt", "c2": "4"}},
            {"id": "r3", "cells": {"c1": "Nut", "c2": "8"}},
        ],
        "header_rows": 1,
    }
    op.update(fields)
    return op


def _doc(*ops: dict[str, Any], author: str = A) -> Document:
    doc = Document()
    doc.apply_batch([_table(), *ops], author=author)
    return doc


def _tb(doc: Document, table_id: str = "tb") -> TableObject:
    return doc.page().tables[table_id]


def _grid(doc: Document, table_id: str = "tb") -> list[list[str]]:
    table = _tb(doc, table_id)
    return [[table.cell(row.id, col.id).plain() for col in table.columns] for row in table.rows]


def _cell(row_id: str, col_id: str, content: str, **fields: Any) -> dict[str, Any]:
    return {"op": "set_cell", "table_id": "tb", "row_id": row_id, "col_id": col_id,
            "content": content, **fields}


def _state(doc: Document) -> str:
    return json.dumps(doc.to_dict(), sort_keys=True)


def _validator(name: str) -> Any:
    referencing = pytest.importorskip("referencing")
    jsonschema = pytest.importorskip("jsonschema")
    registry: Any = referencing.Registry().with_resources(
        (uri, referencing.Resource.from_contents(schema)) for uri, schema in all_schemas().items()
    )
    return jsonschema.Draft202012Validator(load_schema(name), registry=registry)


# ---------------------------------------------------------------- the shared layout fixture

# Renders the fixture's math cases are laid out with, on both sides (no Typst needed).
FIXTURE_MATH: dict[str, dict[str, Any]] = {
    mathrender.math_key("x^2", 16.0, "#111111"): {
        "asset_id": "m-small", "width": 21.5, "height": 14.0, "baseline": 12.25,
    },
    mathrender.math_key("sum_(i=1)^n i", 16.0, "#111111"): {
        "asset_id": "m-tall", "width": 58.25, "height": 46.0, "baseline": 27.5,
    },
    mathrender.math_key("M_u", 22.0, "#1a4f8a"): {
        "asset_id": "m-colour", "width": 30.0, "height": 24.0, "baseline": 18.0,
    },
}

LONG = "A long description that wraps over several lines in a narrow column"

FIXTURE_TABLES: list[tuple[str, dict[str, Any]]] = [
    ("plain header and body", {
        "x": 10, "y": 20,
        "columns": [{"id": "c1", "width": 100}, {"id": "c2", "width": 80, "align": "right"}],
        "rows": [["Item", "Qty"], [LONG, "4"], ["Nut", "8"]],
        "header_rows": 1,
    }),
    ("alignments", {
        "x": -40, "y": 300.5,
        "columns": [{"id": "l", "width": 120, "align": "left"},
                    {"id": "m", "width": 120, "align": "center"},
                    {"id": "r", "width": 120, "align": "right"}],
        "rows": [[LONG, LONG, LONG], ["a b  ", "  mid", "end   "]],
        "header_rows": 0,
    }),
    ("the tallest cell sets the row", {
        "x": 0, "y": 0,
        "columns": [{"id": "c1", "width": 140}, {"id": "c2", "width": 60},
                    {"id": "c3", "width": 90}],
        "rows": [
            {"id": "r1", "cells": {"c1": "one line", "c2": LONG, "c3": {"blocks": [
                _p({"text": "big", "font_size": 30}, " and ", {"text": "bold", "bold": True}),
                _p({"text": "slanted words here", "italic": True, "color": "#c64a1a"}),
            ]}}},
            {"id": "r2", "cells": {"c2": "x"}},
        ],
        "header_rows": 0,
    }),
    ("lists in a cell", {
        "x": 5, "y": 5,
        "columns": [{"id": "c1", "width": 150, "align": "left"},
                    {"id": "c2", "width": 150, "align": "center"}],
        "rows": [[
            {"blocks": [_p("first point that is long enough to wrap", kind="ul"),
                        _p("nested", kind="ul", indent=1), _p("plain after")]},
            {"blocks": [_p("one", kind="ol"), _p("two wraps onto another line", kind="ol"),
                        _p("deeper", kind="ol", indent=1), _p("three", kind="ol")]},
        ]],
        "header_rows": 1,
    }),
    ("inline math", {
        "x": 30, "y": 40,
        "columns": [{"id": "c1", "width": 130}, {"id": "c2", "width": 110, "align": "center"}],
        "rows": [
            [{"blocks": [_p("area ", _math("x^2"), " of the square")]},
             {"blocks": [_p(_math("sum_(i=1)^n i"), " tall")]}],
            [{"blocks": [_p("not rendered: ", _math("a + b"))]},
             {"blocks": [_p({"text": "M_u", "math": True, "font_size": 22, "color": "#1a4f8a"})]}],
        ],
        "header_rows": 1,
    }),
    ("padding and font size", {
        "x": 0, "y": 0,
        "columns": [{"id": "c1", "width": 90}, {"id": "c2", "width": 160}],
        "rows": [["no padding here", LONG], ["", "z"]],
        "header_rows": 0, "cell_padding": 0, "font_size": 22.5, "border_width": 3,
    }),
    ("wide padding, narrow column", {
        "x": 0, "y": 0,
        "columns": [{"id": "c1", "width": 16}, {"id": "c2", "width": 70, "align": "right"}],
        "rows": [["unbreakable", "two words"], ["i", "supercalifragilistic"]],
        "header_rows": 2, "cell_padding": 12, "font_size": 12,
    }),
    ("one cell", {
        "x": 1, "y": 2, "columns": [{"id": "only", "width": 200, "align": "center"}],
        "rows": [{"id": "row", "cells": {}}], "header_rows": 1,
    }),
]


def _fixture_table(raw: dict[str, Any]) -> TableObject:
    return TableObject.from_dict({"id": "tb", "kind": "table", "table_id": "tb", **raw})


def _fake_math(source: str, font_size: float, color: str) -> tuple[float, float, float] | None:
    info = FIXTURE_MATH.get(mathrender.math_key(source, font_size, color))
    return None if info is None else (info["width"], info["height"], info["baseline"])


@pytest.fixture
def fixture_math(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Inline math laid out from ``FIXTURE_MATH``, as the node check lays it out."""
    monkeypatch.setattr(textlayout, "_math_metrics", _fake_math)
    yield


def _widths(table: TableObject) -> dict[str, float]:
    """Every text part the board measures for ``table``: ``italic|bold|size|text`` -> width."""
    out: dict[str, float] = {}

    def add(text: str, size: float, bold: bool, italic: bool) -> None:
        key = f"{int(italic)}|{int(bold)}|{mathrender.js_number(size)}|{text}"
        out[key] = textlayout.measure_text(text, font_size=size, bold=bold, italic=italic)

    for index, row in enumerate(table.rows):
        header = table.is_header(index)
        for cell in row.cells.values():
            for block in cell.blocks:
                for run in block.runs:
                    size = run.font_size if run.font_size is not None else table.font_size
                    if run.math:
                        add(run.text, size, False, False)
                        continue
                    bold = run.bold if run.bold is not None else header
                    italic = bool(run.italic)
                    for part in re.split(r"(\s+)", run.text):
                        if part:
                            add(part, size, bold, italic)
    return out


def _expected(table: TableObject) -> dict[str, Any]:
    laid = layout_table(table)
    cells: dict[str, Any] = {}
    for cell in draw_cells(table, laid):
        cells[f"{cell.row_id}/{cell.col_id}"] = [
            {
                "top": line.top,
                "height": line.height,
                "rise": line.rise,
                "marker": None if line.marker is None else {
                    "text": line.marker.text, "x": line.marker.x, "size": line.marker.font_size,
                },
                "runs": [{"text": run.text, "x": run.x, "math": run.math}
                         for run in line.runs if run.text != ""],
            }
            for line in cell.lines
        ]
    return {"col_x": list(laid.col_x), "row_y": list(laid.row_y), "cells": cells}


def _build_fixture() -> dict[str, Any]:
    widths: dict[str, float] = {}
    cases: list[dict[str, Any]] = []
    for name, raw in FIXTURE_TABLES:
        table = _fixture_table(raw)
        widths.update(_widths(table))
        cases.append({"name": name, "table": table.to_dict(), **_expected(table)})
    return {
        "about": "Table layout cases shared by tablelayout.py and static/kinds/table.js "
                 "(tests/test_tables.py; regenerate with APESKETCH_WRITE_TABLE_FIXTURE=1).",
        "math": FIXTURE_MATH,
        "widths": dict(sorted(widths.items())),
        "cases": cases,
    }


def _same(got: Any, want: Any, where: str = "") -> None:
    """Deep equality, floats compared to 1e-9."""
    if isinstance(want, dict):
        assert isinstance(got, dict) and set(got) == set(want), where  # pyright: ignore
        for key in want:  # pyright: ignore
            _same(got[key], want[key], f"{where}/{key}")
    elif isinstance(want, list):
        assert isinstance(got, list) and len(got) == len(want), where  # pyright: ignore
        for i, item in enumerate(want):  # pyright: ignore
            _same(got[i], item, f"{where}[{i}]")
    elif isinstance(want, float) or isinstance(got, float):
        assert got == pytest.approx(want, rel=1e-9, abs=1e-9), where
    else:
        assert got == want, where


def test_python_lays_out_the_shared_fixture(fixture_math: None) -> None:
    built = json.loads(json.dumps(_build_fixture()))
    if os.environ.get("APESKETCH_WRITE_TABLE_FIXTURE"):
        FIXTURE.write_text(
            json.dumps(built, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
        )
    stored = json.loads(FIXTURE.read_text(encoding="utf-8"))
    _same(built, stored)
    assert len(stored["cases"]) == len(FIXTURE_TABLES) >= 8
    # The cases are not trivial: wraps, a row set by another cell, math that lifts a line.
    by_name = {case["name"]: case for case in stored["cases"]}
    assert len(by_name["plain header and body"]["cells"]["r2/c1"]) > 3
    assert any(line["rise"] > 0 for line in by_name["inline math"]["cells"]["r1/c2"])
    assert by_name["lists in a cell"]["cells"]["r1/c2"][0]["marker"]["text"] == "1."


def test_the_board_lays_out_tables_like_the_host() -> None:
    """``static/kinds/table.js`` over the same fixture, in node (skipped without it)."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    run = subprocess.run(
        [node, str(FIXTURES / "table_check.mjs"), str(STATIC), str(FIXTURE)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout)
    assert result["mismatches"] == []
    assert result["checked"] > 400


def test_the_board_module_states_the_same_defaults() -> None:
    board = (STATIC / "kinds" / "table.js").read_text(encoding="utf-8")
    for name, value in (
        ("DEFAULT_COLUMN_WIDTH", table_kind.DEFAULT_COLUMN_WIDTH),
        ("MIN_COLUMN_WIDTH", table_kind.MIN_COLUMN_WIDTH),
        ("MAX_ROWS", table_kind.MAX_ROWS),
        ("MAX_COLUMNS", table_kind.MAX_COLUMNS),
    ):
        assert f"export const {name} = {mathrender.js_number(value)};" in board, name
    for line in (
        f'border_color: "{table_kind.DEFAULT_BORDER_COLOR}",',
        f"border_width: {mathrender.js_number(table_kind.DEFAULT_BORDER_WIDTH)},",
        f"cell_padding: {mathrender.js_number(table_kind.DEFAULT_CELL_PADDING)},",
        f"font_size: {mathrender.js_number(table_kind.DEFAULT_FONT_SIZE)},",
        f'text_color: "{table_kind.DEFAULT_TEXT_COLOR}",',
        f'header_fill: "{table_kind.DEFAULT_HEADER_FILL}",',
    ):
        assert line in board, line
    listed = board.split("export const STYLE_FIELDS = Object.freeze([")[1].split("]")[0]
    assert list(table_kind.STYLE_FIELDS) == re.findall(r'"(\w+)"', listed)
    assert "/^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$/" in board
    assert table_kind.PART_ID_RE.pattern == r"[A-Za-z0-9][A-Za-z0-9_.:\-]{0,63}"


# ---------------------------------------------------------------- layout


def test_a_row_is_as_tall_as_its_tallest_cell() -> None:
    doc = _doc(_cell("r2", "c1", LONG))
    table = _tb(doc)
    laid = layout_table(table)
    heights = laid.row_heights
    # One line of 16 px text: 8 + 20 + 2, plus 4 px padding above and below.
    assert heights[0] == heights[2] == pytest.approx(38.0)
    tall = laid.cells[("r2", "c1")]
    short = laid.cells[("r2", "c2")]
    assert len(tall.lines) > 3 and len(short.lines) == 1
    assert heights[1] == pytest.approx(tall.text_height + 2 * table.cell_padding)
    assert heights[1] == pytest.approx(8 + 20 * len(tall.lines) + 2 + 8)
    assert laid.col_x == (0.0, 100.0, 180.0)
    assert laid.row_y[-1] == pytest.approx(sum(heights))
    # The box follows: the column widths by the row heights, at the table's corner.
    box = bbox(table)
    assert box is not None
    assert (box.min_x, box.min_y) == (10, 20)
    assert (box.width, box.height) == (pytest.approx(180), pytest.approx(sum(heights)))
    grown = drawn_bbox(table)
    assert grown is not None
    assert grown.min_x == pytest.approx(9.5) and grown.max_y == pytest.approx(box.max_y + 0.5)
    # Emptying the tall cell lets the row shrink back: no height is stored.
    doc.apply_dict(_cell("r2", "c1", "Bolt"))
    assert layout_table(_tb(doc)).row_heights[1] == pytest.approx(38.0)


def test_the_cell_text_wraps_in_the_column_width_less_the_padding() -> None:
    doc = _doc(_cell("r2", "c1", LONG))
    table = _tb(doc)
    cell = layout_table(table).cells[("r2", "c1")]
    # As a text box 100 - 2 x 4 wide: the same wrap as textlayout gives that box.
    alone = textlayout.layout_blocks(parse_cell(LONG).blocks, width=92, font_size=16)
    assert [line.text for line in cell.lines] == [line.text for line in alone.lines]
    assert cell.blocks[0].max_width == 84
    doc.apply_dict({"op": "set_table_style", "table_id": "tb", "cell_padding": 20})
    padded = layout_table(_tb(doc))
    assert padded.cells[("r2", "c1")].blocks[0].max_width == 52
    assert len(padded.cells[("r2", "c1")].lines) > len(cell.lines)
    assert padded.row_heights[0] == pytest.approx(30 + 40)


def test_header_rows_are_bold_and_filled_and_columns_align() -> None:
    doc = _doc()
    table = _tb(doc)
    cells = {(cell.row_id, cell.col_id): cell for cell in draw_cells(table)}
    assert cells[("r1", "c1")].header and cells[("r1", "c1")].fill == "#e3ebe7"
    assert not cells[("r2", "c1")].header and cells[("r2", "c1")].fill is None
    assert all(run.bold for run in cells[("r1", "c1")].lines[0].runs)
    assert not any(run.bold for run in cells[("r2", "c1")].lines[0].runs)
    # Left column: padding + the text box's own 4 px. Right column: flush to the other side.
    left = cells[("r2", "c1")].lines[0].runs[0]
    assert left.x == pytest.approx(10 + 4 + 4)
    right = cells[("r2", "c2")].lines[0].runs[-1]
    assert right.x + right.width == pytest.approx(10 + 180 - 4 - 4)
    assert cells[("r2", "c1")].lines[0].top == pytest.approx(20 + 38 + 4 + 4)
    # A cell's own fill wins over the header's; a run's own weight over the header's bold.
    doc.apply_batch([
        {"op": "set_cell", "table_id": "tb", "row_id": "r1", "col_id": "c1", "fill": "#ffd966",
         "blocks": [_p({"text": "Item", "bold": False})]},
        {"op": "set_column", "table_id": "tb", "col_id": "c1", "align": "center"},
    ], author=A)
    head = draw_cells(_tb(doc))[0]
    assert head.fill == "#ffd966" and not head.lines[0].runs[0].bold
    run = head.lines[0].runs[0]
    assert run.x + run.width / 2 == pytest.approx(10 + 50)


def test_the_layout_entry_matches_its_schema_and_feeds_the_summary() -> None:
    doc = _doc(_cell("r2", "c1", LONG), {"op": "add_text", "text_id": "t", "content": "x",
                                         "width": 100, "height": 40})
    layout = page_layout(doc.page())
    entry = layout["tb"]
    assert entry == table_layout_entry(_tb(doc))
    row_y: Any = entry["row_y"]
    row_heights: Any = entry["row_heights"]
    assert entry["bbox"] == {"x": 10, "y": 20, "width": 180.0, "height": row_y[-1]}
    assert entry["overflow"] is False and len(row_heights) == 3
    assert list(_validator(LAYOUT_SCHEMA).iter_errors({"p0": layout})) == []
    # A word wider than its column overflows (the board clips it at the cell's edge).
    doc.apply_dict(_cell("r3", "c2", "W" * 30))
    assert table_layout_entry(_tb(doc))["overflow"] is True

    summary = object_summary(_tb(doc), page_layout(doc.page()))
    assert summary["kind"] == "table" and summary["bbox"]["width"] == 180.0
    assert [c["id"] for c in summary["columns"]] == ["c1", "c2"]
    assert summary["rows"][1] == {
        "id": "r2", "cells": {"c1": LONG, "c2": "4"}, "height": row_heights[1],
    }
    assert summary["header_rows"] == 1 and summary["font_size"] == 16.0
    spec = kind_spec("table")
    assert spec.search_text is not None
    assert (spec.search_text(_tb(doc)) or "").splitlines()[0] == "Item\tQty"


# ---------------------------------------------------------------- the object


def test_a_table_saves_and_loads_and_validates(tmp_path: Path) -> None:
    doc = _doc(
        _cell("r2", "c1", "", fill="#fff4d6"),
        {"op": "set_cell", "table_id": "tb", "row_id": "r3", "col_id": "c2",
         "blocks": [_p("n = ", {"text": "8", "bold": True, "color": "#c64a1a"})]},
        _cell("r3", "c1", ""),
    )
    table = _tb(doc)
    saved: Any = table.to_dict()
    # A blank cell is not stored; one with only a fill is.
    assert "c1" not in saved["rows"][2]["cells"] and "c1" not in table.rows[2].cells
    assert saved["rows"][1]["cells"]["c1"]["fill"] == "#fff4d6"
    assert TableObject.from_dict(json.loads(json.dumps(saved))) == table
    path = tmp_path / "t.apesketch.json"
    doc.save(path)
    again = Document.load(path)
    assert again.page().tables["tb"] == table
    validator = _validator(DOCUMENT_SCHEMA)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert [e.message for e in validator.iter_errors(data)] == []
    broken = copy.deepcopy(data)
    broken["pages"]["p0"]["tables"]["tb"]["columns"][0]["align"] = "justify"
    assert list(validator.iter_errors(broken))
    copied = table.copy()
    copied.rows[0].cells["c1"].blocks[0].runs[0].text = "changed"
    copied.columns[0].width = 5
    assert table.cell("r1", "c1").plain() == "Item" and table.columns[0].width == 100


@pytest.mark.parametrize(
    ("columns", "rows", "message"),
    [
        ([], [["a"]], "columns must be"),
        (0, 1, "columns must be"),
        (2, [], "rows must be"),
        (2, [["a", "b", "c"]], "3 cells for 2 columns"),
        ([{"id": "c1"}, {"id": "c1"}], 1, "used twice"),
        ([{"id": "x"}], [{"id": "x"}], "used twice"),
        ([{"id": "a/b"}], 1, "column id must be"),
        ([{"id": "c1", "width": 5}], 1, "at least 16"),
        ([{"id": "c1", "align": "justify"}], 1, "align must be"),
        ([{"id": "c1", "colour": "red"}], 1, "unknown column field"),
        (1, [{"id": "r1", "cells": {"nope": "x"}}], "unknown column 'nope'"),
        (1, [{"id": "r1", "height": 30}], "unknown row field"),
        (1, [[{"text": "x"}]], "unknown cell field"),
        (1, [[{"content": "x", "fill": "url(x)"}]], "cell fill"),
        (1, [[7]], "a cell must be"),
        (201, 1, "columns must be"),
        (1, 1001, "rows must be"),
    ],
)
def test_a_bad_grid_is_refused(columns: Any, rows: Any, message: str) -> None:
    with pytest.raises(ValueError, match=re.escape(message)):
        parse_grid(columns, rows)
    with pytest.raises(DocumentError, match=re.escape(message)):
        op_from_dict({"op": "add_table", "table_id": "t", "columns": columns, "rows": rows})


def test_missing_ids_are_numbered_and_never_collide() -> None:
    columns, rows = parse_grid(
        [{"id": "c2"}, {}, {"width": 50}, 80],
        [{"id": "r1"}, ["a"], {"cells": ["b", "c"]}, {"id": "c5"}],
    )
    assert [c.id for c in columns] == ["c2", "c1", "c3", "c4"]
    assert [r.id for r in rows] == ["r1", "r2", "r3", "c5"]
    assert rows[1].cells["c2"].plain() == "a" and rows[2].cells["c1"].plain() == "c"
    assert columns[3].width == 80
    # The op the host broadcasts names every one of them, so every replica agrees.
    op = op_from_dict({"op": "add_table", "table_id": "t", "columns": 2, "rows": 2})
    wire = op_to_dict(op)
    assert [c["id"] for c in wire["columns"]] == ["c1", "c2"]
    assert [r["id"] for r in wire["rows"]] == ["r1", "r2"]


# ---------------------------------------------------------------- the ops


@pytest.fixture(scope="module")
def ops_validator() -> Any:
    return _validator(OPS_SCHEMA)


OP_CASES: list[dict[str, Any]] = [
    _table("n-tb"),
    {"op": "add_table", "table_id": "n-tb", "columns": 3, "rows": 2},
    {"op": "add_table", "table_id": "n-tb", "columns": [60, {"width": 90, "align": "center"}],
     "rows": [["a", {"content": "b", "fill": "#eeeeee"}], {"id": "last", "cells": [None, "z"]}],
     "header_rows": 1, "border_color": "#2f5d50", "border_width": 0, "cell_padding": 0,
     "font_size": 12, "text_color": "#222222", "header_fill": None, "layer": "notes"},
    _cell("r2", "c1", "changed"),
    {"op": "set_cell", "table_id": "tb", "row_id": "r2", "col_id": "c2", "fill": "#ffd966"},
    {"op": "set_cell", "table_id": "tb", "row_id": "r2", "col_id": "c2", "fill": None,
     "blocks": [_p("rich ", {"text": "run", "italic": True})]},
    {"op": "insert_row", "table_id": "tb", "row_id": "n-r", "before": "r2", "cells": {"c2": "9"}},
    {"op": "insert_row", "table_id": "tb", "row_id": "n-r"},
    {"op": "delete_row", "table_id": "tb", "row_id": "r2"},
    {"op": "insert_column", "table_id": "tb", "col_id": "n-c", "before": "c1", "width": 64,
     "align": "center", "cells": {"r1": "Note", "r3": {"content": "ok", "fill": "#dff2e1"}}},
    {"op": "insert_column", "table_id": "tb", "col_id": "n-c"},
    {"op": "delete_column", "table_id": "tb", "col_id": "c1"},
    {"op": "set_column", "table_id": "tb", "col_id": "c2", "width": 140},
    {"op": "set_column", "table_id": "tb", "col_id": "c2", "align": "center"},
    {"op": "set_table_style", "table_id": "tb", "border_color": "#1565c0", "border_width": 2.5,
     "cell_padding": 8, "font_size": 20, "text_color": "#333333", "header_fill": "#d6ecff",
     "header_rows": 2},
    {"op": "set_table_style", "table_id": "tb", "header_fill": None},
]


def test_the_cases_cover_every_table_op() -> None:
    assert {case["op"] for case in OP_CASES} == set(TABLE_OPS)
    assert set(TABLE_OPS) <= set(REGISTRY)


@pytest.mark.parametrize("case", OP_CASES, ids=lambda c: c["op"])
def test_a_table_op_round_trips_applies_and_fits_the_schema(
    case: dict[str, Any], ops_validator: Any
) -> None:
    op = op_from_dict(copy.deepcopy(case))
    wire = op_to_dict(op)
    assert wire["op"] == case["op"] and op_from_dict(copy.deepcopy(wire)) == op
    assert op_to_dict(op_from_dict(json.loads(json.dumps(wire)))) == wire
    assert [e.message for e in ops_validator.iter_errors(case)] == []
    assert [e.message for e in ops_validator.iter_errors(wire)] == []
    doc = _doc()
    before = doc.revision
    doc.apply_dict(copy.deepcopy(case))
    assert doc.revision == before + 1
    # A replica fed the broadcast form ends up identical.
    replica = _doc()
    replica.apply_dict(wire)
    assert replica.page().to_dict() == doc.page().to_dict()
    # A locked table refuses every op on it (the lock is on the whole table).
    if case["op"] != "add_table":
        locked = _doc({"op": "set_lock", "ids": ["tb"], "locked": True})
        state = _state(locked)
        with pytest.raises(DocumentError, match="table 'tb' is locked"):
            locked.apply_dict(copy.deepcopy(case))
        with pytest.raises(BatchError, match="table 'tb' is locked"):
            locked.apply_batch([copy.deepcopy(case)], author=A)
        assert _state(locked) == state


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        (_table("a/b"), "must not contain '/'"),
        (_table("tb"), "already"),
        (_table("x", header_rows=-1), "header_rows"),
        (_table("x", border_width=-1), "border_width"),
        (_table("x", font_size=0), "font_size"),
        (_table("x", border_color="red; x"), "border_color"),
        (_cell("r9", "c1", "x"), "no row 'r9'"),
        (_cell("r1", "c9", "x"), "no column 'c9'"),
        ({"op": "set_cell", "table_id": "tb", "row_id": "r1", "col_id": "c1"}, "needs content"),
        ({"op": "set_cell", "table_id": "nope", "row_id": "r1", "col_id": "c1", "content": "x"},
         "unknown table"),
        ({"op": "set_cell", "table_id": "tb", "row_id": "r1", "col_id": "c1", "content": 7},
         "content must be a string"),
        ({"op": "set_cell", "table_id": "tb", "row_id": "r1", "col_id": "c1",
          "fill": "javascript:x"}, "fill"),
        ({"op": "insert_row", "table_id": "tb", "row_id": "r1"}, "already has a row or column"),
        ({"op": "insert_row", "table_id": "tb", "row_id": "c1"}, "already has a row or column"),
        ({"op": "insert_row", "table_id": "tb", "row_id": "a b"}, "row id must be"),
        ({"op": "insert_row", "table_id": "tb", "row_id": "n", "before": "r9"}, "no row 'r9'"),
        ({"op": "insert_row", "table_id": "tb", "row_id": "n", "cells": {"c9": "x"}},
         "no column 'c9'"),
        ({"op": "insert_row", "table_id": "tb", "row_id": "n", "cells": ["x"]},
         "cells must be an object"),
        ({"op": "delete_row", "table_id": "tb", "row_id": "r9"}, "no row 'r9'"),
        ({"op": "insert_column", "table_id": "tb", "col_id": "r2"}, "already has a row or column"),
        ({"op": "insert_column", "table_id": "tb", "col_id": "n", "before": "c9"},
         "no column 'c9'"),
        ({"op": "insert_column", "table_id": "tb", "col_id": "n", "cells": {"r9": "x"}},
         "no row 'r9'"),
        ({"op": "insert_column", "table_id": "tb", "col_id": "n", "width": 3}, "at least 16"),
        ({"op": "delete_column", "table_id": "tb", "col_id": "c9"}, "no column 'c9'"),
        ({"op": "set_column", "table_id": "tb", "col_id": "c1"}, "needs width or align"),
        ({"op": "set_column", "table_id": "tb", "col_id": "c1", "align": "top"}, "align must be"),
        ({"op": "set_column", "table_id": "tb", "col_id": "c9", "width": 50}, "no column 'c9'"),
        ({"op": "set_table_style", "table_id": "tb"}, "at least one style field"),
        ({"op": "set_table_style", "table_id": "tb", "cell_padding": 999}, "cell_padding"),
        ({"op": "set_table_style", "table_id": "tb", "header_rows": 1.5}, "header_rows"),
    ],
)
def test_a_bad_table_op_is_refused_and_changes_nothing(bad: dict[str, Any], message: str) -> None:
    doc = _doc()
    state = _state(doc)
    with pytest.raises(DocumentError, match=re.escape(message)):
        doc.apply_dict(copy.deepcopy(bad))
    assert _state(doc) == state


def test_set_cell_keeps_what_it_does_not_name() -> None:
    doc = _doc(_cell("r2", "c1", "Bolt M20", fill="#fff4d6"))
    doc.apply_dict({"op": "set_cell", "table_id": "tb", "row_id": "r2", "col_id": "c1",
                    "content": "Anchor"})
    cell = _tb(doc).cell("r2", "c1")
    assert (cell.plain(), cell.fill) == ("Anchor", "#fff4d6")
    doc.apply_dict({"op": "set_cell", "table_id": "tb", "row_id": "r2", "col_id": "c1",
                    "fill": None})
    cell = _tb(doc).cell("r2", "c1")
    assert (cell.plain(), cell.fill) == ("Anchor", None)
    # blocks win over content, as in add_text.
    doc.apply_dict({"op": "set_cell", "table_id": "tb", "row_id": "r2", "col_id": "c1",
                    "content": "ignored", "blocks": [_p("first"), _p("second")]})
    assert _tb(doc).cell("r2", "c1").plain() == "first\nsecond"


def test_deleting_a_column_shifts_the_cells_after_it() -> None:
    doc = _doc({"op": "insert_column", "table_id": "tb", "col_id": "c3", "width": 60,
                "cells": {"r1": "Unit", "r2": "pc", "r3": "pc"}})
    before = layout_table(_tb(doc))
    assert before.col_x == (0.0, 100.0, 180.0, 240.0)
    assert _grid(doc)[1] == ["Bolt", "4", "pc"]
    doc.apply_dict({"op": "delete_column", "table_id": "tb", "col_id": "c2"})
    table = _tb(doc)
    assert [c.id for c in table.columns] == ["c1", "c3"]
    assert _grid(doc) == [["Item", "Unit"], ["Bolt", "pc"], ["Nut", "pc"]]
    assert all("c2" not in row.cells for row in table.rows)
    # The third column now starts where the second did; its cells are still its own.
    after = layout_table(table)
    assert after.col_x == (0.0, 100.0, 160.0)
    unit = next(c for c in draw_cells(table) if (c.row_id, c.col_id) == ("r2", "c3"))
    assert unit.x == pytest.approx(10 + 100) and unit.lines[0].runs[0].text == "pc"
    assert table.cell("r2", "c3").plain() == "pc"
    # The last column cannot go (erase the table instead).
    doc.apply_dict({"op": "delete_column", "table_id": "tb", "col_id": "c3"})
    with pytest.raises(DocumentError, match="at least one column"):
        doc.apply_dict({"op": "delete_column", "table_id": "tb", "col_id": "c1"})


def test_rows_insert_where_before_says_and_the_header_follows() -> None:
    doc = _doc()
    doc.apply_dict({"op": "insert_row", "table_id": "tb", "row_id": "mid", "before": "r3",
                    "cells": {"c1": "Washer"}})
    doc.apply_dict({"op": "insert_row", "table_id": "tb", "row_id": "end"})
    assert [r.id for r in _tb(doc).rows] == ["r1", "r2", "mid", "r3", "end"]
    assert _tb(doc).header_rows == 1 and _grid(doc)[2] == ["Washer", ""]
    # A row put in front of a header row joins the header; deleting one leaves it.
    doc.apply_dict({"op": "insert_row", "table_id": "tb", "row_id": "top", "before": "r1"})
    assert _tb(doc).header_rows == 2 and _tb(doc).rows[0].id == "top"
    doc.apply_dict({"op": "delete_row", "table_id": "tb", "row_id": "r1"})
    assert _tb(doc).header_rows == 1
    doc.apply_dict({"op": "delete_row", "table_id": "tb", "row_id": "end"})
    assert _tb(doc).header_rows == 1
    for row_id in ("top", "r2", "mid"):
        doc.apply_dict({"op": "delete_row", "table_id": "tb", "row_id": row_id})
    assert _tb(doc).header_rows == 0
    with pytest.raises(DocumentError, match="at least one row"):
        doc.apply_dict({"op": "delete_row", "table_id": "tb", "row_id": "r3"})
    # header_rows above the row count means every row.
    doc.apply_dict({"op": "set_table_style", "table_id": "tb", "header_rows": 9})
    assert _tb(doc).header_rows == 1


def test_the_generic_ops_work_on_a_table() -> None:
    doc = _doc({"op": "add_text", "text_id": "t", "content": "x", "width": 50, "height": 30})
    doc.apply_dict({"op": "move", "ids": ["tb"], "dx": 5, "dy": -5})
    assert (_tb(doc).x, _tb(doc).y) == (15, 15)
    doc.apply_dict({"op": "reorder", "ids": ["tb"], "to": "front"})
    assert doc.page().z_order == ["t", "tb"]
    doc.apply_dict({"op": "group", "group_id": "g", "ids": ["tb", "t"]})
    assert _tb(doc).group_id == "g"
    doc.apply_dict({"op": "move", "ids": ["g"], "dx": 100, "dy": 0})
    assert _tb(doc).x == 115 and doc.page().texts["t"].x == 100
    doc.apply_dict({"op": "ungroup", "ids": ["g"]})
    doc.apply_dict({"op": "add_frame", "frame_id": "f", "x": 0, "y": 0, "width": 400,
                    "height": 300, "children": ["tb"]})
    doc.apply_dict({"op": "move", "ids": ["f"], "dx": 0, "dy": 10})
    assert _tb(doc).y == 25
    doc.apply_dict({"op": "set_lock", "ids": ["tb"], "locked": True})
    with pytest.raises(DocumentError, match="locked"):
        doc.apply_dict({"op": "move", "ids": ["tb"], "dx": 1, "dy": 1})
    with pytest.raises(DocumentError, match="locked"):
        doc.apply_dict({"op": "erase", "ids": ["tb"]})
    doc.apply_dict({"op": "clear_page"})  # a locked object stays
    assert "tb" in doc.page().tables
    doc.apply_dict({"op": "set_lock", "ids": ["tb"], "locked": False})
    doc.apply_dict({"op": "erase", "ids": ["tb"]})
    assert doc.page().tables == {}


# ---------------------------------------------------------------- export


def test_the_svg_holds_the_cell_text_fills_and_grid() -> None:
    doc = _doc(_cell("r2", "c1", "Anchor bolt M20", fill="#fff4d6"))
    svg = page_to_svg(doc.page())
    root = ET.fromstring(svg)
    group = next(g for g in root.iter(f"{SVG}g") if g.attrib.get("data-table-id") == "tb")
    text = " ".join("".join(el.itertext()) for el in group.iter(f"{SVG}text"))
    for word in ("Item", "Qty", "Anchor", "bolt", "M20", "Nut", "8"):
        assert word in text
    fills = {r.attrib["data-cell-fill"]: r.attrib["fill"] for r in group.iter(f"{SVG}rect")
             if "data-cell-fill" in r.attrib}
    assert fills == {"r1/c1": "#e3ebe7", "r1/c2": "#e3ebe7", "r2/c1": "#fff4d6"}
    grid = next(p for p in group.iter(f"{SVG}path") if p.attrib.get("data-table-grid"))
    # 3 column edges + 4 row edges, drawn in the border colour and width.
    assert grid.attrib["d"].count("M") == 7
    assert (grid.attrib["stroke"], grid.attrib["stroke-width"]) == ("#111111", "1")
    cells = [g.attrib["data-cell"] for g in group.iter(f"{SVG}g") if "data-cell" in g.attrib]
    assert cells == ["r1/c1", "r1/c2", "r2/c1", "r2/c2", "r3/c1", "r3/c2"]
    # Each cell's text is clipped to its own cell.
    clips = {c.attrib["id"]: c.find(f"{SVG}rect") for c in root.iter(f"{SVG}clipPath")}
    cell = next(g for g in group.iter(f"{SVG}g") if g.attrib.get("data-cell") == "r2/c2")
    rect = clips[cell.attrib["clip-path"][5:-1]]
    assert rect is not None
    assert (rect.attrib["x"], rect.attrib["width"]) == ("110", "80")
    # No border: no grid path at all.
    doc.apply_dict({"op": "set_table_style", "table_id": "tb", "border_width": 0})
    assert "data-table-grid" not in page_to_svg(doc.page())


def test_a_table_exports_to_png_and_pdf() -> None:
    pytest.importorskip("reportlab")
    pytest.importorskip("resvg_py")
    image_mod = pytest.importorskip("PIL.Image")
    doc = _doc(_cell("r2", "c1", "", fill="#c64a1a"),
               {"op": "set_table_style", "table_id": "tb", "header_fill": "#2f5d50",
                "border_color": "#1565c0", "border_width": 2})
    table = _tb(doc)
    box = bbox(table)
    assert box is not None
    png = page_to_png(doc.page(), fit=(box.min_x, box.min_y, box.width, box.height))
    image = image_mod.open(io.BytesIO(png)).convert("RGB")
    assert image.size == (180, round(box.height))
    assert image.getpixel((150, 4)) == (0x2F, 0x5D, 0x50)  # the header's fill
    assert image.getpixel((50, 38 + 19)) == (0xC6, 0x4A, 0x1A)  # the cell's own fill
    assert image.getpixel((100, 38 + 19)) == (0x15, 0x65, 0xC0)  # the column border
    # The header text is drawn on its fill.
    assert any(image.getpixel((x, 19)) != (0x2F, 0x5D, 0x50) for x in range(8, 40))
    pdf = page_to_pdf(doc.page(), fit="content")
    assert pdf.startswith(b"%PDF") and b"/Count 1" in pdf
    assert pdf == page_to_pdf(doc.page(), fit="content")  # deterministic
    empty = Document()
    empty.apply_dict({"op": "add_table", "table_id": "tb", "x": 10, "y": 20,
                      "columns": [100, 80], "rows": 3})
    assert len(pdf) > len(page_to_pdf(empty.page(), fit="content")) + 500  # text and fonts


# ---------------------------------------------------------------- inline math


def _math_cell() -> dict[str, Any]:
    return {"op": "set_cell", "table_id": "tb", "row_id": "r2", "col_id": "c1",
            "blocks": [_p("M = ", _math("(w L^2) / 8"))]}


def test_inline_math_in_a_cell_is_rendered_and_sizes_its_row(tmp_path: Path) -> None:
    if not mathrender.available():
        pytest.skip("the [math] extra (typst) is not installed")
    doc = _doc()
    plain = layout_table(_tb(doc)).row_heights[1]
    doc.apply_batch([_math_cell()], author=A)
    table = _tb(doc)
    run = table.cell("r2", "c1").blocks[0].runs[1]
    assert run.math and run.text == "(w L^2) / 8"
    assert table.cell("r2", "c1").plain() == "M = $(w L^2) / 8$"
    render = mathrender.metrics("(w L^2) / 8", 16.0, color="#111111")
    assert render is not None
    laid = layout_table(table)
    line = laid.cells[("r2", "c1")].lines[0]
    part = line.runs[-1]
    assert part.math and part.width == pytest.approx(render.width)
    # A fraction is taller than a line of text: the line, and so the row, grow for it.
    assert line.height > 20 and laid.row_heights[1] > plain
    assert laid.row_heights[1] == pytest.approx(laid.cells[("r2", "c1")].text_height + 8)
    store = AssetStore(tmp_path)
    svg = page_to_svg(doc.page(), assets=store)
    assert len(svg) > len(page_to_svg(_doc().page(), assets=store)) + 200
    pytest.importorskip("reportlab")
    assert page_to_pdf(doc.page(), assets=store, fit="content").startswith(b"%PDF")
    # A source Typst refuses is refused with the op, and nothing changes.
    with pytest.raises(BatchError):
        doc.apply_batch([{"op": "set_cell", "table_id": "tb", "row_id": "r3", "col_id": "c1",
                          "blocks": [_p(_math("frac(1"))]}], author=A)
    assert _tb(doc).cell("r3", "c1").plain() == "Nut"


def test_math_in_a_cell_needs_the_math_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    renderer = mathrender._Renderer()  # pyright: ignore[reportPrivateUsage]
    renderer._missing = True  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(mathrender, "_RENDERER", renderer)
    doc = _doc()
    for op in (
        _math_cell(),
        {"op": "insert_row", "table_id": "tb", "row_id": "n",
         "cells": {"c1": {"blocks": [_p(_math("x"))]}}},
        {"op": "insert_column", "table_id": "tb", "col_id": "n",
         "cells": {"r1": {"blocks": [_p(_math("x"))]}}},
        {"op": "add_table", "table_id": "t2", "columns": 1,
         "rows": [[{"blocks": [_p(_math("x"))]}]]},
    ):
        with pytest.raises(RenderUnavailableError):
            doc.apply_dict(copy.deepcopy(op))
    # Text only: no extra needed.
    doc.apply_dict(_cell("r2", "c1", "plain"))


# ---------------------------------------------------------------- parts in a footprint


def test_part_ids_nest() -> None:
    assert part_id("tb", "r1") == "tb/r1" and part_id("tb", "r1", "c1") == "tb/r1/c1"
    assert part_ancestors("tb/r1/c1") == ("tb", "tb/r1")
    assert part_ancestors("tb/r1") == ("tb",) and part_ancestors("tb") == ()


def test_the_table_ops_declare_their_parts() -> None:
    doc = _doc()
    page = doc.page()

    def ids(case: dict[str, Any]) -> OpIds:
        return op_ids(op_from_dict(copy.deepcopy(case)), page)

    cell = ids(_cell("r2", "c1", "x"))
    assert (cell.targets, cell.within, cell.reads, cell.created) == (
        ("tb/r2/c1",), ("tb",), (), None
    )
    row = ids({"op": "insert_row", "table_id": "tb", "row_id": "n", "before": "r3",
               "cells": {"c2": "x"}})
    assert (row.targets, row.within, row.created) == (("tb/n",), ("tb",), None)
    assert row.reads == ("tb/r3", "tb/c2")
    assert ids({"op": "delete_row", "table_id": "tb", "row_id": "r2"}).targets == ("tb/r2",)
    col = ids({"op": "insert_column", "table_id": "tb", "col_id": "n", "before": "c2",
               "cells": {"r1": "x"}})
    assert (col.targets, col.reads) == (("tb/n",), ("tb/c2", "tb/r1"))
    gone = ids({"op": "delete_column", "table_id": "tb", "col_id": "c2"})
    assert gone.targets == ("tb/c2", "tb/r1/c2", "tb/r2/c2", "tb/r3/c2")
    assert ids({"op": "set_column", "table_id": "tb", "col_id": "c2", "width": 90}).targets == (
        "tb/c2/@",
    )
    assert ids({"op": "set_table_style", "table_id": "tb", "font_size": 20}).targets == ("tb/@",)
    made = ids(_table("new"))
    assert (made.created, made.targets, made.within) == ("new", (), ())
    # The lock and the foreign check read the table itself, for every one of them.
    for case in OP_CASES:
        if case["op"] == "add_table":
            continue
        op = op_from_dict(copy.deepcopy(case))
        assert "tb" in edited_ids(op, page), case["op"]
        footprint: Any = type(op).footprint
        assert isinstance(footprint, Footprint)
        assert footprint.within == ("table_id",) and footprint.targets == ()
    # An op on a table that is not there names what it can, and never raises.
    missing = op_from_dict({"op": "delete_column", "table_id": "zz", "col_id": "c1"})
    assert op_ids(missing, page).targets == ("zz/c1",)


def test_history_reads_a_part_through_what_holds_it_and_what_it_holds() -> None:
    history = History()

    def touch(target: History, rev: int, *ids: str) -> None:
        target.record(make_revision(rev, "op", [OpIds(page_id="p0", targets=ids)], author="x"))

    touch(history, 1, "tb")  # the whole table
    touch(history, 2, "tb/r1/c1")  # one cell
    touch(history, 3, "tb/c2/@")  # one column's settings
    touch(history, 4, "other")
    last = history.last_touched
    assert last("p0", "tb/r1/c1") == 2 and last("p0", "tb/r1/c2") == 1
    # A row was changed when a cell in it was; the table when anything in it was.
    assert last("p0", "tb/r1") == 2 and last("p0", "tb/r2") == 1
    assert last("p0", "tb") == 3 and last("p0", "tb/c2") == 3
    # What an op only reads is not changed by a write inside it.
    assert last("p0", "tb/r1", inside=False) == 1 and last("p0", "tb/c2", inside=False) == 1
    assert last("p0", "tb", inside=False) == 1
    # A whole-table write reaches every part.
    touch(history, 5, "tb")
    assert last("p0", "tb/r9/c9") == 5 and last("p0", "tb/r1", inside=False) == 5
    assert last("p0", "other") == 4
    # The index is rebuilt from the saved journal.
    again = History.restore(history.records(), revision=5)
    touch(history, 6, "tb/r2/c1")
    touch(again, 6, "tb/r2/c1")
    for obj_id in ("tb", "tb/r2", "tb/r2/c1", "tb/r1", "tb/r1/c1"):
        assert again.last_touched("p0", obj_id) == last("p0", obj_id), obj_id


# ---------------------------------------------------------------- several writers


def _race(
    first: list[dict[str, Any]], second: list[dict[str, Any]], *setup: dict[str, Any]
) -> tuple[Document, StaleError | None]:
    """Two batches read at one revision; the second lands after the first. Its refusal, if any."""
    doc = _doc(*setup)
    base = doc.revision
    doc.apply_batch(first, base_revision=base, author=A)
    try:
        doc.apply_batch(second, base_revision=base, author=A)
    except StaleError as exc:
        return doc, exc
    return doc, None


DELETE_R2 = {"op": "delete_row", "table_id": "tb", "row_id": "r2"}
DELETE_C2 = {"op": "delete_column", "table_id": "tb", "col_id": "c2"}
INSERT_BEFORE_R2 = {"op": "insert_row", "table_id": "tb", "row_id": "new", "before": "r2",
                    "cells": {"c1": "Washer"}}


def test_two_writers_on_different_cells_both_commit() -> None:
    doc, stale = _race([_cell("r2", "c1", "Anchor")], [_cell("r3", "c1", "Plate")])
    assert stale is None
    assert _grid(doc) == [["Item", "Qty"], ["Anchor", "4"], ["Plate", "8"]]
    # Neighbours in one row, and in one column, too.
    doc, stale = _race([_cell("r2", "c1", "A")], [_cell("r2", "c2", "B")])
    assert stale is None and _grid(doc)[1] == ["A", "B"]
    doc, stale = _race([_cell("r2", "c2", "5")], [_cell("r3", "c2", "9")])
    assert stale is None and [row[1] for row in _grid(doc)] == ["Qty", "5", "9"]


def test_two_writers_on_one_cell_the_second_is_stale() -> None:
    doc, stale = _race([_cell("r2", "c1", "first")], [_cell("r2", "c1", "second")])
    assert stale is not None and stale.changed == ("tb/r2/c1",) and stale.pages == ()
    assert _grid(doc)[1][0] == "first"
    # The text and the fill of one cell are one part.
    doc, stale = _race(
        [_cell("r2", "c1", "first")],
        [{"op": "set_cell", "table_id": "tb", "row_id": "r2", "col_id": "c1", "fill": "#eee"}],
    )
    assert stale is not None and stale.changed == ("tb/r2/c1",)


@pytest.mark.parametrize("edit_first", [True, False], ids=["edit then delete", "delete then edit"])
def test_editing_a_cell_and_deleting_its_row_one_is_stale(edit_first: bool) -> None:
    edit = [_cell("r2", "c2", "40")]
    first, second = (edit, [DELETE_R2]) if edit_first else ([DELETE_R2], edit)
    doc, stale = _race(first, second)
    assert stale is not None
    assert stale.changed == (("tb/r2",) if edit_first else ("tb/r2/c2",))
    if edit_first:
        assert _grid(doc)[1] == ["Bolt", "40"]  # the row is still there, with the edit
    else:
        assert [row.id for row in _tb(doc).rows] == ["r1", "r3"]


@pytest.mark.parametrize("edit_first", [True, False], ids=["edit then delete", "delete then edit"])
def test_editing_a_cell_and_deleting_its_column_one_is_stale(edit_first: bool) -> None:
    edit = [_cell("r3", "c2", "80")]
    first, second = (edit, [DELETE_C2]) if edit_first else ([DELETE_C2], edit)
    doc, stale = _race(first, second)
    # Either way the cell is named: the deletion writes every cell of its column.
    assert stale is not None and stale.changed == ("tb/r3/c2",)
    if edit_first:
        assert _grid(doc)[2] == ["Nut", "80"]
    else:
        assert [col.id for col in _tb(doc).columns] == ["c1"]
    # A cell in another column is not in the way of the deletion.
    doc, stale = _race([_cell("r3", "c1", "Washer")], [DELETE_C2])
    assert stale is None and _grid(doc) == [["Item"], ["Bolt"], ["Washer"]]
    doc, stale = _race([DELETE_C2], [_cell("r3", "c1", "Washer")])
    assert stale is None and _grid(doc) == [["Item"], ["Bolt"], ["Washer"]]


@pytest.mark.parametrize("insert_first", [True, False], ids=["insert first", "edit first"])
def test_inserting_a_row_and_editing_an_existing_cell_both_commit(insert_first: bool) -> None:
    edits = [_cell("r2", "c1", "Anchor"), _cell("r3", "c2", "80")]
    first, second = ([INSERT_BEFORE_R2], edits) if insert_first else (edits, [INSERT_BEFORE_R2])
    doc, stale = _race(first, second)
    assert stale is None
    # The cell addresses survived the insert: r2 and r3 are one row lower, with their edits.
    assert [row.id for row in _tb(doc).rows] == ["r1", "new", "r2", "r3"]
    assert _grid(doc) == [["Item", "Qty"], ["Washer", ""], ["Anchor", "4"], ["Nut", "80"]]


def test_cell_addressing_survives_inserts_and_deletes_by_others() -> None:
    doc = _doc()
    base = doc.revision
    # Meanwhile: a row above, a column in front, and the first body row gone.
    doc.apply_batch(
        [{"op": "insert_row", "table_id": "tb", "row_id": "", "before": "r1"},
         {"op": "insert_column", "table_id": "tb", "col_id": "", "before": "c1", "width": 40},
         {"op": "delete_row", "table_id": "tb", "row_id": "r2"}],
        base_revision=base, author=B, allow_foreign=["tb"],
    )
    # By index, (2, 1) was "8" at the base; now it is another cell. By id it is the same one.
    assert _grid(doc)[2] == ["", "Nut", "8"]
    doc.apply_batch([_cell("r3", "c2", "16")], base_revision=base, author=A)
    assert _tb(doc).cell("r3", "c2").plain() == "16"
    assert _grid(doc) == [["", "", ""], ["", "Item", "Qty"], ["", "Nut", "16"]]


def test_two_inserts_at_one_place_both_commit() -> None:
    other = {"op": "insert_row", "table_id": "tb", "row_id": "other", "before": "r2"}
    doc, stale = _race([INSERT_BEFORE_R2], [other])
    assert stale is None
    # The later one lands nearer the anchor.
    assert [row.id for row in _tb(doc).rows] == ["r1", "new", "other", "r2", "r3"]
    # Two writers choosing the same new id: the second is stale (that row was made
    # since its base), and refused outright once it has read the table again.
    doc, stale = _race([INSERT_BEFORE_R2], [INSERT_BEFORE_R2])
    assert stale is not None and stale.changed == ("tb/new",)
    with pytest.raises(BatchError, match="already has a row or column 'new'"):
        doc.apply_batch([INSERT_BEFORE_R2], base_revision=doc.revision, author=A)


def test_an_insert_is_stale_when_what_it_stands_on_went() -> None:
    # Its anchor row was deleted.
    _doc_a, stale = _race([DELETE_R2], [INSERT_BEFORE_R2])
    assert stale is not None and stale.changed == ("tb/r2",)
    # A column it fills was deleted.
    _doc_b, stale = _race([DELETE_C2], [{"op": "insert_row", "table_id": "tb", "row_id": "n",
                                         "cells": {"c2": "9"}}])
    assert stale is not None and stale.changed == ("tb/c2",)
    # Cells in other columns, and an append, are not in the way.
    doc, stale = _race([DELETE_C2], [{"op": "insert_row", "table_id": "tb", "row_id": "n",
                                      "cells": {"c1": "Washer"}}])
    assert stale is None and _grid(doc)[-1] == ["Washer"]
    # A new column filling a row that went.
    _doc_c, stale = _race([DELETE_R2], [{"op": "insert_column", "table_id": "tb", "col_id": "n",
                                         "cells": {"r2": "x"}}])
    assert stale is not None and stale.changed == ("tb/r2",)
    # An edit to the anchor row's cells does not make an insert in front of it stale...
    _doc_d, stale = _race([_cell("r2", "c1", "Anchor")], [INSERT_BEFORE_R2])
    assert stale is None
    # ...nor does a new column make a new row stale (the new row's cell there is blank).
    doc, stale = _race([{"op": "insert_column", "table_id": "tb", "col_id": "c3"}],
                       [INSERT_BEFORE_R2])
    assert stale is None and _grid(doc)[1] == ["Washer", "", ""]


def test_column_settings_and_table_style_are_parts_of_their_own() -> None:
    widen = {"op": "set_column", "table_id": "tb", "col_id": "c2", "width": 140}
    doc, stale = _race([widen], [_cell("r2", "c2", "40")])
    assert stale is None and _tb(doc).columns[1].width == 140 and _grid(doc)[1][1] == "40"
    doc, stale = _race([_cell("r2", "c2", "40")], [widen])
    assert stale is None
    doc, stale = _race([widen], [{"op": "set_column", "table_id": "tb", "col_id": "c2",
                                  "align": "left"}])
    assert stale is not None and stale.changed == ("tb/c2/@",)
    doc, stale = _race([widen], [DELETE_C2])
    assert stale is not None and stale.changed == ("tb/c2",)
    doc, stale = _race([DELETE_C2], [widen])
    assert stale is not None and stale.changed == ("tb/c2/@",)
    style = {"op": "set_table_style", "table_id": "tb", "font_size": 20}
    doc, stale = _race([style], [_cell("r2", "c2", "40"), INSERT_BEFORE_R2, widen])
    assert stale is None and _tb(doc).font_size == 20
    doc, stale = _race([style], [{"op": "set_table_style", "table_id": "tb", "header_rows": 0}])
    assert stale is not None and stale.changed == ("tb/@",)


@pytest.mark.parametrize(
    "whole",
    [
        {"op": "move", "ids": ["tb"], "dx": 5, "dy": 5},
        {"op": "erase", "ids": ["tb"]},
        {"op": "set_lock", "ids": ["tb"], "locked": True},
        {"op": "reorder", "ids": ["tb"], "to": "front"},
    ],
    ids=lambda op: op["op"],
)
def test_an_op_on_the_whole_table_and_an_op_inside_it_one_is_stale(whole: dict[str, Any]) -> None:
    # Something above the table, so bringing it to the front changes the page.
    above = {"op": "add_text", "text_id": "above", "content": "x", "x": 0, "y": 300,
             "width": 200, "height": 40}  # fmt: skip
    for inside in (
        _cell("r2", "c1", "x"),
        INSERT_BEFORE_R2,
        DELETE_R2,
        {"op": "set_column", "table_id": "tb", "col_id": "c1", "width": 60},
        {"op": "set_table_style", "table_id": "tb", "font_size": 20},
    ):
        _doc_a, stale = _race([inside], [whole], above)
        assert stale is not None and stale.changed == ("tb",), inside["op"]
        _doc_b, stale = _race([whole], [inside], above)
        assert stale is not None, inside["op"]
        assert all(obj_id == "tb" or obj_id.startswith("tb/") for obj_id in stale.changed)


def test_an_op_that_changes_nothing_makes_nothing_stale() -> None:
    # The table is alone on the page: sending it to the back leaves the page as it was,
    # so the revision touched nothing and a batch read before it still stands.
    nothing = {"op": "reorder", "ids": ["tb"], "to": "back"}
    _doc_a, stale = _race([nothing], [_cell("r2", "c1", "x")])
    assert stale is None
    assert _grid(_doc_a)[1][0] == "x"


def test_a_cleared_page_makes_a_cell_edit_stale_and_the_other_way_round() -> None:
    _doc_a, stale = _race([{"op": "clear_page"}], [_cell("r2", "c1", "x")])
    assert stale is not None and stale.pages == ("p0",)
    _doc_b, stale = _race([_cell("r2", "c1", "x")], [{"op": "clear_page"}])
    assert stale is not None


def test_another_agents_table_needs_allow_foreign_for_any_part() -> None:
    doc = _doc(author=A)
    state = _state(doc)
    for case in OP_CASES:
        if case["op"] == "add_table":
            continue
        with pytest.raises(BatchError) as err:
            doc.apply_batch([copy.deepcopy(case)], author=B)
        assert err.value.foreign == ("tb",), case["op"]
        assert _state(doc) == state
    doc.apply_batch([_cell("r2", "c1", "by B")], author=B, allow_foreign=["tb"])
    assert _grid(doc)[1][0] == "by B"
    # A person's board needs no allowance; nor does the table's own author.
    doc.apply_batch([_cell("r2", "c1", "by hand")], author="human")
    doc.apply_batch([_cell("r2", "c1", "by A")], author=A)


def test_the_host_assigns_row_and_column_ids_and_dollar_refs_name_them() -> None:
    doc = Document()
    result = doc.apply_batch(
        [
            {"op": "add_table", "table_id": "", "columns": [{"id": "c1"}], "rows": 1},
            {"op": "insert_row", "table_id": "$0", "row_id": "", "cells": {"c1": "second"}},
            {"op": "insert_column", "table_id": "$0", "col_id": "", "width": 50},
            {"op": "set_cell", "table_id": "$0", "row_id": "$1", "col_id": "$2", "content": "x"},
            {"op": "insert_row", "table_id": "$0", "row_id": "", "before": "$1"},
            {"op": "set_column", "table_id": "$0", "col_id": "$2", "align": "right"},
            {"op": "delete_row", "table_id": "$0", "row_id": "$4"},
        ],
        author=A,
    )
    assert set(result.ids) == {0, 1, 2, 4}
    table_id, row_id, col_id = result.ids[0], result.ids[1], result.ids[2]
    assert len({table_id, row_id, col_id, result.ids[4]}) == 4
    table = doc.page().tables[table_id]
    assert [r.id for r in table.rows] == ["r1", row_id]
    assert [c.id for c in table.columns] == ["c1", col_id]
    assert table.cell(row_id, col_id).plain() == "x" and table.columns[1].align == "right"
    # The broadcast ops carry the assigned ids, so a replica builds the same table.
    replica = Document()
    replica.apply_batch([op_to_dict(op) for op in result.ops])
    assert replica.page().to_dict() == doc.page().to_dict()
    # A row is not a page object: the journal names it as a part of its table only.
    touched = doc.changes_since(0).touched()["p0"]
    assert row_id not in touched and part_id(table_id, row_id) in touched
    assert doc.page().get(row_id) is None
    # "" outside a batch is refused, as for an object id.
    with pytest.raises(DocumentError):
        doc.apply_dict({"op": "insert_row", "table_id": table_id, "row_id": ""})


def test_a_new_row_id_never_stands_in_for_an_object() -> None:
    # An agent may not name a new row after someone's object and so pass it off as its own.
    doc = Document()
    doc.apply_batch([{"op": "add_text", "text_id": "theirs", "content": "x", "width": 9,
                      "height": 9}], author=B)
    doc.apply_batch([_table("mine")], author=A)
    with pytest.raises(BatchError) as err:
        doc.apply_batch(
            [{"op": "insert_row", "table_id": "mine", "row_id": "theirs"},
             {"op": "erase", "ids": ["theirs"]}],
            author=A,
        )
    assert err.value.foreign == ("theirs",)
    assert "theirs" in doc.page().texts and len(_tb(doc, "mine").rows) == 3
    # And a stale check on that object is not skipped either.
    base = doc.revision
    doc.apply_batch([{"op": "set_text_content", "text_id": "theirs", "content": "newer"}],
                    author=B)
    with pytest.raises(StaleError) as stale:
        doc.apply_batch(
            [{"op": "insert_row", "table_id": "mine", "row_id": "theirs"},
             {"op": "erase", "ids": ["theirs"]}],
            base_revision=base, author=A, allow_foreign=["theirs"],
        )
    assert stale.value.changed == ("theirs",)


def test_a_batch_may_build_and_fill_a_table_it_just_made_on_an_old_base() -> None:
    doc = _doc()
    base = doc.revision
    doc.apply_batch([_cell("r2", "c1", "moved on")], author=A)
    result = doc.apply_batch(
        [_table(""), _cell("r2", "c1", "fresh") | {"table_id": "$0"},
         {"op": "delete_row", "table_id": "$0", "row_id": "r3"}],
        base_revision=base, author=B,
    )
    made = doc.page().tables[result.ids[0]]
    assert made.cell("r2", "c1").plain() == "fresh" and len(made.rows) == 2
    assert made.author == B


def test_staleness_survives_a_save_and_a_load(tmp_path: Path) -> None:
    doc = _doc()
    base = doc.revision
    doc.apply_batch([_cell("r2", "c1", "Anchor")], author=A)
    path = tmp_path / "t.apesketch.json"
    doc.save(path)
    again = Document.load(path)
    with pytest.raises(StaleError) as err:
        again.apply_batch([DELETE_R2], base_revision=base, author=A)
    assert err.value.changed == ("tb/r2",)
    again.apply_batch([_cell("r3", "c1", "Plate")], base_revision=base, author=A)
    with pytest.raises(StaleError):
        again.apply_batch([{"op": "move", "ids": ["tb"], "dx": 1, "dy": 1}],
                          base_revision=base, author=A)


# ---------------------------------------------------------------- over HTTP, at the same moment


@pytest.fixture
def host(tmp_path: Path) -> Any:
    with LiveHost(tmp_path / "root") as live:
        yield live


def _together(*jobs: Callable[[], Any]) -> list[Any]:
    """Run ``jobs`` at the same moment, each on its own thread; return their results."""
    barrier = threading.Barrier(len(jobs))
    results: list[Any] = [None] * len(jobs)
    errors: list[BaseException] = []

    def run(index: int, job: Callable[[], Any]) -> None:
        try:
            barrier.wait(10)
            results[index] = job()
        except BaseException as exc:  # noqa: BLE001 - reported below, on the test's thread
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(i, job)) for i, job in enumerate(jobs)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert not errors, errors
    return results


def _seed(host: LiveHost) -> int:
    status, made = host.post("/api/ops", {
        "base_revision": host.get("/api/snapshot")[1]["rev"], "idempotency_key": "seed",
        "author": A, "ops": [_table()],
    })
    assert status == 200
    return int(made["rev"])


def test_many_agents_fill_one_table_at_once_over_http(host: LiveHost) -> None:
    base = _seed(host)
    cells = [(row, col) for row in ("r1", "r2", "r3") for col in ("c1", "c2")]

    def write(index: int, row: str, col: str) -> Callable[[], tuple[int, dict[str, Any]]]:
        author = A if index % 2 == 0 else B
        body: dict[str, Any] = {
            "base_revision": base, "idempotency_key": f"k{index}", "author": author,
            "ops": [_cell(row, col, f"{row}{col} by {index}")],
        }
        if author == B:
            body["allow_foreign"] = ["tb"]
        return lambda: host.post("/api/ops", body)

    answers = _together(*(write(i, row, col) for i, (row, col) in enumerate(cells)))
    # Six writers, six cells, one base: every one commits, each on its own revision.
    assert [status for status, _ in answers] == [200] * 6
    assert sorted(body["rev"] for _, body in answers) == list(range(base + 1, base + 7))
    table = host.session.document.page().tables["tb"]
    for index, (row, col) in enumerate(cells):
        assert table.cell(row, col).plain() == f"{row}{col} by {index}"
    snapshot = host.get("/api/snapshot")[1]
    assert snapshot["layout"]["p0"]["tb"]["bbox"]["width"] == 180


def test_an_edit_and_a_row_delete_at_once_over_http_one_is_stale(host: LiveHost) -> None:
    base = _seed(host)

    def body(key: str, op: dict[str, Any]) -> dict[str, Any]:
        return {"base_revision": base, "idempotency_key": key, "author": A, "ops": [op]}

    answers = _together(
        lambda: host.post("/api/ops", body("edit", _cell("r2", "c2", "40"))),
        lambda: host.post("/api/ops", body("delete", DELETE_R2)),
        lambda: host.post("/api/ops", body("insert", INSERT_BEFORE_R2 | {"before": "r3"})),
        lambda: host.post("/api/ops", body("other", _cell("r3", "c1", "Plate"))),
    )
    edit, delete, insert, other = answers
    assert sorted([edit[0], delete[0]]) == [200, 409]
    stale = edit[1] if edit[0] == 409 else delete[1]
    assert stale["error"] == "stale" and stale["pages"] == []
    assert stale["changed"] == (["tb/r2/c2"] if edit[0] == 409 else ["tb/r2"])
    # The insert and the edit elsewhere never conflict with either.
    assert insert[0] == other[0] == 200
    table = host.session.document.page().tables["tb"]
    assert table.cell("r3", "c1").plain() == "Plate" and table.row("new") is not None
    assert (table.row("r2") is None) == (delete[0] == 200)
    snapshot = host.get("/api/snapshot")[1]
    assert snapshot["rev"] == base + 3


def test_the_batch_schema_takes_part_refs_and_host_assigned_part_ids() -> None:
    validator = _validator(BATCH_SCHEMA)
    batch: dict[str, Any] = {
        "base_revision": 3,
        "idempotency_key": "k",
        "ops": [
            {"op": "add_table", "table_id": "", "columns": 2, "rows": 2},
            {"op": "insert_row", "table_id": "$0", "row_id": "", "before": "r2"},
            {"op": "insert_column", "table_id": "$0", "col_id": ""},
            {"op": "set_cell", "table_id": "$0", "row_id": "$1", "col_id": "$2", "content": "x"},
            {"op": "delete_row", "table_id": "$0", "row_id": "$1"},
            {"op": "set_column", "table_id": "$0", "col_id": "$2", "width": 80},
        ],
    }
    assert [e.message for e in validator.iter_errors(batch)] == []
    bad = copy.deepcopy(batch)
    bad["ops"][3]["row_id"] = "has space"
    assert list(validator.iter_errors(bad))


# ---------------------------------------------------------------- the board, under node

# What the board keeps on a table that the saved form has too (it also carries id, kind, layer).
BOARD_FIELDS = (
    "table_id", "x", "y", "columns", "rows", "header_rows", "border_color", "border_width",
    "cell_padding", "font_size", "text_color", "header_fill", "locked",
)  # fmt: skip


@pytest.fixture(scope="module")
def board() -> dict[str, Any]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    done = subprocess.run(
        [node, str(Path(__file__).parent / "js" / "table_board.mjs"), str(STATIC)],
        capture_output=True, text=True, timeout=60, check=False,
    )  # fmt: skip
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout)
    return result


def _board_view(table: dict[str, Any] | None) -> dict[str, Any] | None:
    return None if table is None else {key: table.get(key) for key in BOARD_FIELDS}


def _host_view(doc: Document) -> dict[str, Any] | None:
    table = doc.page().tables.get("tb")
    return None if table is None else _board_view(json.loads(json.dumps(table.to_dict())))


def test_board_applies_every_table_op_as_the_host_does(board: dict[str, Any]) -> None:
    """Each step on the board leaves the table the host has after the same ops."""
    doc = Document()
    assert len(board["steps"]) == len(board["forward"]) > 20
    seen: set[str] = set()
    for ops, after in zip(board["steps"], board["forward"], strict=True):
        for op in ops:
            seen.add(op["op"])
            doc.apply_dict(copy.deepcopy(op))
        assert _host_view(doc) == _board_view(after), ops
    assert seen >= set(TABLE_OPS)


def test_board_undo_and_redo_of_every_table_op_replay_on_the_host(board: dict[str, Any]) -> None:
    """Undo walks back through every state and redo forward again; the host follows the ops."""
    validator = _validator(OPS_SCHEMA)
    steps, forward = board["steps"], board["forward"]
    count = len(steps)
    doc = Document()
    for ops in steps:
        for op in ops:
            doc.apply_dict(copy.deepcopy(op))
    for k, (ops, after) in enumerate(zip(board["undo_ops"], board["back"], strict=True)):
        want = forward[count - 2 - k] if count - 2 - k >= 0 else None
        assert _board_view(after) == _board_view(want), steps[count - 1 - k]
        assert ops, steps[count - 1 - k]
        for op in ops:
            assert [e.message for e in validator.iter_errors(op)] == [], op
            doc.apply_dict(copy.deepcopy(op))
        assert _host_view(doc) == _board_view(after), ops
    assert doc.page().tables == {}
    for k, (ops, after) in enumerate(zip(board["redo_ops"], board["again"], strict=True)):
        assert _board_view(after) == _board_view(forward[k]), steps[k]
        for op in ops:
            assert [e.message for e in validator.iter_errors(op)] == [], op
            doc.apply_dict(copy.deepcopy(op))
        assert _host_view(doc) == _board_view(after), ops


def test_board_leaves_a_locked_table_alone_as_the_host_does(board: dict[str, Any]) -> None:
    assert board["locked"] == {"unchanged": True, "inverses": [0] * 7}


def test_board_undo_is_trimmed_to_what_is_left_of_the_table(board: dict[str, Any]) -> None:
    """An undo sends only what the host will take after another writer's changes."""

    def replay(case: dict[str, Any], mine: dict[str, Any], theirs: list[dict[str, Any]]) -> None:
        doc = _doc_for_board()
        for op in (mine, *theirs, *case["sent"]):
            if op["op"] != "erase_stroke":
                doc.apply_dict(copy.deepcopy(op))
        assert _host_view(doc) == _board_view(case["table"])

    row = board["trimmed_insert"]
    assert [op["op"] for op in row["sent"]] == ["insert_row"]
    # The row it stood before is gone (it goes last), and so is one of its columns.
    assert "before" not in row["sent"][0] and list(row["sent"][0]["cells"]) == ["c1"]
    replay(row, {"op": "delete_row", "table_id": "tb", "row_id": "r2"}, [
        {"op": "delete_column", "table_id": "tb", "col_id": "c2"},
        {"op": "delete_row", "table_id": "tb", "row_id": "r3"},
    ])  # fmt: skip
    column = board["trimmed_column"]
    assert [op["op"] for op in column["sent"]] == ["insert_column"]
    assert "before" not in column["sent"][0] and list(column["sent"][0]["cells"]) == ["r1"]
    replay(column, {"op": "delete_column", "table_id": "tb", "col_id": "c2"}, [
        {"op": "delete_row", "table_id": "tb", "row_id": "r2"},
        {"op": "delete_column", "table_id": "tb", "col_id": "c3"},
    ])  # fmt: skip
    # A cell whose row is gone, and any op on a table locked since: nothing to send
    # for the table (history.js then undoes the step before, here the stroke).
    for name in ("dropped_cell", "locked_undo"):
        assert [op["op"] for op in board[name]["sent"]] == ["erase_stroke"], name
    assert [c["id"] for c in board["locked_undo"]["table"]["columns"]] == ["c1", "c2", "c3", "mine"]
    # Fields another writer set since are theirs: only what this step changed goes back.
    assert board["width_undo"]["sent"] == [
        {"op": "set_column", "table_id": "tb", "col_id": "c1", "page_id": "p0", "width": 100}
    ]
    assert board["width_undo"]["table"]["columns"][0] == {
        "id": "c1", "width": 100, "align": "center"
    }  # fmt: skip
    assert [op["op"] for op in board["insert_undo"]["sent"]] == ["delete_row"]


def _doc_for_board() -> Document:
    """The table of tests/js/table_board.mjs (ADD)."""
    doc = Document()
    doc.apply_dict({
        "op": "add_table", "table_id": "tb", "x": 10, "y": 20, "header_rows": 1,
        "columns": [{"id": "c1", "width": 100}, {"id": "c2", "width": 80, "align": "right"},
                    {"id": "c3", "width": 60, "align": "center"}],
        "rows": [
            {"id": "r1", "cells": {"c1": "Item", "c2": "Qty", "c3": "Unit"}},
            {"id": "r2", "cells": {"c1": "Bolt", "c2": {"content": "4", "fill": "#fff4d6"}}},
            {"id": "r3", "cells": {"c1": {"blocks": [_p("Nut ", {"text": "M20", "bold": True})]},
                                   "c3": "pc"}},
        ],
    })  # fmt: skip
    return doc


def test_board_reads_a_cell_back_in_its_stored_form(board: dict[str, Any]) -> None:
    """What the editor hands back is tidied to what ``set_cell`` stores, so an untouched
    cell sends nothing and a blank last line is not kept."""
    tidy = board["tidy"]
    assert tidy["untouched_blank"] == tidy["none"] == [_p("")]
    assert tidy["text"] == [_p("Load")]
    assert tidy["rich"] == [
        _p({"text": "a", "bold": True}, {"text": "b", "color": "#c64a1a"}), _p(""), _p("c")
    ]  # fmt: skip
    assert tidy["list"] == [_p("x", kind="ul", indent=1), _p("", kind="ul")]
    for blocks in tidy.values():
        doc = _doc(
            {"op": "set_cell", "table_id": "tb", "row_id": "r2", "col_id": "c1", "blocks": blocks}
        )
        stored = [block.to_dict() for block in _tb(doc).cell("r2", "c1").blocks]
        assert stored == blocks


def test_every_board_script_is_served_and_named_in_the_page() -> None:
    html = (STATIC / "board.html").read_text(encoding="utf-8")
    for name in ("btn-table", "dock-table", "table-menu"):
        assert f'id="{name}"' in html, name
    assert (STATIC / "tabletool.js").is_file()
    assert 'from "./tabletool.js"' in (STATIC / "board.js").read_text(encoding="utf-8")


# ---------------------------------------------------------------- connectors bound to a table


def _linked() -> Document:
    """The table, a shape to its right, and connector ``k`` from the table's bottom to it."""
    doc = _doc(
        {"op": "add_shape", "shape_id": "s", "x": 400, "y": 300, "width": 80, "height": 40},
        {"op": "add_connector", "connector_id": "k",
         "start": {"object_id": "tb", "side": "bottom", "anchor": 0.5},
         "end": {"object_id": "s", "side": "left"}},
    )  # fmt: skip
    return doc


def _points(doc: Document) -> list[list[float]]:
    points: list[list[float]] = page_layout(doc.page())["k"]["points"]
    return points


def test_a_connector_binds_to_a_table_by_its_box() -> None:
    doc = _linked()
    box = bbox(_tb(doc))
    assert box is not None
    assert _points(doc)[0] == [(box.min_x + box.max_x) / 2, box.max_y]
    assert doc.page().connectors["k"].start.object_id == "tb"


def test_a_table_op_that_changes_its_size_moves_the_connector_without_writing_it() -> None:
    doc = _linked()
    start = _points(doc)[0]
    base = doc.revision
    doc.apply_batch([_cell("r2", "c1", "Anchor bolt with a long description that wraps")],
                    base_revision=base, author=A)  # fmt: skip
    doc.apply_batch([{"op": "insert_row", "table_id": "tb", "row_id": "n"}], author=A)
    doc.apply_batch([{"op": "set_column", "table_id": "tb", "col_id": "c1", "width": 160}],
                    author=A)  # fmt: skip
    grown = bbox(_tb(doc))
    assert grown is not None
    moved = _points(doc)[0]
    assert moved == [(grown.min_x + grown.max_x) / 2, grown.max_y]
    assert moved[0] > start[0] and moved[1] > start[1]
    assert sorted(doc.changes_since(base).touched()["p0"]) == ["tb/c1/@", "tb/n", "tb/r2/c1"]
    # So a writer restyling the connector meanwhile is not stale against any of them.
    doc.apply_batch(
        [{"op": "set_connector_style", "connector_id": "k", "color": "#c64a1a"}],
        base_revision=base, author=A,
    )  # fmt: skip


def test_binding_a_connector_while_a_cell_is_edited_commits_both_ways() -> None:
    bind = {"op": "add_connector", "connector_id": "k2",
            "start": {"object_id": "tb"}, "end": {"x": 500, "y": 500}}  # fmt: skip
    doc, stale = _race([_cell("r2", "c1", "Anchor")], [bind])
    assert stale is None and doc.page().connectors["k2"].start.object_id == "tb"
    doc, stale = _race([bind], [_cell("r2", "c1", "Anchor")])
    assert stale is None and _grid(doc)[1][0] == "Anchor"
    # Erasing the table is another matter: there is nothing left to bind to.
    doc = _doc()
    base = doc.revision
    doc.apply_batch([{"op": "erase", "ids": ["tb"]}], base_revision=base, author=A)
    with pytest.raises(BatchError, match="unknown object 'tb'"):
        doc.apply_batch([bind], base_revision=base, author=A)


def test_erasing_a_table_frees_the_connector_end_and_undo_binds_it_again() -> None:
    doc = _linked()
    start = _points(doc)[0]
    saved = _tb(doc).to_dict()
    base = doc.revision
    doc.apply_batch([{"op": "erase", "ids": ["tb"]}], base_revision=base, author=A)
    freed = doc.page().connectors["k"].start
    assert freed.object_id is None and [freed.x, freed.y] == start
    assert _points(doc)[0] == start
    assert sorted(doc.changes_since(base).touched()["p0"]) == ["k", "tb"]
    # What the board's undo sends: the table again, then the end bound as it was.
    doc.apply_batch([
        {"op": "add_table", **{k: v for k, v in saved.items() if k not in ("id", "kind", "z")}},
        {"op": "set_connector_ends", "connector_id": "k",
         "start": {"object_id": "tb", "side": "bottom", "anchor": 0.5}},
    ], author=A)  # fmt: skip
    assert doc.page().connectors["k"].start.object_id == "tb" and _points(doc)[0] == start


def test_deleting_a_row_under_a_bound_connector_keeps_it_bound() -> None:
    doc = _linked()
    before = _points(doc)[0]
    doc.apply_batch([DELETE_R2, DELETE_C2], author=A)
    assert doc.page().connectors["k"].start.object_id == "tb"
    after = _points(doc)[0]
    assert after[0] < before[0] and after[1] < before[1]
