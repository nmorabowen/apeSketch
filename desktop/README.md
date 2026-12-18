# apeSketch desktop

An Electron shell that opens `.ape` sketches like a regular app: one
window per file, and every edit saves back to that file. The design is in
[ADR 0013](../AProjects/adrs/0013-desktop-shell-file-bound-host.md); the
`.ape` suffix is [ADR 0014](../AProjects/adrs/0014-single-suffix-ape-extension.md).

The window is the normal board. Behind it the shell starts the Python host
with `--file <path> --exit-with-stdin`, so the board edits the file directly
rather than a copy in the session library. A tablet can still pair with it
(File → Pair a Tablet…).

## Pairing a tablet

The host listens on `127.0.0.1` only ([ADR 0016](../AProjects/adrs/0016-shared-engineering-whiteboard.md),
decision 6, which amends ADR 0013 decision 5). **File → Pair a Tablet…**
turns pairing on for that window's host: the shell reads the agent token
from the host's `host.json` (readable by your user only) and calls
`POST /api/pair/start`, so the host also listens on this machine's LAN
address, on the same ports when they are free there. The pair window then
shows the QR code; the URL in it carries the room token, so only a device
that scanned it can write.

Pairing stays on when you close the pair window, so the tablet stays
joined. **File → Stop Pairing** (or the page's Stop pairing button) closes
the LAN listener and drops the tablet. Closing the board window stops the
host, and pairing with it.

## Run from the checkout

```powershell
cd desktop
npm install
npm start                       # start window: New / Open / Recent
npx electron . "C:\path\to\Bridge notes.ape"
```

Unpacked from a checkout, the shell sets `PYTHONPATH` to this tree's `src/`,
so it runs your code and not the venv's editable install (AGENTS.md trap 1).

## Build the installer

```powershell
cd desktop
npm run dist        # dist\apeSketch Setup 0.1.0.exe (NSIS, unsigned)
npm run dist:dir    # dist\win-unpacked\apeSketch.exe, no installer
```

The installed app does **not** bundle Python. It looks for one in this order:

1. `APESKETCH_PYTHON` (path to `python.exe`)
2. `"python"` in `%APPDATA%\apeSketch\config.json`
3. `%USERPROFILE%\venv\opensees_venv`
4. `python` on `PATH`

That Python needs an apeSketch version that has `--file` (this branch, or
the first release after it).

## Opening files

| How | Works |
|---|---|
| Double-click an `.ape` file in Explorer (after install) | Yes: the installer makes apeSketch the default for `.ape` |
| File → Open… / Ctrl+O, the start window, Open Recent | Yes |
| `apeSketch.exe <file>` from a terminal or a shortcut | Yes |
| A legacy `.ape.json` file | Right-click → Open with → apeSketch, or File → Open. Double-click opens the default JSON editor, because Windows associates on the last extension only. |

New sketches are saved as `.ape`. An `.ape.json` file you open keeps its
name: apeSketch saves back to it and never renames it (ADR 0014 decision 3).
Rename it to `.ape` yourself to get double-click.

`.ape` is also Monkey's Audio. If an audio player that claims `.ape` is
installed after apeSketch, it takes double-click back. Settings → Apps →
Default apps → `.ape` returns it to apeSketch.

Opening a file that is already open focuses its window. An apeCAD file, or
any file whose `schema` is not `apeSketch.document.v1` or `.v0`, gets a
message instead of a window (ADR 0008 routing; v1 is ADR 0016's schema).

## Things to know

- **Autosave writes to your file.** It runs 0.8 s after the last change, the
  same as the library. Undo is the board's undo.
- **Board → Sessions → New / Load / Open leaves the file.** The window then
  edits a library session, as in the browser. Reopen the file from File →
  Open.
- Ctrl+O belongs to the shell, not the board's importer. Ctrl +/−/0 stay the
  board's zoom, so the View menu has no zoom items.
- Per-window host roots live under `%APPDATA%\apeSketch\instances\`. Pasted
  images live in the shared `%APPDATA%\apeSketch\assets\`, so they resolve
  in any file opened on this machine. A file moved to another machine
  carries image ids, not image bytes. That is the same as the library today.
- `APESKETCH_USER_DATA=<dir>` moves all of that elsewhere. Use it for tests.
