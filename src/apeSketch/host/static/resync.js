/**
 * Keeping the board in step with the host after a refusal.
 *
 * The board applies every op it sends to its own copy at once, and the host
 * broadcasts an applied op to every client but its sender. So when the host
 * refuses an op (or a whole `ops` batch, which is all or none), the sender's
 * copy is ahead of the Document and nothing would ever bring it back. On a
 * refusal the board says why and reloads: it reopens its WebSocket, whose
 * first message is a snapshot taken together with the subscription (ADR 0016
 * §9), so no revision is missed or applied twice. What the person does while
 * it reloads is held, then applied to the fresh snapshot and sent.
 *
 * Kept apart from board.js so the state machine runs under node
 * (tests/js/review_fixes.mjs).
 *
 * @param {object} host
 * @param {() => void} host.reload            drop the connection and ask for a snapshot
 * @param {(op: object) => void} host.applyLocal  apply one op to the board's copy
 * @param {(ops: object[]) => void} host.send     send ops to the host (each on its own)
 * @param {(text: string) => void} host.status
 */
export function createResync(host) {
  let reloading = false;
  let held = [];
  // Ops this board sent since its copy last matched the host (a snapshot).
  // A refusal with none of ours in flight (a refused hello, say) changes
  // nothing here, so it is shown and not acted on: no reload loop.
  let sent = 0;

  return {
    get reloading() {
      return reloading;
    },

    /** The board sent `count` ops. */
    sent(count = 1) {
      sent += count;
    },

    /** Hold `ops` while reloading (true) instead of sending them now (false). */
    hold(ops) {
      if (!reloading) return false;
      held.push(...ops);
      return true;
    },

    /** The host refused something this board sent: say why, then reload. */
    refused(msg) {
      const why = (msg && (msg.message || msg.error)) || "refused";
      if (reloading) return false;
      if (!sent) {
        host.status(`host: ${why}`);
        return false;
      }
      reloading = true;
      held = [];
      host.status(`refused by the host: ${why} · reloading the board`);
      host.reload();
      return true;
    },

    /** A snapshot replaced the board's copy: send what was held meanwhile. */
    snapshot() {
      sent = 0;
      if (!reloading) return;
      reloading = false;
      const ops = held;
      held = [];
      for (const op of ops) host.applyLocal(op);
      if (ops.length) {
        sent += ops.length;
        host.send(ops);
      }
    },

    /** The reload could not get a snapshot: stop holding, send what was held. */
    failed() {
      if (!reloading) return;
      reloading = false;
      const ops = held;
      held = [];
      if (ops.length) {
        sent += ops.length;
        host.send(ops);
      }
    },
  };
}

export default createResync;
