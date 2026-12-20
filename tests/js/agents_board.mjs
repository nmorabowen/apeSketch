// The board's agent cursors (static/presence.js) and Agents panel
// (static/agentpanel.js), run by tests/test_agents_board.py under node.
// Usage: node agents_board.mjs <static dir>. Prints {case: result}.

import path from "node:path";
import { pathToFileURL } from "node:url";
import { loadBoard } from "./board_harness.mjs";

const staticDir = process.argv[2];
const { Kinds } = await loadBoard(staticDir);
const load = (name) => import(pathToFileURL(path.join(staticDir, name)).href);
const presence = await load("presence.js");
const panel = await load("agentpanel.js");

const out = {};

// ---------------------------------------------------------------- presence

{
  let now = 1000;
  const store = presence.createPresence(() => now);
  store.set([
    { actor: "agent:a#1", label: "a", page_id: "p0", x: 10, y: 20, expires_in: 5 },
    { actor: "agent:b#1", page_id: "p0", x: 1, y: 2, expires_in: 2 },
    { actor: "agent:c#1", page_id: "p1", x: 1, y: 2, expires_in: 5 },
    { actor: "agent:d#1", page_id: "p0", x: 1, y: 2, expires_in: 0 }, // already over
    { actor: "agent:e#1", page_id: "p0", x: "no", y: 2, expires_in: 5 }, // not a point
    null,
  ]);
  const first = store.live("p0").map((c) => c.actor);
  const next = store.nextExpiry();
  const label = store.live("p0").find((c) => c.actor === "agent:b#1").label;
  now += 2500; // b lapses, a stays
  const later = store.live("p0").map((c) => c.actor);
  now += 3000;
  const end = { live: store.live("p0").length, next: store.nextExpiry(), size: store.size };
  store.set([{ actor: "agent:a#1", page_id: "p0", x: 0, y: 0, expires_in: 5 }]);
  store.set([]); // a presence message is the whole list
  out.presence = { first, next, label, later, end, replaced: store.size };
  out.colors = {
    same: presence.colorFor("agent:a#1") === presence.colorFor("agent:a#1"),
    palette: presence.PALETTE.includes(presence.colorFor("agent:zz#9")),
  };
}

{
  // Drawing: only overlay calls, sizes in screen pixels (divided by the zoom).
  const calls = [];
  const ctx = new Proxy({ measureText: (s) => ({ width: s.length * 6 }) }, {
    get(target, prop) {
      if (prop in target) return target[prop];
      return (...args) => calls.push([String(prop), args]);
    },
    set(target, prop, value) {
      calls.push([`set ${String(prop)}`, [value]]);
      return true;
    },
  });
  presence.drawCursors(ctx, [{ actor: "agent:a#1", label: "agent a", x: 100, y: 50 }], 2, (s) => `${s}px x`);
  const texts = calls.filter(([n]) => n === "fillText").map(([, a]) => a[0]);
  const fonts = calls.filter(([n]) => n === "set font").map(([, a]) => a[0]);
  out.draw = {
    texts,
    fonts,
    balanced: calls.filter(([n]) => n === "save").length === calls.filter(([n]) => n === "restore").length,
    tip: calls.find(([n]) => n === "moveTo")[1],
  };
}

// ---------------------------------------------------------------- the panel

