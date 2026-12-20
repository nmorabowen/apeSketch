/**
 * Tables on the board beyond drawing them (spec item 13): the table tool, the
 * gestures on a selected table, the right-click menu and the table panel.
 *
 * Table tool: choose rows x columns in the panel, then drag on the paper: the
 * table starts at the press and is as wide as the drag (a click makes one with
 * the default column width). Release sends one add_table and opens its first
 * cell.
 *
 * Select tool, one table selected: a click in a cell edits it (so does a double
 * click on any table); dragging a column's right border resizes the column,
 * previewed here and sent as one set_column on release. A right click on a
 * table, or the panel's buttons, insert and delete rows and columns around the
 * cell last pointed at (the "focus" cell, outlined on the overlay).
 *
 * Every change is one op through deps.sendOp, so each is one undo step; a
 * locked table refuses them all here as the host does. Rows and columns are
 * named by id, never by index: an op another writer lands in between cannot
 * change which cell an op from here means.
 *
 * board.js owns the pointer events, the selection, the text editor and the
 * sending; kinds/table.js the layout, the drawing and the op mirror.
 */

import {
  ALIGNS,
  DEFAULT_COLUMN_WIDTH,
  MAX_ROWS,
  MIN_COLUMN_WIDTH,
  TABLE_DEFAULTS,
  cachedLayout,
  canGrow,
  cellAt,
  cellBlocks,
  cellOf,
  cellRect,
  columnIndex,
  columnOf,
  newPartId,
  rowIndex,
  rowOf,
  touch,
} from "./kinds/table.js";

const ACCENT = "rgba(47, 93, 80, 0.9)";
const ACCENT_SOFT = "rgba(47, 93, 80, 0.10)";
const CREATE_MIN_PX = 12;
const BORDER_REACH_PX = 5;
const TAP_SLOP_PX = 4;
/** One line of default text in a cell: 8 + 1.25 x 16 + 2, plus the padding twice. */
const PREVIEW_ROW = 38;
const MAX_NEW_ROWS = 50;
const MAX_NEW_COLUMNS = 20;

const STYLE_KEYS = ["border_color", "border_width", "cell_padding", "font_size", "text_color", "header_fill", "header_rows"];

/**
 * A cell's blocks as they are stored, from what the editor read back: no unset
 * (null) run fields, no empty runs beside text, no empty paragraphs at the end
 * (the browser leaves one for an empty line). An untouched cell then reads back
 * as it was, so closing its editor sends nothing.
 */
export function tidyBlocks(blocks) {
  const out = (blocks || []).map((block) => {
    const runs = [];
    for (const run of block.runs || []) {
      const clean = {};
      for (const [key, value] of Object.entries(run)) if (value != null) clean[key] = value;
      clean.text = String(clean.text == null ? "" : clean.text);
      if (clean.text !== "") runs.push(clean);
    }
    return { kind: block.kind || "p", indent: block.indent || 0, runs: runs.length ? runs : [{ text: "" }] };
  });
  const blank = (block) => block.kind === "p" && block.runs.every((run) => run.text === "");
  while (out.length > 1 && blank(out[out.length - 1])) out.pop();
  return out.length ? out : [{ kind: "p", indent: 0, runs: [{ text: "" }] }];
}

function clampInt(value, lo, hi, fallback) {
  const n = Math.round(Number(value));
  return Number.isFinite(n) ? Math.min(hi, Math.max(lo, n)) : fallback;
}

/**
 * The table panel (#dock-table in board.html). It owns no state: `sync` shows
 * the values it is handed, and each control reports the one thing the person
 * changed.
 *
 * @param {HTMLElement} root
 * @param {object} on
 * @param {(partial: object) => void} on.defaults   the tool's rows / columns / header
 * @param {(partial: object) => void} on.style      a set_table_style field
 * @param {(name: string) => void} on.action        "row-above", "col-delete", ...
 * @param {(align: string) => void} on.align        the focus column's alignment
 * @param {(fill: string|null) => void} on.fill     the focus cell's fill
 */
