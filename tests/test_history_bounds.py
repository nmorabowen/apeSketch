"""The bounds of the history: what the records may weigh in memory and in a save, how long
a restore holds the lock, and the strokes an agent's batch may leave open.

The reviewer's measurements (200 batches that each moved 1000 strokes of 200 points held
5 GB; a restore across 450 revisions of 2000 objects held the lock for 10 s) are in
``apeSketch.history`` and ``apeSketch.historylog``; these tests hold the rules that fixed
them, on boards small enough for the suite.
"""

from __future__ import annotations

import json
import time
from typing import Any

import pytest

import apeSketch.document as document_module
from apeSketch.document import Document
from apeSketch.errors import BatchError, RevertError
from apeSketch.history import approx_bytes, save_records
from apeSketch.ops import AppendPoints, BeginStroke, EndStroke
from apeSketch.types import InkPoint
from revkit import HUMAN, A, board, page_state, text

POINTS = [[float(i), float(i % 50), float(i), 0.5] for i in range(200)]


def _strokes(count: int) -> list[dict[str, Any]]:
    return [{"op": "add_stroke", "stroke_id": f"s{i}", "points": POINTS} for i in range(count)]


def _kept(doc: Document) -> list[int]:
    return [rev for rev in range(1, doc.revision + 1) if doc.revision_records(rev) is not None]


# ---------------------------------------------------------------- memory


def test_the_records_in_memory_are_bounded_by_weight_oldest_first() -> None:
    doc = Document()
    doc.apply_batch(_strokes(20), author=A)
    ids = [f"s{i}" for i in range(20)]
    one = doc.apply_batch([{"op": "move_strokes", "stroke_ids": ids, "dx": 1, "dy": 0}], author=A)
    records = doc.revision_records(one.rev)
    assert records is not None
    weight = records.weight()
    doc.records_memory_bytes = int(weight * 4.5)
    for _ in range(30):
        doc.apply_batch([{"op": "move_strokes", "stroke_ids": ids, "dx": 1, "dy": 0}], author=A)
    kept = _kept(doc)
    assert kept == list(range(doc.revision - 3, doc.revision + 1))  # the newest four fit
    # The log entries stay: only the states went, as past ``records_limit``.
    assert len(doc.history_page(limit=200)["entries"]) == 32
    with pytest.raises(RevertError) as gone:
        doc.revert_batch(one.rev, author=A)
    assert gone.value.reason == "no_records" and "in memory" in str(gone.value)
    with pytest.raises(RevertError) as too_far:
        doc.restore_batch(one.rev, author=A)
    assert too_far.value.reason == "no_records"
    doc.restore_batch(kept[0], author=A)  # as far back as the records go


def test_the_newest_revision_keeps_its_records_whatever_they_weigh() -> None:
    doc = Document()
    doc.records_memory_bytes = 1
    made = doc.apply_batch(_strokes(5), author=A).rev
    assert _kept(doc) == [made]
    doc.revert_batch(made, author=A)  # a batch can always be taken back right away
    assert doc.page().z_order == [] and _kept(doc) == [doc.revision]


def test_the_weight_is_an_estimate_of_the_right_size_and_costs_no_serialising() -> None:
    doc = Document()
    doc.apply_batch(_strokes(1), author=A)
    stroke = doc.page().get("s0")
    assert stroke is not None
    as_json = len(json.dumps(stroke.to_dict()))
    assert as_json / 2 < approx_bytes(stroke) < as_json * 40  # objects, not characters
    # A long list is weighed from a sample: the cost does not grow with its length.
    long = [InkPoint(float(i), 0.0, i, 0.5) for i in range(100_000)]
    started = time.perf_counter()
    for _ in range(200):
        approx_bytes(long)
    assert time.perf_counter() - started < 1.0
    assert approx_bytes(long) > 100_000 * 100
    # A record weighs one state, not two, and nothing for what its states share.
    ids = ["s0"]
    moved = doc.apply_batch([{"op": "move_strokes", "stroke_ids": ids, "dx": 1, "dy": 0}], author=A)
    restyled = doc.apply_batch(
        [{"op": "set_stroke_style", "stroke_ids": ids, "color": "#225588"}], author=A
    )
    one = approx_bytes(stroke)
    moved_records = doc.revision_records(moved.rev)
    restyled_records = doc.revision_records(restyled.rev)
    assert moved_records is not None and restyled_records is not None
    assert one * 0.8 < moved_records.weight() < one * 1.3
    assert restyled_records.weight() < one * 0.2  # the points are the page's


