/**
 * The two messages that must not be missed: "not saving" and "deleted, undo".
 *
 * The status line is shared by every hint, so a lost connection written there
 * is gone at the next tool change. These have their own places on the page.
 */

function button(doc, label, onclick) {
  const el = doc.createElement("button");
  el.type = "button";
  el.textContent = label;
  el.onclick = onclick;
  return el;
}

/**
 * "Not saving": shown from the first sign that the host no longer takes this
 * board's work, until a snapshot puts the board back in step with the host.
 *
 * @param {object} deps
 * @param {HTMLElement} deps.el
 * @param {() => void} deps.copy    download what is on the board
 * @param {() => void} deps.reload  load the page again
 */
export function createSaveAlert({ el, copy, reload }) {
  let on = false;
  let unsaved = 0;

  return {
    get on() {
      return on;
    },
    /** Work done since the alert that only this screen holds. */
    get unsaved() {
      return unsaved;
    },
    /** `ops` were made and may never reach the host. */
    lost(ops = 1) {
      unsaved += ops;
    },
    raise() {
      if (on) return;
      on = true;
      const doc = el.ownerDocument;
      const text = doc.createElement("span");
      const strong = doc.createElement("strong");
      strong.textContent = "Not saving. ";
      text.appendChild(strong);
      text.appendChild(
        doc.createTextNode(
          "This board lost its connection to apeSketch. Anything you draw now is only on this screen."
        )
      );
      el.replaceChildren(
        text,
        button(doc, "Download a copy", copy),
        button(doc, "Reload the board", reload)
      );
      el.hidden = false;
    },
    clear() {
      on = false;
      unsaved = 0;
      el.hidden = true;
    },
  };
}

/** One message with an Undo button, gone after `ms` or once it is used. */
export function createUndoToast({ el, ms = 15000, setTimer = setTimeout, clearTimer = clearTimeout }) {
  let timer = null;

  function hide() {
    if (timer !== null) clearTimer(timer);
    timer = null;
    el.hidden = true;
  }

  return {
    hide,
    show(message, undo) {
      hide();
      const doc = el.ownerDocument;
      const text = doc.createElement("span");
      text.textContent = message;
      el.replaceChildren(
        text,
        button(doc, "Undo", () => {
          hide();
          undo();
        })
      );
      el.hidden = false;
      timer = setTimer(hide, ms);
    },
  };
}
