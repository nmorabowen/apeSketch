/**
 * Which touches reach the board, so a resting hand never spoils a pen stroke.
 *
 * - While a pen is down, and for QUIET_MS after it was last seen (touching or
 *   hovering), a new touch is a palm: it is ignored until it lifts.
 * - A pen that lands on touches already there takes over: they are dropped,
 *   and if they began less than PALM_MS ago the view goes back to where it
 *   was, since a palm lands just before the pen.
 * - A finger acts as the pen while the device has shown no pen (or the person
 *   asked for it). It is held back until it moves MOVE_PX or stays HOLD_MS, so
 *   the first finger of a pinch leaves no mark. A second finger then does
 *   nothing until the first lifts.
 *
 * The guard only sorts events; the board does the work through its deps. It
 * runs under node too (tests/js/pen_guard.mjs).
 */

export const QUIET_MS = 300;
export const PALM_MS = 700;
export const HOLD_MS = 150;
export const MOVE_PX = 8;

/**
 * @param {object} deps
 * @param {(ev: object) => void} deps.down    the board's own handlers
 * @param {(ev: object) => void} deps.move
 * @param {(ev: object) => void} deps.up
 * @param {(ids: number[]) => void} deps.drop  forget these touches: end their pan or pinch
 * @param {() => void} deps.discard            take back what the drawing finger has drawn
 * @param {() => object} deps.getView
 * @param {(view: object) => void} deps.setView
 * @param {() => boolean} deps.fingerDraws     whether one finger uses the tool in hand
 * @param {() => void} deps.penSeen            called on every pen event until it returns
 */
export function createPenGuard(deps) {
  const setTimer = deps.setTimer || ((fn, ms) => setTimeout(fn, ms));
  const clearTimer = deps.clearTimer || ((id) => clearTimeout(id));
  const pens = new Set(); // pens touching the screen
  const ignored = new Set(); // touches the board never hears of again
  const fingers = new Set(); // touches that move the page
  let drawing = null; // the touch that acts as the pen
  let last = null; // its latest event, to end its gesture with
  let held = null; // {ev, moves, timer}: a finger that may yet be half a pinch
  let penAt = -Infinity;
  let before = null; // {view, at}: the view when the first finger landed

  function pen(ev) {
    penAt = ev.timeStamp;
    deps.penSeen();
  }

  function release() {
    const was = held;
    if (was) clearTimer(was.timer);
    held = null;
    return was;
  }

  /** The held finger is drawing after all: play what it did so far. */
  function start() {
    const was = release();
    if (!was) return;
    drawing = was.ev.pointerId;
    last = was.ev;
    deps.down(was.ev);
    for (const ev of was.moves) {
      last = ev;
      deps.move(ev);
    }
  }

  /** A pen landed: every touch on the screen is a hand at rest. */
  function clearHand(now) {
    const was = release();
    if (was) ignored.add(was.ev.pointerId);
    const gone = [...fingers];
    if (drawing !== null) {
      deps.discard();
      deps.up(last); // an erase or a drag ends where it is
      gone.push(drawing);
      drawing = null;
    }
    for (const id of gone) ignored.add(id);
    fingers.clear();
    if (gone.length) deps.drop(gone);
    if (before && now - before.at < PALM_MS) deps.setView(before.view);
    before = null;
  }

  function down(ev) {
    if (ev.pointerType === "pen") {
      pen(ev);
      clearHand(ev.timeStamp);
      pens.add(ev.pointerId);
      deps.down(ev);
      return;
    }
    if (ev.pointerType !== "touch") {
      deps.down(ev);
      return;
    }
    const id = ev.pointerId;
    ignored.delete(id);
    if (pens.size || ev.timeStamp - penAt < QUIET_MS || drawing !== null) {
      ignored.add(id);
      ev.preventDefault();
      return;
    }
    if (!fingers.size && !held) {
      before = { view: deps.getView(), at: ev.timeStamp };
      if (deps.fingerDraws()) {
        held = { ev, moves: [], timer: setTimer(start, HOLD_MS) };
        ev.preventDefault();
        return;
      }
    }
    const first = release();
    if (first) {
      fingers.add(first.ev.pointerId);
      deps.down(first.ev);
      for (const was of first.moves) deps.move(was);
    }
    fingers.add(id);
    deps.down(ev);
  }

  function move(ev) {
    if (ev.pointerType === "pen") pen(ev);
    if (ev.pointerType === "touch") {
      if (held && held.ev.pointerId === ev.pointerId) {
        held.moves.push(ev);
        ev.preventDefault();
        if (Math.hypot(ev.clientX - held.ev.clientX, ev.clientY - held.ev.clientY) > MOVE_PX) start();
        return;
      }
      if (ev.pointerId !== drawing && !fingers.has(ev.pointerId)) {
        ev.preventDefault();
        return;
      }
      if (ev.pointerId === drawing) last = ev;
    }
    deps.move(ev);
  }

  /** pointerup and pointercancel. A cancelled touch was not meant: no ink of it stays. */
  function up(ev) {
    if (ev.pointerType === "pen") {
      pen(ev);
      pens.delete(ev.pointerId);
    }
    if (ev.pointerType === "touch") {
      const id = ev.pointerId;
      const cancelled = ev.type === "pointercancel";
      if (ignored.delete(id)) return;
      if (held && held.ev.pointerId === id) {
        if (cancelled) {
          release();
          return;
        }
        start(); // a tap
      }
      if (drawing === id) {
        if (cancelled) deps.discard();
        deps.up(ev);
        drawing = null;
        return;
      }
      if (!fingers.delete(id)) return;
      if (!fingers.size) before = null;
    }
    deps.up(ev);
  }

  return {
    down,
    move,
    up,
    /** Whether `ev` comes from a touch that is acting as the pen. */
    draws: (ev) => drawing !== null && ev.pointerId === drawing,
  };
}

const PEN_KEY = "apesketch.pen";
const FINGER_KEY = "apesketch.finger";

function read(key) {
  try {
    return localStorage.getItem(key);
  } catch (_) {
    return null;
  }
}

function write(key, value) {
  try {
    localStorage.setItem(key, value);
  } catch (_) {
    // private mode or full: this page still remembers
  }
}

/**
 * Whether one finger draws on this device: the person's own choice, else yes
 * until a pen has been seen. The device remembers both.
 */
export function createFingerChoice({ onPen, load = read, save = write } = {}) {
  let penSeen = load(PEN_KEY) === "1";
  let choice = load(FINGER_KEY); // "draw", "move" or null
  return {
    get draws() {
      return choice === "draw" || (choice !== "move" && !penSeen);
    },
    penSeen() {
      if (penSeen) return;
      const drew = this.draws;
      penSeen = true;
      save(PEN_KEY, "1");
      if (onPen) onPen(drew && !this.draws);
    },
    set(draws) {
      choice = draws ? "draw" : "move";
      save(FINGER_KEY, choice);
    },
  };
}
