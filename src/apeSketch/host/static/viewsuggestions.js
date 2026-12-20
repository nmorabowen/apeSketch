/**
 * View suggestions on the board (spec item 19): the list of "look here" regions
 * and the person's own camera move.
 *
 * Nothing the host sends moves the camera (ADR 0006). A suggestion is an object
 * (kinds/view_suggestion.js); the camera moves here, on the person's click on its
 * chip or on a list entry, by animating this client's `view` to the region. The
 * list shows the active page's undismissed suggestions; the cross on an entry
 * dismisses it for everyone (dismiss_view_suggestion).
 */

import { chipHit, chipText } from "./kinds/view_suggestion.js";

const MARGIN_PX = 48;
const DURATION_MS = 320;

/** The camera {x, y, scale} that frames `region` in a w x h screen, `scale` clamped. */
export function viewForRegion(region, w, h, clampScale = (s) => s, margin = MARGIN_PX) {
  const availW = Math.max(1, w - 2 * margin);
  const availH = Math.max(1, h - 2 * margin);
  const scale = clampScale(Math.min(availW / region.width, availH / region.height));
  return {
    x: w / 2 - (region.x + region.width / 2) * scale,
    y: h / 2 - (region.y + region.height / 2) * scale,
    scale,
  };
}

/** The undismissed suggestions of `page`, oldest first (then by id). */
export function liveSuggestions(page) {
  const all = Object.values((page && page.view_suggestions) || {});
  return all
    .filter((s) => !s.dismissed)
    .sort((a, b) => (a.created || 0) - (b.created || 0) || String(a.suggestion_id).localeCompare(String(b.suggestion_id)));
}

const CSS = `
#view-suggestions { position: fixed; right: 16px; top: 64px; z-index: 4; max-width: 260px;
  font: 12px/1.35 "Segoe UI", system-ui, sans-serif; color: var(--ink, #101820); }
#view-suggestions[hidden] { display: none; }
#view-suggestions .vs-head { display: block; margin-left: auto; padding: 4px 10px; cursor: pointer;
  background: var(--glass, rgba(244,240,230,.92)); border: 1px solid var(--line, rgba(16,24,32,.18));
  border-radius: 14px; color: inherit; font: inherit; }
#view-suggestions .vs-list { margin-top: 4px; padding: 4px; background: var(--glass, rgba(244,240,230,.92));
  border: 1px solid var(--line, rgba(16,24,32,.18)); border-radius: 8px; display: none; }
#view-suggestions.open .vs-list { display: block; }
#view-suggestions .vs-row { display: flex; gap: 4px; align-items: center; }
#view-suggestions .vs-go { flex: 1; text-align: left; background: none; border: 0; padding: 4px 6px;
  cursor: pointer; color: inherit; font: inherit; border-radius: 4px; }
#view-suggestions .vs-go:hover, #view-suggestions .vs-x:hover { background: var(--accent-soft, rgba(198,74,26,.12)); }
#view-suggestions .vs-by { color: var(--muted, rgba(16,24,32,.55)); }
#view-suggestions .vs-x { background: none; border: 0; cursor: pointer; color: var(--muted, #667); padding: 2px 6px; border-radius: 4px; }
`;

/**
 * deps: view {x, y, scale} (the board's own camera), canvas, getPage(), getPageId(),
 * getTool(), clampScale(s), sendOp(op), invalidate() (view changed), scheduleRedraw(), setStatus(text).
 */
