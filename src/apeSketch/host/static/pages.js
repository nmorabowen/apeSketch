/**
 * Pages on the board (spec item 17): the page strip, the board's mirror of the
 * page ops, and deep links.
 *
 * Which page this device shows is this device's own (ADR 0006): it is never
 * an op and never reaches the Document. The device remembers it (localStorage,
 * per board) and a deep link (#page=..&obj=..&region=x,y,w,h) can set it. The
 * Document's active_page_id is only the default page for a device that has
 * none yet.
 *
 * The pure helpers (parseDeepLink, pageOrder, applyPageOp, ...) run under
 * node too (tests/js/pages_board.mjs); createPageStrip needs a DOM.
 */

/** The ops that change the pages of a board rather than what is on one. */
export const PAGE_OPS = new Set(["add_page", "rename_page", "move_page", "delete_page"]);

/** Longest page name (ops/page.py PAGE_NAME_MAX). */
export const PAGE_NAME_MAX = 80;

// Control characters and bidirectional overrides (ops/_base.py UNSAFE_ID_CHARS).
const UNSAFE_NAME_CHARS = /[\u0000-\u001f\u007f-\u009f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]/g;

/**
 * A page name as the host keeps it (ops/page.py page_name): control characters
 * and bidirectional overrides dropped, trimmed. A name with a line break is
 * refused by the host; the strip never sends one (it turns them into spaces).
 */
export function cleanPageName(name) {
  const text = String(name == null ? "" : name).trim();
  if (/[\r\n]/.test(text)) return text;
  return text.replace(UNSAFE_NAME_CHARS, "").trim();
}

/**
 * The page `pid` of `doc`, only when it is one of its own pages: a page id such
 * as "constructor" must never answer with Object.prototype (the host refuses
 * such ids for a new page; a file saved before may hold one).
 */
export function pageOf(doc, pid) {
  const pages = doc && doc.pages;
  return pages && Object.prototype.hasOwnProperty.call(pages, pid) ? pages[pid] : undefined;
}

/** `map` as an object without a prototype (kinds/index.js safeMap; pages.js loads alone). */
function safeMap(map) {
  if (map && Object.getPrototypeOf(map) === null) return map;
  const out = Object.create(null);
  if (map) for (const key of Object.keys(map)) out[key] = map[key];
  return out;
}

/** Make `doc.pages` a map safe for any page id off the wire (call on every snapshot). */
export function hardenPages(doc) {
  if (doc) doc.pages = safeMap(doc.pages);
  return doc;
}

/**
 * The deep link in a location hash, or null when it names none of page, obj
 * or region. A region is {x, y, width, height} in page px; a malformed one
 * is dropped.
 */
