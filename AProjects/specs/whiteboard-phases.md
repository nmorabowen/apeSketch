# Spec — shared engineering whiteboard, Phases 0–2

**Status:** Phases 0 and 1 built (2026-12-19; [ADR 0016](../adrs/0016-shared-engineering-whiteboard.md)
accepted by the owner). Next: Phase 2.  
**ADRs:** 0003, 0005, 0006, 0007, 0008, 0011, 0012, 0013, 0014, 0016 (amends 0002, 0004 §3, 0013 §5)  
**Layout:** ADR 0011. An op is a registered class in `ops/<domain>.py` plus a
`Document._<kind>` handler ([guides/adding-an-op.md](../guides/adding-an-op.md));
egress lives in `export.py`; HTTP routes in `host/server.py`, the WebSocket in
`host/ws.py`, CLI flags in `host/cli.py`. Gates: `pytest`, `ruff check src tests`
at zero, no new pyright errors (AGENTS.md).  
**Source:** the agent-requirements note of 2026-12-18 from the client project
that adopted the board (kept in that project's repository; items numbered 1–19
below follow it).

## Rules for every item

- **One phase at a time; stop for review at the end of each.**
- **Every new op** gets three Document tests: JSON round-trip
  (`op_to_dict` ∘ `op_from_dict`), apply (state after, refusal cases,
  lock respected), and validation against the v1 JSON Schema.
- New op names are snake_case verbs, as today. Every new object has a
  `<kind>_id`, `author`, `layer`, `locked`, and sits in the page's single
  z-order (item 0.2).
