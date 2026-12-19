"""Regressions for the Phase 1 (waves 1-2) review of the host rules.

Foreign moves through a group joined in the batch, a locked frame's membership,
non-finite numbers, staleness after leaving a group, ``clear_page`` keeping
locked objects, ``reorder.above`` references, byte-identical re-save of a
pre-Phase-1 file, group and frame invariants, and non-JSON request bodies.
"""

from __future__ import annotations

import json
import logging
import math
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import pytest

from apeSketch.document import Document
from apeSketch.errors import BatchError, DocumentError, StaleError
from apeSketch.kinds.frame import FrameObject
from apeSketch.ops import op_from_dict
from apeSketch.ops._base import edited_ids
from apeSketch.ops.structure import Group
from apeSketch.substrate import canonical_json, loads_strict
from apeSketch.types import Page, TextObject
from livehost import LiveHost

A = "agent:a#1"
FIXTURES = Path(__file__).parent / "fixtures"


def _text(tid: str, x: float = 0.0, **fields: Any) -> dict[str, Any]:
    return {"op": "add_text", "text_id": tid, "content": "x", "x": x, "y": 40,
            "width": 100, "height": 30, **fields}


def _frame(fid: str, children: list[str] | None = None, **fields: Any) -> dict[str, Any]:
    return {"op": "add_frame", "frame_id": fid, "x": 0, "y": 0, "width": 400,
            "height": 200, "children": children or [], **fields}


def _state(doc: Document) -> dict[str, Any]:
    return doc.to_dict(history=False)


def _persons_group_and_agent_object() -> tuple[Document, str]:
    """The person's P1 and P2 in group G; the agent's own text, whose id is returned."""
    doc = Document()
    doc.apply_batch(
        [_text("P1"), _text("P2", 200), {"op": "group", "group_id": "G", "ids": ["P1", "P2"]}],
        author="h",
    )
    result = doc.apply_batch([_text("", 400)], author=A)
    return doc, result.ids[0]


# ---------------------------------------------------------------- 1. foreign move via a group join


def test_an_agent_cannot_move_foreign_objects_by_joining_their_group_in_the_batch() -> None:
    doc, mine = _persons_group_and_agent_object()
    before = _state(doc)
    with pytest.raises(BatchError) as err:
        doc.apply_batch(
            [
                {"op": "group", "group_id": "G", "ids": [mine]},
                {"op": "move", "ids": [mine], "dx": 50, "dy": 0},
                {"op": "ungroup", "ids": [mine]},
            ],
            author=A,
        )
    assert set(err.value.foreign) == {"P1", "P2"}
    assert _state(doc) == before


def test_joining_another_actors_group_needs_allow_foreign_for_its_members() -> None:
    doc, mine = _persons_group_and_agent_object()
    with pytest.raises(BatchError) as err:
        doc.apply_batch([{"op": "group", "group_id": "G", "ids": [mine]}], author=A)
    assert set(err.value.foreign) == {"P1", "P2"}
    doc.apply_batch(
        [{"op": "group", "group_id": "G", "ids": [mine]}], author=A, allow_foreign=["P1", "P2"]
    )
    assert doc.page().texts[mine].group_id == "G"


