// Board-side pages (spec item 17), run by tests/test_pages_board.py under
// node: pages.js's helpers, and history.js undoing across pages against a
// stand-in for board.js (several pages; each op applies to its own page).
// Prints one JSON object: {name: result}; the pytest side asserts on it.

import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
import path from "node:path";
import { loadBoard } from "./board_harness.mjs";

const staticDir = process.argv[2];
const { Kinds, History, services, stroke } = await loadBoard(staticDir);
const Pages = await import(pathToFileURL(path.join(staticDir, "pages.js")).href);
const { applyRollback } = await import(pathToFileURL(path.join(staticDir, "rollback.js")).href);
const fixtures = process.argv[3] ? JSON.parse(readFileSync(process.argv[3], "utf8")) : {};

const out = {};

// ---------------------------------------------------------------- helpers

out.deep_links = {
  full: Pages.parseDeepLink("#page=p2&obj=t-q1&region=10,20.5,300,200"),
  page_only: Pages.parseDeepLink("page=p%202"),
  bad_region: Pages.parseDeepLink("#page=p2&region=1,2,0,4"),
  qr: Pages.parseDeepLink("#room=r&token=t&ws=9967"),
  empty: Pages.parseDeepLink(""),
  formatted: Pages.formatDeepLink({ page: "p 2", obj: "t-q1", region: { x: 10, y: 20.5, width: 300, height: 200 } }),
};

function emptyPage(pid) {
  return Kinds.ensureCollections({ page_id: pid, z_order: [] });
}

function doc3() {
  const doc = { active_page_id: "p0", pages: {} };
  for (const pid of ["p0", "p1", "p2"]) doc.pages[pid] = emptyPage(pid);
  doc.pages.p0.background = "#202020";
  doc.pages.p1.name = "Loads";
  doc.page_order = ["p0", "p1", "p2"];
  return doc;
}

{
  const doc = doc3();
  const steps = {};
  Pages.applyPageOp(doc, { op: "add_page", page_id: "p3", name: "New", position: 1 }, emptyPage);
  steps.added = { order: Pages.pageOrder(doc), background: doc.pages.p3.background, name: doc.pages.p3.name };
  Pages.applyPageOp(doc, { op: "move_page", page_id: "p0", position: 9 }, emptyPage);
  steps.moved = Pages.pageOrder(doc);
  Pages.applyPageOp(doc, { op: "rename_page", page_id: "p1", name: "" }, emptyPage);
  steps.renamed = { name: doc.pages.p1.name ?? null, label: Pages.pageLabel(doc, "p1") };
  const deleted = Pages.applyPageOp(doc, { op: "delete_page", page_id: "p0" }, emptyPage);
  steps.deleted = { deleted: deleted.deleted, order: Pages.pageOrder(doc), default: doc.active_page_id };
  steps.fallback = Pages.pageAfterDelete(["a", "b", "c"], "c", ["a", "b"]);
  steps.fallback_middle = Pages.pageAfterDelete(["a", "b", "c"], "b", ["a", "c"]);
  const last = { active_page_id: "only", pages: { only: emptyPage("only") } };
  steps.last_refused = Pages.applyPageOp(last, { op: "delete_page", page_id: "only" }, emptyPage).deleted ?? null;
  steps.unknown_order = Pages.pageOrder({ pages: { a: {}, b: {} }, page_order: ["b", "ghost"] });
  steps.new_id = /^pg-[0-9a-z]{6}$/.test(Pages.newPageId(doc));
  steps.not_a_page_op = Pages.applyPageOp(doc, { op: "add_stroke" }, emptyPage);
  out.page_ops = steps;
}

// ---------------------------------------------------------------- undo across pages

/** A board of several pages: page ops through pages.js, the rest by kind on op.page_id. */
function multiBoard() {
  const doc = doc3();
  const b = services();
  const apply = (op) => {
    if (Pages.PAGE_OPS.has(op.op)) {
      Pages.applyPageOp(doc, op, emptyPage);
      return;
    }
    const page = doc.pages[op.page_id || "p0"];
    if (op.op === "clear_page") Kinds.clearPage(page, b);
    else if (op.op === "set_background") page.background = op.color;
    else Kinds.OP_HANDLERS[op.op](page, op, b);
  };
  const history = History.create({
    page: (pid) => doc.pages[pid || "p0"] || null,
    doc: () => doc,
    applyLocal: apply,
    emit() {},
    repaint() {},
  });
  // board.js sendOp: record (inverse from the op's own page), then apply.
  const send = async (op) => {
    history.record(op);
    apply(op);
    await null;
  };
  return { doc, apply, history, send };
}