# ---------------------------------------------------------------- restore


def test_a_restore_across_many_revisions_is_computed_not_replayed() -> None:
    doc = Document()
    count = 400
    doc.apply_batch(
        [
            {"op": "add_text", "text_id": f"t{i}", "content": "x", "x": 0, "y": i,
             "width": 10, "height": 10}
            for i in range(count)
        ],
        author=A,
    )  # fmt: skip
    mark = doc.revision
    was = page_state(doc.page())
    ids = [f"t{i}" for i in range(count)]
    live = list(ids)
    for step in range(120):
        doc.apply_batch([{"op": "move", "ids": live, "dx": 1, "dy": 0}], author=A)
        if step % 40 == 0:
            doc.apply_batch([{"op": "reorder", "ids": [ids[step]], "to": "front"}], author=A)
            doc.apply_batch([{"op": "erase", "ids": [ids[step + 1]]}], author=A)
            live.remove(ids[step + 1])
    started = time.perf_counter()
    result = doc.restore_batch(mark, author=A)
    spent = time.perf_counter() - started
    assert page_state(doc.page()) == was
    # One net op per object, however many revisions changed it (they were 48,000 records).
    assert len(_kept(doc)) >= 126
    assert len(result.ops) == count
    assert spent < 1.0, f"a restore held the lock for {spent:.2f} s"
    # And it is one revision that can be rolled back.
    doc.revert_batch(result.rev, author=A)
    assert page_state(doc.page())["z_order"][-1] == ids[80]


def test_a_restored_page_saves_as_it_was_saved_then() -> None:
    doc = board()
    then = doc.page().to_dict()
    doc.apply_batch([{"op": "erase", "ids": ["s1"]}, text("new", "n", 700)], author=HUMAN)
    doc.apply_batch([{"op": "move", "ids": ["t1", "sh2"], "dx": 4, "dy": 4}], author=HUMAN)
    doc.restore_batch(1, author=HUMAN)
    assert doc.page().to_dict() == then  # every z as it was, not renumbered


# ---------------------------------------------------------------- the saved file


def test_the_saved_log_is_bounded_by_the_ids_it_lists() -> None:
    doc = Document()
    doc.apply_batch(_strokes(40), author=A)
    ids = [f"s{i}" for i in range(40)]
    for _ in range(6):
        doc.apply_batch([{"op": "move_strokes", "stroke_ids": ids, "dx": 1, "dy": 0}], author=A)
    snapshot = doc.snapshot()
    whole = save_records(snapshot.records, snapshot.pages, max_bytes=10**9)
    assert all("touched_more" not in entry for entry in whole)
    per_entry = sum(len(obj_id) + 3 for obj_id in ids)
    bounded = save_records(
        snapshot.records, snapshot.pages, max_bytes=10**9, max_log_bytes=int(per_entry * 2.5)
    )
    assert [entry["rev"] for entry in bounded] == [entry["rev"] for entry in whole]
    listed = [len(entry["touched"].get("p0", [])) for entry in bounded]
    more = [entry.get("touched_more", {}).get("p0", 0) for entry in bounded]
    assert listed[-2:] == [40, 40] and more[-2:] == [0, 0]  # the newest are whole
    assert 0 < listed[-3] < 40 and listed[-3] + more[-3] == 40  # then what still fits
    assert listed[:-3] == [0, 0, 0, 0] and more[:-3] == [40, 40, 40, 40]
    spent = sum(len(obj_id) + 3 for entry in bounded for obj_id in entry["touched"].get("p0", []))
    assert spent <= per_entry * 2.5
    # An entry that lists only some of its ids is saved without records: it is in the
    # history, with its author and count, and cannot be rolled back.
    assert ["objects" in entry for entry in bounded] == [False] * 5 + [True, True]
    data = doc.to_dict()
    data["records"] = bounded
    loaded = Document.from_dict(json.loads(json.dumps(data)))
    entries = {entry["rev"]: entry for entry in loaded.history_page(limit=200)["entries"]}
    assert entries[3]["touched_more"] == {"p0": 40} and entries[3]["author"] == A
    assert not entries[3]["revertible"] and entries[doc.revision]["revertible"]
    assert Document.from_dict(loaded.to_dict()).to_dict() == loaded.to_dict()  # and saves again