def test_the_foreign_check_also_runs_on_the_page_each_op_sees(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Without the join counting as a touch, the move must still be caught: on
    # the batch's copy of the page it carries the person's P1 and P2.
    monkeypatch.setattr(Group, "expand", lambda self, page: (), raising=False)
    doc, mine = _persons_group_and_agent_object()
    before = _state(doc)
    with pytest.raises(BatchError) as err:
        doc.apply_batch(
            [
                {"op": "group", "group_id": "G", "ids": [mine]},
                {"op": "move", "ids": [mine], "dx": 50, "dy": 0},
            ],
            author=A,
        )
    assert err.value.index == 1
    assert set(err.value.foreign) == {"P1", "P2"}
    assert _state(doc) == before


def test_the_stale_check_also_runs_on_the_page_each_op_sees(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Group, "expand", lambda self, page: (), raising=False)
    doc = Document()
    doc.apply_batch(
        [_text("X"), _text("B", 200), _text("C", 300),
         {"op": "group", "group_id": "G", "ids": ["B", "C"]}],
        author=A,
    )
    base = doc.revision
    doc.apply_dict({"op": "transform_text", "text_id": "C", "x": 1, "y": 1,
                    "width": 100, "height": 30})
    with pytest.raises(StaleError) as err:
        doc.apply_batch(
            [
                {"op": "group", "group_id": "G", "ids": ["X"]},
                {"op": "move", "ids": ["X"], "dx": 5, "dy": 0},
            ],
            author=A,
            base_revision=base,
        )
    assert "C" in err.value.changed


# ---------------------------------------------------------------- 6. a locked frame's membership


def _locked_frame() -> Document:
    doc = Document()
    doc.apply_batch(
        [_text("C"), _text("D", 120), _frame("F", ["C", "D"]),
         _frame("F2", x=500), {"op": "set_lock", "ids": ["F"], "locked": True}]
    )
    return doc


@pytest.mark.parametrize(
    "op",
    [
        {"op": "erase_text", "text_id": "C"},
        {"op": "erase", "ids": ["D", "C"]},
        {"op": "set_frame", "frame_id": "F2", "add": ["D"]},
        _frame("F3", ["D"], x=900),
    ],
    ids=["erase_text", "erase", "set_frame-adopt", "add_frame-adopt"],
)
def test_a_locked_frame_keeps_its_children(op: dict[str, Any]) -> None:
    doc = _locked_frame()
    before = _state(doc)
    with pytest.raises(DocumentError, match="locked"):
        doc.apply_dict(dict(op))
    with pytest.raises(BatchError, match="locked"):
        doc.apply_batch([dict(op)])
    assert _state(doc) == before
    assert doc.page().frames["F"].children == ["C", "D"]


def test_a_frame_held_by_a_locked_frame_cannot_be_erased() -> None:
    doc = Document()
    doc.apply_batch(
        [_frame("inner"), _frame("outer", ["inner"]),
         {"op": "set_lock", "ids": ["outer"], "locked": True}]
    )
    with pytest.raises(BatchError, match="locked"):
        doc.apply_batch([{"op": "erase_frame", "frame_id": "inner"}])
    assert doc.page().frames["outer"].children == ["inner"]


def test_unlocking_the_frame_in_the_same_batch_lets_the_child_go() -> None:
    doc = _locked_frame()
    doc.apply_batch(
        [{"op": "set_lock", "ids": ["F"], "locked": False},
         {"op": "set_frame", "frame_id": "F2", "add": ["D"]},
         {"op": "erase_text", "text_id": "C"}]
    )
    page = doc.page()
    assert page.frames["F"].children == [] and page.frames["F2"].children == ["D"]


def test_the_old_frame_is_among_the_edits_a_lock_checks() -> None:
    doc = _locked_frame()
    op = op_from_dict({"op": "set_frame", "frame_id": "F2", "add": ["D"]})
    assert edited_ids(op, doc.page()) == ["F2", "F"]
    add = op_from_dict(_frame("F3", ["C"]))
    assert edited_ids(add, doc.page()) == ["F"]


# ---------------------------------------------------------------- 8. NaN and Infinity


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
@pytest.mark.parametrize(
    "make",
    [
        lambda v: {"op": "move", "ids": ["T"], "dx": v, "dy": 0},
        lambda v: {"op": "move", "ids": ["T"], "dx": 0, "dy": v},
        lambda v: _frame("F", x=v),
        lambda v: _frame("F", width=v),
        lambda v: {"op": "set_frame", "frame_id": "F0", "y": v},
        lambda v: {"op": "set_frame", "frame_id": "F0", "height": v},
        lambda v: {"op": "add_stroke", "stroke_id": "s", "points": [[v, 0, 0, 0.5]]},
    ],
    ids=["move-dx", "move-dy", "add_frame-x", "add_frame-width", "set_frame-y",
         "set_frame-height", "add_stroke-point"],
)
def test_ops_refuse_non_finite_numbers(make: Any, bad: float) -> None:
    doc = Document()
    doc.apply_batch([_text("T"), _frame("F0")])
    before = _state(doc)
    with pytest.raises(DocumentError, match="finite"):
        doc.apply_dict(make(bad))
    assert _state(doc) == before


@pytest.mark.parametrize("bad", ["nan", "inf", "1e999", True])
def test_stroke_points_take_finite_numbers_only(bad: object) -> None:
    with pytest.raises(DocumentError):
        op_from_dict({"op": "add_stroke", "stroke_id": "s", "points": [[bad, 0, 0, 0.5]]})


@pytest.mark.parametrize("text", ['{"x": NaN}', '{"x": Infinity}', '{"x": -Infinity}',
                                  '{"x": 1e999}'])
def test_strict_json_refuses_non_finite_numbers(text: str) -> None:
    assert json.loads(text)  # Python's json reads them...
    with pytest.raises(ValueError):
        loads_strict(text)  # ...the host does not
    assert loads_strict('{"x": 1.5, "y": 2}') == {"x": 1.5, "y": 2}


def test_a_document_holding_nan_is_never_saved(tmp_path: Path) -> None:
    doc = Document()
    doc.apply_dict(_text("T"))
    doc.page().texts["T"].x = math.nan  # only a bug could put it there now
    target = tmp_path / "board.ape"
    with pytest.raises(DocumentError, match="not saved"):
        doc.save(target)
    assert not target.exists()
    with pytest.raises(ValueError):
        canonical_json({"x": math.inf})


@pytest.fixture
def host(tmp_path: Path) -> Iterator[LiveHost]:
    with LiveHost(tmp_path / "root") as live:
        yield live


def _post_bytes(host: LiveHost, path: str, data: bytes) -> tuple[int, dict[str, Any]]:
    request = Request(
        f"http://127.0.0.1:{host.http_port}{path}",
        data=data,
        headers={"Content-Type": "application/json", **host.credentials(None)},
        method="POST",
    )
    try:
        with build_opener(ProxyHandler({})).open(request, timeout=5) as resp:
            return resp.status, json.loads(resp.read())
    except HTTPError as exc:
        return exc.code, json.loads(exc.read())


def test_the_host_refuses_nan_literals_over_http_and_websocket(host: LiveHost) -> None:
    rev = host.session.document.revision
    body = b'{"op": "add_text", "text_id": "n", "content": "x", "x": NaN, "y": 0, ' \
        b'"width": 100, "height": 30}'
    assert _post_bytes(host, "/api/op", body) == (400, {"error": "invalid JSON"})
    batch = b'{"ops": [{"op": "move", "ids": ["n"], "dx": Infinity, "dy": 0}]}'
    assert _post_bytes(host, "/api/ops", batch) == (400, {"error": "invalid JSON"})
    with host.ws() as client:
        client._connection.send(  # pyright: ignore[reportPrivateUsage]
            '{"type": "op", "op": {"op": "add_text", "text_id": "w", "content": "x", '
            '"x": 1e999, "y": 0, "width": 100, "height": 30}}'
        )
        assert client.recv() == {"type": "error", "message": "invalid json"}
    assert host.session.document.revision == rev


# ---------------------------------------------------------------- 9. leaving a group is a change


def _grouped() -> tuple[Document, int]:
    doc = Document()
    doc.apply_batch(
        [_text("A", author=A), _text("B", 200, author=A),
         {"op": "group", "group_id": "G", "ids": ["A", "B"]}],
        author=A,
    )
    return doc, doc.revision


def test_a_move_read_before_a_member_left_the_group_is_stale() -> None:
    doc, base = _grouped()
    doc.apply_dict({"op": "ungroup", "ids": ["B"]})
    with pytest.raises(StaleError) as err:
        doc.apply_batch([{"op": "move", "ids": ["A"], "dx": 10, "dy": 0}],
                        author=A, base_revision=base)
    assert "G" in err.value.changed


def test_erasing_a_group_read_before_a_member_left_it_is_stale() -> None:
    doc, base = _grouped()
    doc.apply_dict({"op": "ungroup", "ids": ["B"]})
    with pytest.raises(StaleError):
        doc.apply_batch([{"op": "erase", "ids": ["G"]}], author=A, base_revision=base)
    assert set(doc.page().texts) == {"A", "B"}


def test_group_and_ungroup_journal_the_group_id() -> None:
    doc, _ = _grouped()
    doc.apply_dict({"op": "ungroup", "ids": ["B"]})
    assert "G" in doc.changes_since(doc.revision - 1).touched()["p0"]
    doc.apply_dict({"op": "group", "group_id": "G", "ids": ["B"]})
    assert "G" in doc.changes_since(doc.revision - 1).touched()["p0"]


def test_an_unrelated_change_still_rebases() -> None:
    doc, base = _grouped()
    doc.apply_dict(_text("elsewhere", 900))
    result = doc.apply_batch([{"op": "move", "ids": ["A"], "dx": 10, "dy": 0}],
                             author=A, base_revision=base)
    assert result.rebased


# ---------------------------------------------------------------- 10. clear_page keeps locked ones


def _cluttered() -> Document:
    doc = Document()
    doc.apply_batch(
        [_text("loose"), _text("pinned", 100), _text("kid", 200), _text("kid2", 300),
         _frame("LF", ["kid"]), _frame("F", ["kid2"], x=600),
         {"op": "group", "group_id": "G", "ids": ["loose", "pinned"]},
         {"op": "set_lock", "ids": ["pinned", "LF"], "locked": True}],
        author="h",
    )
    return doc


def test_clear_page_keeps_locked_objects_and_what_a_locked_frame_holds() -> None:
    doc = _cluttered()
    doc.apply_dict({"op": "clear_page"})
    page = doc.page()
    assert page.z_order == ["pinned", "LF", "kid"]
    assert page.frames["LF"].children == ["kid"]
    assert page.texts["pinned"].group_id == "G"
    zs = [page.get(oid).z for oid in page.z_order]  # type: ignore[union-attr]
    assert zs == sorted(zs)
    record = doc.changes_since(doc.revision - 1).revisions[-1]
    assert set(record.touched["p0"]) == {"loose", "kid2", "F"}
    assert record.pages == ("p0",)


def test_an_agent_clearing_needs_allow_foreign_only_for_what_goes() -> None:
    doc = _cluttered()
    with pytest.raises(BatchError) as err:
        doc.apply_batch([{"op": "clear_page"}], author=A)
    assert set(err.value.foreign) == {"loose", "kid2", "F"}
    doc.apply_batch([{"op": "clear_page"}], author=A, allow_foreign=["loose", "kid2", "F"])
    assert doc.page().z_order == ["pinned", "LF", "kid"]


def test_clear_page_on_an_unlocked_page_still_clears_everything() -> None:
    doc = Document()
    doc.apply_batch([_text("a"), _frame("F", ["a"])])
    doc.apply_dict({"op": "clear_page"})
    assert doc.page().z_order == []


# ---------------------------------------------------------------- 11. reorder above a $k reference


def test_reorder_above_takes_a_batch_reference() -> None:
    doc = Document()
    doc.apply_dict(_text("base"))
    result = doc.apply_batch(
        [_text(""), _text(""), {"op": "reorder", "ids": ["$1"], "above": "$0"}], author=A
    )
    first, second = result.ids[0], result.ids[1]
    assert doc.page().z_order == ["base", first, second]
    doc.apply_batch([_text(""), {"op": "reorder", "ids": ["base"], "above": "$0"}], author=A,
                    allow_foreign=["base"])
    assert doc.page().z_order[-1] == "base"


def test_reorder_above_another_actors_object_needs_no_allow_foreign() -> None:
    doc = Document()
    doc.apply_dict(_text("theirs"))
    doc.apply_batch([_text("mine", author=A)], author=A)
    doc.apply_batch([{"op": "reorder", "ids": ["mine"], "to": "back"}], author=A)
    doc.apply_batch([{"op": "reorder", "ids": ["mine"], "above": "theirs"}], author=A)
    assert doc.page().z_order == ["theirs", "mine"]


# ---------------------------------------------------------------- 12. re-saving a pre-Phase-1 file


def test_resaving_a_pre_phase1_file_gives_the_same_bytes(tmp_path: Path) -> None:
    source = FIXTURES / "pre_phase1_board.json"
    original = source.read_bytes().replace(b"\r\n", b"\n")
    target = tmp_path / "resaved.json"
    Document.load(source).save(target)
    assert target.read_bytes() == original


def test_later_kinds_are_written_only_when_used() -> None:
    doc = Document()
    doc.apply_dict(_text("t"))
    page = doc.to_dict()["pages"]["p0"]
    assert {"strokes", "images", "texts"} <= set(page)
    assert "frames" not in page and "shapes" not in page
    doc.apply_dict(_frame("F", ["t"]))
    reloaded = Document.from_dict(json.loads(doc.to_json()))
    assert reloaded.page().frames["F"].children == ["t"]
    assert "frames" in doc.to_dict()["pages"]["p0"]


# ---------------------------------------------------------------- 13. group and frame invariants


def test_a_new_object_may_not_take_a_group_id() -> None:
    doc = Document()
    doc.apply_batch([_text("a"), _text("b"), {"op": "group", "group_id": "G", "ids": ["a", "b"]}])
    with pytest.raises(DocumentError, match="group"):
        doc.apply_dict(_text("G"))
    with pytest.raises(BatchError, match="group"):
        doc.apply_batch([_frame("G")])
    with pytest.raises(BatchError, match="object id"):
        doc.apply_batch([{"op": "group", "group_id": "a", "ids": ["b"]}])


def _page_with(frames: dict[str, list[str]], texts: list[str],
               groups: dict[str, str] | None = None) -> dict[str, Any]:
    page = Page(page_id="p0")
    for tid in texts:
        page.add(TextObject(text_id=tid, content=tid, x=0, y=0, width=10, height=10))
    for fid in frames:
        page.add(FrameObject(frame_id=fid, x=0, y=0, width=10, height=10))
    for obj in page.objects():
        if obj.id in (groups or {}):
            obj.group_id = (groups or {})[obj.id]
    data = page.to_dict()
    frames_out: Any = data["frames"]
    for fid, children in frames.items():
        frames_out[fid]["children"] = children
    return {"schema": "apeSketch.document.v1", "units": "css_px", "revision": 0,
            "active_page_id": "p0", "pages": {"p0": data}}


def test_loading_repairs_broken_frames_and_group_ids(caplog: pytest.LogCaptureFixture) -> None:
    data = _page_with(
        {
            "F1": ["a", "F1", "ghost", "F2"],  # itself and a missing id are dropped
            "F2": ["a", "b", "F1"],            # a is F1's already; F1 would be a loop
        },
        ["a", "b", "x"],
        groups={"a": "x", "b": "x"},           # group id equal to the object x
    )
    with caplog.at_level(logging.WARNING, logger="apeSketch.types"):
        doc = Document.from_dict(data)
    page = doc.page()
    assert page.frames["F1"].children == ["a", "F2"]
    assert page.frames["F2"].children == ["b"]
    new_group = page.texts["a"].group_id
    assert new_group is not None and new_group != "x" and page.texts["b"].group_id == new_group
    assert page.get(new_group) is None
    assert len(caplog.records) == 5
    # The repaired page is consistent: moving F1 carries a, F2 and b once each.
    doc.apply_dict({"op": "move", "ids": ["F1"], "dx": 1, "dy": 0})
    assert page.texts["b"].x == 1


def test_a_sound_page_loads_without_warnings(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="apeSketch.types"):
        Document.from_dict(_page_with({"F1": ["a", "F2"], "F2": ["b"]}, ["a", "b"]))
    assert caplog.records == []


# ---------------------------------------------------------------- 14. non-JSON bodies are a 400


@pytest.mark.parametrize("path", ["/api/asset", "/api/perf", "/api/sessions/load",
                                  "/api/sessions/open", "/api/claims", "/api/measure"])
@pytest.mark.parametrize("body", [b"{not json", b"\xff\xfe\x00garbage", b"{\"n\": NaN}"])
def test_every_json_route_answers_400_to_a_body_that_is_not_json(
    host: LiveHost, path: str, body: bytes
) -> None:
    status, answer = _post_bytes(host, path, body)
    assert status == 400, answer
    assert "error" in answer
