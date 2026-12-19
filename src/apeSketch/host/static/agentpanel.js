/**
 * The "Agents" panel: the recent agent batches, each with "Undo" (spec item 15).
 *
 * Undo is `POST /api/revert {rev}`: the host rolls that revision back as a new
 * revision and tells every board (a `batch` of erases, or a `rollback`
 * message: rollback.js), so nothing here touches the board's copy of the page.
 * A refusal comes back with a reason and the ids a later change put in the
 * way; `refusalText` says it in plain words and the board selects those
 * objects if they are on the page.
 *
 * The functions before `createAgentPanel` are pure and run under node
 * (tests/js/agents_board.mjs); the panel builds its rows with the DOM it is
 * handed.
 */

/** Batches listed at most. */
export const PANEL_LIMIT = 12;
/** Revisions the panel reads back from the host's journal. */
export const JOURNAL_WINDOW = 300;
/** Ids a refusal names before it says "and N more". */
const NAMED_MAX = 3;

export function isAgent(author) {
  return typeof author === "string" && author.startsWith("agent:");
}

/** "claude#1" for "agent:claude#1". */
export function shortActor(author) {
  return isAgent(author) ? author.slice("agent:".length) : String(author || "");
}

/**
 * The agent batches that can still be undone, newest first.
 *
 * `revisions` is `GET /api/changes`'s list. A rollback is not listed, and a
 * batch a rollback took back is not either, unless that rollback was itself
 * rolled back (the batch is on the board again).
 */
export function recentAgentBatches(revisions, limit = PANEL_LIMIT) {
  const revertedBy = new Map();
  for (const r of revisions || []) {
    if (r && typeof r.reverts === "number") revertedBy.set(r.reverts, r.rev);
  }
  const out = [];
  for (let i = (revisions || []).length - 1; i >= 0 && out.length < limit; i--) {
    const r = revisions[i];
    if (!r || !isAgent(r.author) || typeof r.reverts === "number") continue;
    const by = revertedBy.get(r.rev);
    if (by !== undefined && !revertedBy.has(by)) continue; // taken back and still gone
    let objects = 0;
    for (const ids of Object.values(r.touched || {})) objects += ids.length;
    out.push({
      rev: r.rev,
      author: r.author,
      who: shortActor(r.author),
      note: r.note || "",
      objects,
      pages: (r.pages || []).length,
    });
  }
  return out;
}

/** "just now", "3 min ago", "2 h ago" for `ms` milliseconds, or "" when it is unknown. */
export function agoText(ms) {
  if (!Number.isFinite(ms) || ms < 0) return "";
  const s = Math.floor(ms / 1000);
  if (s < 10) return "just now";
  if (s < 60) return `${s} s ago`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} min ago`;
  return `${Math.floor(m / 60)} h ago`;
}

/** What the board knows of object `id` in words: `text t1 "first"`, or `t1 (not on the page)`. */
export function objectLabel(Kinds, page, id) {
  const kind = page ? Kinds.kindOf(page, id) : null;
  if (!kind) return `${id} (not on the page now)`;
  const obj = page[kind.collection][id];
  let words = "";
  if (obj && typeof obj.content === "string") words = obj.content.trim().replace(/\s+/g, " ");
  if (words.length > 24) words = `${words.slice(0, 23)}…`;
  return words ? `${kind.name} ${id} "${words}"` : `${kind.name} ${id}`;
}

function nameList(names) {
  if (names.length <= NAMED_MAX) return names.join(", ");
  return `${names.slice(0, NAMED_MAX).join(", ")} and ${names.length - NAMED_MAX} more`;
}

/**
 * A refused rollback in plain words.
 *
 * @param {number} status                 the HTTP status
 * @param {object} body                   the JSON body (`revert_refused`, ...)
 * @param {number} rev                    the revision the person tried
 * @param {(id: string) => string} labelOf  names an object (`objectLabel`)
 */
export function refusalText(status, body, rev, labelOf) {
  const b = body || {};
  if (b.error === "revert_refused") {
    switch (b.reason) {
      case "conflict": {
        const names = (b.changed || []).map(labelOf);
        const pages = (b.pages || []).map((id) => `the background of page ${id}`);
        const what = nameList([...names, ...pages]) || "something it changed";
        return (
          `Can't undo r${rev}: ${what} was changed afterwards by a later edit. ` +
          "Undo that edit first, or fix it by hand."
        );
      }
      case "no_records":
        return `Can't undo r${rev}: it is too old, the board no longer keeps what it changed.`;
      case "reverted":
        return `r${rev} was already undone${b.reverted_by ? ` (by r${b.reverted_by})` : ""}.`;
      case "empty":
        return `r${rev} changed nothing, so there is nothing to undo.`;
      case "unknown":
        return `r${rev} is not in this board's history any more.`;
      default:
        break;
    }
  }
  const why = b.message || b.error || `status ${status}`;
  return `Can't undo r${rev}: ${why}`;
}

