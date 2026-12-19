// Board-side checks for the Phase 1 review findings 2, 3 and 7, run by
// tests/test_board_review_fixes.py under node. Prints one JSON object
// {name: result}; the pytest side asserts on it (and replays the reorder
// scenarios on the host's Document to compare).

import { pathToFileURL } from "node:url";
import path from "node:path";
import { loadBoard } from "./board_harness.mjs";

const staticDir = process.argv[2];
const { Kinds, History, board, stroke } = await loadBoard(staticDir);
const { createResync } = await import(pathToFileURL(path.join(staticDir, "resync.js")).href);
const { blocksToFragment } = await import(pathToFileURL(path.join(staticDir, "editordom.js")).href);

const out = {};
const P = "p0";
const lock = (ids, locked = true) => ({ op: "set_lock", ids, locked, page_id: P });
const text = (id, x = 0) => ({ op: "add_text", text_id: id, content: "x", x, y: 0, width: 100, height: 30, page_id: P });
const image = (id, x = 0) => ({ op: "add_image", image_id: id, asset_id: "a1", x, y: 0, width: 40, height: 30, page_id: P });
const shape = (id, x = 0) => ({ op: "add_shape", shape_id: id, shape: "rect", x, y: 0, width: 60, height: 40, page_id: P });
const frame = (id, children = [], x = -10) => ({
  op: "add_frame", frame_id: id, x, y: -10, width: 300, height: 200, children, page_id: P,
});

// ------------------------------------------------ finding 2: undo once something is locked

// The review's repro: add a text, someone else locks it, undo here.
{
  const t = board();
  await t.send([text("T")]);
  t.apply(lock(["T"])); // remote
  t.history.undo();
  out.undo_add_after_remote_lock = { board_has_T: !!t.page.texts.T, sent: t.sent };
}

// Restyle two strokes as one action, one gets locked remotely, undo: only the other goes back.
{
  const t = board();
  t.apply(stroke("s1", 0));
  t.apply(stroke("s2", 50));
  await t.send([
    { op: "set_stroke_style", stroke_ids: ["s1"], color: "#ff0000", page_id: P },
    { op: "set_stroke_style", stroke_ids: ["s2"], color: "#ff0000", page_id: P },
  ]);
  t.apply(lock(["s2"]));
  t.history.undo();
  out.undo_restyle_partial_lock = {
    s1: t.page.strokes.s1.style.color, s2: t.page.strokes.s2.style.color, sent: t.sent,
  };
}

// Every kind: add here, locked remotely, undo -> the object stays and nothing is sent.
{
  const cases = {
    text: [text("o"), (p) => p.texts.o],
    image: [image("o"), (p) => p.images.o],
    shape: [shape("o"), (p) => p.shapes.o],
    frame: [frame("o"), (p) => p.frames.o],
    stroke: [stroke("o", 0), (p) => p.strokes.o],
  };
  const res = {};
  for (const [name, [add, get]] of Object.entries(cases)) {
    const t = board();
    await t.send([add]);
    t.apply(lock(["o"]));
    t.history.undo();
    res[name] = { kept: !!get(t.page), sent: t.sent.length };
  }
  out.undo_add_after_lock_every_kind = res;
}

// A move of strokes, one locked remotely: undo moves back only the unlocked one.
{
  const t = board();
  t.apply(stroke("m1", 0));
  t.apply(stroke("m2", 50));
  await t.send([{ op: "move_strokes", stroke_ids: ["m1", "m2"], dx: 5, dy: 0, page_id: P }]);
  t.apply(lock(["m2"]));
  t.history.undo();
  out.undo_move_partial_lock = {
    m1: t.page.strokes.m1.points[0][0], m2: t.page.strokes.m2.points[0][0], sent: t.sent,
  };
}

// A locked frame keeps its children: every erase of one is refused on the board.
{
  const t = board();
  const setup = [
    text("t", 0), image("i", 10), shape("sh", 20), stroke("s", 30), frame("inner", [], 0),
    frame("F", ["t", "i", "sh", "s", "inner"]), lock(["F"]),
  ];
  for (const op of setup) t.apply(op);
  const tries = [
    { op: "erase_text", text_id: "t", page_id: P },
    { op: "erase_image", image_id: "i", page_id: P },
    { op: "erase_shape", shape_id: "sh", page_id: P },
    { op: "erase_stroke", stroke_id: "s", page_id: P },
    { op: "replace_stroke_points", stroke_id: "s", points: [], page_id: P },
    { op: "erase_frame", frame_id: "inner", page_id: P },
    { op: "erase", ids: ["t", "s"], page_id: P },
  ];
  const kept = {};
  for (const op of tries) {
    const applicable = History.applicable(op, t.page);
    t.apply(op);
    kept[op.op + (op.points ? ":empty" : "")] = { applicable: applicable !== null, z: t.page.z_order.length };
  }
  // Taking a child away from the locked frame is refused too (set_frame / add_frame add).
  const adopts = [
    { op: "set_frame", frame_id: "G", add: ["t"], remove: [], page_id: P },
    frame("H", ["s"], 500),
  ];
  t.apply(frame("G", [], 400));
  for (const op of adopts) t.apply(op);
  out.locked_frame_keeps_children = {
    setup,
    tries,
    adopts,
    kept,
    F: t.page.frames.F.children.slice().sort(),
    G: t.page.frames.G.children.slice(),
    H: Kinds.objectOf(t.page, "H") ? "created" : "refused",
    setFrameApplicable: History.applicable(
      { op: "set_frame", frame_id: "G", add: ["t"], remove: [], page_id: P }, t.page
    ).add,
  };
  // Unlocked again, the same erase goes through.
  t.apply(lock(["F"], false));
  t.apply({ op: "erase_text", text_id: "t", page_id: P });
  out.locked_frame_keeps_children.erased_after_unlock = !t.page.texts.t;
}

