"""The revision log and restoring a page as a new revision (ADR 0016 A2, spec item 16).

``Document.history_page`` lists the recorded revisions; ``Document.restore_batch``
makes one page look as it did right after a revision by undoing, newest first,
every recorded revision after it that changed the page, as ONE new revision.
The same over HTTP (``GET /api/history``, ``POST /api/history/restore``) and
through the agent tools (``history``, ``restore``: ``agent/test_history_tools.py``).
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

import apeSketch.host
from apeSketch.document import Document
from apeSketch.errors import BatchError, RevertError
from apeSketch.ops import AppendPoints, BeginStroke, EndStroke, op_from_dict
from apeSketch.schema import BATCH_SCHEMA, load_schema
from apeSketch.session import SketchSession
from apeSketch.types import InkPoint
from livehost import LiveHost
from revkit import HUMAN, A, B, board, page_state, shape, text

INK = (InkPoint(1.0, 2.0, 0.0, 0.5), InkPoint(30.0, 40.0, 16.0, 0.5))

ADD_P1 = {"op": "add_page", "page_id": "p1"}


def _draw(doc: Document, stroke_id: str) -> int:
    doc.apply(BeginStroke(stroke_id=stroke_id, author=HUMAN))
    doc.apply(AppendPoints(stroke_id=stroke_id, points=INK))
    doc.apply(EndStroke(stroke_id=stroke_id))
    return doc.revision


def _agent_work(doc: Document) -> int:
    """An agent's batch on :func:`board`: adds, an edit and an erase."""
    return doc.apply_batch(
        [
            text("a-note", "agent note", 500),
            shape("a-card", 900),
            {"op": "set_text_content", "text_id": "t1", "content": "agent was here"},
            {"op": "erase_stroke", "stroke_id": "s2"},
        ],
        author=A,
        note="agent work",
        allow_foreign=["t1", "s2"],
    ).rev


def _messy(doc: Document) -> None:
    """Person and an agent on top of each other, after :func:`_agent_work`."""
    _draw(doc, "ink-late")
    doc.apply(op_from_dict({"op": "set_text_style", "text_id": "t2", "bold": True}))
    doc.apply_batch(
        [
            {"op": "move_strokes", "stroke_ids": ["s1"], "dx": 9, "dy": 3},
            {"op": "set_background", "color": "#223344"},
            {"op": "erase_shape", "shape_id": "sh2"},
        ],
        author=B,
        allow_foreign=["s1", "sh2"],
        note="b tidies",
    )
    doc.apply_batch([text("late", "late note", 700)], author=HUMAN)


def _state(doc: Document, page_id: str = "p0") -> dict[str, Any]:
    return page_state(doc.page(page_id))


def _refusal(doc: Document, rev: int, **kwargs: Any) -> RevertError:
    state, revision = doc.to_dict(), doc.revision
    with pytest.raises(RevertError) as caught:
        doc.restore_batch(rev, **kwargs)
    assert doc.revision == revision and doc.to_dict() == state, "a refusal changes nothing"
    return caught.value


# ---------------------------------------------------------------- the log


def test_history_lists_recorded_revisions_newest_first() -> None:
    doc = board()
    agent = _agent_work(doc)
    ink = _draw(doc, "ink-1")
    page = doc.history_page()
    revs = [entry["rev"] for entry in page["entries"]]
    # A stroke drawn live is one entry: the revision that ended it.
    assert revs == [ink, agent, 1]
    assert page["revision"] == doc.revision and page["next_before"] is None
    first = page["entries"][1]
    assert first["author"] == A and first["note"] == "agent work"
    assert first["kind"] == "batch" and first["ops"] == 4
    assert set(first["touched"]["p0"]) == {"a-note", "a-card", "t1", "s2"}
    assert first["records"] and first["revertible"] and first["restorable"]
    assert first["reverts"] is None and first["reverted_by"] is None
    assert isinstance(first["time"], float) and first["time"] > 1_000_000_000