export function createTableDock(root, on) {
  const title = root.querySelector("#table-dock-title");
  const rowsInput = root.querySelector("#table-rows");
  const colsInput = root.querySelector("#table-cols");
  const headerToggle = root.querySelector("#table-header");
  const headerRows = root.querySelector("#table-header-rows");
  const ranges = [
    ["#table-border-width", "#table-border-width-label", "border_width"],
    ["#table-padding", "#table-padding-label", "cell_padding"],
    ["#table-font-size", "#table-font-size-label", "font_size"],
  ].map(([input, label, field]) => ({
    input: root.querySelector(input),
    label: root.querySelector(label),
    field,
  }));
  let lastKey = "";

  for (const button of root.querySelectorAll("[data-table-action]")) {
    button.addEventListener("click", () => on.action(button.getAttribute("data-table-action")));
  }
  for (const button of root.querySelectorAll("[data-table-align]")) {
    button.addEventListener("click", () => on.align(button.getAttribute("data-table-align")));
  }
  const swatches = [
    ["data-cell-fill", (value) => on.fill(value === "none" ? null : value)],
    ["data-border-color", (value) => on.style({ border_color: value })],
    ["data-text-color", (value) => on.style({ text_color: value })],
    ["data-header-fill", (value) => on.style({ header_fill: value === "none" ? null : value })],
  ];
  for (const [attr, send] of swatches) {
    for (const button of root.querySelectorAll(`[${attr}]`)) {
      button.addEventListener("click", () => send(button.getAttribute(attr)));
    }
  }
  for (const { input, label, field } of ranges) {
    if (!input) continue;
    // Preview the number while dragging; one op when the slider is let go.
    input.addEventListener("input", () => {
      if (label) label.textContent = String(Number(input.value));
    });
    input.addEventListener("change", () => on.style({ [field]: Number(input.value) }));
  }
  if (rowsInput) {
    rowsInput.addEventListener("change", () =>
      on.defaults({ rows: clampInt(rowsInput.value, 1, MAX_NEW_ROWS, 3) })
    );
  }
  if (colsInput) {
    colsInput.addEventListener("change", () =>
      on.defaults({ columns: clampInt(colsInput.value, 1, MAX_NEW_COLUMNS, 3) })
    );
  }
  if (headerToggle) {
    headerToggle.addEventListener("click", () =>
      on.defaults({ header: !headerToggle.classList.contains("active") })
    );
  }
  if (headerRows) {
    headerRows.addEventListener("change", () =>
      on.style({ header_rows: clampInt(headerRows.value, 0, MAX_ROWS, 0) })
    );
  }
  // Typing in the panel's number fields must not reach the board's shortcuts.
  for (const input of root.querySelectorAll("input[type=number]")) {
    input.addEventListener("keydown", (ev) => ev.stopPropagation());
  }

  function mark(attr, value) {
    for (const el of root.querySelectorAll(`[${attr}]`)) {
      el.classList.toggle("active", el.getAttribute(attr) === value);
    }
  }

  function setNumber(input, value) {
    if (input && document.activeElement !== input) input.value = String(value);
  }

  return {
    /**
     * Show or hide the panel. `state` is {mode: "new", rows, columns, header}
     * for the tool or {mode: "table", table, align, fill, locked} for a
     * selected table.
     */
    sync(show, state) {
      const key = show ? JSON.stringify(state) : "";
      if (key === lastKey) return;
      lastKey = key;
      root.classList.toggle("open", show);
      if (show) root.removeAttribute("hidden");
      else root.setAttribute("hidden", "");
      if (!show) return;
      root.dataset.mode = state.mode;
      if (state.mode === "new") {
        if (title) title.textContent = "New table";
        setNumber(rowsInput, state.rows);
        setNumber(colsInput, state.columns);
        if (headerToggle) headerToggle.classList.toggle("active", !!state.header);
        return;
      }
      if (title) title.textContent = state.locked ? "Table (locked)" : "Table";
      const style = state.table;
      mark("data-table-align", state.align || "left");
      mark("data-cell-fill", state.fill == null ? "none" : state.fill);
      mark("data-border-color", style.border_color);
      mark("data-text-color", style.text_color);
      mark("data-header-fill", style.header_fill == null ? "none" : style.header_fill);
      for (const { input, label, field } of ranges) {
        if (!input || document.activeElement === input) continue;
        input.value = String(style[field]);
        if (label) label.textContent = String(style[field]);
      }
      setNumber(headerRows, style.header_rows);
    },
  };
}

