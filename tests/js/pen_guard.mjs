// Which touches reach the board (penguard.js), run by tests/test_pen_guard.py
// under node. Prints one JSON object.

import { pathToFileURL } from "node:url";
import path from "node:path";

const { createPenGuard, createFingerChoice } = await import(
  pathToFileURL(path.join(process.argv[2], "penguard.js")).href
);
const out = {};

const PEN = 1;
const HAND = 2;
const OTHER = 3;

/** A guard over a board that only writes down what reaches it. */
function scene({ finger = false } = {}) {
  const log = [];
  const view = { x: 0, y: 0, scale: 1 };
  const timers = new Map();
  let nextTimer = 1;
  const say = (what) => (ev) => log.push(`${what} ${ev.pointerType}${ev.pointerId}`);
  const guard = createPenGuard({
    down: say("down"),
    move: say("move"),
    up: say("up"),
    drop: (ids) => log.push(`drop ${ids.join(",")}`),
    discard: () => log.push("discard"),
    getView: () => ({ ...view }),
    setView: (was) => Object.assign(view, was),
    fingerDraws: () => finger,
    penSeen: () => {},
    setTimer: (fn) => {
      timers.set(nextTimer, fn);
      return nextTimer++;
    },
    clearTimer: (id) => timers.delete(id),
  });
  const send = (what, id, t, x = 0, type = `pointer${what}`) =>
    guard[what]({
      type,
      pointerId: id,
      pointerType: id === PEN ? "pen" : "touch",
      timeStamp: t,
      clientX: x,
      clientY: 0,
      preventDefault() {},
    });
  const wait = () => {
    for (const fn of [...timers.values()]) fn();
    timers.clear();
  };
  return { log, view, send, wait };
}

{
  const s = scene();
  s.send("down", PEN, 0);
  s.send("down", HAND, 50);
  s.send("move", HAND, 60, 30);
  s.send("move", PEN, 70);
  s.send("up", HAND, 80);
  s.send("up", PEN, 90);
  out.palm_during_stroke = s.log;
}
{
  const s = scene();
  s.send("down", PEN, 0);
  s.send("down", HAND, 10);
  s.send("up", PEN, 20);
  s.send("move", HAND, 5000, 90); // still resting long after the pen lifted
  s.send("up", HAND, 5010);
  s.send("down", HAND, 5020); // a new touch, long after: moves the page
  out.palm_outlives_pen = s.log;
}
{
  const s = scene();
  s.send("move", PEN, 0); // hovering
  s.send("down", HAND, 100);
  s.send("up", HAND, 150);
  s.send("down", HAND, 500);
  out.palm_under_hover = s.log;
}
for (const [name, landed] of [["palm_first", 400], ["pan_then_pen", 2000]]) {
  const s = scene();
  s.send("down", HAND, 0);
  s.send("move", HAND, 10, 50);
  s.view.x = 50; // what the board's pan did
  s.send("down", PEN, landed);
  s.send("move", HAND, landed + 10, 90);
  out[name] = { log: s.log, x: s.view.x };
}
{
  const s = scene({ finger: true });
  s.send("down", HAND, 0);
  s.send("move", HAND, 10, 3);
  const quiet = [...s.log];
  s.send("move", HAND, 20, 30);
  s.send("down", OTHER, 30); // no pinch in mid-stroke
  s.send("up", OTHER, 40);
  s.send("up", HAND, 50);
  out.finger_draws = { quiet, log: s.log };
}
{
  const s = scene({ finger: true });
  s.send("down", HAND, 0);
  s.send("up", HAND, 20);
  out.finger_tap = s.log;
}
{
  const s = scene({ finger: true });
  s.send("down", HAND, 0);
  s.wait();
  out.finger_held_still = s.log;
}
{
  const s = scene({ finger: true });
  s.send("down", HAND, 0);
  s.send("down", OTHER, 40);
  s.send("move", OTHER, 50, 40);
  s.send("up", HAND, 60);
  s.send("move", OTHER, 70, 60); // the finger left over does not draw
  s.send("up", OTHER, 80);
  out.pinch = s.log;
}
{
  const s = scene({ finger: true });
  s.send("down", HAND, 0);
  s.send("move", HAND, 10, 30);
  s.send("down", PEN, 20);
  out.pen_over_finger_ink = s.log;
}
{
  const s = scene({ finger: true });
  s.send("down", HAND, 0);
  s.send("move", HAND, 10, 30);
  s.send("up", HAND, 20, 30, "pointercancel");
  out.cancelled_finger = s.log;
}
{
  const kept = {};
  const make = (log = []) =>
    createFingerChoice({
      onPen: (changed) => log.push(changed),
      load: (k) => kept[k] ?? null,
      save: (k, v) => (kept[k] = v),
    });
  const told = [];
  const first = make(told);
  const steps = [first.draws];
  first.penSeen();
  first.penSeen();
  steps.push(first.draws, make().draws);
  make().set(true);
  steps.push(make().draws);
  make().set(false);
  steps.push(make().draws);
  out.choice = { steps, told };
}

console.log(JSON.stringify(out));
