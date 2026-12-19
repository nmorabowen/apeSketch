"""Before and after records of each revision, saved with the board (ADR 0016 A2, spec 2.0).

Every revision but live ink records each object it created, edited or erased,
before and after. A stroke drawn live is recorded once, by its ``end_stroke``.
The newest records are saved in the file, bounded by count and size, in a
stable form; an older revision keeps its log entry and loses its records.
"""

from __future__ import annotations

import copy
import json
import logging
from pathlib import Path
from typing import Any

import pytest

from apeSketch import history, mathrender
from apeSketch.document import Document
from apeSketch.history import ObjectRecord, RevisionRecords
from apeSketch.ops import (
    REGISTRY,
    AddStroke,
    AppendPoints,
    BeginStroke,
    ClearPage,
    EndStroke,
    EraseStroke,
    op_from_dict,
)
from apeSketch.revert import same_state
from apeSketch.schema import DOCUMENT_SCHEMA, all_schemas, load_schema
from apeSketch.types import InkPoint
from revkit import HUMAN, PTS, SCENARIOS, A, board, stroke, text

INK = (InkPoint(1.0, 2.0, 0.0, 0.5), InkPoint(30.0, 40.0, 16.0, 0.5))


def _records(doc: Document, rev: int | None = None) -> RevisionRecords:
    found = doc.revision_records(doc.revision if rev is None else rev)
    assert found is not None
    return found


def _record(doc: Document, obj_id: str, rev: int | None = None) -> ObjectRecord:
    found = _records(doc, rev).get("p0", obj_id)
    assert found is not None, obj_id
    return found


def _draw(doc: Document, stroke_id: str, chunks: int = 3) -> int:
    """A stroke drawn live: begin, ``chunks`` appends, end. Returns the end's revision."""
    doc.apply(BeginStroke(stroke_id=stroke_id, author=HUMAN))
    for _ in range(chunks):
        doc.apply(AppendPoints(stroke_id=stroke_id, points=INK))
    doc.apply(EndStroke(stroke_id=stroke_id))
    return doc.revision


# ---------------------------------------------------------------- what is recorded


def test_a_created_object_has_no_before_and_its_after() -> None:
    doc = Document()
    doc.apply(op_from_dict(text("t1", "hello")))
    record = _record(doc, "t1")
    assert record.before is None and record.above is None
    assert record.after is not None and record.after.to_dict() == doc.page().texts["t1"].to_dict()
    # A private copy: changing the page later does not change the record.
    doc.apply(op_from_dict({"op": "set_text_content", "text_id": "t1", "content": "bye"}))
    assert _record(doc, "t1", 1).after.to_dict()["content"] == "hello"  # type: ignore[union-attr]


def test_an_edited_object_has_both_states() -> None:
    doc = board()
    was = doc.page().texts["t1"].to_dict()
    doc.apply(op_from_dict({"op": "set_text_content", "text_id": "t1", "content": "changed"}))
    record = _record(doc, "t1")
    assert record.before is not None and record.before.to_dict() == was
    assert record.after is not None and record.after.to_dict()["content"] == "changed"
    assert record.moved is False
    assert list(_records(doc).objects["p0"]) == ["t1"]


def test_an_erased_object_has_its_before_and_where_it_sat() -> None:
    doc = board()
    was = doc.page().strokes["s2"].to_dict()
    doc.apply(EraseStroke(stroke_id="s2"))
    record = _record(doc, "s2")
    assert record.after is None
    assert record.before is not None and record.before.to_dict() == was
    assert record.above == "s1"  # the stroke it sat directly above
    doc.apply(EraseStroke(stroke_id="s1"))
    assert _record(doc, "s1").above is None  # the bottom of the stack


