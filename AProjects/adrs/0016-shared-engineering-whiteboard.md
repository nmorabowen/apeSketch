# ADR 0016 — apeSketch grows into the shared engineering whiteboard

**Status:** Accepted (2026-12-18, owner; first drafted as 0008 on a stale branch, renumbered when rebased on master)  
**Amends:** [0002](0002-ink-bridge-scratchpad.md) (product role). Touches
[0004](0004-lan-session-host.md) (binding and auth),
[0005](0005-own-core-adopt-patterns.md) (new dependencies),
[0006](0006-viewport-client-camera.md) (viewport suggestion),
[0008](0008-ape-json-substrate.md) (schema `v1` under the same envelope),
[0012](0012-agent-surface.md) (adds the MCP door beside `AGENTS.md`),
[0013](0013-desktop-shell-file-bound-host.md) §5 (the host no longer binds
`0.0.0.0` by default).  
**Plan:** [specs/whiteboard-phases.md](../specs/whiteboard-phases.md) (Planned)

## Context

ADR 0002 scoped apeSketch as "an ink bridge, not a whiteboard product":
capture ink, persist it, export it to agents and apeCAD. Features were to
be judged by capture, session sync and bridges, "not by whiteboard
feature parity".

On 2026-12-18 the owner adopted apeSketch as the working board for a
client engineering project, replacing a claude.ai whiteboard. An agent moved
that board into an apeSketch session (about 60 text boxes, a few pictures and
some ink) through `POST /api/op`. Its report, an agent-requirements note kept
in that project's repository, lists what was missing. The use is no longer "ink → agent". It is **a person
with a tablet and an agent working on one page**: plans to scale,
free-body sketches, P-M diagrams, equations, tables, questions and
answers. Both sides place, read, move and answer things.

The code already went past ADR 0002's letter. Text boxes with rich runs
and lists (`AddText`, `SetTextContent`, `SetTextStyle`), pictures
(`AddImage`, `TransformImage`), locks on both, ink restyle and move
(`SetStrokeStyle`, `MoveStrokes`), a selection tool, a session library and
a file-bound desktop app are all in `ops/`, `types.py`, `host/` and
`desktop/`. They were added as capture aids.
The agent's work showed what the model still lacks for a shared board:

| Gap | What the code does today |
|---|---|
| Atomic batches | `SketchSession.apply_many_dicts` applies op by op. A failure halfway leaves the earlier ops applied and broadcast. HTTP has only `POST /api/op`, one op per call (~150 calls for one page). |
| Text bounds | Wrapping exists only in `board.js` (`wrapBlockRuns`, canvas `measureText`). Text is drawn in `"Segoe UI", system-ui` (`textFontCss`): a Microsoft font that cannot ship and is absent on Android, so the PC and the tablet wrap the same box differently. Python stores the box height the client sent and cannot compute it. |
| Export | `export.page_to_svg` uses a fixed `0 0 page.width page.height` viewBox (1280 × 800), draws each block as one unwrapped line in Segoe UI with a guessed advance, and stops at the box height. No PNG. `write_agent_bundle` writes SVG only. |
| Write auth | `POST /api/op`, `/api/asset` and `/api/sessions/*` check nothing. `GET /api/pair` returns the WebSocket token to any caller. CORS is `*`. The host binds `0.0.0.0` by default (`instance.DEFAULT_HOST`), and ADR 0013 §5 keeps it so for the desktop app. |
| Z-order | `Page` keeps three separate lists (`image_order`, `text_order`, `stroke_order`); the SVG always draws images, then text, then strokes. |
| Structure | No shapes, connectors, groups, frames, dashes, math, tables, SVG images or question zones. |
| History | `Document.to_dict` writes the full op log into every saved session (every `append_points`). There is no author or note per batch and no restore. |
| Agent door | `AGENTS.md` and the board-feature skill (ADR 0012) guide agents that *change* apeSketch. Agents that *use* a board have no door: no MCP server; they script HTTP and check layout with a browser screenshot of the SVG export. |

## Decision

**apeSketch becomes the shared engineering whiteboard on which a person
and an agent work together.** It stays the ink bridge it was; the bridge
is now one of its jobs, not its whole scope.

### What ADR 0002 keeps (unchanged)

1. **The Python Document is the authority.** Every mutation is a typed Op
   applied by `Document`; clients and agents emit Ops and never own the
   board (ADR 0003 holds in full).
