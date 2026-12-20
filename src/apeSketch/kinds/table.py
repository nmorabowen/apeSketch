"""The ``table`` kind: a grid of cells, each a small text box (spec item 13).

A table is placed by its top left corner (``x``, ``y``). Its **columns** carry
a width and an alignment; its **rows** carry the cells, keyed by column id.
A cell holds the same rich blocks and runs as a text box (``kinds/text.py``,
inline math included) and an optional ``fill``. The first ``header_rows`` rows
are the header: drawn bold on ``header_fill``. The table style is one set of
fields: ``border_color``, ``border_width``, ``cell_padding``, ``font_size``,
``text_color``, ``header_fill``.

**Rows and columns have ids, cells are addressed by (row id, column id).**
Never by index: two writers may insert and delete rows around each other, and
an index would then name another cell. A row or column id is unique in its
table across both (so ``<table>/<id>`` names one thing) and is chosen by
whoever makes it, or assigned by the host (``add_table`` numbers them ``r1``,
``c1``, ...; ``insert_row`` / ``insert_column`` take ``""`` in a batch).
The concurrency rules built on those ids are in ``ops/table.py``.

**Nothing about the size is stored but the column widths.** A row is as tall
as its tallest cell: the cell's text laid out by the board's wrap rule in the
column width less the padding, plus the padding (``apeSketch.tablelayout``).
The board (``static/kinds/table.js``) computes the same heights from the same
rule; ``tests/fixtures/table_cases.json`` holds the two together.

The layout sits above this module (it needs ``textlayout``): it is imported
when a function runs, never at the top (as ``kinds/text.py`` does).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar, cast

from apeSketch import limits
from apeSketch.kinds._base import (
    BBox,
    KindSpec,
    ObjectKind,
    envelope_dict,
    parse_envelope,
    register_kind,
)
from apeSketch.kinds._render import PdfOut, SvgOut, num, rgb, xml_escape
from apeSketch.kinds.text import (
    TextBlock,
    TextRun,
    check_run_color,
    flatten_blocks,
    parse_blocks,
)

ALIGNS: tuple[str, ...] = ("left", "center", "right")

PART_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:\-]{0,63}")
"""A row or column id: letters, digits and ``_ . : -``, at most 64, starting with a
letter or digit. No ``/``: ``<table id>/<row id>/<column id>`` is how a batch names a cell."""

SETTINGS_PART = "@"
"""The part name of a table's (or a column's) settings in a footprint; never a row or column id."""

DEFAULT_COLUMN_WIDTH = 120.0
MIN_COLUMN_WIDTH = 16.0
MAX_ROWS = 1000
MAX_COLUMNS = 200
MAX_CELLS = 10_000
"""Rows x columns, at most, whatever the shape (``100 x 100``, ``1000 x 10``, ``50 x 200``).