// Undo of an erase whose object is now in a locked frame: the frame part is skipped,
// the object itself comes back.
{
  const t = board();
  t.apply(stroke("a", 0));
  t.apply(frame("F", ["a"]));
  await t.send([{ op: "erase_stroke", stroke_id: "a", page_id: P }]);
  t.apply(lock(["F"]));
  t.history.undo();
  out.undo_erase_into_locked_frame = {
    a: !!t.page.strokes.a, F: t.page.frames.F.children.slice(),
    sent: t.sent.map((op) => op.op),
  };
}

// clear_page with a locked text and an unlocked one: only the unlocked one goes; undo restores it in place.
{
  const t = board();
  // A locked frame f with a child c; a locked text; an unlocked text and a stroke.
  const setup = [
    text("keep", 0), text("go", 10), stroke("s", 0), stroke("c", 40), frame("f", ["c"], 30),
    lock(["keep", "f"]),
  ];
  for (const op of setup) t.apply(op);
  const before = t.page.z_order.slice();
  await t.send([{ op: "clear_page", page_id: P }]);
  const cleared = t.page.z_order.slice();
  t.history.undo();
  out.clear_keeps_locked = { setup, before, cleared, undone: t.page.z_order.slice(), sent: t.sent.map((op) => op.op) };
}

// ------------------------------------------------ finding 3: reorder forward / backward

// The scenarios the pytest side replays on the host's Document. Each: setup ops,
// then a relative reorder. The board reports the order it reaches applying the
// relative op (as received from an agent) and the explicit ops it would send.
const pen = (w, extra = {}) => ({ color: "#111111", width: w, kind: "pen", tip: "round", ...extra });
const scenarios = {
  // The review's case: the board's selection outline (+2) reached T, the host's box did not.
  review: [
    { op: "add_stroke", stroke_id: "S1", page_id: P, points: [[0, 0, 0, 0.5], [10, 0, 1, 0.5]], style: pen(2) },
    { op: "add_stroke", stroke_id: "X", page_id: P, points: [[500, 500, 0, 0.5], [510, 500, 1, 0.5]], style: pen(2) },
    { op: "add_text", text_id: "T", content: "x", x: 12, y: -5, width: 100, height: 30, page_id: P },
    { op: "reorder", ids: ["S1"], to: "forward", page_id: P },
  ],
  // An arrowhead pads the host's box: the head reaches the text the line does not.
  arrow: [
    { op: "add_stroke", stroke_id: "A", page_id: P, points: [[0, 0, 0, 0.5], [10, 0, 1, 0.5]], style: pen(2, { head_end: "arrow" }) },
    { op: "add_stroke", stroke_id: "X", page_id: P, points: [[500, 500, 0, 0.5], [510, 500, 1, 0.5]], style: pen(2) },
    { op: "add_text", text_id: "T", content: "x", x: 19, y: -5, width: 100, height: 30, page_id: P },
    { op: "reorder", ids: ["A"], to: "forward", page_id: P },
  ],
  // Pressure that varies widens the host's box (and a square tip by sqrt 2).
  pressure: [
    { op: "add_text", text_id: "T", content: "x", x: 0, y: 14, width: 100, height: 30, page_id: P },
    { op: "add_stroke", stroke_id: "X", page_id: P, points: [[500, 500, 0, 0.5], [510, 500, 1, 0.5]], style: pen(2) },
    { op: "add_stroke", stroke_id: "P", page_id: P, points: [[0, 0, 0, 0.1], [10, 0, 1, 1.0]], style: pen(8, { tip: "square" }) },
    { op: "reorder", ids: ["P"], to: "backward", page_id: P },
  ],
  chalk: [
    { op: "add_text", text_id: "T", content: "x", x: 0, y: 7, width: 100, height: 30, page_id: P },
    { op: "add_stroke", stroke_id: "X", page_id: P, points: [[500, 500, 0, 0.5], [510, 500, 1, 0.5]], style: pen(2) },
    { op: "add_stroke", stroke_id: "C", page_id: P, points: [[0, 0, 0, 0.5], [10, 0, 1, 0.5]], style: pen(4, { kind: "chalk" }) },
    { op: "reorder", ids: ["C"], to: "backward", page_id: P },
  ],
  // Two selected, a group and a collapsed frame in the way.
  several: [
    { op: "add_stroke", stroke_id: "a", page_id: P, points: [[0, 0, 0, 0.5], [10, 10, 1, 0.5]], style: pen(2) },
    { op: "add_stroke", stroke_id: "b", page_id: P, points: [[200, 0, 0, 0.5], [210, 10, 1, 0.5]], style: pen(2) },
    { op: "add_shape", shape_id: "sh", shape: "rect", x: 5, y: 5, width: 20, height: 20, page_id: P },
    { op: "add_frame", frame_id: "f", x: 195, y: 15, width: 40, height: 80, collapsed: true, page_id: P },
    { op: "add_text", text_id: "t", content: "x", x: 0, y: 0, width: 300, height: 30, page_id: P },
    { op: "reorder", ids: ["a", "b"], to: "forward", page_id: P },
  ],
};
{
  const res = {};
  for (const [name, ops] of Object.entries(scenarios)) {
    // Received from an agent: applied as the relative op.
    const t = board();
    for (const op of ops) t.apply(op);
    // Sent by this board: resolved to explicit ops, applied on a second board.
    const u = board();
    for (const op of ops.slice(0, -1)) u.apply(op);
    const last = ops[ops.length - 1];
    const explicit = Kinds.reorderOps(u.page, last.ids, last.to, P);
    const v = board();
    for (const op of ops.slice(0, -1)) v.apply(op);
    for (const op of explicit) u.apply(op);
    for (const op of explicit) v.apply(op);
    res[name] = {
      ops,
      received: t.page.z_order.slice(),
      sent: u.page.z_order.slice(),
      other_device: v.page.z_order.slice(),
      explicit,
    };
  }
  out.reorder = res;
}