const rev = (n, author, extra = {}) => ({
  rev: n, kind: "batch", author, note: `note ${n}`, ops: 2, touched: { p0: [`o${n}`, `p${n}`] }, pages: [], ...extra,
});
{
  const journal = [
    rev(1, "nico"),
    rev(2, "agent:a#1"),
    rev(3, "agent:b#1"),
    rev(4, "agent:a#1", { reverts: 2, note: "revert r2" }), // took r2 back
    rev(5, "agent:a#1"),
    rev(6, "nico", { reverts: 5 }),
    rev(7, "nico", { reverts: 6 }), // took the person's rollback back: r5 is on the board again
    rev(8, "agent:a#1", { reverts: 3 }),
    rev(9, "agent:c#1", { touched: { p0: ["x"], p1: ["y", "z"] } }),
  ];
  const rows = panel.recentAgentBatches(journal);
  out.recent = {
    revs: rows.map((r) => r.rev),
    who: rows[0].who,
    objects: rows[0].objects,
    limited: panel.recentAgentBatches(journal, 1).map((r) => r.rev),
    empty: panel.recentAgentBatches([]).length,
  };
  // A chain of rollbacks on one batch: r5, r6 undoes r5, r7 undoes r6, r8 undoes r7.
  const r5 = rev(5, "agent:a#1");
  const back = (n, reverts) => rev(n, "nico", { reverts, note: `revert r${reverts}` });
  const chain = (...more) => panel.recentAgentBatches([r5, ...more]).map((r) => [r.rev, r.target, r.backBy]);
  const live = panel.recentAgentBatches([r5, back(6, 5), back(7, 6)])[0];
  out.chain = {
    plain: chain(),
    gone: chain(back(6, 5)),
    back: chain(back(6, 5), back(7, 6)),
    gone_again: chain(back(6, 5), back(7, 6), back(8, 7)),
    back_again: chain(back(6, 5), back(7, 6), back(8, 7), back(9, 8)),
    title: panel.undoTitle(live),
    title_plain: panel.undoTitle(rows[0]),
    done: panel.undoneText(live),
  };
  out.ago = [panel.agoText(2000), panel.agoText(30000), panel.agoText(5 * 60000), panel.agoText(3 * 3600000), panel.agoText(-1), panel.agoText(NaN)];
}

{
  const page = Kinds.ensureCollections({ page_id: "p0", z_order: ["t1"] });
  page.texts.t1 = { id: "t1", kind: "text", content: "Dead load\nsecond line is long enough to be cut", z: 0 };
  const labelOf = (id) => panel.objectLabel(Kinds, page, id);
  const refuse = (body, status = 409) => panel.refusalText(status, body, 7, labelOf);
  out.refusal = {
    conflict: refuse({ error: "revert_refused", reason: "conflict", changed: ["t1", "gone"], pages: [] }),
    background: refuse({ error: "revert_refused", reason: "conflict", changed: [], pages: ["p0"] }),
    many: refuse({ error: "revert_refused", reason: "conflict", changed: ["a", "b", "c", "d", "e"], pages: [] }),
    old: refuse({ error: "revert_refused", reason: "no_records" }),
    reverted: refuse({ error: "revert_refused", reason: "reverted", reverted_by: 12 }),
    empty: refuse({ error: "revert_refused", reason: "empty" }),
    unknown: refuse({ error: "revert_refused", reason: "unknown" }, 404),
    other: refuse({ error: "bad", message: "something broke" }, 400),
    nobody: panel.refusalText(500, null, 7, labelOf),
    ids: panel.refusalIds({ error: "revert_refused", changed: ["t1"] }),
    no_ids: panel.refusalIds({ error: "stale" }),
    label_text: labelOf("t1"),
    label_gone: labelOf("zz"),
  };
}

// The panel with a small stand-in for the DOM.
function fakeElement(tag) {
  const el = {
    tag,
    children: [],
    className: "",
    textContent: "",
    title: "",
    disabled: false,
    attrs: {},
    listeners: {},
    classList: { toggle(name, on) { el.flags = { ...(el.flags || {}), [name]: !!on }; } },
    setAttribute(k, v) { el.attrs[k] = v; },
    addEventListener(type, fn) { el.listeners[type] = fn; },
    append(...kids) { el.children.push(...kids); },
    appendChild(kid) { el.children.push(kid); },
  };
  Object.defineProperty(el, "textContent", {
    get() { return el._text || ""; },
    set(value) { el._text = value; if (value === "") el.children = []; },
  });
  return el;
}
globalThis.document = { createElement: fakeElement };

