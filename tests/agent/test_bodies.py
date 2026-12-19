"""The tool bodies as plain dicts, without the MCP SDK (spec 0.7).

They run over ``LocalBackend`` on a board file: listing, argument checks,
the envelope and its codes, and every tool's result shape.
"""

from __future__ import annotations

import importlib.util
import threading
import time
from pathlib import Path

import pytest
from agentkit import ok, refused, stroke_op, text_op

from apeSketch.agent import bodies
from apeSketch.agent.local import LocalBackend
from apeSketch.document import Document

SPEC_TOOLS = {
    "session_list",
    "session_open",
    "session_new",
    "session_save",
    "session_rename",
    "page_get",
    "render",
    "apply",
    "revert",
    "history",
    "restore",
    "find",
    "changes_since",
    "wait_for_change",
    "claim",
    "release",
}
HAS_PNG = importlib.util.find_spec("resvg_py") is not None and (
    importlib.util.find_spec("PIL") is not None
)


@pytest.fixture
def board(tmp_path: Path) -> LocalBackend:
    path = tmp_path / "board.ape"
    Document().save(path)
    return LocalBackend(file=path, client="test")


def test_every_spec_tool_is_listed_with_an_object_schema() -> None:
    listed = bodies.tools()
    names = {tool["name"] for tool in listed}
    assert SPEC_TOOLS <= names
    assert names - SPEC_TOOLS == {"measure", "reattach", "presence", "questions", "pages"}
    for tool in listed:
        assert tool["inputSchema"]["type"] == "object"
        assert tool["description"]


def test_unknown_tool_and_argument_are_invalid(board: LocalBackend) -> None:
    assert bodies.call(board, "no_such", {})["error"]["code"] == "INVALID_ARGUMENT"
    error = refused(board, "page_get", "INVALID_ARGUMENT", colour="red")
    assert "colour" in error["message"]
    error = refused(board, "apply", "INVALID_ARGUMENT", ops=[text_op("a", 0, 0, 100, 40)])
    assert "base_revision" in error["message"]
    assert bodies.call(board, "page_get", "not an object")["error"]["code"] == "INVALID_ARGUMENT"


def test_apply_returns_rev_ids_and_a_generated_key(board: LocalBackend) -> None:
    done = ok(board, "apply", ops=[text_op("hello", 10, 10, 200, 40)], base_revision=0, note="hi")
    assert done["rev"] == 1 and done["revision"] == 1 and done["applied"] == 1
    assert done["ids"]["0"].startswith("agent-test-1-")
    assert done["idempotency_key"].startswith("agent:test#1:")
    page = ok(board, "page_get")
    (text,) = page["objects"]
    assert text["author"] == "agent:test#1" == page["actor"]
    assert text["kind"] == "text" and text["lines"] == 1 and text["overflow"] is False
    assert text["bbox"]["width"] >= 200 and text["content"] == "hello"


def test_same_idempotency_key_applies_once(board: LocalBackend) -> None:
    args = {"ops": [text_op("once", 0, 0, 100, 40)], "base_revision": 0, "idempotency_key": "k1"}
    first = ok(board, "apply", **args)
    second = ok(board, "apply", **args)
    assert first["rev"] == second["rev"] == 1
    assert len(ok(board, "page_get")["objects"]) == 1


def test_stale_names_the_changed_ids(board: LocalBackend) -> None:
    made = ok(board, "apply", ops=[text_op("v1", 0, 0, 100, 40)], base_revision=0)
    tid = made["ids"]["0"]
    edit = {"op": "set_text_content", "text_id": tid, "content": "v2"}
    error = refused(board, "apply", "STALE", ops=[edit], base_revision=0)
    assert error["changed"] == [tid]
    envelope = bodies.call(board, "apply", {"ops": [edit], "base_revision": 0})
    assert envelope["revision"] == 1
    # Re-read only what changed, retry on the new base.
    reread = ok(board, "page_get", ids=[tid])
    assert [o["id"] for o in reread["objects"]] == [tid]
    assert ok(board, "apply", ops=[edit], base_revision=reread["revision"])["rev"] == 2


