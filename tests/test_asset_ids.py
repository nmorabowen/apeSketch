"""An asset id never names a file outside the asset folder."""

from __future__ import annotations

import http.client
import threading
import time
from pathlib import Path

import pytest

from apeSketch.assets import AssetStore, is_asset_id
from apeSketch.errors import DocumentError
from apeSketch.host.instance import resolve_instance
from apeSketch.host.server import bind_http
from apeSketch.host.session_store import SessionStore
from apeSketch.ops import op_from_dict
from apeSketch.session import SketchSession
from apeSketch.types import ImageObject

BAD = ["../host", "..\\host", "..\\..\\secret", "a/../b", "a.b", "*", "a?", "[a]", "", "a\\b"]


@pytest.mark.parametrize("bad", BAD)
def test_malformed_asset_ids_are_refused(tmp_path: Path, bad: str) -> None:
    (tmp_path / "host.json").write_text('{"secret": 1}', encoding="utf-8")
    store = AssetStore(tmp_path / "pictures")
    assert not is_asset_id(bad)
    assert store.get(bad) is None
    assert store.data_uri(bad) is None
    with pytest.raises(DocumentError):
        op_from_dict({"op": "add_image", "image_id": "i", "asset_id": bad,
                      "x": 0, "y": 0, "width": 1, "height": 1})
    with pytest.raises(ValueError):
        ImageObject.from_dict({"image_id": "i", "asset_id": bad,
                               "x": 0, "y": 0, "width": 1, "height": 1})


@pytest.mark.parametrize("good", ["a-0001", "a-1-NbnN6DKky0qw", "a2"])
def test_written_asset_id_forms_stay_valid(good: str) -> None:
    assert is_asset_id(good)


def test_asset_route_does_not_serve_files_beside_the_folder(tmp_path: Path) -> None:
    (tmp_path / "host.json").write_text('{"secret": "do-not-serve"}', encoding="utf-8")
    paths = resolve_instance(root=tmp_path)
    session = SketchSession(assets=AssetStore(paths.assets))
    server = bind_http("127.0.0.1", 0, session, advertise_host="127.0.0.1", ws_port=0,
                       store=SessionStore(paths.sessions), instance=paths, http_only=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    time.sleep(0.05)
    try:
        port = server.server_address[1]
        for raw in ("/api/asset/..\\host", "/api/asset/..%5Chost", "/api/asset/.%2E/host"):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.putrequest("GET", raw, skip_accept_encoding=True)
            conn.endheaders()
            response = conn.getresponse()
            body = response.read()
            conn.close()
            assert response.status == 404, raw
            assert b"do-not-serve" not in body
    finally:
        server.shutdown()
        server.server_close()
