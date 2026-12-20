// The board's side of the pages / questions / ids review fixes, run by
// tests/test_pages_review_board.py under node with what a real host sent.
// A stand-in for board.js applies ops as its applyLocalOp does (page ops
// through pages.js, every other op through the kind's handler, connector ends
// pinned around an erase). Prints one JSON object: {name: result}.

import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
import path from "node:path";
import { loadBoard } from "./board_harness.mjs";

const staticDir = process.argv[2];
const { Kinds, services } = await loadBoard(staticDir);
const load = async (name) => import(pathToFileURL(path.join(staticDir, name)).href);
const Pages = await load("pages.js");
const { applyRollback } = await load("rollback.js");
const Table = await load("kinds/table.js");
const Answers = await load("kinds/answers.js");
const fixtures = JSON.parse(readFileSync(process.argv[3], "utf8"));

const out = {};
const PEN = new Set(["begin_stroke", "append_points", "end_stroke"]);

function emptyPage(pid) {
  return Kinds.ensureCollections({ page_id: pid, z_order: [] });
}

/** What board.js applySnapshotMessage makes of a host's document. */
function fromHost(document) {
  const doc = Pages.hardenPages(JSON.parse(JSON.stringify(document)));
  for (const pid of Object.keys(doc.pages)) emptyPageLike(doc.pages[pid]);
  return doc;
}

function emptyPageLike(page) {
  Kinds.ensureCollections(page);
  if (!Array.isArray(page.z_order)) page.z_order = [];
  return page;
}

/** board.js applyLocalOp, without paint. */
function apply(doc, op) {
  if (Pages.PAGE_OPS.has(op.op)) {
    Pages.applyPageOp(doc, op, emptyPage);
    return;
  }
  const pid = op.page_id || "p0";
  if (!doc.pages[pid]) doc.pages[pid] = emptyPage(pid);
  const page = emptyPageLike(doc.pages[pid]);
  const pins = PEN.has(op.op) ? null : Kinds.pinErased(page, op);
  const handler = Kinds.OP_HANDLERS[op.op];
  if (handler) handler(page, op, services());
  else if (op.op === "set_background") page.background = op.color;
  if (pins) Kinds.releaseBindings(page, pins);
}

function prototypeClean() {
  const plain = {};
  return Object.keys(Object.prototype).length === 0 && plain.z_order === undefined
    && plain.texts === undefined && Object.getPrototypeOf(plain) === Object.prototype;
}

// ---------------------------------------------------------------- maps keyed by wire ids

{
  const maps = {};
  const doc = Pages.hardenPages(JSON.parse(JSON.stringify({ active_page_id: "p0", pages: { p0: emptyPage("p0") } })));
  for (const pid of ["constructor", "toString", "__proto__"]) {
    Pages.applyPageOp(doc, { op: "add_page", page_id: pid, name: "" }, emptyPage);
  }
  maps.proto_pages = Pages.pageOrder(doc);
  // An agent writes on page "__proto__" (an old host took it).
  apply(doc, { op: "add_text", text_id: "t1", content: "hi", x: 0, y: 0, width: 10, height: 10, page_id: "__proto__" });
  maps.fresh_page_texts = Object.keys(emptyPage("p9").texts);
  const doc2 = JSON.parse(JSON.stringify({ active_page_id: "p0", pages: { p0: emptyPage("p0"), p1: emptyPage("p1") }, page_order: ["p0", "p1"] }));
  Pages.applyPageOp(doc2, { op: "delete_page", page_id: "valueOf" }, emptyPage);
  maps.valueOf_delete = Pages.pageOrder(doc2);
  // A page as JSON.parse leaves it (plain maps): kindOf / objectOf still see own entries only.
  const plainPage = JSON.parse(JSON.stringify(emptyPage("p0")));
  maps.kind_of_constructor = Kinds.kindOf(plainPage, "constructor");
  maps.object_of_toString = Kinds.objectOf(plainPage, "toString");
  const table = JSON.parse('{"rows": [{"id": "r1", "cells": {}}], "columns": [{"id": "c1"}]}');
  maps.cell_constructor = Table.cellOf(table, "r1", "constructor");
  maps.prototype_clean = prototypeClean();
  out.maps = maps;
}

{
  const doc = fromHost(fixtures.old_file);
  const page = doc.pages.p0;
  const kinds = Object.create(null); // keyed by "__proto__" too
  for (const id of ["__proto__", "toString"]) kinds[id] = (Kinds.kindOf(page, id) || {}).name || null;
  apply(doc, { op: "erase", ids: ["toString"], page_id: "p0" });
  apply(doc, { op: "move", ids: ["__proto__"], dx: 5, dy: 5, page_id: "p0" });
  out.old_file = {
    order: Pages.pageOrder(doc),
    kinds,
    after_erase: page.z_order.slice(),
    moved_x: Kinds.objectOf(page, "__proto__").x,
    prototype_clean: prototypeClean(),
  };
}