def test_history_pages_back_and_filters_by_page() -> None:
    doc = board()
    revs = [doc.apply_batch([text(f"x{i}", "n", 100 + i)], author=HUMAN).rev for i in range(5)]
    # Page p1 comes with its first text, in one revision (spec item 17).
    doc.apply_batch([ADD_P1, {**text("on-p1", "elsewhere"), "page_id": "p1"}], author=HUMAN)
    p1 = doc.revision

    page = doc.history_page(limit=3)
    assert [e["rev"] for e in page["entries"]] == [p1, revs[4], revs[3]]
    assert page["next_before"] == revs[3]
    older = doc.history_page(limit=3, before=page["next_before"])
    assert [e["rev"] for e in older["entries"]] == [revs[2], revs[1], revs[0]]
    assert older["next_before"] == revs[0]  # one more entry (rev 1) remains
    last = doc.history_page(limit=3, before=older["next_before"])
    assert [e["rev"] for e in last["entries"]] == [1] and last["next_before"] is None

    only_p1 = doc.history_page(page_id="p1")
    assert [e["rev"] for e in only_p1["entries"]] == [p1]
    assert doc.history_page(page_id="nope")["entries"] == []
    assert len(doc.history_page(limit=10_000)["entries"]) == 7  # clamped, not refused


def test_history_marks_rolled_back_and_restore_revisions() -> None:
    doc = board()
    agent = _agent_work(doc)
    undone = doc.revert_batch(agent, author=HUMAN).rev
    by_rev = {e["rev"]: e for e in doc.history_page()["entries"]}
    assert by_rev[agent]["reverted_by"] == undone and by_rev[agent]["rolled_back"]
    assert not by_rev[agent]["revertible"]
    assert by_rev[undone]["reverts"] == agent and by_rev[undone]["revertible"]


def test_a_loaded_board_keeps_its_log_but_not_its_times() -> None:
    doc = board()
    agent = _agent_work(doc)
    loaded = Document.from_dict(json.loads(json.dumps(doc.to_dict())))
    entries = {e["rev"]: e for e in loaded.history_page()["entries"]}
    assert entries[agent]["author"] == A and entries[agent]["records"]
    assert entries[agent]["time"] is None  # the time is not saved
    # ... and a revision made after the load has one.
    new = loaded.apply_batch([text("n", "n")], author=HUMAN).rev
    assert {e["rev"]: e for e in loaded.history_page()["entries"]}[new]["time"] is not None


def test_history_reports_where_restoring_stops() -> None:
    doc = board()
    revs = [_agent_work(doc)] + [
        doc.apply_batch([text(f"x{i}")], author=HUMAN).rev for i in range(4)
    ]
    doc.records_limit = 3
    page = doc.history_page()
    flags = {e["rev"]: (e["records"], e["restorable"]) for e in page["entries"]}
    assert flags[revs[-1]] == (True, True)
    assert flags[revs[1]] == (False, True)  # the newest without records can be restored *to*
    assert flags[revs[0]] == (False, False) and flags[1] == (False, False)
    assert page["restorable_from"] == revs[1]


# ---------------------------------------------------------------- restoring


def test_restore_is_one_new_revision_and_leaves_the_log_alone() -> None:
    doc = board()
    mark = _agent_work(doc)
    snapshot = _state(doc)
    _draw(doc, "ink-1")
    doc.apply(op_from_dict({"op": "set_text_style", "text_id": "t2", "bold": True}))
    before = doc.revision
    log_before = [r.to_dict() for r in doc.changes_since(0).revisions]

    result = doc.restore_batch(mark, author=HUMAN)

    assert result.rev == before + 1 == doc.revision
    assert _state(doc) == snapshot
    log_after = [r.to_dict() for r in doc.changes_since(0).revisions]
    assert log_after[:-1] == log_before, "earlier revisions are unchanged"
    made = doc.changes_since(before).revisions[-1]
    assert made.author == HUMAN and made.note == f"restore to r{mark}"
    assert made.pages == ("p0",) and made.reverts is None
    assert set(made.touched["p0"]) >= {"ink-1", "t2"}
    # It is a recorded revision like any other: it shows in the log and can be undone.
    entry = doc.history_page()["entries"][0]
    assert entry["rev"] == result.rev and entry["revertible"]
    doc.revert_batch(result.rev, author=HUMAN)
    assert "ink-1" in doc.page().strokes and doc.page().texts["t2"].bold


