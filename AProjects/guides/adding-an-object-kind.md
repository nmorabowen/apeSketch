# Adding an object kind

A kind is a sort of page object: today `stroke`, `image` and `text`; Phase 1
adds shapes, connectors, frames, groups, equations and tables
(`specs/whiteboard-phases.md`). Since spec item 1.0 each kind lives in its own
module on both sides, behind a registry, so lanes working on different kinds
touch different files. This is the checklist one lane follows. It sits on top
of `adding-an-op.md`, which still covers each op.

Read first: ADR 0016 (the envelope, one `z_order` per page, batches,
footprints, text layout), ADR 0011 (layering, growth rules), ADR 0015 (undo
builds inverse ops on the device).

## What you add

| File | Holds |
|---|---|
| `src/apeSketch/kinds/<kind>.py` | the object class, its box, its SVG / PDF drawing, its agent summary, and one `register_kind(KindSpec(...))` |
| `src/apeSketch/ops/<kind>.py` | the kind's ops (`adding-an-op.md`, steps 1–2) |
| `src/apeSketch/host/static/kinds/<kind>.js` | the board side: drawing, bounds, hit test, selection behaviour, the local mirror of its ops, undo inverses |
| `tests/test_<kind>.py` | behaviour tests for the kind and its ops |

## The registration lines (shared files, one line each)

1. `src/apeSketch/kinds/__init__.py`: append the module to
   `from apeSketch.kinds import stroke, image, text`. Append, never insert:
   registration order is the order of the page maps in a saved file, so it is
   part of the deterministic save.
2. `src/apeSketch/ops/__init__.py`: import the op classes, add them to the
   `Op` union and `__all__` (`adding-an-op.md`, step 3).
3. `src/apeSketch/host/static/kinds/index.js`: import the module and append it
   to `KINDS`, in the same order as the Python registry.

Two lanes adding a kind each will both touch these three lines. The conflict
is one line; keep both.

## Shared files that still need content

- **`src/apeSketch/schema/document.v1.json`**: a `$defs/<kind>` object and a
  property `<collection>` on `$defs/page`
  (`additionalProperties: {"$ref": "#/$defs/<kind>"}`). Do not add it to the
  page's `required`: a v1 file saved before the kind existed has no such map,
  and the loader reads a missing map as empty.
  `tests/test_kinds.py::test_the_document_schema_names_every_kind` checks it.
- **`src/apeSketch/schema/ops.v1.json`**: one definition per op, plus one
  example per op in `OP_EXAMPLES` in `tests/test_schema.py` (its tests check
  every registered op has both).
- **`tests/test_kinds.py`**: one object in `SAMPLES` (the coverage test fails
  until you add it). It must round-trip through `to_dict`/`from_dict`.
- **`tests/test_ops.py`** `SAMPLES` and **`tests/test_batch.py`** `EVERY_OP`:
  one case per op (`adding-an-op.md`, step 5).
- **`src/apeSketch/agent/SKILL.md`**: the ops and fields an agent may send.
  The MCP tools need no change: ops go through `apply`, and `find` / `page_get`
  list every registered kind through the registry.

## The Python module (`kinds/<kind>.py`)

The class carries the envelope (ADR 0016): `KIND = "<kind>"`, `author`,
`layer`, `locked`, `z`, `group_id`, properties `id` and `kind`, `copy()`
(a batch applies to a page copy, so `copy` must deep-copy anything mutable),
`to_dict()` built on `envelope_dict(...)`, and `from_dict` built on
`parse_envelope(...)`. Then fill a `KindSpec` (`kinds/_base.py` documents
each field):

| Field | Used by |
|---|---|
| `name`, `cls`, `collection`, `id_field`, `from_dict` | `Page` storage, save and load, the shared-id refusal |
| `bbox` | `geometry.bbox`: hit regions, `find(region=...)`, the agent's `box` |
| `drawn_bbox` | `fit="content"`, `page_bounds` (only when the drawn box differs) |
| `svg`, `pdf` | `export.page_to_svg` (PNG rasterises that) and `page_to_pdf`, in z order. Write into `SvgOut.parts`; `SvgOut.fonts` and `take_clip()` are there for text |
| `summary` | the kind's fields in a `page_get` / `find` entry |
| `search_text` | `find(text=...)` |
| `layout` | the snapshot's `layout` map (`textlayout.page_layout`), for a kind with a text body |
| `move` | the generic `move` op (`structure.translate`); leave it `None` when shifting `x` and `y` is enough (strokes shift their points) |
| `children`, `hides`, `forget` | only for a kind that holds others (frames): the ids it carries when it moves, the ids it hides from drawing (collapsed), and dropping an id that left the page (`Page.remove` calls it) |
| `attach`, `binds`, `pin`, `release` | only for a kind whose geometry comes from other objects (connectors): `attach(obj, page)` gives the object its page when it is stored (`Page.__post_init__`, `Page._store`); `binds(obj)` the ids it is bound to; `pin(obj)` its bound ends' points before an op, `release(obj, pins)` frees the ends whose object left after it (`structure.pin_bindings` / `release_bindings`, run by `Document._dispatch`) |

