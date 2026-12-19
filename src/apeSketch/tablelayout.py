"""Table layout: column offsets, row heights and where each cell's text is painted.

One rule, written twice: here (the snapshot ``layout``, the agent's ``box``,
SVG / PNG / PDF export) and ``host/static/kinds/table.js`` (the board).
``tests/fixtures/table_cases.json`` holds the two together
(``tests/test_tables.py`` runs both).

- A column is ``width`` wide; the table is the sum of its columns.
- A cell's text is laid out as a text box (``textlayout.layout_blocks``,
  spec appendix A) ``column width - 2 x cell_padding`` wide, with the table's
  ``font_size`` and ``text_color``; a header row's cells are bold by default.
- A row is as tall as its tallest cell: ``max(text height) + 2 x cell_padding``
  (text height is ``8 + line heights + 2 per block``, so a blank cell is one
  line of the table's font size).
- Text starts at the cell's top (``cell_padding`` below it) and is aligned
  in the column by the column's ``align``, each line in its block's width.
- Borders are centred on the cell edges; a cell's fill (its own, else the
  header fill in a header row) covers the whole cell.

This module sits above ``textlayout``; ``kinds/table.py`` imports it only when
one of its functions runs.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field

from apeSketch import mathrender
from apeSketch.kinds.table import TableCell, TableObject
from apeSketch.textlayout import (
    DEFAULT_COLOR,
    DrawnLine,
    TextLayout,
    layout_blocks,
    place_lines,
)

_BLANK = TableCell()


@dataclass(frozen=True, slots=True)
class TableLayout:
    """A table's measured grid.

    ``col_x`` are the offsets of the column edges from the table's ``x``
    (``len(columns) + 1`` of them, the last is the width); ``row_y`` those of
    the row edges from its ``y`` (the last is the height). ``cells`` maps
    ``(row id, column id)`` to the cell's text layout, for every cell.

    ``style`` and ``sources`` say what each cell was laid out from (its
    blocks, text width and header flag), so a later layout of the changed
    table lays out again only the cells that differ (``layout_table``'s
    ``reuse``).
    """

    col_x: tuple[float, ...]
    row_y: tuple[float, ...]
    cells: Mapping[tuple[str, str], TextLayout]
    style: tuple[object, ...] = ()
    sources: Mapping[tuple[str, str], tuple[object, float, bool]] = field(
        default_factory=dict[tuple[str, str], tuple[object, float, bool]],
        compare=False,
        repr=False,
    )

    @property
    def width(self) -> float:
        return self.col_x[-1]

    @property
    def height(self) -> float:
        return self.row_y[-1]

    @property
    def row_heights(self) -> tuple[float, ...]:
        return tuple(b - a for a, b in zip(self.row_y, self.row_y[1:], strict=False))

    @property
    def missing(self) -> tuple[str, ...]:
        """Characters in neither shipped font, over every cell."""
        seen: dict[str, None] = {}
        for layout in self.cells.values():
            seen.update(dict.fromkeys(layout.missing))
        return tuple(seen)


def cell_text_width(table: TableObject, column_width: float) -> float:
    """The width a cell's text box gets in a column ``column_width`` wide."""
    return column_width - 2 * table.cell_padding


def layout_cell(
    table: TableObject, cell: TableCell, column_width: float, header: bool
) -> TextLayout:
    """One cell's text, wrapped in its column (bold by default in a header row)."""
    return layout_blocks(
        cell.blocks,
        width=cell_text_width(table, column_width),
        font_size=table.font_size,
        bold=header,
        italic=False,
        color=table.text_color or DEFAULT_COLOR,
    )


def layout_table(table: TableObject, reuse: TableLayout | None = None) -> TableLayout:
    """Measure ``table``: every cell laid out, every row as tall as its tallest cell.

    With ``reuse`` (an earlier layout of this table), a cell whose blocks,
    text width, header flag and table font are what they were takes its old
    text layout instead of being laid out again: after one ``set_cell`` on a
    full table, one cell is measured, not ten thousand. The result is the
    same either way.
    """
    # A passing math failure (mathrender.generation) lays every cell out again.
    style: tuple[object, ...] = (
        table.font_size,
        table.text_color or DEFAULT_COLOR,
        mathrender.generation(),
    )
    old = reuse.sources if reuse is not None and reuse.style == style else None
    col_x = [0.0]
    for column in table.columns:
        col_x.append(col_x[-1] + column.width)
    row_y = [0.0]
    cells: dict[tuple[str, str], TextLayout] = {}
    sources: dict[tuple[str, str], tuple[object, float, bool]] = {}
    for index, row in enumerate(table.rows):
        header = table.is_header(index)
        tallest = 0.0
        for column in table.columns:
            key = (row.id, column.id)
            cell = row.cells.get(column.id, _BLANK)
            width = cell_text_width(table, column.width)
            hit = old.get(key) if old is not None else None
            if (
                reuse is not None
                and hit is not None
                and hit[1] == width
                and hit[2] == header
                and (hit[0] is cell.blocks or hit[0] == cell.blocks)
            ):
                laid = reuse.cells[key]
            else:
                laid = layout_cell(table, cell, column.width, header)
            cells[key] = laid
            sources[key] = (cell.blocks, width, header)
            tallest = max(tallest, laid.text_height)
        row_y.append(row_y[-1] + tallest + 2 * table.cell_padding)
    return TableLayout(
        col_x=tuple(col_x), row_y=tuple(row_y), cells=cells, style=style, sources=sources
    )


