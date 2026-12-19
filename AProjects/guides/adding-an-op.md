# Adding an op

The op vocabulary grows one class at a time; nothing central is
edited (ADR 0011). Checklist:

1. **Pick the domain module** in `src/apeSketch/ops/`: `stroke.py`,
   `image.py`, `text.py`, or `page.py`. A genuinely new domain (e.g.
   shapes) gets a new module there.
2. **Write the op class**: frozen slotted dataclass with
   - `kind: ClassVar[str] = "<snake_case_wire_name>"`
   - `footprint: ClassVar[Footprint] = Footprint(...)`: the field that
     holds the id the op creates (`creates=`), the fields that hold the
     ids it edits or erases (`targets=`), or `whole_page=True`. Batches
     use it to assign ids, to decide what is stale and to keep an agent
     off objects it did not create; `register` refuses a class without
     one. `pen=True` is for live pen ops only: they are never refused
     as stale.
     An op that changes an object only *in part* (a table's cell, row
     or column) names the object in `within=` and the parts with
     `expand` / `reads` / `assigns=`: `adding-an-object-kind.md`, "Parts
     of an object".
   - `@register` decorator (from `ops._base`)
   - `__post_init__` validation (use `require_id`, raise
     `DocumentError`). Every number goes through `apeSketch.limits`
     (`limits.field(name, value)` picks the bound from the wire field name;
     `coord`, `size`, `font_size` name it): finite, inside `COORD_MAX` /
     `SIZE_MAX` / `FONT_SIZE_MAX` / `WIRE_NUMBER_MAX`, and never a bare
     `float(value)` (a JSON integer past a float's range raises
     `OverflowError`). A new numeric field name needs its row in
     `limits.COORD_KEYS` / `SIZE_KEYS` / `FONT_KEYS`, or it gets the generous
     default; `op_from_dict` already refuses any number out of range by its
     field name, before your class runs
   - `to_dict(self)` returning the wire payload (include `"op":
     self.kind` and `page_id`)
   - `@classmethod from_payload(cls, data, page_id)` parsing the wire
     dict (use `require_str`, `points_from_raw`, `blocks_tuple`).
3. **Export it** from `ops/__init__.py`: import, add to the `Op`
   union and `__all__`.
4. **Handle it**: either add a method to `document.py` named exactly
   `_<kind>` — the naming convention is the dispatch — or, for an op
   that changes one page, give the op class `apply(self, page)`, which
   `Document` calls when it has no `_<kind>` (new object kinds keep their
   ops' behaviour with the ops this way; `adding-an-object-kind.md`).
   Don't name an op kind after an existing private Document
   attribute/method (`ops`, `pages`, `ensure_page`, ...).
5. **Tests**:
   - add a sample instance to `SAMPLES` in `tests/test_ops.py`
     (the registry-coverage test fails until you do);
   - add a case to `EVERY_OP` in `tests/test_batch.py` (same kind of
     coverage test): it proves a batch holding the op commits whole or
     not at all. `Page.copy` (`types.py`) copies every registered kind
     through its own `copy`, which is how a batch stays atomic;
   - add behavior tests for the Document handler in the matching
     `tests/test_*.py`;
   - add the op's numeric fields to `_cases` in `tests/test_limits.py`: a
     number past its bound, and a huge integer, must each be a refusal;
   - add a batch using the op to `SCENARIOS` in `tests/revkit.py` (a
     coverage test fails until you do): it proves the revision records
     name every object the op changes and that `revert_batch` puts the
     page back (ADR 0016 A2). Rollback reads the records, so an op needs
     no inverse of its own on the host, but the records only watch what
     the footprint names: an object the op changes without naming it is
     not rolled back.
     The boards need nothing for it: a rollback reaches them as the objects
     in their new state (`revert.rollback_patch`, applied by
     `static/rollback.js`), never as the inverse of your op, and never as a
     snapshot.
6. **Client**: mirror the op in its kind's board module
   (`static/kinds/<kind>.js`, `ops`), give it an undo inverse there
   (`undo.invert`, `undo.applicable`; ADR 0015), and emit it where the
   tool commits in `board.js`. Page ops (`clear_page`, `set_background`)
   stay in `board.js` `applyLocalOp` and `history.js`. Update `AProjects/memory/glossary.md`
   if the op introduces a new concept.
7. **Exports**: if the op changes what a page *looks like*, the kind's
   `svg` / `pdf` drawing in `apeSketch/kinds/<kind>.py` shows it.

Run: `ruff check src tests` and `pytest` (see
`guides/python-env.md` for the venv).
