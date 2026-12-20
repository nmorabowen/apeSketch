/**
 * The history panel (#dock-history in board.html): the board's revision log,
 * newest first, with who made each revision, its note and when; click one to
 * see (highlighted on the page) which objects it touched; "Restore to here"
 * makes the page look as it did after it, as ONE new revision, and "Undo this
 * one" rolls that revision back (ADR 0016 A2, spec item 16). "Forget history"
 * purges the log for good (`POST /api/history/purge`): the records keep what
 * was erased from the board, and the saved file carries them, so a person can
 * drop them; the host refuses an agent that asks.
 *
 * It owns no document state and sends no ops: restores and rollbacks are
 * requests to the host (`POST /api/history/restore`, `POST /api/revert`), and
 * the board hears the result like any other change (a batch or a rollback patch).
 * Nothing runs until the panel is opened (the first request is the open), and
 * while it is open one tiny request per few seconds asks whether the revision
 * moved, so live ink pays nothing for it.
 *
 * `createHistoryModel` is the logic, with no DOM (tests/js/history_panel.mjs
 * runs it under node); `createHistoryPanel` is the DOM around it.
 */

export const PAGE_SIZE = 40;
export const POLL_MS = 3000;
export const ARM_MS = 5000;

/** "you" for this tab, `agent:<client>#<n>` as it is, "person" for any other board. */
export function describeAuthor(author, me) {
  if (!author) return "unknown";
  if (author === me) return "you";
  if (author.startsWith("agent:")) return author;
  if (/^web-[0-9a-z]+$/.test(author)) return "person";
  return author;
}

/** `time` (epoch seconds, or null when the host did not see it made) as short text. */
export function formatWhen(time, nowMs = Date.now()) {
  if (typeof time !== "number" || !Number.isFinite(time)) return "";
  const delta = Math.round((nowMs - time * 1000) / 1000);
  if (delta < 45) return "just now";
  if (delta < 3600) return `${Math.round(delta / 60)} min ago`;
  const when = new Date(time * 1000);
  const today = new Date(nowMs);
  const clock = when.toLocaleTimeString(undefined, { hour: "2-digit", minute: "2-digit" });
  if (when.toDateString() === today.toDateString()) return clock;
  return `${when.toLocaleDateString(undefined, { month: "short", day: "numeric" })} ${clock}`;
}

/** The ids a revision touched on `pageId`, part ids (`table/row/col`) folded into their object. */
export function idsOnPage(entry, pageId) {
  const ids = (entry && entry.touched && entry.touched[pageId]) || [];
  const seen = new Set();
  for (const id of ids) seen.add(String(id).split("/", 1)[0]);
  return [...seen];
}

/** One line for a revision: its note, else what it was. */
export function entryTitle(entry) {
  if (entry.note) return entry.note;
  if (entry.reverts != null) return `undo of r${entry.reverts}`;
  return entry.kind === "batch" ? "batch" : "edit";
}

/** The query of `GET /api/history`. */
export function historyUrl({ page = null, before = null, limit = PAGE_SIZE } = {}) {
  const query = new URLSearchParams();
  if (page) query.set("page", page);
  if (before != null) query.set("before", String(before));
  query.set("limit", String(limit));
  return `/api/history?${query.toString()}`;
}

/** What went wrong, from a refusal of the host, as one sentence. */
export function refusalText(status, body) {
  if (body && typeof body.message === "string" && body.message) return body.message;
  if (body && typeof body.error === "string" && body.error) return body.error;
  return `the host answered ${status}`;
}

/**
 * The panel's logic. `request(method, path, body)` resolves `{status, body}`
 * (the board's fetch with its token); `getPageId()` is the page on screen;
 * `me` is this tab's author name; `onChange()` asks the DOM to redraw;
 * `pageLabel(id)` names a page as the strip does (its id when not given).
 */