def test_append_points_records_nothing_and_the_stroke_is_recorded_once_at_its_end() -> None:
    doc = Document()
    end = _draw(doc, "s1", chunks=5)
    assert end == 7
    for rev in range(1, 7):  # begin_stroke and every append_points
        assert doc.revision_records(rev) is None
    assert [r.rev for r in doc.recorded_revisions()] == [7]
    record = _record(doc, "s1", 7)
    assert record.before is None  # made by the revision that ended it
    after = record.after
    assert after is not None and after.to_dict() == doc.page().strokes["s1"].to_dict()
    assert after.to_dict()["open"] is False and len(after.to_dict()["points"]) == 10  # type: ignore[arg-type]


def test_ending_a_stroke_that_is_not_open_records_no_new_stroke() -> None:
    doc = Document()
    doc.apply(AddStroke(stroke_id="s1", points=INK, author=HUMAN))
    doc.apply(EndStroke(stroke_id="s1"))
    assert _records(doc).objects == {}  # nothing changed: rolling it back must not erase s1


def test_live_ink_in_a_batch_is_recorded_when_it_ends_there() -> None:
    doc = Document()
    begin: dict[str, Any] = {"op": "begin_stroke", "stroke_id": "s1", "author": HUMAN}
    points: dict[str, Any] = {"op": "append_points", "stroke_id": "s1", "points": PTS}
    open_only = doc.apply_batch([begin, points])
    assert doc.revision_records(open_only.rev) is None  # still live ink
    ended = doc.apply_batch([points, {"op": "end_stroke", "stroke_id": "s1"}])
    record = _record(doc, "s1", ended.rev)
    assert record.before is None and record.after is not None
    assert len(record.after.to_dict()["points"]) == 6  # type: ignore[arg-type]


def test_clear_page_records_every_object_it_removed_and_none_it_kept() -> None:
    doc = board()
    doc.apply(op_from_dict({"op": "set_text_lock", "text_id": "t1", "locked": True}))
    before = {obj.id: obj.to_dict() for obj in doc.page().objects()}
    doc.apply(ClearPage())
    records = _records(doc).objects["p0"]
    assert set(records) == set(before) - {"t1"}
    for obj_id, record in records.items():
        assert record.after is None
        assert record.before is not None and record.before.to_dict() == before[obj_id]
    assert doc.page().z_order == ["t1"]


def test_a_batch_records_each_object_once_first_before_and_last_after() -> None:
    doc = board()
    was = doc.page().texts["t1"].to_dict()
    result = doc.apply_batch(
        [
            {"op": "set_text_content", "text_id": "t1", "content": "one"},
            {"op": "set_text_content", "text_id": "t1", "content": "two"},
            text("", "made here", 300),
            {"op": "erase_stroke", "stroke_id": "s1"},
        ],
        author=A,
        allow_foreign=["t1", "s1"],
    )
    records = _records(doc).objects["p0"]
    assert set(records) == {"t1", result.ids[2], "s1"}
    assert records["t1"].before.to_dict() == was  # type: ignore[union-attr]
    assert records["t1"].after.to_dict()["content"] == "two"  # type: ignore[union-attr]
    assert records[result.ids[2]].before is None
    assert records["s1"].after is None


def test_an_object_made_and_erased_in_one_batch_leaves_no_record() -> None:
    doc = board()
    doc.apply_batch(SCENARIOS["made_and_gone_in_one_batch"])
    assert list(_records(doc).objects["p0"]) == ["t1"]


def test_a_table_part_edit_records_the_table_and_journals_the_part() -> None:
    doc = board()
    doc.apply_batch(SCENARIOS["set_cell"])
    assert doc.changes_since(1).revisions[-1].touched == {"p0": ("tb/r2/c2",)}
    record = _record(doc, "tb")
    assert record.before.to_dict()["rows"][1]["cells"]["c2"] != (  # type: ignore[index,union-attr]
        record.after.to_dict()["rows"][1]["cells"]["c2"]  # type: ignore[index,union-attr]
    )


