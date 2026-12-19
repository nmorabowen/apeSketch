// apeSketch desktop shell: one window per .ape file (ADR 0013, ADR 0014).
"use strict";

const { app, BrowserWindow, Menu, dialog, ipcMain, screen, shell } = require("electron");
const fs = require("node:fs");
const path = require("node:path");
const { checkDocument, fileKey, setPairing, startHost, stopHost } = require("./host");

const ICON = path.join(__dirname, "resources", "icon.png");
const DEV_SRC = app.isPackaged ? null : path.resolve(__dirname, "..", "src");
const MAX_RECENT = 10;
const IS_MAC = process.platform === "darwin";

// Tests and side-by-side runs keep their instances, assets and recent list
// out of the real profile.
if (process.env.APESKETCH_USER_DATA) {
  app.setPath("userData", path.resolve(process.env.APESKETCH_USER_DATA));
}

/** fileKey -> { win, child, file, port, root, pairWin } */
const boards = new Map();
/** fileKey -> Promise, so a double-click opens one window, not two. */
const opening = new Map();
let startWin = null;
let quitting = false;

// ---------------------------------------------------------------- recent files

function recentPath() {
  return path.join(app.getPath("userData"), "recent.json");
}

function readRecent() {
  try {
    const list = JSON.parse(fs.readFileSync(recentPath(), "utf8"));
    return Array.isArray(list) ? list.filter((p) => typeof p === "string" && fs.existsSync(p)) : [];
  } catch {
    return [];
  }
}

function pushRecent(file) {
  const key = fileKey(file);
  const list = [file, ...readRecent().filter((p) => fileKey(p) !== key)].slice(0, MAX_RECENT);
  try {
    fs.mkdirSync(app.getPath("userData"), { recursive: true });
    fs.writeFileSync(recentPath(), JSON.stringify(list, null, 2));
  } catch {
    // A recent list is a convenience; never block opening a file on it.
  }
  app.addRecentDocument(file);
  buildMenu();
}

// ---------------------------------------------------------------- opening

/** Files passed on the command line (Windows "Open with", `electron . x`). */
function filesFromArgv(argv) {
  const args = argv.slice(app.isPackaged ? 1 : 2);
  return args
    .filter((a) => !a.startsWith("-"))
    .map((a) => path.resolve(a))
    .filter((p) => /\.(ape|json)$/i.test(p));
}

/** New files get the family suffix (ADR 0014): "x" and "x.json" become "x.ape". */
function ensureApeSuffix(file) {
  return /\.ape$/i.test(file) ? file : file.replace(/(\.ape)?(\.json)?$/i, ".ape");
}

async function openFile(file) {
  const abs = path.resolve(file);
  const key = fileKey(abs);
  const live = boards.get(key);
  if (live) {
    if (live.win.isMinimized()) live.win.restore();
    live.win.focus();
    return;
  }
  if (opening.has(key)) return opening.get(key);
  const job = openNewBoard(abs, key).finally(() => opening.delete(key));
  opening.set(key, job);
  return job;
}

async function openNewBoard(abs, key) {
  const problem = checkDocument(abs);
  if (problem) {
    dialog.showErrorBox("apeSketch cannot open this file", `${abs}\n\n${problem}`);
    return;
  }
  let host;
  try {
    host = await startHost(abs, { userData: app.getPath("userData"), devSrc: DEV_SRC });
  } catch (err) {
    dialog.showErrorBox(
      "apeSketch host did not start",
      `${err.message}\n\nThe desktop app runs the board with Python. Set APESKETCH_PYTHON, ` +
        `or "python" in ${path.join(app.getPath("userData"), "config.json")}, ` +
        "to a Python that has apeSketch installed.",
    );
    return;
  }
  const win = createBoardWindow(abs, host.port);
  const board = { win, child: host.child, file: abs, port: host.port, root: host.root, pairWin: null };
  boards.set(key, board);
  host.child.on("exit", (code) => {
    if (!quitting && boards.get(key) === board && !win.isDestroyed()) {
      dialog.showErrorBox(
        "apeSketch host stopped",
        `The host for ${path.basename(abs)} exited (code ${code}). Edits up to the last autosave are in the file.`,
      );
      win.destroy();
    }
  });
  win.on("closed", () => {
    if (boards.get(key) === board) boards.delete(key);
    stopHost(host.child);
    buildMenu();
  });
  pushRecent(abs);
  if (startWin && !startWin.isDestroyed()) startWin.close();
}

