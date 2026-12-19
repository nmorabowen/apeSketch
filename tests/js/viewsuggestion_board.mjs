// The board side of spec item 19 (view suggestions), run by tests/test_view_suggestion.py:
// the kind module, structure.js and history.js as in the browser, against the stand-in
// kind services of board_harness.mjs, and the pure camera maths of viewsuggestions.js.
// Prints one JSON object.   node viewsuggestion_board.mjs <static dir>
import path from "node:path";
import { pathToFileURL } from "node:url";
import { loadBoard } from "./board_harness.mjs";

const staticDir = path.resolve(process.argv[2]);
const harness = await loadBoard(staticDir);
const vs = await import(pathToFileURL(path.join(staticDir, "viewsuggestions.js")).href);
const out = {};
const clone = (v) => JSON.parse(JSON.stringify(v));

const add = {
  op: "add_view_suggestion", suggestion_id: "v1", x: 100, y: 50, width: 400, height: 300,
  label: "check the joint", created: 7, author: "agent:a#1", page_id: "p0",
};
const dismiss = { op: "dismiss_view_suggestion", suggestion_id: "v1", dismissed: true, page_id: "p0" };

{
  const b = harness.board();
  await b.send([add]);
  const added = clone(b.page.view_suggestions.v1);
  await b.send([dismiss]);
  const dismissed = b.page.view_suggestions.v1.dismissed;
  b.history.undo();
  const undismissed = b.page.view_suggestions.v1.dismissed;
  b.history.redo();
  const redismissed = b.page.view_suggestions.v1.dismissed;
  b.history.undo();
  b.history.undo();
  const gone = b.page.view_suggestions.v1 === undefined;
  b.history.redo();
  const back = clone(b.page.view_suggestions.v1);
  // Erase, then undo the erase: the dismissed state comes back with it.
  await b.send([dismiss]);
  await b.send([{ op: "erase", ids: ["v1"], page_id: "p0" }]);
  b.history.undo();
  const restored = clone(b.page.view_suggestions.v1);
  out.round_trip = { added, dismissed, undismissed, redismissed, gone, back, restored,
    z_order: b.page.z_order.slice() };
  out.sent = clone(b.sent);
  out.live = vs.liveSuggestions(b.page).map((s) => s.suggestion_id);
}

// The camera maths: the region is centred and fits, at a clamped scale.
{
  const view = vs.viewForRegion({ x: 100, y: 50, width: 400, height: 300 }, 1000, 800, (s) => s);
  const centre = {
    x: 300 * view.scale + view.x, // region centre x on screen
    y: (200 * view.scale) + view.y,
  };
  const clamped = vs.viewForRegion({ x: 0, y: 0, width: 1, height: 1 }, 1000, 800, (s) => Math.min(s, 4));
  out.camera = { view, centre, clamped_scale: clamped.scale };
}
console.log(JSON.stringify(out));
