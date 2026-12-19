# Glossary

| Term | Meaning |
|---|---|
| **Document** | Canonical ink store in Python; source of truth |
| **Op** | Serializable mutation applied to the Document |
| **Session** | Live authority that accepts Ops and serves clients |
| **Revision** | The Document's change counter. One op applied alone or one whole batch is one revision |
| **Batch** | A list of Ops that commits whole or not at all, as one revision, with an author and a note (`Document.apply_batch`, `POST /api/ops`, WS `batch`; [ADR 0016](../adrs/0016-shared-engineering-whiteboard.md) §3, spec 0.2) |
| **Journal** | In-memory record per revision: author, note, kind (`op` or `batch`), op count, ids touched per page. `Document.changes_since(rev)` reads it. Not saved to the file |
| **Footprint** | What an op class declares it touches: the id it creates, the ids it edits or erases, or the whole page. Drives host-assigned ids, staleness and `allow_foreign` |
| **Stale / rebase** | A batch names the revision it was read at (`base_revision`). If no object it edits changed since, the host rebases it onto the current revision and commits; otherwise it is refused as stale (409) with the current revision and the changed ids. Live pen ops are never stale |
| **Actor tag** | Prefix of a host-assigned id, from the batch author: `agent:bot#2` gives `agent-bot-2-<n>`, a person gives `h-<n>`. An add op asks for one with an empty id; later ops of the batch name it as `$<index>` |
| **allow_foreign** | Ids a batch authored by an `agent:` actor may edit, move or erase although another actor created them. Any other foreign id refuses the batch. People are not restricted |
| **Idempotency key** | Caller's name for one batch. Sent again with the same body it returns the first result without applying twice; with a different body it is a 409 conflict |
| **Instance** | One host process + disk tree (`--root`); not a machine-wide port |
| **Client** | Android or desktop UI that emits Ops; does not own the Document |
| **Stroke** | Ordered points with id, time, pressure, optional tilt |
| **Object envelope** | Fields every page object carries: `id`, `kind`, `author`, `layer`, `locked`, `z`, `group_id` (schema v1; [ADR 0016](../adrs/0016-shared-engineering-whiteboard.md), spec 0.1) |
| **z_order** | A page's single draw order, bottom first: every object id of every kind once. New objects go on top; transforms keep z. Replaces v0's `stroke_order` / `image_order` / `text_order` |
| **Sanitised SVG** | An SVG picture as `svgsafe.sanitize_svg` rewrites it: allowlisted elements and attributes only, references only to `#ids` inside it, no DOCTYPE. The asset store keeps only this form (its hash is the asset id) and re-sanitises one read from disk; Typst equations (spec 1.11) go through it too. Export embeds it as a `data:` `<image>`, so its ids and styles stay its own |
| **Transport** | How Ops move (v0: LAN WebSocket); swappable behind Session |
| **Agent bundle** | Structured ink + raster (+ bbox index) for model tools |
| **Promote** | Optional mapping of ink into apeCAD entities |
| **Drawing rule** | Per-client capture aid (ruler, guide line) that constrains pointer samples before Ops; not in the Document ([ADR 0009](../adrs/0009-drawing-rules-client-capture.md)) |
| **Text layout** | Wrapped lines and bounds of a text box by the one wrap rule ([spec appendix A](../specs/whiteboard-phases.md#appendix-a--text-wrap-rule)), computed in Python (`textlayout.py`) and in the board (`static/textwrap.js`); derived, never stored. A snapshot's `layout` map carries it per text |
| **content_height** | The height `board.js` grows a text box to after an edit: `max(40, 8 + line heights + 2 per block)` |
| **Shape** | A page object (`ShapeObject`): rect, round_rect, ellipse, diamond or pill, with fill, stroke, width, dash, opacity and a rich-text body wrapped in its *inner rectangle* (the box less 6 px, or the inscribed rectangle of an ellipse or diamond; `kinds/shape.py` and `static/kinds/shape.js`, held together by `tests/fixtures/shape_cases.json`). With `auto_grow` (default) every write raises the stored height to fit the text, never lowers it |
| **Connector** | A page object (`ConnectorObject`): a line from a *start* to an *end*, each **bound** (`object_id`, `side` = top/right/bottom/left/center/auto, `anchor` 0..1 along the side) or **free** (`x`, `y`), routed `straight` or `elbow`, with heads, dash and an optional label (rich runs, inline math too) on a knock-out at the route's midpoint. The route is derived from the bound objects' boxes (`routing.py` and `static/kinds/routing.js`, held together by `tests/fixtures/connector_cases.json`), never stored. Erasing a bound object *frees* the end at its last drawn point (`structure.pin_bindings` / `release_bindings`) |
| **Math source / equation / inline math** | Typst math, the text between the dollars of `$ ... $` (not LaTeX), rendered only by the host (`mathrender.py`, the `[math]` extra) to a sanitised SVG asset with width, height and *baseline* (distance from its top to the equation's baseline). An *equation* is a page object (`EquationObject`, display style, `add_equation` / `set_equation_source`); *inline math* is a `TextRun` with `math: true`, one unbreakable part of a text, shape or label layout. The board gets renders from `POST /api/math/render`; without the extra math ops are `UNAVAILABLE` and math draws as its source ([ADR 0016](../adrs/0016-shared-engineering-whiteboard.md) A1, spec 1 item 11) |
| **Claim** | An attached agent's "working here" rectangle on a page, with a note and a lease (at most 600 s). Display only: the board draws it dashed and labelled, other agents see it in `page_get`, nothing refuses a write because of it. Ends by lease, by `release`, or when that actor's next batch on the page commits. Not Document state ([ADR 0016](../adrs/0016-shared-engineering-whiteboard.md) §9, spec 0.7) |
| **Attach / local mode** | The MCP door's two backends (`python -m apeSketch.agent`): attach drives the live host of a root, checking its root and pid on every call (`DETACHED` when it changed); local opens a board file or a root's library here and refuses writes while a host holds it |
| **Undo history** | Per-device stack of inverse Ops for the actions this board sent; undo and redo send them as ordinary Ops; not in the Document ([ADR 0015](../adrs/0015-per-device-undo-redo.md)) |
