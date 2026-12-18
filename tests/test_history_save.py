"""Saved session = page state + compact revision log (spec 0.6, ADR 0016 §7).

The journal survives a save and a reload; a save never copies pages while
serialising under the lock.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from apeSketch.document import Document
from apeSketch.errors import DocumentError, StaleError
from apeSketch.ops import AddStroke, AddText, EraseStroke, SetTextStyle
from apeSketch.session import SketchSession
from apeSketch.types import InkPoint, Page

PTS = (InkPoint(1.0, 2.0, 0.0, 0.5), InkPoint(30.0, 40.0, 16.0, 0.5))
A = "agent:a#1"


def _doc(strokes: int = 5) -> Document:
    doc = Document()
    for n in range(strokes):
        doc.apply(AddStroke(stroke_id=f"s{n}", points=PTS, author="human"))
    doc.apply(AddText(text_id="t1", content="hi", x=0.0, y=0.0, width=100.0, height=30.0))
    return doc


def _reload(doc: Document, tmp_path: Path, name: str = "d.ape") -> Document:
    path = tmp_path / name
    doc.save(path)
    return Document.load(path)


def test_saved_file_has_history_and_no_ops(tmp_path: Path) -> None:
    doc = _doc()
    doc.apply_batch([{"op": "set_text_style", "text_id": "t1", "bold": True}], note="b")
    path = tmp_path / "d.ape"
    doc.save(path)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert "ops" not in saved
    assert [r["rev"] for r in saved["history"]] == list(range(1, 8))
    assert saved["history"][-1]["note"] == "b" and saved["history"][-1]["kind"] == "batch"


def test_changes_since_is_complete_and_equal_across_a_reload(tmp_path: Path) -> None:
    doc = _doc()
    doc.apply(EraseStroke(stroke_id="s1"))
    doc.apply_batch([{"op": "set_text_style", "text_id": "t1", "italic": True}], note="n")
    before = doc.changes_since(2)
    loaded = _reload(doc, tmp_path)
    after = loaded.changes_since(2)
    assert after.complete is True
    assert after == before
    assert after.to_dict() == before.to_dict()
    # From the very first revision, too: the whole log is saved.
    assert loaded.changes_since(0) == doc.changes_since(0)
    assert loaded.changes_since(0).complete is True


def test_a_reloaded_document_keeps_journaling(tmp_path: Path) -> None:
    loaded = _reload(_doc(), tmp_path)
    rev = loaded.revision
    loaded.apply(EraseStroke(stroke_id="s0"))
    changes = loaded.changes_since(rev - 1)
    assert [r.rev for r in changes.revisions] == [rev, rev + 1] and changes.complete


def test_the_rebase_check_is_exact_across_a_reload(tmp_path: Path) -> None:
    doc = _doc()
    loaded = _reload(doc, tmp_path)
    rev = loaded.revision
    # t1 was last touched at the final revision: a base before it is stale, at it is not.
    style = [{"op": "set_text_style", "text_id": "t1", "bold": True}]
    with pytest.raises(StaleError) as err:
        loaded.apply_batch(style, base_revision=rev - 1)
    assert err.value.changed == ("t1",)
    # s0 was touched long before: a base after that rebases cleanly.
    move = [{"op": "move_strokes", "stroke_ids": ["s0"], "dx": 1, "dy": 1}]
    assert loaded.apply_batch(move, base_revision=rev - 1).rebased is True


def test_the_log_is_bounded_and_older_bases_stay_stale(tmp_path: Path) -> None:
    doc = _doc(10)  # 11 revisions
    doc.history_save_limit = 3
    loaded = _reload(doc, tmp_path)
    assert [r["rev"] for r in doc.to_dict()["history"]] == [9, 10, 11]
    assert loaded.revision == 11
    assert loaded.changes_since(8).complete is True
    assert [r.rev for r in loaded.changes_since(8).revisions] == [9, 10, 11]
    assert loaded.changes_since(7).complete is False
    # Exact down to the floor (8); an older base reads every object as changed.
    move = [{"op": "move_strokes", "stroke_ids": ["s0"], "dx": 1, "dy": 1}]
    assert loaded.apply_batch(move, base_revision=8).rev == 12
    with pytest.raises(StaleError):
        loaded.apply_batch(move, base_revision=7)


def test_the_limit_is_configurable_by_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APESKETCH_HISTORY_LIMIT", "2")
    assert [r["rev"] for r in _doc().to_dict()["history"]] == [5, 6]
    monkeypatch.setenv("APESKETCH_HISTORY_LIMIT", "nonsense")
    assert len(_doc().to_dict()["history"]) == 6
    assert Document(history_save_limit=0).history_save_limit == 0


def test_a_zero_limit_saves_no_log_and_reloads_stale(tmp_path: Path) -> None:
    doc = _doc()
    doc.history_save_limit = 0
    loaded = _reload(doc, tmp_path)
    assert loaded.to_dict()["history"] == []
    assert loaded.changes_since(0).complete is False
    assert loaded.changes_since(loaded.revision).complete is True


def test_a_log_that_stops_short_or_has_gaps_keeps_only_the_usable_tail() -> None:
    data = json.loads(json.dumps(_doc().to_dict()))
    gapped = {**data, "history": [r for r in data["history"] if r["rev"] != 3]}
    assert [r.rev for r in Document.from_dict(gapped).changes_since(3).revisions] == [4, 5, 6]
    assert Document.from_dict(gapped).changes_since(2).complete is False
    short = {**data, "history": data["history"][:-1]}
    loaded = Document.from_dict(short)
    assert loaded.changes_since(0).complete is False
    assert loaded.changes_since(loaded.revision).complete is True


@pytest.mark.parametrize(
    "bad",
    [{}, "x", [1], [{"rev": 1}], [{"rev": 0, "kind": "op", "author": "", "note": "", "ops": 1,
                                   "touched": {}, "pages": []}]],
)
def test_a_malformed_log_is_refused(bad: Any) -> None:
    data = _doc().to_dict()
    data["history"] = bad
    with pytest.raises(DocumentError):
        Document.from_dict(data)


def test_saves_are_deterministic(tmp_path: Path) -> None:
    doc = _doc()
    doc.apply_batch([{"op": "set_text_style", "text_id": "t1", "bold": True}], note="b")
    path = tmp_path / "d.ape"
    doc.save(path)
    first = path.read_bytes()
    doc.save(path)
    assert path.read_bytes() == first
    # And through a reload: the same state and log give the same bytes.
    other = tmp_path / "e.ape"
    Document.load(path).save(other)
    assert other.read_bytes() == first


def test_an_old_v1_file_with_ops_loads_and_resaves_without_ops(tmp_path: Path) -> None:
    doc = _doc()
    data = doc.to_dict()
    del data["history"]
    data["ops"] = [
        {"op": "add_stroke", "stroke_id": "s0", "points": [[1, 2, 0, 0.5]]},
        {"op": "erase_text", "text_id": "never-replayed"},
    ]
    legacy = tmp_path / "old.ape"
    legacy.write_text(json.dumps(data), encoding="utf-8")
    loaded = Document.load(legacy)
    assert loaded.revision == doc.revision
    assert loaded.to_dict()["pages"] == doc.to_dict()["pages"]
    assert loaded.changes_since(0).complete is False
    loaded.save(legacy)
    assert "ops" not in json.loads(legacy.read_text(encoding="utf-8"))


# ------------------------------------------------------- a writer is not blocked by a save


def _hold_serialisation(monkeypatch: pytest.MonkeyPatch) -> tuple[threading.Event, threading.Event]:
    """Make ``Page.to_dict`` wait; returns (entered, release)."""
    entered, release = threading.Event(), threading.Event()
    real = Page.to_dict

    def slow(self: Page) -> dict[str, object]:
        entered.set()
        assert release.wait(30)
        return real(self)

    monkeypatch.setattr(Page, "to_dict", slow)
    return entered, release


def _write_completes_during(
    monkeypatch: pytest.MonkeyPatch, session: SketchSession, job: Any
) -> None:
    entered, release = _hold_serialisation(monkeypatch)
    worker = threading.Thread(target=job)
    worker.start()
    try:
        assert entered.wait(10), "serialisation never started"
        start = time.perf_counter()
        wrote: list[bool] = []
        writer = threading.Thread(
            target=lambda: (
                session.apply(SetTextStyle(text_id="t1", bold=True)),
                session.apply_batch([{"op": "set_text_style", "text_id": "t1", "italic": True}]),
                wrote.append(True),
            )
        )
        writer.start()
        writer.join(5)
        assert wrote == [True], "a writer waited for the serialisation"
        assert time.perf_counter() - start < 5
    finally:
        release.set()
        worker.join(30)


def test_a_writer_is_not_blocked_by_to_dict(monkeypatch: pytest.MonkeyPatch) -> None:
    session = SketchSession(_doc())
    _write_completes_during(monkeypatch, session, session.document.to_dict)


def test_a_writer_is_not_blocked_by_save(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    session = SketchSession(_doc())
    _write_completes_during(monkeypatch, session, lambda: session.document.save(tmp_path / "a.ape"))


def test_a_writer_is_not_blocked_by_a_snapshot_message(monkeypatch: pytest.MonkeyPatch) -> None:
    session = SketchSession(_doc())
    _write_completes_during(monkeypatch, session, session.snapshot_message)


def test_a_snapshot_is_the_state_at_its_revision(monkeypatch: pytest.MonkeyPatch) -> None:
    session = SketchSession(_doc())
    entered, release = _hold_serialisation(monkeypatch)
    out: list[dict[str, Any]] = []
    worker = threading.Thread(target=lambda: out.append(session.snapshot_message()))
    worker.start()
    assert entered.wait(10)
    session.apply(AddStroke(stroke_id="late", points=PTS))
    release.set()
    worker.join(30)
    message = out[0]
    assert message["rev"] == 6
    assert "late" not in message["document"]["pages"]["p0"]["strokes"]
    assert "history" not in message["document"]
    assert session.document.revision == 7


def test_snapshot_copy_is_cheap_next_to_serialising() -> None:
    doc = Document()
    for n in range(3000):
        points = tuple(InkPoint(i, i, i, 0.5) for i in range(40))
        doc.apply(AddStroke(stroke_id=f"s{n}", points=points))
    start = time.perf_counter()
    snap = doc.snapshot()
    copy_s = time.perf_counter() - start
    start = time.perf_counter()
    snap.to_dict()
    dump_s = time.perf_counter() - start
    # The lock is held for the copy only; it is a fraction of building the dict.
    assert copy_s < dump_s