function createBoardWindow(file, port) {
  const origin = `http://127.0.0.1:${port}`;
  const win = new BrowserWindow({
    width: 1440,
    height: 920,
    title: `${path.basename(file)} — apeSketch`,
    icon: ICON,
    backgroundColor: "#f4f0e6",
    autoHideMenuBar: false,
    webPreferences: { contextIsolation: true, sandbox: true },
  });
  // The window title names the file, not the board's page title.
  win.on("page-title-updated", (ev) => ev.preventDefault());
  win.setRepresentedFilename?.(file);
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (url.startsWith(origin)) return { action: "allow" };
    shell.openExternal(url);
    return { action: "deny" };
  });
  win.webContents.on("will-navigate", (ev, url) => {
    if (!url.startsWith(origin)) {
      ev.preventDefault();
      shell.openExternal(url);
    }
  });
  // The board binds Ctrl+O to its own importer, which would move the
  // sketch into the session library. In the app, Ctrl+O opens a file in a
  // new window. On macOS the menu takes Cmd+O first, so skip it there.
  win.webContents.on("before-input-event", (ev, input) => {
    if (IS_MAC || input.type !== "keyDown") return;
    if (input.control && !input.alt && !input.shift && input.key.toLowerCase() === "o") {
      ev.preventDefault();
      showOpenDialog();
    }
  });
  win.loadURL(`${origin}/`);
  return win;
}

function focusedBoard() {
  const win = BrowserWindow.getFocusedWindow();
  for (const board of boards.values()) if (board.win === win || board.pairWin === win) return board;
  return null;
}

async function showOpenDialog() {
  const parent = BrowserWindow.getFocusedWindow() ?? undefined;
  const res = await dialog.showOpenDialog(parent, {
    title: "Open sketch",
    properties: ["openFile", "multiSelections"],
    filters: [
      { name: "apeSketch documents", extensions: ["ape", "ape.json", "apesketch.json"] },
      { name: "JSON", extensions: ["json"] },
    ],
  });
  if (res.canceled) return;
  for (const file of res.filePaths) await openFile(file);
}

async function showNewDialog() {
  const parent = BrowserWindow.getFocusedWindow() ?? undefined;
  const res = await dialog.showSaveDialog(parent, {
    title: "New sketch",
    defaultPath: path.join(app.getPath("documents"), "Untitled.ape"),
    filters: [{ name: "apeSketch documents", extensions: ["ape"] }],
    properties: ["createDirectory", "showOverwriteConfirmation"],
  });
  if (res.canceled || !res.filePath) return;
  const file = ensureApeSuffix(res.filePath);
  const live = boards.get(fileKey(file));
  if (live) {
    dialog.showErrorBox("File is open", `${file} is already open in apeSketch.`);
    live.win.focus();
    return;
  }
  // The save dialog already confirmed any overwrite: start from blank.
  try {
    fs.rmSync(file, { force: true });
  } catch (err) {
    dialog.showErrorBox("apeSketch cannot write there", `${file}\n\n${err.message}`);
    return;
  }
  await openFile(file);
}

/**
 * File → Pair a Tablet: turn pairing on for this window's host (it listens on
 * loopback only until then; ADR 0016 decision 6), then show its QR code.
 * Pairing stays on when the pair window closes, so the tablet stays joined;
 * File → Stop Pairing (or the page's Stop pairing button) ends it.
 */
async function openPairWindow() {
  const board = focusedBoard();
  if (!board) return;
  try {
    await setPairing(board, true);
  } catch (err) {
    dialog.showErrorBox("apeSketch cannot pair", `${err.message}`);
    return;
  }
  if (board.pairWin && !board.pairWin.isDestroyed()) {
    board.pairWin.reload();
    board.pairWin.focus();
    return;
  }
  // The pair page is about 840 px tall; give it that much content height so the
  // QR and the buttons show without scrolling, but stay within the work area.
  const workArea = screen.getDisplayMatching(board.win.getBounds()).workArea;
  const pair = new BrowserWindow({
    width: 520,
    height: Math.min(860, workArea.height - 40),
    useContentSize: true,
    parent: board.win,
    title: `Pair a tablet — ${path.basename(board.file)}`,
    icon: ICON,
    backgroundColor: "#f4f0e6",
    autoHideMenuBar: true,
    webPreferences: { contextIsolation: true, sandbox: true },
  });
  pair.on("page-title-updated", (ev) => ev.preventDefault());
  pair.on("closed", () => {
    if (board.pairWin === pair) board.pairWin = null;
  });
  board.pairWin = pair;
  pair.loadURL(`http://127.0.0.1:${board.port}/pair`);
}

async function stopPairing() {
  const board = focusedBoard();
  if (!board) return;
  try {
    await setPairing(board, false);
  } catch (err) {
    dialog.showErrorBox("apeSketch cannot stop pairing", `${err.message}`);
    return;
  }
  // Not a reload: the pair page turns pairing on when it opens.
  if (board.pairWin && !board.pairWin.isDestroyed()) board.pairWin.close();
}

// ---------------------------------------------------------------- start window