def test_the_saved_journal_is_bounded_in_bytes(monkeypatch: pytest.MonkeyPatch) -> None:
    doc = Document()
    doc.apply_batch(_strokes(40), author=A)
    ids = [f"s{i}" for i in range(40)]
    for _ in range(10):
        doc.apply_batch([{"op": "move_strokes", "stroke_ids": ids, "dx": 1, "dy": 0}], author=A)
    assert len(doc.to_dict()["history"]) == 11
    per_entry = sum(len(obj_id) + 3 for obj_id in ids)
    monkeypatch.setattr(document_module, "HISTORY_SAVE_BYTES", per_entry * 3 + 10)
    saved = doc.to_dict()
    assert [entry["rev"] for entry in saved["history"]] == [9, 10, 11]  # the newest that fit
    loaded = Document.from_dict(json.loads(json.dumps(saved)))
    assert loaded.changes_since(8).complete and not loaded.changes_since(7).complete


# ---------------------------------------------------------------- strokes left open


def test_an_agents_batch_may_not_leave_a_stroke_open() -> None:
    doc = Document()
    point = [[1.0, 1.0, 0.0, 0.5]]
    begin = {"op": "begin_stroke", "stroke_id": "live"}
    append = {"op": "append_points", "stroke_id": "live", "points": point}
    with pytest.raises(BatchError) as left_open:
        doc.apply_batch([text("note"), begin, append], author=A)
    assert left_open.value.index == 1 and "end_stroke" in str(left_open.value)
    assert doc.revision == 0 and doc.page().z_order == []  # nothing of the batch stayed
    # Ended in the batch, it is one recorded revision that can be rolled back.
    done = doc.apply_batch([begin, append, {"op": "end_stroke", "stroke_id": "live"}], author=A)
    records = doc.revision_records(done.rev)
    assert records is not None and set(records.objects["p0"]) == {"live"}
    doc.revert_batch(done.rev, author=A)
    assert doc.page().z_order == []


def test_an_agent_may_not_draw_on_in_a_stroke_and_leave_it_open() -> None:
    doc = Document()
    doc.apply(BeginStroke(stroke_id="pen", author=HUMAN))  # a person is drawing
    append = {"op": "append_points", "stroke_id": "pen", "points": [[1.0, 1.0, 0.0, 0.5]]}
    with pytest.raises(BatchError) as left_open:
        doc.apply_batch([append], author=A, allow_foreign=["pen"])
    assert "left open" in str(left_open.value)
    assert doc.page().strokes["pen"].points == []


def test_a_persons_live_ink_is_as_it_was() -> None:
    # A pen sends its stroke op by op and may send it in pieces: nothing changes for it.
    doc = Document()
    doc.apply_batch([{"op": "begin_stroke", "stroke_id": "pen"}], author=HUMAN)
    doc.apply(AppendPoints(stroke_id="pen", points=(InkPoint(1.0, 1.0, 0, 0.5),)))
    assert doc.page().strokes["pen"].open
    end = doc.revision + 1
    doc.apply(EndStroke(stroke_id="pen"))
    records = doc.revision_records(end)
    assert records is not None and set(records.objects["p0"]) == {"pen"}