Layering (ADR 0011): a kind module is imported by `types.py`, so at top
level it may import only `kinds._base`, `kinds._render` and lower modules.
Import `textlayout` (or anything above `types`) inside the function that
needs it, as `kinds/text.py` does.

Nothing else on the Python side needs a branch for the kind: `Page`,
`Document` (`kind_of`, z order, copies, snapshots), `export`, `geometry` and
the agent bodies all go through the registry.

## The ops (`ops/<kind>.py`)

As `adding-an-op.md`, with one simplification: an op that only changes one
page may carry its own `apply(self, page: Page) -> None` instead of a
`_<op>` method in `document.py`. `Document` calls `_<op>` when it exists,
else `op.apply(page)`. Raise `DocumentError` to refuse; inside a batch the
page is a copy, so a refusal leaves the Document unchanged. Adding the
object goes through `page.add(obj)` (top of the stack) or
`page.insert_above(obj, ref_id)`, removing through `page.remove(id)`; those
keep `z_order` and `z` right.

The footprint (`creates=`, `targets=`, `whole_page=`) is not optional:
batches use it for id assignment, staleness and agent ownership.

### Lock, groups, frames and z-order come for free (spec item 10)

The ops `move`, `erase`, `reorder`, `set_lock`, `group` and `ungroup`
(`ops/structure.py`, `structure.py`) act on any registered kind through the
registry: a new kind is moved, erased, restacked, locked, grouped and put in
frames with no change there. Two things a new op must get right:

- **The lock.** `Document._dispatch` refuses an op that changes a locked
  object, whoever sends it. Which ids an op changes is `Footprint.edits`:
  `None` (the default) means every target, which is right for an op that
  moves, transforms, restyles or erases. An op that never changes a
  locked object's content (restacking, grouping, the lock itself) says
  `edits=()`; one that changes only some fields names them.
- **What it carries.** An op that also changes objects it does not name (a
  move carries a frame's children and a group's members) gives an
  `expand(self, page) -> tuple[str, ...]` method. Its result joins the
  footprint (`op_ids(op, page)`), so staleness, `allow_foreign` and the lock
  all see the carried objects. With `edits` a tuple, `edits_expanded=True`
  makes the lock see them too (`set_frame` taking a child from a locked
  frame). An op that acts on group members also names their group ids
  (`structure.groups_of`): a group is a journaled pseudo-id, so joining or
  leaving it makes older batches stale. A field that only names a place
  (`reorder`'s `above`) goes in `refs=`: `$k` resolves there, nothing else.
- **A locked frame keeps its children** (owner decision): `Page.remove`
  refuses a child of a locked frame, and an op that removes several objects
  checks them all first (`structure.refuse_locked_holders`), since a single
  op runs on the live page with no rollback.
- **Erases.** An op that removes objects says `erases=True` (and, if it can
  also remove one without naming it in `targets`, an `erased(page)` method:
  `replace_stroke_points` with no points). `op_ids` then adds the connectors
  bound to what goes as `OpIds.dependents`: they are journaled
  (`touched()`) and staleness-checked like targets, but neither the lock nor
  `allow_foreign` sees them, since freeing an end is a consequence of the
  erase, not an edit of the connector (spec item 8).
- **Saved maps.** A kind registered after `strokes`, `images` and `texts`
  writes its map only when it holds something (`Page.to_dict`), so an old
  file re-saves byte for byte; a missing map loads as empty, and the
  document schema must not require it.

## The board module (`static/kinds/<kind>.js`)

Its default export is the object `kinds/index.js` describes and checks at
load. In short:

- `name`, `collection`, `idKey` as in Python; `ink: false`.
- `box: true` when the object is an `x, y, width, height` rectangle: it then
  gets the board's resize handles, lock icon and absolute-box moves, and
  must give `transformOp(id, obj, pageId)` and `lockOp(id, locked, pageId)`.
  `kinds/box.js` has `boxBounds`, `pointInBox` and `boxMove(transformOp)`.
  A kind that is not a box (connectors) gets an outline from `bounds` and
  writes its own `move` (`capture`, `apply`, `commit`, `before`).
- `draw(ctx, obj, b)` paints in page coordinates; the board has already
  applied the camera. `b` is the board's kind services (`board.js`,
  "Kind services"); ask for what you need there rather than reaching into
  board state. Keep `draw` free of allocation where you can: it runs every
  frame for every object.
- `onLoad(obj, b)` (optional): a snapshot brought this object in (images
  start fetching their asset).
- `bounds`, `pickBounds`, `hit(obj, x, y, radius)`, `eraseOp(id, pageId)`,
  `styleOps(ids, partial, objs, pageId)` (return `[]` if the selection's
  colour and width do not apply).
- `ops`: one handler `name(page, op, b)` per op, mirroring the Document's
  handler on the board's copy. Use `b.pushZ` / `b.insertZAbove` /
  `b.dropZ` for the stack and `b.objectErased(kind, id)` when an object
  leaves. `tests/test_kinds.py` checks every registered op except
  `clear_page` and `set_background` has exactly one handler in
  `static/kinds/`.
