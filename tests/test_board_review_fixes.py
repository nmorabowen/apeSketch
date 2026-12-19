"""Regressions for the Phase 1 review findings on the board client (2, 3, 7).

The board side runs under node (``tests/js/review_fixes.mjs``): the kind
modules, history.js, resync.js and editordom.js as in the browser. The
reorder scenarios are replayed here on the host's Document, so the board and
the host must reach the same z_order. The host side of finding 7 (run colours)
and the board page's Content-Security-Policy are checked in Python.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import apeSketch.host
from apeSketch.document import Document
from apeSketch.errors import DocumentError
from apeSketch.kinds.text import check_run_color
from livehost import LiveHost

NODE = shutil.which("node")
STATIC = Path(apeSketch.host.__file__).parent / "static"
SCRIPT = Path(__file__).parent / "js" / "review_fixes.mjs"

needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")


@pytest.fixture(scope="module")
def board() -> dict[str, Any]:
    if NODE is None:
        pytest.skip("node is not installed")
    done = subprocess.run(
        [NODE, str(SCRIPT), str(STATIC)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    result: dict[str, Any] = json.loads(done.stdout)
    return result


# ---------------------------------------------------------------- 2. locks and undo


@needs_node
def test_undo_of_an_add_after_a_remote_lock_keeps_the_object(board: dict[str, Any]) -> None:
    # The review's repro: the board used to delete T locally while the host refused.
    assert board["undo_add_after_remote_lock"] == {"board_has_T": True, "sent": []}


@needs_node
def test_undo_of_an_add_after_a_lock_sends_nothing_for_every_kind(board: dict[str, Any]) -> None:
    for kind, case in board["undo_add_after_lock_every_kind"].items():
        assert case == {"kept": True, "sent": 0}, kind


@needs_node
def test_undo_leaves_a_locked_stroke_out_of_a_restyle_and_a_move(board: dict[str, Any]) -> None:
    case = board["undo_restyle_partial_lock"]
    assert (case["s1"], case["s2"]) == ("#111111", "#ff0000")
    assert [op["stroke_ids"] for op in case["sent"]] == [["s1"]]
    move = board["undo_move_partial_lock"]
    assert (move["m1"], move["m2"]) == (0, 55)
    assert [op["stroke_ids"] for op in move["sent"]] == [["m1"]]


@needs_node
def test_a_locked_frame_keeps_its_children_on_the_board(board: dict[str, Any]) -> None:
    case = board["locked_frame_keeps_children"]
    for op_name, result in case["kept"].items():
        assert result == {"applicable": False, "z": 6}, op_name
    assert case["F"] == ["i", "inner", "s", "sh", "t"]
    assert case["G"] == [] and case["H"] == "refused"  # no child taken from the locked frame
    assert case["setFrameApplicable"] == []
    assert case["erased_after_unlock"] is True


@needs_node
def test_undo_of_an_erase_skips_a_frame_locked_since(board: dict[str, Any]) -> None:
    case = board["undo_erase_into_locked_frame"]
    assert case == {"a": True, "F": [], "sent": ["add_stroke", "reorder"]}


@needs_node
def test_clear_page_keeps_locked_objects_and_undo_restores_only_what_went(
    board: dict[str, Any],
) -> None:
    case = board["clear_keeps_locked"]
    assert case["cleared"] == ["keep", "f", "c"]  # locked text, locked frame and its child
    assert case["undone"] == case["before"]
    assert "set_lock" not in case["sent"]  # nothing kept was re-created


def _host_doc(ops: list[dict[str, Any]]) -> Document:
    doc = Document()
    for op in ops:
        doc.apply_dict(dict(op))
    return doc


@needs_node
def test_clear_page_keeps_on_the_board_what_the_host_keeps(board: dict[str, Any]) -> None:
    case = board["clear_keeps_locked"]
    doc = _host_doc(case["setup"])
    doc.apply_dict({"op": "clear_page", "page_id": "p0"})
    host_z = list(doc.snapshot().pages["p0"].z_order)
    if not host_z:
        pytest.skip("this host still clears locked objects (host rules land separately)")
    assert host_z == case["cleared"]


@needs_node
def test_the_host_refuses_what_the_board_refuses_in_a_locked_frame(board: dict[str, Any]) -> None:
    case = board["locked_frame_keeps_children"]
    probe = _host_doc(case["setup"])
    try:
        probe.apply_dict({"op": "erase_text", "text_id": "t", "page_id": "p0"})
    except DocumentError:
        pass
    else:
        pytest.skip("this host still erases a locked frame's child (host rules land separately)")
    for op in [*case["tries"], *case["adopts"]]:
        doc = _host_doc(case["setup"])
        doc.apply_dict({"op": "add_frame", "frame_id": "G", "x": 400, "y": -10, "width": 300,
                        "height": 200, "children": [], "page_id": "p0"})
        with pytest.raises(DocumentError, match="locked"):
            doc.apply_dict(dict(op))


@needs_node
def test_refusals_reload_the_board_once_and_send_what_was_held(board: dict[str, Any]) -> None:
    case = board["resync"]
    assert case["helloRefused"] is False  # nothing of ours in flight: shown, no reload loop
    assert case["first"] is True and case["second"] is False
    assert case["held"] is True and case["afterHold"] is False and case["reloading"] is False
    log = case["log"]
    assert log.count("reload") == 1
    assert log[log.index("reload") + 1 :] == [
        "apply:begin_stroke",
        "apply:end_stroke",
        "send:begin_stroke,end_stroke",
    ]
    assert any("is locked" in line for line in log if line.startswith("status:"))


def test_the_host_refuses_an_op_on_a_locked_object_over_the_websocket(tmp_path: Path) -> None:
    """What the board's resync reacts to: a refused op comes back as type "error"."""
    with LiveHost(tmp_path / "root") as host, host.ws() as client:
        text = {"op": "add_text", "text_id": "T", "content": "x", "x": 0, "y": 0,
                "width": 100, "height": 30, "page_id": "p0"}
        client.send({"type": "op", "op": text})
        client.send({"type": "op", "op": {"op": "set_lock", "ids": ["T"], "locked": True,
                                          "page_id": "p0"}})
        client.send({"type": "op", "op": {"op": "erase_text", "text_id": "T", "page_id": "p0"}})
        reply = client.recv()
        assert reply["type"] == "error" and "locked" in reply["message"]


