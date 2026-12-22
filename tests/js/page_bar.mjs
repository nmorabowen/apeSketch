// The page bar and page list helpers, run by tests/test_page_bar.py under node.
// Prints one JSON object.

import { pathToFileURL } from "node:url";
import path from "node:path";

const load = (name) => import(pathToFileURL(path.join(process.argv[2], name)).href);
const { applyPageOp, pageStep } = await load("pages.js");
const { dropPosition, matchPages } = await load("pagelist.js");
const out = {};

const names = ["Page 1", "Cimentación eje A", "Viga V-101 armado", "Viga V-102 armado", "Muro (M1)"];
const rows = names.map((label, at) => ({ pid: `p${at}`, number: at + 1, label }));
const find = (query) => matchPages(rows, query).map((row) => row.pid);
out.search = {
  empty: find("  "),
  no_accents: find("cimentacion"),
  words_in_any_order: find("armado 102"),
  number: find("5"),
  symbols: find("(m1"),
  nothing: find("escalera"),
};

const order = ["a", "b", "c", "d"];
out.step = [pageStep(order, "b", 1), pageStep(order, "b", -1), pageStep(order, "a", -1), pageStep(order, "d", 1), pageStep(order, "gone", 1)];

// Every drop, played through the board's own mirror of move_page.
const drops = [];
for (const pid of order) {
  for (const before of [...order, null]) {
    const doc = { pages: Object.fromEntries(order.map((id) => [id, { page_id: id }])), page_order: [...order] };
    const position = dropPosition(order, pid, before);
    if (position !== null) applyPageOp(doc, { op: "move_page", page_id: pid, position }, () => ({}));
    drops.push({ pid, before, sent: position !== null, order: doc.page_order });
  }
}
out.drops = drops;

console.log(JSON.stringify(out));
