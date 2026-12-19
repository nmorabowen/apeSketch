"""Table ops (spec item 13): make a table, write a cell, insert and delete rows and columns.

Moving, erasing, locking, grouping, framing and restacking a table are the
generic ops (``ops/structure.py``); these are the ops on what is inside it.

**Addressing.** A cell is ``(row_id, col_id)``, never an index: ids stay with
their row and column when others are inserted or deleted around them
(``kinds/table.py``). ``insert_row`` / ``insert_column`` say where with
``before`` (the id of the row or column the new one goes in front of; absent
or ``null`` appends).

**Several writers on one table (ADR 0016 §9).** A table is one object for the
lock and for ``allow_foreign``, but not for staleness: the ops here change it
*in part* (``Footprint.within``) and name the parts with part ids
(``ops._base.part_id``), which the journal records and the rebase check reads:

==================  ==================================  ============================
op                  writes                              reads
==================  ==================================  ============================
``set_cell``        ``T/row/col``
``insert_row``      ``T/row``                           ``T/before``; ``T/col`` of
                                                        every cell it fills
``delete_row``      ``T/row``
``insert_column``   ``T/col``                           ``T/before``; ``T/row`` of
                                                        every cell it fills
``delete_column``   ``T/col`` and ``T/row/col`` of
                    every row
``set_column``      ``T/col/@``
``set_table_style`` ``T/@``
==================  ==================================  ============================

Parts nest (``History.last_touched``): a write to a part conflicts with a
write to what holds it and to what is inside it, and a read conflicts with a
write to the part or to what holds it. So, for two batches read at one
revision:

- two cells: both commit (``T/r1/c1`` and ``T/r2/c1`` hold nothing of each other);
- a cell and its row's deletion: the second is ``STALE`` (``T/r`` holds ``T/r/c``);
- a cell and its column's deletion: ``STALE`` (the deletion writes every
  ``T/row/col`` of the column);
- an inserted row and a cell edit anywhere: both commit;
- two inserted rows, even ``before`` the same row: both commit (a read never
  conflicts with a read); the later one lands nearer the anchor;
- a row inserted ``before`` a row that was deleted meanwhile: ``STALE``;
- a column's width and a cell in it: both commit (``T/c/@`` is beside ``T/r/c``);
- anything in the table and an op on the whole table (``move``, ``erase``,
  ``set_lock``, ``reorder``): ``STALE``, as for any object changed twice.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, ClassVar, Final, cast

from apeSketch.errors import DocumentError
from apeSketch.kinds import table as table_kind
from apeSketch.kinds.table import TableCell, TableColumn, TableObject, TableRow
from apeSketch.ops._base import (
    Footprint,
    part_id,
    register,
    require_id,
    require_new_id,
    require_str,
)
from apeSketch.types import Page


class _Unset:
    """Marks a fill the op leaves alone (``None`` means "no fill")."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "UNSET"


UNSET: Final = _Unset()

Fill = str | None | _Unset


def _checked(check: Callable[..., Any], *args: Any) -> Any:
    """``check(*args)``, its ``ValueError`` as a ``DocumentError``."""
    try:
        return check(*args)
    except ValueError as exc:
        raise DocumentError(str(exc)) from exc


def _table(page: Page, table_id: str) -> TableObject:
    """The table ``table_id``, to change: its cached layout is dropped (``TableObject.touch``).

    A locked one is refused before any op here runs (``Document._refuse_locked``,
    through ``Footprint.within``). Every op here that changes a table gets it
    from this function, so none can leave a stale layout behind.
    """
    found = page.tables.get(table_id)
    if found is None:
        raise DocumentError(f"unknown table {table_id!r}")
    found.touch()
    return found


def _refuse_cells(rows: int, columns: int) -> None:
    """Refuse a table of more than ``MAX_CELLS`` cells (``kinds/table.py``)."""
    _checked(table_kind.check_cell_count, rows, columns)


def _row(table: TableObject, row_id: str) -> TableRow:
    row = table.row(row_id)
    if row is None:
        raise DocumentError(f"table {table.table_id!r} has no row {row_id!r}")
    return row


def _column(table: TableObject, col_id: str) -> TableColumn:
    column = table.column(col_id)
    if column is None:
        raise DocumentError(f"table {table.table_id!r} has no column {col_id!r}")
    return column


