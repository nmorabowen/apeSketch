# ADR 0015 — Per-device undo and redo, built from inverse ops

**Status:** Proposed (2026-12-18). Merging this ADR accepts it.

## Context

The board had one "undo" button and no redo. The button erased `lastStrokeId`,
a single stroke id that `board.js` overwrote whenever *any* client drew. So it
could erase a stroke drawn on the tablet, it worked once, and it did nothing
for a move, a recolour, an erase, an image, a text edit or a cleared page.
There was no Ctrl+Z.

The board is shared: a desktop and a tablet write to one Session (ADR 0003),
and only the Session writes the Document. Any undo has to fit that.

Every op the board sends already has an inverse that the Document accepts:

| Op the board sent | Inverse, built from the board's copy of the page first |
|---|---|
| `begin_stroke`, `add_stroke` | `erase_stroke` |
| `append_points`, `end_stroke` | none (the `begin_stroke` inverse covers the stroke) |
| `erase_stroke` | `add_stroke` with the stroke's points, style, author and layer |
| `replace_stroke_points` | `replace_stroke_points` with the old points (`add_stroke` if it deleted the stroke) |
| `move_strokes` | `move_strokes` by `-dx, -dy` |
| `set_stroke_style` | `set_stroke_style` back to each stroke's old colour and width |
| `add_image` / `erase_image` | `erase_image` / `add_image` (+ `set_image_lock` if it was locked) |
| `transform_image`, `set_image_lock` | the same op with the old values |
| `add_text` / `erase_text` | `erase_text` / `add_text` with its blocks (+ `set_text_lock`) |
| `set_text_content`, `set_text_style`, `transform_text`, `set_text_lock` | the same op with the old values |
| `clear_page` | `add_stroke`, `add_image`, `add_text` for everything that was on the page |
| `set_background` | `set_background` with the old colour |

## Decision

1. **Undo is per device.** Each board undoes the actions *it* sent, not the
   tablet's or another tab's. This is how shared whiteboards behave, and it
   is the only rule that doesn't let one person's Ctrl+Z remove another
   person's ink.
2. **Undo and redo send ordinary ops.** Before the board applies an op it
   computes the op's inverse from its own copy of the page and records it.
   Undo sends the recorded inverses; redo sends the inverses of those. The
   Session and every other client see normal ops. No op kind is added and the
   server does not change.
3. **The history lives in the client, never in the Document.** It is
   per-device state, like the camera (ADR 0006), the rules (ADR 0009) and the
   splines (ADR 0010). It is lost on reload, and it is cleared whenever the
   board receives a snapshot (new session, open, reconnect), because the ids
   it holds may no longer exist.
4. **One user action is one undo step.** Ops sent in one call, or in one
   synchronous run of code, form one step: a selection move, a partial erase,
   a delete. A drag of the whole-stroke eraser is one step, from its first
   erase until it flushes. A stroke is one step.
5. **An inverse that no longer applies is skipped.** If another client erased
   or locked the object since, the board drops that op before sending it,
   using the same checks the Document makes. The Session applies a batch op
   by op and stops at the first error (`Session.apply_many_dicts`), so
   sending an op that fails would also drop the ops after it.
6. **Controls.** A redo button sits beside undo. Ctrl+Z (Cmd+Z) undoes;
   Ctrl+Shift+Z and Ctrl+Y redo. In the text editor the browser's own text
   undo still applies. The history keeps the last 200 steps.

The code is `src/apeSketch/host/static/history.js`, a plain script like
`selection.js` (ADR 0011, "Growth rules" item 4). `board.js` records in
`sendOp`, `sendOps` and `queueSyncOp`.

## Alternatives rejected

| Alternative | Why not |
|---|---|
| Undo by reverting the Document to an earlier revision | Global: it removes everyone's work since that revision, including the tablet's. |
| An `undo` op that the Session resolves | Puts per-device history in the Document, which ADRs 0006, 0009 and 0010 rejected for per-device state. Needs a new op and a server change for nothing the client can't do. |
| Keep "erase the last stroke" and add redo for it | Covers only strokes, and `lastStrokeId` follows other clients' strokes too. |
| Replay the recorded forward ops for redo | `begin_stroke` + many `append_points` + `end_stroke` is fragile to replay. Inverting the undo ops gives one `add_stroke`. |

## Consequences

- Undoing an erase re-adds the object at the **top** of its z-order:
  `add_stroke`, `add_image` and `add_text` append. Restoring the exact order
  would need a z-order op, which no one has asked for.
- An undone step that another client has since changed may only partly apply
  (decision 5). The board says so in its status line.
- Every undo and redo is an ordinary revision in the Document and in its op
  log, so an agent reading the log sees the erase and the re-add, not an
  "undo".
- The recording cost on the ink path is one branch per `append_points`, which
  has no inverse. Gates: ADR 0010.

## Found while building

- **A selection move moved strokes twice on the tab that dragged.** The drag
  moves the board's copy as the pointer moves, then `commitSelectionMove`
  sends `move_strokes`, which is relative, and `sendOps` applied it to that
  copy again. The Document and every other tab were right; the dragging tab
  showed the strokes twice as far until reload, and its erasers and
  selections aimed at the wrong place. `commitSelectionMove` now puts the
  strokes back to the gesture's start before sending. Images and texts were
  never affected: their ops carry absolute boxes.
- In several places the board wrote new values into its copy before sending
  the op (text style, the text editor's content and height, resizes, drags).
  An inverse read at send time would restore the new values. Those paths now
  either let `sendOp` apply the values, or pass `undo` built from the state
  the gesture saved when it started.
