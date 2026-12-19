"""Regressions for the Phase 0 review findings (asset path, author forge, save race, SVG escape)."""

from __future__ import annotations

import http.client
import json
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from apeSketch.assets import AssetStore, is_asset_id
from apeSketch.errors import DocumentError
from apeSketch.export import page_to_svg
from apeSketch.ops import op_from_dict
from apeSketch.substrate import write_text_atomic
from apeSketch.types import ImageObject, Page, Stroke
from livehost import LiveHost


@pytest.fixture
def host(tmp_path: Path) -> Iterator[LiveHost]:
    with LiveHost(tmp_path / "root") as live:
        yield live


# ---------------------------------------------------------------- 1. asset ids name no path


@pytest.mark.parametrize(
    "bad", ["../host", "..\\host", "a/../b", "a.b", "*", "a?", "[a]", "", "a\\b"]
)
def test_malformed_asset_ids_are_refused_everywhere(tmp_path: Path, bad: str) -> None:
    (tmp_path / "host.json").write_text('{"agent_token": "secret"}', encoding="utf-8")
    store = AssetStore(tmp_path / "assets")
    assert not is_asset_id(bad)
    assert store.get(bad) is None
    assert store.files_for(bad) == []
    assert store.data_uri(bad) is None
    with pytest.raises(DocumentError):
        op_from_dict({"op": "add_image", "image_id": "i", "asset_id": bad,
                      "x": 0, "y": 0, "width": 1, "height": 1})
    with pytest.raises(ValueError):
        ImageObject.from_dict({"image_id": "i", "asset_id": bad,
                               "x": 0, "y": 0, "width": 1, "height": 1})


@pytest.mark.parametrize("good", ["a-0001", "a-1-NbnN6DKky0qw", "a-0123456789abcdef", "a2"])
def test_every_written_asset_id_form_stays_valid(good: str) -> None:
    assert is_asset_id(good)


def test_asset_route_does_not_serve_host_json(host: LiveHost) -> None:
    for raw in ("/api/asset/..%5Chost", "/api/asset/..\\host", "/api/asset/.%2E/host"):
        conn = http.client.HTTPConnection("127.0.0.1", host.http_port, timeout=5)
        conn.putrequest("GET", raw, skip_accept_encoding=True)
        conn.endheaders()
        response = conn.getresponse()
        body = response.read()
        conn.close()
        assert response.status == 404, raw
        assert b"agent_token" not in body


def test_an_image_op_cannot_name_host_json(host: LiveHost) -> None:
    op = {"op": "add_image", "image_id": "", "asset_id": "../host",
          "x": 0, "y": 0, "width": 10, "height": 10}
    status, body = host.post(
        "/api/ops", {"base_revision": 0, "idempotency_key": "k", "ops": [op]}
    )
    assert status == 400, body
    status, _ = host.get("/api/snapshot")
    assert status == 200


# ---------------------------------------------------------------- 2. no forged agent author


@pytest.mark.parametrize("author", [" agent:bot#1", "\tagent:bot#1", "agent:bot#1 "])
def test_padded_agent_author_is_refused(host: LiveHost, author: str) -> None:
    body = {"base_revision": 0, "idempotency_key": "k", "author": author,
            "ops": [{"op": "add_text", "text_id": "", "content": "x",
                     "width": 100, "height": 30}]}
    status, reply = host.request("POST", "/api/ops", body, token=host.session.token)
    assert status == 403, reply
    texts = host.session.document.page().texts
    assert all(not t.author.startswith("agent:") for t in texts.values())


# ---------------------------------------------------------------- 3. concurrent atomic writes


def test_concurrent_atomic_writes_never_tear(tmp_path: Path) -> None:
    target = tmp_path / "doc.ape"
    errors: list[BaseException] = []

    def writer(tag: str) -> None:
        payload = json.dumps({"tag": tag, "fill": tag * 20000})
        for _ in range(40):
            try:
                write_text_atomic(target, payload)
            except BaseException as exc:  # pragma: no cover - the failure being tested
                errors.append(exc)

    threads = [threading.Thread(target=writer, args=(c,)) for c in "ab"]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert json.loads(target.read_text(encoding="utf-8"))["tag"] in ("a", "b")
    assert [p.name for p in tmp_path.iterdir()] == ["doc.ape"]


# ---------------------------------------------------------------- 4. SVG attributes escaped


def test_svg_escapes_ids_and_rejects_non_hex_colours() -> None:
    page = Page(page_id="p0")
    stroke = Stroke.from_dict({
        "stroke_id": 's1"/><script>alert(1)</script>',
        "points": [[0, 0, 0, 0.5], [10, 10, 1, 0.5]],
        "style": {"color": 'red" onmouseover="alert(2)', "width": 2},
    })
    page.add(stroke)
    svg = page_to_svg(page)
    assert "<script>" not in svg
    assert "onmouseover" not in svg
