// The board side of spec item 14 (questions), run by tests/test_questions.py:
// the kind modules and history.js as in the browser, against the stand-in
// kind services of board_harness.mjs. Reads {cases: {name: [op, ...]}} on
// stdin; prints, per case, what each stroke and text box answers, the
// recognised text, the questions, and the page after undoing every step.
//   node question_board.mjs <static dir> < cases.json
import path from "node:path";
import { pathToFileURL } from "node:url";
import { loadBoard } from "./board_harness.mjs";

const staticDir = path.resolve(process.argv[2]);
const harness = await loadBoard(staticDir);
const answers = await import(pathToFileURL(path.join(staticDir, "kinds", "answers.js")).href);
const questionMod = await import(pathToFileURL(path.join(staticDir, "kinds", "question.js")).href);

let raw = "";
for await (const chunk of process.stdin) raw += chunk;
const { cases } = JSON.parse(raw);

function state(page) {
  const links = {};
  const read = {};
  for (const coll of ["strokes", "texts"]) {
    for (const [id, obj] of Object.entries(page[coll] || {})) {
      links[id] = obj.answer_of == null ? null : obj.answer_of;
      if (coll === "strokes" && obj.recognised_text != null) read[id] = obj.recognised_text;
    }
  }
  const questions = {};
  for (const [id, q] of Object.entries(page.questions || {})) {
    questions[id] = {
      box: [q.x, q.y, q.width, q.height, q.prompt_height],
      status: q.status,
      content: q.content,
      answers: answers.answerIds(page, id),
      label: questionMod.cardLabel(q, answers.answerIds(page, id).length),
    };
  }
  return { links, read, questions, z: page.z_order.slice() };
}

const out = {};
for (const [name, steps] of Object.entries(cases)) {
  const { page, send, history } = harness.board();
  // One user action per step (a list of ops), as board.js sendOps.
  for (const step of steps) await send(Array.isArray(step) ? step : [step]);
  const after = state(page);
  for (let i = 0; i < steps.length; i++) {
    history.undo();
    await null;
  }
  out[name] = { after, undone: state(page) };
}
out.probe = {};
{
  const { page, apply } = harness.board();
  apply({ op: "add_question", question_id: "q", x: 0, y: 0, width: 300, height: 240, prompt_height: 40, page_id: "p0" });
  out.probe.inZone = answers.typedAnswer(page, 200, 100, 400, 40);
  out.probe.nearEdge = answers.typedAnswer(page, 280, 100, 400, 40);
  out.probe.outside = answers.typedAnswer(page, 200, 20, 400, 40);
  const may = (kind, x, y) => answers.clickMayType(page, kind, x, y);
  out.probe.clicks = {
    mouse: may("mouse", 200, 100),
    pen: may("pen", 200, 100),
    touch: may("touch", 200, 100),
    band: may("mouse", 200, 20),
  };
  page.questions.q.status = "answered";
  out.probe.clicks.closed = may("mouse", 200, 100);
  page.questions.q.status = "open";
  const hit = questionMod.default.hit;
  const q = page.questions.q;
  out.probe.hits = {
    band: hit(q, 150, 20, 0),
    zoneInside: hit(q, 150, 140, 0),
    border: hit(q, 1, 140, 0),
  };
}
process.stdout.write(JSON.stringify(out));