/**
 * @param {object} deps
 * @param {() => object|null} deps.page            the active page
 * @param {() => string} [deps.pageId]       the active page's id (spec item 17; default p0)
 * @param {() => number} deps.scale                view scale (screen px per page px)
 * @param {() => string} deps.tool                 the board's current tool
 * @param {() => object[]} deps.selectedTables     the tables in the selection
 * @param {(op: object) => void} deps.sendOp       record undo, apply, send
 * @param {(ops: object[]) => void} deps.sendOps   the same for several ops, one undo step
 * @param {() => string} deps.author
 * @param {(id: string, cell: object) => void} deps.created   a table was added
 * @param {(id: string, cell: object) => void} deps.editCell  open the editor on a cell
 * @param {() => object|null} deps.editing         {tableId, rowId, colId} being edited
 * @param {() => void} deps.commitEdit             commit the open cell editor
 * @param {(id: string) => void} deps.select       make the table the selection
 * @param {(name: string) => void} deps.cursor     the canvas cursor ("" for the tool's own)
 * @param {(msg: string) => void} deps.status
 * @param {() => void} deps.overlay                schedule an overlay paint
 * @param {() => void} deps.redraw                 schedule a board paint
 * @param {HTMLElement|null} deps.dock             #dock-table
 * @param {HTMLElement|null} deps.menu             #table-menu
 */
