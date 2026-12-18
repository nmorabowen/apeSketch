# apeSketch desktop

An Electron shell that opens `.ape.json` sketches like a regular app: one
window per file, and every edit saves back to that file. The design is in
[ADR 0013](../AProjects/adrs/0013-desktop-shell-file-bound-host.md).

The window is the normal board. Behind it the shell starts the Python host
with `--file <path> --exit-with-stdin`, so the board edits the file directly
rather than a copy in the session library. A tablet can still pair with it
(File → Pair a Tablet…).

## Run from the checkout

```powershell
cd desktop
npm install
npm start                       # start window: New / Open / Recent
npx electron . "C:\path\to\Bridge notes.ape.json"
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
3. `%USERPROFILE%\venv\opensees_venv` or `opensees_env`
4. `python` on `PATH`

That Python needs an apeSketch version that has `--file` (this branch, or
the first release after it).

## Opening files

| How | Works |
|---|---|
| File → Open… / Ctrl+O, the start window, Open Recent | Yes |
| Explorer: right-click → Open with → apeSketch (after install) | Yes |
| `apeSketch.exe <file>` from a terminal or a shortcut | Yes |
| Double-click a `.ape.json` in Explorer | No: Windows sees `.json` and opens the default JSON editor |

Double-click is the one gap. Windows matches file associations on the last
extension only, and becoming the default `.json` handler would take over
every JSON file. ADR 0013, "Consequences", lists the ways out.

Opening a file that is already open focuses its window. An apeCAD file, or
any `.json` whose `schema` is not `apeSketch.document.v0`, gets a message
instead of a window (ADR 0008 routing).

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