def _cell_wire(raw: object) -> dict[str, Any]:
    """A cell as the ops carry it: ``{"blocks": [...]}`` and ``"fill"`` when it has one."""
    return cast("dict[str, Any]", _checked(table_kind.parse_cell, raw).to_dict())


def _cells_wire(raw: object, what: str) -> dict[str, dict[str, Any]]:
    """``{id: cell}`` of an insert op, each cell in its wire form; the ids checked."""
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        raise DocumentError(f"cells must be an object {{{what} id: cell}}")
    out: dict[str, dict[str, Any]] = {}
    for key, item in cast("Mapping[object, object]", raw).items():
        out[_checked(table_kind.check_part_id, what, key)] = _cell_wire(item)
    return out


def _optional_id(what: str, value: object) -> str | None:
    if value is None:
        return None
    return cast("str", _checked(table_kind.check_part_id, what, value))


def _blocks_wire(data: Mapping[str, Any]) -> tuple[dict[str, Any], ...] | None:
    """The ``blocks`` an op sets, from its ``blocks`` or ``content``; ``None`` with neither."""
    if data.get("blocks") is None and data.get("content") is None:
        return None
    cell = {key: data[key] for key in ("content", "blocks") if data.get(key) is not None}
    return tuple(_cell_wire(cell)["blocks"])


def _style_from(data: Mapping[str, Any], defaults: Mapping[str, Any]) -> dict[str, Any]:
    """The style fields of ``data`` (``defaults`` for the absent ones), each checked."""
    out: dict[str, Any] = {}
    for name in table_kind.STYLE_FIELDS:
        value: object = data[name] if name in data else defaults[name]
        out[name] = _checked(table_kind.STYLE_CHECKS[name], value)
    return out


_STYLE_DEFAULTS: dict[str, Any] = {
    "border_color": table_kind.DEFAULT_BORDER_COLOR,
    "border_width": table_kind.DEFAULT_BORDER_WIDTH,
    "cell_padding": table_kind.DEFAULT_CELL_PADDING,
    "font_size": table_kind.DEFAULT_FONT_SIZE,
    "text_color": table_kind.DEFAULT_TEXT_COLOR,
    "header_fill": table_kind.DEFAULT_HEADER_FILL,
    "header_rows": 0,
}


@register
@dataclass(frozen=True, slots=True)
class AddTable:
    """Place a table on top of the z-order.

    ``columns`` is a count or a list of ``{id?, width?, align?}`` (or bare
    widths); ``rows`` a count or a list of ``{id?, cells?}`` (or bare lists of
    cells in column order). A cell is a string or ``{content?, blocks?,
    fill?}``. Rows and columns with no id are numbered ``r1``, ``c1``, ...; the
    op the host broadcasts names them all.
    """

    kind: ClassVar[str] = "add_table"
    footprint: ClassVar[Footprint] = Footprint(creates="table_id")

    table_id: str
    columns: tuple[dict[str, Any], ...]
    rows: tuple[dict[str, Any], ...]
    x: float = 0.0
    y: float = 0.0
    header_rows: int = 0
    border_color: str = table_kind.DEFAULT_BORDER_COLOR
    border_width: float = table_kind.DEFAULT_BORDER_WIDTH
    cell_padding: float = table_kind.DEFAULT_CELL_PADDING
    font_size: float = table_kind.DEFAULT_FONT_SIZE
    text_color: str = table_kind.DEFAULT_TEXT_COLOR
    header_fill: str | None = table_kind.DEFAULT_HEADER_FILL
    author: str = ""
    layer: str = "tables"
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "table_id", _checked(table_kind.check_table_id, self.table_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        object.__setattr__(self, "layer", self.layer.strip() or "tables")
        columns, rows = _checked(table_kind.parse_grid, list(self.columns), list(self.rows))
        _refuse_cells(len(rows), len(columns))
        for part in (*columns, *rows):
            require_new_id("part id", part.id)
        object.__setattr__(self, "columns", tuple(c.to_dict() for c in columns))
        object.__setattr__(self, "rows", tuple(r.to_dict() for r in rows))
        object.__setattr__(self, "x", _checked(table_kind.check_number, "x", self.x))
        object.__setattr__(self, "y", _checked(table_kind.check_number, "y", self.y))
        style = _style_from({name: getattr(self, name) for name in table_kind.STYLE_FIELDS}, {})
        for name, value in style.items():
            object.__setattr__(self, name, value)
        object.__setattr__(self, "header_rows", min(self.header_rows, len(rows)))

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.kind,
            "table_id": self.table_id,
            "x": self.x,
            "y": self.y,
            "columns": [dict(column) for column in self.columns],
            "rows": [dict(row) for row in self.rows],
            "header_rows": self.header_rows,
            "border_color": self.border_color,
            "border_width": self.border_width,
            "cell_padding": self.cell_padding,
            "font_size": self.font_size,
            "text_color": self.text_color,
            "header_fill": self.header_fill,
            "author": self.author,
            "layer": self.layer,
            "page_id": self.page_id,
        }

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> AddTable:
        columns, rows = _checked(table_kind.parse_grid, data.get("columns"), data.get("rows"))
        _refuse_cells(len(rows), len(columns))
        author = data.get("author", "")
        layer = data.get("layer", "tables")
        if not isinstance(author, str) or not isinstance(layer, str):
            raise DocumentError("author/layer must be strings")
        style = _style_from(data, _STYLE_DEFAULTS)
        return cls(
            table_id=require_str(data, "table_id"),
            columns=tuple(c.to_dict() for c in columns),
            rows=tuple(r.to_dict() for r in rows),
            x=_checked(table_kind.check_number, "x", data.get("x", 0.0)),
            y=_checked(table_kind.check_number, "y", data.get("y", 0.0)),
            author=author,
            layer=layer,
            page_id=page_id,
            **style,
        )

    def apply(self, page: Page) -> None:
        columns, rows = table_kind.parse_grid(list(self.columns), list(self.rows))
        page.add(
            TableObject(
                table_id=self.table_id,
                x=self.x,
                y=self.y,
                columns=columns,
                rows=rows,
                header_rows=self.header_rows,
                border_color=self.border_color,
                border_width=self.border_width,
                cell_padding=self.cell_padding,
                font_size=self.font_size,
                text_color=self.text_color,
                header_fill=self.header_fill,
                author=self.author,
                layer=self.layer,
            )
        )


