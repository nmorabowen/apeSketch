# ADR 0013 — Desktop shell: an Electron window per file, a file-bound host

**Status:** Proposed (2026-12-18). Merging this branch accepts it.

## Context

The board runs in a browser tab served by the Session host. To open a
saved sketch, the user starts a host from a terminal with `--load` or uses
the board's open dialog, and the document then lives in the host's session
library, not in the file. That does not feel like a desktop app. The ask
was to open apeSketch files "like a regular app": pick or double-click a
file, get a window, and have the edits land in that file.

Three facts constrain the design:

1. The host holds **one** Document per process, and each instance root
   gets **one** host (ADR 0007). Two open files need two hosts.
2. `--load <path>` reads a file but writes nowhere near it. The first
   autosave creates a new library entry, so the file the user opened never
   changes.
3. Windows matches a file association on the **last** extension only. A
   `.ape.json` file is a `.json` file to Explorer. ADR 0008 made `.ape.json`
   canonical, and becoming the default `.json` handler would take every JSON
   file on the machine.

## Decision

1. **The shell is Electron, in `desktop/`.** It has its own `package.json`.
   It is not part of the Python package, and the PyPI release does not
   change. The window loads the existing board from the local host. No
   board code is forked.
2. **One host process per window, started by the shell.** The command is
   `python -m apeSketch --file <path> --root <userData>/instances/<hash>
   --assets <userData>/assets --port 0 --no-browser --exit-with-stdin`. Each
   file gets its own instance root (ADR 0007 holds). Every window shares one
   asset folder, so an image pasted in one file still resolves when the file
   is opened again.
3. **`--file` binds the host to a file.** The host opens the file, or
   creates it when it is missing. Autosave and the board's Save write the
   document back to that path, with an atomic replace, instead of to the
   library. The title is the file name. Switching to a library session
   from the board (new, load, open) drops the binding, and the library
   behaves as before.
4. **`--exit-with-stdin` ties the host's life to its parent.** When stdin
   closes, the host flushes autosave, clears its stamp and exits. The shell
   closes stdin when a window closes. If the shell crashes, the OS closes
   the pipe and the result is the same. No shutdown route goes on the LAN.
5. **The host still binds `0.0.0.0`.** A tablet can pair with a file
   opened on the desktop through File → Pair a tablet. That is the ink
   bridge (ADR 0002), and the desktop shell does not turn it off.
6. **File association:** apeSketch registers itself in Windows'
   "Open with" list for `.json` (`OpenWithProgids`). It does not register as
   the default handler. On macOS it declares JSON as an *Alternate* type.
   Inside the app, the Open dialog filters on `.ape.json`, and the shell
   checks the `schema` field before it starts a host (ADR 0008 routing).
   apeCAD files get a message, not a crash.
7. **Python is found, not bundled.** The shell uses `APESKETCH_PYTHON`, then
   `python` in `<userData>/config.json`, then the shared venv
   (`%USERPROFILE%\venv\opensees_venv` or `opensees_env`), then `python` on
   `PATH`. When it runs unpacked from a checkout it sets
   `PYTHONPATH=<checkout>/src` (AGENTS.md trap 1).

## Alternatives rejected

| Rejected | Why |
|---|---|
| One host, many Documents keyed by path | Rejected in ADR 0007, and the reasons still hold. |
| Keep `--load` and copy the file into the library | The file the user opened would never change. That is the complaint. |
| Save only on Ctrl+S | The host's model is autosave, and the board has no dirty state to show. A second save model would apply to one client only. |
| Default `.json` handler | It would take over every JSON file on the machine. |
| A new single-suffix extension (e.g. `.apesketch`) | It would reverse ADR 0008. That needs its own ADR if double-click matters more than the shared family suffix. |
| Bundle Python (PyInstaller) in the app | It would duplicate the venv the office already maintains. It can come later if the app goes to people without that venv. |
| Tauri / a native WebView shell | Electron ships the same Chromium the board is tuned on (ADR 0010 benches use Chromium). |
| A `POST /api/shutdown` route | The host listens on the LAN, so any device there could stop it. A stdin pipe can be closed only by the parent. |

## Consequences

- `host/cli.py` gains `--file` and `--exit-with-stdin`. `SessionHttpServer`
  gains `file_path`, and `/api/host` reports it as `file`.
- `Document.save` now writes atomically (a temp file, then `os.replace`).
  That covers the library too.
- Double-click on `.ape.json` in Explorer still opens the default `.json`
  editor. Right-click → Open with → apeSketch works, and so do drag onto the
  window and File → Open. If double-click becomes a requirement, the
  options are a single-suffix extension (amend ADR 0008) or making
  apeSketch the default `.json` handler. Both are the user's call.
- The installer (`npm run dist` in `desktop/`) is unsigned. SmartScreen
  will warn on first run.
