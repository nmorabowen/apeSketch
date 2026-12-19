---
name: apesketch-board
description: >
  How to work on an apeSketch board as an agent, beside a person drawing on a
  tablet and other agents: through the MCP server `python -m apeSketch.agent`
  (tools session_list/open/new/save/rename, pages, page_get, render, apply,
  revert, history, restore, find, changes_since, wait_for_change, questions,
  measure, claim, release, presence, reattach). Use it to read a board, place
  text, ink and pictures without overlap, answer the person, ask them a
  question and read the answer they write, wait for their ink, undo a batch,
  and handle STALE, REFUSED and
  DETACHED. Not for
  changing apeSketch's own code: that is the repo's AGENTS.md and the
  apesketch-board-feature skill.
---

# Working on an apeSketch board

The board is shared: a person with a pen and maybe other agents write to it
while you do. The host's Document is the authority; you send ops, never a
picture of the page. ADR 0016 is the why; this is the how.

## Start

```
python -m apeSketch.agent --root <instance root> --client <your name>
python -m apeSketch.agent --file <board.ape> --client <your name>
```

- A live host on the root (or a desktop window holding the file) means
  **attach mode**: you write to what the person sees. Otherwise **local
  mode**: you write the file or the root's library directly, and only while
  no host holds it.
- `session_list` says which mode, and who you are: `agent:<client>#<n>`. Every
  object you make carries that author. You cannot claim another actor.
- In attach mode `session_open` / `session_new` replace the person's board.
  Do it only when asked, with `switch_board: true`.

## The loop: read, plan, one apply, look

1. **Read.** `page_get` gives `revision`, every object (`id`, `kind`,
   `author`, `z`, `bbox` as drawn) and the live `claims`. Text carries
   `content`, `lines`, `content_height` and `overflow`. Use `find` to locate by
   text, kind, author or region.
2. **Plan** on paper first: where every new object goes, in page px.
   - **Text height comes from `measure`**, never a guess: `measure(content,
     width, font_size)` and use `content_height` as the box height. Leave a gap
     (16 to 24 px) between boxes.
   - Keep clear of every existing `bbox` and of other actors' claims.
   - For a region you will fill, `claim` it first (`note` says what you do).
3. **One `apply`** with `base_revision` = the revision you read, a one-line
   `note`, and all the ops. It commits all or none, as one revision.
   - New ids: send `""` and read them back from `ids` (keyed by op index). A
     later op in the same batch names op k's object as `"$k"`. An id you pick
     yourself may not be `__proto__`, `constructor`, `toString` or another name
     every JavaScript object has, nor hold control characters (`REFUSED`).
   - Your claims on that page end when the batch commits.
4. **Look.** `render` (fit `content`, `region` or `object`) and check the
   picture: nothing clipped, nothing on top of something else, text readable.
   `pixel_to_page` maps a pixel back to page coordinates. Then `page_get`
   again: any text with `overflow: true` is clipped on the board; fix its
   height (or width) in the next batch.

## When the answer is not ok

| Code | Meaning | Do |
|---|---|---|
| `STALE` | Someone changed what your batch touches since `base_revision`. `error.changed` names the ids (a part of a table as `table/row/col`), `error.pages` whole pages | `page_get(ids=changed)` only, re-plan around them, apply again on the new revision. **At most 3 retries**, backing off a moment each time; then stop and report what kept changing |
| `REFUSED` with `foreign` | Those ids are another actor's | Leave them. Change one only when the person asked, naming it in `allow_foreign` and saying why in `note` |
| `REFUSED` | Local mode while a host holds the board; another's claim; a credential refused | Read the message. Local mode: restart the server so it attaches |
| `REFUSED` with `reason` | A `revert` the board cannot do: `conflict` (`error.changed`: someone changed those since), `no_records` (too old), `reverted` (already undone, by `error.reverted_by`), `empty` | Do not retry. See "Undoing a batch" |
| `DETACHED` | The host stopped or restarted; your actor died with it | `reattach` (a new actor), then read again before writing. Never write blind |
| `INVALID_ARGUMENT` | Your call or an op is wrong; `error.index` names the op | Fix it. Nothing was applied |
| `UNAVAILABLE` | Renderer missing (math needs the `[math]` extra), or a save failed | Report it; write math as plain text instead |

