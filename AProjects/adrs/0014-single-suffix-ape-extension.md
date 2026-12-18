# ADR 0014 — Single-suffix `.ape` extension, so ape* files open on double-click

**Status:** Proposed (2026-12-18). Merging this ADR accepts it.
**Amends:** [0008](0008-ape-json-substrate.md) decisions 1 and 4: the suffix
changes, the envelope does not.
**Amends:** [0013](0013-desktop-shell-file-bound-host.md) decision 6: the file
association.

**Suffix chosen by the owner (2026-12-18): `.ape`.** The owner chose it
knowing that it collides with Monkey's Audio (see "Alternatives rejected").

## Context

ADR 0008 made `.ape.json` the family suffix for ape* documents, with the
product chosen by the `schema` field. ADR 0013 then added a desktop app and
found the gap: **Windows and macOS associate files by the last extension
only.** To Explorer and Finder a `.ape.json` file is a `.json` file. So
double-click opens the default JSON editor, and the only way into apeSketch
is Open with or the app's own Open dialog. Linux (shared-mime-info) can match
`*.ape.json`. The two desktops the office uses cannot.

There are only two ways to get double-click:

1. Make apeSketch the default handler for every `.json` file on the machine.
2. Give ape* documents a suffix whose last part is theirs.

The first takes over package manifests, configs and data files, and ADR 0013
already rejected it. This ADR takes the second, and keeps everything else
ADR 0008 decided: one family suffix, routing by `schema`, the same JSON
envelope.

## Decision

1. **`.ape` is the canonical family suffix.** The file content does not
   change. It is the same UTF-8 JSON envelope (`schema`, `units`,
   `revision`, `ops` or a snapshot), written indented as today. Only the
   name changes. Routing stays by `schema` (ADR 0008 decision 2).
2. **Read everything, write `.ape`.** Open dialogs, `--load`, `--file`,
   `/api/sessions/open` and `title_from_filename` accept `.ape`, `.ape.json`,
   `.apesketch.json` and `.json`. New files and exports are written as `.ape`.
3. **Never rename a user's file.** A file-bound host (`--file`, ADR 0013)
   keeps saving to the path it was given, so an existing `Bridge.ape.json`
   stays `Bridge.ape.json`. Renaming is the user's choice, in Explorer.
4. **The session library migrates on save.** The document inside a library
   folder becomes `document.ape`. `SessionStore` reads `document.ape`, then
   `document.ape.json`, then `document.apesketch.json`. The next save writes
   `document.ape` and removes the old file, the same way the ADR 0008
   migration worked.
5. **Exports keep `application/json`.** `/api/export/json` still sends
   `Content-Type: application/json`, because the content is JSON. Only the
   `Content-Disposition` filename ends in `.ape`.
6. **The desktop app owns `.ape`.** The installer registers the
   `apeSketch.Document` ProgID as the **default** handler for `.ape`, with
   the apeSketch icon, and keeps the "Open with" entry for `.json` from
   ADR 0013. On macOS the app exports a UTI, `com.ape-ingenieria.ape-document`,
   that conforms to `public.json`, with `LSHandlerRank` `Owner`. On Linux
   the MIME type is `application/vnd.ape+json`, with glob `*.ape`. The
   desktop app still routes by `schema`: an apeSketch document opens, and
   any other product gets a message that names the product.
7. **One constant, one place.** `substrate.APE_FILE_EXTENSION` becomes
   `".ape"`. `".ape.json"` moves to a `LEGACY_APE_JSON_EXTENSION` constant
   next to `LEGACY_SKETCH_EXTENSION`. Every reader goes through one tuple of
   readable suffixes, so a fifth suffix would be a one-line change.

## Alternatives rejected

| Rejected | Why |
|---|---|
| Keep `.ape.json` and live with Open with | Double-click is what "open it like a regular app" means. ADR 0013 already shipped everything else. |
| Default `.json` handler | It takes over every JSON file on the machine. ADR 0013 rejected it too. |
| `.apesketch` (one suffix per product) | It reverses ADR 0008's single family suffix. Every new ape* product would need its own file type and installer entry, and Workbench could no longer route by `schema` alone. |
| **`.apedoc`** | **The runner-up.** It has no known collision. It is also longer, and it says "document" where `.ape` already says "ape* file". The owner chose `.ape` over it. If the collision below ever costs more than expected, switching to `.apedoc` changes the suffix only. Every other part of this ADR stays the same. |
| `.ape` without noting the collision | **`.ape` is Monkey's Audio**, a lossless audio format. foobar2000, VLC and Monkey's Audio itself register it. On a machine where one of them already owns `.ape`, our installer takes it over. If the audio player is installed later, it takes `.ape` back and double-click plays "audio". Search engines and generic file-type sites describe `.ape` as audio. The owner accepted that for the office's engineering workstations (2026-12-18). |
| Rename existing `.ape.json` files on open | Silently renaming a user's file breaks their links, scripts and shortcuts to it. |
| A binary or zip container now | It is a separate decision (ADR 0008 deferred it). This ADR changes the name only, so files stay diff-friendly and readable by agents. |

## Consequences

- **Code:** `substrate.py` (constants, `title_from_filename`, `export_filename`);
  `session_store.py` (the read order and migration in decision 4);
  `board.html` (the `accept` list and the Open file tooltip); `cli.py` help
  text; `desktop/` (Open and New dialog filters, `ensureApeSuffix`,
  `filesFromArgv` accepting `.ape`, the `installer.nsh` default
  association, and the macOS and Linux file-type declarations in
  `package.json`); `.gitignore` adds `*.ape`. Tests: the `test_substrate.py`
  expectations change, and new cases cover reading all four suffixes and
  migrating the library on save.
- **Editors lose JSON highlighting** for `.ape` until told otherwise. The
  README documents the VS Code setting `"files.associations": {"*.ape": "json"}`.
  Git diffs do not change, because the content is still text JSON.
- **apeCAD** shares the envelope (`AProjects/memory/coupling.md`). It must
  read `.ape` before apeSketch writes `.ape` exports that someone feeds into
  it. Until it does, those files need renaming to `.ape.json` by hand. This
  ADR asks apeCAD to adopt `.ape` the next time its open dialog is touched,
  as ADR 0008 asked for `.ape.json`.
- **One owner per machine.** The first ape* desktop app installed owns the
  `.ape` association. When a second product (apeCAD) gets a desktop app, a
  small shared launcher that reads `schema` and hands the file to the right
  app is needed. That launcher is its own ADR when the second app exists,
  not before.
- **Docs:** the earlier ADRs keep saying `.ape.json` (ADRs are append-only),
  and so does `specs/prototype.md`, which records the P0 prototype as built.
  `AGENTS.md`, `README.md`, `desktop/README.md`, `memory/coupling.md` and the
  board-feature guide move to `.ape`. The public `docs/` site does not name
  a suffix today.
