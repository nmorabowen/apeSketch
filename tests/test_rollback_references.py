"""What a rollback may bring back: nothing that refers to what no longer holds.

A rollback puts an object back in the state its revision found. That state
names other objects: a frame its children, a connector, a dimension and a scale
what they are bound to, any object its group. The page has moved on since, so
the rule (``apeSketch.revert``, "References") is that a rollback is refused, as
a conflict naming the id referred to, when one of those references no longer
holds. It never restores a frame holding a child that is gone or in another
frame, nor an end bound to an object that is gone.

Also here: what the journal sees of it (an erased frame's children are
journaled, a revision that changed nothing touches nothing), pages moved again
since, and the draw order of a restore.
"""

from __future__ import annotations

import copy
import json
import random
from typing import Any

import pytest

from apeSketch.document import Document
from apeSketch.errors import BatchError, DocumentError, RevertError
from apeSketch.kinds.dimension import image_scales
from revkit import HUMAN, A, B, board, page_state, shape, stroke, text

ENDS = ["front", "back"]


def _refusal(doc: Document, rev: int, **kwargs: Any) -> RevertError:
    """The refusal of ``revert_batch``, having checked that nothing changed."""
    state, revision = doc.to_dict(), doc.revision
    with pytest.raises(RevertError) as caught:
        doc.revert_batch(rev, **kwargs)
    assert doc.revision == revision and doc.to_dict() == state
    return caught.value


def _reloaded(doc: Document) -> Document:
    return Document.from_dict(json.loads(json.dumps(doc.to_dict())))


def _assert_sound(doc: Document) -> None:
    """Every reference on every page holds, and a save loads back as the same pages."""
    for page in doc.pages():
        holders: dict[str, str] = {}
        for obj in page.objects():
            data = obj.to_dict()
            for child in data.get("children", []):
                assert page.get(child) is not None, f"{obj.id} holds missing {child}"
                assert child not in holders, f"{child} is in {holders[child]} and {obj.id}"
                holders[child] = obj.id
            for key in ("start", "end"):
                end = data.get(key)
                if isinstance(end, dict) and "object_id" in end:
                    assert page.get(end["object_id"]) is not None, f"{obj.id}.{key} dangles"
            if obj.kind == "scale" and data.get("image_id") is not None:
                assert page.kind_of(data["image_id"]) == "image", f"{obj.id} has no image"
            if obj.group_id is not None:
                assert page.get(obj.group_id) is None, f"group {obj.group_id} is an object"
    loaded = _reloaded(doc)
    for page in doc.pages():
        assert loaded.page(page.page_id).to_dict() == page.to_dict()


# ---------------------------------------------------------------- frames


def test_a_frame_does_not_come_back_holding_a_child_another_frame_took() -> None:
    doc = board()
    rev = doc.apply_batch(
        [{"op": "erase_frame", "frame_id": "f1"}], author=A, allow_foreign=["f1"]
    ).rev
    doc.apply_batch(
        [
            {
                "op": "add_frame",
                "frame_id": "f9",
                "x": 0,
                "y": 0,
                "width": 900,
                "height": 900,
                "children": ["sh1"],
            }
        ],
        author=HUMAN,
    )
    error = _refusal(doc, rev, author=HUMAN)
    assert error.reason == "conflict" and error.changed == ("sh1",)
    assert "frame 'f1' held 'sh1', which is in 'f9' now" in str(error)
    _assert_sound(doc)


def test_a_frame_does_not_come_back_holding_a_child_erased_since() -> None:
    doc = board()
    rev = doc.apply_batch([{"op": "erase_frame", "frame_id": "f1"}], author=HUMAN).rev
    doc.apply_batch([{"op": "erase_text", "text_id": "t2"}], author=HUMAN)
    error = _refusal(doc, rev, author=HUMAN)
    assert error.reason == "conflict" and error.changed == ("t2",)
    assert "'t2', which is no longer on the page" in str(error)
    # Another object made with the id since is not the child the frame held.
    doc.apply_batch([text("t2", "another text", 300)], author=A)
    error = _refusal(doc, rev, author=HUMAN)
    assert error.reason == "conflict" and error.changed == ("t2",)
    assert not _entry(doc, rev)["revertible"]


