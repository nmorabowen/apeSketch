---
name: apesketch-board
description: >
  How to work on an apeSketch board as an agent, beside a person drawing on a
  tablet and other agents: through the MCP server `python -m apeSketch.agent`
  (tools session_list/open/new/save/rename, page_get, render, apply, find,
  changes_since, wait_for_change, measure, claim, release, reattach). Use it to
  read a board, place text, ink and pictures without overlap, answer the
  person, wait for their ink, and handle STALE, REFUSED and DETACHED. Not for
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
     later op in the same batch names op k's object as `"$k"`.
   - Your claims on that page end when the batch commits.
4. **Look.** `render` (fit `content`, `region` or `object`) and check the
   picture: nothing clipped, nothing on top of something else, text readable.
   `pixel_to_page` maps a pixel back to page coordinates. Then `page_get`
   again: any text with `overflow: true` is clipped on the board; fix its
   height (or width) in the next batch.

## When the answer is not ok

| Code | Meaning | Do |
|---|---|---|
| `STALE` | Someone changed what your batch touches since `base_revision`. `error.changed` names the ids, `error.pages` whole pages | `page_get(ids=changed)` only, re-plan around them, apply again on the new revision. **At most 3 retries**, backing off a moment each time; then stop and report what kept changing |
| `REFUSED` with `foreign` | Those ids are another actor's | Leave them. Change one only when the person asked, naming it in `allow_foreign` and saying why in `note` |
| `REFUSED` | Local mode while a host holds the board; another's claim; a credential refused | Read the message. Local mode: restart the server so it attaches |
| `DETACHED` | The host stopped or restarted; your actor died with it | `reattach` (a new actor), then read again before writing. Never write blind |
| `INVALID_ARGUMENT` | Your call or an op is wrong; `error.index` names the op | Fix it. Nothing was applied |
| `UNAVAILABLE` | Renderer missing, or a save failed | Report it |

## Working beside people and agents

- **Never erase, move or edit someone else's object** (the person's ink
  above all) unless asked. `allow_foreign` is per id and deliberate.
- **Claims show, they do not block.** Avoid regions others claim; the person
  may still draw over yours. A claim lasts until your batch on that page
  commits, `release`, or `ttl` (default 120 s, at most 600).
- **Wait, do not poll.** `wait_for_change(rev, timeout<=60)` returns when the
  revision moves; then `changes_since(rev)` tells who touched what
  (`authors`, `touched`, each revision's `note`). If `complete` is false,
  read the page again.
- Write a `note` on every batch: the person sees it in history.
- Same `idempotency_key` twice applies once: reuse it only to retry the very
  same batch after a lost answer (one is generated when you send none).

## Ops you will use

`add_text` (`text_id`, `content` or `blocks`, `x`, `y`, `width`, `height`,
`font_size`), `set_text_content`, `transform_text`, `erase_text`,
`add_stroke` (`stroke_id`, `points` `[[x, y, t, pressure], ...]`, `style`
`{color, width}`), `move_strokes`, `set_stroke_style`, `erase_stroke`,
`add_image` (an `asset_id` from `POST /api/asset`; no tool uploads one yet), `transform_image`, `erase_image`.

On objects of any kind (`ids`):
- `move` (`ids`, `dx`, `dy`) carries what they hold: a frame's children, the
  rest of a group. `erase` (`ids`; a group id erases its members).
- `reorder` (`ids`, `to`: `front`/`back`/`forward`/`backward`/an index, or
  `above`: an id) restacks the page's one draw order.
- `set_lock` (`ids`, `locked`). A locked object refuses moves, transforms,
  style changes and erases from everyone, you included: unlock first in the
  same batch if the person asked for the change. Restacking and grouping
  still work. (`set_image_lock` / `set_text_lock` are old aliases.)
- `group` (`group_id`, `ids`; `""` gets an id) and `ungroup` (`ids`: a group
  id dissolves it, an object id leaves its group). Groups do not nest.
- Frames: `add_frame` (`frame_id`, `x`, `y`, `width`, `height`, `title`,
  `children`), `set_frame` (`title`, `collapsed`, geometry, `add`/`remove`
  children; geometry reshapes the frame only), `erase_frame` (children stay
  unless `children: true`). An object is in one frame at most; to move a
  frame with its contents use `move`. A collapsed frame hides its children.

Moving a frame or group touches its members, so a batch that edits a member
read before the move comes back `STALE`, and moving another actor's members
needs their ids in `allow_foreign`.
`page_id` defaults to `p0`. The full vocabulary and its JSON Schema are in
`apeSketch/schema/ops.v1.json`.
