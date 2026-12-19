/**
 * The "table" kind on the board (spec item 13): a grid of cells, each a small
 * text box. Mirrors src/apeSketch/kinds/table.py (the object), tablelayout.py
 * (the layout rule below) and ops/table.py (the ops).
 *
 * Rows and columns have ids; a cell is (row id, column id), never an index,
 * so an op from another writer that inserts or deletes around a cell never
 * changes which cell an op here means.
 *
 * Nothing about the size is stored but the column widths: a row is as tall as
 * its tallest cell (the text wrapped by textwrap.js in the column width less
 * the padding, plus the padding). `layoutTable` and `placeCellLines` are that
 * rule; tests/fixtures/table_cases.json holds them to the Python side
 * (tests/test_tables.py runs both, this module under node).
 *
 * The table tool, cell editing and the table dock are in tabletool.js; this
 * module lays out, draws, hit-tests, mirrors the ops and builds their undo.
 */

import {
  INDENT_PX,
  MARKER_PX,
  blockMaxWidth,
  drawLineRuns,
  mathGeneration,
  measureContext,
  prepareTextContext,
  textFontCss,
  wrapBlockRuns,
} from "../textwrap.js";
import { inkWidth } from "./shape.js";

export const ALIGNS = Object.freeze(["left", "center", "right"]);
export const DEFAULT_COLUMN_WIDTH = 120;
export const MIN_COLUMN_WIDTH = 16;
export const MAX_ROWS = 1000;
export const MAX_COLUMNS = 200;
/** Rows x columns, at most (kinds/table.py MAX_CELLS): every cell is a text box to lay out. */
export const MAX_CELLS = 10000;

/** Whether one more row (`dr` 1) or column (`dc` 1) still fits under MAX_ROWS, MAX_COLUMNS, MAX_CELLS. */
export function canGrow(table, dr, dc) {
  const rows = table.rows.length + dr;
  const columns = table.columns.length + dc;
  return rows <= MAX_ROWS && columns <= MAX_COLUMNS && rows * columns <= MAX_CELLS;
}
export const TABLE_DEFAULTS = Object.freeze({
  header_rows: 0,
  border_color: "#111111",
  border_width: 1,
  cell_padding: 4,
  font_size: 16,
  text_color: "#111111",
  header_fill: "#e3ebe7",
});
export const STYLE_FIELDS = Object.freeze([
  "border_color",
  "border_width",
  "cell_padding",
  "font_size",
  "text_color",
  "header_fill",
  "header_rows",
]);
/** A row or column id (kinds/table.py PART_ID_RE). */
export const PART_ID_RE = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$/;

/** Text box padding (textlayout.BOX_PADDING): 4 px a side, inside the cell padding. */
const TEXT_PAD = 8;
const BLOCK_GAP = 2;
const MARKER_SCALE = 0.9;
const ALIGN_FACTOR = { left: 0, center: 0.5, right: 1 };

function clone(value) {
  return value == null ? value : JSON.parse(JSON.stringify(value));
}

function blankBlocks() {
  return [{ kind: "p", indent: 0, runs: [{ text: "" }] }];
}

function tablesOf(page) {
  return (page && page.tables) || {};
}

// ---------------------------------------------------------------- addressing

export function rowIndex(table, rowId) {
  return (table.rows || []).findIndex((row) => row.id === rowId);
}

export function columnIndex(table, colId) {
  return (table.columns || []).findIndex((column) => column.id === colId);
}

export function rowOf(table, rowId) {
  return (table.rows || []).find((row) => row.id === rowId) || null;
}

export function columnOf(table, colId) {
  return (table.columns || []).find((column) => column.id === colId) || null;
}

/** Every row and column id of the table (one namespace). */
export function partIds(table) {
  return new Set([...(table.rows || []).map((r) => r.id), ...(table.columns || []).map((c) => c.id)]);
}

/** The stored cell at (rowId, colId), or null (a blank cell is not stored). */
export function cellOf(table, rowId, colId) {
  const row = rowOf(table, rowId);
  return (row && row.cells && ownCell(row.cells, colId)) || null;
}

/** `cells[colId]` when it is the row's own entry (a saved column id may be "constructor"). */
function ownCell(cells, colId) {
  return Object.prototype.hasOwnProperty.call(cells, colId) ? cells[colId] : undefined;
}