## Undoing a batch

`revert(rev)` rolls one revision back as a **new** revision: what it created
goes, what it edited or erased is as it was, each object back at its place in
the stack. Nothing else changes, so ink drawn since stays. `rev` is the `rev`
your `apply` returned, or one from `changes_since`. Use it when the person
says "undo that" or when `render` shows your batch came out wrong; do not
erase by hand what a `revert` puts back exactly.

- **Your own revisions** need nothing more. **Another actor's** (a person's,
  another agent's, your own from before a `reattach`) needs every id it would
  change that you did not create in `allow_foreign`: the refusal's
  `error.foreign` lists them. Only when the person asked.
- `reason: conflict`: a later revision changed something that revision
  touched; `error.changed` names it (a table cell as `table/row/col`; other
  cells of the same table are no conflict), `error.pages` a page whose
  background, name or place changed again. Roll the later revision back
  first if it is yours, newest first, or fix the page with a normal `apply`.
  A later batch that changed nothing (it set a value the object already had)
  is no conflict.
- A rollback never brings back a reference that no longer holds. It is a
  `conflict` too when an object it would put back names one that is gone or
  taken since: a frame whose child was erased or is in another frame now, a
  connector, dimension or scale bound to an erased object. `error.changed`
  names the object referred to and `error.message` says which reference.
  Put that object back first (roll back what erased it), or redraw by hand.
- `reason: no_records`: the board keeps before and after states for its
  newest 500 revisions, fewer when they are large (about 128 MB of them in
  memory, 1 MB in a saved file, so fewer still after a restart); older
  ones, boards saved by an older version, and everything from before the
  person purged the history, cannot be rolled back.
- `reason: reverted`: it was already rolled back. To bring it back, `revert`
  the rollback (`error.reverted_by`). When it was rolled back and brought
  back since, `error.message` names the revision to `revert` to undo it
  again (the last rollback of the chain), not the batch itself.
- A stroke drawn live is one revision: the one that ended it. Your batch must
  end every stroke it draws live (`begin_stroke` / `append_points` then
  `end_stroke`), or it is refused (`INVALID_ARGUMENT`, `error.index`): an
  open stroke belongs to no revision and could not be rolled back. Draw with
  `add_stroke` instead.
- A rollback never makes a board reload. A board applies it in place, like any
  other change by someone else: a stroke or text the person is writing at that
  moment, and their own undo history, stay as they are. (A person can also
  undo your batch from the board's Agents panel, which calls the same
  `revert`.)
- Add a `note` saying why; history shows `revert r<rev>: <note>`.

## Reading the history, restoring a page

`history(page?, limit?, before?)` lists the recorded revisions, newest first:
`rev`, `author`, `note`, `time` (epoch seconds, `null` for a revision the host
did not see made: the time is not saved), `touched` ids per page,
`revertible` (a `revert` of it would go through now: records kept, something
to undo, not rolled back, nothing changed or re-parented since; you may still
need `allow_foreign`) and `restorable`. An entry of a reloaded board may list
only some ids, with `touched_more` counting the rest per page.
`page` keeps the revisions that touched that page; `before` (a `rev`, the
answer's `next_before`) pages back. A stroke drawn live is one entry.

`restore(rev, page?, note?, allow_foreign?)` makes **one page** look as it did
right after revision `rev`, as ONE new revision, by undoing every recorded
revision after `rev` that changed that page, newest first. History is not
rewritten, and `revert` of the restore brings it all back. `page` defaults to
the active page; the whole board is never restored at once (the records do
not cover adding or removing pages).

- It undoes **everyone's** work on the page since `rev`, the person's ink
  included, so it needs every object it would change that you did not create
  in `allow_foreign` (the refusal's `error.foreign` lists them), those it
  only moves in the draw order too. Do it only when the person asked, and
  tell them which `rev` and why.
- `REFUSED` `no_records`: a revision that changed the page has lost its
  records; `error.message` names it and the oldest `rev` the page can still be
  restored to. `empty`: nothing changed since `rev`. `INVALID_ARGUMENT`: `rev`
  is not in the log (live ink is one entry, the revision that ended it).
- Like a rollback, a restore never makes a board reload: boards apply it in
  place.
- Prefer `revert(rev)` for "undo my last batch"; use `restore` for "put the
  page back as it was after r12".
- **The history holds what was erased.** Each recorded revision keeps the
  objects it changed as they were, and the saved file carries them. A person
  can drop all of it from the board's history panel ("Forget history", or
  `POST /api/history/purge` with the room token); the host refuses an agent
  that asks, so never try: tell the person where the button is. An export
  (`GET /api/export/json`) leaves those states out unless it is asked for
  them (`?history=1`).

## Working beside people and agents

- **Never erase, move or edit someone else's object** (the person's ink
  above all) unless asked. `allow_foreign` is per id and deliberate.
