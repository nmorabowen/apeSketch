// The history panel's logic (historypanel.js) under node: no DOM, a stand-in
// for the host. Prints one JSON object of results for tests/test_history.py.

import { pathToFileURL } from "node:url";
import path from "node:path";

const staticDir = process.argv[2];
const mod = await import(pathToFileURL(path.join(staticDir, "historypanel.js")).href);
const out = {};

function entry(rev, extra = {}) {
  return {
    rev,
    kind: "batch",
    author: "agent:a#1",
    note: `n${rev}`,
    time: null,
    ops: 1,
    touched: { p0: ["a", "tb/r1/c1", "a"], p1: ["z"] },
    pages: [],
    records: true,
    revertible: true,
    restorable: true,
    reverts: null,
    reverted_by: null,
    rolled_back: false,
    ...extra,
  };
}

/** A host that answers from `script`, and records every request. */
function host(script) {
  const calls = [];
  const request = async (method, url, body) => {
    calls.push({ method, url, body });
    const answer = script(method, url, body);
    return answer instanceof Promise ? answer : answer;
  };
  return { calls, request };
}

const listing = (entries, revision, nextBefore = null) => ({
  status: 200,
  body: { revision, entries, next_before: nextBefore, restorable_from: null },
});

// ---- pure helpers
out.helpers = {
  you: mod.describeAuthor("web-abc123", "web-abc123"),
  person: mod.describeAuthor("web-zzz999", "web-abc123"),
  agent: mod.describeAuthor("agent:b#2", "web-abc123"),
  empty: mod.describeAuthor("", "web-abc123"),
  nowText: mod.formatWhen(1000, 1000 * 1000 + 5000),
  minText: mod.formatWhen(1000, 1000 * 1000 + 5 * 60 * 1000),
  unknownTime: mod.formatWhen(null),
  ids: mod.idsOnPage(entry(3), "p0"),
  noIds: mod.idsOnPage(entry(3), "p9"),
  title: [mod.entryTitle(entry(3)), mod.entryTitle(entry(4, { note: "", reverts: 3 })), mod.entryTitle(entry(5, { note: "", kind: "op" }))],
  url: [mod.historyUrl({ page: "p0" }), mod.historyUrl({ before: 7, limit: 5 }), mod.historyUrl()],
  refusal: [
    mod.refusalText(409, { message: "no records" }),
    mod.refusalText(409, { error: "stale" }),
    mod.refusalText(500, null),
  ],
};

// ---- loading is lazy, filtered by page, paged
{
  const h = host((m, url) => listing([entry(9), entry(8)], 9, 8));
  const model = mod.createHistoryModel({ request: h.request, getPageId: () => "p0", me: "web-x" });
  const before = h.calls.length;
  await model.setOpen(true);
  await model.load({ append: true });
  await model.setPageOnly(false);
  out.load = {
    callsBeforeOpen: before,
    urls: h.calls.map((c) => c.url),
    count: model.state.entries.length,
    nextBefore: model.state.nextBefore,
  };
  await model.setOpen(false);
  out.closedKeepsNothingSelected = model.state.selected;
}

// ---- selecting highlights the objects of that revision on the page on screen
{
  let page = "p0";
  const h = host(() => listing([entry(9), entry(8, { touched: { p0: ["q"] } })], 9));
  const model = mod.createHistoryModel({ request: h.request, getPageId: () => page, me: "web-x" });
  await model.setOpen(true);
  model.select(9);
  const first = model.highlightIds();
  model.select(8);
  const second = model.highlightIds();
  page = "p1";
  const otherPage = model.highlightIds();
  model.select(8);
  out.select = { first, second, otherPage, deselected: model.selectedEntry() };
}