def test_restore_after_mixed_person_and_agent_edits_matches_the_snapshot() -> None:
    doc = board()
    mark = _agent_work(doc)
    snapshot = _state(doc)
    _messy(doc)
    assert _state(doc) != snapshot
    doc.restore_batch(mark, author=HUMAN, note="back to the agent's version")
    assert _state(doc) == snapshot
    assert doc.page().background != "#223344"
    last = doc.changes_since(doc.revision - 1).revisions[-1]
    assert last.note == f"restore to r{mark}: back to the agent's version"


@pytest.mark.parametrize("mark_at", ["board", "agent", "ink"])
def test_restore_to_each_earlier_revision(mark_at: str) -> None:
    doc = board()
    marks = {"board": doc.revision}
    snapshots = {"board": _state(doc)}
    marks["agent"] = _agent_work(doc)
    snapshots["agent"] = _state(doc)
    marks["ink"] = _draw(doc, "ink-1")
    snapshots["ink"] = _state(doc)
    _messy(doc)
    doc.restore_batch(marks[mark_at], author=HUMAN)
    assert _state(doc) == snapshots[mark_at]


def test_restore_brings_back_what_was_erased_and_removes_what_was_added() -> None:
    doc = board()
    mark = doc.revision
    snapshot = _state(doc)
    doc.apply_batch([{"op": "erase_stroke", "stroke_id": "s1"}, text("gone-soon")], author=HUMAN)
    doc.apply_batch(
        [{"op": "erase_text", "text_id": "gone-soon"}, {"op": "clear_page"}], author=HUMAN
    )
    doc.apply_batch([text("fresh", "fresh start")], author=HUMAN)
    doc.restore_batch(mark, author=HUMAN)
    assert _state(doc) == snapshot
    assert doc.page().get("fresh") is None and doc.page().get("s1") is not None


def test_restore_across_a_save_and_load_while_records_are_kept() -> None:
    doc = board()
    mark = _agent_work(doc)
    snapshot = _state(doc)
    _messy(doc)
    loaded = Document.from_dict(json.loads(json.dumps(doc.to_dict())))
    loaded.restore_batch(mark, author=HUMAN)
    assert _state(loaded) == snapshot
    # And what the restore wrote survives another round trip.
    again = Document.from_dict(json.loads(json.dumps(loaded.to_dict())))
    assert _state(again) == snapshot
    assert again.history_page()["entries"][0]["rev"] == loaded.revision


def test_a_save_that_dropped_old_records_refuses_clearly_after_loading() -> None:
    doc = board()
    mark = _agent_work(doc)
    _messy(doc)
    doc.records_save_bytes = 0  # a save that keeps no records: the log entries stay
    loaded = Document.from_dict(json.loads(json.dumps(doc.to_dict())))
    entries = {e["rev"]: e for e in loaded.history_page()["entries"]}
    assert not entries[mark]["records"] and entries[mark]["author"] == A  # the log entry stays
    assert not entries[mark]["restorable"]
    error = _refusal(loaded, 1, author=HUMAN)
    assert error.reason == "no_records" and "has no records any more" in str(error)


def test_restore_over_an_earlier_rollback_and_restore() -> None:
    doc = board()
    mark = doc.revision
    snapshot = _state(doc)
    agent = _agent_work(doc)
    doc.revert_batch(agent, author=HUMAN)  # rolled back ...
    doc.apply_batch([text("more")], author=HUMAN)
    doc.restore_batch(mark, author=HUMAN)  # ... restored ...
    assert _state(doc) == snapshot
    doc.restore_batch(agent, author=HUMAN)  # ... and restored to the agent's work again
    assert doc.page().texts["a-note"].content == "agent note"
    assert doc.page().get("more") is None


