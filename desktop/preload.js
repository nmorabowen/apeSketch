// Start window bridge: the only calls start.html may make.
"use strict";

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("apeSketch", {
  recent: () => ipcRenderer.invoke("start:recent"),
  open: () => ipcRenderer.invoke("start:open"),
  newSketch: () => ipcRenderer.invoke("start:new"),
  openPath: (file) => ipcRenderer.invoke("start:openPath", file),
});
