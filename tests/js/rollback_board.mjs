// The board's side of a rollback (static/rollback.js), run by
// tests/test_rollback_board.py under node: the kind registry and rollback.js
// as they run in the browser, fed what a real host sent for every scenario of
// tests/revkit.py. Usage: node rollback_board.mjs <static dir> <fixture.json>
// Prints one JSON object: {scenario: {ok, diff?}, ...} plus the hand-built
// cases under "_cases".

import { readFileSync } from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { loadBoard } from "./board_harness.mjs";

const staticDir = process.argv[2];
const fixtures = JSON.parse(readFileSync(process.argv[3], "utf8"));
const { Kinds, services } = await loadBoard(staticDir);
const { applyRollback } = await import(pathToFileURL(path.join(staticDir, "rollback.js")).href);

/** Canonical JSON: keys sorted, so two dicts compare by content. */
function canon(value) {
  if (Array.isArray(value)) return `[${value.map(canon).join(",")}]`;
  if (value && typeof value === "object") {
    return `{${Object.keys(value).sort().map((k) => `${JSON.stringify(k)}:${canon(value[k])}`).join(",")}}`;
  }
  return JSON.stringify(value);
}

/** A page as the host saves it, for comparing with the board's copy (which has every kind's map). */
function normal(page) {
  const out = { z_order: page.z_order.slice(), background: page.background };
  for (const kind of Kinds.KINDS) {
    const objs = page[kind.collection] || {};
    if (Object.keys(objs).length) out[kind.collection] = objs;
  }
  return canon(out);
}

function boardPage(saved) {
  return Kinds.ensureCollections(JSON.parse(JSON.stringify(saved)));
}

const out = {};
for (const [name, f] of Object.entries(fixtures)) {
  const document = { active_page_id: "p0", pages: { p0: boardPage(f.before) } };
  const erased = [];
  const b = services();
  b.objectErased = (kind, id) => erased.push(`${kind}:${id}`);
  const msg = { type: "rollback", rev: 99, author: "x", note: "", reverts: 1, pages: f.patch };
  const result = applyRollback(Kinds, document, msg, b, (id) => Kinds.ensureCollections({ page_id: id, z_order: [] }));
  const got = normal(document.pages.p0);
  const want = normal(boardPage(f.after));
  out[name] = got === want ? { ok: true } : { ok: false, got, want };
  if (f.after.background !== f.before.background) {
    out[name].background = result.backgrounds.p0 === f.after.background;
  }
}

// A stroke the board begun that the host has not heard of yet keeps its place.
{
  const f = fixtures[Object.keys(fixtures).find((n) => fixtures[n].patch[0] && fixtures[n].patch[0].z_order)];
  const page = boardPage(f.before);
  page.strokes.live = { id: "live", kind: "stroke", z: 99, points: [[0, 0, 0, 0.5]], open: true, group_id: null, locked: false };
  page.z_order.push("live");
  const document = { active_page_id: "p0", pages: { p0: page } };
  applyRollback(Kinds, document, { pages: f.patch }, services());
  out._cases = {
    local_stroke_kept: page.z_order[page.z_order.length - 1] === "live" && !!page.strokes.live,
    open_flag_kept: page.strokes.live.open === true,
  };
}

// An id the patch removes leaves the selection (objectErased), once.
{
  const document = { active_page_id: "p0", pages: { p0: boardPage({ page_id: "p0", z_order: ["a"], strokes: {
    a: { id: "a", kind: "stroke", z: 0, points: [], group_id: null, locked: false } } }) } };
  const seen = [];
  const b = services();
  b.objectErased = (kind, id) => seen.push(`${kind}:${id}`);
  applyRollback(Kinds, document, { pages: [{ page_id: "p0", remove: ["a", "nope"], z_order: [] }] }, b);
  out._cases.erased_reported = seen;
  out._cases.removed = !document.pages.p0.strokes.a && document.pages.p0.z_order.length === 0;
}

// A page the board does not have yet is made.
{
  const document = { active_page_id: "p0", pages: {} };
  applyRollback(Kinds, document, { pages: [{ page_id: "p1", z_order: [], background: "#101010" }] }, services());
  out._cases.page_made = !!document.pages.p1 && document.pages.p1.background === "#101010";
}

console.log(JSON.stringify(out));