def test_erasing_a_frame_journals_the_children_it_lets_go() -> None:
    doc = board()
    alone = doc.apply_batch([{"op": "erase_frame", "frame_id": "f1"}], author=HUMAN)
    assert set(alone.revision.touched["p0"]) == {"f1", "sh1", "t2"}
    # As for the generic erase of a frame: its children stay and are let go.
    doc = board()
    generic = doc.apply_batch([{"op": "erase", "ids": ["f1"]}], author=HUMAN)
    assert set(generic.revision.touched["p0"]) >= {"f1", "sh1", "t2"}
    # A batch read before the frame went, that moves one of its children, is stale.
    doc = board()
    base = doc.revision
    doc.apply_batch([{"op": "erase_frame", "frame_id": "f1"}], author=HUMAN)
    with pytest.raises(DocumentError) as stale:
        doc.apply_batch(
            [{"op": "transform_shape", "shape_id": "sh1", "x": 1, "y": 1, "width": 9, "height": 9}],
            author=A,
            base_revision=base,
            allow_foreign=["sh1"],
        )
    assert "sh1" in str(stale.value)


def test_a_frame_erased_and_untouched_children_comes_back_whole() -> None:
    doc = board()
    before = page_state(doc.page())
    rev = doc.apply_batch([{"op": "erase_frame", "frame_id": "f1"}], author=HUMAN).rev
    doc.apply_batch([text("later", "elsewhere", 700)], author=A)  # nothing of the frame's
    assert _entry(doc, rev)["revertible"]
    doc.revert_batch(rev, author=HUMAN)
    after = page_state(doc.page())
    assert after["frames"] == before["frames"]
    _assert_sound(doc)


def test_taking_a_child_into_another_frame_counts_as_changing_it() -> None:
    doc = board()
    rev = doc.apply_batch(
        [{"op": "set_frame", "frame_id": "f1", "remove": ["sh1"]}], author=HUMAN
    ).rev
    doc.apply_batch(
        [
            {
                "op": "add_frame",
                "frame_id": "f9",
                "x": 0,
                "y": 0,
                "width": 900,
                "height": 900,
                "children": ["sh1"],
            }
        ],
        author=A,
        allow_foreign=["sh1"],
    )
    error = _refusal(doc, rev, author=HUMAN)
    assert error.reason == "conflict" and "sh1" in error.changed
    _assert_sound(doc)


# ---------------------------------------------------------------- bound ends


@pytest.mark.parametrize(
    ("erased", "target", "kind"),
    [
        ({"op": "erase_connector", "connector_id": "k1"}, "sh1", "connector 'k1'"),
        ({"op": "erase", "ids": ["d1"]}, "i1", "dimension 'd1'"),
        ({"op": "erase", "ids": ["d1"]}, "sh2", "dimension 'd1'"),
        ({"op": "erase", "ids": ["sc1"]}, "i1", "scale 'sc1'"),
    ],
    ids=["connector", "dimension-image", "dimension-shape", "scale"],
)
def test_nothing_comes_back_bound_to_an_object_erased_since(
    erased: dict[str, Any], target: str, kind: str
) -> None:
    doc = board()
    rev = doc.apply_batch([erased], author=HUMAN).rev
    doc.apply_batch([{"op": "erase", "ids": [target]}], author=HUMAN)
    error = _refusal(doc, rev, author=HUMAN)
    assert error.reason == "conflict" and error.changed == (target,)
    assert f"{kind} was bound to '{target}', which is no longer on the page" in str(error)
    assert not _entry(doc, rev)["revertible"]
    # A restore of the page rewinds both erases, so every reference holds again.
    doc.restore_batch(1, author=HUMAN)
    _assert_sound(doc)
    assert page_state(doc.page()) == page_state(board().page())


