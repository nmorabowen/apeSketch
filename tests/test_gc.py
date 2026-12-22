"""``python -m apeSketch gc-assets`` (spec 0.6)."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

from apeSketch.assets import AssetStore
from apeSketch.document import Document
from apeSketch.host.asset_gc import gc_assets, referenced_asset_ids
from apeSketch.host.cli import main
from apeSketch.host.instance import HostStamp, resolve_instance, write_stamp
from apeSketch.host.session_store import SessionStore
from apeSketch.ops import AddImage, EraseImage

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _doc_with_image(asset_id: str, *, page_id: str = "p0") -> Document:
    doc = Document()
    doc.apply(
        AddImage(
            image_id="img-1",
            asset_id=asset_id,
            x=0,
            y=0,
            width=10,
            height=10,
            page_id=page_id,
        )
    )
    return doc


def _put(root: Path, tag: bytes) -> str:
    return AssetStore(root / "assets").put_bytes(PNG + tag, "image/png").asset_id


def _files(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


def test_removes_only_unreferenced_assets(tmp_path: Path) -> None:
    root = tmp_path / "root"
    used, unused = _put(root, b"1"), _put(root, b"2")
    SessionStore(root / "sessions").create(_doc_with_image(used), title="One")
    report = gc_assets(root / "sessions", root / "assets", dry_run=False)
    assert report.stale == (unused,)
    assert report.referenced == (used,)
    assert report.documents == 1
    assert report.stale_bytes > 0
    assert _files(root / "assets") == [f"{used}.mime", f"{used}.png"]


def test_a_deleted_session_keeps_its_images_until_it_leaves_the_trash(tmp_path: Path) -> None:
    root = tmp_path / "root"
    used = _put(root, b"1")
    store = SessionStore(root / "sessions")
    store.delete(store.create(_doc_with_image(used), title="One").id)
    report = gc_assets(root / "sessions", root / "assets", dry_run=False)
    assert report.stale == ()


def test_dry_run_removes_nothing(tmp_path: Path) -> None:
    root = tmp_path / "root"
    used, unused = _put(root, b"1"), _put(root, b"2")
    SessionStore(root / "sessions").create(_doc_with_image(used))
    before = _files(root / "assets")
    report = gc_assets(root / "sessions", root / "assets", dry_run=True)
    assert report.stale == (unused,)
    assert not report.removed
    assert _files(root / "assets") == before


def test_every_page_of_every_session_counts(tmp_path: Path) -> None:
    root = tmp_path / "root"
    a, b, c = _put(root, b"a"), _put(root, b"b"), _put(root, b"c")
    store = SessionStore(root / "sessions")
    store.create(_doc_with_image(a, page_id="p0"))
    doc = _doc_with_image(b, page_id="p0")
    doc.apply_dict({"op": "add_page", "page_id": "p1"})
    doc.apply(
        AddImage(image_id="img-2", asset_id=c, x=0, y=0, width=1, height=1, page_id="p1")
    )
    store.create(doc)
    refs, scanned = referenced_asset_ids(root / "sessions")
    assert refs == {a, b, c}
    assert scanned == 2
    assert gc_assets(root / "sessions", root / "assets", dry_run=False).stale == ()


@pytest.mark.parametrize("name", ["document.ape", "document.ape.json", "document.apesketch.json"])
def test_every_suffix_substrate_reads_is_scanned(tmp_path: Path, name: str) -> None:
    root = tmp_path / "root"
    used, unused = _put(root, b"1"), _put(root, b"2")
    folder = root / "sessions" / "s1"
    folder.mkdir(parents=True)
    _doc_with_image(used).save(folder / name)
    (folder / "meta.json").write_text('{"id": "s1"}', encoding="utf-8")
    report = gc_assets(root / "sessions", root / "assets", dry_run=True)
    assert report.stale == (unused,)
    assert report.documents == 1


def test_legacy_random_ids_are_removed_when_unreferenced(tmp_path: Path) -> None:
    root = tmp_path / "root"
    assets = root / "assets"
    assets.mkdir(parents=True)
    (assets / "a-Qx9_kL2-mP.png").write_bytes(PNG)
    (assets / "a-Qx9_kL2-mP.mime").write_text("image/png", encoding="utf-8")
    (assets / "notes.txt").write_text("not ours", encoding="utf-8")
    SessionStore(root / "sessions")
    report = gc_assets(root / "sessions", assets, dry_run=False)
    assert report.stale == ("a-Qx9_kL2-mP",)
    assert _files(assets) == ["notes.txt"]


def test_a_document_that_cannot_be_read_blocks_the_clean_up(tmp_path: Path) -> None:
    root = tmp_path / "root"
    _put(root, b"1")
    folder = root / "sessions" / "s1"
    folder.mkdir(parents=True)
    (folder / "document.ape").write_text("{ not json", encoding="utf-8")
    with pytest.raises(Exception, match="cannot read"):
        gc_assets(root / "sessions", root / "assets", dry_run=False)
    assert len(_files(root / "assets")) == 2


def test_also_counts_a_document_outside_the_library(tmp_path: Path) -> None:
    root = tmp_path / "root"
    kept, unused = _put(root, b"1"), _put(root, b"2")
    outside = tmp_path / "bound.ape"
    _doc_with_image(kept).save(outside)
    (root / "sessions").mkdir()
    report = gc_assets(root / "sessions", root / "assets", dry_run=True, also=[outside])
    assert report.stale == (unused,)


def test_missing_asset_folder_is_fine(tmp_path: Path) -> None:
    report = gc_assets(tmp_path / "sessions", tmp_path / "assets", dry_run=False)
    assert report.stale == ()
    assert report.documents == 0


def test_cli_subcommand(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "root"
    used, unused = _put(root, b"1"), _put(root, b"2")
    SessionStore(root / "sessions").create(_doc_with_image(used))
    main(["gc-assets", "--root", str(root), "--dry-run"])
    out = capsys.readouterr().out
    assert f"would remove {unused}" in out
    assert used not in out
    assert len(_files(root / "assets")) == 4
    main(["gc-assets", "--root", str(root)])
    out = capsys.readouterr().out
    assert f"remove {unused}" in out
    assert _files(root / "assets") == [f"{used}.mime", f"{used}.png"]


def test_cli_refuses_a_live_host_unless_dry_run(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "root"
    unused = _put(root, b"2")
    paths = resolve_instance(root=root)
    stamp = HostStamp(pid=1, http_port=1, ws_port=0, root=str(paths.root), advertise_host="x")
    write_stamp(paths.stamp, stamp)
    monkeypatch.setattr("apeSketch.host.cli.live_host", lambda _paths: stamp)
    with pytest.raises(SystemExit) as excinfo:
        main(["gc-assets", "--root", str(root)])
    assert excinfo.value.code == 2
    assert "host is running" in capsys.readouterr().err
    assert len(_files(root / "assets")) == 2
    main(["gc-assets", "--root", str(root), "--dry-run"])
    assert f"would remove {unused}" in capsys.readouterr().out


def test_cli_unreadable_document_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path / "root"
    _put(root, b"1")
    folder = root / "sessions" / "s1"
    folder.mkdir(parents=True)
    (folder / "document.ape").write_text(json.dumps([1]), encoding="utf-8")
    with pytest.raises(SystemExit) as excinfo:
        main(["gc-assets", "--root", str(root)])
    assert excinfo.value.code == 2
    assert "nothing removed" in capsys.readouterr().err


def test_an_erased_image_in_the_saved_history_is_not_referenced(tmp_path: Path) -> None:
    # The saved revision log names ids, never assets: only the pages count.
    root = tmp_path / "root"
    gone, kept = _put(root, b"g"), _put(root, b"k")
    doc = _doc_with_image(gone)
    doc.apply(EraseImage(image_id="img-1"))
    doc.apply(AddImage(image_id="img-2", asset_id=kept, x=0, y=0, width=1, height=1))
    SessionStore(root / "sessions").create(doc)
    assert doc.to_dict()["history"]
    report = gc_assets(root / "sessions", root / "assets", dry_run=True)
    assert report.referenced == (kept,)
    assert report.stale == (gone,)
