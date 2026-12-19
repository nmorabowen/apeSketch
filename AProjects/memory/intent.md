# Intent

apeSketch is the **shared engineering whiteboard** on which a person
(ink, on a tablet) and one or more agents (through the host) work on one
page: plans to scale, sketches, diagrams, equations, tables, questions
and answers. It is still the ink bridge to agents and the ape* toolchain
([ADR 0016](../adrs/0016-shared-engineering-whiteboard.md)).

## Is

- A shared board: person and agents place, read, move and answer
  anything on the page
- An ink **bridge**: tablet / stylus → Session Document → agents / apeCAD
- Document-first (Python), MIT, same spirit as apeCAD
- Dual agent egress: structured JSON + on-demand image of the same page
- Gate for new features: does the person or the agent need it to say,
  read or answer an engineering idea on the page?

## Is not

- A whiteboard SaaS, or a general whiteboard chasing feature parity
  with Excalidraw / tldraw
- A CAD modeller (that is apeCAD’s spatial intent layer)
- OS-level “phone as Wacom” pointer injection

## Locked ADRs

- [0002](../adrs/0002-ink-bridge-scratchpad.md) — product role, amended by
  [0016](../adrs/0016-shared-engineering-whiteboard.md) — shared engineering whiteboard
- [0003](../adrs/0003-python-document-clients.md) — Python authority
- [0004](../adrs/0004-lan-session-host.md) — LAN Session host
- [0007](../adrs/0007-instance-scoped-host.md) — one host per instance root
- [0009](../adrs/0009-drawing-rules-client-capture.md) — drawing rules (per-client, capture-only)
