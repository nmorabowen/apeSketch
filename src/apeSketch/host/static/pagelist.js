/**
 * The page list (opened from the page bar): every page of the board with its
 * number and whole name, a search, and rename, link, delete and reorder.
 *
 * It only sends page ops and shows pages through its deps; which page this
 * device shows stays the device's own (ADR 0006).
 *
 * matchPages and dropPosition are pure and run under node
 * (tests/js/page_bar.mjs); createPageList needs a DOM.
 */

/** From this many pages the list has a search box. */
export const SEARCH_FROM = 9;

/** Lower case and without accents, so "cimentacion" finds "Cimentación". */
function fold(text) {
  return String(text).normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
}

/**
 * The rows `query` finds: every word of it in the name, or the page's number.
 * @param {{pid: string, number: number, label: string}[]} rows
 */
export function matchPages(rows, query) {
  const words = fold(query).split(/\s+/).filter(Boolean);
  if (!words.length) return rows;
  return rows.filter((row) => {
    const name = fold(row.label);
    return words.every((word) => name.includes(word)) || String(row.number) === words.join(" ");
  });
}

/**
 * The `position` of the move_page that puts `pid` just before `before` (null:
 * last), or null when it is there already. move_page takes the page out first.
 */
export function dropPosition(order, pid, before) {
  const at = order.indexOf(pid);
  if (at < 0 || before === pid) return null;
  const rest = order.filter((id) => id !== pid);
  const found = before == null ? -1 : rest.indexOf(before);
  const to = found < 0 ? rest.length : found;
  return to === at ? null : to;
}

const STYLE = `
.dock-pagelist {
  top: 60px;
  left: 50%;
  translate: -50% 0;
  z-index: 6;
  flex-direction: column;
  width: min(380px, calc(100vw - 24px));
  max-height: min(560px, calc(100vh - 160px));
  animation-name: dock-in-br;
  animation-duration: 160ms;
}
.dock-pagelist[hidden] { display: none; }
.dock-pagelist input {
  box-sizing: border-box;
  flex: 0 0 36px;
  width: 100%;
  min-width: 0;
  height: 36px;
  padding: 0 10px;
  border: 1px solid var(--line);
  border-radius: 6px;
  background: transparent;
  color: var(--ink);
  font: inherit;
  font-size: 14px;
}
.dock-pagelist .rows {
  position: relative;
  overflow-y: auto;
  overscroll-behavior: contain;
  touch-action: pan-y;
}
.dock-pagelist .row { display: flex; align-items: center; border-radius: 6px; }
.dock-pagelist .row.current { background: var(--line); }
.dock-pagelist .row.dragged { opacity: 0.45; }
.dock-pagelist .row.drop-before { box-shadow: 0 -2px 0 var(--accent); }
.dock-pagelist .row.drop-after { box-shadow: 0 2px 0 var(--accent); }
.dock-pagelist .row button { height: 40px; border-radius: 6px; font: inherit; }
.dock-pagelist .row .go {
  flex: 1 1 auto;
  width: auto;
  min-width: 0;
  height: auto;
  min-height: 40px;
  padding: 6px 8px;
  display: flex;
  align-items: center;
  gap: 10px;
  text-align: left;
  font-size: 13px;
  overflow-wrap: anywhere;
}
.dock-pagelist .row.current .go { font-weight: 600; }
.dock-pagelist .row .number {
  flex: 0 0 24px;
  text-align: right;
  font-weight: 400;
  font-variant-numeric: tabular-nums;
  color: var(--muted);
}
.dock-pagelist .row .act { flex: 0 0 34px; width: 34px; }
.dock-pagelist .row .act svg { width: 17px; height: 17px; }
.dock-pagelist .row .grip { color: var(--muted); cursor: grab; touch-action: none; }
.dock-pagelist .row input { flex: 1 1 auto; width: auto; margin: 2px; }
.dock-pagelist .none { padding: 10px; color: var(--muted); }
@media (max-width: 640px) {
  .dock-pagelist { top: 102px; max-height: calc(100vh - 260px); }
}
`;

const ICONS = {
  rename: '<path d="M4 20l3.2-.7L18.5 7.9a2 2 0 0 0 0-2.8l-.6-.6a2 2 0 0 0-2.8 0L3.7 15.8 4 20z"/>',
  link: '<path d="M10 14a4 4 0 0 0 6 .4l3-3a4 4 0 0 0-5.7-5.7L12 7"/><path d="M14 10a4 4 0 0 0-6-.4l-3 3a4 4 0 0 0 5.7 5.7L12 17"/>',
  remove: '<path d="M5 7h14M10 7V4.5h4V7M7 7l.8 12.5h8.4L17 7"/>',
  grip: '<path d="M6 9h12M6 15h12"/>',
};