def test_connectors_and_frames_come_back_with_what_they_hold() -> None:
    doc = board()
    mark = doc.revision
    snapshot = _state(doc)
    doc.apply_batch([{"op": "erase_shape", "shape_id": "sh1"}], author=HUMAN)
    doc.apply_batch([{"op": "erase_text", "text_id": "t2"}], author=HUMAN)
    doc.restore_batch(mark, author=HUMAN)
    assert _state(doc) == snapshot


# ---------------------------------------------------------------- refusals


def test_restore_refuses_when_a_revision_has_lost_its_records() -> None:
    doc = board()
    revs = [_agent_work(doc)] + [
        doc.apply_batch([text(f"x{i}")], author=HUMAN).rev for i in range(4)
    ]
    doc.records_limit = 2
    error = _refusal(doc, 1, author=HUMAN)
    assert error.reason == "no_records" and error.rev == revs[2]
    assert f"revision {revs[2]}" in str(error) and "oldest revision" in str(error)
    # The newest revision without records is itself a fine place to restore to.
    doc.restore_batch(revs[2], author=HUMAN)
    assert doc.page().get("x3") is None and doc.page().get("x1") is not None


def test_a_lost_revision_on_another_page_does_not_block_this_one() -> None:
    doc = board()
    mark = doc.revision
    doc.apply_batch([ADD_P1, {**text("far", "elsewhere"), "page_id": "p1"}])  # rev 2, page p1
    doc.apply_batch([text("a1")], author=HUMAN)
    doc.apply_batch([text("a2")], author=HUMAN)
    doc.records_limit = 2  # rev 2 has no records, revs 3 and 4 do
    doc.restore_batch(mark, author=HUMAN, page_id="p0")
    assert doc.page("p0").get("a1") is None
    assert _refusal(doc, mark, page_id="p1").reason == "no_records"


def test_restore_refuses_unknown_empty_and_live_ink_revisions() -> None:
    doc = board()
    mark = doc.revision
    assert _refusal(doc, mark, author=HUMAN).reason == "empty"
    assert _refusal(doc, 999, author=HUMAN).reason == "unknown"
    doc.apply(BeginStroke(stroke_id="live", author=HUMAN))
    begin = doc.revision
    doc.apply(AppendPoints(stroke_id="live", points=INK))
    doc.apply(EndStroke(stroke_id="live"))
    error = _refusal(doc, begin, author=HUMAN)
    assert error.reason == "unknown" and "restore point" in str(error)
    with pytest.raises(Exception, match="unknown page"):
        doc.restore_batch(mark, page_id="nope")


def test_restore_refuses_a_cancelling_history_as_empty() -> None:
    doc = board()
    mark = doc.revision
    doc.apply_batch([text("t-new")], author=HUMAN)
    doc.apply_batch([{"op": "erase_text", "text_id": "t-new"}], author=HUMAN)
    error = _refusal(doc, mark, author=HUMAN)
    assert error.reason == "empty" and "cancel out" in str(error)


def test_restore_validates_the_note() -> None:
    doc = board()
    mark = _agent_work(doc)
    _draw(doc, "ink-1")
    state = doc.to_dict()
    with pytest.raises(BatchError):
        doc.restore_batch(mark, note="two\nlines")
    with pytest.raises(BatchError):
        doc.restore_batch(mark, note="x" * 300)
    assert doc.to_dict() == state


# ---------------------------------------------------------------- scope: one page


def test_restore_rewinds_one_page_and_leaves_the_others() -> None:
    doc = board()
    mark = doc.revision
    snapshot = _state(doc)
    doc.apply_batch([ADD_P1, {**text("on-p1", "page one"), "page_id": "p1"}], author=HUMAN)
    # One batch across both pages.
    doc.apply_batch(
        [
            {"op": "set_text_content", "text_id": "t1", "content": "p0 edit"},
            {**text("p1-too", "also page one"), "page_id": "p1"},
        ],
        author=HUMAN,
    )
    doc.apply_batch([text("p0-new", "p0 new")], author=HUMAN)
    p1_before = _state(doc, "p1")

    result = doc.restore_batch(mark, page_id="p0", author=HUMAN)
    assert _state(doc) == snapshot
    assert _state(doc, "p1") == p1_before, "the other page keeps everything"
    assert set(result.revision.touched) == {"p0"} and result.revision.pages == ("p0",)

    # The other page can be restored on its own, to a point after it was made.
    p1_made = next(e["rev"] for e in doc.history_page(page_id="p1")["entries"][::-1])
    doc.restore_batch(p1_made, page_id="p1", author=HUMAN)
    assert doc.page("p1").get("p1-too") is None and doc.page("p1").get("on-p1") is not None