Every cell is a text box to lay out (for a snapshot, an export, the board's
draw), so this bound keeps one table from stalling a board: a full table of
100-character cells lays out in about a second, once (``tablelayout.cached_layout``
keeps it until the table changes). ``add_table``, ``insert_row`` and
``insert_column`` refuse past it; a saved file is read as it was written."""
DEFAULT_FONT_SIZE = 16.0
DEFAULT_CELL_PADDING = 4.0
"""Between a cell's edge and its text box, each side. The text layout adds its own 4 px
(``textlayout.BOX_PADDING``), as inside a text box."""
DEFAULT_BORDER_COLOR = "#111111"
DEFAULT_BORDER_WIDTH = 1.0
DEFAULT_TEXT_COLOR = "#111111"
DEFAULT_HEADER_FILL = "#e3ebe7"

STYLE_FIELDS: tuple[str, ...] = (
    "border_color",
    "border_width",
    "cell_padding",
    "font_size",
    "text_color",
    "header_fill",
    "header_rows",
)
"""What ``set_table_style`` may set."""


# ---------------------------------------------------------------- checks (shared with the ops)


def check_part_id(what: str, value: object) -> str:
    if not isinstance(value, str) or PART_ID_RE.fullmatch(value) is None:
        raise ValueError(
            f"{what} id must be 1 to 64 letters, digits or _ . : - "
            f"(starting with a letter or digit), not {value!r}"
        )
    return value


def check_table_id(value: object) -> str:
    """A table id may not hold ``/`` (it prefixes the ids of its parts in a footprint)."""
    if not isinstance(value, str) or value.strip() == "":
        raise ValueError("table_id must be a non-empty string")
    if "/" in value:
        raise ValueError("table_id must not contain '/'")
    return value.strip()


def check_align(value: object) -> str:
    if not isinstance(value, str) or value not in ALIGNS:
        raise ValueError(f"align must be one of {', '.join(ALIGNS)}")
    return value


def check_number(name: str, value: object) -> float:
    """A number inside the bound of the field ``name`` (``apeSketch.limits``)."""
    return limits.field(name, value)


def check_width(value: object) -> float:
    width = limits.size("column width", value)
    if width < MIN_COLUMN_WIDTH:
        raise ValueError(f"column width must be at least {MIN_COLUMN_WIDTH:g}")
    return width


def check_color(name: str, value: object) -> str:
    """Plain colour syntax only (``kinds.text.check_run_color``): it reaches CSS and SVG."""
    try:
        return check_run_color(value)
    except ValueError as exc:
        raise ValueError(str(exc).replace("run color", name)) from exc


def check_fill(name: str, value: object) -> str | None:
    """A colour, or ``None`` for no fill."""
    return None if value is None else check_color(name, value)


def check_border_width(value: object) -> float:
    width = check_number("border_width", value)
    if width < 0 or width > 64:
        raise ValueError("border_width must be from 0 to 64")
    return width


def check_cell_padding(value: object) -> float:
    padding = check_number("cell_padding", value)
    if padding < 0 or padding > 200:
        raise ValueError("cell_padding must be from 0 to 200")
    return padding


def check_font_size(value: object) -> float:
    size = check_number("font_size", value)
    if size <= 0 or size > 1000:
        raise ValueError("font_size must be positive (at most 1000)")
    return size


def check_header_rows(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("header_rows must be an int, 0 or more")
    return value


def _check_border_color(value: object) -> str:
    return check_color("border_color", value)


def _check_text_color(value: object) -> str:
    return check_color("text_color", value)


def _check_header_fill(value: object) -> str | None:
    return check_fill("header_fill", value)


STYLE_CHECKS: dict[str, Callable[[object], Any]] = {
    "border_color": _check_border_color,
    "border_width": check_border_width,
    "cell_padding": check_cell_padding,
    "font_size": check_font_size,
    "text_color": _check_text_color,
    "header_fill": _check_header_fill,
    "header_rows": check_header_rows,
}
"""Field name -> check that returns the value to store (``ValueError`` when bad)."""


# ---------------------------------------------------------------- cells, rows, columns


def empty_blocks() -> list[TextBlock]:
    return [TextBlock(kind="p", indent=0, runs=[TextRun(text="")])]


@dataclass(slots=True)
class TableCell:
    """One cell: rich blocks (as a text box) and an optional fill."""

    blocks: list[TextBlock] = field(default_factory=empty_blocks)
    fill: str | None = None

    def copy(self) -> TableCell:
        return TableCell(blocks=[block.copy() for block in self.blocks], fill=self.fill)

    def is_blank(self) -> bool:
        """No text and no fill: such a cell is not written to a saved file."""
        return self.fill is None and not any(run.text for b in self.blocks for run in b.runs)

    def plain(self) -> str:
        """The text as plain characters (inline math as ``$source$``)."""
        return flatten_blocks(self.blocks)

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {"blocks": [block.to_dict() for block in self.blocks]}
        if self.fill is not None:
            out["fill"] = self.fill
        return out


CELL_KEYS = frozenset({"content", "blocks", "fill"})


def parse_cell(raw: object) -> TableCell:
    """A cell from wire or saved data: a string, or ``{content?, blocks?, fill?}``.

    ``blocks`` (as in ``add_text``) win over ``content`` (plain text, one
    paragraph per line). ``ValueError`` names what is wrong.
    """
    if isinstance(raw, str):
        return TableCell(blocks=parse_blocks(None, content=raw))
    if not isinstance(raw, Mapping):
        raise ValueError("a cell must be a string or an object {content?, blocks?, fill?}")
    data = {str(k): v for k, v in cast("Mapping[object, object]", raw).items()}
    unknown = sorted(set(data) - CELL_KEYS)
    if unknown:
        raise ValueError(
            f"unknown cell field(s) {', '.join(unknown)} (a cell has content, blocks, fill)"
        )
    content = data.get("content", "")
    if content is None:
        content = ""
    if not isinstance(content, str):
        raise ValueError("cell content must be a string")
    blocks = parse_blocks(data.get("blocks"), content=content)
    return TableCell(blocks=blocks, fill=check_fill("cell fill", data.get("fill")))


@dataclass(slots=True)
class TableColumn:
    id: str
    width: float = DEFAULT_COLUMN_WIDTH
    align: str = "left"

    def to_dict(self) -> dict[str, object]:
        return {"id": self.id, "width": self.width, "align": self.align}


@dataclass(slots=True)
class TableRow:
    """A row: its id and its cells by column id. A column with no entry has a blank cell
    (``put_cell`` never stores one)."""

    id: str
    cells: dict[str, TableCell] = field(default_factory=dict[str, TableCell])

    def copy(self) -> TableRow:
        return TableRow(id=self.id, cells={cid: cell.copy() for cid, cell in self.cells.items()})

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "cells": {
                cid: cell.to_dict() for cid, cell in self.cells.items() if not cell.is_blank()
            },
        }


_BLANK = TableCell()


class LayoutSlot:
    """Where a table's measured grid is kept (``tablelayout.cached_layout``).

    One slot is shared by a table and its copies (``TableObject.copy``): a copy
    has the same content, so a layout made for either is right for both, and a
    snapshot (which lays out a copy) fills the slot of the live table too. A
    table that changes takes a fresh slot (``TableObject.touch``) and leaves
    the old one to the copies, which still hold the old content.
    """

    __slots__ = ("entry", "previous")

    def __init__(self, previous: Any = None) -> None:
        self.entry: tuple[object, Any] | None = None
        """``(key, layout)``, written in one assignment."""
        self.previous: Any = previous
        """The last layout of an earlier content of the table: its unchanged cells are
        reused (``tablelayout.layout_table``'s ``reuse``)."""

    def successor(self) -> LayoutSlot:
        """The slot for the table once it changes: empty, remembering the last layout."""
        entry = self.entry
        return LayoutSlot(entry[1] if entry is not None else self.previous)


# ---------------------------------------------------------------- the object


@dataclass(slots=True)
class TableObject:
    """A table on the page: columns, rows of cells, and one style."""

    KIND: ClassVar[ObjectKind] = "table"

    table_id: str
    x: float = 0.0
    y: float = 0.0
    columns: list[TableColumn] = field(default_factory=list[TableColumn])
    rows: list[TableRow] = field(default_factory=list[TableRow])
    header_rows: int = 0
    border_color: str = DEFAULT_BORDER_COLOR
    border_width: float = DEFAULT_BORDER_WIDTH
    cell_padding: float = DEFAULT_CELL_PADDING
    font_size: float = DEFAULT_FONT_SIZE
    text_color: str = DEFAULT_TEXT_COLOR
    header_fill: str | None = DEFAULT_HEADER_FILL
    author: str = ""
    layer: str = "tables"
    locked: bool = False
    z: int = 0
    group_id: str | None = None
    layout_slot: LayoutSlot = field(
        default_factory=LayoutSlot, init=False, repr=False, compare=False
    )
    """The cached layout (``LayoutSlot``); never saved, never compared."""

    @property
    def id(self) -> str:
        return self.table_id

    def touch(self) -> None:
        """The content is about to change: drop the cached layout (copies keep theirs).

        Every op that changes a table's cells, rows, columns or style calls it
        (``ops/table.py``). Moving a table needs no call: the layout is
        measured from the table's corner.
        """
        self.layout_slot = self.layout_slot.successor()

    @property
    def kind(self) -> ObjectKind:
        return self.KIND

    def copy(self) -> TableObject:
        """An independent copy: columns, rows, cells, blocks and runs (the layout slot shared)."""
        out = TableObject(
            table_id=self.table_id,
            x=self.x,
            y=self.y,
            columns=[TableColumn(c.id, c.width, c.align) for c in self.columns],
            rows=[row.copy() for row in self.rows],
            header_rows=self.header_rows,
            border_color=self.border_color,
            border_width=self.border_width,
            cell_padding=self.cell_padding,
            font_size=self.font_size,
            text_color=self.text_color,
            header_fill=self.header_fill,
            author=self.author,
            layer=self.layer,
            locked=self.locked,
            z=self.z,
            group_id=self.group_id,
        )
        out.layout_slot = self.layout_slot
        return out

    # ---- addressing

    def column(self, col_id: str) -> TableColumn | None:
        for column in self.columns:
            if column.id == col_id:
                return column
        return None

    def row(self, row_id: str) -> TableRow | None:
        for row in self.rows:
            if row.id == row_id:
                return row
        return None

    def row_index(self, row_id: str) -> int:
        """The index of row ``row_id``, or -1."""
        for index, row in enumerate(self.rows):
            if row.id == row_id:
                return index
        return -1

    def column_index(self, col_id: str) -> int:
        for index, column in enumerate(self.columns):
            if column.id == col_id:
                return index
        return -1

    def part_ids(self) -> set[str]:
        """Every row and column id (one namespace)."""
        return {row.id for row in self.rows} | {column.id for column in self.columns}

    def cell(self, row_id: str, col_id: str) -> TableCell:
        """The cell at ``(row_id, col_id)``; a blank one when the row holds none (not stored)."""
        row = self.row(row_id)
        if row is None:
            return _BLANK
        return row.cells.get(col_id, _BLANK)

    def is_header(self, row_index: int) -> bool:
        return row_index < self.header_rows

    # ---- the saved form

    def to_dict(self) -> dict[str, object]:
        return {
            **envelope_dict(self.table_id, self.KIND, z=self.z, group_id=self.group_id),
            "table_id": self.table_id,
            "x": self.x,
            "y": self.y,
            "columns": [column.to_dict() for column in self.columns],
            "rows": [row.to_dict() for row in self.rows],
            "header_rows": self.header_rows,
            "border_color": self.border_color,
            "border_width": self.border_width,
            "cell_padding": self.cell_padding,
            "font_size": self.font_size,
            "text_color": self.text_color,
            "header_fill": self.header_fill,
            "author": self.author,
            "layer": self.layer,
            "locked": self.locked,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> TableObject:
        table_id, z, group_id = parse_envelope(data, kind=cls.KIND, legacy_key="table_id")
        columns, rows = parse_grid(data.get("columns"), data.get("rows"))
        author = data.get("author", "")
        layer = data.get("layer", "tables")
        locked = data.get("locked", False)
        if not isinstance(author, str) or not isinstance(layer, str):
            raise ValueError("author/layer must be strings")
        if not isinstance(locked, bool):
            raise ValueError("locked must be a bool")
        return cls(
            table_id=table_id,
            x=check_number("x", data.get("x", 0.0)),
            y=check_number("y", data.get("y", 0.0)),
            columns=columns,
            rows=rows,
            header_rows=min(check_header_rows(data.get("header_rows", 0)), len(rows)),
            border_color=_check_border_color(data.get("border_color", DEFAULT_BORDER_COLOR)),
            border_width=check_border_width(data.get("border_width", DEFAULT_BORDER_WIDTH)),
            cell_padding=check_cell_padding(data.get("cell_padding", DEFAULT_CELL_PADDING)),
            font_size=check_font_size(data.get("font_size", DEFAULT_FONT_SIZE)),
            text_color=_check_text_color(data.get("text_color", DEFAULT_TEXT_COLOR)),
            header_fill=_check_header_fill(data.get("header_fill", DEFAULT_HEADER_FILL)),
            author=author,
            layer=layer or "tables",
            locked=locked,
            z=z,
            group_id=group_id,
        )


def _free_id(prefix: str, taken: set[str]) -> str:
    n = 1
    while f"{prefix}{n}" in taken:
        n += 1
    return f"{prefix}{n}"


def _blank_items(count: int, most: int) -> object:
    """``count`` empty rows or columns, or ``None`` when the count is out of range."""
    if not 0 < count <= most:
        return None
    blank: list[object] = [cast("dict[str, object]", {}) for _ in range(count)]
    return blank


def parse_columns(raw: object) -> list[TableColumn]:
    """Columns from wire or saved data: a count, or a list of ``{id?, width?, align?}``.

    A list item may also be a bare number (the width). A column with no id gets
    the first free ``c<n>``.
    """
    if isinstance(raw, int) and not isinstance(raw, bool):
        raw = _blank_items(raw, MAX_COLUMNS)
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"columns must be a list of 1 to {MAX_COLUMNS} columns (or a count)")
    items = cast("list[object]", raw)
    if len(items) > MAX_COLUMNS:
        raise ValueError(f"a table has at most {MAX_COLUMNS} columns")
    parsed: list[tuple[str | None, float, str]] = []
    taken: set[str] = set()
    for item in items:
        if isinstance(item, (int, float)) and not isinstance(item, bool):
            parsed.append((None, check_width(item), "left"))
            continue
        if not isinstance(item, Mapping):
            raise ValueError("each column must be an object {id?, width?, align?} or a width")
        entry = {str(k): v for k, v in cast("Mapping[object, object]", item).items()}
        unknown = sorted(set(entry) - {"id", "width", "align"})
        if unknown:
            raise ValueError(f"unknown column field(s) {', '.join(unknown)}")
        col_id = entry.get("id")
        if col_id is not None and col_id != "":
            col_id = check_part_id("column", col_id)
            if col_id in taken:
                raise ValueError(f"column id {col_id!r} is used twice")
            taken.add(col_id)
        else:
            col_id = None
        width = entry.get("width")
        align = entry.get("align")
        parsed.append(
            (
                col_id,
                DEFAULT_COLUMN_WIDTH if width is None else check_width(width),
                "left" if align is None else check_align(align),
            )
        )
    columns: list[TableColumn] = []
    for col_id, width, align in parsed:
        if col_id is None:
            col_id = _free_id("c", taken)
            taken.add(col_id)
        columns.append(TableColumn(id=col_id, width=width, align=align))
    return columns


def check_cell_count(rows: int, columns: int) -> None:
    """``ValueError`` when a table of ``rows`` x ``columns`` would hold more than ``MAX_CELLS``."""
    if rows * columns > MAX_CELLS:
        raise ValueError(
            f"a table holds at most {MAX_CELLS} cells (rows x columns); "
            f"{rows} x {columns} would be {rows * columns}"
        )


def put_cell(cells: dict[str, TableCell], col_id: str, cell: TableCell) -> None:
    """Store ``cell`` under ``col_id``; a blank cell is stored as no entry (one form in memory
    and on disk, so a table equals itself after a save and a load)."""
    if cell.is_blank():
        cells.pop(col_id, None)
    else:
        cells[col_id] = cell


def parse_cells(raw: object, columns: list[TableColumn]) -> dict[str, TableCell]:
    """A row's cells: ``{column id: cell}``, or a list of cells in column order."""
    if raw is None:
        return {}
    cells: dict[str, TableCell] = {}
    if isinstance(raw, list):
        items = cast("list[object]", raw)
        if len(items) > len(columns):
            raise ValueError(f"a row has {len(items)} cells for {len(columns)} columns")
        for column, item in zip(columns, items, strict=False):
            if item is not None:
                put_cell(cells, column.id, parse_cell(item))
        return cells
    if not isinstance(raw, Mapping):
        raise ValueError("cells must be an object {column id: cell} or a list of cells")
    known = {column.id for column in columns}
    for key, item in cast("Mapping[object, object]", raw).items():
        if not isinstance(key, str) or key not in known:
            raise ValueError(f"unknown column {key!r} in cells")
        put_cell(cells, key, parse_cell(item))
    return cells


def parse_grid(columns_raw: object, rows_raw: object) -> tuple[list[TableColumn], list[TableRow]]:
    """Columns and rows of a table from wire or saved data.

    ``rows`` is a count, or a list whose items are ``{id?, cells?}`` or a bare
    list of cells in column order. A row with no id gets the first free
    ``r<n>``. Row and column ids share one namespace.
    """
    columns = parse_columns(columns_raw)
    if isinstance(rows_raw, int) and not isinstance(rows_raw, bool):
        rows_raw = _blank_items(rows_raw, MAX_ROWS)
    if not isinstance(rows_raw, list) or not rows_raw:
        raise ValueError(f"rows must be a list of 1 to {MAX_ROWS} rows (or a count)")
    items = cast("list[object]", rows_raw)
    if len(items) > MAX_ROWS:
        raise ValueError(f"a table has at most {MAX_ROWS} rows")
    taken = {column.id for column in columns}
    parsed: list[tuple[str | None, dict[str, TableCell]]] = []
    for item in items:
        if isinstance(item, list):
            parsed.append((None, parse_cells(cast("list[object]", item), columns)))
            continue
        if not isinstance(item, Mapping):
            raise ValueError("each row must be an object {id?, cells?} or a list of cells")
        entry = {str(k): v for k, v in cast("Mapping[object, object]", item).items()}
        unknown = sorted(set(entry) - {"id", "cells"})
        if unknown:
            raise ValueError(f"unknown row field(s) {', '.join(unknown)}")
        row_id = entry.get("id")
        if row_id is not None and row_id != "":
            row_id = check_part_id("row", row_id)
            if row_id in taken:
                raise ValueError(f"id {row_id!r} is used twice (rows and columns share ids)")
            taken.add(row_id)
        else:
            row_id = None
        parsed.append((row_id, parse_cells(entry.get("cells"), columns)))
    rows: list[TableRow] = []
    for row_id, cells in parsed:
        if row_id is None:
            row_id = _free_id("r", taken)
            taken.add(row_id)
        rows.append(TableRow(id=row_id, cells=cells))
    return columns, rows


# ---------------------------------------------------------------- boxes, layout


def table_bbox(table: TableObject) -> BBox:
    """The table's box: its column widths by its laid-out row heights."""
    from apeSketch.tablelayout import cached_layout

    laid = cached_layout(table)
    return BBox.from_rect(table.x, table.y, laid.width, laid.height)


def table_drawn_bbox(table: TableObject) -> BBox:
    """The box grown by half the border, which is drawn centred on the edge."""
    pad = table.border_width / 2
    box = table_bbox(table)
    return BBox(box.min_x - pad, box.min_y - pad, box.max_x + pad, box.max_y + pad)


def layout_entry(table: TableObject) -> dict[str, object]:
    """The table's ``layout`` entry (``tablelayout.table_layout_entry``)."""
    from apeSketch.tablelayout import table_layout_entry

    return table_layout_entry(table)


# ---------------------------------------------------------------- drawing


def _grid_segments(table: TableObject, laid: Any) -> list[tuple[float, float, float, float]]:
    """Every border line as ``(x1, y1, x2, y2)``: the frame, then the inner lines."""
    x0, y0 = table.x, table.y
    x1, y1 = x0 + laid.width, y0 + laid.height
    out = [(x0 + off, y0, x0 + off, y1) for off in laid.col_x]
    out.extend((x0, y0 + off, x1, y0 + off) for off in laid.row_y)
    return out


def table_svg(table: TableObject, out: SvgOut) -> None:
    """Fills, then the grid, then each cell's text clipped to its cell."""
    from apeSketch.kinds.text import lines_svg
    from apeSketch.tablelayout import cached_layout, draw_cells

    laid = cached_layout(table)
    parts: list[str] = [f'<g data-table-id="{xml_escape(table.table_id)}">']
    cells = draw_cells(table, laid)
    for cell in cells:
        if cell.fill is not None:
            parts.append(
                f'<rect data-cell-fill="{xml_escape(cell.row_id)}/{xml_escape(cell.col_id)}" '
                f'x="{num(cell.x)}" y="{num(cell.y)}" width="{num(cell.width)}" '
                f'height="{num(cell.height)}" fill="{xml_escape(cell.fill)}"/>'
            )
    if table.border_width > 0:
        path = " ".join(
            f"M{num(ax)} {num(ay)}L{num(bx)} {num(by)}"
            for ax, ay, bx, by in _grid_segments(table, laid)
        )
        parts.append(
            f'<path data-table-grid="1" d="{path}" fill="none" '
            f'stroke="{xml_escape(table.border_color)}" stroke-width="{num(table.border_width)}" '
            'stroke-linecap="square"/>'
        )
    for cell in cells:
        body = lines_svg(cell.lines, out)
        if not body:
            continue
        clip = f"ape-clip-{out.take_clip()}"
        parts.append(
            f'<clipPath id="{clip}"><rect x="{num(cell.x)}" y="{num(cell.y)}" '
            f'width="{num(cell.width)}" height="{num(cell.height)}"/></clipPath>'
        )
        parts.append(
            f'<g data-cell="{xml_escape(cell.row_id)}/{xml_escape(cell.col_id)}" '
            f'clip-path="url(#{clip})">'
        )
        parts.extend(body)
        parts.append("</g>")
    parts.append("</g>")
    out.parts.extend(parts)


def table_pdf(table: TableObject, out: PdfOut) -> None:
    from apeSketch.kinds.text import lines_pdf
    from apeSketch.tablelayout import cached_layout, draw_cells

    pdf = out.pdf
    laid = cached_layout(table)
    cells = draw_cells(table, laid)
    for cell in cells:
        if cell.fill is not None:
            pdf.saveState()
            pdf.setFillColorRGB(*rgb(cell.fill))
            pdf.rect(cell.x, cell.y, cell.width, cell.height, stroke=0, fill=1)
            pdf.restoreState()
    if table.border_width > 0:
        pdf.saveState()
        pdf.setStrokeColorRGB(*rgb(table.border_color))
        pdf.setLineWidth(table.border_width)
        pdf.setLineCap(2)
        for ax, ay, bx, by in _grid_segments(table, laid):
            pdf.line(ax, ay, bx, by)
        pdf.restoreState()
    for cell in cells:
        if not cell.lines:
            continue
        pdf.saveState()
        clip = pdf.beginPath()
        clip.rect(cell.x, cell.y, cell.width, cell.height)
        pdf.clipPath(clip, stroke=0, fill=0)
        lines_pdf(cell.lines, pdf)
        pdf.restoreState()


# ---------------------------------------------------------------- agents


def table_summary(table: TableObject, layout: Mapping[str, Any]) -> dict[str, Any]:
    """Columns, rows with each cell's plain text, the style, and the measured box.

    ``rows[i].cells`` maps every column id to the cell's text (``""`` for a blank
    cell); a cell with a fill is ``{"text", "fill"}``. ``rows[i].height`` is the
    laid-out row height. Address a cell with ``(row id, column id)``.
    """
    heights: list[Any] = list(layout.get("row_heights") or [])
    rows: list[dict[str, Any]] = []
    for index, row in enumerate(table.rows):
        cells: dict[str, Any] = {}
        for column in table.columns:
            cell = row.cells.get(column.id, _BLANK)
            text = cell.plain()
            cells[column.id] = text if cell.fill is None else {"text": text, "fill": cell.fill}
        entry: dict[str, Any] = {"id": row.id, "cells": cells}
        if index < len(heights):
            entry["height"] = heights[index]
        rows.append(entry)
    out: dict[str, Any] = {
        "box": layout.get("bbox"),
        "columns": [column.to_dict() for column in table.columns],
        "rows": rows,
        "header_rows": table.header_rows,
        "border_color": table.border_color,
        "border_width": table.border_width,
        "cell_padding": table.cell_padding,
        "font_size": table.font_size,
        "text_color": table.text_color,
        "header_fill": table.header_fill,
        "overflow": layout.get("overflow"),
    }
    if "missing" in layout:
        out["missing"] = layout["missing"]
    return out


def table_text(table: TableObject) -> str:
    """Every cell's plain text: cells of a row joined by tabs, rows by newlines."""
    return "\n".join(
        "\t".join(row.cells.get(column.id, _BLANK).plain() for column in table.columns)
        for row in table.rows
    )


# ---------------------------------------------------------------- rolling parts back


def _restore_row(table: TableObject, before: TableObject, row_id: str) -> None:
    was, at = before.row(row_id), table.row_index(row_id)
    if was is None:
        if at < 0:
            return
        if len(table.rows) <= 1:
            raise ValueError(f"row {row_id!r} is the table's last row")
        del table.rows[at]
        if at < table.header_rows:
            table.header_rows -= 1
        return
    known = {column.id for column in table.columns}
    cells = {cid: cell.copy() for cid, cell in was.cells.items() if cid in known}
    if at >= 0:
        table.rows[at].cells = cells
        return
    # Where it was: in front of the first row that followed it and is still there.
    at = len(table.rows)
    for later in before.rows[before.row_index(row_id) + 1 :]:
        found = table.row_index(later.id)
        if found >= 0:
            at = found
            break
    table.rows.insert(at, TableRow(id=row_id, cells=cells))
    if before.row_index(row_id) < before.header_rows and at <= table.header_rows:
        table.header_rows += 1


def _restore_column(table: TableObject, before: TableObject, col_id: str) -> None:
    was, at = before.column(col_id), table.column_index(col_id)
    if was is None:
        if at < 0:
            return
        if len(table.columns) <= 1:
            raise ValueError(f"column {col_id!r} is the table's last column")
        del table.columns[at]
        for row in table.rows:
            row.cells.pop(col_id, None)
        return
    if at >= 0:
        table.columns[at].width, table.columns[at].align = was.width, was.align
    else:
        at = len(table.columns)
        for later in before.columns[before.column_index(col_id) + 1 :]:
            found = table.column_index(later.id)
            if found >= 0:
                at = found
                break
        table.columns.insert(at, TableColumn(col_id, was.width, was.align))
    for row in table.rows:
        if before.row(row.id) is not None:
            put_cell(row.cells, col_id, before.cell(row.id, col_id).copy())


def table_restore_parts(table: TableObject, before: TableObject, parts: tuple[str, ...]) -> None:
    """Put the named parts of ``table`` back as ``before`` has them (``KindSpec.restore_parts``).

    ``parts`` are the part names of ``ops/table.py`` without the table id: a
    row or column id (the row or column comes back where it was, or goes),
    ``<row>/<col>`` (that cell), ``<col>/@`` (the column's width and
    alignment) and ``@`` (the style). Rows and columns first, then cells,
    then settings; every other part of ``table`` is left as it is.
    ``ValueError`` when a part cannot be put back (the table's last row).
    """
    whole = [part for part in parts if "/" not in part and part != SETTINGS_PART]
    for name in whole:
        if before.column(name) is not None or table.column(name) is not None:
            _restore_column(table, before, name)
        else:
            _restore_row(table, before, name)
    for part in parts:
        owner, _, inner = part.partition("/")
        if not inner or owner == SETTINGS_PART:
            continue
        if inner == SETTINGS_PART:
            was, now = before.column(owner), table.column(owner)
            if was is not None and now is not None:
                now.width, now.align = was.width, was.align
            continue
        row = table.row(owner)
        if row is not None and table.column(inner) is not None:
            put_cell(row.cells, inner, before.cell(owner, inner).copy())
    if SETTINGS_PART in parts:
        for name in STYLE_FIELDS:
            setattr(table, name, getattr(before, name))
    table.header_rows = min(table.header_rows, len(table.rows))
    table.touch()


TABLE = register_kind(
    KindSpec(
        name=TableObject.KIND,
        cls=TableObject,
        collection="tables",
        id_field="table_id",
        from_dict=TableObject.from_dict,
        bbox=table_bbox,
        drawn_bbox=table_drawn_bbox,
        svg=table_svg,
        pdf=table_pdf,
        summary=table_summary,
        search_text=table_text,
        layout=layout_entry,
        restore_parts=table_restore_parts,
    )
)