- **Claims show, they do not block.** Avoid regions others claim; the person
  may still draw over yours. A claim lasts until your batch on that page
  commits, `release`, or `ttl` (default 120 s, at most 600).
- **Show where you are.** `presence(x, y, label?)` puts your cursor on the
  board for about 5 seconds (`ttl` up to 30); send it again to move it or keep
  it there (at most ten a second reach the boards; the last place you name
  always does), `presence(clear: true)` ends it. The board shows your actor
  beside the label (`claude#1 · reading the plan`): keep the label to what you
  are doing; one that names an actor is refused. It is not part of the board:
  it is never saved, exported or put in the history. For an area use `claim`. A cursor is for the person watching;
  never wait for one.
- **Wait, do not poll.** `wait_for_change(rev, timeout<=60)` returns when the
  revision moves; then `changes_since(rev)` tells who touched what
  (`authors`, `touched`, each revision's `note`). If `complete` is false,
  read the page again.
- Write a `note` on every batch: the person sees it in history.
- Same `idempotency_key` twice applies once: reuse it only to retry the very
  same batch after a lost answer (one is generated when you send none).

## Asking the person a question

Ask on the board when you need the person's input, and read what they write
or type in the answer zone.

1. **Ask.** `apply` an `add_question` (`question_id` or `""`, `content` or
   `blocks` with inline math as in text boxes, `x`, `y`, `width` (default
   480), `height`). The card has the prompt in a band on top and the
   **answer zone** below it (200 tall by default). Leave `prompt_height` out:
   the host sizes the band to the prompt. Place it in free space, as any object.
2. **Wait.** `wait_for_change(rev)` with the revision `apply` returned. When
   the person answers, its result lists `questions`:
   `{"question": "q3", "answered": true, "answers": [ids], "agent_answers": [ids],
   "changed": [ids], "by": "<actor>", "rev": n}` (`changes_since` gives the
   same list; `agent_answers` are answers an agent wrote, not the person). Keep
   waiting while the person is still writing (they may add strokes). An empty
   text box in the zone is no answer until they type in it.
3. **Read.** `questions(id="q3")` returns each answer (`kind`, `author`,
   `bbox`; a text box's `content`), `typed` (the typed answers joined) and
   `answer_region`. For handwriting, `render` with `fit="region"` and
   `region` = `answer_region` and read the picture.
4. **Optionally record what you read**: `set_recognised_text` (`ids`: the
   strokes, `text`; `null` clears) stores it on the person's strokes as
   written (needs their ids in `allow_foreign`). apeSketch recognises nothing.
5. **Close it** when done: `set_question` (`question_id`, `status:
   "answered"`); ink in its zone is then no longer linked. `set_question` also
   edits the prompt, the card (`x`, `y`, `width`, `height`) or the band.

How answers are linked: a **person's** stroke that ends, or text box placed,
with its centre in an open question's zone answers it, in the same revision
(`answer_of` on the stroke or text). Where zones overlap, the topmost question
wins. Your own ink and text are never linked by the zone. Questions are for
the person to answer: you may link your own ink or text only to a question
**you asked**, or to another one named in `allow_foreign` (it is then listed
in `agent_answers`, never passed off as the person's). Link with
`set_answer_of` (`ids`, `question_id`, or `null` to unlink; the person's ink
needs `allow_foreign`), or `answer_of` on `add_stroke` / `add_text` (an open
question on the same page, else `REFUSED`). Moving an answer does not unlink
it; erasing a question leaves its answers' links, so a new question cannot
take that id while they are there (`REFUSED`: use another id, or `""`).

## Ops you will use

`add_text` (`text_id`, `content` or `blocks`, `x`, `y`, `width`, `height`,
`font_size`), `set_text_content`, `transform_text`, `erase_text`,
`add_stroke` (`stroke_id`, `points` `[[x, y, t, pressure], ...]`, `style`
`{color, width}`; optional `dash` `solid|dashed|dotted|dashdot`, `head_start`/`head_end`
`none|arrow|triangle|dot|bar`, `closed`, `fill`), `move_strokes`,
`set_stroke_style` (`stroke_ids` plus any of `color`, `width`, `dash`, `head_start`,
`head_end`, `closed`, `fill`; fields left out stay; `fill: "none"` clears it; a fill
shows only while `closed`), `erase_stroke`,
`add_image` (an `asset_id` from `POST /api/asset`; no tool uploads one yet), `transform_image`, `erase_image`,
`replace_image_source` (`image_id`, `asset_id`: another picture in the same box, z and lock).
A picture may be PNG, JPEG, GIF, WebP or SVG. An SVG is sanitised when it is stored: script,
event attributes, external references and DOCTYPEs never survive, so draw with plain paths,
groups, `<use href="#id">`, gradients and text; a refusal names what it could not accept.
`add_shape` (`shape_id`, `shape` = `rect | round_rect | ellipse | diamond | pill`,
`x`, `y`, `width`, `height`, `fill`, `stroke`, `stroke_width`, `dash` =
`solid | dashed | dotted | dashdot`, `opacity`, `content` or `blocks` for the
text inside, `font_size`, `text_color`, `align`, `valign`, `auto_grow`),
`set_shape_style` (only the fields you name change; `fill: null` or `stroke:
null` clears that paint), `set_shape_text` (the body and its defaults),
`transform_shape`, `erase_shape`. A shape's text wraps inside its inner
rectangle (the box less 6 px, or the inscribed rectangle of an ellipse or
diamond) and, with `auto_grow` (the default), the host raises the height to
fit it, never lowers it: read `height` back, or the `layout` entry's `inner`,
`lines` and `overflow`, before you place anything below it.

Connectors join two objects with a line that follows them. `add_connector`
(`connector_id`, `start`, `end`, `route` = `straight | elbow`, `color`, `width`,
`dash`, `head_start`, `head_end` (default `arrow`), `opacity`, `label` or
`label_blocks`, `label_size`, `label_color`). An end is bound,
`{"object_id": id, "side": "auto", "anchor": 0.5}` (`side` = `top | right |
bottom | left | center | auto`; `anchor` 0..1 along that side; `auto` faces
the other end), or free, `{"x": .., "y": ..}`. Bind to any object with a box
(shape, text, image, frame, stroke, equation, table), never to a connector or itself; `$k`
works for an object made earlier in the batch, and binding to another actor's
object needs no `allow_foreign` (it does not change that object).
`set_connector_ends` (`connector_id`, `start` and/or `end`),
`set_connector_style` (any style field, `route`, the label; `label: ""` drops
it), `erase_connector`; `move` shifts only free ends. The route is never
stored: the host draws it from the bound boxes, so moving a bound object
moves the line without touching the connector. Read where it runs from the
snapshot's `layout` entry: `points` (the routed polyline), `start_side`,
`end_side`, `label` (its box). Erasing a bound object frees that end where it
was drawn: the erase also changes the connector (it is in the revision's
`touched`), even a locked one or another actor's, without `allow_foreign`.
So a batch that edits a connector read before its target was erased comes
back `STALE`, and so does an erase of a target whose connector changed since
you read it.

Tables hold text in a grid. `add_table` (`table_id`, `x`, `y`, `columns`,
`rows`, `header_rows`, `border_color`, `border_width`, `cell_padding`,
`font_size`, `text_color`, `header_fill`): `columns` is a count or a list of
`{id, width, align}` (`align` = `left | center | right`; width 120 by
default, at least 16), `rows` a count or a list of `{id, cells}` or of bare
lists of cells in column order. A cell is a string or `{content | blocks,
fill}`, with the same `blocks` and runs as a text box (inline math too).
The first `header_rows` rows are drawn bold on `header_fill`. A table
holds at most 10 000 cells (rows x columns; at most 1000 rows and 200
columns): `add_table`, `insert_row` and `insert_column` past that are
refused, so split a bigger dataset into several tables.
Rows and columns have **ids** (`r1`, `c1`, ... when you give none; read
them from `page_get`: `columns[].id`, `rows[].id`, `rows[].cells` by column
id), and every op names a cell by `row_id` and `col_id`, never by position,
so your edit still lands on your row after someone inserts one above it:
`set_cell` (`table_id`, `row_id`, `col_id`, `content` or `blocks`, `fill`;
absent fields stay, `fill: null` clears, `content: ""` empties),
`insert_row` (`table_id`, `row_id`, `before`: the row id it goes in front
of, absent = at the end; `cells` `{col_id: cell}`), `delete_row`,
`insert_column` (`col_id`, `before`, `width`, `align`, `cells` `{row_id:
cell}`), `delete_column`, `set_column` (`col_id`, `width` and/or `align`),
`set_table_style` (any of the style fields and `header_rows`). `row_id: ""`
or `col_id: ""` gets a host-assigned id and `$k` names it later in the
batch, as for objects. The table is never sized by you: a cell wraps at its
column width less the padding and a row is as tall as its tallest cell, so
read `bbox` and the `layout` entry (`col_x`, `row_y`, `row_heights`,
`overflow`) back before placing anything under it. Move, erase, lock,
group, frame and restack a table with the ops on any object; connectors bind
to it and follow it as it grows.
Several writers can work in one table at once. `STALE` is judged on the
parts you wrote, named `<table>/<row>/<col>` (a cell), `<table>/<row>`,
`<table>/<col>`, `<table>/<col>/@` (a column's width and align) and
`<table>/@` (the style): two batches from one read both commit when they
write different cells, add rows or columns, or one resizes a column the
other fills; a batch comes back `STALE` when its cell was written, or its
row or column deleted, or the whole table moved, erased or locked, since you
read. `changed` and `changes_since` list those part ids, and
`page_get(ids=changed)` reads the table they belong to. The lock and
ownership are on the whole table: another actor's table needs the *table*
id in `allow_foreign`, whichever cell you write.

On objects of any kind (`ids`):
- `move` (`ids`, `dx`, `dy`) carries what they hold: a frame's children, the
  rest of a group. `erase` (`ids`; a group id erases its members).
- `reorder` (`ids`, `to`: `front`/`back`/`forward`/`backward`/an index, or
  `above`: an id, `$k` too) restacks the page's one draw order.
- `set_lock` (`ids`, `locked`). A locked object refuses moves, transforms,
  style changes and erases from everyone, you included: unlock first in the
  same batch if the person asked for the change. Restacking and grouping
  still work. A locked frame also keeps its children: erasing one, or taking
  it into another frame, is refused until the frame is unlocked.
  (`set_image_lock` / `set_text_lock` are old aliases.)
- `group` (`group_id`, `ids`; `""` gets an id) and `ungroup` (`ids`: a group
  id dissolves it, an object id leaves its group). Groups do not nest. Joining
  a group that exists touches its members (another actor's need
  `allow_foreign`), and a group id is never an object id.
- `clear_page` erases everything on the page except locked objects and what
  a locked frame holds; you need `allow_foreign` for every other actor's
  object that goes. Prefer `erase` with the ids you mean.
- Frames: `add_frame` (`frame_id`, `x`, `y`, `width`, `height`, `title`,
  `children`), `set_frame` (`title`, `collapsed`, geometry, `add`/`remove`
  children; geometry reshapes the frame only), `erase_frame` (children stay
  unless `children: true`). An object is in one frame at most; to move a
  frame with its contents use `move`. A collapsed frame hides its children.

### Pages

A board has one or more pages, in an order. `pages` lists them: `page_id`,
`name`, how many `objects`, `index` and a `link` (`/#page=<id>`; add
`&obj=<id>` to select an object or `&region=x,y,w,h` to frame a region, and
put the board's address in front) to give the person. `page_get` returns the
same list as `pages`. Every reading tool (`page_get`, `render`, `find`,
`claim`) takes `page`; without it you get `default_page`, which is not
necessarily the page the person is looking at: each device shows its own page,
and nothing you send moves anyone there. Send them the link instead.

- `add_page` (`page_id`, required: at most 64 letters, digits, `_` or `-`,
  starting with a letter or digit, and not `constructor`, `toString` or another
  name every JavaScript object has; `name` (control and bidi characters are
  dropped);
  `position` from 0, absent: the end) adds an empty page with the default
  page's size and background.
- `rename_page` (`page_id`, `name`), `move_page` (`page_id`, `position`).
- `delete_page` (`page_id`) is refused while the page holds anything; with
  `force: true` its objects go with it (you need `allow_foreign` for every
  other actor's object, and a locked one refuses). The last page cannot go.
- An op on a page that does not exist is refused (`INVALID_ARGUMENT`, naming
  the page): add the page first, in the same batch if you like. Every page op
  changes its page as a whole, so a batch on that page read before it is
  `STALE` (`error.pages`). `revert` rolls page ops back like any other: a
  deleted page comes back with its objects, an added one goes (refused when
  someone put something on it since). `restore` changes what is on one page,
  never adds, renames, moves or deletes pages.

### Suggesting a view

To point a person at part of the page, send `add_view_suggestion`
(`suggestion_id`, `x`, `y`, `width`, `height` = the region in page units,
`label` = a short reason, at most 200 characters; the host stamps `created`)
in a normal `apply` batch. It is an object: `page_get` and `find` list it
(`kind: "view_suggestion"`, with `region`, `label`, `dismissed`), so you can see
what you or another agent already suggested before adding one. **It never moves
anyone's view**: the board shows a small chip at the region and an entry in a
"Suggested views" list, and a person's own view goes there only when they click
it. Do not suggest the same region twice; keep labels to the reason ("check the
joint detail"), not instructions. `dismiss_view_suggestion` (`suggestion_id`)
hides it for everyone (`dismissed: false` shows it again); `erase` removes it.
A suggestion is working chrome: it is not in SVG, PNG or PDF exports.

### Measuring: scales and dimensions

A **scale** says how many page px make a metre; a **dimension** measures
between two points and shows the length through a scale, as on a drawing.
The text is derived, never stored: it changes when a bound object moves or is
resized and when a scale changes.

- `add_scale` (`scale_id`; `px_per_m`, or `ref_points` `[[x1, y1], [x2, y2]]`
  with `ref_length` in **metres**: the line between them is that long;
  `image_id` binds it to a picture; `units` `m|cm|mm|ft-in` and `precision`
  0..4 are how lengths show; `bar` shows a small scale bar at `x, y`, by
  default under the picture). Bound to a picture, the scale belongs to it:
  resizing the picture resizes the scale with it, so a length measured on a
  plan stays the same in metres. One scale per picture; erasing the picture
  frees its scale at the value it had (kept within 0.01 to 1e6 px per m).
  `set_scale` changes any field (`image_id: null` unbinds, keeping the value;
  giving `px_per_m` or a new reference line on a bound scale recalibrates at
  the picture's size now; `px_per_m` with `ref_width` and `ref_height` sets it
  at that picture size instead). A picture, like any box, is at least
  0.001 px wide and high.
- `add_dimension` (`dimension_id`; `start`, `end`: each `{object_id, u, v}`,
  the point at fractions `u` (left to right) and `v` (top to bottom) of the
  object's box, or `{x, y}` free; `offset` in px, positive above a dimension
  drawn left to right; `text` overrides the shown text, `<>` in it stands
  for the measurement (`"<> typ."`); `units` `auto|m|cm|mm|ft-in` and
  `precision` (`null`: the scale's); `style` `arrow|tick|dot`; `color`,
  `width`, `text_size`; `scale_id` names the scale to use). A bound point
  follows its object; erasing the object frees the point where it was. A
  point cannot bind to a connector, a scale or a dimension. `set_dimension`
  changes any field (`precision: null`, `scale_id: null` go back to the
  defaults). Move, erase and lock both kinds with the ops on any object.
- **Which scale measures a dimension**: the one it names (`scale_id`); else
  the scale of the picture a point is bound to; else the scale of the topmost
  scaled picture holding both points; else the page scale (one bound to no
  picture, the lowest if several); else none, and the length shows in px.
- Read the measurement from `page_get` / `find`: a dimension lists `text`
  (what it shows), `measured_text`, `length_m`, `length_px`, `points` and the
  `scale_id` that measured it; a scale lists `px_per_m_now` (`x`, `y`: after
  its picture's resize), `bar_label` and its reference line in page
  coordinates.

To measure the beam span on a plan: find the plan's image and its scale in
`page_get`. If it has none, ask the person for a known length, or read one off
the drawing, and `add_scale` with `image_id` and `ref_points` along it. Then
`add_dimension` with both points bound to the plan at the beam's supports
(`u, v` from the support positions in the image's box), and read `text` back.
Do not compute the length yourself and type it into `text`: the dimension
stays right when the plan is moved or rescaled only if you let it measure.

### Math (Typst)

Math is **Typst math**, the text between the dollars of `$ ... $` (not LaTeX),
rendered by the host. `add_equation` (`equation_id`, `source`, `x`, `y`,
`font_size` = 28, `color`; `width`/`height` only to scale it, else the host
sizes it) places a display equation; `set_equation_source` (`equation_id`,
any of `source`, `font_size`, `color`, `x`, `y`, `width`/`height`) changes it,
and a new source without a box takes its natural size. Inside text (a text
box, a shape's body, a table cell), a run `{"text": "<source>", "math": true}` in `blocks`
is inline math: it wraps as one piece and sits on the line's baseline. Use
`blocks` for it: `$...$` in plain `content` (or a `label`) stays literal text,
dollars included (only a person typing in the board's editor gets `$...$`
turned into math). A connector's `label_blocks` take it too. Move, erase, lock, group and frame it like
anything else. Three engineering examples:

| Meaning | Source |
|---|---|
| Flexure check | `M_u <= phi M_n` |
| Simply supported moment | `M_u = frac(w_u L^2, 8)` |
| Bar stiffness matrix | `K = (E A) / L mat(1, -1; -1, 1)` |

Syntax in brief: `_` and `^` for sub/superscripts (`f'_c`, `A_(s,min)`),
`frac(a, b)` or `a / b`, `sqrt(x)`, Greek by name (`phi`, `rho`, `Delta`),
`<=`/`>=`, `sum_(i=1)^n`, `mat(a, b; c, d)` (`;` ends a row),
`"text"` for words. Sources are math only: no `#` code, no `$`, no
comments; a dollar sign is `\$`. Every name of two or more letters must be
a Typst math function, operator or symbol (`frac`, `sin`, `alpha`,
`arrow.r`); anything else is refused, so write words in quotes
(`"total"`, not `total`) and a product of letters with spaces (`E A`, not
`EA`). At most 256 distinct math sources and 100000 characters of math per
op or batch. A source that does not compile is refused (`INVALID_ARGUMENT`,
with Typst's message); without the `[math]` extra every math op is refused
`UNAVAILABLE` and existing math draws as its source text.

Moving a frame or group touches its members, so a batch that edits a member
read before the move comes back `STALE`, and moving another actor's members
needs their ids in `allow_foreign`. Joining or leaving a group changes the
group, so a batch that moves, erases or locks a member read before that is
`STALE` too (the group id is in `changed`). Numbers must be finite: `NaN` and
`Infinity` are refused. An object or group id may not contain `/` (it
names a part of a table, `<table>/<row>`).
`page_id` defaults to `p0` (a page op other than `rename_page` and
`move_page` must name it). The full vocabulary and its JSON Schema are in
`apeSketch/schema/ops.v1.json`.
