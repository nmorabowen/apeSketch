"""What the history keeps, who may read it and who may drop it (ADR 0016 A2, the last paragraph).

The records hold every erased object as it was, and a save writes them, so:
an export leaves them out unless asked (``GET /api/export/json?history=1``);
a person, never an agent, can purge them (``POST /api/history/purge``), which
also rewrites the saved file. And the two rules that depend on who is asking:
a person's undo of ``delete_page`` may bring an agent's objects back under
their author, and a new agent is never handed an actor the history still names.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

import apeSketch.host
from apeSketch.agent.local import free_actor
from apeSketch.document import Document
from apeSketch.errors import BatchError, RevertError, StaleError
from apeSketch.ops import AppendPoints, BeginStroke, EndStroke
from apeSketch.session import SketchSession
from apeSketch.types import InkPoint
from livehost import LiveHost
from revkit import HUMAN, A, board, shape, text

NODE = shutil.which("node")
STATIC = Path(apeSketch.host.__file__).parent / "static"
SECRET = "a sentence the person erased"


def _batch(host: LiveHost, ops: list[dict[str, Any]], author: str = HUMAN) -> dict[str, Any]:
    """One batch through ``POST /api/ops``, read at the revision the board is at."""
    revision = host.session.document.revision
    status, made = host.post(
        "/api/ops",
        {
            "ops": ops,
            "author": author,
            "base_revision": revision,
            "idempotency_key": f"k{revision}",
        },
    )
    assert status == 200, made
    return made


def _erased_secret(host: LiveHost) -> int:
    """A text with ``SECRET`` made and erased again; the revision that erased it."""
    _batch(host, [text("gone", SECRET, 700)])
    return int(_batch(host, [{"op": "erase_text", "text_id": "gone"}])["rev"])


def _export(host: LiveHost, query: str = "") -> tuple[str, dict[str, Any]]:
    status, _, raw = host.raw("GET", f"/api/export/json{query}")
    assert status == 200
    body = raw.decode("utf-8")
    return body, json.loads(body)


# ---------------------------------------------------------------- export


def test_an_export_leaves_the_erased_content_out_unless_asked(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board()) as host:
        _erased_secret(host)
        body, data = _export(host)
        assert SECRET not in body and "records" not in data
        assert data["history"], "the journal (ids only) is still the file's history"
        assert Document.from_dict(data).page().to_dict() == host.session.document.page().to_dict()
        for query in ("?history=0", "?history="):
            assert SECRET not in _export(host, query)[0]
        asked, with_records = _export(host, "?history=1")
        assert SECRET in asked and with_records["records"]


def test_to_dict_can_leave_the_records_out() -> None:
    doc = board()
    doc.apply_batch([text("gone", SECRET, 700)], author=HUMAN)
    doc.apply_batch([{"op": "erase_text", "text_id": "gone"}], author=HUMAN)
    assert SECRET in json.dumps(doc.to_dict())  # a save keeps them (A2)
    plain = doc.to_dict(records=False)
    assert SECRET not in json.dumps(plain) and "records" not in plain and plain["history"]
    assert "history" not in doc.to_dict(history=False)


# ---------------------------------------------------------------- purge


def test_a_person_purges_the_history_and_the_saved_file(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board()) as host:
        erased = _erased_secret(host)
        pages = {page.page_id: page.to_dict() for page in host.session.document.pages()}
        revision = host.session.document.revision
        with host.ws() as person:
            status, answer = host.post("/api/history/purge", {"confirm": True})
            assert status == 200, answer
            assert answer["purged"] >= 3 and answer["revision"] == revision
            heard = person.recv_until(lambda m: m["type"] == "history_purged")
            assert heard[-1]["rev"] == revision
        # The board is as it was, at the same revision; the history is empty.
        document = host.session.document
        assert document.revision == revision
        assert {page.page_id: page.to_dict() for page in document.pages()} == pages
        status, listing = host.get("/api/history")
        assert status == 200 and listing["entries"] == []
        status, refused = host.post("/api/revert", {"rev": erased, "author": HUMAN})
        assert status == 409 and refused["reason"] == "no_records"
        assert "purged" in refused["message"]
        assert SECRET not in _export(host, "?history=1")[0]
        # The saved file was rewritten at once: nothing waits for the autosave.
        saved = [path for path in host.paths.sessions.rglob("*.json")]
        assert saved, "the purge saved the board"
        for path in saved:
            assert SECRET not in path.read_text(encoding="utf-8")
        # History starts again from here.
        made = _batch(host, [text("new", "after", 720)])
        status, back = host.post("/api/revert", {"rev": made["rev"], "author": HUMAN})
        assert status == 200, back


def test_an_agent_may_not_purge_the_history(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board()) as host:
        _erased_secret(host)
        actor = {"X-ApeSketch-Actor": A, "Authorization": f"Bearer {host.auth.grant(A)}"}
        status, body = host.post("/api/history/purge", {"confirm": True}, token=None, headers=actor)
        assert status == 403 and "only a person" in body["message"]
        status, body = host.post(
            "/api/history/purge", {"confirm": True}, token=host.auth.agent_token
        )
        assert status == 403
        status, _ = host.post("/api/history/purge", {"confirm": True}, token=None)
        assert status == 401
        # A person who did not say so plainly is not taken at their word either.
        for body_sent in ({}, {"confirm": "yes"}, {"confirm": True, "page": "p0"}):
            status, body = host.post("/api/history/purge", body_sent)
            assert status == 400, body
        assert SECRET in _export(host, "?history=1")[0]  # nothing was purged


def test_a_purge_forgets_what_was_erased_everywhere() -> None:
    session = SketchSession(board())
    doc = session.document
    made = doc.apply_batch([text("a-note", SECRET, 700)], author=A).rev
    doc.apply_batch([{"op": "erase_text", "text_id": "a-note"}], author=HUMAN)
    doc.apply_batch([{"op": "delete_page", "page_id": "pg2", "force": True}], author=HUMAN)
    restore = {**text("a-note", SECRET, 700), "author": A}
    assert doc.may_restore(restore)  # a person's undo may bring the agent's text back
    heard: list[dict[str, Any]] = []
    session.subscribe(heard.append)
    answer = session.purge_history()
    assert answer["purged"] == 4 and [m["type"] for m in heard] == ["history_purged"]
    assert not doc.may_restore(restore)  # the erased object is not remembered any more
    assert SECRET not in json.dumps(doc.to_dict())
    assert doc.history_page()["entries"] == [] and doc.changes_since(doc.revision).revisions == ()
    with pytest.raises(RevertError) as gone:
        doc.revert_batch(made, author=HUMAN)
    assert gone.value.reason == "no_records"
    # A batch read before the purge is stale: the journal no longer reaches its base.
    with pytest.raises(StaleError):
        doc.apply_batch([shape("late", 10)], author=A, base_revision=made)


# ---------------------------------------------------------------- a deleted page, undone


needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")


def _board_undo(doc: dict[str, Any], op: dict[str, Any]) -> list[dict[str, Any]]:
    """The ops the board's Undo sends for ``op`` on the snapshot ``doc`` (history.js)."""
    assert NODE is not None
    done = subprocess.run(
        [NODE, str(Path(__file__).parent / "js" / "invert_op.mjs"), str(STATIC)],
        input=json.dumps({"doc": doc, "op": op}),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    ops: list[dict[str, Any]] = json.loads(done.stdout)
    return ops


@needs_node
def test_a_person_undoes_deleting_a_page_that_holds_an_agents_work(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root", document=board()) as host:
        _batch(
            host,
            [
                {"op": "add_page", "page_id": "calc", "name": "Calc"},
                text("", "agent note", 10, page_id="calc"),
                shape("", 300, page_id="calc"),
                {
                    "op": "add_frame",
                    "frame_id": "",
                    "x": 0,
                    "y": 0,
                    "width": 900,
                    "height": 400,
                    "children": ["$1", "$2"],
                    "page_id": "calc",
                },
                {"op": "group", "group_id": "a-group", "ids": ["$1", "$2"], "page_id": "calc"},
                {"op": "set_lock", "ids": ["$1"], "locked": True, "page_id": "calc"},
            ],
            author=A,
        )
        document = host.session.document
        was = document.page("calc").to_dict()
        order = document.page_ids()
        with host.ws() as person:
            delete = {"op": "delete_page", "page_id": "calc", "force": True}
            undo = _board_undo(person.snapshot["document"], delete)
            assert undo[0]["op"] == "add_page"
            assert {op.get("author") for op in undo if "author" in op} == {A}
            person.send({"type": "op", "op": delete})
            person.send({"type": "ops", "ops": undo})
            # The host answers a refusal to the sender; here it must not.
            status, _ = host.get("/api/history")  # a round trip: both messages were handled
            for _ in range(200):
                if "calc" in document.page_ids() and document.page("calc").z_order:
                    break
                try:
                    message = person.recv(timeout=0.05)
                except TimeoutError:
                    continue
                assert message["type"] != "error", message
        assert document.page_ids() == order
        back = document.page("calc").to_dict()
        assert back == was  # the agent's objects, under the agent's name, grouped, framed, locked
        assert {obj.author for obj in document.page("calc").objects()} == {A}


def test_an_undo_of_a_deleted_page_cannot_put_new_words_under_an_agents_name() -> None:
    doc = board()
    doc.apply_batch(
        [
            {"op": "add_page", "page_id": "calc"},
            text("a-note", "agent note", 10, page_id="calc"),
        ],
        author=A,
    )
    doc.apply_batch([{"op": "delete_page", "page_id": "calc", "force": True}], author=HUMAN)
    add_page = {"op": "add_page", "page_id": "calc", "position": 3}
    same = {**text("a-note", "agent note", 10, page_id="calc"), "author": A}
    other = {**text("a-note", "words the agent never wrote", 10, page_id="calc"), "author": A}
    extra = {**text("a-more", "agent note", 10, page_id="calc"), "author": A}
    assert doc.may_restore(same, [add_page, same])
    assert not doc.may_restore(same)  # alone, the page is not there to put it on
    assert not doc.may_restore(other, [add_page, other])
    assert not doc.may_restore(extra, [add_page, same, extra])  # an object the page never held
    assert doc.may_restore(same, [add_page, same, extra])
    # A page that was never deleted gives no such leave.
    fresh = {**text("a-note", "agent note", 10, page_id="pg9"), "author": A}
    assert not doc.may_restore(fresh, [{"op": "add_page", "page_id": "pg9"}, fresh])


def test_an_erased_group_or_framed_object_comes_back_with_its_structure() -> None:
    # The board re-creates the object, then puts it back in its group and frame and
    # locks it: the message as a whole restores it, though the first op alone does not.
    doc = board()
    doc.apply_batch(
        [
            text("a-1", "one", 500),
            text("a-2", "two", 560),
            {"op": "group", "group_id": "a-g", "ids": ["a-1", "a-2"]},
            {"op": "set_lock", "ids": ["a-1"], "locked": True},
        ],
        author=A,
    )
    doc.apply_batch([{"op": "set_lock", "ids": ["a-1"], "locked": False}], author=HUMAN)
    kept = doc.page().get("a-1").to_dict()
    doc.apply_batch([{"op": "erase", "ids": ["a-1"]}], author=HUMAN)
    plain = {**text("a-1", "one", 500), "author": A}
    regroup = {"op": "group", "group_id": "a-g", "ids": ["a-1", "a-2"]}
    assert not doc.may_restore(plain)  # alone it is not the object erased: no group
    assert doc.may_restore(plain, [plain, regroup])
    reworded = {**plain, "content": "other"}
    assert not doc.may_restore(reworded, [reworded, regroup])
    doc.apply_batch([plain, regroup])
    assert doc.page().get("a-1").to_dict() == {**kept, "z": doc.page().get("a-1").z}


# ---------------------------------------------------------------- actors


def test_a_new_agent_is_not_handed_an_actor_the_log_still_names() -> None:
    old = "agent:claude#1"
    doc = board()
    rev = doc.apply_batch(
        [{"op": "set_text_content", "text_id": "t1", "content": "agent wording"}],
        author=old,
        allow_foreign=["t1"],
    ).rev
    # The person draws until the journal a save keeps no longer reaches the agent's batch.
    doc.history_save_limit = 50
    for stroke_no in range(4):
        sid = f"ink{stroke_no}"
        doc.apply(BeginStroke(stroke_id=sid, author=HUMAN))
        for point in range(30):
            doc.apply(
                AppendPoints(stroke_id=sid, points=(InkPoint(float(point), 1.0, point, 0.5),))
            )
        doc.apply(EndStroke(stroke_id=sid))
    loaded = Document.from_dict(json.loads(json.dumps(doc.to_dict())))
    assert old not in {r.author for r in loaded.changes_since(loaded.revision - 5).revisions}
    assert loaded.revision_records(rev) is not None  # it can still be rolled back
    assert old in loaded.authors()
    actor = free_actor("claude", sorted(loaded.authors()))
    assert actor == "agent:claude#2"
    with pytest.raises(BatchError) as foreign:
        loaded.revert_batch(rev, author=actor)  # not its own: allow_foreign, as for anyone's
    assert "t1" in foreign.value.foreign


def test_the_host_reads_the_recorded_log_when_it_assigns_an_actor(tmp_path: Path) -> None:
    doc = board()
    doc.apply_batch([text("a-note", "by an agent", 700)], author="agent:claude#3")
    doc.apply_batch([{"op": "erase_text", "text_id": "a-note"}], author=HUMAN)
    doc.history_save_limit = 1
    loaded = Document.from_dict(json.loads(json.dumps(doc.to_dict())))
    # Neither on the page nor in the journal: only the records know the actor.
    assert all(obj.author != "agent:claude#3" for obj in loaded.page().objects())
    with LiveHost(tmp_path / "root", document=loaded) as host:
        status, body = host.post(
            "/api/agents/attach", {"client": "claude"}, token=host.auth.agent_token
        )
        assert status == 200, body
        assert body["actor"] == "agent:claude#4"