/** The blocks of the cell at (rowId, colId): its own, or one empty paragraph. */
export function cellBlocks(table, rowId, colId) {
  const cell = cellOf(table, rowId, colId);
  return cell && Array.isArray(cell.blocks) && cell.blocks.length ? cell.blocks : blankBlocks();
}

function isBlank(cell) {
  if (!cell) return true;
  if (cell.fill != null) return false;
  return !(cell.blocks || []).some((block) => (block.runs || []).some((run) => run.text));
}

/** A cell from wire data: a string, or {content?, blocks?, fill?} (kinds/table.py parse_cell). */
export function cellFromWire(raw) {
  if (typeof raw === "string") raw = { content: raw };
  raw = raw || {};
  const blocks =
    Array.isArray(raw.blocks) && raw.blocks.length
      ? clone(raw.blocks)
      : String(raw.content || "")
          .split("\n")
          .map((line) => ({ kind: "p", indent: 0, runs: [{ text: line }] }));
  const cell = { blocks };
  if (raw.fill != null) cell.fill = raw.fill;
  return cell;
}

/** Store `cell` in `row` under `colId`; a blank cell is stored as no entry. */
function putCell(row, colId, cell) {
  if (!row.cells) row.cells = {};
  if (isBlank(cell)) delete row.cells[colId];
  else row.cells[colId] = cell;
}

/** A fresh row or column id no part of `table` has: "r" / "c" and a short random tail. */
export function newPartId(table, prefix) {
  const taken = table ? partIds(table) : new Set();
  for (;;) {
    const id = `${prefix}${Math.random().toString(36).slice(2, 8)}`;
    if (!taken.has(id)) return id;
  }
}

// ---------------------------------------------------------------- layout

/** What textwrap needs as the "box" of a cell's text: the table's text defaults. */
function cellDefaults(table, header) {
  return {
    font_size: table.font_size || TABLE_DEFAULTS.font_size,
    bold: !!header,
    italic: false,
    color: table.text_color || TABLE_DEFAULTS.text_color,
  };
}

function paddingOf(table) {
  return table.cell_padding == null ? TABLE_DEFAULTS.cell_padding : table.cell_padding;
}

/**
 * One cell's text wrapped in a column `columnWidth` wide (tablelayout.py
 * layout_cell): {blocks: [{block, maxWidth, lines}], textHeight}. The text
 * height is 8 + line heights + 2 per block, as for a text box.
 */
export function layoutCell(table, blocks, columnWidth, header, ctx = measureContext()) {
  const defaults = cellDefaults(table, header);
  const width = columnWidth - 2 * paddingOf(table);
  let textHeight = TEXT_PAD;
  const out = [];
  for (const block of blocks) {
    const maxWidth = blockMaxWidth(block, width);
    const lines = wrapBlockRuns(ctx, block, defaults, maxWidth).map((line) => ({
      runs: line.runs,
      width: line.width,
      ink: inkWidth(ctx, line),
      height: line.height,
      rise: line.rise || 0,
    }));
    for (const line of lines) textHeight += line.height;
    textHeight += BLOCK_GAP;
    out.push({ block, maxWidth, lines });
  }
  return { blocks: out, textHeight };
}

/**
 * The table's measured grid (tablelayout.py layout_table): `colX` and `rowY`
 * are the column and row edges as offsets from the table's corner (one more
 * than the columns / rows; the last is the width / height), `cells` maps
 * "rowId/colId" to the cell's layout.
 */
export function layoutTable(table, ctx = measureContext()) {
  prepareTextContext(ctx);
  const pad = paddingOf(table);
  const colX = [0];
  for (const column of table.columns || []) colX.push(colX[colX.length - 1] + column.width);
  const rowY = [0];
  const cells = new Map();
  (table.rows || []).forEach((row, r) => {
    const header = r < (table.header_rows || 0);
    let tallest = 0;
    for (const column of table.columns || []) {
      const laid = layoutCell(table, cellBlocks(table, row.id, column.id), column.width, header, ctx);
      cells.set(`${row.id}/${column.id}`, laid);
      tallest = Math.max(tallest, laid.textHeight);
    }
    rowY.push(rowY[rowY.length - 1] + tallest + 2 * pad);
  });
  return { colX, rowY, cells, width: colX[colX.length - 1], height: rowY[rowY.length - 1] };
}