/** The ids a refusal names (`changed`), for the board to select. */
export function refusalIds(body) {
  return body && body.error === "revert_refused" && Array.isArray(body.changed) ? body.changed : [];
}

/**
 * @param {object} host
 * @param {HTMLElement} host.list                 where the rows go
 * @param {HTMLElement} host.note                 where a refusal is said
 * @param {() => Promise<object[]>} host.fetchRevisions   the journal's recent revisions
 * @param {(rev: number) => Promise<{status: number, body: object}>} host.revert
 * @param {(id: string) => string} host.labelOf
 * @param {(ids: string[]) => number} host.selectIds   select what is on the page; how many were
 * @param {(text: string) => void} host.status
 * @param {() => number} [host.clock]             milliseconds (Date.now)
 */
export function createAgentPanel(host) {
  const clock = host.clock || (() => Date.now());
  /** rev -> when this board heard of it (the journal keeps no times). */
  const arrived = new Map();
  let busy = false;
  let open = false;
  let rows = [];

  function say(text, isError) {
    if (host.note) {
      host.note.textContent = text;
      host.note.classList.toggle("error", !!isError);
    }
    host.status(text);
  }

  function render() {
    const list = host.list;
    list.textContent = "";
    if (!rows.length) {
      const empty = document.createElement("div");
      empty.className = "agent-empty";
      empty.textContent = "No agent batches to undo.";
      list.appendChild(empty);
      return;
    }
    const now = clock();
    rows.forEach((row, index) => {
      const item = document.createElement("div");
      item.className = "agent-item";
      item.setAttribute("role", "listitem");
      const meta = document.createElement("div");
      meta.className = "meta";
      const name = document.createElement("span");
      name.className = "name";
      name.textContent = row.note ? `${row.who}: ${row.note}` : row.who;
      name.title = name.textContent;
      const when = document.createElement("span");
      when.className = "when";
      const age = arrived.has(row.rev) ? agoText(now - arrived.get(row.rev)) : "";
      const count = `${row.objects} object${row.objects === 1 ? "" : "s"}`;
      when.textContent = [`r${row.rev}`, count, age].filter(Boolean).join(" · ");
      meta.append(name, when);
      const button = document.createElement("button");
      button.type = "button";
      button.className = "agent-undo";
      button.textContent = index === 0 ? "Undo last" : "Undo";
      button.title = `Undo r${row.rev}: take back what ${row.who} did in this batch`;
      button.disabled = busy;
      button.addEventListener("click", () => undo(row));
      item.append(meta, button);
      host.list.appendChild(item);
    });
  }

  async function refresh() {
    try {
      rows = recentAgentBatches(await host.fetchRevisions());
    } catch (_) {
      rows = [];
      say("could not read the board's history", true);
    }
    render();
  }

  async function undo(row) {
    if (busy) return;
    busy = true;
    render();
    try {
      const { status, body } = await host.revert(row.rev);
      if (status === 200) {
        say(`undid r${row.rev}: ${row.who}${row.note ? `: ${row.note}` : ""}`, false);
      } else {
        const ids = refusalIds(body);
        let text = refusalText(status, body, row.rev, host.labelOf);
        const found = ids.length ? host.selectIds(ids) : 0;
        if (found) text += ` (selected on the page)`;
        say(text, true);
      }
    } catch (err) {
      say(`Can't undo r${row.rev}: ${err && err.message ? err.message : err}`, true);
    } finally {
      busy = false;
    }
    await refresh();
  }

  return {
    /** The panel was opened or closed. */
    setOpen(next) {
      open = !!next;
      if (open) {
        if (host.note) host.note.textContent = "";
        refresh();
      }
    },
    /** A `batch` or `rollback` message reached the board: remember when, redraw if shown. */
    heard(msg) {
      if (msg && typeof msg.rev === "number" && !arrived.has(msg.rev)) {
        arrived.set(msg.rev, clock());
        if (arrived.size > 500) arrived.delete(arrived.keys().next().value);
      }
      if (open && !busy) refresh();
    },
    refresh,
    get rows() {
      return rows;
    },
  };
}
