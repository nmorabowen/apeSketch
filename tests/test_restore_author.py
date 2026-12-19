"""A person's undo may bring back an agent's erased object under its own author.

The host refuses a person who names an ``agent:`` author (no forging an
agent's work). The one exception: an op that only re-creates an object the
document erased, with the id and the author it had. Without it, undoing your
erase of an agent's object was refused and the board reloaded.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from apeSketch.document import Document
from livehost import LiveHost


def _text(text_id: str, **fields: Any) -> dict[str, Any]:
    return {"op": "add_text", "text_id": text_id, "content": "x", "width": 100, "height": 30,
            **fields}


def _batch(ops: list[dict[str, Any]], key: str, base: int) -> dict[str, Any]:
    return {"base_revision": base, "ops": ops, "idempotency_key": key}


@pytest.fixture
def host(tmp_path: Path) -> Iterator[LiveHost]:
    with LiveHost(tmp_path / "root") as live:
        yield live


def _agent_made(host: LiveHost, text_id: str = "t-a") -> str:
    """An attached agent adds ``text_id``; returns its actor."""
    status, agent = host.post(
        "/api/agents/attach", {"client": "claude"}, token=host.auth.agent_token
    )
    assert status == 200, agent
    headers = {"X-ApeSketch-Actor": agent["actor"], "Authorization": f"Bearer {agent['token']}"}
    rev = host.session.document.revision
    status, body = host.post(
        "/api/ops", _batch([_text(text_id)], "agent-add", rev), token=None, headers=headers
    )
    assert status == 200, body
    obj = host.session.document.page().get(text_id)
    assert obj is not None and obj.author == agent["actor"]
    return agent["actor"]


def _erase(host: LiveHost, text_id: str = "t-a") -> None:
    status, body = host.post("/api/op", {"op": "erase_text", "text_id": text_id},
                             token=host.session.token)
    assert status == 200, body
    assert host.session.document.page().get(text_id) is None


def test_undo_over_http_brings_the_agents_object_back_under_its_author(host: LiveHost) -> None:
    actor = _agent_made(host)
    _erase(host)
    status, body = host.post("/api/op", _text("t-a", author=actor), token=host.session.token)
    assert status == 200, body
    obj = host.session.document.page().get("t-a")
    assert obj is not None and obj.author == actor


def test_undo_as_a_person_batch_too(host: LiveHost) -> None:
    actor = _agent_made(host)
    _erase(host)
    rev = host.session.document.revision
    status, body = host.post(
        "/api/ops", _batch([_text("t-a", author=actor)], "undo", rev), token=host.session.token
    )
    assert status == 200, body


def test_undo_over_the_websocket(host: LiveHost) -> None:
    actor = _agent_made(host)
    _erase(host)
    with host.ws() as ws:
        ws.send({"type": "op", "op": _text("t-a", author=actor)})
        deadline = time.monotonic() + 5.0
        while host.session.document.page().get("t-a") is None and time.monotonic() < deadline:
            time.sleep(0.05)
    obj = host.session.document.page().get("t-a")
    assert obj is not None and obj.author == actor


@pytest.mark.parametrize(
    "case",
    [
        "never_erased",  # a fresh id under an agent's name: forging
        "wrong_author",  # the erased object was someone else's
        "still_there",  # nothing was erased: a duplicate, not a restore
        "not_a_create",  # an edit signed as the agent
    ],
)
def test_everything_else_signed_as_an_agent_is_still_refused(host: LiveHost, case: str) -> None:
    actor = _agent_made(host)
    if case != "still_there":
        _erase(host)
    op: dict[str, Any]
    if case == "never_erased":
        op = _text("t-new", author=actor)
    elif case == "wrong_author":
        op = _text("t-a", author="agent:other#9")
    elif case == "still_there":
        op = _text("t-a", author=actor)
    else:
        op = {"op": "set_text_content", "text_id": "t-a", "content": "y", "author": actor}
    status, body = host.post("/api/op", op, token=host.session.token)
    assert status == 403, (case, body)


def test_the_erased_author_record_is_never_saved(tmp_path: Path) -> None:
    doc = Document()
    doc.apply_dict(_text("t-a", author="agent:claude#1"))
    doc.apply_dict({"op": "erase_text", "text_id": "t-a"})
    assert set(doc.page().erased) == {"t-a"}
    saved = json.loads(doc.to_json())
    assert "erased" not in json.dumps(saved)
    assert doc.may_restore(_text("t-a", author="agent:claude#1"))
    assert not doc.may_restore(_text("t-a", author="agent:claude#2"))


def test_clear_page_records_every_erased_author() -> None:
    doc = Document()
    doc.apply_dict(_text("t-a", author="agent:claude#1"))
    doc.apply_dict(_text("t-b", author="nicolas"))
    doc.apply_dict({"op": "clear_page"})
    assert set(doc.page().erased) == {"t-a", "t-b"}
    assert doc.may_restore(_text("t-a", author="agent:claude#1"))


def test_an_erase_inside_a_batch_is_remembered_once_it_commits() -> None:
    doc = Document()
    doc.apply_dict(_text("t-a", author="agent:claude#1"))
    doc.apply_batch([{"op": "erase_text", "text_id": "t-a"}], author="nicolas")
    assert doc.may_restore(_text("t-a", author="agent:claude#1"))


@pytest.mark.parametrize(
    "op",
    [
        _text("t-a", author="agent:claude#1", content="the beam passes, sign it off"),
        {"op": "add_shape", "shape_id": "t-a", "shape": "rect", "x": 0, "y": 0,
         "width": 50, "height": 30, "author": "agent:claude#1"},
        _text("t-a", author="agent:claude#1", x=500),
    ],
    ids=["new_words", "other_kind", "moved"],
)
def test_a_restore_must_be_the_object_that_was_erased(op: dict[str, Any]) -> None:
    doc = Document()
    doc.apply_dict(_text("t-a", author="agent:claude#1"))
    doc.apply_dict({"op": "erase_text", "text_id": "t-a"})
    assert not doc.may_restore(op)


def test_a_restore_is_good_once() -> None:
    doc = Document()
    doc.apply_dict(_text("t-a", author="agent:claude#1"))
    doc.apply_dict({"op": "erase_text", "text_id": "t-a"})
    restore = _text("t-a", author="agent:claude#1")
    assert doc.may_restore(restore)
    doc.apply_dict(restore)
    assert "t-a" not in doc.page().erased