def test_what_changes_with_an_erase_is_recorded_too() -> None:
    doc = board()
    doc.apply_batch(SCENARIOS["erase_shape_bound_and_held"])
    records = _records(doc).objects["p0"]
    # The shape, the connector whose end it freed, and the frame that held it.
    assert set(records) == {"sh1", "k1", "f1"}
    assert "sh1" in records["f1"].before.to_dict()["children"]  # type: ignore[operator,union-attr]
    assert "sh1" not in records["f1"].after.to_dict()["children"]  # type: ignore[operator,union-attr]


def test_a_background_change_is_recorded_per_page() -> None:
    doc = board()
    was = doc.page().background
    doc.apply_batch(SCENARIOS["set_background"])
    records = _records(doc)
    assert records.backgrounds == {"p0": (was, "#1f2a24")} and records.objects == {}


def test_restacking_marks_what_moved_and_nothing_else() -> None:
    doc = board()
    order = list(doc.page().z_order)
    doc.apply_batch(SCENARIOS["reorder_front"])  # s1 and t1 to the front
    records = _records(doc).objects["p0"]
    assert set(records) == {"s1", "t1"}
    assert records["s1"].moved and records["t1"].moved
    assert records["s1"].above is None
    assert records["t1"].above == order[order.index("t1") - 1]
    # An edit that restacks nothing marks nothing as moved.
    doc.apply(op_from_dict({"op": "set_text_content", "text_id": "t1", "content": "x"}))
    assert _record(doc, "t1").moved is False


@pytest.mark.parametrize(
    ("name", "single"),
    [(name, single) for name, ops in SCENARIOS.items() for single in (False, True)
     if not single or len(ops) == 1],
    ids=lambda value: {False: "batch", True: "single-op"}.get(value, value),
)
def test_the_records_name_every_object_a_revision_changed(name: str, single: bool) -> None:
    """The records against a diff of the whole page, for every op that is not live ink."""
    ops = SCENARIOS[name]
    doc = board()
    before = doc.page().copy()
    if single:
        doc.apply(op_from_dict(copy.deepcopy(ops[0])))
    else:
        doc.apply_batch(copy.deepcopy(ops), author=HUMAN)
    after = doc.page()
    records = _records(doc).objects.get("p0", {})
    for obj_id in dict.fromkeys((*before.z_order, *after.z_order)):
        was, now = before.get(obj_id), after.get(obj_id)
        same = was is not None and now is not None and same_state(now, was)
        record = records.get(obj_id)
        if record is None:
            assert same, f"{obj_id} changed and has no record"
            continue
        assert record.before == was and record.after == now, obj_id
        assert not same or record.moved, f"{obj_id} is recorded and did not change"
    assert set(records) <= {*before.z_order, *after.z_order}


def test_the_scenarios_cover_every_op_that_is_not_live_ink() -> None:
    """A new op needs a batch in ``revkit.SCENARIOS``: its records and rollback are tested there."""
    used = {op["op"] for ops in SCENARIOS.values() for op in ops}
    live_ink = {name for name, cls in REGISTRY.items() if cls.footprint.pen}
    math = {"add_equation", "set_equation_source"}  # need the [math] extra: tests below
    assert live_ink == {"begin_stroke", "append_points", "end_stroke"}
    assert set(REGISTRY) - live_ink - math - used == set()


@pytest.mark.skipif(not mathrender.available(), reason="the [math] extra is not installed")
def test_an_equation_is_recorded_and_rolled_back() -> None:
    doc = board()
    before = doc.page().to_dict()
    add = {"op": "add_equation", "equation_id": "eq", "source": "M_u <= phi M_n", "x": 9, "y": 9}
    made = doc.apply_batch([add], author=A).rev
    edited = doc.apply_batch(
        [{"op": "set_equation_source", "equation_id": "eq", "source": "V_u <= phi V_n"}], author=A
    ).rev
    record = _record(doc, "eq", edited)
    assert record.before.to_dict()["source"] == "M_u <= phi M_n"  # type: ignore[union-attr]
    assert _record(doc, "eq", made).before is None
    doc.revert_batch(edited, author=A)
    assert doc.page().get("eq").to_dict()["source"] == "M_u <= phi M_n"  # type: ignore[union-attr]
    doc.revert_batch(made, author=A)
    assert doc.page().to_dict() == before