{
  let now = 1_000_000;
  const list = fakeElement("div");
  const note = fakeElement("div");
  const statuses = [];
  const selected = [];
  let reverts = [];
  let journal = [rev(1, "nico"), rev(2, "agent:a#1"), rev(3, "agent:b#1")];
  let answer = { status: 200, body: { rev: 4 } };
  const p = panel.createAgentPanel({
    list,
    note,
    clock: () => now,
    fetchRevisions: async () => journal,
    revert: async (r) => {
      reverts.push(r);
      if (answer && answer.status === 200) journal = [...journal, rev(journal.length + 1, "nico", { reverts: r })];
      return answer;
    },
    labelOf: (id) => `object ${id}`,
    selectIds: (ids) => { selected.push(ids); return ids.length; },
    status: (t) => statuses.push(t),
  });
  p.heard({ type: "batch", rev: 3 });
  now += 3 * 60_000;
  p.setOpen(true);
  await new Promise((r) => setTimeout(r, 5));
  const rowText = () => list.children.map((item) => {
    const [meta, button] = item.children;
    return { name: meta.children[0].textContent, when: meta.children[1].textContent, button: button.textContent };
  });
  out.panel = { rows: rowText(), note_open: note.textContent };

  // Undo the newest one: success.
  list.children[0].children[1].listeners.click();
  await new Promise((r) => setTimeout(r, 5));
  out.panel.undone = { reverts: reverts.slice(), status: statuses[statuses.length - 1] };

  // A refusal names the object, selects it and shows the words in the panel.
  answer = { status: 409, body: { error: "revert_refused", reason: "conflict", changed: ["t1"], pages: [], rev: 2 } };
  list.children[0].children[1].listeners.click(); // the newest listed is now r2
  await new Promise((r) => setTimeout(r, 5));
  out.panel.refused = { reverts: reverts.slice(), selected: selected.slice(), note: note.textContent, error: note.flags.error };

  // A network failure is said too, and the panel stays usable.
  answer = null;
  list.children[0].children[1].listeners.click();
  await new Promise((r) => setTimeout(r, 5));
  out.panel.failed = note.textContent;
  out.panel.still_rows = list.children.length;
}

// A batch that was undone and brought back: Undo rolls back the rollback that
// brought it back, which is what the host accepts (it refuses r5 as "reverted").
{
  const list = fakeElement("div");
  const note = fakeElement("div");
  const statuses = [];
  const asked = [];
  let journal = [
    rev(5, "agent:a#1"),
    rev(6, "nico", { reverts: 5, note: "revert r5" }),
    rev(7, "nico", { reverts: 6, note: "revert r6" }),
  ];
  let answer = { status: 200, body: { rev: 8 } };
  const p = panel.createAgentPanel({
    list,
    note,
    fetchRevisions: async () => journal,
    revert: async (r) => {
      asked.push(r);
      if (answer.status === 200) journal = [...journal, rev(journal.length + 5, "nico", { reverts: r })];
      return answer;
    },
    labelOf: (id) => `object ${id}`,
    selectIds: () => 0,
    status: (t) => statuses.push(t),
  });
  p.setOpen(true);
  await new Promise((r) => setTimeout(r, 5));
  const [meta, button] = list.children[0].children;
  out.chained = { when: meta.children[1].textContent, title: button.title };
  answer = { status: 409, body: { error: "revert_refused", reason: "conflict", changed: ["o5"], pages: [] } };
  button.listeners.click();
  await new Promise((r) => setTimeout(r, 5));
  out.chained.refused = note.textContent;
  answer = { status: 200, body: { rev: 8 } };
  list.children[0].children[1].listeners.click();
  await new Promise((r) => setTimeout(r, 5));
  out.chained.asked = asked.slice();
  out.chained.status = statuses[statuses.length - 1];
  out.chained.rows_after = p.rows.map((r) => r.rev);
}

console.log(JSON.stringify(out));