2. **Every object has a stable id** that survives move, restyle, reorder,
   save and reload. New kinds follow the `<kind>_id` pattern.
3. **Dual egress for agents:** structured JSON *and* an image of the same
   page, from the same Document, on demand.
4. **Own core, MIT** (ADR 0005). Third-party whiteboards stay pattern
   sources. No Excalidraw/tldraw scene graph becomes the Document.
5. **Not a CAD modeller.** Geometry with engineering meaning (frames,
   sections) still goes to apeCAD through promote. Dimensions and drawing
   scale on the board are annotation, not model.
6. **Not a SaaS.** Desk and office LAN, one instance per root (ADR 0007);
   no accounts, no cloud relay.

### What changes

1. **Product role.** ADR 0002 §4 ("not a second Excalidraw") and its
   "not by whiteboard feature parity" consequence are replaced by this
   test: *a feature belongs in apeSketch when the person or the agent
   needs it to say, read or answer an engineering idea on the shared
   page.* Feature parity with a general whiteboard is still not a goal.
2. **The object model grows beyond ink.** The Document holds strokes,
   text, images, and (in phases) shapes, connectors, frames, groups,
   math, tables, questions, drawing scales and dimensions. All objects on
   a page share **one z-order** and a common envelope: id, kind, author,
   bbox, z, lock, group. The schema id moves from
   `apeSketch.document.v0` to `v1` inside the ADR 0008 envelope; v0
   files still load, and routing by `schema` (ADR 0008 §2) treats both as
   apeSketch.
3. **Batches are the unit of change.** `POST /api/ops` takes
   `{base_revision, ops, idempotency_key, author, note}` and commits all
   or none, with one broadcast. A stale `base_revision` is a conflict
   that names the current revision. Single-op `POST /api/op` remains for
   the board client.