def test_a_scale_does_not_come_back_on_an_id_that_is_no_image_now() -> None:
    doc = board()
    rev = doc.apply_batch([{"op": "erase", "ids": ["sc1"]}], author=HUMAN).rev
    doc.apply_batch([{"op": "erase", "ids": ["d1"]}], author=HUMAN)
    doc.apply_batch([{"op": "erase_image", "image_id": "i1"}], author=HUMAN)
    doc.apply_batch([shape("i1", 40)], author=HUMAN)  # the id again, another kind
    error = _refusal(doc, rev, author=HUMAN)
    assert error.reason == "conflict" and error.changed == ("i1",)
    assert "a scale binds to an image" in str(error)


def test_a_scale_counts_for_its_image_only_while_the_id_is_an_image() -> None:
    # The page as an older rollback could leave it: a scale whose image id is a shape now.
    doc = board()
    page = doc.page()
    assert set(image_scales(page)) == {"i1"}
    data = doc.to_dict()
    held = data["pages"]["p0"]
    image = held["images"].pop("i1")
    held["shapes"]["i1"] = {
        **held["shapes"]["sh1"], "id": "i1", "shape_id": "i1", "z": image["z"]
    }  # fmt: skip
    for dimension in held["dimensions"].values():
        dimension["start"] = {"x": 0, "y": 0}
    loaded = Document.from_dict(data)
    assert loaded.page().kind_of("i1") == "shape"
    assert image_scales(loaded.page()) == {}  # as the board's imageScales


def test_an_object_does_not_come_back_in_a_group_whose_id_is_an_object_now() -> None:
    doc = board()
    rev = doc.apply_batch(
        [{"op": "erase", "ids": ["s2"]}, {"op": "erase", "ids": ["s3"]}], author=HUMAN
    ).rev
    doc.apply_batch([text("g1", "the group's id, an object now", 700)], author=HUMAN)
    error = _refusal(doc, rev, author=HUMAN)
    assert error.reason == "conflict" and "g1" in error.changed
    assert "group 'g1', which is an object now" in str(error)


def test_a_connector_bound_after_the_revision_is_freed_not_refused() -> None:
    # The other direction is not a dangling reference: what is bound to an object the
    # rollback takes away is released where it was, as an erase does.
    doc = board()
    rev = doc.apply_batch([shape("a-card", 900)], author=A).rev
    doc.apply_batch(
        [
            {
                "op": "add_connector",
                "connector_id": "k2",
                "start": {"x": 0, "y": 0},
                "end": {"object_id": "a-card", "side": "top", "anchor": 0.5},
            }
        ],
        author=HUMAN,
    )
    doc.revert_batch(rev, author=A)
    assert "object_id" not in doc.page().connectors["k2"].to_dict()["end"]
    _assert_sound(doc)


# ---------------------------------------------------------------- revisions that changed nothing


def _entry(doc: Document, rev: int) -> dict[str, Any]:
    return next(e for e in doc.history_page(limit=500)["entries"] if e["rev"] == rev)


def test_a_revision_that_changed_nothing_blocks_no_rollback() -> None:
    doc = Document()
    rev = doc.apply_batch([shape("a-card", 100)], author=A, note="agent card").rev
    # A board sends the value the object already has.
    noop = doc.apply_batch(
        [{"op": "set_lock", "ids": ["a-card"], "locked": False}], author=HUMAN
    )
    records = doc.revision_records(noop.rev)
    assert records is not None and records.empty()
    assert noop.revision.touched == {} and noop.revision.ops == 1  # journaled, touching nothing
    assert _entry(doc, rev)["revertible"] and not _entry(doc, noop.rev)["revertible"]
    assert _refusal(doc, noop.rev, author=HUMAN).reason == "empty"
    doc.revert_batch(rev, author=A)  # the agent takes its own batch back
    assert doc.page().get("a-card") is None


