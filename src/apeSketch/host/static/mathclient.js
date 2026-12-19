/**
 * The board's side of host-rendered math (spec item 11, ADR 0016 A1).
 *
 * The host renders Typst math (mathrender.py); the board never does. This
 * module asks it, in batches, for the renders the layout and the drawing need
 * (POST /api/math/render: metrics and an SVG asset id per source) and files
 * the answers in textwrap.js's math table, which textwrap.js, the text, shape
 * and equation kinds read. A host without the [math] extra answers
 * `available: false`: every source is then filed as an error and drawn as its
 * source text.
 *
 * It also holds the text editor's `$...$` convention: in the editor an
 * inline-math run reads as `$source$`, and on commit `$...$` becomes one again.
 * A literal dollar sign is typed `\$` (a plain run's `$` is shown that way).
 * A `$` with no closing one stays a dollar sign.
 */

import { mathInfo, mathKey, resolveRunStyle, setMathInfo, setMathRequester } from "./textwrap.js";

/** Most sources one request asks for (mathrender.MAX_REQUEST_ITEMS). */
const BATCH = 200;

/**
 * `authHeaders(extra)` adds the room token; `onChange()` runs after answers are
 * filed (redraw). Returns {ensure(items), render(...), available}.
 */
export function createMathClient({ authHeaders, onChange }) {
  const queued = new Map(); // key -> item, not sent yet
  const inflight = new Map(); // key -> Promise
  let timer = null;
  let available = true;

  function request(item) {
    if (mathInfo(item.key) !== undefined || queued.has(item.key) || inflight.has(item.key)) return;
    queued.set(item.key, item);
    if (!timer) timer = setTimeout(flush, 0);
  }

  function flush() {
    timer = null;
    const items = [...queued.values()];
    queued.clear();
    for (let i = 0; i < items.length; i += BATCH) send(items.slice(i, i + BATCH));
  }

  function send(items) {
    const job = (async () => {
      let answers = null;
      let refused = "";
      try {
        const res = await fetch("/api/math/render", {
          method: "POST",
          headers: authHeaders({ "Content-Type": "application/json" }),
          body: JSON.stringify({
            items: items.map(({ source, font_size, color, display }) => ({
              source,
              font_size,
              color: color || null,
              display: !!display,
            })),
          }),
        });
        const body = await res.json().catch(() => ({}));
        if (body.available === false || res.status === 501) {
          // No [math] extra on the host: every source draws as its text.
          available = false;
          refused = body.error || "math is not available on this host";
        } else if (!res.ok) {
          refused = body.error || `math render failed (${res.status})`;
        } else {
          answers = body.items || [];
        }
      } catch (err) {
        refused = String((err && err.message) || err);
      }
      items.forEach((item, i) => {
        const answer = answers ? answers[i] : null;
        if (answer && !answer.error) {
          setMathInfo(item.key, {
            asset_id: answer.asset_id,
            width: answer.width,
            height: answer.height,
            baseline: answer.baseline,
          });
        } else {
          setMathInfo(item.key, { error: (answer && answer.error) || refused || "no render" });
        }
      });
    })();
    for (const item of items) inflight.set(item.key, job);
    job.finally(() => {
      for (const item of items) inflight.delete(item.key);
      if (onChange) onChange();
    });
    return job;
  }

  /** Resolves once every item ({source, font_size, color, display}) has an answer filed. */
  async function ensure(items) {
    const keyed = items.map((item) => ({
      ...item,
      key: item.key || mathKey(item.source, item.font_size, item.color, item.display),
    }));
    for (const item of keyed) request(item);
    if (timer) {
      clearTimeout(timer);
      flush();
    }
    await Promise.all(keyed.map((item) => inflight.get(item.key)).filter(Boolean));
    return keyed.map((item) => mathInfo(item.key));
  }

  /** The answer for one source: metrics, or {error}. */
  async function render(source, fontSize, color, display = false) {
    const [info] = await ensure([{ source, font_size: fontSize, color, display }]);
    return info || { error: "no render" };
  }

  setMathRequester(request);
  return {
    ensure,
    render,
    get available() {
      return available;
    },
  };
}

// ------------------------------------------------------------ the $...$ rule

/** Blocks for the editor: an inline-math run as `$source$`, a literal `$` as `\$`. */
export function blocksForEditor(blocks) {
  return (blocks || []).map((block) => ({
    ...block,
    runs: (block.runs || []).map((run) => {
      const { math, ...rest } = run;
      const text = String(run.text || "");
      return math ? { ...rest, text: `$${text}$` } : { ...rest, text: text.replace(/\$/g, "\\$") };
    }),
  }));
}

/**
 * Split one run's editor text into plain and math pieces: `$...$` (non-empty,
 * closed) is math, `\$` is a dollar sign; inside math a backslash escape is
 * kept as written (Typst's `\$`).
 */
export function splitMathText(text) {
  const out = [];
  let plain = "";
  let i = 0;
  const n = text.length;
  while (i < n) {
    const ch = text[i];
    if (ch === "\\" && text[i + 1] === "$") {
      plain += "$";
      i += 2;
      continue;
    }
    if (ch === "$") {
      let j = i + 1;
      let source = "";
      let closed = false;
      while (j < n) {
        if (text[j] === "\\" && j + 1 < n) {
          source += text[j] + text[j + 1];
          j += 2;
          continue;
        }
        if (text[j] === "$") {
          closed = true;
          break;
        }
        source += text[j];
        j += 1;
      }
      if (closed && source.trim()) {
        if (plain) out.push({ text: plain });
        plain = "";
        out.push({ text: source, math: true });
        i = j + 1;
        continue;
      }
      plain += "$";
      i += 1;
      continue;
    }
    plain += ch;
    i += 1;
  }
  if (plain || !out.length) out.push({ text: plain });
  return out;
}

/** Editor blocks -> stored blocks: `$...$` becomes an inline-math run (bold/italic dropped). */
export function blocksFromEditor(blocks) {
  return (blocks || []).map((block) => {
    const runs = [];
    for (const run of block.runs || []) {
      for (const piece of splitMathText(String(run.text || ""))) {
        if (piece.math) {
          const out = { text: piece.text, math: true };
          if (run.font_size != null) out.font_size = run.font_size;
          if (run.color != null) out.color = run.color;
          runs.push(out);
        } else {
          runs.push({ ...run, text: piece.text });
        }
      }
    }
    return { ...block, runs: runs.length ? runs : [{ text: "" }] };
  });
}

/** The render requests a box's math runs need: [{run, source, font_size, color}] (inline style). */
export function mathRunsOf(blocks, defaults) {
  const out = [];
  for (const block of blocks || []) {
    for (const run of block.runs || []) {
      if (!run.math) continue;
      const style = resolveRunStyle(run, defaults);
      out.push({ run, source: run.text, font_size: style.font_size, color: style.color, display: false });
    }
  }
  return out;
}

/** A math run that does not render goes back to plain text (`$source$`, kept as typed). */
export function demoteFailedMath(blocks, failed) {
  if (!failed.size) return blocks;
  return blocks.map((block) => ({
    ...block,
    runs: block.runs.map((run) => {
      if (!failed.has(run)) return run;
      const { math, ...rest } = run;
      return { ...rest, text: `$${run.text}$` };
    }),
  }));
}