function showStartWindow() {
  if (startWin && !startWin.isDestroyed()) {
    startWin.focus();
    return;
  }
  startWin = new BrowserWindow({
    width: 560,
    height: 600,
    resizable: false,
    title: "apeSketch",
    icon: ICON,
    backgroundColor: "#f4f0e6",
    autoHideMenuBar: true,
    webPreferences: {
      contextIsolation: true,
      sandbox: true,
      preload: path.join(__dirname, "preload.js"),
    },
  });
  startWin.on("closed", () => {
    startWin = null;
  });
  startWin.loadFile(path.join(__dirname, "start.html"));
}

ipcMain.handle("start:recent", () => readRecent());
ipcMain.handle("start:open", () => showOpenDialog());
ipcMain.handle("start:new", () => showNewDialog());
ipcMain.handle("start:openPath", (_ev, file) => {
  // Only files the app itself listed: the start page cannot open arbitrary paths.
  if (typeof file !== "string") return;
  if (!readRecent().some((p) => fileKey(p) === fileKey(file))) return;
  return openFile(file);
});

// ---------------------------------------------------------------- menu

function buildMenu() {
  const recent = readRecent();
  const template = [
    ...(IS_MAC ? [{ role: "appMenu" }] : []),
    {
      label: "&File",
      submenu: [
        { label: "New Sketch…", accelerator: "CmdOrCtrl+N", click: () => showNewDialog() },
        // Ctrl+O is caught in before-input-event on Windows/Linux (see
        // createBoardWindow), so the menu only shows it there.
        {
          label: "Open…",
          accelerator: "CmdOrCtrl+O",
          registerAccelerator: IS_MAC,
          click: () => showOpenDialog(),
        },
        {
          label: "Open Recent",
          enabled: recent.length > 0,
          submenu: recent.length
            ? recent.map((file) => ({ label: file, click: () => openFile(file) }))
            : [{ label: "(none)", enabled: false }],
        },
        { type: "separator" },
        { label: "Pair a Tablet…", enabled: true, click: () => openPairWindow() },
        { label: "Stop Pairing", enabled: true, click: () => stopPairing() },
        {
          label: IS_MAC ? "Reveal in Finder" : "Show in Folder",
          click: () => {
            const board = focusedBoard();
            if (board) shell.showItemInFolder(board.file);
          },
        },
        { type: "separator" },
        { label: "Close Window", accelerator: "CmdOrCtrl+W", role: "close" },
        ...(IS_MAC ? [] : [{ label: "Exit", role: "quit" }]),
      ],
    },
    // Text tools need copy/paste on macOS; undo is the board's own (Cmd+Z
    // must reach the page), so it is not in this menu.
    ...(IS_MAC
      ? [{ label: "Edit", submenu: [{ role: "cut" }, { role: "copy" }, { role: "paste" }, { role: "selectAll" }] }]
      : []),
    {
      label: "&View",
      // No zoom roles: Ctrl +/-/0 are the board's camera zoom.
      submenu: [
        { role: "reload" },
        { role: "toggleDevTools" },
        { type: "separator" },
        { role: "togglefullscreen" },
      ],
    },
    {
      label: "&Help",
      submenu: [
        {
          label: "apeSketch on GitHub",
          click: () => shell.openExternal("https://github.com/nmorabowen/apeSketch"),
        },
      ],
    },
  ];
  Menu.setApplicationMenu(Menu.buildFromTemplate(template));
}

// ---------------------------------------------------------------- lifecycle

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", (_ev, argv) => {
    const files = filesFromArgv(argv);
    if (files.length) files.forEach((f) => openFile(f));
    else if (boards.size === 0) showStartWindow();
    else [...boards.values()].at(-1).win.focus();
  });

  // macOS: Finder "Open With" and dock drops. May fire before "ready".
  const earlyFiles = [];
  app.on("open-file", (ev, file) => {
    ev.preventDefault();
    if (app.isReady()) openFile(file);
    else earlyFiles.push(file);
  });

  app.whenReady().then(async () => {
    buildMenu();
    const files = [...earlyFiles, ...filesFromArgv(process.argv)];
    if (files.length) {
      for (const f of files) await openFile(f);
      if (boards.size === 0) showStartWindow();
    } else {
      showStartWindow();
    }
    app.on("activate", () => {
      if (BrowserWindow.getAllWindows().length === 0) showStartWindow();
    });
  });

  app.on("window-all-closed", () => {
    if (!IS_MAC) app.quit();
  });

  // Let every host save and exit before the app does.
  app.on("before-quit", (ev) => {
    if (quitting) return;
    const children = [...boards.values()].map((b) => b.child);
    if (children.length === 0) return;
    ev.preventDefault();
    quitting = true;
    Promise.all(children.map((c) => stopHost(c))).finally(() => app.quit());
  });
}