def test_restore_defaults_to_the_active_page() -> None:
    doc = board()
    mark = _agent_work(doc)
    _draw(doc, "ink-1")
    doc.restore_batch(mark, author=HUMAN)
    assert doc.page(doc.active_page_id).get("ink-1") is None


# ---------------------------------------------------------------- who may restore


def test_an_agent_restoring_over_others_work_names_it_in_allow_foreign() -> None:
    doc = board()
    mark = _agent_work(doc)
    _draw(doc, "ink-1")
    doc.apply(op_from_dict({"op": "set_text_style", "text_id": "t2", "bold": True}))
    state = doc.to_dict()
    with pytest.raises(BatchError) as caught:
        doc.restore_batch(mark, author=B)
    assert set(caught.value.foreign) == {"ink-1", "t2"}
    assert doc.to_dict() == state
    # Naming only some is still a refusal naming the rest.
    with pytest.raises(BatchError) as caught:
        doc.restore_batch(mark, author=B, allow_foreign=["ink-1"])
    assert set(caught.value.foreign) == {"t2"}
    doc.restore_batch(mark, author=B, allow_foreign=["ink-1", "t2"])
    assert doc.page().get("ink-1") is None and not doc.page().texts["t2"].bold
    assert doc.changes_since(doc.revision - 1).revisions[-1].author == B


def test_an_agent_may_restore_what_only_it_wrote() -> None:
    doc = board()
    mark = doc.revision
    doc.apply_batch([text("mine", "mine"), shape("my-card")], author=A)
    doc.apply_batch([{"op": "set_text_content", "text_id": "mine", "content": "mine!"}], author=A)
    doc.restore_batch(mark, author=A)  # nothing foreign changes: no allow_foreign needed
    assert doc.page().get("mine") is None


def test_an_agent_restore_that_brings_back_a_person_object_needs_allow_foreign() -> None:
    doc = board()
    mark = doc.revision
    doc.apply_batch([{"op": "erase_stroke", "stroke_id": "s1"}], author=HUMAN)
    with pytest.raises(BatchError) as caught:
        doc.restore_batch(mark, author=A)
    assert caught.value.foreign == {"s1": None} or list(caught.value.foreign) == ["s1"]
    doc.restore_batch(mark, author=A, allow_foreign=["s1"])
    assert doc.page().get("s1") is not None and doc.page().strokes["s1"].author == HUMAN


def test_a_person_may_restore_over_anyone() -> None:
    doc = board()
    mark = _agent_work(doc)
    doc.apply_batch([text("b-note", "b")], author=B)
    doc.restore_batch(mark, author=HUMAN)
    assert doc.page().get("b-note") is None


# ---------------------------------------------------------------- what the boards are sent


def test_boards_hear_a_removal_as_a_batch_and_anything_else_as_a_rollback() -> None:
    doc = board()
    session = SketchSession(doc)
    heard: list[dict[str, Any]] = []
    session.subscribe(heard.append)
    heard.clear()
    mark = doc.revision

    doc.apply_batch([text("added", "added")], author=HUMAN)
    done = session.restore(mark, author=HUMAN)
    assert done["restored"] == mark and done["page"] == "p0" and done["rev"] == doc.revision
    assert [m["type"] for m in heard][-1] == "batch"
    assert heard[-1]["ops"][0]["op"] == "erase" and heard[-1]["note"] == f"restore to r{mark}"

    heard.clear()
    doc.apply_batch([{"op": "erase_stroke", "stroke_id": "s1"}], author=HUMAN)
    session.restore(mark, author=HUMAN)
    assert [m["type"] for m in heard] == ["rollback"]
    (entry,) = heard[-1]["pages"]
    assert entry["page_id"] == "p0" and "s1" in entry["set"]