# ---------------------------------------------------------------- saved with the board


def _busy_board() -> Document:
    doc = board()
    _draw(doc, "ink-1")
    doc.apply_batch(SCENARIOS["a_mixed_batch"], author=A, note="agent", allow_foreign=[
        "t1", "s1", "sh2", "i1", "t2", "k1",
    ])
    _draw(doc, "ink-2")
    doc.apply_batch(SCENARIOS["set_cell"], author=HUMAN)
    doc.apply(EraseStroke(stroke_id="ink-1"))
    return doc


def _saved(doc: Document, tmp_path: Path, name: str = "d.ape") -> bytes:
    path = tmp_path / name
    doc.save(path)
    return path.read_bytes()


def test_save_and_load_keep_the_records_byte_for_byte(tmp_path: Path) -> None:
    doc = _busy_board()
    first = _saved(doc, tmp_path)
    loaded = Document.load(tmp_path / "d.ape")
    assert _saved(loaded, tmp_path, "again.ape") == first
    assert [r.rev for r in loaded.recorded_revisions()] == [
        r.rev for r in doc.recorded_revisions()
    ]
    for revision in doc.recorded_revisions():
        assert loaded.revision_records(revision.rev) == doc.revision_records(revision.rev)
    # And once more through a third document: nothing drifts.
    assert _saved(Document.load(tmp_path / "again.ape"), tmp_path, "third.ape") == first


def test_saved_records_are_deterministic(tmp_path: Path) -> None:
    assert _saved(_busy_board(), tmp_path, "a.ape") == _saved(_busy_board(), tmp_path, "b.ape")
    doc = _busy_board()
    assert _saved(doc, tmp_path, "c.ape") == _saved(doc, tmp_path, "d.ape")
    # Keys are sorted and records are keyed by object id, so the text is stable.
    text_form = (tmp_path / "a.ape").read_text(encoding="utf-8")
    assert json.dumps(json.loads(text_form), indent=2, sort_keys=True, ensure_ascii=False) == (
        text_form.rstrip("\n")
    )


def test_the_saved_file_with_records_validates(tmp_path: Path) -> None:
    jsonschema = pytest.importorskip("jsonschema")
    referencing = pytest.importorskip("referencing")
    registry: Any = referencing.Registry().with_resources(
        (uri, referencing.Resource.from_contents(schema)) for uri, schema in all_schemas().items()
    )
    schema = load_schema(DOCUMENT_SCHEMA)
    validator = jsonschema.validators.validator_for(schema)(schema, registry=registry)
    data = json.loads(_saved(_busy_board(), tmp_path))
    assert [e.message for e in validator.iter_errors(data)] == []
    records = [rec for entry in data["records"] for rec in entry["objects"]["p0"].values()]
    assert any("before" in rec for rec in records) and any("after_live" in rec for rec in records)


def test_nothing_is_saved_per_append_points(tmp_path: Path) -> None:
    doc = Document()
    _draw(doc, "s1", chunks=40)
    data = json.loads(_saved(doc, tmp_path))
    assert [entry["rev"] for entry in data["records"]] == [42]
    assert len(data["history"]) == 42  # the compact journal still lists each revision


