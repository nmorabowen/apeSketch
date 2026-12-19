// The board's kind modules and history.js as they run in the browser, against
// a stand-in for board.js's kind services (the z helpers mirror Page.add /
// insert_above / restack / remove). Shared by the node checks in tests/js.

import { pathToFileURL } from "node:url";
import path from "node:path";

const PEN = new Set(["begin_stroke", "append_points", "end_stroke"]);

export async function loadBoard(staticDir) {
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
    // clear_page is a page op: board.js applyLocalOp runs Kinds.clearPage for it,
    // and frees connector ends bound to what an op erases (pin / release).
    const apply = (op) => {
      const pins = PEN.has(op.op) ? null : Kinds.pinErased(page, op);
      if (op.op === "clear_page") Kinds.clearPage(page, b);
      else Kinds.OP_HANDLERS[op.op](page, op, b);
      if (pins) Kinds.releaseBindings(page, pins);
    };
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

  return { Kinds, History, services, board, stroke };
}
