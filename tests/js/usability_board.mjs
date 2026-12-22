// Board-side checks for the first usability fixes, run by
// tests/test_usability_board.py under node. Prints one JSON object.

import { pathToFileURL } from "node:url";
import path from "node:path";

const load = (name) => import(pathToFileURL(path.join(process.argv[2], name)).href);
const { splitBlocks } = await load("editordom.js");
const { createSaveAlert, createUndoToast } = await load("savealert.js");
const out = {};

// ------------------------------------------------ just enough DOM

class Node {
  constructor(tagName, text = null) {
    this.tagName = tagName;
    this.text = text;
    this.childNodes = [];
  }
  get textContent() {
    return this.text ?? this.childNodes.map((c) => c.textContent).join("");
  }
  set textContent(value) {
    this.childNodes = [new Node(undefined, value)];
  }
  appendChild(child) {
    this.childNodes.push(child);
    return child;
  }
  replaceChildren(...nodes) {
    this.childNodes = nodes;
  }
  cloneNode(deep) {
    const copy = new Node(this.tagName, this.text);
    if (deep) copy.childNodes = this.childNodes.map((c) => c.cloneNode(true));
    return copy;
  }
  get ownerDocument() {
    return { createElement: (t) => new Node(t.toUpperCase()), createTextNode: (t) => new Node(undefined, t) };
  }
}
const el = (tag, ...kids) => {
  const node = new Node(tag.toUpperCase());
  for (const kid of kids) node.appendChild(typeof kid === "string" ? new Node(undefined, kid) : kid);
  return node;
};
const tags = (node) => (node.tagName ? [node.tagName, ...node.childNodes.flatMap(tags)] : []);
const blocks = (...kids) => splitBlocks(el("div", ...kids)).map((b) => [b.kind, b.depth, b.el.textContent]);

out.lists = {
  // What Chromium's insertUnorderedList leaves: the list inside the paragraph.
  in_paragraph: blocks(el("p", el("ul", el("li", "Alpha"), el("li", "Beta")))),
  top_level: blocks(el("ol", el("li", "One"), el("li", "Two"))),
  text_around: blocks(el("p", "Before", el("ul", el("li", "Item")), "After"), el("p", "Last")),
  nested: blocks(el("ul", el("li", "Outer", el("ul", el("li", "Inner"))), el("li", "Next"))),
  plain: blocks(el("p", "One"), el("p", el("br")), el("div", "Two")),
  empty_item: blocks(el("p", el("ul", el("li", "A"), el("li", el("br"))))),
};
{
  const [only] = splitBlocks(el("div", el("p", el("b", el("ul", el("li", "Bold item"))))));
  out.lists.keeps_style_wrappers = tags(only.el);
}

// ------------------------------------------------ the two messages

{
  const box = el("div");
  box.hidden = true;
  const alert = createSaveAlert({ el: box, copy() {}, reload() {} });
  const seen = [box.hidden];
  alert.raise();
  alert.lost(2);
  alert.raise(); // a second sign of trouble does not reset the count
  seen.push(box.hidden, alert.unsaved, box.textContent.startsWith("Not saving."));
  alert.clear();
  seen.push(box.hidden, alert.on, alert.unsaved);
  out.save_alert = seen;
}
{
  const box = el("div");
  const timers = [];
  const undone = [];
  const toast = createUndoToast({ el: box, setTimer: (fn) => timers.push(fn), clearTimer() {} });
  toast.show('Deleted "Zapata"', () => undone.push("Zapata"));
  const shown = [box.hidden, box.childNodes[0].textContent];
  box.childNodes[1].onclick();
  toast.show("again", () => {});
  timers[1]();
  out.undo_toast = [...shown, undone, box.hidden];
}

console.log(JSON.stringify(out));