def test_a_state_the_page_still_holds_is_saved_once(tmp_path: Path) -> None:
    doc = Document()
    _draw(doc, "s1", chunks=20)
    data = json.loads(_saved(doc, tmp_path))
    assert data["records"][0]["objects"] == {"p0": {"s1": {"after_live": True}}}
    # Once the stroke changes, its record carries the state it left.
    doc.apply(op_from_dict({"op": "move_strokes", "stroke_ids": ["s1"], "dx": 1, "dy": 1}))
    data = json.loads(_saved(doc, tmp_path))
    first, second = data["records"]
    assert first["objects"]["p0"]["s1"]["after"]["points"][0][:2] == [1.0, 2.0]
    assert second["objects"]["p0"]["s1"]["after_live"] is True
    loaded = Document.load(tmp_path / "d.ape")
    assert loaded.revision_records(22) == doc.revision_records(22)
    assert loaded.revision_records(23) == doc.revision_records(23)


def test_a_file_without_records_loads_with_none_and_resaves_as_it_was(tmp_path: Path) -> None:
    doc = _busy_board()
    data = doc.to_dict()
    del data["records"]  # what a version before the records wrote
    old = Document.from_dict(json.loads(json.dumps(data)))
    assert old.recorded_revisions() == ()
    assert old.revision_records(old.revision) is None
    assert "records" not in old.to_dict()
    assert old.to_dict() == data
    # It records from here on.
    old.apply(EraseStroke(stroke_id="ink-2"))
    assert [r.rev for r in old.recorded_revisions()] == [old.revision]
    assert old.page().to_dict() != doc.page().to_dict()


def test_a_board_snapshot_carries_no_records() -> None:
    assert "records" not in _busy_board().to_dict(history=False)


# ---------------------------------------------------------------- bounds


def _edits(doc: Document, count: int) -> list[int]:
    revs: list[int] = []
    for n in range(count):
        edit = {"op": "set_text_content", "text_id": "t1", "content": f"edit {n}"}
        revs.append(doc.apply_batch([edit], author=A, note=f"n{n}", allow_foreign=["t1"]).rev)
    return revs


def test_the_count_bound_drops_the_oldest_records_and_keeps_the_log_entries() -> None:
    doc = board()
    doc.records_limit = 3
    revs = _edits(doc, 6)
    assert [r.rev for r in doc.recorded_revisions()] == [1, *revs]  # every log entry stays
    assert doc.revision_records(1) is None
    kept = [rev for rev in revs if doc.revision_records(rev) is not None]
    assert kept == revs[-3:]
    entries = doc.to_dict()["records"]
    assert [entry["rev"] for entry in entries] == [1, *revs]
    assert ["objects" in entry for entry in entries] == [False] * 4 + [True] * 3
    assert [entry["note"] for entry in entries[1:]] == [f"n{n}" for n in range(6)]
    assert all(
        entry["author"] == A and entry["touched"] == {"p0": ["t1"]} for entry in entries[1:]
    )


def test_the_default_bounds_are_the_module_constants() -> None:
    doc = Document()
    assert doc.records_limit == history.RECORDS_LIMIT == 500
    assert doc.records_save_bytes == history.RECORDS_SAVE_BYTES == 1_000_000
    assert history.RECORD_LOG_LIMIT == 2000


def test_the_size_bound_leaves_the_oldest_records_out_of_a_save(tmp_path: Path) -> None:
    doc = Document()
    doc.apply_batch([stroke(f"s{n}", n) for n in range(8)], author=HUMAN)
    revs: list[int] = []
    for n in range(8):
        doc.apply(EraseStroke(stroke_id=f"s{n}"))  # each record holds one stroke: its before
        revs.append(doc.revision)
    sizes: list[int] = []
    for rev in revs:
        records = doc.revision_records(rev)
        assert records is not None
        sizes.append(records.to_dict({})[1])
    assert min(sizes) > 100
    doc.records_save_bytes = sum(sizes[-3:]) + sizes[-4] // 2
    entries = doc.to_dict()["records"]
    # Newest first until the bytes run out: three fit, the fourth and all older do not.
    assert [entry["rev"] for entry in entries if "objects" in entry] == revs[-3:]
    assert [entry["rev"] for entry in entries] == [1, *revs]
    assert all(entry["touched"] for entry in entries)
    # In memory they are all still there; a reload has what the file has.
    assert all(doc.revision_records(rev) is not None for rev in revs)
    path = tmp_path / "d.ape"
    doc.save(path)
    loaded = Document.load(path)
    assert [rev for rev in revs if loaded.revision_records(rev) is not None] == revs[-3:]
    assert loaded.revision_records(1) is None
    assert [r.rev for r in loaded.recorded_revisions()] == [1, *revs]
    loaded.records_save_bytes = doc.records_save_bytes
    assert loaded.to_dict()["records"] == entries


