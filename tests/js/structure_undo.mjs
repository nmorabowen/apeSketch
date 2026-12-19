// Board-side structure and undo checks (spec item 10), run by
// tests/test_structure_board.py under node. The kind modules and history.js
// run here as they do in the browser, against a stand-in for board.js's kind
// services (the z helpers mirror Page.add / insert_above / restack / remove).
// Prints one JSON object: {name: result}; the pytest side asserts on it.

import { pathToFileURL } from "node:url";
import path from "node:path";

const staticDir = process.argv[2];
const Kinds = (await import(pathToFileURL(path.join(staticDir, "kinds", "index.js")).href)).default;
await import(pathToFileURL(path.join(staticDir, "history.js")).href);
const History = globalThis.ApeSketchHistory;
History.useKinds(Kinds);

function services() {
  const b = {
    pageObjectOf: (page, id) => Kinds.objectOf(page, id),
    pushZ(page, id, kindName, obj) {
      if (Kinds.objectOf(page, id)) return false;
      obj.id = id;
      obj.kind = kindName;
      if (obj.group_id === undefined) obj.group_id = null;
      if (obj.locked === undefined) obj.locked = false;
      page.z_order.push(id);
      page[Kinds.KIND_BY_NAME.get(kindName).collection][id] = obj;
      return true;
    },
    insertZAbove(page, id, kindName, obj, refId) {
      if (Kinds.objectOf(page, id)) return false;
      const at = page.z_order.indexOf(refId);
      if (at < 0) return false;
      obj.id = id;
      obj.kind = kindName;
      if (obj.group_id === undefined) obj.group_id = null;
      if (obj.locked === undefined) obj.locked = false;
      page.z_order.splice(at + 1, 0, id);
      page[Kinds.KIND_BY_NAME.get(kindName).collection][id] = obj;
      return true;
    },
    dropZ(page, id) {
      page.z_order = page.z_order.filter((other) => other !== id);
      for (const kind of Kinds.KINDS) {
        if (typeof kind.forget !== "function") continue;
        for (const obj of Object.values(Kinds.objectsOf(page, kind))) kind.forget(obj, id);
      }
    },
    setZOrder(page, order) {
      page.z_order = order.slice();
    },
    removeObject(page, id) {
      const kind = Kinds.kindOf(page, id);
      if (!kind) return;
      delete page[kind.collection][id];
      b.dropZ(page, id);
    },
    touchZ() {},
    objectErased() {},
    textStyleChanged() {},
    ensureImageAsset() {},
    editingTextId: null,
    textFontsReady: false,
  };
  return b;
}

function board() {
  const page = Kinds.ensureCollections({ page_id: "p0", z_order: [] });
  const b = services();
  const apply = (op) => Kinds.OP_HANDLERS[op.op](page, op, b);
  const sent = [];
  const history = History.create({
    page: () => page,
    applyLocal: apply,
    emit: (ops) => sent.push(...ops),
    repaint() {},
  });
  // What board.js sendOp / sendOps do: record the inverses, then apply.
  // One user action per call: history.js closes the undo step in a microtask.
  const send = async (ops) => {
    const undo = [];
    for (let i = ops.length - 1; i >= 0; i--) undo.push(...History.invert(ops[i], page));
    history.recordInverse(undo);
    for (const op of ops) apply(op);
    await null;
  };
  return { page, apply, send, history, sent };
}

function stroke(id, x, extra = {}) {
  return {
    op: "add_stroke",
    stroke_id: id,
    page_id: "p0",
    author: "web-test",
    points: [[x, 0, 0, 0.5], [x + 10, 10, 1, 0.5]],
    ...extra,
  };
}

const out = {};

// Bug 1: undoing an erase puts the object back where it was, not on top.
{
  const t = board();
  for (const id of ["a", "b", "c"]) t.apply(stroke(id, 0));
  await t.send([{ op: "erase_stroke", stroke_id: "a", page_id: "p0" }]);
  const erased = t.page.z_order.slice();
  t.history.undo();
  const undone = t.page.z_order.slice();
  t.history.redo();
  out.undo_erase = { erased, undone, redone: t.page.z_order.slice() };
}

// Bug 2: a partial erase splits LONG (under `cross`) into LONG + piece;
// undo then redo keeps the piece directly above LONG.
{
  const t = board();
  for (const id of ["a", "b", "LONG", "cross"]) t.apply(stroke(id, 0));
  await t.send([
    { op: "replace_stroke_points", stroke_id: "LONG", page_id: "p0", points: [[0, 0, 0, 0.5], [1, 1, 1, 0.5]] },
    { ...stroke("piece", 5), above: "LONG" },
  ]);
  const erased = t.page.z_order.slice();
  t.history.undo();
  const undone = t.page.z_order.slice();
  t.history.redo();
  out.partial_erase = { erased, undone, redone: t.page.z_order.slice() };
}