def _layout_key(table: TableObject) -> tuple[object, ...]:
    """What a layout depends on besides the cells' text, compared on every cache hit.

    Cheap to build, so a change that missed ``TableObject.touch`` to the
    style, the column widths or the rows and columns themselves still lays
    the table out again. The cells' text is what ``touch`` alone covers.
    """
    return (
        mathrender.generation(),  # a cell laid out during a passing math failure
        table.font_size,
        table.cell_padding,
        table.text_color,
        table.header_rows,
        tuple((column.id, column.width) for column in table.columns),
        tuple(row.id for row in table.rows),
    )


def cached_layout(table: TableObject) -> TableLayout:
    """``layout_table(table)``, kept until the table changes (``kinds.table.LayoutSlot``).

    Everything that needs a table's grid goes through here: its box (and so
    every connector bound to it), the snapshot ``layout`` map, the SVG and PDF
    export. A table of ``MAX_CELLS`` long cells takes about a second to lay
    out; without the cache that second was paid by every snapshot and by every
    op on the page that routed a bound connector. After a change, the cells
    that did not change keep their text layout (``LayoutSlot.previous``).
    """
    slot = table.layout_slot
    key = _layout_key(table)
    entry = slot.entry  # one read: a snapshot may lay out a copy on another thread
    if entry is not None and entry[0] == key and isinstance(entry[1], TableLayout):
        return entry[1]
    before: object = entry[1] if entry is not None else slot.previous
    laid = layout_table(table, before if isinstance(before, TableLayout) else None)
    slot.entry = (key, laid)
    return laid


@dataclass(frozen=True, slots=True)
class DrawnCell:
    """One cell as it is painted: its rectangle, its fill and its text lines (page space)."""

    row_id: str
    col_id: str
    row: int
    col: int
    x: float
    y: float
    width: float
    height: float
    fill: str | None
    header: bool
    lines: tuple[DrawnLine, ...]


def draw_cells(table: TableObject, laid: TableLayout | None = None) -> list[DrawnCell]:
    """Every cell of ``table``, row by row, as the board paints it."""
    if laid is None:
        laid = cached_layout(table)
    pad = table.cell_padding
    out: list[DrawnCell] = []
    for r, row in enumerate(table.rows):
        header = table.is_header(r)
        top = table.y + laid.row_y[r]
        height = laid.row_y[r + 1] - laid.row_y[r]
        for c, column in enumerate(table.columns):
            cell = row.cells.get(column.id, _BLANK)
            left = table.x + laid.col_x[c]
            fill = cell.fill if cell.fill is not None else (table.header_fill if header else None)
            lines = place_lines(
                laid.cells[(row.id, column.id)],
                left=left + pad,
                top=top + pad,
                bottom=top + height,
                box_size=table.font_size,
                color=table.text_color or DEFAULT_COLOR,
                align=column.align,
            )
            out.append(
                DrawnCell(
                    row_id=row.id,
                    col_id=column.id,
                    row=r,
                    col=c,
                    x=left,
                    y=top,
                    width=column.width,
                    height=height,
                    fill=fill,
                    header=header,
                    lines=tuple(lines),
                )
            )
    return out


def table_layout_entry(table: TableObject) -> dict[str, object]:
    """One table's entry in the snapshot ``layout`` map.

    ``bbox`` is the table's box. ``col_x`` and ``row_y`` are the edges of its
    columns and rows as offsets from the box's corner, ``row_heights`` the row
    heights. ``overflow`` is true when some word is wider than its column (the
    board clips it at the cell's edge).
    """
    laid = cached_layout(table)
    room = {column.id: cell_text_width(table, column.width) + 1e-9 for column in table.columns}
    overflow = False
    for (_row_id, col_id), layout in laid.cells.items():
        if layout.text_width > room.get(col_id, math.inf):
            overflow = True
            break
    entry: dict[str, object] = {
        "bbox": {"x": table.x, "y": table.y, "width": laid.width, "height": laid.height},
        "col_x": list(laid.col_x),
        "row_y": list(laid.row_y),
        "row_heights": list(laid.row_heights),
        "overflow": overflow,
    }
    missing = laid.missing
    if missing:
        entry["missing"] = [f"U+{ord(ch):04X}" for ch in missing]
    return entry
