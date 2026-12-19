# Coupling

```
Android / desktop clients        agents (MCP: python -m apeSketch.agent)
        │ Ops (LAN WebSocket v0)          │ batches (attach / local)
        ▼                                 ▼
apeSketch Session + Document  ◄───────────┘
        ├── write_agent_bundle / render → agents (JSON + image)
        └── to_apeCAD (later) → apeCAD Document → apeSteel / apeGmsh
```

- **apeCAD**: downstream spatial intent; apeSketch stays pre-geometry ink
  until promote is specified. Shares the ape* envelope; must read `.ape`
  before it is fed apeSketch exports ([ADR 0014](../adrs/0014-single-suffix-ape-extension.md)).
- **Workbench / Habitat**: each work folder launches its own apeSketch
  host (`--root` / `files`+`pictures`). Do not attach by port `9966`
  alone ([ADR 0007](../adrs/0007-instance-scoped-host.md)).
- **apeSteel / apeGmsh**: do not import apeSketch directly in v0; go
  through apeCAD when geometry exists.
- **Agents using a board**: the MCP door ([ADR 0016](../adrs/0016-shared-engineering-whiteboard.md),
  pattern of `apeSection.agent`); several agents may share one board.
- **External whiteboards**: pattern sources only ([ADR 0005](../adrs/0005-own-core-adopt-patterns.md)).