def test_a_revision_that_changed_nothing_makes_no_batch_stale() -> None:
    doc = Document()
    doc.apply_batch([shape("a-card", 100)], author=A)
    base = doc.revision
    doc.apply_batch([{"op": "set_lock", "ids": ["a-card"], "locked": False}], author=HUMAN)
    doc.apply_batch(
        [{"op": "transform_shape", "shape_id": "a-card", "x": 5, "y": 5, "width": 9, "height": 9}],
        author=A,
        base_revision=base,
    )


def test_naming_an_object_without_changing_it_is_not_a_later_change() -> None:
    # One real change and one that leaves its object as it was, in the same later batch.
    doc = Document()
    doc.apply_batch([shape("a", 100), shape("b", 400)], author=HUMAN)
    rev = doc.apply_batch(
        [{"op": "transform_shape", "shape_id": "a", "x": 1, "y": 1, "width": 9, "height": 9}],
        author=A,
        allow_foreign=["a"],
    ).rev
    doc.apply_batch(
        [
            {"op": "set_lock", "ids": ["a"], "locked": False},  # as it was
            {"op": "set_lock", "ids": ["b"], "locked": True},
        ],
        author=HUMAN,
    )
    assert _entry(doc, rev)["revertible"]
    doc.revert_batch(rev, author=A, allow_foreign=["a"])
    assert doc.page().get("a").to_dict()["x"] == 100


def test_history_says_revertible_only_when_the_rollback_would_go_through() -> None:
    """A seeded walk: for every listed revision, ``revertible`` is what ``revert_batch`` does."""
    for seed in range(12):
        rng = random.Random(seed)
        doc = board()
        made = 0
        for _ in range(14):
            made += 1
            page = doc.page()
            objs = list(page.z_order)
            choice = rng.randrange(8)
            op: dict[str, Any]
            if choice == 0:
                op = text(f"x{made}", f"t{made}", rng.uniform(0, 700))
            elif choice == 1:
                op = shape(f"x{made}", rng.uniform(0, 900))
            elif choice == 2:
                op = {"op": "erase", "ids": [rng.choice(objs)]}
            elif choice == 3:
                op = {"op": "move", "ids": rng.sample(objs, 2), "dx": 3, "dy": 2}
            elif choice == 4:
                op = {"op": "reorder", "ids": [rng.choice(objs)], "to": rng.choice(ENDS)}
            elif choice == 5:
                op = {"op": "set_lock", "ids": [rng.choice(objs)], "locked": False}
            elif choice == 6:
                op = {"op": "set_background", "color": rng.choice(["#101010", "#f4f0e6"])}
            else:
                op = {"op": "move_page", "page_id": "pg3", "position": rng.randrange(3)}
            try:
                doc.apply_batch([op], author=rng.choice([HUMAN, A, B]), allow_foreign=[*objs, "g1"])
            except (BatchError, DocumentError):
                continue
            if rng.random() < 0.2:
                try:
                    doc.revert_batch(rng.randrange(2, doc.revision + 1), author=HUMAN)
                except RevertError:
                    pass
        for entry in doc.history_page(limit=500)["entries"]:
            trial = Document.from_dict(copy.deepcopy(doc.to_dict()))
            try:
                trial.revert_batch(entry["rev"], author=HUMAN)
                went = True
            except RevertError:
                went = False
            assert entry["revertible"] is went, (seed, entry["rev"], entry["note"])


# ---------------------------------------------------------------- pages moved again


def test_rolling_back_a_page_move_does_not_override_a_later_move() -> None:
    doc = board()
    rev = doc.apply_batch([{"op": "move_page", "page_id": "pg3", "position": 0}], author=A).rev
    doc.apply_batch([{"op": "move_page", "page_id": "pg3", "position": 1}], author=HUMAN)
    order = doc.page_ids()
    error = _refusal(doc, rev, author=A)
    assert error.reason == "conflict" and error.pages == ("pg3",)
    assert doc.page_ids() == order == ("p0", "pg3", "pg2")
    assert not _entry(doc, rev)["revertible"]