def test_restore_payload_checks_its_fields() -> None:
    session = SketchSession(board())
    for payload in (
        {},
        {"rev": "1"},
        {"rev": True},
        {"rev": 1, "page": ""},
        {"rev": 1, "page": 3},
        {"rev": 1, "note": 3},
        {"rev": 1, "allow_foreign": "s1"},
        {"rev": 1, "allow_foreign": [1]},
        {"rev": 1, "extra": 1},
    ):
        with pytest.raises(BatchError):
            session.restore_payload(payload)


# ---------------------------------------------------------------- HTTP


def test_history_and_restore_over_http(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board(), ws=False) as host:
        mark = _agent_work(host.session.document)
        snapshot = _state(host.session.document)
        _draw(host.session.document, "ink-1")

        status, body = host.get("/api/history")
        assert status == 200 and body["entries"][-1]["rev"] == 1
        assert body["entries"][0]["rev"] == host.session.document.revision
        assert body["session_id"] == host.session.session_id
        status, body = host.get(f"/api/history?page=p0&limit=1&before={mark + 1}")
        assert [e["rev"] for e in body["entries"]] == [mark] and body["next_before"] == mark
        assert host.get("/api/history?limit=abc")[0] == 400
        assert host.get("/api/history?before=-1")[0] == 400

        # A write needs a token; a read on this machine does not.
        assert host.post("/api/history/restore", {"rev": mark}, token=None)[0] == 401
        assert host.post("/api/history/restore", {"rev": mark, "author": HUMAN})[0] == 200
        assert _state(host.session.document) == snapshot

        status, body = host.post("/api/history/restore", {"rev": 999, "author": HUMAN})
        assert status == 404 and body["error"] == "revert_refused" and body["reason"] == "unknown"
        status, body = host.post("/api/history/restore", {"rev": mark, "author": HUMAN})
        assert status == 409 and body["reason"] == "empty"
        status, body = host.post("/api/history/restore", {"rev": "x"})
        assert status == 400


def test_an_agent_over_http_is_held_to_allow_foreign(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board(), ws=False) as host:
        mark = host.session.document.revision
        host.session.document.apply_batch([text("p-note", "person")], author=HUMAN)
        status, body = host.post("/api/history/restore", {"rev": mark, "author": A})
        assert status == 400 and body["foreign"] == ["p-note"]
        status, body = host.post(
            "/api/history/restore", {"rev": mark, "author": A, "allow_foreign": ["p-note"]}
        )
        assert status == 200 and body["restored"] == mark and body["touched"] == {"p0": ["p-note"]}
        # An author the caller is not is refused, as for every write.
        assert (
            host.post("/api/history/restore", {"rev": mark, "author": "agent:x#9"}, token=None)[0]
            == 401
        )


# ---------------------------------------------------------------- the board's panel

NODE = shutil.which("node")
STATIC = Path(apeSketch.host.__file__).parent / "static"
needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")


