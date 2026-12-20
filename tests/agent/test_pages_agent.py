"""Pages for agents (spec item 17): list them, read and write one by id, deep links."""

from __future__ import annotations

from pathlib import Path

import pytest
from agentkit import ok, refused, stamped_host, text_op

from apeSketch.agent import bodies
from apeSketch.agent.attach import AttachBackend
from apeSketch.agent.bodies import Backend
from apeSketch.agent.local import LocalBackend
from apeSketch.document import Document


def _paged() -> Document:
    doc = Document()
    doc.apply_batch(
        [
            {"op": "add_page", "page_id": "p-loads", "name": "Loads"},
            {**text_op("dead", 0, 0, 100, 40), "page_id": "p-loads", "text_id": "q1"},
            {"op": "add_page", "page_id": "p-notes", "name": "Notes", "position": 0},
        ],
        author="nico",
    )
    return doc


def _check(agent: Backend) -> None:
    listed = ok(agent, "pages")
    assert [(p["page_id"], p["name"], p["objects"], p["index"]) for p in listed["pages"]] == [
        ("p-notes", "Notes", 0, 0),
        ("p0", "", 0, 1),
        ("p-loads", "Loads", 1, 2),
    ]
    assert listed["pages"][2]["link"] == "/#page=p-loads"
    assert listed["default_page"] == "p0"
    read = ok(agent, "page_get", page="p-loads")
    assert read["page"]["name"] == "Loads" and [o["id"] for o in read["objects"]] == ["q1"]
    assert [p["page_id"] for p in read["pages"]] == ["p-notes", "p0", "p-loads"]
    refused(agent, "page_get", "INVALID_ARGUMENT", page="p-gone")
    refused(agent, "find", "INVALID_ARGUMENT", page="p-gone", text="x")
    error = refused(
        agent,
        "apply",
        "INVALID_ARGUMENT",
        ops=[{**text_op("x", 0, 0, 90, 40), "page_id": "p-gone"}],
        base_revision=read["revision"],
    )
    assert "unknown page 'p-gone'" in error["message"]
    done = ok(
        agent,
        "apply",
        ops=[
            {"op": "add_page", "page_id": "p-mine", "name": "Agent"},
            {**text_op("on my page", 0, 0, 100, 40), "page_id": "p-mine"},
        ],
        base_revision=read["revision"],
    )
    assert [p["page_id"] for p in ok(agent, "pages")["pages"]][-1] == "p-mine"
    ok(agent, "revert", rev=done["rev"])
    assert "p-mine" not in [p["page_id"] for p in ok(agent, "pages")["pages"]]


def test_a_local_agent_lists_reads_and_writes_pages(tmp_path: Path) -> None:
    path = tmp_path / "board.ape"
    _paged().save(path)
    _check(LocalBackend(file=path, client="test"))


def test_an_attached_agent_lists_reads_and_writes_pages(tmp_path: Path) -> None:
    with stamped_host(tmp_path / "root", document=_paged()):
        _check(AttachBackend(tmp_path / "root", client="bot"))


@pytest.mark.parametrize(
    ("args", "link"),
    [
        ({"page_id": "p2"}, "/#page=p2"),
        ({"page_id": "p2", "object_id": "t-q1"}, "/#page=p2&obj=t-q1"),
        ({"page_id": "p 2", "region": (10, 20.5, 300, 200)}, "/#page=p+2&region=10,20.5,300,200"),
    ],
)
def test_deep_links(args: dict[str, object], link: str) -> None:
    assert bodies.deep_link(**args) == link  # type: ignore[arg-type]
