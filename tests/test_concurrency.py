"""Several writers on one board at once (ADR 0016 §9, spec 0.2).

Real concurrency: threads over HTTP and WebSocket clients against a throwaway
in-process host (``livehost.LiveHost``).
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from apeSketch.document import Document
from apeSketch.errors import StaleError
from apeSketch.ops import AddText, SetTextStyle
from apeSketch.session import SketchSession
from livehost import LiveHost

WRITES = 200  # per agent: half single ops, half batches
STROKES = 60
PTS = [[1, 2, 0, 0.5], [30, 40, 16, 0.5]]
A = "agent:a#1"
B = "agent:b#2"


@pytest.fixture
def host(tmp_path: Path) -> Any:
    with LiveHost(tmp_path / "root") as live:
        yield live


def _text(text_id: str = "", **fields: Any) -> dict[str, Any]:
    return {"op": "add_text", "text_id": text_id, "content": "x", "width": 100, "height": 30,
            **fields}


def _stroke(stroke_id: str = "", **fields: Any) -> dict[str, Any]:
    return {"op": "add_stroke", "stroke_id": stroke_id, "points": PTS, **fields}


def _together(*jobs: Callable[[], Any]) -> list[Any]:
    """Run ``jobs`` at the same moment, each on its own thread; return their results."""
    barrier = threading.Barrier(len(jobs))
    results: list[Any] = [None] * len(jobs)
    errors: list[BaseException] = []

    def run(index: int, job: Callable[[], Any]) -> None:
        try:
            barrier.wait(10)
            results[index] = job()
        except BaseException as exc:  # noqa: BLE001 - reported below, on the test's thread
            errors.append(exc)

    threads = [threading.Thread(target=run, args=(i, job)) for i, job in enumerate(jobs)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert not errors, errors
    assert not any(thread.is_alive() for thread in threads)
    return results


def _replay(messages: list[dict[str, Any]]) -> Document:
    """Rebuild the board from what a client was sent, as a client would."""
    replica = Document()
    for message in messages:
        if message["type"] == "op":
            replica.apply_dict(message["op"])
        else:
            assert message["type"] == "batch"
            replica.apply_batch(message["ops"])
    return replica


def test_two_agents_over_http_and_a_pen_over_ws_lose_nothing(host: LiveHost) -> None:
    agent_revs: dict[str, list[int]] = {"a": [], "b": []}
    failures: list[tuple[str, int, int, dict[str, Any]]] = []

    def agent(name: str) -> None:
        author = f"agent:{name}#1"
        base = 0
        for i in range(WRITES):
            if i % 2 == 0:
                status, body = host.post("/api/op", _text(f"{name}-op-{i}", author=author))
            else:
                # Based on this agent's last write: everyone else has written since.
                status, body = host.post(
                    "/api/ops",
                    {
                        "base_revision": base,
                        "idempotency_key": f"{name}-{i}",
                        "author": author,
                        "note": f"{name} batch {i}",
                        "ops": [
                            _text(),
                            _stroke(),
                            {"op": "set_text_style", "text_id": "$0", "bold": True},
                            {"op": "transform_text", "text_id": f"{name}-op-{i - 1}", "x": i,
                             "y": i, "width": 50, "height": 20},
                        ],
                    },
                )
            if status != 200:
                failures.append((name, i, status, body))
                return
            agent_revs[name].append(body["rev"])
            base = body["rev"]

    pen_messages = 0

    def pen() -> None:
        nonlocal pen_messages
        with host.ws() as tablet:
            for n in range(STROKES):
                sid = f"pen-{n}"
                begin = {"op": "begin_stroke", "stroke_id": sid, "author": "tablet"}
                appends = [
                    {"op": "append_points", "stroke_id": sid, "points": PTS} for _ in range(3)
                ]
                end = {"op": "end_stroke", "stroke_id": sid}
                if n % 10 == 9:
                    # The board client's batched upload: one revision.
                    tablet.send({"type": "ops", "ops": [begin, *appends, end]})
                    pen_messages += 1
                else:
                    for op in (begin, *appends, end):
                        tablet.send({"type": "op", "op": op})
                        pen_messages += 1
            # A batch with a reply: when it answers, everything before it was applied.
            tablet.send({"type": "batch", "base_revision": 0, "idempotency_key": "pen-done",
                         "author": "tablet", "ops": [_stroke("pen-last")]})
            pen_messages += 1
            reply = tablet.recv_until(lambda m: m["type"] in ("batch_result", "error"), 60)[-1]
            assert reply["type"] == "batch_result", reply

    snapshots: list[dict[str, Any]] = []
    writers_done = threading.Event()

    def reader() -> None:
        while not writers_done.is_set():
            status, snapshot = host.get("/api/snapshot")
            assert status == 200
            snapshots.append(snapshot)

    with host.ws() as watcher:
        assert watcher.snapshot["rev"] == 0
        reading = threading.Thread(target=reader)
        reading.start()
        try:
            _together(lambda: agent("a"), lambda: agent("b"), pen)
        finally:
            writers_done.set()
            reading.join(30)
        assert failures == []

        expected = 2 * WRITES + pen_messages
        assert host.session.document.revision == expected
        broadcasts = watcher.recv_until(lambda m: m.get("rev") == expected, 30)

    # Broadcasts arrive in revision order: each revision once, none missing.
    assert [m["rev"] for m in broadcasts] == list(range(1, expected + 1))
    assert {m["type"] for m in broadcasts} == {"op", "batch"}

    # Revisions are monotonic for each writer and nobody shares one.
    for revs in agent_revs.values():
        assert len(revs) == WRITES and revs == sorted(set(revs))
    assert not set(agent_revs["a"]) & set(agent_revs["b"])

    # No lost op: the board holds every object every writer made, whole.
    page = host.session.document.page()
    for name in ("a", "b"):
        author = f"agent:{name}#1"
        own_texts = [t for t in page.texts.values() if t.author == author]
        own_strokes = [s for s in page.strokes.values() if s.author == author]
        assert len(own_texts) == WRITES and len(own_strokes) == WRITES // 2
        assert {f"{name}-op-{i}" for i in range(0, WRITES, 2)} <= set(page.texts)
        assert sum(t.bold for t in own_texts) == WRITES // 2
        assert all(page.texts[f"{name}-op-{i - 1}"].x == i for i in range(1, WRITES, 2))
    assert len(page.z_order) == len(set(page.z_order)) == 2 * (WRITES + WRITES // 2) + STROKES + 1
    for n in range(STROKES):
        stroke = page.strokes[f"pen-{n}"]
        assert (len(stroke.points), stroke.open, stroke.author) == (6, False, "tablet")

    # A client that applied the broadcasts in order has the host's board.
    replica = _replay(broadcasts)
    assert replica.revision == expected
    assert replica.to_dict()["pages"] == host.session.document.to_dict()["pages"]

    # Every snapshot taken meanwhile is one whole revision.
    assert snapshots
    for snapshot in snapshots:
        assert snapshot["rev"] == snapshot["document"]["revision"]
        loaded = Document.from_dict(snapshot["document"])
        assert len(loaded.page().z_order) == len(loaded.page().objects())
    assert [s["rev"] for s in snapshots] == sorted(s["rev"] for s in snapshots)

    # The journal names who wrote what.
    changes = host.session.document.changes_since(0)
    assert changes.complete and [r.rev for r in changes.revisions] == list(range(1, expected + 1))
    by_author: dict[str, int] = {}
    for record in changes.revisions:
        by_author[record.author] = by_author.get(record.author, 0) + 1
    assert by_author["agent:a#1"] == by_author["agent:b#1"] == WRITES
    # Live ink carries the author of the stroke it continues.
    assert by_author["tablet"] == 5 * (STROKES - STROKES // 10) + 1
    # An attached agent's single op is a batch of one (ADR 0016 §9: author stamped).
    assert sum(r.kind == "batch" for r in changes.revisions) == 2 * WRITES + STROKES // 10 + 1


def test_writers_on_many_threads_broadcast_in_revision_order() -> None:
    session = SketchSession()
    seen: list[int] = []
    session.subscribe(lambda message: seen.append(message["rev"]))
    returned: list[list[int]] = [[] for _ in range(8)]

    def writer(n: int) -> Callable[[], None]:
        def run() -> None:
            for i in range(150):
                if i % 3 == 0:
                    rev = session.apply_batch([_text(), _stroke()], author=f"agent:w#{n}")["rev"]
                elif i % 3 == 1:
                    rev = session.apply(
                        AddText(text_id=f"w{n}-{i}", content="x", x=0, y=0, width=9, height=9)
                    )["rev"]
                else:
                    rev = session.apply_many_dicts([_text(f"w{n}-{i}"), _stroke(f"w{n}-s{i}")])[
                        "rev"
                    ]
                returned[n].append(rev)

        return run

    _together(*(writer(n) for n in range(8)))
    total = 8 * 150
    assert session.document.revision == total
    assert seen == list(range(1, total + 1))
    assert sorted(rev for revs in returned for rev in revs) == list(range(1, total + 1))
    assert all(revs == sorted(revs) for revs in returned)
    assert len(session.document.page().z_order) == 8 * (50 * 2 + 50 + 50 * 2)


def test_two_agents_on_the_same_base_and_disjoint_objects_both_commit(host: LiveHost) -> None:
    host.post("/api/op", _text("t-a", author=A))
    host.post("/api/op", _text("t-b", author=B))
    base = host.get("/api/snapshot")[1]["rev"]
    assert base == 2

    def write(author: str, own: str, key: str) -> Callable[[], tuple[int, dict[str, Any]]]:
        body = {
            "base_revision": base,
            "idempotency_key": key,
            "author": author,
            "ops": [{"op": "set_text_content", "text_id": own, "content": f"by {author}"},
                    _text()],
        }
        return lambda: host.post("/api/ops", body)

    first, second = _together(write(A, "t-a", "ka"), write(B, "t-b", "kb"))
    assert first[0] == second[0] == 200
    # One of them landed on the other's revision: it was rebased.
    assert {first[1]["rev"], second[1]["rev"]} == {3, 4}
    page = host.session.document.page()
    assert (page.texts["t-a"].content, page.texts["t-b"].content) == (f"by {A}", f"by {B}")
    assert first[1]["ids"] != second[1]["ids"]


def test_two_agents_on_the_same_object_one_is_stale_and_retries(host: LiveHost) -> None:
    host.post("/api/op", _text("t-shared", author=A))
    base = host.get("/api/snapshot")[1]["rev"]

    def body(key: str, content: str, revision: int) -> dict[str, Any]:
        return {
            "base_revision": revision,
            "idempotency_key": key,
            "author": A,
            "ops": [{"op": "set_text_content", "text_id": "t-shared", "content": content},
                    _text(f"extra-{key}")],
        }

    answers = _together(
        lambda: host.post("/api/ops", body("k1", "first writer", base)),
        lambda: host.post("/api/ops", body("k2", "second writer", base)),
    )
    statuses = sorted(status for status, _ in answers)
    assert statuses == [200, 409]
    stale = next(body for status, body in answers if status == 409)
    assert stale["error"] == "stale" and stale["revision"] == base + 1
    assert stale["changed"] == ["t-shared"] and stale["pages"] == []
    # All or none: the loser's other op did not land either.
    loser = "k1" if answers[0][0] == 409 else "k2"
    assert f"extra-{loser}" not in host.session.document.page().texts

    # Read again, then retry on the new revision (same key: the refusal was not remembered).
    snapshot = host.get("/api/snapshot")[1]
    assert snapshot["rev"] == stale["revision"]
    status, result = host.post("/api/ops", body(loser, "after re-read", snapshot["rev"]))
    assert status == 200 and result["rev"] == base + 2
    assert host.session.document.page().texts["t-shared"].content == "after re-read"


def test_a_pen_stroke_between_read_and_batch_does_not_make_the_batch_stale(
    host: LiveHost,
) -> None:
    host.post("/api/op", _text("t-agent", author=A))
    host.post("/api/op", _stroke("s-old", author="tablet"))
    base = host.get("/api/snapshot")[1]["rev"]

    # The person draws a new stroke and adds to nothing else.
    with host.ws() as tablet, host.ws() as watcher:
        for op in (
            {"op": "begin_stroke", "stroke_id": "s-pen", "author": "tablet"},
            {"op": "append_points", "stroke_id": "s-pen", "points": PTS},
            {"op": "end_stroke", "stroke_id": "s-pen"},
        ):
            tablet.send({"type": "op", "op": op})
        watcher.recv_until(lambda m: m.get("rev") == base + 3)

    status, result = host.post(
        "/api/ops",
        {
            "base_revision": base,
            "idempotency_key": "k1",
            "author": A,
            "ops": [{"op": "set_text_content", "text_id": "t-agent", "content": "still fine"},
                    _text()],
        },
    )
    assert status == 200 and result["rev"] == base + 4

    # A batch that touches that stroke is stale, and the stroke is not rewritten.
    status, stale = host.post(
        "/api/ops",
        {
            "base_revision": base,
            "idempotency_key": "k2",
            "author": A,
            "allow_foreign": ["s-pen", "s-old"],
            "ops": [{"op": "move_strokes", "stroke_ids": ["s-old", "s-pen"], "dx": 50, "dy": 50}],
        },
    )
    assert status == 409 and stale["changed"] == ["s-pen"] and stale["revision"] == base + 4
    page = host.session.document.page()
    assert [p.to_list() for p in page.strokes["s-pen"].points] == [
        [float(v) for v in point] for point in PTS
    ]
    assert page.strokes["s-old"].points[0].x == 1.0


def test_two_agents_adding_the_same_id_the_second_is_refused(host: LiveHost) -> None:
    def add(author: str, key: str) -> Callable[[], tuple[int, dict[str, Any]]]:
        body = {"base_revision": 0, "idempotency_key": key, "author": author,
                "ops": [_text(f"own-{key}"), _text("t-same")]}
        return lambda: host.post("/api/ops", body)

    answers = _together(add(A, "ka"), add(B, "kb"))
    assert sorted(status for status, _ in answers) == [200, 400]
    refused = next(body for status, body in answers if status == 400)
    assert refused["index"] == 1 and "'t-same' already exists" in refused["error"]
    page = host.session.document.page()
    winner = A if answers[0][0] == 200 else B
    assert page.texts["t-same"].author == winner  # never overwritten
    assert len(page.texts) == 2 and host.session.document.revision == 1


def test_empty_ids_from_concurrent_writers_are_distinct(host: LiveHost) -> None:
    def add(author: str, name: str) -> Callable[[], list[str]]:
        def run() -> list[str]:
            got: list[str] = []
            for i in range(40):
                status, body = host.post(
                    "/api/ops",
                    {"base_revision": 0, "idempotency_key": f"{name}-{i}", "author": author,
                     "ops": [_text(), _stroke(), {"op": "set_text_style", "text_id": "$0",
                                                 "italic": True}]},
                )
                assert status == 200, body
                assert sorted(body["ids"]) == ["0", "1"]
                got.extend(body["ids"].values())
            return got

        return run

    # Two connections of one client share an author until the host numbers them (spec 0.7).
    same_1, same_2, other, person = _together(
        add("agent:bot", "y1"), add("agent:bot", "y2"), add(B, "b"), add("", "h")
    )
    every = [*same_1, *same_2, *other, *person]
    assert len(every) == len(set(every)) == 4 * 80
    assert {i.rsplit("-", 1)[0] for i in same_1 + same_2} == {"agent-bot"}
    assert {i.rsplit("-", 1)[0] for i in other} == {"agent-b-2"}
    assert {i.rsplit("-", 1)[0] for i in person} == {"h"}
    page = host.session.document.page()
    assert set(every) == set(page.z_order)
    assert all(text.italic for text in page.texts.values())


def test_agent_b_erasing_agent_as_text_needs_allow_foreign(host: LiveHost) -> None:
    status, made = host.post(
        "/api/ops",
        {"base_revision": 0, "idempotency_key": "a1", "author": A, "ops": [_text()]},
    )
    assert status == 200
    text_id = made["ids"]["0"]
    erase = {"base_revision": made["rev"], "idempotency_key": "b1", "author": B,
             "ops": [{"op": "erase_text", "text_id": text_id}]}

    status, refused = host.post("/api/ops", erase)
    assert status == 400
    assert refused["foreign"] == [text_id] and refused["index"] == 0
    assert text_id in refused["error"] and "allow_foreign" in refused["error"]
    assert text_id in host.session.document.page().texts

    status, result = host.post("/api/ops", {**erase, "allow_foreign": [text_id]})
    assert status == 200 and result["rev"] == made["rev"] + 1
    assert text_id not in host.session.document.page().texts
    # The person is never asked.
    host.post("/api/op", _text("t-b", author=B))
    assert host.post("/api/ops", {"base_revision": 3, "idempotency_key": "h1",
                                  "author": "human",
                                  "ops": [{"op": "erase_text", "text_id": "t-b"}]})[0] == 200


def test_the_same_batch_sent_by_many_at_once_applies_once(host: LiveHost) -> None:
    seen: list[dict[str, Any]] = []
    host.session.subscribe(seen.append)
    body = {"base_revision": 0, "idempotency_key": "retry-storm", "author": A,
            "ops": [_text(), _stroke()]}
    answers = _together(*(lambda: host.post("/api/ops", body) for _ in range(8)))
    assert all(answer == (200, {"rev": 1, "ids": {"0": "agent-a-1-1", "1": "agent-a-1-2"},
                                "applied": 2}) for answer in answers)
    assert host.session.document.revision == 1 and len(seen) == 1
    assert len(host.session.document.page().z_order) == 2


def test_a_reader_never_sees_half_a_revision_while_writers_run() -> None:
    session = SketchSession()
    session.apply(AddText(text_id="t-0", content="x", x=0, y=0, width=9, height=9))
    stop = threading.Event()
    problems: list[str] = []

    def read() -> None:
        while not stop.is_set():
            snapshot = session.snapshot_message()
            document = snapshot["document"]
            page = document["pages"]["p0"]
            ids = [*page["strokes"], *page["images"], *page["texts"]]
            if snapshot["rev"] != document["revision"]:
                problems.append("rev and document disagree")
            if sorted(ids) != sorted(page["z_order"]):
                problems.append("z_order and the object maps disagree")
            # Every batch adds a text and its stroke together: never one without the other.
            if len(page["texts"]) - 1 != len(page["strokes"]):
                problems.append("half a batch")

    def write() -> None:
        try:
            for i in range(300):
                session.apply_batch([_text(f"t-{i + 1}"), _stroke(f"s-{i + 1}")])
                session.apply(SetTextStyle(text_id="t-0", bold=i % 2 == 0))
        finally:
            stop.set()

    _together(read, read, write)
    assert problems == []
    assert session.document.revision == 601


# ---------------------------------------------------------------- frames and groups (spec item 10)
#
# An op that moves a frame or a group changes its members too, so its footprint
# names them: a batch that edits a member, read before the move, is stale (and
# the other way round). Writers on objects the move does not carry still rebase.


def _framed() -> tuple[Document, int]:
    doc = Document()
    doc.apply_batch(
        [
            _text("t-in", x=10, y=10),
            _stroke("s-in"),
            _text("t-out", x=900, y=900),
            {"op": "add_frame", "frame_id": "f", "x": 0, "y": 0, "width": 300, "height": 200,
             "children": ["t-in", "s-in"]},
        ],
        author=A,
    )
    return doc, doc.revision


MOVE_FRAME = {"op": "move", "ids": ["f"], "dx": 40, "dy": 0}
EDIT_CHILD = {"op": "set_text_content", "text_id": "t-in", "content": "edited"}


@pytest.mark.parametrize("first", ["move", "edit"])
def test_moving_a_frame_and_editing_a_child_from_one_base_one_is_stale(first: str) -> None:
    doc, base = _framed()
    batches = {"move": [MOVE_FRAME], "edit": [EDIT_CHILD]}
    second = "edit" if first == "move" else "move"
    doc.apply_batch(batches[first], base_revision=base, author=A)
    with pytest.raises(StaleError) as stale:
        doc.apply_batch(
            batches[second], base_revision=base, author=B, allow_foreign=["f", "t-in", "s-in"]
        )
    assert "t-in" in stale.value.changed
    assert stale.value.revision == base + 1


def test_moving_a_group_and_restyling_a_member_from_one_base_one_is_stale() -> None:
    doc, _ = _framed()
    doc.apply_dict({"op": "group", "group_id": "g", "ids": ["t-out", "s-in"]})
    base = doc.revision
    doc.apply_batch([{"op": "set_text_style", "text_id": "t-out", "bold": True}],
                    base_revision=base, author=A)
    # Naming the stroke moves the whole group, the restyled text with it.
    with pytest.raises(StaleError) as stale:
        doc.apply_batch([{"op": "move", "ids": ["s-in"], "dx": 1, "dy": 1}],
                        base_revision=base, author=A)
    assert list(stale.value.changed) == ["t-out"]


def test_a_child_added_after_the_read_makes_a_frame_move_stale() -> None:
    doc, base = _framed()
    doc.apply_batch([{"op": "set_frame", "frame_id": "f", "add": ["t-out"]}],
                    base_revision=base, author=A)
    # The mover read the frame without t-out; the frame changed since: stale.
    with pytest.raises(StaleError) as stale:
        doc.apply_batch([MOVE_FRAME], base_revision=base, author=A)
    assert "f" in stale.value.changed


def test_a_frame_move_rebases_over_an_edit_to_an_object_it_does_not_carry() -> None:
    doc, base = _framed()
    doc.apply_batch([{"op": "set_text_content", "text_id": "t-out", "content": "elsewhere"}],
                    base_revision=base, author=A)
    result = doc.apply_batch([MOVE_FRAME], base_revision=base, author=A)
    assert result.rebased
    page = doc.page()
    assert page.texts["t-in"].x == 50 and page.texts["t-out"].x == 900
    # The journal names what the move carried, for the next writer's check.
    with pytest.raises(StaleError) as stale:
        doc.apply_batch(
            [{"op": "erase_stroke", "stroke_id": "s-in"}], base_revision=base + 1, author=A
        )
    assert list(stale.value.changed) == ["s-in"]


def test_an_agent_moving_a_frame_must_list_the_foreign_children_it_carries() -> None:
    doc, base = _framed()
    with pytest.raises(Exception, match="t-in|s-in|foreign|allow_foreign"):
        doc.apply_batch([MOVE_FRAME], base_revision=base, author=B, allow_foreign=["f"])
    doc.apply_batch([MOVE_FRAME], base_revision=base, author=B, allow_foreign=["f", "t-in", "s-in"])
    assert doc.page().texts["t-in"].x == 50


def test_two_agents_over_http_moving_a_frame_and_editing_its_child(host: LiveHost) -> None:
    status, made = host.post(
        "/api/ops",
        {
            "base_revision": host.get("/api/snapshot")[1]["rev"],
            "idempotency_key": "seed",
            "author": A,
            "ops": [
                _text("t-in", x=10, y=10),
                {"op": "add_frame", "frame_id": "f", "x": 0, "y": 0, "width": 300, "height": 200,
                 "children": ["t-in"]},
            ],
        },
    )
    assert status == 200
    base = made["rev"]

    def body(key: str, op: dict[str, Any]) -> dict[str, Any]:
        return {"base_revision": base, "idempotency_key": key, "author": A, "ops": [op]}

    answers = _together(
        lambda: host.post("/api/ops", body("move", MOVE_FRAME)),
        lambda: host.post("/api/ops", body("edit", EDIT_CHILD)),
    )
    assert sorted(status for status, _ in answers) == [200, 409]
    stale = next(answer for status, answer in answers if status == 409)
    assert stale["error"] == "stale" and "t-in" in stale["changed"]
    text = host.session.document.page().texts["t-in"]
    # Exactly one landed: moved with the old content, or edited in place.
    assert (text.x, text.content) in {(50, "t-in"), (10, "edited")}