@pytest.fixture(scope="module")
def panel() -> dict[str, Any]:
    if NODE is None:
        pytest.skip("node is not installed")
    done = subprocess.run(
        [NODE, str(Path(__file__).parent / "js" / "history_panel.mjs"), str(STATIC)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout)
    return result


@needs_node
def test_the_panel_is_lazy_and_filters_by_page(panel: dict[str, Any]) -> None:
    load = panel["load"]
    assert load["callsBeforeOpen"] == 0, "nothing is requested until the panel is opened"
    assert load["urls"] == [
        "/api/history?page=p0&limit=40",
        "/api/history?page=p0&before=8&limit=40",
        "/api/history?limit=40",
    ]
    assert load["count"] == 2 and load["nextBefore"] == 8
    assert panel["closedKeepsNothingSelected"] is None


@needs_node
def test_the_panel_highlights_what_the_selected_revision_touched(panel: dict[str, Any]) -> None:
    assert panel["helpers"]["ids"] == ["a", "tb"], "a table's cell is the table"
    assert panel["select"] == {
        "first": ["a", "tb"],
        "second": ["q"],
        "otherPage": [],
        "deselected": None,
    }


@needs_node
def test_the_panel_asks_twice_before_it_restores_or_undoes(panel: dict[str, Any]) -> None:
    act = panel["act"]
    assert act["armed"] == [True, False, False]
    assert [(p["url"], p["body"]) for p in act["posts"]] == [
        ("/api/history/restore", {"rev": 8, "page": "p0", "author": "web-x"}),
        ("/api/revert", {"rev": 8, "author": "web-x"}),
        ("/api/history/restore", {"rev": 3, "page": "p0", "author": "web-x"}),
    ]
    assert act["afterRestore"]["revision"] == 10 and not act["afterRestore"]["error"]
    assert "new revision r10" in act["afterRestore"]["message"]
    assert act["afterUndo"]["revision"] == 11
    assert act["refused"] == {
        "message": "revision 6 has no records any more",
        "error": True,
        "busy": False,
    }


@needs_node
def test_the_panel_asks_twice_before_it_forgets_the_history(panel: dict[str, Any]) -> None:
    purge = panel["purge"]
    assert purge["armed"] == [True, False]
    assert purge["posts"] == [
        {"method": "POST", "url": "/api/history/purge", "body": {"confirm": True}}
    ]
    assert purge["message"].startswith("history forgotten (2 revisions)") and not purge["error"]
    assert purge["entries"] == 0 and purge["selected"] is None and purge["stillArmed"] is None
    refused = panel["purgeRefused"]
    assert refused["error"] and "only a person" in refused["message"] and refused["entries"] == 1


@needs_node
def test_the_panel_polls_cheaply_and_drops_stale_answers(panel: dict[str, Any]) -> None:
    assert panel["pollClosed"] is False and panel["poll"]["closedCalls"] == 0
    assert panel["poll"] == {
        "closedCalls": 0,
        "same": False,
        "moved": True,
        "requestsForSame": 1,
        "shown": 6,
    }
    assert panel["stale"]["shown"] == ["board"]
    helpers = panel["helpers"]
    assert (helpers["you"], helpers["person"], helpers["agent"]) == ("you", "person", "agent:b#2")
    assert helpers["nowText"] == "just now" and helpers["minText"] == "5 min ago"
    assert helpers["unknownTime"] == ""


def test_the_board_page_carries_the_panel_and_the_host_serves_it(tmp_path: Path) -> None:
    html = (STATIC / "board.html").read_text(encoding="utf-8")
    assert 'id="dock-history"' in html and 'id="btn-history"' in html
    assert 'href="/historypanel.css"' in html
    with LiveHost(tmp_path / "root", document=board(), ws=False) as host:
        for name, kind in (("historypanel.js", "javascript"), ("historypanel.css", "css")):
            status, headers, body = host.raw("GET", f"/{name}")
            assert status == 200 and kind in headers["Content-Type"] and body


def test_the_answers_match_the_schema(tmp_path: Path) -> None:
    jsonschema = pytest.importorskip("jsonschema")
    schema = load_schema(BATCH_SCHEMA)

    def check(name: str, value: object) -> None:
        jsonschema.validate(value, {"$ref": f"#/$defs/{name}", "$defs": schema["$defs"]})

    with LiveHost(tmp_path / "root", document=board(), ws=False) as host:
        mark = _agent_work(host.session.document)
        _draw(host.session.document, "ink-1")
        status, listed = host.get("/api/history")
        assert status == 200
        check("history", listed)
        check("restore_request", {"rev": mark, "page": "p0", "note": "n"})
        status, done = host.post("/api/history/restore", {"rev": mark, "author": HUMAN})
        assert status == 200
        check("restore_result", done)
        check("history", host.get("/api/history?limit=1")[1])
        status, refused = host.post("/api/history/restore", {"rev": mark, "author": HUMAN})
        assert status == 409
        check("revert_refused", refused)