def test_a_page_added_or_renamed_since_stands_in_the_way_of_its_rollback() -> None:
    # Another page added in between changes every index; the later move still counts.
    doc = board()
    rev = doc.apply_batch([{"op": "move_page", "page_id": "pg3", "position": 0}], author=A).rev
    doc.apply_batch([{"op": "add_page", "page_id": "pp", "position": 0}], author=HUMAN)
    doc.apply_batch([{"op": "move_page", "page_id": "pg3", "position": 3}], author=HUMAN)
    assert _refusal(doc, rev, author=A).pages == ("pg3",)
    # A rename since, of the page the revision renamed.
    doc = board()
    rev = doc.apply_batch(
        [{"op": "rename_page", "page_id": "pg2", "name": "Agent's name"}], author=A
    ).rev
    doc.apply_batch([{"op": "rename_page", "page_id": "pg2", "name": "Mine"}], author=HUMAN)
    assert _refusal(doc, rev, author=A).pages == ("pg2",)
    assert doc.page("pg2").name == "Mine"


def test_a_page_move_rolls_back_while_no_one_moved_the_page_again() -> None:
    doc = board()
    order = doc.page_ids()
    rev = doc.apply_batch([{"op": "move_page", "page_id": "pg3", "position": 0}], author=A).rev
    doc.apply_batch([text("later", "on another page", 700)], author=HUMAN)
    doc.apply_batch([{"op": "rename_page", "page_id": "pg2", "name": "Other"}], author=HUMAN)
    assert _entry(doc, rev)["revertible"]
    doc.revert_batch(rev, author=A)
    assert doc.page_ids() == order
    # And a later move that was itself rolled back no longer stands in the way.
    doc = board()
    rev = doc.apply_batch([{"op": "move_page", "page_id": "pg3", "position": 0}], author=A).rev
    again = doc.apply_batch(
        [{"op": "move_page", "page_id": "pg3", "position": 1}], author=HUMAN
    ).rev
    doc.revert_batch(again, author=HUMAN)
    doc.revert_batch(rev, author=A)
    assert doc.page_ids() == order


# ---------------------------------------------------------------- draw order


def test_a_restore_puts_the_draw_order_back() -> None:
    doc = Document()
    rev = doc.apply_batch([text("p-a", "a"), text("p-b", "b", 60)], author=HUMAN).rev
    doc.apply_batch([{"op": "reorder", "ids": ["p-a"], "to": "front"}], author=HUMAN)
    assert doc.page().z_order == ["p-b", "p-a"]
    doc.restore_batch(rev, author=HUMAN)  # was refused as "empty": only the order differed
    assert doc.page().z_order == ["p-a", "p-b"]
    assert [obj.z for obj in doc.page().objects()] == [0, 1]
    _assert_sound(doc)


def test_an_agent_needs_leave_to_restack_others_objects_by_a_restore() -> None:
    doc = Document()
    doc.apply_batch([text("p-a", "a"), text("p-b", "b", 60)], author=HUMAN)
    rev = doc.revision
    doc.apply_batch([{"op": "reorder", "ids": ["p-a"], "to": "front"}], author=HUMAN)
    doc.apply_batch([shape("a-x", 300)], author=A)
    order = list(doc.page().z_order)
    with pytest.raises(BatchError) as refused:
        doc.restore_batch(rev, author=A)
    assert "p-a" in refused.value.foreign and doc.page().z_order == order
    # As for the reorder itself, sent as a batch.
    with pytest.raises(BatchError):
        doc.apply_batch([{"op": "reorder", "ids": ["p-a"], "to": "back"}], author=A)
    doc.restore_batch(rev, author=A, allow_foreign=list(refused.value.foreign))
    assert doc.page().z_order == ["p-a", "p-b"]