export function createViewSuggestions(deps) {
  const { view, canvas } = deps;
  let anim = null;
  let lastKey = "";

  const style = document.createElement("style");
  style.textContent = CSS;
  document.head.appendChild(style);
  const root = document.createElement("div");
  root.id = "view-suggestions";
  root.hidden = true;
  const head = document.createElement("button");
  head.type = "button";
  head.className = "vs-head";
  head.setAttribute("aria-label", "Suggested views");
  const listEl = document.createElement("div");
  listEl.className = "vs-list";
  root.append(head, listEl);
  document.body.appendChild(root);
  head.onclick = () => root.classList.toggle("open");

  function cancel() {
    if (anim && anim.raf) cancelAnimationFrame(anim.raf);
    anim = null;
  }

  /** Animate this client's camera to frame `s`. The only place a suggestion moves anything. */
  function goTo(s) {
    cancel();
    const w = canvas.clientWidth;
    const h = canvas.clientHeight;
    const to = viewForRegion(s, w, h, deps.clampScale);
    const from = { x: view.x, y: view.y, scale: view.scale };
    const t0 = performance.now();
    const state = { raf: 0, last: null };
    anim = state;
    const step = (now) => {
      if (anim !== state) return;
      // The person panned or zoomed meanwhile: let go.
      if (state.last && (view.x !== state.last.x || view.y !== state.last.y || view.scale !== state.last.scale)) {
        anim = null;
        return;
      }
      const t = Math.min(1, (now - t0) / DURATION_MS);
      const e = 1 - Math.pow(1 - t, 3);
      view.x = from.x + (to.x - from.x) * e;
      view.y = from.y + (to.y - from.y) * e;
      view.scale = from.scale + (to.scale - from.scale) * e;
      state.last = { x: view.x, y: view.y, scale: view.scale };
      deps.invalidate();
      deps.scheduleRedraw();
      if (t < 1) state.raf = requestAnimationFrame(step);
      else anim = null;
    };
    state.raf = requestAnimationFrame(step);
  }

  function dismiss(s) {
    deps.sendOp({
      op: "dismiss_view_suggestion",
      suggestion_id: s.suggestion_id,
      dismissed: true,
      page_id: deps.getPageId(),
    });
  }

  /** Rebuild the list when the suggestions changed (cheap: one key compare per redraw). */
  function refresh() {
    const list = liveSuggestions(deps.getPage());
    const key = list.map((s) => `${s.suggestion_id}|${s.label}|${s.author}`).join("\n");
    if (key === lastKey) return;
    lastKey = key;
    root.hidden = list.length === 0;
    head.textContent = `Suggested views (${list.length})`;
    listEl.textContent = "";
    for (const s of list) {
      const row = document.createElement("div");
      row.className = "vs-row";
      const go = document.createElement("button");
      go.type = "button";
      go.className = "vs-go";
      go.textContent = chipText(s);
      if (s.author) {
        const by = document.createElement("span");
        by.className = "vs-by";
        by.textContent = ` \u00b7 ${s.author}`;
        go.appendChild(by);
      }
      go.onclick = () => goTo(s);
      const x = document.createElement("button");
      x.type = "button";
      x.className = "vs-x";
      x.title = "Dismiss for everyone";
      x.setAttribute("aria-label", "Dismiss");
      x.textContent = "\u00d7";
      x.onclick = () => dismiss(s);
      row.append(go, x);
      listEl.appendChild(row);
    }
  }

  // A click on a chip (select tool, primary button) takes this client there; it is
  // handled before the board's own pointer handling and does not select or drag.
  window.addEventListener(
    "pointerdown",
    (ev) => {
      if (ev.target !== canvas || ev.button !== 0 || deps.getTool() !== "select") return;
      const list = liveSuggestions(deps.getPage());
      if (!list.length) return;
      const rect = canvas.getBoundingClientRect();
      const wx = (ev.clientX - rect.left - view.x) / view.scale;
      const wy = (ev.clientY - rect.top - view.y) / view.scale;
      for (let i = list.length - 1; i >= 0; i--) {
        if (chipHit(list[i], wx, wy)) {
          ev.stopImmediatePropagation();
          ev.preventDefault();
          goTo(list[i]);
          return;
        }
      }
    },
    true
  );

  return { refresh, goTo, cancel };
}
