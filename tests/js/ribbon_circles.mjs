// The smooth brush's circles as the board computes them (ribbon.js), run by
// tests/test_ribbon.py under node. Strokes in on stdin, circles out as JSON.

import { readFileSync } from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const { ribbonCircles } = await import(pathToFileURL(path.join(process.argv[2], "ribbon.js")).href);
const strokes = JSON.parse(readFileSync(0, "utf8"));
console.log(JSON.stringify(strokes.map(({ points, width }) => Array.from(ribbonCircles(points, width)))));
