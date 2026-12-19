// The board side of spec item 8 (connectors), run by tests/test_connectors.py:
// the kind module, structure.js and history.js as in the browser, against the
// stand-in kind services of board_harness.mjs. Prints one JSON object.
//   node connector_board.mjs <static dir>
import path from "node:path";
import { pathToFileURL } from "node:url";
import { loadBoard } from "./board_harness.mjs";

const staticDir = path.resolve(process.argv[2]);
const harness = await loadBoard(staticDir);
const { Kinds } = harness;
const out = {};
const sentAll = [];

const routing = await import(pathToFileURL(path.join(staticDir, "kinds", "routing.js")).href);
const connectorKind = Kinds.KIND_BY_NAME.get("connector");

function shape(id, x, y, w = 100, h = 60) {
  return { op: "add_shape", shape_id: id, x, y, width: w, height: h, page_id: "p0", content: "" };
}

function connector(extra = {}) {
  return {
    op: "add_connector",
    connector_id: "c",
    start: { object_id: "a" },
    end: { object_id: "b" },
    page_id: "p0",
    ...extra,
  };
}

/** A board like tests/test_connectors.py _board(): shapes a, b and connector c from a to b. */
async function makeBoard(extra = {}) {
  const b = harness.board();
  await b.send([shape("a", 0, 0), shape("b", 300, 100), connector(extra)]);
  return b;
}

function points(b, id = "c") {
  const conn = b.page.connectors[id];
  return routing.route(endGeom(b.page, conn.start), endGeom(b.page, conn.end), conn.route).points;
}

function endGeom(page, end) {
  if (typeof end.object_id !== "string") return { point: [end.x, end.y] };
  const box = Kinds.objectBounds(page, end.object_id);
  return box ? { box, side: end.side, anchor: end.anchor } : {};
}

function clone(v) {
  return JSON.parse(JSON.stringify(v));
}

// ---- erase a bound target, undo, redo (the host replays these ops too)
{
  const b = await makeBoard();
  const mark = b.sent.length;
  await b.send([{ op: "erase_shape", shape_id: "b", page_id: "p0" }]);
  const erased = clone(b.page.connectors.c.end);
  b.history.undo();
  const undone = clone(b.page.connectors.c.end);
  const undoneZ = b.page.z_order.slice();
  b.history.redo();
  const redone = clone(b.page.connectors.c.end);
  out.erase_undo = { erased, undone, undone_z: undoneZ, redone };
  // What the board sent from the erase on, for the host to replay on its _board().
  out.sent_against_board = [{ op: "erase_shape", shape_id: "b", page_id: "p0" }, ...b.sent.slice(mark)];
  sentAll.push(...b.sent);
}

// ---- a locked connector: the erase frees its end, the undo binds it and locks it again
{
  const b = await makeBoard({ end: { object_id: "b", side: "left", anchor: 0.25 } });
  await b.send([{ op: "set_lock", ids: ["c"], locked: true, page_id: "p0" }]);
  await b.send([{ op: "erase", ids: ["b"], page_id: "p0" }]);
  const erased = clone(b.page.connectors.c.end);
  b.history.undo();
  out.locked_rebind = {
    erased,
    undone: clone(b.page.connectors.c.end),
    locked: b.page.connectors.c.locked,
  };
  sentAll.push(...b.sent);
}

// ---- erase the connector itself while it sits below its targets; undo re-creates it bound
{
  const b = harness.board();
  await b.send([
    { op: "add_connector", connector_id: "c", start: { x: 0, y: 0 }, end: { x: 10, y: 0 }, page_id: "p0" },
    shape("a", 0, 0),
    shape("b", 300, 100),
  ]);
  await b.send([
    { op: "set_connector_ends", connector_id: "c", start: { object_id: "a" }, end: { object_id: "b" }, page_id: "p0" },
  ]);
  await b.send([{ op: "erase_connector", connector_id: "c", page_id: "p0" }]);
  b.history.undo();
  const conn = b.page.connectors.c;
  out.erase_connector_undo = {
    undone: conn ? { start: clone(conn.start), end: clone(conn.end) } : null,
    z: b.page.z_order.slice(),
  };
  sentAll.push(...b.sent);
}

