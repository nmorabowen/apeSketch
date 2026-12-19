// The board side of spec item 13 (tables), run by tests/test_tables.py: the
// kind module and history.js as in the browser, against the stand-in kind
// services of board_harness.mjs. Prints one JSON object.
//   node table_board.mjs <static dir>
import path from "node:path";
import { pathToFileURL } from "node:url";
import { loadBoard } from "./board_harness.mjs";

const staticDir = path.resolve(process.argv[2]);
const harness = await loadBoard(staticDir);
const { History } = harness;
const tool = await import(pathToFileURL(path.join(staticDir, "tabletool.js")).href);
const out = {};

function clone(v) {
  return v === undefined ? null : JSON.parse(JSON.stringify(v));
}

function p(...runs) {
  return { kind: "p", indent: 0, runs: runs.map((run) => (typeof run === "string" ? { text: run } : run)) };
}

const ADD = {
  op: "add_table",
  table_id: "tb",
  x: 10,
  y: 20,
  columns: [
    { id: "c1", width: 100 },
    { id: "c2", width: 80, align: "right" },
    { id: "c3", width: 60, align: "center" },
  ],
  rows: [
    { id: "r1", cells: { c1: "Item", c2: "Qty", c3: "Unit" } },
    { id: "r2", cells: { c1: "Bolt", c2: { content: "4", fill: "#fff4d6" } } },
    { id: "r3", cells: { c1: { blocks: [p("Nut ", { text: "M20", bold: true })] }, c3: "pc" } },
  ],
  header_rows: 1,
  author: "web-test",
  page_id: "p0",
};

function t(op) {
  return { table_id: "tb", page_id: "p0", ...op };
}

// One user action each, in order; every one is one undo step.
const STEPS = [
  [ADD],
  [t({ op: "set_cell", row_id: "r2", col_id: "c1", content: "changed" })],
  [t({ op: "set_cell", row_id: "r2", col_id: "c3", fill: "#ffd966" })],
  [t({ op: "set_cell", row_id: "r3", col_id: "c1", blocks: [p("two"), p("blocks")], fill: "#dff2e1" })],
  [t({ op: "set_cell", row_id: "r2", col_id: "c2", fill: null })],
  [t({ op: "set_cell", row_id: "r3", col_id: "c3", content: "" })],
  [t({ op: "insert_row", row_id: "n1", before: "r2", cells: { c1: "new", c3: { content: "x", fill: "#eeeeee" } } })],
  [t({ op: "insert_row", row_id: "n0", before: "r1" })],
  [t({ op: "delete_row", row_id: "r1" })],
  [t({ op: "insert_column", col_id: "k1", before: "c2", width: 70, align: "center", cells: { r2: "k" } })],
  [t({ op: "delete_column", col_id: "c1" })],
  [t({ op: "set_column", col_id: "c3", width: 200 })],
  [t({ op: "set_column", col_id: "c3", align: "right" })],
  [t({ op: "set_column", col_id: "k1", width: 90, align: "left" })],
  [
    t({
      op: "set_table_style",
      border_color: "#1565c0",
      border_width: 2,
      cell_padding: 6,
      font_size: 18,
      text_color: "#333333",
      header_fill: null,
      header_rows: 0,
    }),
  ],
  [t({ op: "set_table_style", header_rows: 9 })],
  [{ op: "move", ids: ["tb"], dx: 10, dy: 5, page_id: "p0" }],
  [t({ op: "insert_row", row_id: "end" })],
  [t({ op: "insert_column", col_id: "last" })],
  [t({ op: "delete_row", row_id: "n0" })],
  [t({ op: "delete_column", col_id: "c2" })],
  [{ op: "set_lock", ids: ["tb"], locked: true, page_id: "p0" }],
  [{ op: "set_lock", ids: ["tb"], locked: false, page_id: "p0" }],
  [{ op: "erase", ids: ["tb"], page_id: "p0" }],
];

// ---- every step forward, every undo back, every redo forward again
{
  const b = harness.board();
  const forward = [];
  for (const ops of STEPS) {
    await b.send(clone(ops));
    forward.push(clone(b.page.tables.tb));
  }
  const back = [];
  const undoOps = [];
  for (let i = 0; i < STEPS.length; i++) {
    const mark = b.sent.length;
    b.history.undo();
    undoOps.push(clone(b.sent.slice(mark)));
    back.push(clone(b.page.tables.tb));
  }
  const again = [];
  const redoOps = [];
  for (let i = 0; i < STEPS.length; i++) {
    const mark = b.sent.length;
    b.history.redo();
    redoOps.push(clone(b.sent.slice(mark)));
    again.push(clone(b.page.tables.tb));
  }
  out.steps = STEPS;
  out.forward = forward;
  out.back = back;
  out.again = again;
  out.undo_ops = undoOps;
  out.redo_ops = redoOps;
}

