"""Local mode (spec 0.7): a board file or a root's library, read-only while a host holds it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from agentkit import ok, refused, stamped_host, text_op

from apeSketch.agent.local import LocalBackend, file_host, free_actor
from apeSketch.document import Document
from apeSketch.host.instance import live_host, resolve_instance


def test_writes_are_refused_while_a_host_stamp_is_live(tmp_path: Path) -> None:
    root = tmp_path / "root"
    local = LocalBackend(root=root, client="test")
    ok(local, "apply", ops=[text_op("before", 0, 0, 100, 40)], base_revision=0)
    with stamped_host(root):
        assert live_host(resolve_instance(root=root)) is not None
        error = refused(
            local, "apply", "REFUSED", ops=[text_op("during", 0, 60, 100, 40)], base_revision=1
        )
        assert "host is live" in error["message"]
        refused(local, "session_save", "REFUSED")
        refused(local, "session_new", "REFUSED", title="x")
        # Reads still work.
        assert len(ok(local, "page_get")["objects"]) == 1
        assert ok(local, "session_list")["agent"]["read_only"]
    # The host is gone (its stamp cleared): writable again.
    assert ok(local, "apply", ops=[text_op("after", 0, 60, 100, 40)], base_revision=1)["rev"] == 2


def test_writes_are_refused_while_a_file_bound_host_holds_the_file(tmp_path: Path) -> None:
    path = tmp_path / "work" / "plan.ape"
    path.parent.mkdir()
    Document().save(path)
    local = LocalBackend(file=path, client="test")
    # The host's root is the file's default instance root, where file_host looks.
    with stamped_host(path.parent / ".apeSketch") as host:
        host.http.file_path = path.resolve()
        assert file_host(path) is not None
        refused(local, "apply", "REFUSED", ops=[text_op("x", 0, 0, 90, 40)], base_revision=0)
        assert ok(local, "page_get")["revision"] == 0
        # Another file is not held.
        host.http.file_path = tmp_path / "elsewhere.ape"
        assert file_host(path) is None
    assert ok(local, "apply", ops=[text_op("x", 0, 0, 90, 40)], base_revision=0)["rev"] == 1


def test_file_hosts_of_the_desktop_shell_are_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user_data = tmp_path / "desktop"
    monkeypatch.setenv("APESKETCH_USER_DATA", str(user_data))
    path = tmp_path / "board.ape"
    Document().save(path)
    with stamped_host(user_data / "instances" / "0123456789abcdef") as host:
        host.http.file_path = path.resolve()
        found = file_host(path)
        assert found is not None and found.http_port == host.http_port


def test_saves_are_atomic_canonical_and_deterministic(tmp_path: Path) -> None:
    path = tmp_path / "board.ape"
    Document().save(path)
    local = LocalBackend(file=path, client="test")
    ok(local, "apply", ops=[text_op("é ≥ φ", 0, 0, 120, 40)], base_revision=0)
    first = path.read_bytes()
    assert first.endswith(b"\n") and b"\r\n" not in first
    assert "é ≥ φ".encode() in first  # real UTF-8, not escapes
    ok(local, "session_save")
    assert path.read_bytes() == first
    assert json.loads(first)["schema"] == "apeSketch.document.v1"
    assert not list(tmp_path.glob(".*.tmp"))


def test_a_file_changed_on_disk_is_refused_until_reopened(tmp_path: Path) -> None:
    path = tmp_path / "board.ape"
    Document().save(path)
    local = LocalBackend(file=path, client="test")
    other = Document()
    other.apply_dict({**text_op("someone else", 0, 0, 100, 40), "text_id": "t-x"})
    other.save(path)
    error = refused(local, "apply", "REFUSED", ops=[text_op("a", 0, 0, 90, 40)], base_revision=0)
    assert "changed on disk" in error["message"]
    ok(local, "session_open", path=str(path))
    assert [o["id"] for o in ok(local, "page_get")["objects"]] == ["t-x"]
    assert ok(local, "apply", ops=[text_op("a", 0, 60, 90, 40)], base_revision=1)["rev"] == 2


def test_every_readable_suffix_opens_and_other_products_are_refused(tmp_path: Path) -> None:
    for name in ("a.ape", "b.ape.json", "c.apesketch.json"):
        path = tmp_path / name
        Document().save(path)
        assert ok(LocalBackend(file=path), "page_get")["revision"] == 0
    cad = tmp_path / "frame.ape"
    cad.write_text(json.dumps({"schema": "apeCAD.document.v1", "units": "mm"}), encoding="utf-8")
    board = LocalBackend(file=tmp_path / "a.ape")
    error = refused(board, "session_open", "INVALID_ARGUMENT", path=str(cad))
    assert "apeCAD" in error["message"]
    refused(board, "session_open", "INVALID_ARGUMENT", path=str(tmp_path / "notes.txt"))


def test_library_mode_lists_opens_and_renames_sessions(tmp_path: Path) -> None:
    root = tmp_path / "root"
    local = LocalBackend(root=root, client="test")
    assert ok(local, "session_list")["sessions"] == []
    ok(local, "apply", ops=[text_op("first", 0, 0, 100, 40)], base_revision=0)
    (meta,) = ok(local, "session_list")["sessions"]
    made = ok(local, "session_new", title="Second")
    assert made["active"]["title"] == "Second" and made["active"]["revision"] == 0
    ok(local, "session_open", id=meta["id"])
    assert ok(local, "page_get")["objects"][0]["content"] == "first"
    renamed = ok(local, "session_rename", title="Renamed")
    assert renamed["session"]["title"] == "Renamed"
    titles = {m["title"] for m in ok(local, "session_list")["sessions"]}
    assert titles == {"Renamed", "Second"}
    board = tmp_path / "import.ape"
    Document().save(board)
    imported = ok(local, "session_open", path=str(board))
    assert imported["active"]["title"] == "import"


def test_the_local_actor_is_one_no_author_of_the_board_uses(tmp_path: Path) -> None:
    assert free_actor("x", ["agent:x#1", "agent:x#2", "agent:y#3", "nico"]) == "agent:x#3"
    path = tmp_path / "board.ape"
    doc = Document()
    doc.apply_dict({**text_op("old", 0, 0, 90, 40), "text_id": "t1", "author": "agent:test#1"})
    doc.save(path)
    local = LocalBackend(file=path, client="test")
    assert local.actor == "agent:test#2"
    # An object of the earlier agent is foreign to this one.
    erase = {"op": "erase_text", "text_id": "t1"}
    refused(local, "apply", "REFUSED", ops=[erase], base_revision=1)