/**
 * Where each line of the cell at row `r`, column `c` is painted (textlayout.py
 * place_lines): [{top, x, runs, marker: {text, x, size} | null, height, rise}].
 */
export function placeCellLines(table, layout, r, c) {
  const row = table.rows[r];
  const column = table.columns[c];
  const laid = layout.cells.get(`${row.id}/${column.id}`);
  if (!laid) return [];
  const pad = paddingOf(table);
  const left = table.x + layout.colX[c] + pad;
  const top = table.y + layout.rowY[r] + pad;
  const bottom = table.y + layout.rowY[r + 1];
  const factor = ALIGN_FACTOR[column.align || "left"] || 0;
  const boxSize = table.font_size || TABLE_DEFAULTS.font_size;
  const out = [];
  const counters = {};
  let y = top + TEXT_PAD / 2;
  for (const { block, maxWidth, lines } of laid.blocks) {
    let marker = "";
    if (block.kind === "ul") marker = "\u2022";
    else if (block.kind === "ol") {
      const indent = block.indent || 0;
      counters[indent] = (counters[indent] || 0) + 1;
      for (const k of Object.keys(counters)) if (Number(k) > indent) delete counters[k];
      marker = `${counters[indent]}.`;
    }
    const x0 = left + TEXT_PAD / 2 + INDENT_PX * (block.indent || 0);
    for (const line of lines) {
      if (y > bottom) break;
      let x = x0 + factor * Math.max(0, maxWidth - line.ink);
      let markerAt = null;
      if (marker) {
        markerAt = { text: marker, x, size: boxSize * MARKER_SCALE };
        x += MARKER_PX;
        marker = "";
      }
      out.push({ top: y, x, runs: line.runs, marker: markerAt, height: line.height, rise: line.rise });
      y += line.height;
    }
    y += BLOCK_GAP;
  }
  return out;
}

// The layout is cached per table object until the table changes (`touch`), a
// math render arrives (mathGeneration) or the fonts load (`resetLayouts`).
const layoutCache = new WeakMap();
const versions = new WeakMap();
let epoch = 0;

/** The table changed (an op here, or a gesture's preview): its layout is stale. */
export function touch(table) {
  if (table) versions.set(table, (versions.get(table) || 0) + 1);
}

/** Every cached layout is stale (the text fonts finished loading). */
export function resetLayouts() {
  epoch += 1;
}

export function cachedLayout(table) {
  const key = `${versions.get(table) || 0}|${mathGeneration()}|${epoch}`;
  const hit = layoutCache.get(table);
  if (hit && hit.key === key) return hit.layout;
  const layout = layoutTable(table);
  layoutCache.set(table, { key, layout });
  return layout;
}

function tableBounds(table) {
  const layout = cachedLayout(table);
  return { minX: table.x, minY: table.y, maxX: table.x + layout.width, maxY: table.y + layout.height };
}

/** The rectangle of the cell at row `r`, column `c`: {x, y, width, height} in page space. */
export function cellRect(table, layout, r, c) {
  return {
    x: table.x + layout.colX[c],
    y: table.y + layout.rowY[r],
    width: layout.colX[c + 1] - layout.colX[c],
    height: layout.rowY[r + 1] - layout.rowY[r],
  };
}

/** The cell under (x, y): {r, c, rowId, colId}, or null outside the table. */
export function cellAt(table, x, y, layout = cachedLayout(table)) {
  const dx = x - table.x;
  const dy = y - table.y;
  if (dx < 0 || dy < 0 || dx > layout.width || dy > layout.height) return null;
  let c = layout.colX.findIndex((edge, i) => i > 0 && dx <= edge) - 1;
  let r = layout.rowY.findIndex((edge, i) => i > 0 && dy <= edge) - 1;
  if (c < 0 || r < 0) return null;
  c = Math.min(c, table.columns.length - 1);
  r = Math.min(r, table.rows.length - 1);
  return { r, c, rowId: table.rows[r].id, colId: table.columns[c].id };
}

// ---------------------------------------------------------------- drawing