@register
@dataclass(frozen=True, slots=True)
class SetCell:
    """Write one cell: its text (``blocks``, or plain ``content``) and/or its ``fill``.

    Absent fields stay; ``fill: null`` clears the fill.
    """

    kind: ClassVar[str] = "set_cell"
    footprint: ClassVar[Footprint] = Footprint(within=("table_id",), refs=("row_id", "col_id"))

    table_id: str
    row_id: str
    col_id: str
    blocks: tuple[dict[str, Any], ...] | None = None
    fill: Fill = UNSET
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "table_id", require_id("table_id", self.table_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        _checked(table_kind.check_part_id, "row", self.row_id)
        _checked(table_kind.check_part_id, "column", self.col_id)
        if self.blocks is None and isinstance(self.fill, _Unset):
            raise DocumentError("set_cell needs content, blocks or fill")
        if self.blocks is not None:
            object.__setattr__(
                self, "blocks", tuple(_cell_wire({"blocks": list(self.blocks)})["blocks"])
            )
        if not isinstance(self.fill, _Unset):
            object.__setattr__(self, "fill", _checked(table_kind.check_fill, "fill", self.fill))

    def expand(self, page: Page) -> tuple[str, ...]:
        del page
        return (part_id(self.table_id, self.row_id, self.col_id),)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "op": self.kind,
            "table_id": self.table_id,
            "row_id": self.row_id,
            "col_id": self.col_id,
            "page_id": self.page_id,
        }
        if self.blocks is not None:
            payload["blocks"] = list(self.blocks)
        if not isinstance(self.fill, _Unset):
            payload["fill"] = self.fill
        return payload

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> SetCell:
        content = data.get("content")
        if content is not None and not isinstance(content, str):
            raise DocumentError("content must be a string")
        return cls(
            table_id=require_str(data, "table_id"),
            row_id=require_str(data, "row_id"),
            col_id=require_str(data, "col_id"),
            blocks=_blocks_wire(data),
            fill=data["fill"] if "fill" in data else UNSET,
            page_id=page_id,
        )

    def apply(self, page: Page) -> None:
        table = _table(page, self.table_id)
        row = _row(table, self.row_id)
        _column(table, self.col_id)
        old = row.cells.get(self.col_id)
        cell = old if old is not None else TableCell()
        if self.blocks is not None:
            cell.blocks = table_kind.parse_cell({"blocks": list(self.blocks)}).blocks
        if not isinstance(self.fill, _Unset):
            cell.fill = self.fill
        table_kind.put_cell(row.cells, self.col_id, cell)


