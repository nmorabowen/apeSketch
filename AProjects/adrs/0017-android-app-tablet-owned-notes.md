# ADR 0017 — Native Android app: the tablet owns its notes

**Status:** Proposed (2026-12-23). Merging this ADR accepts it.  
**Amends:** [0003](0003-python-document-clients.md) §2–3 (who may own a
Document), [0010](0010-ink-quality-tier.md) (starts Tier C on Android).  
**Plan:** [specs/android-app.md](../specs/android-app.md) (Planned)

## Context

The tablet reaches apeSketch through a browser paired to a PC. That serves a
shared board at the desk. It does not serve note taking, which mostly happens
in meetings and on site, where no host is running: ADR 0003 gives every
Document to the PC's Python session, so a note taken away from the PC has
nowhere to live.

ADR 0003 rejected "Android owns the canonical board; PC only mirrors" and
"dual independent documents with eventual merge". Both rejections are about
**one board with two owners**. A private note that only the tablet edits has
one owner, so neither reason applies to it.

On 2026-12-23 the owner chose: notes owned by the tablet, a Kotlin app with
native ink, a Samsung Galaxy Tab with S Pen as the target, and a first
version that also sends notes to the PC, joins live boards, annotates PDFs
and photos, and edits text and shapes.

What the code does today, checked for this ADR:

- `Document.from_dict` loads a v1 file that has no `history` or `records`,
  with any page size. It **drops unknown fields silently** and **refuses an
  unknown object kind**.
- `POST /api/sessions/open` stores a document **and makes it the active
  board** for every client, dropping a desktop window's file binding.
- Pictures are not inside the `.ape` file. They are assets beside it, at most
  8 MB each, and a raster's id is the hash of its bytes.
- The pairing token is made anew each time a host starts.

## Decision

1. **Every document has exactly one owner.**
   - A **note** is created on the tablet and owned by it. It works with no
     network and no PC.
   - A **board** is owned by a Python `SketchSession`, as ADR 0003 says. When
     the app joins one it is a client that emits Ops.
   - The app never merges the two.
2. **Sending a note to a PC makes a copy**, which the PC owns from then on.
   Sending again updates that copy only if nobody has changed it there;
   otherwise it makes a second copy. To work together on one page, the person
   joins the copy as a live board.
3. **Python still defines the format.** A note is an
   `apeSketch.document.v1` file (`.ape`, ADR 0014) limited to what the
   published schema and `Document` accept. The app adds no private fields and
   no kinds; anything new enters through Python first. Python tests load files
   the app wrote.
4. **Kotlin, in `android/`**, with its own Gradle build, as `desktop/` has its
   own `package.json`. It is not part of the PyPI package.
5. **The ink is our own brush model on Android's low-latency surface.** The
   width and spline rules of `brush.js` and `ink.js` are ported and drawn with
   `androidx.graphics` front-buffered rendering (Android 10, API 29, or
   later). Shared fixtures keep both ports equal, so a stroke looks the same
   on the tablet, the PC and in the export.
6. **The app draws natively only the kinds it can edit**, in this order: ink
   and pictures, then text, shapes and connectors. On a live board every other
   kind (tables, equations, dimensions, questions) is a picture rendered by
   the host, not editable in the app.
7. **A PDF page becomes a locked picture on a note page** of the same
   proportions. The note keeps the source PDF beside it. The Document gains no
   PDF kind.

## Alternatives rejected

| Rejected | Why |
|---|---|
| PC owns every note; the tablet queues ops offline | A note started away from the desk has no session to queue for, and replaying a long queue onto a changed board is the merge ADR 0003 refused. |
| Two-way sync of a note between tablet and PC | Two owners of one document. A copy plus live join covers sending and co-editing without a merge. |
| WebView around the existing board | Every feature at once, but the pen feels as it does in Chrome, and offline use still needs a document engine off the PC. |
| Python on the tablet (Chaquopy or similar) | Keeps one Document implementation, but puts a Python runtime and its native wheels under an ink app for the sake of a small op subset. |
| `androidx.ink` brushes (1.0.0 stable) | Mature, but its own brush model: strokes would look different on the PC. Its latency is still the yardstick in phase A0. |
| Store tilt from the S Pen now | `Document` drops it on load. It needs a Python format change first, and ADR 0010 asks for a client that uses it. |

## Consequences

- There is now a second writer of `.ape` files, and a second implementation
  of the ops for ink, pictures, text, shapes and connectors. Shared fixtures
  are the only thing holding them to Python, so a kind is not done on Android
  until its fixture test runs there.
- Changing `brush.js`, the wrap rule or connector routing now has a third
  place to change.
- The host needs two additions: store a sent note **without** activating it,
  and render chosen objects alone. The spec has both.
- Android blocks plain `http` and `ws` by default, and the host offers nothing
  else (ADR 0004). The app must allow cleartext, and must itself refuse any
  address that is not on a private network.
- Notes on the tablet are the only copy until sent or backed up. Backup is
  part of the first usable phase, not a later one.
- On acceptance, `memory/intent.md`, `memory/coupling.md` and the glossary's
  **Client** and **Document** rows follow this ADR.