function make(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text != null) el.textContent = text;
  return el;
}

function iconButton(icon, title, onClick) {
  const el = make("button", "act");
  el.type = "button";
  el.title = title;
  el.setAttribute("aria-label", title);
  el.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true">${ICONS[icon]}</svg>`;
  if (onClick) el.addEventListener("click", onClick);
  return el;
}

/**
 * @param {object} deps
 * @param {() => {pid: string, number: number, label: string}[]} deps.rows  every page, in order
 * @param {() => string} deps.current                   the page this device shows
 * @param {(pid: string) => void} deps.show
 * @param {(pid: string, position: number) => void} deps.move
 * @param {(pid: string, name: string) => void} deps.rename
 * @param {(pid: string) => void} deps.remove           asks first
 * @param {((pid: string) => void) | null} deps.copyLink
 * @param {() => HTMLElement | null} deps.opener        the button that opens the list
 * @param {number} deps.nameMax
 */
export function createPageList(deps) {
  const style = make("style", "", STYLE);
  document.head.appendChild(style);
  const panel = make("section", "dock dock-pagelist");
  panel.id = "dock-pagelist";
  panel.hidden = true;
  panel.setAttribute("aria-label", "Page list");
  const search = make("input");
  search.type = "search";
  search.placeholder = "Find a page";
  search.setAttribute("aria-label", "Find a page");
  const list = make("div", "rows");
  panel.append(search, list);
  document.body.appendChild(panel);

  let renaming = null; // the page whose name is being typed
  let drag = null; // {pid, before, y, timer, stop} while a page is dragged

  const found = () => matchPages(deps.rows(), search.hidden ? "" : search.value);
  const rowOf = (pid) => [...list.children].find((row) => row.dataset.pid === pid) || null;

  function nameField(row) {
    const input = make("input");
    input.value = row.label;
    input.maxLength = deps.nameMax;
    input.setAttribute("aria-label", "Page name");
    let done = false;
    const finish = (save) => {
      if (done) return;
      done = true;
      renaming = null;
      if (save && input.value.trim() !== row.label) deps.rename(row.pid, input.value);
      render();
    };
    input.addEventListener("keydown", (ev) => {
      if (ev.key !== "Enter" && ev.key !== "Escape") return;
      ev.preventDefault();
      ev.stopPropagation();
      finish(ev.key === "Enter");
      const go = rowOf(row.pid);
      if (go) go.querySelector(".go").focus();
    });
    input.addEventListener("blur", () => finish(true));
    return input;
  }

  function startRename(pid) {
    renaming = null;
    render();
    renaming = pid;
    render();
    const row = rowOf(pid);
    const input = row && row.querySelector("input");
    if (!input) {
      renaming = null;
      return;
    }
    row.scrollIntoView({ block: "nearest" });
    input.focus();
    input.select();
  }

  function place(pid, before) {
    const to = dropPosition(deps.rows().map((row) => row.pid), pid, before);
    if (to != null) deps.move(pid, to);
  }

  /** Mark where the dragged page would land, from the pointer's height. */
  function aim() {
    const rows = [...list.children];
    const next = rows.find((row) => {
      const box = row.getBoundingClientRect();
      return drag.y < box.top + box.height / 2;
    });
    drag.before = next ? next.dataset.pid : null;
    for (const row of rows) {
      row.classList.toggle("drop-before", row === next);
      row.classList.toggle("drop-after", !next && row === rows[rows.length - 1]);
    }
  }

  function startDrag(ev, pid) {
    if (ev.button || drag) return;
    ev.preventDefault();
    const row = rowOf(pid);
    row.classList.add("dragged");
    const move = (e) => {
      if (e.pointerId !== ev.pointerId) return;
      drag.y = e.clientY;
      drag.moved = true;
      aim();
    };
    const end = (e) => {
      if (e.pointerId !== ev.pointerId) return;
      const { before, moved } = drag;
      drag.stop();
      render();
      if (moved && e.type === "pointerup") place(pid, before);
    };
    // Near an edge the list scrolls under a pointer that stays still.
    const timer = setInterval(() => {
      const box = list.getBoundingClientRect();
      const by = drag.y < box.top + 28 ? -9 : drag.y > box.bottom - 28 ? 9 : 0;
      if (!by || !drag.moved) return;
      list.scrollTop += by;
      aim();
    }, 16);
    const stop = () => {
      clearInterval(timer);
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", end);
      window.removeEventListener("pointercancel", end);
      drag = null;
    };
    drag = { pid, before: pid, y: ev.clientY, moved: false, stop };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", end);
    window.addEventListener("pointercancel", end);
  }

  function rowElement(row, total, whole) {
    const current = row.pid === deps.current();
    const el = make("div", `row${current ? " current" : ""}`);
    el.dataset.pid = row.pid;
    if (row.pid === renaming) {
      el.append(make("span", "number", row.number), nameField(row));
      return el;
    }
    const go = make("button", "go");
    go.type = "button";
    if (current) go.setAttribute("aria-current", "page");
    go.append(make("span", "number", row.number), make("span", "", row.label));
    go.addEventListener("click", () => {
      deps.show(row.pid);
      close();
    });
    el.appendChild(go);
    if (current) {
      el.appendChild(iconButton("rename", "Rename this page", () => startRename(row.pid)));
      if (deps.copyLink) {
        el.appendChild(iconButton("link", "Copy a link to this page", () => deps.copyLink(row.pid)));
      }
      const del = iconButton("remove", "Delete this page", () => deps.remove(row.pid));
      del.disabled = total <= 1;
      el.appendChild(del);
    }
    if (whole && total > 1) {
      const grip = iconButton("grip", `Move "${row.label}": drag, or press the up and down arrows`);
      grip.classList.add("grip");
      grip.addEventListener("pointerdown", (ev) => startDrag(ev, row.pid));
      grip.addEventListener("keydown", (ev) => {
        const by = ev.key === "ArrowUp" ? -1 : ev.key === "ArrowDown" ? 1 : 0;
        if (!by) return;
        ev.preventDefault();
        ev.stopPropagation();
        const to = row.number - 1 + by;
        if (to < 0 || to >= total) return;
        deps.move(row.pid, to);
        const moved = rowOf(row.pid);
        if (moved) {
          moved.scrollIntoView({ block: "nearest" });
          moved.querySelector(".grip").focus();
        }
      });
      el.appendChild(grip);
    }
    return el;
  }

  /** Redraw the rows; left alone while a name is typed or a page is dragged. */
  function render() {
    if (panel.hidden || drag) return;
    const all = deps.rows();
    if (renaming && all.some((row) => row.pid === renaming) && list.querySelector("input")) return;
    if (!all.some((row) => row.pid === renaming)) renaming = null;
    search.hidden = all.length < SEARCH_FROM;
    const shown = found();
    const top = list.scrollTop;
    list.replaceChildren(...shown.map((row) => rowElement(row, all.length, shown.length === all.length)));
    if (!shown.length) list.appendChild(make("p", "none", "No page has that name or number."));
    list.scrollTop = top;
  }

  function open() {
    search.value = "";
    panel.hidden = false;
    render();
    const row = rowOf(deps.current());
    if (row) row.scrollIntoView({ block: "center" });
    // No focus in the search on a touch screen: it would raise the keyboard.
    if (!search.hidden && matchMedia("(hover: hover)").matches) search.focus();
    else if (row) row.querySelector(".go").focus({ preventScroll: true });
    announce();
  }

  function close(refocus = false) {
    if (panel.hidden) return;
    if (drag) drag.stop();
    const field = list.querySelector("input");
    if (field) field.blur(); // keeps the name typed so far
    renaming = null;
    panel.hidden = true;
    announce();
    const opener = deps.opener();
    if (refocus && opener) opener.focus();
  }

  function announce() {
    const opener = deps.opener();
    if (opener) opener.setAttribute("aria-expanded", String(!panel.hidden));
  }

  search.addEventListener("input", render);
  panel.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") {
      ev.preventDefault();
      close(true);
    } else if (ev.key === "Enter" && ev.target === search) {
      ev.preventDefault();
      const first = found()[0];
      if (first) {
        deps.show(first.pid);
        close(true);
      }
    } else if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      const gos = [...list.querySelectorAll(".go")];
      const at = gos.indexOf(ev.target);
      const next = gos[at + (ev.key === "ArrowDown" ? 1 : -1)];
      if (next) next.focus();
      else if (ev.key === "ArrowUp" && !search.hidden) search.focus();
      ev.preventDefault();
    }
    ev.stopPropagation(); // the board's shortcuts stay out of the list
  });
  document.addEventListener(
    "pointerdown",
    (ev) => {
      const opener = deps.opener();
      if (panel.contains(ev.target) || (opener && opener.contains(ev.target))) return;
      close();
    },
    true,
  );

  return {
    render,
    close,
    toggle: () => (panel.hidden ? open() : close(true)),
    rename(pid) {
      if (panel.hidden) open();
      startRename(pid);
    },
    get isOpen() {
      return !panel.hidden;
    },
  };
}