def test_a_bad_op_names_its_index_and_applies_nothing(board: LocalBackend) -> None:
    bad = {"op": "erase_text", "text_id": "nope"}
    error = refused(
        board, "apply", "INVALID_ARGUMENT", ops=[text_op("a", 0, 0, 90, 40), bad], base_revision=0
    )
    assert error["index"] == 1
    assert ok(board, "page_get")["objects"] == []
    error = refused(board, "apply", "INVALID_ARGUMENT", ops=[{"op": "explode"}], base_revision=0)
    assert error["index"] == 0


def test_another_actors_object_needs_allow_foreign(board: LocalBackend) -> None:
    board.session.apply_dict({**text_op("mine", 0, 0, 100, 40), "text_id": "t-h", "author": "nico"})
    erase = {"op": "erase_text", "text_id": "t-h"}
    error = refused(board, "apply", "REFUSED", ops=[erase], base_revision=1)
    assert error["foreign"] == ["t-h"]
    assert ok(board, "apply", ops=[erase], base_revision=1, allow_foreign=["t-h"])["rev"] == 2


def test_find_by_text_kind_author_and_region(board: LocalBackend) -> None:
    ok(
        board,
        "apply",
        ops=[
            text_op("Column C1 axial", 0, 0, 200, 40),
            text_op("Beam B2", 400, 0, 200, 40),
            stroke_op([(0, 300), (100, 320)]),
        ],
        base_revision=0,
    )
    assert [o["content"] for o in ok(board, "find", text="c1")["objects"]] == ["Column C1 axial"]
    assert ok(board, "find", kind="stroke")["total"] == 1
    assert ok(board, "find", author="agent:test#1")["total"] == 3
    assert ok(board, "find", author="nico")["total"] == 0
    hit = ok(board, "find", region={"x": 350, "y": -10, "width": 300, "height": 60})
    assert [o["content"] for o in hit["objects"]] == ["Beam B2"]
    refused(board, "find", "INVALID_ARGUMENT", kind="circle")


def test_measure_matches_the_layout_the_page_reports(board: LocalBackend) -> None:
    text = "A long engineering note that has to wrap onto more than one line here"
    measured = ok(board, "measure", content=text, width=180, font_size=20)
    assert len(measured["lines"]) > 1
    height = measured["content_height"]
    ok(board, "apply", ops=[{**text_op(text, 0, 0, 180, height)}], base_revision=0)
    (obj,) = ok(board, "page_get")["objects"]
    assert obj["overflow"] is False and obj["lines"] == len(measured["lines"])
    assert obj["bbox"]["height"] == pytest.approx(height)
    refused(board, "measure", "INVALID_ARGUMENT", content="x")


def test_changes_since_names_each_author(board: LocalBackend) -> None:
    board.session.apply_dict({**stroke_op([(0, 0), (5, 5)]), "stroke_id": "s-h", "author": "nico"})
    ok(board, "apply", ops=[text_op("x", 0, 50, 90, 40)], base_revision=1, note="agent note")
    changes = ok(board, "changes_since", rev=0)
    assert changes["authors"] == ["nico", "agent:test#1"]
    assert changes["complete"] is True and changes["revision"] == 2
    assert [r["note"] for r in changes["revisions"]] == ["", "agent note"]
    assert "s-h" in changes["touched"]["p0"]
    assert ok(board, "changes_since", rev=2)["revisions"] == []


def test_wait_for_change_times_out_or_returns_the_new_revision(board: LocalBackend) -> None:
    started = time.monotonic()
    quiet = ok(board, "wait_for_change", rev=0, timeout=0.2)
    assert quiet["timed_out"] is True and quiet["changed"] is False
    assert time.monotonic() - started < 2
    refused(board, "wait_for_change", "INVALID_ARGUMENT", rev=0, timeout=61)

    def draw() -> None:
        time.sleep(0.2)
        board.session.apply_dict({**stroke_op([(0, 0), (9, 9)]), "stroke_id": "s1"})

    threading.Thread(target=draw).start()
    woke = ok(board, "wait_for_change", rev=0, timeout=10)
    assert woke["changed"] is True and woke["revision"] == 1
    # Already past: returns at once.
    assert ok(board, "wait_for_change", rev=0, timeout=10)["revision"] == 1