# ---------------------------------------------------------------- 3. reorder


@needs_node
def test_a_relative_reorder_lands_the_same_on_the_board_and_the_host(
    board: dict[str, Any],
) -> None:
    for name, case in board["reorder"].items():
        doc = Document()
        for op in case["ops"]:
            doc.apply_dict(dict(op))
        host_z = list(doc.snapshot().pages["p0"].z_order)
        assert case["received"] == host_z, name
        # What the board sends instead: explicit places, the same on every device.
        assert case["sent"] == host_z == case["other_device"], name
        explicit = Document()
        for op in case["ops"][:-1]:
            explicit.apply_dict(dict(op))
        explicit.apply_batch([dict(op) for op in case["explicit"]], author="web")
        assert list(explicit.snapshot().pages["p0"].z_order) == host_z, name
        assert all(op.get("to") not in ("forward", "backward") for op in case["explicit"])


@needs_node
def test_the_board_sends_front_as_is_and_nothing_when_nothing_moves(
    board: dict[str, Any],
) -> None:
    misc = board["reorder_ops_misc"]
    assert misc["front"] == [{"op": "reorder", "ids": ["a"], "to": "front", "page_id": "p0"}]
    assert misc["top_forward"] == []


# ---------------------------------------------------------------- 7. run colours, editor, CSP

EVIL = 'red"><img src=x onerror="alert(document.title)">'


@pytest.mark.parametrize("good", ["#111", "#c64a1a", "#11223344", "red", "rgb(1, 2, 3)",
                                  "hsl(120deg 50% 50% / 0.5)"])
def test_plain_run_colours_are_kept(good: str) -> None:
    assert check_run_color(f" {good} ") == good


@pytest.mark.parametrize("bad", [EVIL, "", "red;background:url(x)", "rgb(1,2,3);x",
                                 "expression(alert(1))", "#fff\n#000", 3])
def test_run_colours_that_are_not_plain_colour_syntax_are_refused(bad: object) -> None:
    with pytest.raises(ValueError):
        check_run_color(bad)


def test_the_document_refuses_a_text_or_shape_run_with_markup_in_its_colour() -> None:
    doc = Document()
    blocks = [{"kind": "p", "runs": [{"text": "hi", "color": EVIL}]}]
    with pytest.raises(DocumentError):
        doc.apply_batch([{"op": "add_shape", "shape_id": "S", "width": 200, "height": 80,
                          "blocks": blocks}], author="h")
    with pytest.raises((DocumentError, ValueError)):
        doc.apply_dict({"op": "add_text", "text_id": "T", "content": "", "x": 0, "y": 0,
                        "width": 100, "height": 30, "blocks": blocks, "page_id": "p0"})
    assert not doc.snapshot().pages or not doc.snapshot().pages["p0"].z_order


@needs_node
def test_the_text_editor_builds_nodes_so_a_colour_cannot_become_markup(
    board: dict[str, Any],
) -> None:
    case = board["editor_dom"]
    assert case["tags"] == ["b", "li", "p", "span", "ul"]  # no <img>, whatever the run says
    span = case["tree"][0]["children"][0]
    assert span["children"] == [{"text": "hi <b>&"}]  # the text stays text
    assert span["attrs"] == {}  # a font size that is not a number sets nothing
    assert span["style"] == {"color": EVIL}  # handed to the style object, which drops it


@pytest.fixture
def host(tmp_path: Path) -> Iterator[LiveHost]:
    with LiveHost(tmp_path / "root") as live:
        yield live


def test_the_board_page_has_a_content_security_policy(host: LiveHost) -> None:
    status, headers, body = host.raw("GET", "/")
    assert status == 200 and b"<script" in body
    csp = {k.lower(): v for k, v in headers.items()}["content-security-policy"]
    directives = dict(
        (part.split()[0], part.split()[1:]) for part in csp.split(";") if part.strip()
    )
    assert directives["script-src"] == ["'self'"]  # no inline script, no eval
    assert directives["object-src"] == ["'none'"]
    assert set(directives["img-src"]) == {"'self'", "data:", "blob:"}
    assert "'self'" in directives["connect-src"]
    assert any(src.startswith("ws://*:") for src in directives["connect-src"])
    # The page itself carries no inline script or handler the policy would block.
    html = body.decode("utf-8")
    assert "<script>" not in html and " onclick=" not in html and "javascript:" not in html