@register
@dataclass(frozen=True, slots=True)
class InsertRow:
    """Add a row in front of row ``before`` (at the end without it), with optional cells.

    ``row_id`` is yours to choose (unique among the table's rows and columns);
    in a batch ``""`` has the host assign one. Inside the header the header
    grows by the new row.
    """

    kind: ClassVar[str] = "insert_row"
    footprint: ClassVar[Footprint] = Footprint(
        assigns="row_id", within=("table_id",), refs=("before",)
    )

    table_id: str
    row_id: str
    before: str | None = None
    cells: dict[str, dict[str, Any]] = field(default_factory=dict[str, dict[str, Any]])
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "table_id", require_id("table_id", self.table_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        _checked(table_kind.check_part_id, "row", self.row_id)
        require_new_id("row_id", self.row_id)
        object.__setattr__(self, "before", _optional_id("row", self.before))
        object.__setattr__(self, "cells", _cells_wire(self.cells, "column"))

    def expand(self, page: Page) -> tuple[str, ...]:
        del page
        return (part_id(self.table_id, self.row_id),)

    def reads(self, page: Page) -> tuple[str, ...]:
        del page
        anchor = () if self.before is None else (part_id(self.table_id, self.before),)
        return (*anchor, *(part_id(self.table_id, col_id) for col_id in self.cells))

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "op": self.kind,
            "table_id": self.table_id,
            "row_id": self.row_id,
            "cells": {col_id: dict(cell) for col_id, cell in self.cells.items()},
            "page_id": self.page_id,
        }
        if self.before is not None:
            payload["before"] = self.before
        return payload

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> InsertRow:
        return cls(
            table_id=require_str(data, "table_id"),
            row_id=require_str(data, "row_id"),
            before=data.get("before"),
            cells=_cells_wire(data.get("cells"), "column"),
            page_id=page_id,
        )

    def apply(self, page: Page) -> None:
        table = _table(page, self.table_id)
        if self.row_id in table.part_ids():
            raise DocumentError(
                f"table {self.table_id!r} already has a row or column {self.row_id!r}"
            )
        if len(table.rows) >= table_kind.MAX_ROWS:
            raise DocumentError(f"a table has at most {table_kind.MAX_ROWS} rows")
        _refuse_cells(len(table.rows) + 1, len(table.columns))
        at = len(table.rows)
        if self.before is not None:
            at = table.row_index(self.before)
            if at < 0:
                raise DocumentError(f"table {self.table_id!r} has no row {self.before!r}")
        cells: dict[str, TableCell] = {}
        for col_id, cell in self.cells.items():
            _column(table, col_id)
            table_kind.put_cell(cells, col_id, table_kind.parse_cell(cell))
        table.rows.insert(at, TableRow(id=self.row_id, cells=cells))
        if at < table.header_rows:
            table.header_rows += 1


@register
@dataclass(frozen=True, slots=True)
class DeleteRow:
    """Remove a row and its cells. A table keeps at least one row (erase the table instead)."""

    kind: ClassVar[str] = "delete_row"
    footprint: ClassVar[Footprint] = Footprint(within=("table_id",), refs=("row_id",))

    table_id: str
    row_id: str
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "table_id", require_id("table_id", self.table_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        _checked(table_kind.check_part_id, "row", self.row_id)

    def expand(self, page: Page) -> tuple[str, ...]:
        del page
        return (part_id(self.table_id, self.row_id),)

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.kind,
            "table_id": self.table_id,
            "row_id": self.row_id,
            "page_id": self.page_id,
        }

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> DeleteRow:
        return cls(
            table_id=require_str(data, "table_id"),
            row_id=require_str(data, "row_id"),
            page_id=page_id,
        )

    def apply(self, page: Page) -> None:
        table = _table(page, self.table_id)
        at = table.row_index(self.row_id)
        if at < 0:
            raise DocumentError(f"table {self.table_id!r} has no row {self.row_id!r}")
        if len(table.rows) <= 1:
            raise DocumentError("a table keeps at least one row (erase the table instead)")
        del table.rows[at]
        if at < table.header_rows:
            table.header_rows -= 1


