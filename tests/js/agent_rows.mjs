// The Agents panel's rows for a journal read from stdin (GET /api/changes's
// `revisions`), run by tests/test_agents_board.py against a real host.
// Usage: node agent_rows.mjs <static dir> < revisions.json. Prints the rows.

import path from "node:path";
import { pathToFileURL } from "node:url";

const panel = await import(pathToFileURL(path.join(process.argv[2], "agentpanel.js")).href);
let raw = "";
for await (const chunk of process.stdin) raw += chunk;
const rows = panel.recentAgentBatches(JSON.parse(raw));
console.log(JSON.stringify(rows.map((row) => ({ ...row, title: panel.undoTitle(row) }))));