// ---------------------------------------------------------------- the default page

{
  const f = fixtures.settle;
  const doc = fromHost(f.before);
  for (const op of f.ops) apply(doc, op);
  out.settle = { order: Pages.pageOrder(doc), default: doc.active_page_id, x_background: doc.pages.x.background };
}

{
  const f = fixtures.default_back;
  const doc = fromHost(f.before);
  Pages.applyPageStructure(doc, f.message.structure, emptyPage);
  out.default_back = { order: Pages.pageOrder(doc), default: doc.active_page_id };
}

// ---------------------------------------------------------------- ops on their way during a rollback

function inFlightCase(f) {
  const doc = fromHost(f.start);
  const log = [];
  let seen = f.start_rev;
  const heard = (msg) => {
    for (const op of msg.ops) apply(doc, op);
    seen = Math.max(seen, msg.rev);
  };
  const send = () => {
    apply(doc, f.local);
    log.push({ op: f.local, seen });
  };
  if (f.sent_before) {
    send();
    heard(f.agent_batch);
  } else {
    heard(f.agent_batch);
    send();
  }
  const known = f.rollback.pages.filter((patch) => doc.pages[patch.page_id]);
  applyRollback(Kinds, doc, { ...f.rollback, pages: known }, services(), emptyPage, log);
  const page = doc.pages.p0;
  const view = {};
  for (const id of ["X", "Y"]) {
    const t = Kinds.objectOf(page, id);
    view[id] = { x: t.x, y: t.y, content: t.content };
  }
  return view;
}

out.in_flight = inFlightCase(fixtures.in_flight);
out.in_flight_two = inFlightCase(fixtures.in_flight_two);
out.sent_before = inFlightCase(fixtures.sent_before);

{
  const f = fixtures.page_in_flight;
  const run = (withLog) => {
    const doc = fromHost(f.start);
    apply(doc, f.local);
    const log = withLog ? [{ op: f.local, seen: f.rev }] : [];
    const keep = (pid) => (withLog ? [{ op: f.local, seen: f.rev }] : [])
      .some(({ op }) => op.op === "add_page" && op.page_id === pid);
    Pages.applyPageStructure(doc, f.rollback.structure, emptyPage, keep);
    const known = f.rollback.pages.filter((patch) => doc.pages[patch.page_id]);
    applyRollback(Kinds, doc, { ...f.rollback, pages: known }, services(), emptyPage, log);
    return Pages.pageOrder(doc);
  };
  // Heard before the board sent anything: the log is empty and nothing is kept.
  const before = fromHost(f.start);
  Pages.applyPageStructure(before, f.rollback.structure, emptyPage);
  out.page_in_flight = { order: run(true), without_log: Pages.pageOrder(before) };
}

// ---------------------------------------------------------------- answers and names

{
  const f = fixtures.answers;
  const doc = fromHost(f.start);
  for (const op of f.ops) apply(doc, op);
  const page = doc.pages.p0;
  const links = {};
  for (const map of [page.strokes, page.texts]) {
    for (const [id, obj] of Object.entries(map)) if (obj.answer_of) links[id] = obj.answer_of;
  }
  const countEmpty = Answers.answerIds(page, "q1").length;
  apply(doc, { op: "set_text_content", text_id: "t-empty", content: "typed", page_id: "p0" });
  out.answers = { links, count_empty: countEmpty, count_typed: Answers.answerIds(page, "q1").length };
}

out.names = fixtures.names.raw.map((name) => Pages.cleanPageName(name));

{
  const two = { active_page_id: "p0", pages: { p0: emptyPage("p0"), p1: emptyPage("p1") } };
  const one = { active_page_id: "p0", pages: { p0: emptyPage("p0") } };
  out.takes_page = {
    own_delete: Pages.takesPage(two, { op: "delete_page", page_id: "p1" }, "p1"),
    other_page: Pages.takesPage(two, { op: "delete_page", page_id: "p1" }, "p0"),
    last_page: Pages.takesPage(one, { op: "delete_page", page_id: "p0" }, "p0"),
    rename: Pages.takesPage(two, { op: "rename_page", page_id: "p1", name: "x" }, "p1"),
    drops: Pages.structureDrops([{ page_id: "p0" }], "p1"),
    listed: Pages.structureDrops([{ page_id: "p1" }], "p1"),
    kept: Pages.structureDrops([{ page_id: "p0" }], "p1", () => true),
  };
}

process.stdout.write(JSON.stringify(out));