export function parseDeepLink(hash) {
  const raw = String(hash || "").replace(/^#/, "");
  if (!raw) return null;
  const params = new URLSearchParams(raw);
  const page = params.get("page") || null;
  const obj = params.get("obj") || null;
  let region = null;
  const rawRegion = params.get("region");
  if (rawRegion) {
    const parts = rawRegion.split(",").map((part) => Number(part.trim()));
    if (parts.length === 4 && parts.every(Number.isFinite) && parts[2] > 0 && parts[3] > 0) {
      region = { x: parts[0], y: parts[1], width: parts[2], height: parts[3] };
    }
  }
  if (!page && !obj && !region) return null;
  return { page, obj, region };
}

/** The hash of a deep link (agent/bodies.py deep_link writes the same). */
export function formatDeepLink({ page, obj = null, region = null }) {
  const params = new URLSearchParams();
  params.set("page", page);
  if (obj) params.set("obj", obj);
  if (region) params.set("region", [region.x, region.y, region.width, region.height].join(","));
  return `#${params.toString().replace(/%2C/g, ",")}`;
}

/** The page ids in order: the document's page_order (the pages it names), then the rest. */
export function pageOrder(doc) {
  const pages = (doc && doc.pages) || {};
  const listed = doc && Array.isArray(doc.page_order) ? doc.page_order : [];
  const out = [];
  for (const pid of [...listed, ...Object.keys(pages)]) {
    if (pageOf(doc, pid) && !out.includes(pid)) out.push(pid);
  }
  return out;
}

/** What the strip calls a page: its name, else "Page <n>" by its place. */
export function pageLabel(doc, pid) {
  const page = pageOf(doc, pid);
  if (page && page.name) return page.name;
  const at = pageOrder(doc).indexOf(pid);
  return at >= 0 ? `Page ${at + 1}` : pid;
}

/** The page a device on `deleted` moves to: the one now in its place, else the last. */
export function pageAfterDelete(before, deleted, after) {
  if (!after.length) return null;
  const at = Math.max(0, before.indexOf(deleted));
  return after[Math.min(at, after.length - 1)];
}

/** A page id no page has: pg-<6 letters or digits>. */
export function newPageId(doc, random = Math.random) {
  for (;;) {
    const id = `pg-${random().toString(36).slice(2, 8)}`;
    if (id.length === 9 && !pageOf(doc, id)) return id;
  }
}

/**
 * Mirror a page op on the board's copy of the Document, as Document._add_page
 * .. _delete_page do. Returns null for any other op, else
 * {op, pageId, before, deleted?}: `before` is the page order before the op,
 * `deleted` the page it took away. An op the host would refuse changes nothing.
 */
export function applyPageOp(doc, op, emptyPage) {
  if (!op || !PAGE_OPS.has(op.op)) return null;
  hardenPages(doc);
  const order = pageOrder(doc);
  const pid = op.page_id || "p0";
  const result = { op: op.op, pageId: pid, before: order.slice() };
  if (op.op === "add_page") {
    if (pageOf(doc, pid)) return result;
    const model = pageOf(doc, doc.active_page_id) || pageOf(doc, order[0]) || null;
    const page = emptyPage(pid);
    if (model) {
      page.width = model.width;
      page.height = model.height;
      page.background = model.background;
    }
    const name = cleanPageName(op.name);
    if (name) page.name = name;
    doc.pages[pid] = page;
    const at = op.position == null ? order.length : Math.min(op.position, order.length);
    order.splice(at, 0, pid);
  } else if (op.op === "rename_page") {
    const page = pageOf(doc, pid);
    if (!page) return result;
    const name = cleanPageName(op.name);
    if (name) page.name = name;
    else delete page.name;
  } else if (op.op === "move_page") {
    const at = order.indexOf(pid);
    if (at < 0) return result;
    order.splice(at, 1);
    order.splice(Math.min(op.position, order.length), 0, pid);
  } else if (op.op === "delete_page") {
    if (!pageOf(doc, pid) || order.length <= 1) return result;
    delete doc.pages[pid];
    order.splice(order.indexOf(pid), 1);
    if (doc.active_page_id === pid) doc.active_page_id = pageAfterDelete(result.before, pid, order);
    result.deleted = pid;
  }
  doc.page_order = order;
  return result;
}

/**
 * A rollback's `structure` (spec item 17): every page's header in the new
 * order (src/apeSketch/document.py RevertResult.structure). Pages it lacks go,
 * pages it names that `doc` lacks come empty (the rollback's patch fills them),
 * names, sizes, backgrounds and the order follow; the header marked `default`
 * is the default page (else the default moves if it went). Returns the page
 * order before, or null when `headers` names no page.
 *
 * `keep(pid)` names a page this device added that the host has not applied
 * yet (its add_page is still on the way, so it lands after the rollback): it
 * stays, at its place, as rollback.js keeps an object the host has not heard
 * of (rollback.js inFlight).
 */
export function applyPageStructure(doc, headers, emptyPage, keep = () => false) {
  hardenPages(doc);
  const before = pageOrder(doc);
  const order = [];
  let marked = null;
  for (const header of headers || []) {
    if (!header || typeof header.page_id !== "string" || order.includes(header.page_id)) continue;
    const pid = header.page_id;
    const page = pageOf(doc, pid) || (doc.pages[pid] = emptyPage(pid));
    if (header.name) page.name = header.name;
    else delete page.name;
    if (typeof header.width === "number") page.width = header.width;
    if (typeof header.height === "number") page.height = header.height;
    if (typeof header.background === "string") page.background = header.background;
    if (header.default === true) marked = pid;
    order.push(pid);
  }
  if (!order.length) return null;
  before.forEach((pid, at) => {
    if (!order.includes(pid) && keep(pid)) order.splice(Math.min(at, order.length), 0, pid);
  });
  for (const pid of before) {
    if (!order.includes(pid)) delete doc.pages[pid];
  }
  doc.page_order = order;
  if (marked) doc.active_page_id = marked;
  else if (!pageOf(doc, doc.active_page_id)) doc.active_page_id = pageAfterDelete(before, doc.active_page_id, order);
  return before;
}

/**
 * Whether `op` (sent by this device, or heard from the host) takes away the
 * page `shown`: board.js ends or drops what is in progress there first.
 */
export function takesPage(doc, op, shown) {
  if (!op || op.op !== "delete_page" || (op.page_id || "p0") !== shown) return false;
  return !!pageOf(doc, shown) && pageOrder(doc).length > 1;
}

/** Whether a rollback's `structure` leaves out the page `shown` (it goes). */
export function structureDrops(headers, shown, keep = () => false) {
  const listed = (headers || []).some((h) => h && h.page_id === shown);
  return !!(headers && headers.length) && !listed && !keep(shown);
}

// ---------------------------------------------------------------- this device's page

const STORE_PREFIX = "apesketch.page.";

/** The page this device showed last on board `key` (a session id), or null. */
export function storedPage(key) {
  try {
    return localStorage.getItem(STORE_PREFIX + (key || "board"));
  } catch (_) {
    return null;
  }
}

export function rememberPage(key, pid) {
  try {
    localStorage.setItem(STORE_PREFIX + (key || "board"), pid);
  } catch (_) {
    // private mode or full: the device forgets, nothing else changes
  }
}

// ---------------------------------------------------------------- the strip

const STYLE = `
.dock-pages {
  top: 12px;
  left: 50%;
  /* Not transform: the dock-in-br animation owns that and would undo it. */
  translate: -50% 0;
  width: max-content;
  align-items: center;
  touch-action: pan-x;
  max-width: min(720px, calc(100vw - 280px));
  overflow-x: auto;
  scrollbar-width: thin;
  animation-name: dock-in-br;
}
.dock-pages > * { flex: 0 0 auto; }
.dock-pages .page-tab {
  width: auto;
  min-width: 0;
  max-width: 160px;
  height: 30px;
  padding: 0 10px;
  font: inherit;
  font-size: 12px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  display: block;
  color: var(--muted);
}
.dock-pages .page-tab.active {
  color: var(--ink);
  background: var(--line);
  font-weight: 600;
}
.dock-pages .page-act {
  width: 28px;
  height: 30px;
  font: inherit;
  font-size: 14px;
  line-height: 1;
  color: var(--muted);
}
.dock-pages .sep { width: 1px; height: 20px; margin: 0 2px; background: var(--line); }
@media (max-width: 640px) {
  .dock-pages { max-width: calc(100vw - 24px); top: 52px; }
}
`;

function injectStyle() {
  if (document.getElementById("pages-style")) return;
  const style = document.createElement("style");
  style.id = "pages-style";
  style.textContent = STYLE;
  document.head.appendChild(style);
}

function button(className, text, title, onClick) {
  const el = document.createElement("button");
  el.type = "button";
  el.className = className;
  el.textContent = text;
  el.title = title;
  el.addEventListener("click", onClick);
  return el;
}

/**
 * The page strip: a tab per page (click to show it, double-click to rename),
 * and for the page shown rename, move left / right and delete (with a
 * confirm), then add.
 *
 * @param {object} deps
 * @param {HTMLElement} deps.el                  the strip's container (#dock-pages)
 * @param {() => object} deps.doc                the board's copy of the Document
 * @param {() => string} deps.current            the page this device shows
 * @param {(pid: string) => void} deps.show      show a page on this device
 * @param {(op: object) => void} deps.send       record undo, apply, send
 * @param {(msg: string) => void} deps.status
 * @param {(pid: string) => string} [deps.link]  this board's deep link to a page
 */
export function createPageStrip(deps) {
  injectStyle();
  const el = deps.el;

  function rename(pid) {
    const doc = deps.doc();
    const page = pageOf(doc, pid);
    if (!page) return;
    const typed = window.prompt("Page name", page.name || pageLabel(doc, pid));
    if (typed == null) return;
    const name = cleanPageName(typed.replace(/[\r\n]+/g, " ")).slice(0, PAGE_NAME_MAX);
    if (name === (page.name || "")) return;
    deps.send({ op: "rename_page", page_id: pid, name });
  }

  function move(pid, by) {
    const order = pageOrder(deps.doc());
    const at = order.indexOf(pid);
    const to = at + by;
    if (at < 0 || to < 0 || to >= order.length) return;
    deps.send({ op: "move_page", page_id: pid, position: to });
  }

  function remove(pid) {
    const doc = deps.doc();
    const page = pageOf(doc, pid);
    if (!page) return;
    if (pageOrder(doc).length <= 1) {
      deps.status("a board keeps at least one page");
      return;
    }
    const count = Array.isArray(page.z_order) ? page.z_order.length : 0;
    const label = pageLabel(doc, pid);
    const what = count ? ` and the ${count} object${count === 1 ? "" : "s"} on it` : "";
    if (!window.confirm(`Delete page "${label}"${what}?`)) return;
    deps.send(count ? { op: "delete_page", page_id: pid, force: true } : { op: "delete_page", page_id: pid });
  }

  function add() {
    const doc = deps.doc();
    const order = pageOrder(doc);
    const pid = newPageId(doc);
    const at = order.indexOf(deps.current());
    deps.send({ op: "add_page", page_id: pid, name: "", position: at < 0 ? order.length : at + 1 });
    deps.show(pid);
  }

  function render() {
    if (!el) return;
    const doc = deps.doc();
    const order = pageOrder(doc);
    const current = deps.current();
    el.hidden = false;
    el.replaceChildren();
    for (const pid of order) {
      const tab = button(
        `page-tab${pid === current ? " active" : ""}`,
        pageLabel(doc, pid),
        `${pageLabel(doc, pid)} (double-click to rename)`,
        () => deps.show(pid),
      );
      tab.setAttribute("aria-pressed", pid === current ? "true" : "false");
      tab.addEventListener("dblclick", () => rename(pid));
      el.appendChild(tab);
    }
    const sep = document.createElement("div");
    sep.className = "sep";
    sep.setAttribute("aria-hidden", "true");
    el.appendChild(sep);
    const at = order.indexOf(current);
    const left = button("page-act", "\u2039", "Move this page left", () => move(current, -1));
    const right = button("page-act", "\u203a", "Move this page right", () => move(current, 1));
    left.disabled = at <= 0;
    right.disabled = at < 0 || at >= order.length - 1;
    el.appendChild(left);
    el.appendChild(right);
    el.appendChild(button("page-act", "\u270e", "Rename this page", () => rename(current)));
    if (deps.link && navigator.clipboard) {
      el.appendChild(
        button("page-act", "#", "Copy a link to this page", () => {
          navigator.clipboard.writeText(deps.link(current)).then(
            () => deps.status("link to this page copied"),
            () => deps.status(deps.link(current)),
          );
        }),
      );
    }
    const del = button("page-act", "\u00d7", "Delete this page", () => remove(current));
    del.disabled = order.length <= 1;
    el.appendChild(del);
    el.appendChild(button("page-act", "+", "Add a page after this one", () => add()));
  }

  return { render };
}
