// The board's undo of one op: prints History.invert(op, page, doc) as JSON.
// Reads {"doc": <snapshot document>, "op": <op>} on stdin. Run by
// tests/test_history_purge.py, which sends the result to a live host as the
// board would (one "ops" message).

import { loadBoard } from "./board_harness.mjs";

const { History } = await loadBoard(process.argv[2]);
let input = "";
for await (const chunk of process.stdin) input += chunk;
const { doc, op } = JSON.parse(input);
const page = (doc.pages && doc.pages[op.page_id]) || null;
console.log(JSON.stringify(History.invert(op, page, doc)));