@register
@dataclass(frozen=True, slots=True)
class InsertColumn:
    """Add a column in front of column ``before`` (at the end without it).

    ``cells`` maps row ids to the new column's cells. ``col_id`` is yours to
    choose; in a batch ``""`` has the host assign one.
    """

    kind: ClassVar[str] = "insert_column"
    footprint: ClassVar[Footprint] = Footprint(
        assigns="col_id", within=("table_id",), refs=("before",)
    )

    table_id: str
    col_id: str
    before: str | None = None
    width: float = table_kind.DEFAULT_COLUMN_WIDTH
    align: str = "left"
    cells: dict[str, dict[str, Any]] = field(default_factory=dict[str, dict[str, Any]])
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "table_id", require_id("table_id", self.table_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        _checked(table_kind.check_part_id, "column", self.col_id)
        require_new_id("col_id", self.col_id)
        object.__setattr__(self, "before", _optional_id("column", self.before))
        object.__setattr__(self, "width", _checked(table_kind.check_width, self.width))
        _checked(table_kind.check_align, self.align)
        object.__setattr__(self, "cells", _cells_wire(self.cells, "row"))

    def expand(self, page: Page) -> tuple[str, ...]:
        del page
        return (part_id(self.table_id, self.col_id),)

    def reads(self, page: Page) -> tuple[str, ...]:
        del page
        anchor = () if self.before is None else (part_id(self.table_id, self.before),)
        return (*anchor, *(part_id(self.table_id, row_id) for row_id in self.cells))

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "op": self.kind,
            "table_id": self.table_id,
            "col_id": self.col_id,
            "width": self.width,
            "align": self.align,
            "cells": {row_id: dict(cell) for row_id, cell in self.cells.items()},
            "page_id": self.page_id,
        }
        if self.before is not None:
            payload["before"] = self.before
        return payload

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> InsertColumn:
        width = data.get("width")
        align = data.get("align")
        return cls(
            table_id=require_str(data, "table_id"),
            col_id=require_str(data, "col_id"),
            before=data.get("before"),
            width=table_kind.DEFAULT_COLUMN_WIDTH if width is None else width,
            align="left" if align is None else align,
            cells=_cells_wire(data.get("cells"), "row"),
            page_id=page_id,
        )

    def apply(self, page: Page) -> None:
        table = _table(page, self.table_id)
        if self.col_id in table.part_ids():
            raise DocumentError(
                f"table {self.table_id!r} already has a row or column {self.col_id!r}"
            )
        if len(table.columns) >= table_kind.MAX_COLUMNS:
            raise DocumentError(f"a table has at most {table_kind.MAX_COLUMNS} columns")
        _refuse_cells(len(table.rows), len(table.columns) + 1)
        at = len(table.columns)
        if self.before is not None:
            at = table.column_index(self.before)
            if at < 0:
                raise DocumentError(f"table {self.table_id!r} has no column {self.before!r}")
        filled: dict[str, TableCell] = {}
        for row_id, cell in self.cells.items():
            _row(table, row_id)
            filled[row_id] = table_kind.parse_cell(cell)
        table.columns.insert(at, TableColumn(id=self.col_id, width=self.width, align=self.align))
        for row in table.rows:
            cell = filled.get(row.id)
            if cell is not None:
                table_kind.put_cell(row.cells, self.col_id, cell)


