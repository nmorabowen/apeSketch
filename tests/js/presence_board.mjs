// The cursor pill's text on the board (static/presence.js), run by tests/test_presence.py:
// it always names the actor, and a label loses control and bidi characters.
//   node presence_board.mjs <static dir>
import path from "node:path";
import { pathToFileURL } from "node:url";

const staticDir = process.argv[2];
const presence = await import(pathToFileURL(path.join(staticDir, "presence.js")).href);

const store = presence.createPresence(() => 0);
store.set([
  { actor: "agent:a#1", label: "agent:a#1", page_id: "p0", x: 1, y: 1, expires_in: 5 },
  { actor: "agent:b#2", label: "nico", page_id: "p0", x: 1, y: 1, expires_in: 5 },
  { actor: "agent:c#3", label: "\u202enocin", page_id: "p0", x: 1, y: 1, expires_in: 5 },
  { actor: "agent:d#4", page_id: "p0", x: 1, y: 1, expires_in: 5 },
  { actor: "agent:e#5", label: "a\u200b\u2066b\u2069\u0007", page_id: "p0", x: 1, y: 1, expires_in: 5 },
  { actor: "agent:f\u202e#6", label: "d#4", page_id: "p0", x: 1, y: 1, expires_in: 5 },
]);
const texts = store.live("p0").map((c) => c.text);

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
// A list that did not come through set() (no text): the pill still names the actor.
presence.drawCursors(ctx, [{ actor: "agent:z#9", label: "nico", x: 0, y: 0 }], 1, (s) => `${s}px x`);
const drawn = calls.filter(([n]) => n === "fillText").map(([, a]) => a[0]);
const direction = calls.filter(([n]) => n === "set direction").map(([, a]) => a[0]);
console.log(JSON.stringify({ texts, drawn, direction }));