// ---- clear_page and its undo
{
  const b = await makeBoard();
  await b.send([{ op: "clear_page", page_id: "p0" }]);
  const cleared = b.page.z_order.slice();
  b.history.undo();
  const conn = b.page.connectors.c;
  out.clear_undo = {
    cleared,
    undone: conn ? { start: conn.start.object_id || null, end: conn.end.object_id || null } : null,
  };
  sentAll.push(...b.sent);
}

// ---- bound ends follow the live box (a drag mutates the board's copy)
{
  const b = await makeBoard();
  const before = points(b);
  const s = b.page.shapes.b;
  s.x = 500;
  s.y = 0;
  // The kind's own routing (what draw and bounds use) reads the same live box.
  const viaKind = connectorKind.bounds(b.page.connectors.c);
  out.live = { before, after: points(b), kind_bounds_max_x: viaKind.maxX };
}

// ---- a group move shifts free ends; undo puts them back
{
  const b = await makeBoard({ end: { x: 500, y: 30 } });
  await b.send([{ op: "group", group_id: "g", ids: ["a", "c"], page_id: "p0" }]);
  await b.send([{ op: "move", ids: ["g"], dx: 10, dy: 20, page_id: "p0" }]);
  const moved = clone(b.page.connectors.c.end);
  b.history.undo();
  out.group_move = { moved, undone: clone(b.page.connectors.c.end) };
  sentAll.push(...b.sent);
}

// ---- bound to an equation: follows it, is freed when it goes, binds again on undo
{
  const b = harness.board();
  await b.send([
    shape("a", 0, 0),
    {
      op: "add_equation",
      equation_id: "eq",
      source: "M_u <= phi M_n",
      x: 300,
      y: 100,
      width: 140,
      height: 26,
      page_id: "p0",
    },
    connector({ end: { object_id: "eq", side: "left" } }),
  ]);
  const before = points(b);
  await b.send([{ op: "move", ids: ["eq"], dx: 100, dy: 50, page_id: "p0" }]);
  const moved = points(b);
  await b.send([{ op: "erase", ids: ["eq"], page_id: "p0" }]);
  const erased = clone(b.page.connectors.c.end);
  b.history.undo();
  out.equation = {
    before,
    moved,
    erased,
    undone: clone(b.page.connectors.c.end),
    back: !!(b.page.equations && b.page.equations.eq),
  };
  sentAll.push(...b.sent);
}

// ---- applicable mirrors the host's refusals
{
  const b = await makeBoard();
  await b.send([
    { op: "add_connector", connector_id: "c2", start: { x: 0, y: 0 }, end: { x: 5, y: 5 }, page_id: "p0" },
  ]);
  const ok = (op) => !!harness.History.applicable(op, b.page);
  const fine = ok({ op: "set_connector_ends", connector_id: "c", end: { object_id: "a", side: "top" } });
  const toMissing = ok({ op: "set_connector_ends", connector_id: "c", end: { object_id: "zz" } });
  const toConnector = ok({ op: "set_connector_ends", connector_id: "c", end: { object_id: "c2" } });
  const toSelf = ok({ op: "set_connector_ends", connector_id: "c", end: { object_id: "c" } });
  await b.send([{ op: "set_lock", ids: ["c"], locked: true, page_id: "p0" }]);
  out.applicable = {
    locked_style: ok({ op: "set_connector_style", connector_id: "c", color: "#ff0000" }),
    locked_ends: ok({ op: "set_connector_ends", connector_id: "c", end: { x: 1, y: 1 } }),
    to_missing: toMissing,
    to_connector: toConnector,
    to_self: toSelf,
    fine,
  };
}

// ---- the board's add_connector refuses what the host refuses
{
  const b = await makeBoard();
  await b.send([
    { op: "add_connector", connector_id: "c3", start: { object_id: "c" }, end: { x: 1, y: 1 }, page_id: "p0" },
    { op: "add_connector", connector_id: "c4", start: { object_id: "nope" }, end: { x: 1, y: 1 }, page_id: "p0" },
    { op: "add_connector", connector_id: "c5", start: { object_id: "c5" }, end: { x: 1, y: 1 }, page_id: "p0" },
  ]);
  out.refused_adds = Object.keys(b.page.connectors).filter((id) => id !== "c");
}

out.sent = sentAll;
console.log(JSON.stringify(out));