// ---- a locked table: every table op is a no-op here, and has no undo
{
  const b = harness.board();
  await b.send([clone(ADD)]);
  await b.send([{ op: "set_lock", ids: ["tb"], locked: true, page_id: "p0" }]);
  const before = JSON.stringify(b.page.tables.tb);
  const ops = [
    t({ op: "set_cell", row_id: "r2", col_id: "c1", content: "x" }),
    t({ op: "insert_row", row_id: "n" }),
    t({ op: "delete_row", row_id: "r2" }),
    t({ op: "insert_column", col_id: "n" }),
    t({ op: "delete_column", col_id: "c2" }),
    t({ op: "set_column", col_id: "c2", width: 50 }),
    t({ op: "set_table_style", font_size: 30 }),
  ];
  const inverses = ops.map((op) => History.invert(op, b.page).length);
  for (const op of ops) b.apply(clone(op));
  out.locked = { unchanged: JSON.stringify(b.page.tables.tb) === before, inverses };
}

// ---- undo against what another writer did meanwhile (ops applied, not sent from here).
// history.js skips a step that no longer applies and undoes the one before it,
// so each case keeps one step of its own above an anchor stroke.
async function meanwhile(mine, theirs) {
  const b = harness.board();
  b.apply(clone(ADD)); // someone else's table: not on this undo stack
  await b.send([harness.stroke("anchor", 500)]);
  await b.send(mine.map(clone));
  for (const op of theirs) b.apply(clone(op));
  const mark = b.sent.length;
  b.history.undo();
  return {
    sent: clone(b.sent.slice(mark)),
    table: clone(b.page.tables.tb),
    anchor: Boolean(b.page.strokes.anchor),
  };
}

// Mine: delete r2 (its undo puts it back, cells and all, before r3).
// Theirs: column c2 goes, and so does the row my undo would go before.
out.trimmed_insert = await meanwhile(
  [t({ op: "delete_row", row_id: "r2" })],
  [t({ op: "delete_column", col_id: "c2" }), t({ op: "delete_row", row_id: "r3" })]
);
// Mine: delete column c2. Theirs: row r2 goes, and column c3 (the anchor).
out.trimmed_column = await meanwhile(
  [t({ op: "delete_column", col_id: "c2" })],
  [t({ op: "delete_row", row_id: "r2" }), t({ op: "delete_column", col_id: "c3" })]
);
// Mine: a cell edit. Theirs: the row goes. Nothing is left to undo there, so
// the step is skipped and the one before it (the anchor stroke) is undone.
out.dropped_cell = await meanwhile(
  [t({ op: "set_cell", row_id: "r2", col_id: "c1", content: "mine" })],
  [t({ op: "delete_row", row_id: "r2" })]
);
// Mine: a new column. Theirs: locks the table. The undo may not touch it.
out.locked_undo = await meanwhile(
  [t({ op: "insert_column", col_id: "mine" })],
  [{ op: "set_lock", ids: ["tb"], locked: true, page_id: "p0" }]
);
// Mine: a column width. Theirs: the same column again. Undo puts my old width back.
out.width_undo = await meanwhile(
  [t({ op: "set_column", col_id: "c1", width: 150 })],
  [t({ op: "set_column", col_id: "c1", width: 170, align: "center" })]
);
// Mine: an inserted row. Theirs: fills one of its cells. Undo deletes the row.
out.insert_undo = await meanwhile(
  [t({ op: "insert_row", row_id: "mine", before: "r2" })],
  [t({ op: "set_cell", row_id: "mine", col_id: "c1", content: "theirs" })]
);

// ---- what the editor reads back becomes the stored form (tabletool.js tidyBlocks)
{
  const nulls = { font_size: null, bold: null, italic: null, color: null };
  out.tidy = {
    untouched_blank: tool.tidyBlocks([p({ text: "", ...nulls }), p("")]),
    text: tool.tidyBlocks([p({ text: "Load", ...nulls })]),
    rich: tool.tidyBlocks([
      p({ text: "a", ...nulls, bold: true }, { text: "", ...nulls }, { text: "b", ...nulls, color: "#c64a1a" }),
      p(""),
      p("c"),
      p(""),
      p(""),
    ]),
    list: tool.tidyBlocks([{ kind: "ul", indent: 1, runs: [{ text: "x", ...nulls }] }, { kind: "ul", indent: 0, runs: [{ text: "" }] }]),
    none: tool.tidyBlocks([]),
  };
}

console.log(JSON.stringify(out));