4. **Python computes text layout.** Text wrap and bbox are computed in
   Python from the shipped fonts' metrics, the same rule `board.js` uses,
   and a shared fixture checks both agree. The snapshot reports each text
   object's measured bbox; `POST /api/measure` measures text not yet
   placed. Export (SVG, PNG, PDF) uses that layout, so the export wraps
   exactly as the board shows it.
   Board text moves off Segoe UI to a shipped font stack,
   `"Archivo Narrow", "DejaVu Sans"`, with per-glyph fallback and canvas
   `fontKerning = "none"`:
   - Archivo Narrow Regular, Italic, Bold and BoldItalic (SIL OFL 1.1, the
     office font, from the `ape-informes` package) for Latin text;
   - DejaVu Sans in the same four styles (Bitstream Vera licence, free to
     redistribute; matplotlib's copy) for the glyphs Archivo Narrow lacks,
     such as `φ` and `ᵀ`.
   Python measures with the same two fonts (fonttools advances, no
   kerning). `tests/fixtures/wrap_cases.json` (30 cases, captured in
   Chromium from `tests/fixtures/wrap_harness.html`) is the reference;
   advances match the browser to float precision, fallback glyphs
   included. This changes how existing boards look.
5. **The agent door is an MCP server, `python -m apeSketch.agent`**
   (stdio), on the pattern of `apeSection.agent` (apeSection ADR-0005):
   - one set of tool bodies over a `Backend`, testable without the SDK;
     only `agent/server.py` imports `mcp` (an `[mcp]` extra, pinned
     `<2` as apeSection does);
   - **attach mode** drives the running host of a root, found through
     its `host.json` stamp (ADR 0007), and checks the host's identity
     and pid on every call; a gone or restarted host is `DETACHED`, never
     a silent fall back to local;
   - **local mode** opens a board file headlessly when no host is up
     (any suffix `substrate` reads: `.ape`, `.ape.json`,
     `.apesketch.json`; ADR 0014), and refuses a write while a host for
     that root, or a file-bound host for that file (ADR 0013), is live;
   - tools: `session_list/open/new/save/rename`, `page_get`, `render`
     (PNG of page, region or object, returned as an image), `apply`
     (one batch), `find`, `changes_since(revision)`,
     `wait_for_change(timeout)`;
   - every mutation carries an actor (`human`, `agent:<client>`), as in
     apeSection.
   It ships with a `SKILL.md` for agents that *use* a board, and a row in
   the office skills catalog. It sits beside ADR 0012's `AGENTS.md` and
   board-feature skill, which serve agents that *change* apeSketch; the
   two do not overlap.
6. **Writes are authenticated; the host binds loopback by default.**
   Every write (HTTP and WS) requires the room token or a separate agent
   token written to `host.json` for local agents. `GET /api/pair` and
   the token are loopback-only. The host binds `127.0.0.1` and opens
   `0.0.0.0` only while pairing is on; CORS stops being `*` on writes.
   This amends ADR 0004 §3, the prototype spec's "bind `0.0.0.0`" and
   ADR 0013 §5: the desktop app's File → Pair a tablet turns pairing on
   for that window's host, instead of the host listening on the LAN from
   the start.
7. **History with authors.** Each committed batch is a revision with
   author and one-line note. Restoring a revision makes a new revision;
   history is never rewritten. The saved session stores the page state
   plus a compact revision log, not every `append_points`.
8. **The agent may suggest a view, never move one.** A viewport
   suggestion is a Document object the person clicks; camera stays
   client-only (ADR 0006 holds).
9. **Several agents at once.** More than one agent (and the person) may
   write to one board at the same time. Today nothing coordinates them:
   the HTTP threads and the WebSocket thread call `SketchSession.apply`
   with no lock, writes carry no base revision (last writer wins),
   object ids are chosen by the writer, and `author` is an unchecked
   string. The rules:
   - **One writer at a time inside the host.** `SketchSession` holds a
     lock around apply, revision bump and broadcast, for single ops and
     batches alike, on every transport. Batches stay short; no I/O under
     the lock.
   - **Optimistic concurrency, not locks between agents.** A batch names
     its `base_revision`. If later revisions touched none of the objects
     the batch reads or writes, the host rebases it and commits; if they
     did, it is `STALE` with the current revision and the ids that
     changed, and the agent re-reads and retries. Single ops from the
     person's pen are never refused for staleness.
   - **Distinct actors.** Each agent connection has a unique actor,
     `agent:<client>#<n>`, assigned by the host on attach (the agent may
     choose `<client>`, not `#<n>`). History, `changes_since` and
     per-author undo key on it, so undoing one agent never undoes another.
   - **No id collisions.** An agent's new ids are prefixed by its actor
     tag, or left empty for the host to assign and return; an `add_*`
     whose id already exists is refused, never overwritten.
   - **Claims show, they do not block.** A "working here" region names
     its actor and expires with the batch (or a short lease). Other
     agents see claims in `page_get` and should avoid them; the host does
     not enforce them, and the person can always draw over one.
   - **The person wins.** An agent's batch never erases, moves or edits
     an object another actor created unless the batch says so per object
     (`allow_foreign: [ids]`); human strokes are never rewritten by an
     agent's rebase.

### First step if accepted

**Phase 0 of the plan** ("make the agent reliable"): the MCP door, atomic
batches, measure and bounds, whole-board export, auth and binding, git
hygiene for host state. Phase 1 (shapes, connectors, styles, frames and
groups, math, SVG images, tables) and Phase 2 (questions, presence and
per-author undo, history UI, pages, scale and dimensions, viewport
suggestion) follow, each stopping for review. Detail:
[specs/whiteboard-phases.md](../specs/whiteboard-phases.md).

## Alternatives rejected

| Rejected | Why |
|---|---|
| **Keep ADR 0002 as is** (ink bridge only; agents keep scripting `POST /api/op`) | The board is already in production use as a whiteboard. Without batches, measure, export and auth the agent's writes are slow, partial on failure and open to anyone on the office Wi-Fi. The present workarounds (text + four strokes as a card, PNG tables and equations, three strokes as an arrow) are unaddressable for both sides. |
| **A separate board product next to the ink bridge** (new package `apeBoard` that imports apeSketch for ink) | Two Documents on one page means two authorities, two op logs, two hosts and two pairings for one tablet session: the "dual independent documents" ADR 0003 rejected. Text, images and locks already live in apeSketch; splitting now means moving them out. Worth revisiting only if the board needs a runtime apeSketch cannot carry (e.g. a TypeScript scene graph). |
| **Adopt an existing whiteboard** (Excalidraw, tldraw, a hosted board) with an agent adapter | ADR 0005 holds: the scene graph would become the source of truth, tldraw needs a production key, the AGPL boards cannot enter an MIT core, and a hosted board puts project drawings off the desk. Pressure ink with stable stroke ids and the apeCAD promote path would be re-built on someone else's model. |
| **Grow the HTTP API only, no MCP** | Every agent session re-learns the HTTP calls, cannot see the page (`render`) and has to poll for the person's ink. MCP is the office's door for connected tools (apeSection, apeCAD). |
| **Text layout measured in a headless browser** | Adds Chromium to a stdlib-plus-two-deps host and makes local mode depend on it. One shared wrap rule over shipped font metrics is smaller and testable in pytest. |

## Consequences

- `types.py` and the `ops/` package grow a common object envelope and new
  op families, each a registered op class plus a `Document._<kind>`
  handler (ADR 0011, `guides/adding-an-op.md`). Every new op needs
  Document tests for round-trip, apply and JSON schema. A JSON Schema for
  v1 is published with the package.
- `SketchSession` gains a write lock and a per-object "last revision
  touched" index, which both the rebase check and `changes_since` read.
  Phase 0's batch work (spec 0.2) and MCP door (0.7) carry the
  several-agents rules of "What changes" §9, with tests for two agents
  writing at once.
- `Page` moves from per-kind order lists to one z-ordered object list,
  with a v0 → v1 loader. The SVG export and `board.js` draw in that
  order.
- Existing ops are extended, not duplicated: `set_stroke_style` gains the
  dash, head and fill fields of Phase 1 item 9, and `move_strokes` gains a
  general sibling for every kind.
- The text wrap rule is specified once and implemented twice (Python and
  `board.js`), held together by a shared fixture test. Both fonts ship as
  package assets in four styles (about 2.9 MB) with their licences.
- New dependencies, each needing the ADR 0005 license check: `mcp` (MIT,
  extra), a font-metrics reader (`fonttools`, MIT), a PNG rasteriser for
  `render` and export (candidate: `resvg`-based wheel or Pillow, extra),
  and Typst for math in Phase 1 (see Amendment A1; KaTeX is not used).
- `memory/intent.md`, `memory/coupling.md`, the README tagline and
  `AGENTS.md`'s one-line summary follow this ADR.
- Launchers (Workbench, Habitat, the desktop app) that pair a tablet
  must turn pairing on explicitly, since the host no longer listens on
  the LAN by default.
- The venv's editable install points at the main checkout, and a running
  host serves `static/` from disk on every request. Phase work happens in
  worktrees; the main checkout is not switched while a host from it is
  live (AGENTS.md trap 1 covers imports; this is the same trap for the
  board client).
- The project board's workarounds are retired as each item lands; a private
  copy of that board (never in this repository; tests read it through
  `APESKETCH_REAL_BOARD`) is the acceptance fixture for Phase 0.
- Scope creep is now the main risk. The test in "What changes" §1 is the
  gate; anything that fails it needs its own ADR.

## Amendments

### A1 — math is rendered by Typst on the host (2026-12-18, owner)

Phase 1 item 11 first planned LaTeX source drawn by vendored KaTeX in the
board. KaTeX runs only in a browser, so the host could neither measure an
equation for text layout nor export one when no board had drawn it, and an
agent working alone would get no math in SVG or PDF. The owner chose
instead:

- **The stored source is Typst math** (`$ ... $` syntax), the language the
  office already writes memorias in. LaTeX is not accepted in Phase 1.
- **The host renders it** to SVG with Typst, using Typst's bundled math
  fonts only (no system fonts, so every machine renders alike), and caches
  the result as a content-hashed asset. The board draws that SVG; export
  embeds the same vector paths. One renderer for board, layout and export.
- **Python knows the size**, so inline math takes part in the wrap rule and
  auto-grow exactly like text.
- **Dependency:** the `typst` Python package (typst-py, Apache-2.0, wraps
  the Typst compiler, Apache-2.0) as part of a `[math]` extra, after the
  ADR 0005 license check. Without it the host refuses math ops with
  `UNAVAILABLE` and existing equations draw as their source text.
- Checked 2026-12-18 with the Typst 0.15.1 CLI: an equation renders to
  pure vector SVG (glyph paths, no `<text>`, no script, no external
  reference) in about 0.14 s cold with system fonts ignored; the host keeps
  one compiler warm and caches by source, so repeat renders are free.

#### A1 consequences, added 2026-12-19: the math sandbox

A review found the first renderer's source check read names the way Python
does, while in Typst math `_` is the subscript operator: `x_std.eval("...")`
reached the standard library, so a math source could run Typst code, loop
for ever holding the one compiler (every later render was refused "busy"),
allocate hundreds of MB, try the package index, and read files whose error
messages carried host paths. Renders also ran under the Document lock. The
sandbox model is now (`mathrender.py`, `mathworker.py`):

- **An allowlist, read as Typst's math lexer reads.** A name is a run of
  letters and digits (`_` and `^` are operators); one letter is text. Every
  name of two or more letters must be one of Typst's math functions,
  operators or symbols (`mathrender.ALLOWED_NAMES`, taken from Typst
  0.15.1's math scope); a field is allowed only as a symbol's variant
  (`arrow.r.long`); a named argument only from a fixed list. Names that
  reach outside math (`std`, `sys`, `eval`, `read`, `import`, `plugin`,
  the data loaders, `image`, `context`, ...) are refused by name anywhere.
  Lookalikes (fullwidth letters, combining marks, other scripts) are not
  on the list, so they are refused, never read as the name they resemble.
  `#`, a bare `$`, comments and raw text stay refused.
- **The compile runs in a child process**, one kept warm and reused. It is
  killed when it overruns its time limit (the renderer is free at once and
  a fresh child starts in about 0.1 s), runs in a Windows Job Object that
  caps its memory at 512 MiB (elsewhere it watches its own memory and
  exits), compiles on a thread with a deep stack (nested `frac(` overflowed
  a default stack and took the whole host down), has no network (every
  proxy variable points at a dead local port; typst-py has no offline
  switch), and its messages have host paths replaced by `<path>`.
- **Never under the Document lock.** `Document.apply` and `apply_batch`
  render the math an op or batch carries before taking the lock and pin the
  answers to the thread; under the lock a render is read from the pins. A
  miss there (a size or colour the op could not predict) compiles with a
  1 s limit and is not remembered, so one slow source cannot stall every
  writer.
- **Caps per op or batch:** at most 256 distinct math sources, 100000
  characters of math, 30 s of rendering; over that the op is refused with
  the reason. A source that timed out is refused for 5 minutes; a passing
  failure (renderer busy or restarting) is never remembered, and layout
  caches key on `mathrender.generation()` so they measure again after one.
- **Cost:** the first render starts the child (about 0.1 s instead of
  0.01 s); warm renders stay about 2 ms and cached ones about 1 µs.

### A2 — rollback and history survive a restart (2026-12-19, owner)

Rolling back an agent's batch (Phase 2 item 15) and restoring an old
revision (item 16) need each revision's objects as they were before and
after it. The revision log kept only the ids a revision touched. The owner
chose to keep those records **in the saved file**, so rollback and history
reach back across a host restart, rather than only for the current host run:

- **Each non-ink revision records the before and after state** of every
  object it created, edited or erased. A stroke is recorded once, when it
  ends, never per `append_points`.
- **The saved file keeps the records of the newest revisions** (a few
  hundred, bounded by count and by size), in a stable order so a saved board
  still diffs cleanly in git. Older revisions keep their author and note but
  lose their records, and cannot be rolled back or restored; the host says so
  instead of guessing.
- **Cost:** saved files grow by roughly the size of the objects those
  revisions touched. Files without records (older versions) load with an
  empty rollback history.
- Rollback and restore are new revisions; history is never rewritten
  (decision 7 holds).

The bounds, as built in spec item 2.0, are named constants in `history.py`: `RECORDS_LIMIT` = 500 revisions keep their records (a stroke drawn live counts as one), `RECORDS_SAVE_BYTES` = 1,000,000 bytes of object states counted as compact JSON (two to five times that on disk, where the file is indented) is the most a saved file holds of them, and `RECORD_LOG_LIMIT` = 2000 revisions keep their log entry.

Because those records hold every erased object as it was, two rules were added after the second review (2026-12-19): an export (`GET /api/export/json`) leaves them out unless it is asked for them (`?history=1`), and a person at the board, never an agent, can purge the history (`POST /api/history/purge`, the history panel's "Forget history"), which forgets the journal, the log and every record and rewrites the saved file at once; the board itself is untouched and nothing from before can then be rolled back or restored to. The records are also bounded in memory (`RECORDS_MEMORY_BYTES`, about 128 MB by estimate, oldest dropped first) and the saved log by the ids it lists (`RECORD_LOG_SAVE_BYTES`).
