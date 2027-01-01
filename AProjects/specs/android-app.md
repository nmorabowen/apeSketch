# Spec — Android app

**Status:** Planned (2026-12-23)  
**ADRs:** [0017](../adrs/0017-android-app-tablet-owned-notes.md), 0004, 0010, 0014–0016  
**Replaces:** P4 of [prototype.md](prototype.md)

Take notes with the S Pen away from the desk, then hand them to the PC and its
agents. Target: **Samsung Galaxy Tab S8** with S Pen (owner, 2026-12-23). It
shipped with Android 12, above the Android 10 (API 29) the ink surface needs.
Its screen runs at up to 120 Hz, so one frame is about 8.3 ms.

## Where it stands (2027-01-01)

**Paused in A0, waiting for the owner's verdict.** The trial app works on the
tablet. Its "Smooth ink" brush is on the web board too (PR #28, open), so a
nicer line is no longer a reason to go native: only pen-to-ink lag decides.

1. **Try the web board with the real S Pen** from `feature/smooth-ink`: no jump
   at pen up, a tap leaves a dot, no shift when zoomed in, no pause after a 5 s
   scribble, and whether pointed ends after the partial eraser are acceptable.
   If it feels right, merge PR #28. It was checked in headless Chromium only.
2. **Compare lag:** does Smooth ink in the trial app follow the pen tip closer
   than that board in Chrome?
   - **Closer:** film both, and `androidx.ink`, at 240 fps. Record the lag here,
     merge PR #26, choose the application id (question 2) and start A1.
   - **Same:** record it, close the trial, and plan a wrapper of the web board.
   - **Unsure:** film Smooth ink and Chrome only.
3. **Whichever of #26 and #28 merges second** reconciles the brush:
   `tests/fixtures/brush_cases.json`, `tests/js/brush_cases.mjs` and "Our ink"
   here port the round pen from before #28.
4. **When the trial ends, on the tablet:** uninstall `dev.apesketch.trial`, and
   run `adb shell settings put global stay_on_while_plugged_in 0` (the trial set
   it to 15 to keep the screen on).

To run the trial: `android/README.md`. To show a PC board on the tablet over
USB, start the host on a scratch `--root`, run `adb reverse tcp:<port>
tcp:<port>` for both ports in its `host.json`, and open
`http://localhost:<http_port>/` in Chrome.

The phases run in order, and each stops for review on the real tablet. Ink
comes first because the app has no reason to exist if it does not beat the
browser. Text and shapes come last because they carry the most layout to match
against Python.

| Phase | You can | Host change |
|---|---|---|
| A0 Ink trial | compare native ink with the browser | none |
| A1 Notebook | take notes offline, with backup | none |
| A2 Send to PC | open a note on the PC and give it to an agent | import route |
| A3 PDF and photos | write over a drawing or a site photo | none |
| A4 Live board | join a PC board by QR | object render |
| A5 Text and shapes | type, and draw shapes and connectors | none |

**A1 is the first version worth daily use. A5 completes v1.**

## A0 — Ink trial (go / no-go)

One screen, no saving: front-buffered pen stroke, motion prediction, palm
rejection, and the ported brush.

- Film the same stroke at 240 fps or more on the tablet: the board in Chrome,
  this app, and a sample using `androidx.ink`. Record pen-to-ink lag for each
  in this file, with the tablet's Android version and its screen set to 120 Hz.
- **Go** if native lag is clearly below Chrome's and a page of handwriting
  feels better to the owner. **If not, stop**: ADR 0017 §4–5 loses its reason,
  and wrapping the web board is the cheaper app.
- If `androidx.ink` clearly beats our renderer, reopen ADR 0017 §5.

## A1 — Notebook

- **Library:** folders, titles, thumbnails, search by title, trash.
- **Page:** fixed paper (A4 by default), portrait or landscape; add, reorder
  and delete pages; blank, ruled, grid or dotted paper. The paper pattern is
  the app's own setting, not Document state (as ADR 0009 does for rules).
- **Tools:** pen, fountain, highlighter, colour and width, stroke and partial
  eraser, lasso (move, recolour, delete), undo and redo (ADR 0015).
- **S Pen:** pressure, hover cursor, side button as eraser. Fingers pan and
  zoom; palm rules follow `penguard.js`.
- **Speed:** paint finished strokes into the page off the UI thread. On the
  Tab S8 the A0 trial needs about 2 ms for a real stroke, but 60-70 ms for a
  5 s scribble, and the next stroke waits for it.
- **Storage:** one folder per note: `note.ape`, `assets/`, `source.pdf`.
  Finished strokes go to an append-only journal at once; `note.ape` is
  replaced atomically. A killed app loses at most the stroke in progress.
- **Backup:** automatic copy to a folder the person picks, and share a note as
  `.zip` or PDF. Uninstalling deletes the app's own storage.

**Done when**
- [ ] Files the app wrote load in `Document.from_dict` and save back with no
      stroke, page or style changed (pytest, files in `tests/fixtures/android/`).
- [ ] Brush widths and splines match `ink.js` on a shared fixture.
- [ ] Force-stopping the app mid-page loses no finished stroke.
- [ ] A 50-page note opens and scrolls without visible stutter.
- [ ] A one-hour meeting's notes taken in airplane mode, by the owner.

Check first: the highlighter. Stroke styles are `pen`, `fountain` and `chalk`
today, so a translucent marker needs a Python style change or waits.

## A2 — Send to PC

- Scan the QR the board already shows
  (`http://<host>:<port>/#room=…&token=…&ws=…`). The app reads it as is.
- Upload the pictures (`POST /api/asset`), then the note.
- **New route `POST /api/sessions/import`** `{document, title, source_id,
  source_revision}`: stores the note in the library and **does not** switch
  the active board or drop a file binding. The same `source_id` again updates
  the copy if it is unchanged on the PC, else makes a new one, and the answer
  says which. Token required, like every write.
- The board announces the arrival with an **Open** button.

**Done when**
- [ ] A note with pictures opens on the PC and exports looking the same.
- [ ] Importing while a board or a desktop file is open leaves it untouched.
- [ ] Resending updates; resending after a PC edit makes a second copy.
- [ ] An agent reads the note through `python -m apeSketch.agent`.

## A3 — PDF and photos

- Import a PDF (all or chosen pages). Each page is rendered with Android's
  `PdfRenderer` to a locked picture under the ink, on a page of the same
  proportions, below the 8 MB asset limit.
- Insert a photo from the camera or gallery; move, scale and lock it. Location
  data is removed from photos on import.
- Zoomed in, the app redraws from `source.pdf` so the drawing stays sharp. The
  copy sent to the PC has the picture only.

**Done when**
- [ ] The smallest text on a real A1 structural sheet reads on the tablet.
- [ ] The same sheet is acceptable on the PC. If it is not, tile the page into
      several pictures before considering a PDF kind.

## A4 — Live board

- Join by the same QR: `hello`, snapshot, Ops over the WebSocket, and the same
  refusal and resync rules as `resync.js`.
- Draw, erase, move and undo ink; place pictures; change page; see agents'
  cursors and claims.
- Kinds the app cannot draw are fetched as pictures and refreshed when they
  change. **Host change:** `GET /api/export/png` takes `ids=…` and a
  transparent background, since `region` also draws whatever overlaps. The
  host needs its `[render]` extra; without it the app shows labelled boxes.
- If the connection drops, the board becomes read-only and says so. Saving it
  as a note on the tablet makes a copy. No offline queue (ADR 0017).

**Done when**
- [ ] Tablet, PC browser and an agent work on one page with equal results.
- [ ] Wi-Fi off and on mid-stroke leaves no difference between tablet and PC.
- [ ] A board with every kind shows correctly, in the right draw order.

## A5 — Text and shapes

- Text boxes (bold, italic, lists, size, colour), shapes with text, and
  connectors that stay attached. Same shipped fonts, no kerning.
- Ports of the wrap rule and connector routing, tested against the existing
  `wrap_cases.json`, `shape_cases.json`, `connector_cases.json` and
  `connector_label_cases.json`.

**Done when**
- [ ] Those four fixtures pass on Android.
- [ ] The same box wraps alike on tablet, PC and PDF export.

## Not in v1

Handwriting recognition, tables, equations, dimensions, two-way note sync,
cloud accounts, iPad, phones, Boox, tilt, audio.

## Build and install

- `android/` with Gradle, Kotlin and Compose. JVM tests read fixtures straight
  from `tests/fixtures/`. No CI runs them (AGENTS.md trap 2), so
  `gradlew test` joins the pre-PR commands for changes there.
- Installed over USB with `adb` at first. Google's developer verification
  covers apps installed outside the Play Store and is due to expand worldwide
  in 2027. `adb` stays allowed; sharing an APK with the office may need a
  registered developer.

## Open questions

| # | Question | Needed by |
|---|---|---|
| 1 | Answered 2026-12-23: SM-X700, Android 16, 120 Hz | A0 |
| 2 | Application id: permanent once installed | A1 |
| 3 | The host's token changes at every start, so the QR is scanned again each time. Accept, or remember a paired tablet (a change to ADR 0016 §6)? | A2 |
| 4 | Which host receives notes when several run (one per folder, ADR 0007)? Proposed: the one whose QR was scanned | A2 |
