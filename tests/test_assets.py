"""Content-addressed assets (spec 0.6): same bytes, same id, one write."""

from __future__ import annotations

import base64
import os
import re
from pathlib import Path

from apeSketch.assets import AssetStore, asset_id_for

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
OTHER_PNG = PNG + b"\x00"


def test_asset_id_is_sha256_prefix() -> None:
    asset_id = asset_id_for(PNG)
    assert re.fullmatch(r"a-[0-9a-f]{16}", asset_id)
    assert asset_id == asset_id_for(bytes(PNG))
    assert asset_id != asset_id_for(OTHER_PNG)


def test_same_bytes_return_the_same_id_and_write_once(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    first = store.put_bytes(PNG, "image/png")
    data_file = tmp_path / f"{first.asset_id}.png"
    os.utime(data_file, ns=(1_000_000_000, 1_000_000_000))
    second = store.put_bytes(PNG, "image/png")
    assert second.asset_id == first.asset_id
    assert data_file.stat().st_mtime_ns == 1_000_000_000  # the second put wrote nothing
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(
        [f"{first.asset_id}.png", f"{first.asset_id}.mime"]
    )


def test_a_new_store_on_the_same_folder_dedups_from_disk(tmp_path: Path) -> None:
    first = AssetStore(tmp_path).put_bytes(PNG, "image/png")
    again = AssetStore(tmp_path).put_bytes(PNG, "image/png")
    assert again.asset_id == first.asset_id
    assert len(list(tmp_path.glob("*.png"))) == 1


def test_different_bytes_get_different_ids(tmp_path: Path) -> None:
    store = AssetStore(tmp_path)
    assert store.put_bytes(PNG, "image/png").asset_id != store.put_bytes(
        OTHER_PNG, "image/png"
    ).asset_id


def test_memory_only_store_dedups(tmp_path: Path) -> None:
    store = AssetStore()
    assert store.put_bytes(PNG, "image/png").asset_id == store.put_bytes(PNG, "image/png").asset_id


def test_legacy_random_ids_still_resolve(tmp_path: Path) -> None:
    # Written by the pre-0.6 store: a random token id, data file plus .mime.
    (tmp_path / "a-Qx9_kL2-mP.png").write_bytes(PNG)
    (tmp_path / "a-Qx9_kL2-mP.mime").write_text("image/png", encoding="utf-8")
    store = AssetStore(tmp_path)
    got = store.get("a-Qx9_kL2-mP")
    assert got is not None
    assert got.data == PNG
    assert got.mime == "image/png"
    assert store.data_uri("a-Qx9_kL2-mP") is not None
    # Putting those bytes now yields the content id and leaves the legacy file be.
    fresh = store.put_bytes(PNG, "image/png")
    assert fresh.asset_id == asset_id_for(PNG)
    assert (tmp_path / "a-Qx9_kL2-mP.png").is_file()