function drawTable(ctx, table, b) {
  if (!table || !(table.columns || []).length || !(table.rows || []).length) return;
  const layout = cachedLayout(table);
  const x0 = table.x;
  const y0 = table.y;
  const headerRows = table.header_rows || 0;
  ctx.save();
  // Fills: a cell's own, else the header's in a header row.
  table.rows.forEach((row, r) => {
    table.columns.forEach((column, c) => {
      const cell = row.cells && row.cells[column.id];
      const fill = cell && cell.fill != null ? cell.fill : r < headerRows ? table.header_fill : null;
      if (!fill) return;
      const rect = cellRect(table, layout, r, c);
      ctx.fillStyle = fill;
      ctx.fillRect(rect.x, rect.y, rect.width, rect.height);
    });
  });
  const borderWidth = table.border_width == null ? TABLE_DEFAULTS.border_width : table.border_width;
  if (borderWidth > 0) {
    ctx.strokeStyle = table.border_color || TABLE_DEFAULTS.border_color;
    ctx.lineWidth = borderWidth;
    ctx.lineCap = "square";
    ctx.beginPath();
    for (const off of layout.colX) {
      ctx.moveTo(x0 + off, y0);
      ctx.lineTo(x0 + off, y0 + layout.height);
    }
    for (const off of layout.rowY) {
      ctx.moveTo(x0, y0 + off);
      ctx.lineTo(x0 + layout.width, y0 + off);
    }
    ctx.stroke();
  }
  if (b.textFontsReady) {
    prepareTextContext(ctx);
    const editing = b.editingTextId === table.table_id ? b.editingCell : null;
    const color = table.text_color || TABLE_DEFAULTS.text_color;
    table.rows.forEach((row, r) => {
      table.columns.forEach((column, c) => {
        if (editing && editing.rowId === row.id && editing.colId === column.id) return;
        if (isBlank(row.cells && row.cells[column.id])) return;
        const rect = cellRect(table, layout, r, c);
        ctx.save();
        ctx.beginPath();
        ctx.rect(rect.x, rect.y, rect.width, rect.height);
        ctx.clip();
        ctx.textBaseline = "top";
        for (const line of placeCellLines(table, layout, r, c)) {
          if (line.marker) {
            ctx.font = textFontCss(line.marker.size, false, false);
            ctx.fillStyle = color;
            ctx.fillText(line.marker.text, line.marker.x, line.top + (line.rise || 0));
          }
          drawLineRuns(ctx, line.runs, line.x, line.top, line.rise, b.mathImage);
        }
        ctx.restore();
      });
    });
  }
  ctx.restore();
}

function hitTable(table, x, y, radius) {
  const reach = Math.max(radius || 0, 0);
  const bb = tableBounds(table);
  return x >= bb.minX - reach && x <= bb.maxX + reach && y >= bb.minY - reach && y <= bb.maxY + reach;
}

// ---------------------------------------------------------------- ops

function cellWire(cell) {
  const out = { blocks: clone(cell.blocks || blankBlocks()) };
  if (cell.fill != null) out.fill = cell.fill;
  return out;
}

function rowWire(row) {
  const cells = {};
  for (const [colId, cell] of Object.entries(row.cells || {})) {
    if (!isBlank(cell)) cells[colId] = cellWire(cell);
  }
  return { id: row.id, cells };
}

/** The add_table op that makes `table` again, ids and all. */
export function addOpFor(table, pageId) {
  const op = {
    op: "add_table",
    table_id: table.table_id,
    x: table.x,
    y: table.y,
    columns: table.columns.map((c) => ({ id: c.id, width: c.width, align: c.align || "left" })),
    rows: table.rows.map(rowWire),
    author: table.author || "",
    layer: table.layer || "tables",
    page_id: pageId,
  };
  for (const key of STYLE_FIELDS) op[key] = table[key] === undefined ? TABLE_DEFAULTS[key] : table[key];
  return op;
}

function freeId(prefix, taken) {
  let n = 1;
  while (taken.has(`${prefix}${n}`)) n += 1;
  taken.add(`${prefix}${n}`);
  return `${prefix}${n}`;
}

/**
 * Board object from an add_table op (kinds/table.py parse_grid): columns and
 * rows may be counts, rows may be bare lists of cells, ids may be missing
 * (numbered c1, r1, ... as the host numbers them).
 */