def test_rolling_back_a_restore_gives_back_the_order_it_found() -> None:
    # An object erased and put back at another depth in one revision: its records say so.
    doc = Document()
    doc.apply_batch([stroke("s1"), stroke("s2", 100), stroke("s3", 200)], author=HUMAN)
    mark = doc.revision
    doc.apply_batch([{"op": "reorder", "ids": ["s2"], "to": "back"}], author=HUMAN)
    doc.apply_batch([{"op": "erase", "ids": ["s1"]}], author=HUMAN)
    found = page_state(doc.page())
    restore = doc.restore_batch(mark, author=HUMAN)
    assert doc.page().z_order == ["s1", "s2", "s3"]
    doc.revert_batch(restore.rev, author=HUMAN)
    assert page_state(doc.page()) == found
    # Erase and add again, deeper, in one batch.
    doc = Document()
    doc.apply_batch([stroke("s1"), stroke("s2", 100), stroke("s3", 200)], author=HUMAN)
    found = page_state(doc.page())
    again = doc.apply_batch(
        [{"op": "erase_stroke", "stroke_id": "s3"}, stroke("s3", 200, above="s1")], author=HUMAN
    )
    assert doc.page().z_order == ["s1", "s3", "s2"]
    doc.revert_batch(again.rev, author=HUMAN)
    assert page_state(doc.page()) == found


def test_restore_and_rollback_agree_with_the_snapshots_of_a_seeded_walk() -> None:
    """A small fuzz: restoring to any revision gives the page as it was then, and rolling the
    revisions back newest first walks through every earlier state; each result saves and
    loads back the same."""
    for seed in range(8):
        rng = random.Random(1000 + seed)
        doc = board()
        snaps = {doc.revision: page_state(doc.page())}
        revs = [doc.revision]
        made = 0
        for _ in range(18):
            page = doc.page()
            objs = list(page.z_order)
            ops: list[dict[str, Any]] = []
            for _ in range(rng.randrange(1, 4)):
                made += 1
                choice = rng.randrange(7)
                if choice == 0:
                    ops.append(text(f"x{made}", f"t{made}", rng.uniform(0, 700)))
                elif choice == 1:
                    ops.append(stroke(f"x{made}", rng.uniform(0, 500)))
                elif choice == 2:
                    ops.append({"op": "erase", "ids": [rng.choice(objs)]})
                elif choice == 3:
                    ops.append({"op": "move", "ids": rng.sample(objs, 2), "dx": 3, "dy": 2})
                elif choice == 4:
                    ops.append({"op": "reorder", "ids": [rng.choice(objs)], "to": rng.choice(ENDS)})
                elif choice == 5:
                    ops.append({"op": "set_background", "color": rng.choice(["#101010", "#fff"])})
                else:
                    ops.append({"op": "erase_frame", "frame_id": "f1"})
            try:
                doc.apply_batch(ops, author=rng.choice([HUMAN, A, B]), allow_foreign=[*objs, "g1"])
            except (BatchError, DocumentError):
                continue
            records = doc.revision_records(doc.revision)
            if records is None or records.empty():
                continue
            snaps[doc.revision] = page_state(doc.page())
            revs.append(doc.revision)
            if rng.random() < 0.15:
                doc = _reloaded(doc)
        saved = doc.to_dict()
        for rev in revs:
            trial = Document.from_dict(copy.deepcopy(saved))
            try:
                trial.restore_batch(rev, author=HUMAN)
            except RevertError as exc:
                assert exc.reason == "empty", (seed, rev, str(exc))
            assert page_state(trial.page()) == snaps[rev], (seed, rev)
            _assert_sound(trial)
        trial = Document.from_dict(copy.deepcopy(saved))
        for at in range(len(revs) - 1, 0, -1):
            trial.revert_batch(revs[at], author=HUMAN)
            assert page_state(trial.page()) == snaps[revs[at - 1]], (seed, revs[at])
        _assert_sound(trial)