{
  const t = multiBoard();
  await t.send(stroke("s1", 0, { page_id: "p1" }));
  await t.send(stroke("s0", 0));
  // The device switched to p2 in between: undo still undoes on each op's page.
  const first = t.history.undo();
  const second = t.history.undo();
  out.undo_across_pages = {
    first_pages: first.pages,
    second_pages: second.pages,
    p0: t.doc.pages.p0.z_order.slice(),
    p1: t.doc.pages.p1.z_order.slice(),
  };
  t.history.redo();
  out.undo_across_pages.redo_p1 = t.doc.pages.p1.z_order.slice();
}

{
  const t = multiBoard();
  t.apply(stroke("a", 0, { page_id: "p1" }));
  t.apply(stroke("b", 5, { page_id: "p1" }));
  t.apply({ op: "group", group_id: "g", ids: ["a", "b"], page_id: "p1" });
  t.apply({ op: "set_background", color: "#123456", page_id: "p1" });
  await t.send({ op: "delete_page", page_id: "p1", force: true });
  const gone = Pages.pageOrder(t.doc);
  const undone = t.history.undo();
  const page = t.doc.pages.p1;
  out.undo_delete_page = {
    gone,
    applied: undone.applied,
    total: undone.total,
    order: Pages.pageOrder(t.doc),
    name: page.name,
    background: page.background,
    z: page.z_order.slice(),
    group: page.strokes.a.group_id,
  };
  t.history.redo();
  out.undo_delete_page.redone = Pages.pageOrder(t.doc);
}

{
  const t = multiBoard();
  await t.send({ op: "add_page", page_id: "p9", name: "Nine", position: 0 });
  await t.send({ op: "rename_page", page_id: "p2", name: "Notes" });
  await t.send({ op: "move_page", page_id: "p0", position: 2 });
  const after = { order: Pages.pageOrder(t.doc), name: t.doc.pages.p2.name };
  t.history.undo();
  t.history.undo();
  t.history.undo();
  out.undo_add_rename_move = {
    after,
    order: Pages.pageOrder(t.doc),
    name: t.doc.pages.p2.name ?? null,
  };
}

{
  // A step whose page another device deleted is skipped, not sent.
  const t = multiBoard();
  await t.send(stroke("s2", 0, { page_id: "p2" }));
  t.apply({ op: "delete_page", page_id: "p2", force: true });
  const result = t.history.undo();
  // Nothing of the step applies any more: history.js skips the step (null).
  out.undo_on_deleted_page = { result, order: Pages.pageOrder(t.doc), can_undo: t.history.canUndo() };
}

{
  // Redo of add_page when that id was taken meanwhile is skipped.
  const t = multiBoard();
  await t.send({ op: "add_page", page_id: "p9" });
  t.history.undo();
  t.apply({ op: "add_page", page_id: "p9", name: "Theirs" });
  const result = t.history.redo();
  out.redo_add_taken = { result, name: t.doc.pages.p9.name };
}

// ---------------------------------------------------------------- rollbacks that change pages

/** Canonical JSON: keys sorted, so two dicts compare by content. */
function canon(value) {
  if (Array.isArray(value)) return `[${value.map(canon).join(",")}]`;
  if (value && typeof value === "object") {
    return `{${Object.keys(value).sort().map((k) => `${JSON.stringify(k)}:${canon(value[k])}`).join(",")}}`;
  }
  return JSON.stringify(value);
}

/** A page as the host saves it, to compare with the board's copy (which has every kind's map). */
function normal(page) {
  const out = { z_order: page.z_order.slice(), background: page.background ?? null, name: page.name || "" };
  for (const kind of Kinds.KINDS) {
    const objs = page[kind.collection] || {};
    if (Object.keys(objs).length) out[kind.collection] = objs;
  }
  return canon(out);
}

/** What board.js applyRollbackMessage does with a real host's message, device on `shown`. */
out.rollbacks = {};
for (const [name, f] of Object.entries(fixtures)) {
  const doc = JSON.parse(JSON.stringify(f.before));
  for (const pid of Object.keys(doc.pages)) Kinds.ensureCollections(doc.pages[pid]);
  let shown = f.shown;
  if (Array.isArray(f.message.structure)) {
    const before = Pages.applyPageStructure(doc, f.message.structure, emptyPage);
    if (before && !doc.pages[shown]) shown = Pages.pageAfterDelete(before, shown, Pages.pageOrder(doc));
  }
  const known = (f.message.pages || []).filter((patch) => doc.pages[patch.page_id]);
  const b = services();
  applyRollback(Kinds, doc, { ...f.message, pages: known }, b, emptyPage);
  const order = Pages.pageOrder(doc);
  const pagesOk = order.every((pid) => normal(doc.pages[pid]) === normal(Kinds.ensureCollections(f.after.pages[pid])));
  out.rollbacks[name] = { order, shown, pages_ok: pagesOk, default: doc.active_page_id };
}

console.log(JSON.stringify(out));