export function tableFromOp(op) {
  const rawColumns = typeof op.columns === "number" ? Array.from({ length: op.columns }, () => ({})) : op.columns || [];
  const rawRows = typeof op.rows === "number" ? Array.from({ length: op.rows }, () => ({})) : op.rows || [];
  const taken = new Set();
  for (const c of rawColumns) if (c && typeof c === "object" && c.id) taken.add(c.id);
  const columns = rawColumns.map((c) => {
    if (typeof c === "number") return { id: null, width: c, align: "left" };
    return { id: c.id || null, width: c.width == null ? DEFAULT_COLUMN_WIDTH : c.width, align: c.align || "left" };
  });
  for (const column of columns) if (!column.id) column.id = freeId("c", taken);
  for (const r of rawRows) if (r && !Array.isArray(r) && r.id) taken.add(r.id);
  const rows = rawRows.map((r) => {
    const row = { id: Array.isArray(r) ? null : r.id || null, cells: {} };
    const raw = Array.isArray(r) ? r : r.cells;
    if (Array.isArray(raw)) {
      raw.forEach((item, i) => {
        if (item != null && columns[i]) putCell(row, columns[i].id, cellFromWire(item));
      });
    } else if (raw) {
      for (const [colId, item] of Object.entries(raw)) putCell(row, colId, cellFromWire(item));
    }
    return row;
  });
  for (const row of rows) if (!row.id) row.id = freeId("r", taken);
  const table = {
    table_id: op.table_id,
    x: op.x || 0,
    y: op.y || 0,
    columns,
    rows,
    author: op.author || "",
    layer: op.layer || "tables",
    locked: false,
  };
  for (const key of STYLE_FIELDS) table[key] = op[key] === undefined ? TABLE_DEFAULTS[key] : op[key];
  table.header_rows = Math.min(table.header_rows || 0, rows.length);
  return table;
}

/** The unlocked table an op names, or null (the host refuses every table op on a locked one). */
function open(page, op) {
  const table = tablesOf(page)[op.table_id];
  return table && !table.locked ? table : null;
}

/** What `set_cell` would set, as stored blocks (from `blocks`, else `content`), or null. */
function opBlocks(op) {
  if (Array.isArray(op.blocks) && op.blocks.length) return clone(op.blocks);
  if (Array.isArray(op.blocks) || typeof op.content === "string") {
    return cellFromWire({ content: op.content || "" }).blocks;
  }
  return null;
}

const ops = {
  add_table(page, op, b) {
    if (b.pageObjectOf(page, op.table_id)) return;
    b.pushZ(page, op.table_id, "table", tableFromOp(op));
  },
  set_cell(page, op) {
    const table = open(page, op);
    const row = table && rowOf(table, op.row_id);
    if (!row || !columnOf(table, op.col_id)) return;
    const old = row.cells && ownCell(row.cells, op.col_id);
    const cell = old ? { ...old } : { blocks: blankBlocks() };
    const blocks = opBlocks(op);
    if (blocks) cell.blocks = blocks;
    if ("fill" in op) {
      if (op.fill == null) delete cell.fill;
      else cell.fill = op.fill;
    }
    putCell(row, op.col_id, cell);
    touch(table);
  },
  insert_row(page, op) {
    const table = open(page, op);
    if (!table || partIds(table).has(op.row_id) || !canGrow(table, 1, 0)) return;
    let at = table.rows.length;
    if (op.before != null) {
      at = rowIndex(table, op.before);
      if (at < 0) return;
    }
    const row = { id: op.row_id, cells: {} };
    for (const [colId, raw] of Object.entries(op.cells || {})) {
      if (!columnOf(table, colId)) return;
      putCell(row, colId, cellFromWire(raw));
    }
    table.rows.splice(at, 0, row);
    if (at < (table.header_rows || 0)) table.header_rows += 1;
    touch(table);
  },
  delete_row(page, op) {
    const table = open(page, op);
    const at = table ? rowIndex(table, op.row_id) : -1;
    if (at < 0 || table.rows.length <= 1) return;
    table.rows.splice(at, 1);
    if (at < (table.header_rows || 0)) table.header_rows -= 1;
    touch(table);
  },
  insert_column(page, op) {
    const table = open(page, op);
    if (!table || partIds(table).has(op.col_id) || !canGrow(table, 0, 1)) return;
    let at = table.columns.length;
    if (op.before != null) {
      at = columnIndex(table, op.before);
      if (at < 0) return;
    }
    const filled = Object.entries(op.cells || {});
    if (!filled.every(([rowId]) => rowOf(table, rowId))) return;
    table.columns.splice(at, 0, {
      id: op.col_id,
      width: op.width == null ? DEFAULT_COLUMN_WIDTH : op.width,
      align: op.align || "left",
    });
    for (const [rowId, raw] of filled) putCell(rowOf(table, rowId), op.col_id, cellFromWire(raw));
    touch(table);
  },
  delete_column(page, op) {
    const table = open(page, op);
    const at = table ? columnIndex(table, op.col_id) : -1;
    if (at < 0 || table.columns.length <= 1) return;
    table.columns.splice(at, 1);
    for (const row of table.rows) if (row.cells) delete row.cells[op.col_id];
    touch(table);
  },
  set_column(page, op) {
    const table = open(page, op);
    const column = table && columnOf(table, op.col_id);
    if (!column) return;
    if (op.width != null) column.width = op.width;
    if (op.align != null) column.align = op.align;
    touch(table);
  },
  set_table_style(page, op) {
    const table = open(page, op);
    if (!table) return;
    for (const key of STYLE_FIELDS) {
      if (key === "header_fill" ? "header_fill" in op : op[key] != null) table[key] = op[key];
    }
    table.header_rows = Math.min(table.header_rows || 0, table.rows.length);
    touch(table);
  },
};