// The board sends front / back as they are; forward / backward with nothing to pass, nothing.
{
  const t = board();
  for (const id of ["a", "b"]) t.apply(stroke(id, 0));
  out.reorder_ops_misc = {
    front: Kinds.reorderOps(t.page, ["a"], "front", P),
    top_forward: Kinds.reorderOps(t.page, ["b"], "forward", P),
  };
}

// ------------------------------------------------ finding 2b: refusals reload the board

{
  const log = [];
  const r = createResync({
    reload: () => log.push("reload"),
    applyLocal: (op) => log.push(`apply:${op.op}`),
    send: (ops) => log.push(`send:${ops.map((op) => op.op).join(",")}`),
    status: (s) => log.push(`status:${s}`),
  });
  r.snapshot(); // first snapshot on connect
  const helloRefused = r.refused({ type: "error", message: "author needs actor" });
  r.sent(1); // an op went out
  const first = r.refused({ type: "error", message: "text 'T' is locked" });
  const second = r.refused({ type: "error", message: "again" }); // while reloading: once
  const held = r.hold([{ op: "begin_stroke" }, { op: "end_stroke" }]);
  r.snapshot(); // the fresh snapshot arrives
  const afterHold = r.hold([{ op: "x" }]);
  out.resync = { helloRefused, first, second, held, afterHold, reloading: r.reloading, log };
}

// ------------------------------------------------ finding 7: the editor builds DOM, never HTML

function fakeDocument() {
  const created = [];
  const node = (tag) => {
    const el = {
      tagName: tag, children: [], attrs: {}, style: {}, text: null,
      appendChild(child) {
        if (child.fragment) this.children.push(...child.children);
        else this.children.push(child);
        return child;
      },
      setAttribute(name, value) {
        this.attrs[name] = value;
      },
      get firstChild() {
        return this.children[0] || null;
      },
    };
    return el;
  };
  return {
    created,
    createElement(tag) {
      created.push(tag);
      return node(tag);
    },
    createTextNode(value) {
      return { text: value, children: [] };
    },
    createDocumentFragment() {
      const f = node("#fragment");
      f.fragment = true;
      return f;
    },
  };
}

function dump(n) {
  if (n.text != null) return { text: n.text };
  return { tag: n.tagName, attrs: n.attrs, style: n.style, children: n.children.map(dump) };
}

{
  const doc = fakeDocument();
  const evil = 'red"><img src=x onerror="alert(document.title)">';
  const blocks = [
    { kind: "p", runs: [{ text: "hi <b>&", color: evil, font_size: '20px" onmouseover="x' }] },
    { kind: "ul", indent: 1, runs: [{ text: "item", color: "#c64a1a", bold: true }] },
  ];
  const frag = blocksToFragment(doc, blocks, { font_size: 18, bold: false, italic: false, color: "#111111" });
  out.editor_dom = { tags: [...new Set(doc.created)].sort(), tree: frag.children.map(dump) };
}

console.log(JSON.stringify(out));