def test_a_zero_bound_saves_log_entries_only() -> None:
    doc = board()
    _edits(doc, 2)
    doc.records_save_bytes = 0
    assert all("objects" not in entry for entry in doc.to_dict()["records"])
    doc.records_limit = 0
    assert doc.revision_records(doc.revision) is None
    assert len(doc.recorded_revisions()) == 3


def test_the_log_itself_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(history, "RECORD_LOG_LIMIT", 4)
    doc = board()
    revs = _edits(doc, 6)
    assert [r.rev for r in doc.recorded_revisions()] == revs[-4:]
    assert [entry["rev"] for entry in doc.to_dict()["records"]] == revs[-4:]


def test_live_ink_does_not_push_a_batch_out_of_the_records(tmp_path: Path) -> None:
    doc = board()
    doc.history_save_limit = 10  # the journal a save keeps: far shorter than the ink below
    batch = _edits(doc, 1)[0]
    for n in range(20):
        _draw(doc, f"ink-{n}", chunks=6)
    path = tmp_path / "d.ape"
    doc.save(path)
    loaded = Document.load(path)
    assert loaded.changes_since(batch).complete is False  # out of the saved journal
    assert loaded.revision_records(batch) == doc.revision_records(batch)


# ---------------------------------------------------------------- files that do not read


@pytest.mark.parametrize(
    "damage",
    [
        lambda entries: "not a list",
        lambda entries: [*entries[:-1], "not an object"],
        lambda entries: [*entries[:-1], {**entries[-1], "rev": 10_000}],
        lambda entries: [*entries[:-1], {**entries[-1], "objects": {"p0": {"t1": 7}}}],
        lambda entries: [
            *entries[:-1],
            {**entries[-1], "objects": {"p0": {"t1": {"after": {"kind": "nonsense"}}}}},
        ],
        lambda entries: [
            *entries[:-1],
            {**entries[-1], "objects": {"p0": {"gone": {"after_live": True}}}},
        ],
    ],
    ids=["not-a-list", "entry", "ahead", "record", "state", "live-missing"],
)
def test_records_that_do_not_read_are_dropped_and_the_board_still_opens(
    damage: Any, caplog: pytest.LogCaptureFixture
) -> None:
    doc = board()
    _edits(doc, 2)
    data = json.loads(json.dumps(doc.to_dict()))
    data["records"] = damage(data["records"])
    with caplog.at_level(logging.WARNING, logger="apeSketch.history"):
        loaded = Document.from_dict(data)
    assert caplog.records, "a dropped record is logged"
    assert loaded.page().to_dict() == doc.page().to_dict()
    assert loaded.revision == doc.revision
    assert loaded.revision_records(doc.revision) is None  # the damaged one, and older, are gone
    assert loaded.revision_records(doc.revision - 1) is None


def test_a_damaged_older_record_keeps_the_newer_ones() -> None:
    doc = board()
    revs = _edits(doc, 3)
    data = json.loads(json.dumps(doc.to_dict()))
    data["records"][2]["objects"] = "broken"  # revs[1]
    loaded = Document.from_dict(data)
    assert loaded.revision_records(revs[2]) == doc.revision_records(revs[2])
    assert loaded.revision_records(revs[1]) is None and loaded.revision_records(revs[0]) is None
    assert [r.rev for r in loaded.recorded_revisions()] == [1, *revs]
