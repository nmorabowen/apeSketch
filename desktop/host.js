// Starts and stops the Python Session host behind one window (ADR 0013).
"use strict";

const { spawn } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const SCHEMA_ID = "apeSketch.document.v0";
const READY_TIMEOUT_MS = 30000;
const EXIT_GRACE_MS = 5000;

/** Case-insensitive on Windows and macOS, as their file systems are. */
function fileKey(filePath) {
  const abs = path.resolve(filePath);
  return process.platform === "linux" ? abs : abs.toLowerCase();
}

function readConfig(userData) {
  try {
    return JSON.parse(fs.readFileSync(path.join(userData, "config.json"), "utf8"));
  } catch {
    return {};
  }
}

/** The Python that runs the host. Order is in ADR 0013, decision 7. */
function findPython(userData) {
  const fromEnv = process.env.APESKETCH_PYTHON;
  if (fromEnv && fs.existsSync(fromEnv)) return fromEnv;
  const fromConfig = readConfig(userData).python;
  if (typeof fromConfig === "string" && fs.existsSync(fromConfig)) return fromConfig;
  const home = os.homedir();
  const venvs = ["opensees_venv", "opensees_env"];
  for (const name of venvs) {
    const candidate =
      process.platform === "win32"
        ? path.join(home, "venv", name, "Scripts", "python.exe")
        : path.join(home, "venv", name, "bin", "python");
    if (fs.existsSync(candidate)) return candidate;
  }
  return process.platform === "win32" ? "python" : "python3";
}

/**
 * Check a file before a host opens it. Routing is by `schema` (ADR 0008),
 * so an apeCAD file gets a message instead of a host traceback.
 * Returns null when the file may open, or a reason it may not.
 */
function checkDocument(filePath) {
  if (!fs.existsSync(filePath)) return null; // the host creates it
  let parsed;
  try {
    parsed = JSON.parse(fs.readFileSync(filePath, "utf8"));
  } catch (err) {
    return `It is not a readable JSON file (${err.message}).`;
  }
  if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
    return "It is JSON, but not an ape* document.";
  }
  const schema = parsed.schema;
  if (schema === undefined || schema === SCHEMA_ID) return null;
  if (typeof schema === "string") {
    const product = schema.split(".")[0];
    return `It is an ${product} document (${schema}), not an apeSketch sketch.`;
  }
  return "Its schema field is not a string.";
}

/**
 * Start a file-bound host. Resolves with { child, port } once both the HTTP
 * and WebSocket ports are bound, so the board connects on first load.
 */
function startHost(filePath, { userData, devSrc }) {
  const abs = path.resolve(filePath);
  const hash = crypto.createHash("sha1").update(fileKey(abs)).digest("hex").slice(0, 16);
  const root = path.join(userData, "instances", hash);
  const assets = path.join(userData, "assets");
  const python = findPython(userData);
  const args = [
    "-m", "apeSketch",
    "--file", abs,
    "--root", root,
    "--assets", assets,
    "--port", "0",
    "--no-browser",
    "--exit-with-stdin",
  ];
  const env = { ...process.env, PYTHONUNBUFFERED: "1", PYTHONIOENCODING: "utf-8" };
  if (devSrc) {
    // Unpacked from a checkout: run this tree, not the venv's editable
    // install of the main checkout (AGENTS.md trap 1).
    env.PYTHONPATH = env.PYTHONPATH ? `${devSrc}${path.delimiter}${env.PYTHONPATH}` : devSrc;
  }

  return new Promise((resolve, reject) => {
    let child;
    try {
      child = spawn(python, args, { env, windowsHide: true, stdio: ["pipe", "pipe", "pipe"] });
    } catch (err) {
      reject(new Error(`Could not start ${python}: ${err.message}`));
      return;
    }
    let output = "";
    let port = null;
    let settled = false;
    const finish = (err) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      if (err) {
        stopHost(child);
        reject(err);
      } else {
        resolve({ child, port, python });
      }
    };
    const timer = setTimeout(
      () => finish(new Error(`The host did not start within ${READY_TIMEOUT_MS / 1000} s.\n\n${output}`)),
      READY_TIMEOUT_MS,
    );
    let pending = "";
    child.stdout.setEncoding("utf8");
    child.stdout.on("data", (chunk) => {
      output += chunk;
      pending += chunk;
      const lines = pending.split(/\r?\n/);
      pending = lines.pop();
      for (const line of lines) {
        const board = line.match(/^apeSketch (board|attach)\s+http:\/\/[^:/]+:(\d+)\//);
        if (board && port === null) port = Number(board[2]);
        // A fresh host is ready once its WebSocket is bound; an attach has
        // no ws line, and its host is already up.
        if (port !== null && (/^apeSketch ws\s/.test(line) || (board && board[1] === "attach"))) {
          finish(null);
        }
      }
    });
    child.stderr.setEncoding("utf8");
    child.stderr.on("data", (chunk) => {
      output += chunk;
    });
    child.on("error", (err) => {
      finish(new Error(`Could not start ${python}: ${err.message}`));
    });
    child.on("exit", (code) => {
      finish(new Error(`The host exited (code ${code}) before it was ready.\n\n${output}`));
    });
  });
}

/**
 * Close the host's stdin: it saves, clears its stamp and exits
 * (--exit-with-stdin). Force-kill only if it has not gone in EXIT_GRACE_MS.
 * Resolves when the process is gone.
 */
function stopHost(child) {
  return new Promise((resolve) => {
    if (!child || child.exitCode !== null || child.signalCode !== null) {
      resolve();
      return;
    }
    const timer = setTimeout(() => {
      child.kill();
    }, EXIT_GRACE_MS);
    child.once("exit", () => {
      clearTimeout(timer);
      resolve();
    });
    try {
      child.stdin.end();
    } catch {
      child.kill();
    }
  });
}

module.exports = { checkDocument, fileKey, findPython, startHost, stopHost, SCHEMA_ID };