- `undo`: `snapshot(obj, pageId, page)` returns the ops that re-create the object
  (used when `clear_page` is undone, in `z_order`); `invert[op](op, page,
  pageId)` returns the ops that undo `op`, read from the page before it
  applies; `applicable[op](op, page)` returns the op trimmed to what still
  applies, or `null` (ADR 0015, decision 5). An op with no `invert` entry is
  not undoable. When an inverse re-creates an object (an `add_*` naming the
  kind's `idKey`), `history.js` appends the ops that put it back at its old
  place in `z_order`, in its group and frame, and locked as it was
  (`kinds/structure.js`, `restoreOps`): the snapshot need not do that.
  It also binds connector ends to the re-created objects again
  (`bindingOps`, from the kind's `binds` / `bindOps`), which is why a
  connector's snapshot writes its bound ends free at their drawn points:
  the binding returns once every object is back, whatever the z order.
- Optional, for a kind that holds others: `children(obj)`, `hides(obj)`,
  `forget(obj, id)` as in Python (`kinds/frame.js`). For a kind bound to
  others (`kinds/connector.js`): `binds(obj)`, `bindOps(obj, pageId,
  recreated)`, `pin(obj, page)` / `release(obj, pins, page)`; `board.js`
  runs `Kinds.pinBindings` / `Kinds.releaseBindings` around every applied
  op that is not ink. `translate(obj, dx,
  dy)` only when `move.capture` / `move.apply` cannot shift the object.
- The generic ops and the group / frame / z helpers (`Kinds.carried`,
  `Kinds.groupsOf`, `Kinds.hiddenIds`, ...) live in `kinds/structure.js`,
  which is not a kind; `kinds/index.js` merges its handlers.

Tools (the pen, the text editor, a future shape tool) stay in `board.js`.
A new creation tool is a `board.js` change on top of the kind module.

Live ink is the one exception to the registry: strokes are baked into
cached layer canvases and indexed spatially, and the pen draws with
`brush.js`. Those paths stay direct in `board.js` for speed
(`kinds/stroke.js` header); a new kind is never `ink`.

## Export, layout, tests

- If the kind has a text body, share the wrap rule: measure with
  `textlayout.py` on the host and `textwrap.js` on the board, and give the
  kind a `layout` hook. Do not change the wrap rule itself without updating
  `tests/fixtures/wrap_cases.json` on both sides.
- Tests for the kind: round-trip, Document behaviour of each op, a batch
  that refuses half way leaves nothing (`EVERY_OP` covers the generic case),
  SVG output, and the agent summary.

## Gates

`ruff check src tests`, `pytest` (`guides/python-env.md`), `pyright` adds no
errors, `node --check` on every changed `.js`. Then look at it in a browser
(`.claude/skills/apesketch-board-feature/SKILL.md`, section 4): draw or
place the object, select, move, resize, lock, erase, undo and redo each step,
clear the page and undo, and a second tab shows every step live.

## Things the first whole kind (shapes) ran into

The checklist above is right; these are the places it did not say enough.

- **Shared test tables.** Adding a kind breaks a few existing tests on
  purpose: `tests/test_batch.py` (`EVERY_OP` cases, the creating-op id-field
  dict, `_board()` and the "clear the page" foreign-id tuples, the page-copy
  test's kind set), `tests/test_kinds.py` (`SAMPLES`, the built-in order, and
  its "unknown kind" tests, which must use a name no kind will ever take) and
  `tests/test_ops.py` `SAMPLES`. Run the whole suite early.
- **Schemas beyond `ops.v1.json`.** `batch.v1.json` has a `host_assigned`
  branch per creating op; `document.v1.json` needs the envelope `kind` enum,
  the page's collection property and a `$defs` entry; `layout.v1.json` if the
  kind adds fields to its `layout` entry. `Page.<collection>` in `types.py` is
  a one-line property that agent code expects.
- **Lock.** A kind module with `box: true` must give `lockOp`, returning the
  generic `{op: "set_lock", ids: [id], locked}` (spec item 10). The host
  refuses edits and erases of a locked object for every kind
  (`Footprint.edits`), so a kind's ops need no lock check of their own; the
  board's op handlers should skip a locked object the same way.
- **Board tools.** A creation tool is a larger `board.js` change than the
  guide's one line: a tool button and `setTool` branch, a pointer
  down/move/up trio, an overlay preview, an Escape case, a dock (`board.html`
  and a controller module), and, if the kind has text, the text editor
  generalised over "text box or shape" (`editingKind`, `editableText`).
- **Double tap.** The select tool's hit test only finds an *open* outline near
  its line; a double tap that should edit an unfilled shape needs its own
  "inside" test (`pickShapeToEditAt`).
- **Fixtures for two implementations.** Geometry written twice (Python and
  JS) is held by a JSON fixture generated from Python and a node runner
  (`tests/fixtures/shape_check.mjs`) that a pytest runs (skipped without
  node), the same way `wrap_cases.json` does for the wrap rule.
- **The browser pane paints lazily.** `requestAnimationFrame` callbacks (the
  text editor opens in one) fire only when something takes a screenshot, so
  take one after a double click before typing.