- `pytest` green with `C:/Users/nmora/venv/opensees_venv/Scripts/python.exe -m pytest -q`.
- New dependencies pass the ADR 0005 license check before they land.
- **Every number is bounded** (`limits.py`, one table; the bounds are the
  schema's too). A finite `1e308` is not safe: two of them add to `Infinity` in a
  layout, which is not JSON, and every board that connects afterwards gets no
  state. A coordinate or move (`x`, `y`, `dx`, `dy`, an ink point's x and y) is at
  most `COORD_MAX` = 1e7 in size; a size or line width (`width`, `height`,
  `label_width`, `stroke_width`, a column's `width`, a stroke style's `width`) at
  most `SIZE_MAX` = 1e6; a font size (`font_size`, `label_size`) at most
  `FONT_SIZE_MAX` = 1000 (inline math 400); any other number (a point's time, an
  opacity) at most `WIRE_NUMBER_MAX` = 1e15. A number past its bound, `NaN`,
  `Infinity` or a JSON integer too big for a float is refused with a 400 (a
  `DocumentError`, never `OverflowError`), by `op_from_dict` for every op and again
  by the op class. A saved file written before the bounds is clamped on load
  (`limits.repair_numbers`; `NaN` becomes 0, or 1 for a size), so an old board opens.
  Snapshots and broadcasts are written with `limits.safe_dumps` (`allow_nan=False`;
  a non-finite number that got past all that is sent as 0 and logged). An
  unexpected exception on HTTP is a `500 {"code": "INTERNAL"}` and on the
  WebSocket an `error` message with `status: 500`; both are logged on the host,
  neither carries a traceback or a path, and the connection stays up.

---

## Phase 0 — make the agent reliable (blocking)

### 0.1 Object envelope and schema v1 (prerequisite for 1–6)

Not in the requirements list; every later item needs it.

| Piece | Files |
|---|---|
| Common envelope: `id`, `kind`, `author`, `layer`, `locked`, `z`, `group_id` (null) | `types.py` |
| `Page.z_order`, one z-ordered id list (per-kind maps `strokes` / `images` / `texts` stay, keyed by id), replacing `stroke_order` / `image_order` / `text_order`; v0 loader maps the three lists to one (images, text, strokes, as drawn today) | `types.py`, `document.py` |
| `SCHEMA_ID = "apeSketch.document.v1"`; `from_dict` accepts v0; `substrate.product_from_schema` routes v1 to apeSketch | `ops/__init__.py`, `document.py`, `substrate.py` |
| JSON Schema file for the Document and every op | new `src/apeSketch/schema/document.v1.json`, `schema/ops.v1.json` |
| `bbox(obj)` for every kind | new `src/apeSketch/geometry.py` |

Tests: `tests/test_schema.py` (every op example validates; v0 fixture
loads into v1 with the same draw order), `tests/test_geometry.py`.

### 0.2 Batch ops — item 2

| Piece | Files |
|---|---|
| `Document.apply_batch(ops, *, base_revision, author, note) -> Revision`: applies on a copy (or with an undo journal) and commits all or none; revision +1 per batch | `document.py` |
| `SketchSession.apply_batch(...)`: one broadcast `{"type":"batch","rev","author","note","ops"}`; idempotency cache (key → result, bounded LRU) | `session.py` |
| `POST /api/ops` `{base_revision, ops, idempotency_key, author?, note?}`; `409 {"error":"stale","revision":N}`; `400` names the failing op index | `host/server.py` |
| WS `{"type":"ops"}` uses the same atomic path (fixes the partial apply in `apply_many_dicts`) | `host/ws.py`, `session.py` |
| `board.js` handles `batch` messages | `host/static/board.js` |
| Write lock in `SketchSession` around apply + revision bump + broadcast, for `apply`, `apply_dict` and `apply_batch` on every transport (ADR 0016 §9) | `session.py` |
| Per-object "last revision touched" index; rebase a stale batch when no object it reads or writes changed since `base_revision`, else `409 {"error":"stale","revision":N,"changed":[ids]}`; pen ops (`begin_stroke`, `append_points`, `end_stroke`) are never refused as stale | `document.py`, `session.py` |
| `add_*` with an existing id is refused (never overwritten); empty id → host assigns `<actor-tag>-<n>` and returns it in the result | `document.py`, `ops/_base.py` |
| Agent batches that erase, move or edit another actor's object must list it in `allow_foreign: [ids]`, else refused naming the ids | `document.py`, `session.py` |

Tests: `tests/test_batch.py`: all-or-none on a bad op at index k; stale
revision; same idempotency key twice returns the first result and applies
once; one broadcast per batch; WS and HTTP paths agree.

Tests: `tests/test_concurrency.py` (two agents at once):
- two threads each send 200 single-op and batch writes concurrently over
  HTTP while a WS client sends strokes: final revision equals the number
  of committed batches + ops, no lost op, broadcasts arrive in revision
  order;
- agents A and B both based on revision N, disjoint objects: both commit
  (B rebased);
- same object: first commits, second is `STALE` with that id in
  `changed`; retry after re-read commits;
- a pen stroke landing between an agent's read and its batch does not
  make the batch stale unless the batch touches that stroke;
- two agents adding the same id: second refused; empty ids get distinct
  host-assigned ids;
- agent B erasing agent A's text without `allow_foreign` is refused; with
  it, commits.

### 0.3 Measure and bounds — item 3

| Piece | Files |
|---|---|
| Wrap rule written down once (break opportunities, runs, list markers, indent 18 px, line height 1.25 × size) | this spec, [appendix A](#appendix-a--text-wrap-rule) |
| Python layout over shipped font metrics (`fonttools`, MIT) | new `src/apeSketch/textlayout.py` |
| Ship `ArchivoNarrow-Regular/Italic/BoldItalic.ttf` beside the Bold that ships today; `board.js` loads them with `@font-face` so tablet and PC wrap alike | `host/static/fonts/`, `board.html` |
| Snapshot carries `layout: {bbox, lines, overflow}` per text object | `document.py`, `session.py` |
| `POST /api/measure` `{blocks|content, width, font_size, …}` → `{width, height, lines}` | `host/server.py` |

Tests: `tests/test_textlayout.py` with a fixture of ~30 cases
(`tests/fixtures/wrap_cases.json`) whose expected line breaks were taken
from the board's wrap rule in Chromium (`tests/fixtures/wrap_harness.html`, committed with the fixture); the same fixture is run by a small JS check
(`scripts/check_wrap.mjs`) so the two implementations cannot drift.

### 0.4 Export the whole board — item 4

Built. One module: `export.py` (no `render.py`; the PDF and PNG backends are
two small functions over the same shapes and text, not a second concern).

| Piece | Where |
|---|---|
| `page_to_svg(page, *, assets, fit="page"\|"content"\|(x,y,w,h), scale, margin, embed_fonts)`. `content` is `geometry.union_bbox` with `textlayout.measured_text_box` plus a 24 px margin (falls back to the page when empty); `scale` sets `width`/`height` only | `export.py` |
| Text drawn line by line from `textlayout.draw_lines` (the board's `drawTextObject`): the same wrapped lines, one element per word at its layout x (one per font stretch when a glyph falls back to DejaVu), list markers at 0.9 x, indents, clipped to the stored box, baseline at `BASELINE_RATIO` x size below the line top (what `textBaseline = "top"` gives in Chromium) | `export.py`, `textlayout.py` |
| `page_to_png`: resvg (`resvg-py`, MIT; resvg is MIT/Apache-2.0) over the SVG, shipped font files loaded, system fonts skipped, `round(w*scale) x round(h*scale)` px, refused above 50 Mpx | `export.py`, `[render]` extra |
| `page_to_pdf`: **vector**. `reportlab` (BSD) draws paths, images and text in the shipped TTFs (subset-embedded), one page of `0.75 pt` per px x `scale`; deterministic bytes. Not raster. Ligatures (`ff`, `ffi`) show as separate letters there | `export.py`, `[render]` extra |
| `GET /api/export/{svg,png,pdf}?fit=content\|page&region=x,y,w,h&scale=&page=&margin=` (`svg` also `embed_fonts=1`). No query = the old SVG (page rectangle, scale 1). `attachment; filename="apesketch-<revision>.<ext>"`. 400 for a bad query, 501 naming the `render` extra when it is missing | `host/server.py` |
| `write_agent_bundle`: `board.svg` (content fit, fonts embedded) and `board.png` (content fit, at most 4096 px a side; only with the extra), `manifest.view` gives the page rectangle the picture shows, text counted too; `page_bounds` now uses `geometry` boxes | `export.py` |

Tests: `tests/test_render.py` (content fit covers an object at x = 3000; every
case of `wrap_cases.json` has the layout's lines in the SVG; PNG size and ink;
region equals a crop; PDF header, page count and media box; HTTP; bundle; the
private real board copy, env-gated).

Board quirk kept on purpose: a wrapped line of a list item starts at the block
indent, not past the marker (`drawTextObject` moves only the first line), so
the export matches the board. The wrap width does allow for the marker.

### 0.5 Authentication and binding — item 5

| Piece | Files |
|---|---|
| Room token required on every write (every POST but `/api/measure`, which stores nothing): `Authorization: Bearer <token>` or `X-ApeSketch-Token`; 401 without. The WebSocket takes the same credentials in its query (`?room=&token=`, `?token=<agent token>`, `?actor=&token=<actor token>`) and refuses at the door with close code 4401 | `host/auth.py` (new: credentials, actors, peer checks), `host/server.py`, `host/ws.py` |
| `agent_token` generated at start and written to `host.json` only (mode 0600; on Windows `icacls` cuts the ACL to the current user); never printed, never in `GET /api/host` | `host/instance.py`, `host/cli.py` |
| `GET /api/pair`, `/api/pair/qr.svg`, `POST /api/pair/start`, `/api/pair/stop` answer loopback peers only (403 otherwise); a loopback peer whose `Host` is not a loopback name (DNS rebinding) counts as LAN | `host/server.py`, `host/auth.py` |
| Default bind `127.0.0.1`; `--pair` (or `APESKETCH_PAIR=1`) binds `0.0.0.0` with pairing on. `POST /api/pair/start` from loopback (with a token) adds an HTTP and a WebSocket listener on this machine's LAN address, same ports when free, and returns the pair info; `/api/pair/stop` closes them and drops LAN clients (bound to `0.0.0.0`, start/stop open and close a gate instead). The board's Pair tablet button and the desktop app's File → Pair a Tablet call it (ADR 0013 §5 as amended) | `host/cli.py`, `host/server.py`, `host/ws.py` (`WsControl`), `host/instance.py` (`DEFAULT_HOST`), `desktop/` |
| Reads stay open to loopback peers; a LAN peer reads only while pairing is on and only with a token (header, or `?token=` on a GET for `<img>`) | `host/server.py` |
| CORS: none on the API (same origin); static files keep `Access-Control-Allow-Origin: *` with GET only, for `textwrap.js` and the fonts | `host/server.py` |
| `board.js` sends the token on every write. On this machine it reads it from `/api/pair`; a paired tablet reads room, token and WS port from the QR URL's fragment (`#room=&token=&ws=`), strips it and keeps it per origin | `host/static/board.js`, `pair.html` |
| Actors (ADR 0016 §9, "Distinct actors"; moved here from 0.7): `POST /api/agents/attach` (agent token) `{client}` → `{actor: "agent:<client>#<n>", tag, token}`; agent writes send `X-ApeSketch-Actor` and the actor's token; the host stamps the actor as author (an agent's single op becomes a batch of one, so `allow_foreign` applies), refuses an actor it did not assign (403) and an `agent:` author claimed without its actor (403) | `host/auth.py`, `host/server.py`, `host/ws.py` |
| Wire shapes | `schema/auth.v1.json` |

Tests: `tests/test_auth.py`: every write without a token is 401; room
token and agent token write; `/api/pair` from a simulated LAN peer and from
a rebound `Host` is 403; the CLI binds loopback by default and `0.0.0.0`
with `--pair` / `APESKETCH_PAIR`; `pair/start` then a request to the LAN
address works with a token (skipped without a LAN address) and `pair/stop`
closes it; the stamp is owner-only; attach, forged and borrowed actors,
author stamping, an `agent:` author without its actor refused, on HTTP and
the WebSocket.

### 0.6 Git hygiene — item 6

| Piece | Files |
|---|---|
| Stamp `.gitignore` in the instance root ignoring `host.json`, `perf/` | `host/instance.py` |
| Sessions saved with `sort_keys=True, indent=2`, trailing newline | `document.py`, `host/session_store.py`, `host/server.py` (`--file` atomic save, ADR 0013) |
| Saved session = page state + `history`: the newest 2000 revision records (rev, kind, author, note, op count, touched ids; `APESKETCH_HISTORY_LIMIT` or `Document.history_save_limit`), not the full `append_points` log. Load restores the journal and the last-touched index, so `changes_since` is complete across a restart for revisions still saved and staleness is exact for a base at or after the oldest saved record's predecessor (older stays stale). v0 and old v1-with-`ops` files load; the next save drops `ops`. Pages are copied under the lock and serialised outside it (`Document.snapshot`) for saves, snapshots and exports | `document.py`, `history.py`, `session.py`, `export.py`, `host/server.py`, `schema/document.v1.json` |
| Assets keyed by SHA-256 (`a-<hash16>`), dedup on put; old random ids still resolve | `assets.py` |
| `python -m apeSketch gc-assets [--dry-run]`: removes assets no session references | `host/cli.py` (subcommand) |

Tests: `tests/test_session_store.py` (byte-identical save twice),
`tests/test_assets.py` (dedup, legacy id), `tests/test_gc.py`.

### 0.7 MCP door — item 1

Built. Changes from the plan are marked *(changed)*; ADR 0016 §5's "pinned `<2`"
is superseded by the `[mcp]` row below.

| Piece | Files |
|---|---|
| Tool bodies as plain dicts over a `Backend` | new `src/apeSketch/agent/bodies.py` |
| `LocalBackend`: opens a board file (`.ape`, `.ape.json`, `.apesketch.json` through `substrate`, schema routed to apeSketch) or, with `--root` and no live host, the root's session library; saves after every apply, atomically and canonically; refuses writes (`REFUSED`) while `live_host(root)` answers, a file-bound host holds that file (stamps of `--root`, `<file dir>/.apeSketch` and the desktop shell's `<userData>/instances/*`, `APESKETCH_USER_DATA` first), or the file changed on disk since it was read. Reads stay allowed | `agent/local.py` |
| `AttachBackend`: finds the host via `host.json`, checks `GET /api/host` root + pid every call, `DETACHED` otherwise (never a fall back to local); sends `agent_token` once to attach. Re-attaching is the caller's choice: the `reattach` tool (a new actor) *(changed: added)* | `agent/attach.py` |
| MCP server (the only `mcp` import), stdio; `python -m apeSketch.agent [--root DIR \| --file BOARD] [--client NAME]`: attach when a live host answers for the root (or holds the file), else local | `agent/server.py`, `agent/__main__.py`; `[mcp]` extra `mcp>=2.0,<3` *(changed: was `>=1.30,<2`. The 2.x low-level server takes its handlers in the constructor and has snake_case types, so one module cannot serve both lines; the shared venv runs 2.0.0. apeSection's `<2` is for its Starlette `TestClient`, which apeSketch does not use)* |
| Tools: `session_list`, `session_open`, `session_new`, `session_save`, `session_rename`, `page_get`, `render` (PNG as an image block, `fit` content/page/region/object, `scale`, and `pixel_to_page`), `apply` (idempotency key generated when absent), `find`, `changes_since`, `wait_for_change` (timeout ≤ 60 s); *(changed: added)* `measure` (an agent cannot place text without overlap in one batch unless it measures first) and `reattach`. In attach mode `session_open` / `session_new` need `switch_board: true`: they replace the person's board | `agent/bodies.py` |
| Host support: `GET /api/changes?since=N` and `GET /api/wait?rev=N&timeout=s` (long-poll on a condition of the session, never the write lock; ≤ 60 s); exports name the view they show (`X-ApeSketch-View: x,y,w,h`, `X-ApeSketch-Revision`) | `host/server.py`, `session.py` |
| Error codes as apeSection, in its envelope (`{ok, ...result, revision}` / `{ok: false, error: {code, message, ...}}`): `INVALID_ARGUMENT`, `REFUSED`, `STALE` (with `changed`, `pages`), `DETACHED`, `UNAVAILABLE`, and `INTERNAL` for a bug in the adapter | `agent/bodies.py` |
| `SKILL.md` for agents that *use* a board; row in `APE/skills/catalog.md`; one row in `AGENTS.md` pointing to it (ADR 0012's skill stays for agents that *change* apeSketch) | `src/apeSketch/agent/SKILL.md`, `AGENTS.md` |
| Actor per connection: host side landed in 0.5 (`POST /api/agents/attach` → `{actor, tag, token}`, `X-ApeSketch-Actor` plus the actor's token on every write); `AttachBackend` attaches once per connection and sends them | `agent/attach.py` |
| Claims: `claim(page, region, ttl ≤ 600, note)` / `release(claim_id)` tools over `POST /api/claims`, `/api/claims/release` (an attached actor's own; `GET /api/claims` lists); in `page_get`, the snapshot and a `{"type": "claims"}` broadcast with actor and `expires_in`; `board.js` draws a dashed, labelled box; display only, never enforced, not saved; released when that actor's next batch on that page commits, by `release`, or when the lease ends | `claims.py`, `agent/bodies.py`, `session.py`, `host/server.py`, `board.js` |
| `SKILL.md` tells agents: read, then apply with `base_revision`; on `STALE` re-read only the `changed` ids and retry (max 3, then report); avoid others' claims | `agent/SKILL.md` |

Tests: `tests/agent/test_bodies.py` (no SDK), `test_local.py` (write
refused while a host stamp is live), `test_attach.py` (restarted host →
`DETACHED`), `test_server.py` (skips without `mcp`; in memory and over real
stdio), `test_acceptance.py` (Phase 0's first acceptance case: 40 objects in
one `apply`, measured, no overlap, rendered and checked).

Tests: `tests/agent/test_two_agents.py`: two `AttachBackend`s against one
host get distinct actors; `changes_since` names each actor; a claim by A
appears in B's `page_get` and expires; a forged actor header is refused;
per-author undo of A (Phase 2, item 15) leaves B's objects intact
(marked xfail until item 15).

### Phase 0 acceptance

Checked 2026-12-18 on `feature/whiteboard` (cf2136f + the review fixes),
over the real MCP stdio server against a loopback host on a private copy
of the project board (`APESKETCH_REAL_BOARD`):

- [x] An agent makes, in one `apply`, a page of 40 objects with measured
      text and no overlap, renders it, and checks the render. (40 objects in
      one revision, 4 ms; 0 overlapping boxes, no overflow; the PNG shows
      every text wrapped as measured.)
- [x] `wait_for_change` returns the person's stroke within 5 s of
      `end_stroke`. (4 ms.)
- [x] Two agents fill two halves of one page at the same time while the
      person draws; no write is lost, every conflict is `STALE` and
      retried, and history names three actors. (Four agents and a person:
      8/8 batches, 12/12 contested edits, 26 person strokes, 6 STALE all
      retried, 0 lost; history names all five.)
- [x] Host on `127.0.0.1` with the tablet paired. (Pair start opens a LAN
      listener that needs the token; `/api/pair` refuses LAN peers; stop
      closes it. Checked from this machine's LAN address, not yet from a
      real tablet.)
- [x] `pytest` green; `SKILL.md` written.
- [x] The project board (a copy, not the live one) loads under v1 and
      exports with wrapped text. (PNG and vector PDF; Greek and math glyphs
      from the fallback font.)

ADR 0010 bench with two claims on screen (browser pane, medium tier):
live stroke p95 0.2 ms (gate 4), input to glass p95 4.1 ms (gate 25).

---

## Phase 1 — say things clearly

| # | Item | New ops | Files | Tests |
|---|---|---|---|---|
| 1.0 | **One module per kind** (pure refactor, before items 7–13): a Python kind registry (`kinds/<kind>.py`, `KindSpec`) and a board one (`static/kinds/<kind>.js`, `kinds/index.js`); `history.js` builds each kind's undo through it. A lane adds its kind's files plus one registration line per side: `guides/adding-an-object-kind.md` | none | `kinds/`, `types.py`, `geometry.py`, `export.py`, `document.py` (an op may carry `apply(page)`), `textlayout.py`, `agent/bodies.py`, `static/kinds/`, `board.js`, `history.js` | `tests/test_kinds.py`: every kind round-trips; a kind registered later is stored, saved, drawn, summarised; unknown kinds refused |
| 7 | **Shapes** (built: `kinds/shape.py`, `ops/shape.py`, `static/kinds/shape.js`, `static/shapedock.js`) rect, round-rect, ellipse, diamond, pill; fill, stroke, width, dash, opacity; wrapped text body, align, valign, auto-grow (grow-only: every write raises the stored height to fit, never lowers it) | `add_shape`, `set_shape_style`, `set_shape_text`, `transform_shape`, `erase_shape` | `types.py` (`ShapeObject`), `ops/<domain>.py`, `document.py`, `textlayout.py`, `export.py`, `board.js` | `tests/test_shapes.py`: auto-grow height equals measured text height |
| 8 | **Connectors** (built: `kinds/connector.py`, `ops/connector.py`, `routing.py`, `static/kinds/connector.js`, `static/kinds/routing.js`, `static/connectortool.js`, `static/connectordock.js`) bound to object + side/anchor or free end; straight/elbow; heads; dash; label. The route is derived, never stored. Bindable: any object with a box (shape, text, image, frame, stroke, equation), not a connector or itself; binding needs no `allow_foreign`. Labels take inline math like text boxes (`tests/fixtures/connector_label_cases.json` holds the board's label layout to Python's). Erasing a bound object frees the end where it was drawn, also on a locked or foreign connector (the erase journals the connector, so it is STALE against a concurrent edit of it); board undo binds it again | `add_connector`, `set_connector_ends`, `set_connector_style`, `erase_connector`; `move` shifts free ends | `kinds/connector.py`, `ops/connector.py`, `routing.py`, `structure.py` (pin/release bindings), `ops/_base.py` (`Footprint.erases`, `OpIds.dependents`), `history.py`, `document.py`, `static/kinds/structure.js` (`bindingOps` in undo), `board.js` | `tests/test_connectors.py`: moving a bound shape moves the endpoint (layout + export); erasing a target frees the end and board undo rebinds (`tests/js/connector_board.mjs`); auto side; Python and board routing agree on `tests/fixtures/connector_cases.json`; concurrency |
| 9 | **Stroke styles** dash, arrowheads on polylines, closed + fill | extends `StrokeStyle` (`dash`, `head_start`, `head_end`, `closed`, `fill`); extends the existing `set_stroke_style` (master already has it for color and width) | `types.py`, `ops/<domain>.py`, `export.py`, `board.js` | `tests/test_ops.py` samples, `tests/test_stroke_style.py`; old strokes default to solid |
| 10 | **Frames, groups, z-order, lock** (done: frame children explicit on the frame; groups do not nest; lock checked for every kind in `Document._dispatch` via `Footprint.edits`; moving a frame or group puts its members in the footprint) | `add_frame`, `set_frame` (title, collapsed, geometry, `add`/`remove` children), `erase_frame`, `group`, `ungroup`, `reorder` (`front|back|forward|backward|to:z`, or `above`), `set_lock` (any kind; replaces `set_image_lock`/`set_text_lock`, which stay as aliases), and on any kind `move`, `erase` | `kinds/frame.py`, `structure.py`, `ops/frame.py`, `ops/structure.py`, `document.py`, `static/kinds/frame.js`, `static/kinds/structure.js`, `history.js`, `board.js` | `tests/test_structure.py`: moving a frame moves children; erase group erases members; locked object refuses transform; `tests/test_concurrency.py` (frame move vs member edit is STALE); `tests/test_structure_board.py` (node: undo restores z place, group and frame) |
| 11 | **Math** inline in runs, display equations; Typst math source stored; rendered by the host with Typst (bundled fonts only) to a cached SVG asset that the board draws and export embeds; vector in SVG/PDF (ADR 0016 A1) | `TextRun.math` field; `add_equation`, `set_equation_source` | `types.py`, `ops/<domain>.py`, new `mathrender.py` (allowlist source check, source-hash cache, size for layout, never renders under the Document lock) and `mathworker.py` (the compile in a killable, memory-capped child; ADR 0016 A1 consequences of 2026-12-19), `textlayout.py` (inline math width), `assets.py`, `export.py`, `board.js`; `[math]` extra `typst` | `tests/test_math.py`: source round-trip; bad Typst is a refusal with the compiler message; same source gives the same asset; inline math wraps as one unbreakable part; without the extra, math ops are `UNAVAILABLE`; `tests/test_math_sandbox.py`: every known way out of math is refused by the source check, a runaway compile is killed and frees the renderer, memory is capped, no package download, no host path in messages, no compile under the Document lock, math per op capped |
| 12 | **SVG images** sanitised (no script, no external refs, no event attributes) | `replace_image_source` (keeps id, x, y, size) | `assets.py` (`image/svg+xml`, sanitiser), `ops/image.py`, `document.py` | `tests/test_images.py`: script and `xlink:href="http…"` stripped; replace keeps id/geometry |
| 13 | **Tables** (built: `kinds/table.py`, `ops/table.py`, `tablelayout.py`, `static/kinds/table.js`, `static/tabletool.js`) cells with rich runs and math; column widths; cell fill; column align; header rows (bold, filled); table style (border, padding, font size, colours); person edits cells (table tool, click a cell, Tab / Shift+Tab / Enter, dock and right-click menu, column borders drag). Rows and columns have stable ids and a cell is `(row_id, col_id)`, never an index. Several writers work inside one table: footprints name parts (`T/row/col`, `T/row`, `T/col`, `T/col/@`, `T/@`; `Footprint.within` / `assigns`, `reads`), which nest for staleness, while the lock and `allow_foreign` stay on the whole table (`guides/adding-an-object-kind.md`, "Parts of an object"). Row height is the tallest cell's laid-out text plus padding, never stored (`tests/fixtures/table_cases.json` holds the board's layout to Python's), and cached until the table changes (`tablelayout.cached_layout`); at most 10 000 cells a table (`MAX_CELLS`, rows x columns); connectors bind to a table's box, and only an op that erases a bound object pins (routes) a connector | `add_table`, `set_cell`, `insert_row`, `delete_row`, `insert_column`, `delete_column`, `set_column`, `set_table_style`; generic `move` / `erase` / `set_lock` / `group` / `reorder` and frames | `kinds/table.py` (`TableObject`), `ops/table.py`, `tablelayout.py`, `ops/_base.py` (part ids), `history.py` (nested staleness), `document.py` (foreign check on `within`), schemas, `static/kinds/table.js`, `static/tabletool.js`, `board.js`, `board.html`, `agent/bodies.py` (`page_get` of a part id) | `tests/test_tables.py`: row height from tallest cell; delete column shifts cells; cell addressing survives a concurrent insert; the whole conflict matrix (cells, rows, columns, style, whole-table ops, over HTTP too); inline math in a cell; export contains cell text; layout equals board via fixture; board ops, undo and redo replay on the host (`tests/js/table_board.mjs`); connectors bound to a table. `tests/agent/test_table_agents.py`: two agents fill one table from one read |

Phase 1 acceptance: the project board's card, arrow, table and equation
workarounds rebuilt with native objects in one batch, exported to SVG and
PDF with vector math and text that wraps as on the board.

### Phase 1 acceptance

Checked 2026-12-19 on `feature/whiteboard-phase1` (b188444 + this note), on
a loopback host with a fresh root, by an attached agent over HTTP:

- [x] The card, the arrow, the table and the equation rebuilt natively in
      one batch: a rounded card with inline math in its body, a 4 x 3 table
      with a header row, right-aligned columns and math cells, an elbow
      connector from card to table with a label, a display equation, and a
      second connector with a math label. (5 ops, one revision, 0.19 s.)
- [x] Exported to SVG and PDF with vector math: the SVG carries every math
      render as an embedded vector SVG (5 math runs, no raster); the PDF has
      no image objects (glyphs as paths).
- [x] Text wraps as on the board: the open board and the PNG export break
      every line of the card, the table cells and the labels at the same
      words. Board console clean under its CSP.
- [x] Ink stays smooth next to the new kinds: a 600-point pen stroke drawn
      beside them had no frame over 50 ms (in-app browser, pane hidden, so
      frames were capped near 30 fps; the Playwright benches,
      `scripts/bench_*.mjs`, were not run).
- [x] The private copy of the project board loads, saves and exports
      unchanged (`APESKETCH_REAL_BOARD`: 2062 passed, 1 xfailed).

Found while checking: `$...$` in an agent's plain `content` stays literal
text (only the board's editor turns it into math); `agent/SKILL.md` said
otherwise and now says to use `blocks`.

---

## Phase 2 — work together on it

| # | Item | New ops / API | Files | Tests |
|---|---|---|---|---|
| 2.0 | **Revision records and rollback** (ADR 0016 A2) each non-ink revision records its objects before and after; a stroke once, at `end_stroke`; the newest records are saved with the board, bounded by count and size | `revert_batch(rev)` as a new batch of inverse ops, refused (naming the object) when a later revision changed it; refusal when the revision's records are gone; `POST /api/revert`, agent tool `revert` | `history.py`, `revert.py`, `document.py`, `session.py`, `host/server.py`, `agent/`, `schema/` | `tests/test_revision_records.py`: records round-trip through save and load; limits drop the oldest records, never the log entry; `tests/test_revert.py` core cases; the per-author undo test in `tests/agent/test_two_agents.py` passes. **After review 2 (2026-12-19):** a rollback never brings back a reference that no longer holds (a frame's child erased or in another frame, an end bound to an erased object, a group id that is an object): it is refused as a conflict naming the id referred to (`revert.reference_conflicts`); an erased frame journals the children it lets go; a revision that changed nothing touches nothing; a page moved, renamed or deleted again since is a conflict (`History.pages_after`); `history` says `revertible` only when the rollback would go through; a restore is computed per object, not replayed (`historylog.restore_plan`), compares the draw order and asks an agent for `allow_foreign` to restack; records are bounded in memory (`RECORDS_MEMORY_BYTES`) and the saved log by its ids (`RECORD_LOG_SAVE_BYTES`); an agent's batch may not leave a stroke open; a person can purge the history and an export leaves the records out (A2, last paragraph). Tests: `tests/test_rollback_references.py`, `tests/test_history_bounds.py`, `tests/test_history_purge.py` |
| 14 | **Questions** prompt + answer zone; ink or text in zone gets `answer_of`; optional `recognised_text` | `add_question`, `set_answer_of` (host sets it on `end_stroke`/`add_text` inside a zone), `set_recognised_text` | `types.py`, `ops/<domain>.py`, `document.py`, `session.py`, `board.js` | `tests/test_questions.py`: stroke ending in zone links; `changes_since` reports "question q3 answered" **Review fixes (2026-12-19):** an agent answers only a question it asked or one `allow_foreign` names (the event lists `agent_answers`); an agent's `answer_of` must name an open question on its page, a person's is kept while the question is on the page and dropped otherwise (undo, the eraser's pieces); an empty text box is no answer until it holds text; an agent cannot ask under an erased question's id while answers still name it (rolling the erase back keeps them); `tests/test_pages_review.py`, `tests/test_pages_review_board.py`. |
| 15 | **Presence and per-author undo** "working here" region during a batch; agent cursor; undo the agent's last batch from the UI | WS `presence` messages (not Document state; `PresenceStore`, `POST`/`GET /api/presence`, agent tool `presence`): a cursor is a point and a label, lasts 5 s (up to 30) unless sent again, at most 10 broadcasts a second per agent, drawn on the overlay only, never in an export, history or the saved file. The "working here" region is the claim of Phase 0, unchanged. `revert_batch(rev)` as a new batch of inverse ops (built in 2.0: `POST /api/revert`). The boards no longer get a `snapshot` for a rollback: a rollback that only removes goes out as a `batch` of erases, any other as one `rollback` message `{rev, author, note, reverts, pages: [{page_id, set?, remove?, z_order?, z?, background?}]}`, built from the host's result (`revert.rollback_patch`) and applied in place by `static/rollback.js`, so a stroke or text edit in progress and the device's undo history stay (a rollback is a remote change). Board: an Agents panel (`static/agentpanel.js`) lists the newest agent batches with "Undo" and says a refusal in words, selecting the object that stands in the way | `presence.py`, `session.py`, `revert.py`, `document.py`, `host/server.py`, `host/ws.py`, `agent/`, `static/presence.js`, `rollback.js`, `agentpanel.js`, `board.js` | `tests/test_presence.py`, `tests/test_rollback_broadcast.py` (every scenario of `revkit` reaches the boards as one `batch` or `rollback`, never a snapshot; a refusal broadcasts nothing), `tests/test_rollback_board.py` and `tests/test_agents_board.py` (the board's code under node, fed what a real host sent); `tests/test_revert.py`: reverting an agent batch leaves later human strokes intact; conflict when a later batch edited the same object is a refusal naming it |
| 16 | **History** revisions with author + note; restore as a new revision | `GET /api/history`, `POST /api/history/restore {rev}` | `document.py`, `host/session_store.py`, `host/server.py`, `board.js` | `tests/test_history.py`: restore adds a revision; earlier revisions unchanged **Built (2026-12-19):** `historylog.py`; `GET /api/history?page=&limit=&before=` (newest first; read like `/api/changes`), `POST /api/history/restore {rev, page?, author?, note?, allow_foreign?}`, agent tools `history` and `restore`; **scope is one page** (the records do not cover adding or removing pages, so a whole-board restore could not keep its promise); a restore undoes every recorded revision after `rev` that changed the page, newest first, as one new revision (note `restore to r<rev>`); refused naming the revision whose records are gone; an agent needs `allow_foreign` for each object whose state changes that it did not create; board: `historypanel.js` (+ `.css`), toolbar button, highlight overlay; tests `tests/test_history.py`, `tests/agent/test_history_tools.py`, `tests/js/history_panel.mjs`. Revision notes cannot be renamed later (history is not rewritten); a restore or revert takes a `note`. A revision's time is kept in memory only (`null` after a restart). |
| 17 | **Pages** named pages in UI; deep links `/#page=p2&obj=t-q1&region=…` | `add_page`, `rename_page`, `move_page`, `delete_page`; no `set_active_page`. **Built:** which page a device shows is that device's own (ADR 0006): no op sets it, the board remembers it per board and device, and `active_page_id` is only the default page for a device or agent that names none (deleting it makes the page in its place the default). Order is `move_page`, not a `reorder_pages` list (one page per op, so two people moving different pages never conflict). `delete_page` is refused while the page holds anything unless `force` (its objects go with it, foreign ones need `allow_foreign`, a locked one refuses; the last page cannot go); every page op changes its page as a whole (a batch on it read before is `STALE`). Rollback: a revision's records keep each page it added, renamed, moved or deleted (`page_records`: name, size, background, place), so `revert_batch` brings a deleted page back where it was with its objects; a page rollback reaches the boards as the item-15 `rollback` message with `structure` (every page's header in the new order; the board applies it first, drops patches for pages it no longer has, and a device on a page taken away moves to the page in its place); `restore` (item 16) changes what is on one page, never the pages themselves. Claims and presence cursors on a deleted page end. The saved file keeps `page_order` when there is more than one page and a page `name` when set, so a one-page board saves as before. Agents: tool `pages` (and `pages` in `page_get`) with a deep link per page; export `GET /api/export/pdf?pages=all` (one PDF page per board page) | `ops/page.py`, `document.py`, `history.py`, `revert.py`, `agent/`, `export.py`, `static/pages.js`, `board.js`, `history.js` | `tests/test_pages.py`, `tests/agent/test_pages_agent.py`, `tests/test_pages_board.py` (node); ops on an unknown page are refused (`_ensure_page` no longer creates it; an old op log that drew on pages it never added still loads) **Review fixes (2026-12-19):** a new page id is 1 to 64 letters, digits, `_` or `-` starting with a letter or digit, and no new page, object, group or table part takes an `Object.prototype` name (`ops/_base.py` `JS_RESERVED_IDS`); files saved before keep loading with their ids, and the board keys every map of wire ids without a prototype (`kinds/index.js` `safeMap`, `pages.js` `hardenPages`); page names lose control and bidi characters; the default page settles after each op on host and board alike and a rollback of its delete makes it the default again (the `structure` header carries `default`); every claim and cursor on a deleted page ends; a rollback re-applies this device's ops still on their way and keeps a page it just added (`rollback.js` `inFlight`); a stroke or text edit on a page another device deletes is dropped, not sent. **Page bar (2026-12-22):** tabs with whole names while they fit, else `‹ 8 / 30 name ›`; both open the page list (`static/pagelist.js`: search, rename, link, delete, drag or arrow keys to reorder); Page Up / Page Down show the previous / next page; `tests/test_page_bar.py` (node). |
| 18 | **Drawing scale and dimensions** scale object (px per m); dimension object (two points, offset, text) staying correct when the plan moves or scales. **Built:** a scale (`kinds/scale.py`) stores `px_per_m`, optionally the reference line and its length in metres it was set from, display `units` (`m`, `cm`, `mm`, `ft-in`) and `precision`, and a scale bar. **Bound to an image** it holds at the image's size when set (`ref_width` x `ref_height`) and scales with it per axis, its bar and reference line kept in the image's frame; one scale per image; erasing the image frees the scale at its value then, pulled into the `px_per_m` range (`pin` / `release`); the board's undo binds it again exactly (`set_scale` with `px_per_m`, `ref_width`, `ref_height`). A box is at least `limits.SIZE_MIN` (0.001 px), so the frame and every derived number stay finite (`tests/test_scale_numbers.py`: no op sequence breaks a number or a saved file). A dimension (`kinds/dimension.py`) has two points, each `{object_id, u, v}` (fractions of the object's box, any object with a box but a connector, scale or dimension) or free `{x, y}`, bound through the connector machinery (`binds` / `pin` / `release`, `Footprint.refs`, the board's `pinErased` / `bindOps`); erasing the object frees the point. **Governing scale:** the named `scale_id`, else the scale of the image a point is bound to (start first), else the topmost scaled image holding both points, else the page scale (the lowest scale bound to no image), else px. `units: "auto"` and `precision: null` follow the scale; `text` overrides, `<>` in it is the measurement. The length text is derived, never stored; `measure.py` and `static/kinds/measure.js` format it with integer digits and agree exactly, a length past 2^52 (or infinite) as `∞`, `NaN` as `—` (`tests/fixtures/dimension_cases.json`, `extremes`). The set-scale tool says a calibration out of range in words instead of sending it. Exports draw dimensions and scale bars (`bar: false` hides one). Board: dimension tool (D: two points, then the offset), set-scale tool (K: a line, then its length in the dimension panel), point and offset handles on a selected dimension | `add_scale`, `set_scale`, `add_dimension`, `set_dimension`; generic `move` / `erase` / `set_lock` | `measure.py`, `kinds/scale.py`, `kinds/dimension.py`, `ops/measure.py`, `types.py`, schemas, `static/kinds/measure.js`, `scale.js`, `dimension.js`, `static/dimensiontool.js`, `dimensiondock.js`, `board.js`, `board.html` | `tests/test_dimensions.py`: scaling the bound image keeps the length text; moving a bound shape and changing the scale update it; erasing a bound object frees the point; the override wins; which scale governs; formatting shared with the board (node); export, save/load, revert, unknown page; the board's ops, undo and redo replayed on the host step by step (`tests/js/dimension_board.mjs`) |
| 19 | **Viewport suggestion** agent proposes a view; person clicks to go | `add_view_suggestion`, `dismiss_view_suggestion` (camera stays client-only, ADR 0006) | `ops/page.py`, `document.py`, `board.js` | `tests/test_view_suggestion.py`; no op moves the camera |

Phase 2 acceptance: the agent asks three questions on the project board, the
person answers one in ink and one by typing, the agent reads both through
`changes_since`, and the person rolls back the agent's last batch from
the UI without losing their own ink.

---

## Open questions for the owner

| # | Question | Default if not answered |
|---|---|---|
| Q1 | PNG rasteriser: `resvg-py` (Rust wheel) or Pillow? | `resvg-py` as `[render]` extra after license check; Pillow fallback for ink only |
| Q2 | Math rendered server-side for export: KaTeX needs JS. Typst (already the office tool) can render to SVG from Python via `typst` CLI. Which is the stored source? | **Answered 2026-12-18:** Typst math source, rendered by the host with Typst; no KaTeX (ADR 0016 A1) |
| Q3 | Saved-session format: drop the full op log (smaller, deterministic) and keep only state + revision log? | Yes; full op logs kept only in a rotating debug file. **2026-12-19:** the revision log also keeps before/after records of the newest revisions, so rollback and history survive a restart (ADR 0016 A2) |
| Q4 | Pairing switch: CLI flag only, or also a button in the board (loopback only)? | Both |

---

## Appendix A — text wrap rule

Written in 0.3. One rule, implemented twice: `src/apeSketch/textlayout.py`
(Python, for the snapshot `layout`, `POST /api/measure` and export) and
`src/apeSketch/host/static/textwrap.js` (the board). The fixture
`tests/fixtures/wrap_cases.json` holds both to it: `tests/test_textlayout.py`
runs it in pytest, and `tests/fixtures/wrap_harness.html` runs it in a browser
against the board's real `textwrap.js` (this tree's, or a running host's with
`?host=`), and captures a fresh fixture from that code.

**Fonts.** `"Archivo Narrow", "DejaVu Sans"` in four styles (400/700,
normal/italic), per-glyph fallback: a character Archivo Narrow lacks comes
from DejaVu Sans. Canvas `fontKerning = "none"`; standard ligatures (`liga`)
stay on, as Chromium shapes them, so Archivo's `ff`, `ffi` and `ffl` (Regular
and Italic) are narrower than their letters. A part's width is the sum of its
glyph advances (`hmtx` / units per em × font size). ASCII whitespace
(tab, LF, FF, CR) measures as a space; default-ignorable characters
(U+200B, U+00AD, U+FEFF, ...) measure zero. A character in neither font is
measured with DejaVu's `.notdef` and reported (`missing`); the browser draws
it from a system font, so its width is not the board's.

**Runs.** A run's `font_size`, `bold` and `italic` default to the box's
(`font_size` 28 when the box has none).

**Breaks.** Each run's text is split on JavaScript `\s+`, keeping the
separators; empty parts are dropped. Walking the parts in order, a part
starts a new line when the line already has a part, the line's width plus
the part's would exceed the block's max width, and the part is not
whitespace. So whitespace never breaks (it stays, trailing, on its line),
and a word wider than the max width sits alone on its line and overflows.
Line width is the sum of its parts' widths, trailing whitespace included.

**Blocks.** Each block (`p`, `ul`, `ol`; `indent` 0..6) wraps on its own:
max width = `max(8, box width − 8 − 18 × indent − (18 for ul/ol))`. The
marker (`•`, `1.`) is drawn at 0.9 × the box's font size in the 18 px it
reserves and does not affect the wrap. A block with no runs is one empty run.

**Heights.** A line is 1.25 × the largest font size among its parts, never
less than the box's font size (an empty line takes the box's). Text height =
8 (4 px padding top and bottom) + the sum of line heights + 2 per block.
Content height = `max(40, text height)` (`MIN_TEXT_SIZE`), the height the
board grows a box to after an edit.

**Bounds.** A text's measured box is its stored box grown to hold the text:
width `max(width, widest line's glyphs + inset + 4)` (inset = 4 + indent +
marker; trailing whitespace not counted), height `max(height, text height)`.
`overflow` is true when the board clips some of it: text height > box height,
or a word wider than the box.