export function createTableTool(deps) {
  const pageId = () => (deps.pageId ? deps.pageId() : "p0");
  const defaults = { rows: 3, columns: 3, header: true };
  let drag = null; // the tool's create drag
  let resize = null; // a column border being dragged
  let press = null; // a press in a cell of the selected table (a tap edits it)
  let focus = null; // {tableId, rowId, colId}: the cell the menu and the panel act on
  let menuAt = null; // the cell the open menu acts on
  let cursor = "";

  function reach(px) {
    return px / Math.max(deps.scale(), 1e-6);
  }

  function tableOf(id) {
    const page = deps.page();
    return (page && page.tables && page.tables[id]) || null;
  }

  /** The one selected table, or null. */
  function soleTable() {
    const tables = deps.selectedTables();
    return tables.length === 1 ? tables[0] : null;
  }

  function usable(table) {
    if (!table) return false;
    if (table.locked) {
      deps.status("table locked");
      return false;
    }
    return true;
  }

  function setCursor(name) {
    if (name === cursor) return;
    cursor = name;
    deps.cursor(name);
  }

  // ---------------------------------------------------------------- the focus cell

  /** The focus cell of `table`, moved to a cell that exists: {rowId, colId}. */
  function focusIn(table) {
    const mine = focus && focus.tableId === table.table_id ? focus : null;
    const rowId = mine && rowOf(table, mine.rowId) ? mine.rowId : table.rows[0].id;
    const colId = mine && columnOf(table, mine.colId) ? mine.colId : table.columns[0].id;
    return { rowId, colId };
  }

  function setFocus(tableId, cell) {
    focus = cell ? { tableId, rowId: cell.rowId, colId: cell.colId } : null;
    deps.overlay();
  }

  // ---------------------------------------------------------------- rows and columns

  const ACTIONS = {
    "row-above": (table, at) => insertRow(table, at.rowId),
    "row-below": (table, at) => insertRow(table, after(table.rows, rowIndex(table, at.rowId))),
    "col-left": (table, at) => insertColumn(table, at.colId, at.colId),
    "col-right": (table, at) =>
      insertColumn(table, after(table.columns, columnIndex(table, at.colId)), at.colId),
    "row-delete": deleteRow,
    "col-delete": deleteColumn,
  };

  /** The id after index `at` in `list`, or null at the end. */
  function after(list, at) {
    return at + 1 < list.length ? list[at + 1].id : null;
  }

  function insertRow(table, before) {
    if (!canGrow(table, 1, 0)) return deps.status("the table is full");
    const rowId = newPartId(table, "r");
    const op = { op: "insert_row", table_id: table.table_id, row_id: rowId, page_id: pageId() };
    if (before != null) op.before = before;
    deps.sendOp(op);
    return rowId;
  }

  function insertColumn(table, before, like) {
    if (!canGrow(table, 0, 1)) return deps.status("the table is full");
    const model = columnOf(table, like) || {};
    const colId = newPartId(table, "c");
    const op = {
      op: "insert_column",
      table_id: table.table_id,
      col_id: colId,
      width: model.width || DEFAULT_COLUMN_WIDTH,
      align: model.align || "left",
      page_id: pageId(),
    };
    if (before != null) op.before = before;
    deps.sendOp(op);
    return colId;
  }

  function deleteRow(table, at) {
    if (table.rows.length <= 1) return deps.status("a table keeps one row: erase the table instead");
    const index = rowIndex(table, at.rowId);
    const next = table.rows[index + 1] || table.rows[index - 1];
    deps.sendOp({ op: "delete_row", table_id: table.table_id, row_id: at.rowId, page_id: pageId() });
    setFocus(table.table_id, { rowId: next.id, colId: at.colId });
    return null;
  }

  function deleteColumn(table, at) {
    if (table.columns.length <= 1) {
      return deps.status("a table keeps one column: erase the table instead");
    }
    const index = columnIndex(table, at.colId);
    const next = table.columns[index + 1] || table.columns[index - 1];
    deps.sendOp({ op: "delete_column", table_id: table.table_id, col_id: at.colId, page_id: pageId() });
    setFocus(table.table_id, { rowId: at.rowId, colId: next.id });
    return null;
  }

  /** Run a row / column action on `table` around cell `at` (default: its focus cell). */
  function act(name, table, at = null) {
    const run = ACTIONS[name];
    if (!run || !usable(table)) return;
    // The cell being typed in is sent first, so the action's undo step is its own.
    if (deps.editing()) deps.commitEdit();
    run(table, at || focusIn(table));
    deps.overlay();
  }

  function setAlign(table, at, align) {
    if (!ALIGNS.includes(align) || !usable(table)) return;
    const column = columnOf(table, at.colId);
    if (!column || (column.align || "left") === align) return;
    deps.sendOp({ op: "set_column", table_id: table.table_id, col_id: at.colId, align, page_id: pageId() });
  }

  function setFill(table, at, fill) {
    if (!usable(table)) return;
    const cell = cellOf(table, at.rowId, at.colId);
    if (((cell && cell.fill) || null) === fill) return;
    deps.sendOp({
      op: "set_cell",
      table_id: table.table_id,
      row_id: at.rowId,
      col_id: at.colId,
      fill,
      page_id: pageId(),
    });
  }

  // ---------------------------------------------------------------- the panel

  const dock = deps.dock
    ? createTableDock(deps.dock, {
        defaults(partial) {
          Object.assign(defaults, partial);
          sync();
          deps.overlay();
        },
        style(partial) {
          const tables = deps.selectedTables().filter((table) => !table.locked);
          if (!tables.length) return deps.status("table locked");
          const ops = [];
          for (const table of tables) {
            const op = { op: "set_table_style", table_id: table.table_id, page_id: pageId() };
            let changed = false;
            for (const key of STYLE_KEYS) {
              if (!(key in partial)) continue;
              let value = partial[key];
              if (key === "header_rows") value = Math.min(value, table.rows.length);
              const now = table[key] === undefined ? TABLE_DEFAULTS[key] : table[key];
              if (value === now) continue;
              op[key] = value;
              changed = true;
            }
            if (changed) ops.push(op);
          }
          if (ops.length) deps.sendOps(ops);
          sync();
        },
        action(name) {
          const table = deps.selectedTables()[0];
          if (table) act(name, table);
        },
        align(value) {
          const table = deps.selectedTables()[0];
          if (table) setAlign(table, focusIn(table), value);
        },
        fill(value) {
          const table = deps.selectedTables()[0];
          if (table) setFill(table, focusIn(table), value);
        },
      })
    : null;

  /** Show the panel for the tool (the new table's size) or a selected table (its values). */
  function sync() {
    if (!dock) return;
    const tool = deps.tool();
    if (tool === "table") {
      dock.sync(true, { mode: "new", ...defaults });
      return;
    }
    const table = tool === "select" ? deps.selectedTables()[0] : null;
    if (!table) {
      dock.sync(false, null);
      return;
    }
    const at = focusIn(table);
    const column = columnOf(table, at.colId);
    const cell = cellOf(table, at.rowId, at.colId);
    const style = {};
    for (const key of STYLE_KEYS) style[key] = table[key] === undefined ? TABLE_DEFAULTS[key] : table[key];
    dock.sync(true, {
      mode: "table",
      table: style,
      align: (column && column.align) || "left",
      fill: (cell && cell.fill) || null,
      locked: !!table.locked,
      at,
    });
  }

  // ---------------------------------------------------------------- the right-click menu

  const menu = deps.menu || null;

  function closeMenu() {
    if (!menu || menu.hidden) return false;
    menu.hidden = true;
    menu.setAttribute("hidden", "");
    menuAt = null;
    return true;
  }

  if (menu) {
    menu.addEventListener("pointerdown", (ev) => ev.stopPropagation());
    menu.addEventListener("contextmenu", (ev) => ev.preventDefault());
    menu.addEventListener("click", (ev) => {
      const button = ev.target && ev.target.closest ? ev.target.closest("button") : null;
      const at = menuAt;
      if (!button || !at) return;
      closeMenu();
      const table = tableOf(at.tableId);
      if (!table || !rowOf(table, at.rowId) || !columnOf(table, at.colId)) return;
      const action = button.getAttribute("data-table-action");
      const align = button.getAttribute("data-table-align");
      if (action === "edit") deps.editCell(table.table_id, { rowId: at.rowId, colId: at.colId });
      else if (action) act(action, table, at);
      else if (align) setAlign(table, at, align);
    });
    // A press anywhere else, or Escape, puts the menu away.
    document.addEventListener(
      "pointerdown",
      (ev) => {
        if (!menu.contains(ev.target)) closeMenu();
      },
      true
    );
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && closeMenu()) ev.stopPropagation();
    }, true);
    window.addEventListener("blur", () => closeMenu());
  }

  // ---------------------------------------------------------------- gestures

  /** The column of `table` whose right border is at (x, y), or -1. */
  function borderAt(table, x, y) {
    const layout = cachedLayout(table);
    if (y < table.y || y > table.y + layout.height) return -1;
    const r = reach(BORDER_REACH_PX);
    let best = -1;
    let bestDist = r;
    for (let c = 0; c < table.columns.length; c++) {
      const dist = Math.abs(x - (table.x + layout.colX[c + 1]));
      if (dist <= bestDist) {
        best = c;
        bestDist = dist;
      }
    }
    return best;
  }

  function createGrid(d) {
    const columns = defaults.columns;
    const rows = defaults.rows;
    const x = Math.min(d.startX, d.curX);
    const y = Math.min(d.startY, d.curY);
    const span = Math.abs(d.curX - d.startX);
    const dragged = span * deps.scale() >= CREATE_MIN_PX;
    const width = dragged
      ? Math.max(MIN_COLUMN_WIDTH, Math.round(span / columns))
      : DEFAULT_COLUMN_WIDTH;
    return { x: dragged ? x : d.startX, y: dragged ? y : d.startY, columns, rows, width };
  }

  function finishCreate(d) {
    const grid = createGrid(d);
    const tableId = `tb-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`;
    const columns = [];
    for (let c = 0; c < grid.columns; c++) columns.push({ id: `c${c + 1}`, width: grid.width, align: "left" });
    const rows = [];
    for (let r = 0; r < grid.rows; r++) rows.push({ id: `r${r + 1}`, cells: {} });
    deps.sendOp({
      op: "add_table",
      table_id: tableId,
      x: grid.x,
      y: grid.y,
      columns,
      rows,
      ...TABLE_DEFAULTS,
      header_rows: defaults.header ? 1 : 0,
      author: deps.author(),
      page_id: pageId(),
    });
    const cell = { rowId: "r1", colId: "c1" };
    focus = { tableId, ...cell };
    deps.created(tableId, cell);
    deps.status("Tab, Shift+Tab and Enter move between cells");
  }

  function endResize(commit) {
    const r = resize;
    resize = null;
    setCursor("");
    if (!r) return;
    const table = tableOf(r.tableId);
    const column = table ? columnOf(table, r.colId) : null;
    // Put the board's copy back (unless someone else's op changed it meanwhile),
    // then send the one op: its undo is taken from the width before the drag.
    if (column && column.width === r.width) {
      column.width = r.orig;
      touch(table);
    }
    if (commit && column && !table.locked && r.width !== r.orig && column.width === r.orig) {
      deps.sendOp({
        op: "set_column",
        table_id: r.tableId,
        col_id: r.colId,
        width: r.width,
        page_id: pageId(),
      });
    } else {
      deps.redraw();
    }
    deps.overlay();
  }

  return {
    sync,
    defaults: () => ({ ...defaults }),
    setFocus,
    closeMenu,

    /** The table tool pressed at `p`. */
    begin(p, pointerId) {
      drag = { startX: p.x, startY: p.y, curX: p.x, curY: p.y, pointerId };
      deps.status("drag to set the table's width");
      deps.overlay();
    },

    /**
     * The select tool pressed at `p` with one table selected: true when a
     * column border was taken (the press is this module's); else a press in a
     * cell is remembered, for `tapped`.
     */
    down(p, pointerId) {
      press = null;
      const table = soleTable();
      if (!table) return false;
      const c = table.locked ? -1 : borderAt(table, p.x, p.y);
      if (c >= 0) {
        const column = table.columns[c];
        resize = {
          tableId: table.table_id,
          colId: column.id,
          orig: column.width,
          width: column.width,
          startX: p.x,
          pointerId,
        };
        setCursor("col-resize");
        return true;
      }
      const cell = cellAt(table, p.x, p.y);
      if (cell) {
        press = { tableId: table.table_id, rowId: cell.rowId, colId: cell.colId, x: p.x, y: p.y, pointerId };
        setFocus(table.table_id, cell);
      }
      return false;
    },

    /** Pointer move; true when this module is dragging. */
    move(p, pointerId) {
      if (drag && drag.pointerId === pointerId) {
        drag.curX = p.x;
        drag.curY = p.y;
        deps.overlay();
        return true;
      }
      if (resize && resize.pointerId === pointerId) {
        const table = tableOf(resize.tableId);
        const column = table ? columnOf(table, resize.colId) : null;
        if (!column || table.locked || column.width !== resize.width) {
          // The column went, was locked or was changed by someone else: let go.
          resize = null;
          setCursor("");
          deps.overlay();
          return true;
        }
        const width = Math.max(MIN_COLUMN_WIDTH, Math.round(resize.orig + (p.x - resize.startX)));
        if (width !== resize.width) {
          resize.width = width;
          column.width = width;
          touch(table);
          deps.redraw();
          deps.overlay();
        }
        return true;
      }
      if (press && press.pointerId === pointerId) {
        if (Math.hypot(p.x - press.x, p.y - press.y) * deps.scale() > TAP_SLOP_PX) press = null;
        return false;
      }
      return false;
    },

    /** The pointer is over `p` with no button down: show the column-resize cursor on a border. */
    hover(p) {
      if (resize || drag) return;
      const table = deps.tool() === "select" ? soleTable() : null;
      setCursor(table && !table.locked && borderAt(table, p.x, p.y) >= 0 ? "col-resize" : "");
    },

    /** Pointer up; true when it ended a drag of this module. */
    up(pointerId) {
      if (drag && drag.pointerId === pointerId) {
        const d = drag;
        drag = null;
        finishCreate(d);
        deps.overlay();
        return true;
      }
      if (resize && resize.pointerId === pointerId) {
        endResize(true);
        return true;
      }
      return false;
    },

    /**
     * After the board ended its own gesture: the cell a press without a drag
     * was in ({tableId, rowId, colId}), once, or null.
     */
    tapped(pointerId) {
      const p = press;
      if (!p || p.pointerId !== pointerId) return null;
      press = null;
      const table = soleTable();
      if (!table || table.table_id !== p.tableId) return null;
      if (!rowOf(table, p.rowId) || !columnOf(table, p.colId)) return null;
      return { tableId: p.tableId, rowId: p.rowId, colId: p.colId };
    },

    /** Escape: drop the drag in progress; true when there was one. */
    cancel() {
      if (closeMenu()) return true;
      if (drag) {
        drag = null;
        deps.overlay();
        return true;
      }
      if (resize) {
        endResize(false);
        return true;
      }
      press = null;
      return false;
    },

    /** A right click at page point `p`, screen point (clientX, clientY), on table `tableId`. */
    openMenu(tableId, p, clientX, clientY) {
      const table = tableOf(tableId);
      const cell = table ? cellAt(table, p.x, p.y) : null;
      if (!menu || !cell) return false;
      if (table.locked) {
        deps.status("table locked");
        return true;
      }
      menuAt = { tableId, rowId: cell.rowId, colId: cell.colId };
      setFocus(tableId, cell);
      const column = columnOf(table, cell.colId);
      for (const button of menu.querySelectorAll("[data-table-align]")) {
        button.classList.toggle(
          "active",
          button.getAttribute("data-table-align") === ((column && column.align) || "left")
        );
      }
      menu.hidden = false;
      menu.removeAttribute("hidden");
      const w = menu.offsetWidth;
      const h = menu.offsetHeight;
      menu.style.left = `${Math.max(4, Math.min(clientX, window.innerWidth - w - 4))}px`;
      menu.style.top = `${Math.max(4, Math.min(clientY, window.innerHeight - h - 4))}px`;
      return true;
    },

    /**
     * Where the editor goes from cell `at` of table `tableId`: "next" (Tab),
     * "prev" (Shift+Tab) or "down" (Enter). Tab in the last cell adds a row.
     * Returns {rowId, colId}, or null to stop editing.
     */
    step(tableId, at, dir) {
      const table = tableOf(tableId);
      if (!table || table.locked) return null;
      const r = rowIndex(table, at.rowId);
      const c = columnIndex(table, at.colId);
      if (r < 0 || c < 0) return null;
      const columns = table.columns;
      const rows = table.rows;
      if (dir === "down") {
        return r + 1 < rows.length ? { rowId: rows[r + 1].id, colId: at.colId } : null;
      }
      if (dir === "prev") {
        if (c > 0) return { rowId: at.rowId, colId: columns[c - 1].id };
        return r > 0 ? { rowId: rows[r - 1].id, colId: columns[columns.length - 1].id } : null;
      }
      if (c + 1 < columns.length) return { rowId: at.rowId, colId: columns[c + 1].id };
      if (r + 1 < rows.length) return { rowId: rows[r + 1].id, colId: columns[0].id };
      const rowId = insertRow(table, null);
      return typeof rowId === "string" && rowOf(table, rowId) ? { rowId, colId: columns[0].id } : null;
    },

    /** Whether the overlay has something of this module's to paint. */
    showing() {
      return !!(drag || resize);
    },

    /** Paint the create preview, the resize guide and the focus cell (page space). */
    draw(octx) {
      const scale = Math.max(deps.scale(), 1e-6);
      if (drag) {
        const grid = createGrid(drag);
        const width = grid.width * grid.columns;
        const height = PREVIEW_ROW * grid.rows;
        octx.save();
        octx.strokeStyle = ACCENT;
        octx.fillStyle = ACCENT_SOFT;
        octx.lineWidth = 1.5 / scale;
        octx.setLineDash([6 / scale, 4 / scale]);
        octx.fillRect(grid.x, grid.y, width, height);
        octx.beginPath();
        for (let c = 0; c <= grid.columns; c++) {
          octx.moveTo(grid.x + c * grid.width, grid.y);
          octx.lineTo(grid.x + c * grid.width, grid.y + height);
        }
        for (let r = 0; r <= grid.rows; r++) {
          octx.moveTo(grid.x, grid.y + r * PREVIEW_ROW);
          octx.lineTo(grid.x + width, grid.y + r * PREVIEW_ROW);
        }
        octx.stroke();
        octx.restore();
        return;
      }
      const table = deps.tool() === "select" ? soleTable() : null;
      if (!table) return;
      const layout = cachedLayout(table);
      octx.save();
      if (resize && resize.tableId === table.table_id) {
        const c = columnIndex(table, resize.colId);
        if (c >= 0) {
          const x = table.x + layout.colX[c + 1];
          octx.strokeStyle = ACCENT;
          octx.lineWidth = 2 / scale;
          octx.beginPath();
          octx.moveTo(x, table.y - 6 / scale);
          octx.lineTo(x, table.y + layout.height + 6 / scale);
          octx.stroke();
        }
      } else if (focus && focus.tableId === table.table_id) {
        const editing = deps.editing();
        const r = rowIndex(table, focus.rowId);
        const c = columnIndex(table, focus.colId);
        if (r >= 0 && c >= 0 && !editing) {
          const rect = cellRect(table, layout, r, c);
          octx.strokeStyle = ACCENT;
          octx.lineWidth = 2 / scale;
          octx.strokeRect(rect.x, rect.y, rect.width, rect.height);
        }
      }
      octx.restore();
    },

    /** The cell of `table` as the text editor sees it: a text-like record over its rectangle. */
    cellView(table, at) {
      if (!table || !at) return null;
      const r = rowIndex(table, at.rowId);
      const c = columnIndex(table, at.colId);
      if (r < 0 || c < 0) return null;
      const rect = cellRect(table, cachedLayout(table), r, c);
      return {
        x: rect.x,
        y: rect.y,
        width: rect.width,
        height: rect.height,
        font_size: table.font_size || TABLE_DEFAULTS.font_size,
        bold: r < (table.header_rows || 0),
        italic: false,
        color: table.text_color || TABLE_DEFAULTS.text_color,
        locked: !!table.locked,
        blocks: cellBlocks(table, at.rowId, at.colId),
        content: "",
        align: table.columns[c].align || "left",
        padding: table.cell_padding == null ? TABLE_DEFAULTS.cell_padding : table.cell_padding,
      };
    },
  };
}