// ---------------------------------------------------------------- undo

/** The id of the row (or column) after index `at`, or null at the end: an insert's `before`. */
function nextId(list, at) {
  return at + 1 < list.length ? list[at + 1].id : null;
}

const invert = {
  add_table: (op, page, pageId) => [{ op: "erase", ids: [op.table_id], page_id: pageId }],
  set_cell(op, page, pageId) {
    const table = open(page, op);
    if (!table || !rowOf(table, op.row_id) || !columnOf(table, op.col_id)) return [];
    const cell = cellOf(table, op.row_id, op.col_id);
    const back = { op: "set_cell", table_id: op.table_id, row_id: op.row_id, col_id: op.col_id, page_id: pageId };
    if (opBlocks(op)) back.blocks = clone(cell ? cell.blocks : blankBlocks());
    if ("fill" in op) back.fill = cell && cell.fill != null ? cell.fill : null;
    return [back];
  },
  insert_row(op, page, pageId) {
    return open(page, op)
      ? [{ op: "delete_row", table_id: op.table_id, row_id: op.row_id, page_id: pageId }]
      : [];
  },
  delete_row(op, page, pageId) {
    const table = open(page, op);
    const at = table ? rowIndex(table, op.row_id) : -1;
    if (at < 0) return [];
    const back = {
      op: "insert_row",
      table_id: op.table_id,
      row_id: op.row_id,
      cells: rowWire(table.rows[at]).cells,
      page_id: pageId,
    };
    const before = nextId(table.rows, at);
    if (before != null) back.before = before;
    const out = [back];
    // A header row: the count goes back too (the insert alone restores it only
    // when another header row follows).
    if (at < (table.header_rows || 0)) {
      out.push({ op: "set_table_style", table_id: op.table_id, header_rows: table.header_rows, page_id: pageId });
    }
    return out;
  },
  insert_column(op, page, pageId) {
    return open(page, op)
      ? [{ op: "delete_column", table_id: op.table_id, col_id: op.col_id, page_id: pageId }]
      : [];
  },
  delete_column(op, page, pageId) {
    const table = open(page, op);
    const at = table ? columnIndex(table, op.col_id) : -1;
    if (at < 0) return [];
    const column = table.columns[at];
    const cells = Object.create(null);
    for (const row of table.rows) {
      const cell = row.cells && ownCell(row.cells, op.col_id);
      if (!isBlank(cell)) cells[row.id] = cellWire(cell);
    }
    const back = {
      op: "insert_column",
      table_id: op.table_id,
      col_id: op.col_id,
      width: column.width,
      align: column.align || "left",
      cells,
      page_id: pageId,
    };
    const before = nextId(table.columns, at);
    if (before != null) back.before = before;
    return [back];
  },
  set_column(op, page, pageId) {
    const table = open(page, op);
    const column = table && columnOf(table, op.col_id);
    if (!column) return [];
    const back = { op: "set_column", table_id: op.table_id, col_id: op.col_id, page_id: pageId };
    if (op.width != null) back.width = column.width;
    if (op.align != null) back.align = column.align || "left";
    return [back];
  },
  set_table_style(op, page, pageId) {
    const table = open(page, op);
    if (!table) return [];
    const back = { op: "set_table_style", table_id: op.table_id, page_id: pageId };
    for (const key of STYLE_FIELDS) {
      if (key === "header_fill" ? "header_fill" in op : op[key] != null) {
        back[key] = table[key] === undefined ? TABLE_DEFAULTS[key] : table[key];
      }
    }
    return [back];
  },
};