// The generic erase of a grouped object in a frame: undo puts it back in
// place, in its group and its frame.
{
  const t = board();
  for (const id of ["a", "b", "c"]) t.apply(stroke(id, 0));
  t.apply({ op: "group", group_id: "g", ids: ["a", "b"], page_id: "p0" });
  t.apply({
    op: "add_frame", frame_id: "f", x: -10, y: -10, width: 100, height: 100, children: ["a", "c"], page_id: "p0",
  });
  await t.send([{ op: "erase", ids: ["a"], page_id: "p0" }]);
  const frameAfter = t.page.frames.f.children.slice();
  t.history.undo();
  out.erase_restores_structure = {
    frame_after_erase: frameAfter,
    z: t.page.z_order.slice(),
    group: t.page.strokes.a.group_id,
    frame: t.page.frames.f.children.slice().sort(),
  };
}

// Moving a frame moves its children; undo moves them back.
{
  const t = board();
  t.apply(stroke("s", 0));
  t.apply({ op: "add_frame", frame_id: "f", x: 0, y: 0, width: 50, height: 50, children: ["s"], page_id: "p0" });
  await t.send([{ op: "move", ids: ["f"], dx: 10, dy: 5, page_id: "p0" }]);
  const moved = { frame: [t.page.frames.f.x, t.page.frames.f.y], stroke: t.page.strokes.s.points[0].slice(0, 2) };
  t.history.undo();
  out.move_frame = {
    moved,
    undone: { frame: [t.page.frames.f.x, t.page.frames.f.y], stroke: t.page.strokes.s.points[0].slice(0, 2) },
  };
}

// reorder and its undo, for every target.
{
  const results = {};
  for (const to of ["front", "back", "forward", "backward", 1]) {
    const t = board();
    for (const id of ["a", "b", "c", "d"]) t.apply(stroke(id, 0));
    await t.send([{ op: "reorder", ids: ["b"], to, page_id: "p0" }]);
    const after = t.page.z_order.slice();
    t.history.undo();
    results[String(to)] = { after, undone: t.page.z_order.slice() };
  }
  out.reorder = results;
}

// set_lock: undo gives each object its own earlier state; a locked object refuses move and erase.
{
  const t = board();
  for (const id of ["a", "b"]) t.apply(stroke(id, 0));
  t.apply({ op: "set_lock", ids: ["a"], locked: true, page_id: "p0" });
  await t.send([{ op: "set_lock", ids: ["a", "b"], locked: true, page_id: "p0" }]);
  const both = [t.page.strokes.a.locked, t.page.strokes.b.locked];
  t.apply({ op: "move", ids: ["a"], dx: 5, dy: 5, page_id: "p0" });
  t.apply({ op: "erase", ids: ["b"], page_id: "p0" });
  const kept = { a_x: t.page.strokes.a.points[0][0], b: !!t.page.strokes.b };
  t.history.undo();
  out.lock = { both, kept, undone: [t.page.strokes.a.locked, t.page.strokes.b.locked] };
}

// group / ungroup and their undo.
{
  const t = board();
  for (const id of ["a", "b", "c"]) t.apply(stroke(id, 0));
  await t.send([{ op: "group", group_id: "g", ids: ["a", "b"], page_id: "p0" }]);
  const grouped = Kinds.groupMembers(t.page, "g");
  await t.send([{ op: "ungroup", ids: ["g"], page_id: "p0" }]);
  const ungrouped = Kinds.groupMembers(t.page, "g");
  t.history.undo();
  const regrouped = Kinds.groupMembers(t.page, "g");
  t.history.undo();
  out.group = { grouped, ungrouped, regrouped, undone: Kinds.groupMembers(t.page, "g") };
}

// clear_page undo brings back groups, frames and locks too.
{
  const t = board();
  for (const id of ["a", "b"]) t.apply(stroke(id, 0));
  t.apply({ op: "group", group_id: "g", ids: ["a", "b"], page_id: "p0" });
  t.apply({ op: "add_frame", frame_id: "f", x: 0, y: 0, width: 50, height: 50, children: ["a"], page_id: "p0" });
  t.apply({ op: "set_lock", ids: ["f"], locked: true, page_id: "p0" });
  const before = t.page.z_order.slice();
  const ops = History.invert({ op: "clear_page", page_id: "p0" }, t.page);
  for (const kind of Kinds.KINDS) t.page[kind.collection] = {};
  t.page.z_order = [];
  for (const op of ops) t.apply(op);
  out.clear_page = {
    before,
    z: t.page.z_order.slice(),
    group: Kinds.groupMembers(t.page, "g"),
    frame: t.page.frames.f.children.slice(),
    locked: t.page.frames.f.locked,
  };
}

// A kind registered later is moved, locked, grouped and restacked through the registry.
{
  const t = board();
  t.apply(stroke("a", 0));
  t.apply({ op: "add_text", text_id: "t", x: 1, y: 2, width: 30, height: 10, text: "x", page_id: "p0" });
  await t.send([{ op: "group", group_id: "g", ids: ["a", "t"], page_id: "p0" }]);
  await t.send([{ op: "move", ids: ["g"], dx: 3, dy: 4, page_id: "p0" }]);
  out.group_move = { text: [t.page.texts.t.x, t.page.texts.t.y], stroke: t.page.strokes.a.points[0].slice(0, 2) };
}

console.log(JSON.stringify(out));