export function createHistoryModel({
  request,
  getPageId,
  me,
  onChange = () => {},
  pageLabel = (id) => id,
}) {
  const state = {
    open: false,
    entries: [],
    revision: 0,
    nextBefore: null,
    restorableFrom: null,
    loading: false,
    busy: false,
    pageOnly: true,
    selected: null,
    armed: null, // {kind: "restore" | "undo" | "purge", rev}
    message: "",
    error: false,
    token: 0, // a stale answer (the page or filter changed since) is dropped
  };

  function say(text, error = false) {
    state.message = text;
    state.error = error;
  }

  async function load({ append = false } = {}) {
    if (state.loading) return;
    state.loading = true;
    const token = ++state.token;
    onChange();
    try {
      const before = append ? state.nextBefore : null;
      const { status, body } = await request(
        "GET",
        historyUrl({ page: state.pageOnly ? getPageId() : null, before })
      );
      if (token !== state.token) return;
      if (status !== 200) {
        say(refusalText(status, body), true);
        return;
      }
      state.entries = append ? state.entries.concat(body.entries) : body.entries;
      state.revision = body.revision;
      state.nextBefore = body.next_before;
      state.restorableFrom = body.restorable_from;
      if (state.selected != null && !state.entries.some((e) => e.rev === state.selected)) {
        if (!append) state.selected = null;
      }
    } catch (err) {
      if (token === state.token) say(String((err && err.message) || err), true);
    } finally {
      if (token === state.token) state.loading = false;
      onChange();
    }
  }

  /** Has the revision moved since the list was read? One small request. */
  async function poll() {
    if (!state.open || state.loading || state.busy) return false;
    try {
      const { status, body } = await request("GET", historyUrl({ limit: 1 }));
      if (status === 200 && body.revision !== state.revision) {
        await load();
        return true;
      }
    } catch {
      // The next poll will try again; the list on screen is still true.
    }
    return false;
  }

  async function post(path, body, done) {
    state.busy = true;
    state.armed = null;
    say("");
    onChange();
    try {
      const { status, body: answer } = await request("POST", path, body);
      if (status === 200) say(done(answer));
      else say(refusalText(status, answer), true);
    } catch (err) {
      say(String((err && err.message) || err), true);
    } finally {
      state.busy = false;
      onChange();
    }
    await load();
  }

  const model = {
    state,
    load,
    poll,

    setOpen(open) {
      state.open = !!open;
      if (!state.open) {
        state.selected = null;
        state.armed = null;
      }
      onChange();
      if (state.open) return load();
      return Promise.resolve();
    },

    setPageOnly(value) {
      state.pageOnly = !!value;
      state.selected = null;
      state.nextBefore = null;
      state.token += 1; // an answer still in flight is for the old filter
      state.loading = false;
      return load();
    },

    select(rev) {
      state.selected = state.selected === rev ? null : rev;
      state.armed = null;
      say("");
      onChange();
    },

    selectedEntry() {
      return state.entries.find((e) => e.rev === state.selected) || null;
    },

    /** Page-space ids to highlight on the page on screen. */
    highlightIds() {
      const entry = model.selectedEntry();
      return entry ? idsOnPage(entry, getPageId()) : [];
    },

    /** The first click arms a destructive button; the second one (within ARM_MS) sends. */
    arm(kind, rev) {
      state.armed = { kind, rev };
      onChange();
    },

    disarm() {
      if (!state.armed) return;
      state.armed = null;
      onChange();
    },

    isArmed(kind, rev) {
      return !!state.armed && state.armed.kind === kind && state.armed.rev === rev;
    },

    restore(rev) {
      const page = getPageId();
      return post("/api/history/restore", { rev, page, author: me }, (a) =>
        `restored ${pageLabel(a.page)} to r${rev} (new revision r${a.rev})`
      );
    },

    undo(rev) {
      return post("/api/revert", { rev, author: me }, (a) =>
        `rolled r${rev} back (new revision r${a.rev})`
      );
    },

    /** Forget the whole history, here and in the saved file. It cannot be undone. */
    purge() {
      state.selected = null;
      return post("/api/history/purge", { confirm: true }, (a) =>
        `history forgotten (${a.purged} revision${a.purged === 1 ? "" : "s"}); the board is as it was`
      );
    },
  };
  return model;
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

/**
 * The DOM around the model. `request` as for the model; `boundsOf(id)` gives an
 * object's page-space box `{minX, minY, maxX, maxY}` on the page on screen, or
 * null when it is gone; `onHighlight(boxes)` hands the board the boxes to draw;
 * `onOpenChange(open)` tells the toolbar button.
 */
export function createHistoryPanel({
  root,
  request,
  getPageId,
  me,
  boundsOf,
  onHighlight,
  onOpenChange = () => {},
  pageLabel,
}) {
  let armTimer = null;
  const head = el("div", "hist-head");
  const title = el("div", "label", "History");
  const pageOnly = el("label", "hist-filter");
  const pageBox = document.createElement("input");
  pageBox.type = "checkbox";
  pageBox.checked = true;
  pageOnly.append(pageBox, document.createTextNode(" this page"));
  const refresh = el("button", "hist-icon", "↻");
  refresh.type = "button";
  refresh.title = "Refresh";
  const close = el("button", "hist-icon", "✕");
  close.type = "button";
  close.title = "Close";
  head.append(title, pageOnly, refresh, close);

  const list = el("div", "hist-list");
  list.setAttribute("role", "listbox");
  const more = el("button", "hist-more", "Older…");
  more.type = "button";
  const detail = el("div", "hist-detail");
  const status = el("div", "hist-status");
  status.setAttribute("aria-live", "polite");
  const purge = el("button", "hist-purge", "Forget history…");
  purge.type = "button";
  purge.title =
    "Forget every revision for good, here and in the saved file. The board stays as it is; " +
    "what was erased from it can no longer be brought back, and nothing before now can be undone.";
  root.replaceChildren(head, list, more, detail, status, purge);

  let lastBoxesKey = "";

  function render() {
    const s = model.state;
    root.toggleAttribute("hidden", !s.open);
    root.classList.toggle("open", s.open);
    if (!s.open) return;
    list.replaceChildren();
    const now = Date.now();
    for (const entry of s.entries) {
      const row = el("button", "hist-item");
      row.type = "button";
      row.setAttribute("role", "option");
      row.setAttribute("aria-selected", String(entry.rev === s.selected));
      row.classList.toggle("active", entry.rev === s.selected);
      row.classList.toggle("rolled-back", !!entry.rolled_back);
      const top = el("div", "hist-top");
      top.append(el("span", "hist-rev", `r${entry.rev}`), el("span", "hist-who", describeAuthor(entry.author, me)));
      const when = formatWhen(entry.time, now);
      if (when) top.append(el("span", "hist-when", when));
      row.append(top, el("div", "hist-note", entryTitle(entry)));
      row.onclick = () => model.select(entry.rev);
      list.append(row);
    }
    if (!s.entries.length && !s.loading) list.append(el("div", "label", "Nothing recorded yet"));
    more.hidden = s.nextBefore == null;
    more.disabled = s.loading;
    renderDetail();
    status.textContent = s.busy ? "working…" : s.message;
    status.classList.toggle("error", s.error);
    const purging = model.isArmed("purge", 0);
    purge.textContent = purging ? "Confirm: forget it all, for good" : "Forget history…";
    purge.classList.toggle("armed", purging);
    purge.disabled = s.busy || (!s.entries.length && !purging);
    const boxes = [];
    for (const id of model.highlightIds()) {
      const box = boundsOf(id);
      if (box) boxes.push(box);
    }
    const key = JSON.stringify(boxes);
    if (key !== lastBoxesKey) {
      lastBoxesKey = key;
      onHighlight(boxes);
    }
  }

  function renderDetail() {
    const s = model.state;
    detail.replaceChildren();
    const entry = model.selectedEntry();
    detail.hidden = !entry;
    if (!entry) return;
    const pageId = getPageId();
    const ids = idsOnPage(entry, pageId);
    const present = ids.filter((id) => boundsOf(id)).length;
    const gone = ids.length - present;
    const lines = [`r${entry.rev} · ${describeAuthor(entry.author, me)}`];
    if (entry.note) lines.push(entry.note);
    lines.push(
      ids.length
        ? `touched ${ids.length} on this page` + (gone ? ` (${gone} no longer there)` : " (highlighted)")
        : "touched nothing on this page"
    );
    if (entry.rolled_back) lines.push(`rolled back by r${entry.reverted_by}`);
    for (const line of lines) detail.append(el("div", "hist-line", line));
    const buttons = el("div", "hist-buttons");
    const restoreOk = entry.restorable && !s.busy;
    const restore = el(
      "button",
      "hist-action",
      model.isArmed("restore", entry.rev) ? "Confirm restore" : "Restore to here"
    );
    restore.type = "button";
    restore.disabled = !restoreOk;
    restore.title = entry.restorable
      ? `Make this page look as it did after r${entry.rev}, as a new revision`
      : "Older revisions on this board have lost their records";
    restore.onclick = () => act("restore", entry.rev);
    const undo = el(
      "button",
      "hist-action",
      model.isArmed("undo", entry.rev) ? "Confirm undo" : "Undo this one"
    );
    undo.type = "button";
    undo.disabled = !(entry.revertible && !s.busy);
    undo.title = entry.revertible
      ? `Roll r${entry.rev} back as a new revision`
      : entry.rolled_back
        ? "Already rolled back"
        : entry.records
          ? "Something it changed was changed again since (or it changed nothing)"
          : "No records kept for this revision";
    undo.onclick = () => act("undo", entry.rev);
    buttons.append(restore, undo);
    detail.append(buttons);
  }

  function act(kind, rev) {
    if (!model.isArmed(kind, rev)) {
      model.arm(kind, rev);
      clearTimeout(armTimer);
      armTimer = setTimeout(() => model.disarm(), ARM_MS);
      return;
    }
    clearTimeout(armTimer);
    if (kind === "restore") model.restore(rev);
    else if (kind === "purge") model.purge();
    else model.undo(rev);
  }

  const model = createHistoryModel({ request, getPageId, me, onChange: render, pageLabel });
  let poller = null;
  let shownPage = getPageId();

  pageBox.onchange = () => model.setPageOnly(pageBox.checked);
  refresh.onclick = () => model.load();
  more.onclick = () => model.load({ append: true });
  close.onclick = () => panel.setOpen(false);
  purge.onclick = () => act("purge", 0);

  const panel = {
    model,
    get isOpen() {
      return model.state.open;
    },
    setOpen(open) {
      clearInterval(poller);
      poller = null;
      if (open) poller = setInterval(() => model.poll(), POLL_MS);
      else onHighlight([]);
      lastBoxesKey = "";
      shownPage = getPageId();
      onOpenChange(!!open);
      return model.setOpen(open);
    },
    toggle() {
      return panel.setOpen(!model.state.open);
    },
    /** The host forgot its history (this board or another asked): read the empty log. */
    purged() {
      if (model.state.open) model.load();
    },
    /** The page on screen changed: reread, and drop the highlight. */
    pageChanged() {
      const now = getPageId();
      if (now === shownPage) return;
      shownPage = now;
      if (model.state.open) model.setPageOnly(model.state.pageOnly);
    },
  };
  return panel;
}