def test_claims_show_in_page_get_end_on_commit_and_expire(board: LocalBackend) -> None:
    region = {"x": 0, "y": 0, "width": 300, "height": 200}
    claim = ok(board, "claim", region=region, ttl=30, note="drawing the frame")
    assert claim["actor"] == "agent:test#1" and claim["expires_in"] > 29
    (listed,) = ok(board, "page_get")["claims"]
    assert listed["claim_id"] == claim["claim_id"] and listed["note"] == "drawing the frame"
    # Released when that actor's batch on that page commits.
    ok(board, "apply", ops=[text_op("frame", 10, 10, 100, 40)], base_revision=0)
    assert ok(board, "page_get")["claims"] == []
    # A short lease runs out by itself.
    ok(board, "claim", region=region, ttl=0.2)
    time.sleep(0.4)
    assert ok(board, "page_get")["claims"] == []
    # Released by hand; twice is refused.
    again = ok(board, "claim", region=region)
    assert ok(board, "release", claim_id=again["claim_id"])["released"] == again["claim_id"]
    refused(board, "release", "INVALID_ARGUMENT", claim_id=again["claim_id"])
    refused(board, "claim", "INVALID_ARGUMENT", region=region, ttl=601)
    refused(board, "claim", "INVALID_ARGUMENT", region={"x": 0, "y": 0, "width": 0, "height": 5})


def test_session_tools_in_file_mode(board: LocalBackend, tmp_path: Path) -> None:
    listed = ok(board, "session_list")
    assert listed["agent"]["mode"] == "local" and listed["agent"]["read_only"] is None
    assert listed["sessions"][0]["path"].endswith("board.ape")
    other = tmp_path / "other.ape"
    made = ok(board, "session_new", path=str(other))
    assert other.is_file() and made["active"]["file"] == str(other.resolve())
    refused(board, "session_new", "REFUSED", path=str(other))
    refused(board, "session_rename", "REFUSED", title="x")
    refused(board, "session_open", "INVALID_ARGUMENT", id="s1234")
    refused(board, "session_open", "INVALID_ARGUMENT", path=str(tmp_path / "missing.ape"))
    assert ok(board, "session_save")["file"] == str(other.resolve())
    refused(board, "reattach", "REFUSED")


@pytest.mark.skipif(not HAS_PNG, reason="the [render] extra and Pillow are not installed")
def test_render_returns_a_png_and_the_pixel_to_page_map(board: LocalBackend) -> None:
    from agentkit import png_image

    ok(board, "apply", ops=[stroke_op([(100, 100), (500, 300)], color="#ff0000")], base_revision=0)
    shot = ok(board, "render", fit="content", scale=1)
    image = png_image(shot)
    assert image.size == (shot["width"], shot["height"])
    view, mapping = shot["view"], shot["pixel_to_page"]
    assert mapping["x0"] == view["x"] and mapping["page_per_px_x"] == pytest.approx(1.0, rel=0.01)
    # The red ink's middle, mapped back through pixel_to_page, is on the stroke.
    red = [
        (x, y)
        for x in range(image.width)
        for y in range(image.height)
        if image.getpixel((x, y))[0] > 200 and image.getpixel((x, y))[1] < 80
    ]
    px, py = red[len(red) // 2]
    page_x = mapping["x0"] + px * mapping["page_per_px_x"]
    page_y = mapping["y0"] + py * mapping["page_per_px_y"]
    assert 100 <= page_x <= 500 and abs(page_y - (100 + (page_x - 100) * 0.5)) < 6
    page = ok(board, "render", fit="page", max_side=640)
    assert max(page["width"], page["height"]) == 640 and page["scale_capped"] is True
    obj_id = ok(board, "page_get")["objects"][0]["id"]
    one = ok(board, "render", fit="object", object_id=obj_id, margin=0)
    assert one["view"]["width"] == pytest.approx(400 + 3, abs=0.5)
    refused(board, "render", "INVALID_ARGUMENT", fit="region")
    refused(board, "render", "INVALID_ARGUMENT", fit="object", object_id="nope")
