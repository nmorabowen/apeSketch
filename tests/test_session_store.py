"""Persistent session library tests."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from apeSketch.document import Document
from apeSketch.errors import DocumentError
from apeSketch.host import session_store
from apeSketch.host.session_store import SessionStore
from apeSketch.ops import AddText, BeginStroke, EndStroke
from apeSketch.session import SketchSession
from apeSketch.substrate import LEGACY_SESSION_DOC_NAMES, SESSION_DOC_NAME
from apeSketch.types import StrokeStyle


def _stroke(doc: Document, stroke_id: str = "s1") -> None:
    doc.apply(
        BeginStroke(
            stroke_id=stroke_id,
            author="t",
            style=StrokeStyle(color="#111111", width=2.0),
        )
    )
    doc.apply(EndStroke(stroke_id=stroke_id))


def test_session_store_create_list_load(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions")
    doc = Document()
    _stroke(doc)
    meta = store.create(doc, title="Bridge notes")
    assert meta.title == "Bridge notes"
    assert meta.revision == 2

    listed = store.list()
    assert len(listed) == 1
    assert listed[0].id == meta.id

    loaded_meta, loaded = store.load(meta.id)
    assert loaded_meta.id == meta.id
    assert len(loaded.strokes()) == 1
    assert loaded.revision == 2


@pytest.mark.parametrize("legacy_name", LEGACY_SESSION_DOC_NAMES)
def test_session_store_loads_legacy_document_name(tmp_path, legacy_name):
    store = SessionStore(tmp_path / "sessions")
    doc = Document()
    meta = store.create(doc, title="Legacy")
    legacy_path = store._dir(meta.id) / legacy_name
    current_path = store._dir(meta.id) / SESSION_DOC_NAME
    current_path.unlink()
    legacy_path.write_text(doc.to_json(), encoding="utf-8")

    loaded_meta, loaded = store.load(meta.id)
    assert loaded_meta.id == meta.id
    assert loaded.revision == doc.revision


@pytest.mark.parametrize("legacy_name", LEGACY_SESSION_DOC_NAMES)
def test_session_store_save_migrates_legacy_document_name(tmp_path, legacy_name):
    store = SessionStore(tmp_path / "sessions")
    doc = Document()
    meta = store.create(doc, title="Migrate")
    folder = store._dir(meta.id)
    legacy_path = folder / legacy_name
    current_path = folder / SESSION_DOC_NAME
    current_path.unlink()
    legacy_path.write_text(doc.to_json(), encoding="utf-8")

    store.save(meta.id, doc, title="Migrate")
    assert current_path.is_file()
    assert not legacy_path.is_file()
    assert current_path.name == "document.ape"


def test_session_store_save_rename_delete(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions")
    doc = Document()
    meta = store.create(doc, title="Draft")
    _stroke(doc, "a")
    saved = store.save(meta.id, doc)
    assert saved.revision == 2

    renamed = store.rename(meta.id, "Final")
    assert renamed.title == "Final"

    store.delete(meta.id)
    assert store.list() == []


def test_a_deleted_session_can_be_restored(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions")
    doc = Document()
    _stroke(doc, "a")
    meta = store.create(doc, title="Zapata")
    store.delete(meta.id)
    assert store.list() == [] and store.latest() is None

    assert store.restore(meta.id) == meta
    assert [m.id for m in store.list()] == [meta.id]
    assert len(store.load(meta.id)[1].strokes()) == 1
    with pytest.raises(DocumentError, match="not in the trash"):
        store.restore(meta.id)
    with pytest.raises(DocumentError, match="invalid session id"):
        store.restore("../sessions")


def test_the_trash_stays_out_of_git_and_keeps_the_last_deleted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session_store, "TRASH_LIMIT", 2)
    store = SessionStore(tmp_path / "sessions")
    ids = [store.create(Document(), title=str(n)).id for n in range(3)]
    for n, sid in enumerate(ids):
        store.delete(sid)
        os.utime(tmp_path / "sessions" / ".trash" / sid, (1000 + n, 1000 + n))
    # A fourth delete trims by age, not by name.
    last = store.create(Document(), title="last").id
    store.delete(last)
    trash = tmp_path / "sessions" / ".trash"
    assert {p.name for p in trash.iterdir() if p.is_dir()} == {ids[2], last}
    assert (trash / ".gitignore").read_text(encoding="utf-8") == "*\n"


def test_replace_document_broadcasts_snapshot() -> None:
    session = SketchSession()
    seen: list[dict] = []
    session.subscribe(seen.append)
    doc = Document()
    _stroke(doc)
    message = session.replace_document(doc, session_id="sdeadbeef", session_title="Kept")
    assert message["type"] == "snapshot"
    assert message["session"]["id"] == "sdeadbeef"
    assert message["session"]["title"] == "Kept"
    assert len(seen) == 1
    assert session.document.revision == 2


def _saved_bytes(store: SessionStore, session_id: str) -> bytes:
    return (store.root / session_id / SESSION_DOC_NAME).read_bytes()


def test_saving_twice_without_changes_is_byte_identical(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions")
    doc = Document()
    _stroke(doc)
    doc.apply(
        AddText(text_id="t1", content="viga \u00f1 \u2713", x=1.0, y=2.0, width=50.0, height=20.0)
    )
    meta = store.create(doc, title="Niño")
    first = _saved_bytes(store, meta.id)
    store.save(meta.id, doc)
    assert _saved_bytes(store, meta.id) == first
    # A document reloaded from disk saves to the same bytes too.
    _, loaded = store.load(meta.id)
    store.save(meta.id, loaded)
    assert _saved_bytes(store, meta.id) == first


def test_saved_document_is_canonical_json(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions")
    doc = Document()
    _stroke(doc)
    doc.apply(AddText(text_id="t1", content="viga \u00f1", x=1.0, y=2.0, width=50.0, height=20.0))
    meta = store.create(doc)
    raw = _saved_bytes(store, meta.id)
    assert raw.endswith(b"}\n") and not raw.endswith(b"\n\n")
    assert b"\r" not in raw
    assert "viga \u00f1".encode() in raw  # real UTF-8, not an escape
    text = raw.decode("utf-8")
    assert json.dumps(json.loads(text), indent=2, sort_keys=True, ensure_ascii=False) + "\n" == text
    assert text.startswith('{\n  "active_page_id"')


def test_meta_json_is_canonical_too(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "sessions")
    meta = store.create(Document(), title="Niño")
    raw = (store.root / meta.id / "meta.json").read_bytes()
    assert raw.endswith(b"}\n") and b"\r" not in raw
    assert "Niño".encode() in raw
    keys = list(json.loads(raw))
    assert keys == sorted(keys)
    store.rename(meta.id, "Niño")
    again = (store.root / meta.id / "meta.json").read_bytes()
    assert list(json.loads(again)) == keys


def test_a_lone_surrogate_still_saves_deterministically(tmp_path: Path) -> None:
    doc = Document()
    doc.apply(AddText(text_id="t1", content="x\ud800y", x=1.0, y=2.0, width=50.0, height=20.0))
    one, two = tmp_path / "one.ape", tmp_path / "two.ape"
    doc.save(one)
    doc.save(two)
    assert one.read_bytes() == two.read_bytes()
    assert Document.load(one).page().texts["t1"].content == "x\ud800y"