// ---- restore: arm first, send on the second click, then reread; a refusal is shown
{
  let revision = 9;
  const h = host((method, url, body) => {
    if (method === "POST" && url === "/api/history/restore") {
      if (body.rev === 3) return { status: 409, body: { message: "revision 6 has no records any more" } };
      revision = 10;
      return { status: 200, body: { rev: 10, page: body.page, restored: body.rev } };
    }
    if (method === "POST" && url === "/api/revert") {
      revision = 11;
      return { status: 200, body: { rev: 11, reverted: body.rev } };
    }
    return listing([entry(revision), entry(8)], revision);
  });
  const model = mod.createHistoryModel({ request: h.request, getPageId: () => "p0", me: "web-x" });
  await model.setOpen(true);
  model.select(8);
  model.arm("restore", 8);
  const armed = [model.isArmed("restore", 8), model.isArmed("undo", 8), model.isArmed("restore", 9)];
  await model.restore(8);
  const afterRestore = { message: model.state.message, error: model.state.error, armed: model.state.armed, revision: model.state.revision };
  await model.undo(8);
  const afterUndo = { message: model.state.message, revision: model.state.revision };
  await model.restore(3);
  const refused = { message: model.state.message, error: model.state.error, busy: model.state.busy };
  const posts = h.calls.filter((c) => c.method === "POST");
  out.act = { armed, afterRestore, afterUndo, refused, posts };
}

// ---- purge: armed like the others, one POST with {confirm: true}, then the empty log
{
  let purged = false;
  const h = host((method, url, body) => {
    if (method === "POST" && url === "/api/history/purge") {
      if (!body || body.confirm !== true) return { status: 400, body: { error: "confirm" } };
      purged = true;
      return { status: 200, body: { purged: 2, revision: 9 } };
    }
    return listing(purged ? [] : [entry(9), entry(8)], 9);
  });
  const model = mod.createHistoryModel({ request: h.request, getPageId: () => "p0", me: "web-x" });
  await model.setOpen(true);
  model.select(9);
  model.arm("purge", 0);
  const armed = [model.isArmed("purge", 0), model.isArmed("undo", 9)];
  await model.purge();
  out.purge = {
    armed,
    posts: h.calls.filter((c) => c.method === "POST"),
    message: model.state.message,
    error: model.state.error,
    entries: model.state.entries.length,
    selected: model.state.selected,
    stillArmed: model.state.armed,
  };
  // An agent's token is refused by the host: the panel says so and keeps the list.
  const refusing = host((method) =>
    method === "POST"
      ? { status: 403, body: { error: "forbidden", message: "only a person at the board may purge its history" } }
      : listing([entry(9)], 9)
  );
  const other = mod.createHistoryModel({ request: refusing.request, getPageId: () => "p0", me: "web-x" });
  await other.setOpen(true);
  await other.purge();
  out.purgeRefused = { message: other.state.message, error: other.state.error, entries: other.state.entries.length };
}

// ---- poll: one small request, a reload only when the revision moved
{
  let revision = 5;
  const h = host((m, url) => listing([entry(revision)], revision));
  const model = mod.createHistoryModel({ request: h.request, getPageId: () => "p0", me: "web-x" });
  out.pollClosed = await model.poll(); // not open: no request
  const closedCalls = h.calls.length;
  await model.setOpen(true);
  const afterOpen = h.calls.length;
  const same = await model.poll();
  const afterSame = h.calls.length;
  revision = 6;
  const moved = await model.poll();
  out.poll = { closedCalls, same, moved, requestsForSame: afterSame - afterOpen, shown: model.state.entries[0].rev };
}

// ---- a slow answer for the old filter is dropped
{
  const waiting = [];
  const h = host((m, url) => new Promise((resolve) => waiting.push({ url, resolve })));
  const model = mod.createHistoryModel({ request: h.request, getPageId: () => "p0", me: "web-x" });
  const first = model.setOpen(true); // filtered by page
  const second = model.setPageOnly(false); // whole board, while the first is in flight
  waiting[1].resolve(listing([entry(2, { note: "board" })], 2));
  await second;
  waiting[0].resolve(listing([entry(1, { note: "page" })], 1));
  await first;
  out.stale = { shown: model.state.entries.map((e) => e.note), urls: waiting.map((w) => w.url) };
}

console.log(JSON.stringify(out));