/** `cells` with only the entries whose key `keep` accepts (a row or column that still exists). */
function keptCells(cells, keep) {
  const out = Object.create(null);
  for (const [id, cell] of Object.entries(cells || {})) if (keep(id)) out[id] = cell;
  return out;
}

// What the host would accept now: an undo step whose table, row or column
// went meanwhile is dropped, or trimmed to what is left (its `before` anchor
// gone: at the end; cells of a row or column that went: left out).
const applicable = {
  add_table: (op, page) => (tablesOf(page)[op.table_id] ? null : op),
  set_cell(op, page) {
    const table = open(page, op);
    return table && rowOf(table, op.row_id) && columnOf(table, op.col_id) ? op : null;
  },
  insert_row(op, page) {
    const table = open(page, op);
    if (!table || partIds(table).has(op.row_id) || !canGrow(table, 1, 0)) return null;
    const next = { ...op, cells: keptCells(op.cells, (id) => !!columnOf(table, id)) };
    if (next.before != null && rowIndex(table, next.before) < 0) delete next.before;
    return next;
  },
  delete_row(op, page) {
    const table = open(page, op);
    return table && rowOf(table, op.row_id) && table.rows.length > 1 ? op : null;
  },
  insert_column(op, page) {
    const table = open(page, op);
    if (!table || partIds(table).has(op.col_id) || !canGrow(table, 0, 1)) return null;
    const next = { ...op, cells: keptCells(op.cells, (id) => !!rowOf(table, id)) };
    if (next.before != null && columnIndex(table, next.before) < 0) delete next.before;
    return next;
  },
  delete_column(op, page) {
    const table = open(page, op);
    return table && columnOf(table, op.col_id) && table.columns.length > 1 ? op : null;
  },
  set_column(op, page) {
    const table = open(page, op);
    return table && columnOf(table, op.col_id) ? op : null;
  },
  set_table_style: (op, page) => (open(page, op) ? op : null),
};

export default {
  name: "table",
  collection: "tables",
  idKey: "table_id",
  ink: false,
  // Not a box kind: its height comes from its text, so it has no resize
  // handles (column borders are dragged instead, tabletool.js).
  box: false,

  draw: drawTable,

  bounds: tableBounds,
  pickBounds: tableBounds,
  hit: hitTable,

  eraseOp(id, pageId) {
    return { op: "erase", ids: [id], page_id: pageId };
  },

  /** A selection recolour sets the border colour and width. */
  styleOps(ids, partial, objs, pageId) {
    const out = [];
    if (partial.color == null && partial.width == null) return out;
    for (const id of ids) {
      const table = objs[id];
      if (!table || table.locked) continue;
      const op = { op: "set_table_style", table_id: id, page_id: pageId };
      if (partial.color != null) op.border_color = partial.color;
      if (partial.width != null) op.border_width = partial.width;
      out.push(op);
    }
    return out;
  },

  /** A selection drag: follow it locally, then one relative `move`. */
  move: {
    capture(table) {
      return table && !table.locked ? { x: table.x, y: table.y } : null;
    },
    apply(table, snap, dx, dy) {
      if (!table || table.locked) return;
      table.x = snap.x + dx;
      table.y = snap.y + dy;
    },
    commit(entries, objs, pageId, dx, dy) {
      if (!entries.length) return [];
      for (const [id, snap] of entries) {
        const table = objs[id];
        if (table && !table.locked) {
          table.x = snap.x;
          table.y = snap.y;
        }
      }
      return [{ op: "move", ids: entries.map(([id]) => id), dx, dy, page_id: pageId }];
    },
    before(snap) {
      return snap;
    },
  },

  ops,

  undo: {
    snapshot: (table, pageId) => [addOpFor(table, pageId)],
    invert,
    applicable,
  },
};