@register
@dataclass(frozen=True, slots=True)
class DeleteColumn:
    """Remove a column and its cells; the columns after it shift left.

    A table keeps at least one column (erase the table instead).
    """

    kind: ClassVar[str] = "delete_column"
    footprint: ClassVar[Footprint] = Footprint(within=("table_id",), refs=("col_id",))

    table_id: str
    col_id: str
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "table_id", require_id("table_id", self.table_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        _checked(table_kind.check_part_id, "column", self.col_id)

    def expand(self, page: Page) -> tuple[str, ...]:
        """The column, and its cell in every row the table has now."""
        table = page.tables.get(self.table_id)
        rows = table.rows if table is not None else []
        return (
            part_id(self.table_id, self.col_id),
            *(part_id(self.table_id, row.id, self.col_id) for row in rows),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.kind,
            "table_id": self.table_id,
            "col_id": self.col_id,
            "page_id": self.page_id,
        }

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> DeleteColumn:
        return cls(
            table_id=require_str(data, "table_id"),
            col_id=require_str(data, "col_id"),
            page_id=page_id,
        )

    def apply(self, page: Page) -> None:
        table = _table(page, self.table_id)
        at = table.column_index(self.col_id)
        if at < 0:
            raise DocumentError(f"table {self.table_id!r} has no column {self.col_id!r}")
        if len(table.columns) <= 1:
            raise DocumentError("a table keeps at least one column (erase the table instead)")
        del table.columns[at]
        for row in table.rows:
            row.cells.pop(self.col_id, None)


@register
@dataclass(frozen=True, slots=True)
class SetColumn:
    """Change a column's ``width`` and/or ``align``. Absent fields stay."""

    kind: ClassVar[str] = "set_column"
    footprint: ClassVar[Footprint] = Footprint(within=("table_id",), refs=("col_id",))

    table_id: str
    col_id: str
    width: float | None = None
    align: str | None = None
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "table_id", require_id("table_id", self.table_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        _checked(table_kind.check_part_id, "column", self.col_id)
        if self.width is None and self.align is None:
            raise DocumentError("set_column needs width or align")
        if self.width is not None:
            object.__setattr__(self, "width", _checked(table_kind.check_width, self.width))
        if self.align is not None:
            _checked(table_kind.check_align, self.align)

    def expand(self, page: Page) -> tuple[str, ...]:
        del page
        return (part_id(self.table_id, self.col_id, table_kind.SETTINGS_PART),)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "op": self.kind,
            "table_id": self.table_id,
            "col_id": self.col_id,
            "page_id": self.page_id,
        }
        if self.width is not None:
            payload["width"] = self.width
        if self.align is not None:
            payload["align"] = self.align
        return payload

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> SetColumn:
        return cls(
            table_id=require_str(data, "table_id"),
            col_id=require_str(data, "col_id"),
            width=data.get("width"),
            align=data.get("align"),
            page_id=page_id,
        )

    def apply(self, page: Page) -> None:
        table = _table(page, self.table_id)
        column = _column(table, self.col_id)
        if self.width is not None:
            column.width = self.width
        if self.align is not None:
            column.align = self.align


@register
@dataclass(frozen=True, slots=True)
class SetTableStyle:
    """Change the table's style: borders, padding, font size, colours, the header.

    Absent fields stay; ``header_fill: null`` draws the header with no fill.
    ``header_rows`` above the number of rows means every row.
    """

    kind: ClassVar[str] = "set_table_style"
    footprint: ClassVar[Footprint] = Footprint(within=("table_id",))

    table_id: str
    border_color: str | None = None
    border_width: float | None = None
    cell_padding: float | None = None
    font_size: float | None = None
    text_color: str | None = None
    header_fill: Fill = UNSET
    header_rows: int | None = None
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "table_id", require_id("table_id", self.table_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        if not self._named():
            raise DocumentError("set_table_style needs at least one style field")
        for name in self._named():
            check = table_kind.STYLE_CHECKS[name]
            object.__setattr__(self, name, _checked(check, getattr(self, name)))

    def _named(self) -> list[str]:
        return [
            name
            for name in table_kind.STYLE_FIELDS
            if not (
                isinstance(getattr(self, name), _Unset)
                if name == "header_fill"
                else getattr(self, name) is None
            )
        ]

    def expand(self, page: Page) -> tuple[str, ...]:
        del page
        return (part_id(self.table_id, table_kind.SETTINGS_PART),)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "op": self.kind,
            "table_id": self.table_id,
            "page_id": self.page_id,
        }
        for name in self._named():
            payload[name] = getattr(self, name)
        return payload

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> SetTableStyle:
        return cls(
            table_id=require_str(data, "table_id"),
            border_color=data.get("border_color"),
            border_width=data.get("border_width"),
            cell_padding=data.get("cell_padding"),
            font_size=data.get("font_size"),
            text_color=data.get("text_color"),
            header_fill=data["header_fill"] if "header_fill" in data else UNSET,
            header_rows=data.get("header_rows"),
            page_id=page_id,
        )

    def apply(self, page: Page) -> None:
        table = _table(page, self.table_id)
        for name in self._named():
            setattr(table, name, getattr(self, name))
        table.header_rows = min(table.header_rows, len(table.rows))
