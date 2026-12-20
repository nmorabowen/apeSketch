"""Two agents on one host (spec 0.7, ADR 0016 §9).

Distinct actors; ``changes_since`` names each; a claim by A shows in B's
``page_get`` and expires; a forged actor is refused; and both agents filling
their half of a page while the person draws lose no write, every conflict
being ``STALE`` and retried. Undoing one agent's batch leaves the other's
objects and the person's ink (spec item 2.0, ``revert``).
"""

from __future__ import annotations

import random
import threading
import time
from pathlib import Path

from agentkit import ok, refused, stamped_host, stroke_op, text_op

from apeSketch.agent import bodies
from apeSketch.agent.attach import AttachBackend

RETRIES = 3


def test_two_agents_get_distinct_actors(tmp_path: Path) -> None:
    with stamped_host(tmp_path / "root"):
        a = AttachBackend(tmp_path / "root", client="claude")
        b = AttachBackend(tmp_path / "root", client="claude")
        assert a.actor == "agent:claude#1" and b.actor == "agent:claude#2"
        assert a.tag != b.tag
        ida = ok(a, "apply", ops=[text_op("A", 0, 0, 90, 40)], base_revision=0)["ids"]["0"]
        idb = ok(b, "apply", ops=[text_op("B", 0, 60, 90, 40)], base_revision=0)["ids"]["0"]
        assert ida.startswith("agent-claude-1-") and idb.startswith("agent-claude-2-")


def test_changes_since_names_each_actor(tmp_path: Path) -> None:
    with stamped_host(tmp_path / "root") as host:
        a = AttachBackend(tmp_path / "root", client="a")
        b = AttachBackend(tmp_path / "root", client="b")
        ok(a, "apply", ops=[text_op("A", 0, 0, 90, 40)], base_revision=0, note="from A")
        pen = {**stroke_op([(0, 200), (50, 250)]), "stroke_id": "s-h", "author": "nico"}
        host.post("/api/op", pen)
        ok(b, "apply", ops=[text_op("B", 0, 60, 90, 40)], base_revision=0, note="from B")
        changes = ok(b, "changes_since", rev=0)
        assert changes["authors"] == ["agent:a#1", "nico", "agent:b#1"]
        assert [r["note"] for r in changes["revisions"]] == ["from A", "", "from B"]


def test_a_claim_by_a_shows_in_bs_page_get_and_expires(tmp_path: Path) -> None:
    with stamped_host(tmp_path / "root"):
        a = AttachBackend(tmp_path / "root", client="a")
        b = AttachBackend(tmp_path / "root", client="b")
        region = {"x": 0, "y": 0, "width": 640, "height": 800}
        claim = ok(a, "claim", region=region, ttl=0.5, note="left half")
        (seen,) = ok(b, "page_get")["claims"]
        assert seen["claim_id"] == claim["claim_id"]
        assert seen["actor"] == "agent:a#1" and seen["note"] == "left half"
        assert seen["region"] == region
        # Display only: B may still write inside it.
        ok(b, "apply", ops=[text_op("B inside", 10, 10, 90, 40)], base_revision=0)
        assert ok(b, "page_get")["claims"]  # B's batch does not end A's claim
        time.sleep(0.8)
        assert ok(b, "page_get")["claims"] == []


def test_a_forged_actor_is_refused(tmp_path: Path) -> None:
    with stamped_host(tmp_path / "root") as host:
        a = AttachBackend(tmp_path / "root", client="a")
        b = AttachBackend(tmp_path / "root", client="b")
        body = {"base_revision": 0, "ops": [text_op("x", 0, 0, 90, 40)], "idempotency_key": "f"}
        # B's token under A's actor header.
        status, answer = host.post(
            "/api/ops",
            body,
            token=None,
            headers={"X-ApeSketch-Actor": a.actor, "Authorization": f"Bearer {b._token}"},  # pyright: ignore[reportPrivateUsage]
        )
        assert status == 403 and answer["error"] == "forbidden"
        # An actor the host never assigned.
        status, _ = host.post(
            "/api/ops",
            body,
            token=None,
            headers={"X-ApeSketch-Actor": "agent:ghost#9", "Authorization": f"Bearer {b._token}"},  # pyright: ignore[reportPrivateUsage]
        )
        assert status == 403
        # An agent author claimed with the room token.
        status, _ = host.post("/api/ops", {**body, "author": "agent:a#1"}, token=host.session.token)
        assert status == 403
        # Through the backend: a wrong token is REFUSED, not DETACHED.
        b._token = "forged"  # pyright: ignore[reportPrivateUsage]
        refused(b, "apply", "REFUSED", ops=[text_op("x", 0, 0, 90, 40)], base_revision=0)
        assert host.session.document.revision == 0


def _fill_half(agent: AttachBackend, x0: float, shared: str, log: list[str]) -> None:
    """Ten batches in one half of the page, each also editing the shared note: STALE often."""
    for n in range(10):
        for attempt in range(RETRIES + 1):
            page = ok(agent, "page_get", ids=[shared])
            ops = [
                text_op(f"{agent.actor} {n}", x0, 40 + 60 * n, 200, 40),
                {"op": "set_text_content", "text_id": shared, "content": f"{agent.actor} {n}"},
            ]
            envelope = bodies.call(
                agent,
                "apply",
                {
                    "ops": ops,
                    "base_revision": page["revision"],
                    "allow_foreign": [shared],
                    "note": f"row {n}",
                },
            )
            if envelope["ok"]:
                break
            assert envelope["error"]["code"] == "STALE", envelope
            assert shared in envelope["error"]["changed"]
            log.append(f"stale {agent.actor} {n}")
            # Back off as SKILL.md says, longer each attempt and different per agent
            # (by its actor number), so two agents that collided do not collide again
            # in lockstep on every retry.
            stagger = 1.0 + 0.7 * (int(agent.actor.rsplit("#", 1)[1]) % 2)
            time.sleep(0.02 * (2**attempt) * stagger + random.uniform(0.0, 0.01))
        else:
            raise AssertionError(f"{agent.actor} row {n}: still STALE after {RETRIES} retries")


def test_two_agents_fill_two_halves_while_the_person_draws(tmp_path: Path) -> None:
    with stamped_host(tmp_path / "root") as host:
        host.post(
            "/api/op",
            {**text_op("shared", 600, 0, 120, 40), "text_id": "t-shared", "author": "nico"},
        )
        a = AttachBackend(tmp_path / "root", client="a")
        b = AttachBackend(tmp_path / "root", client="b")
        stale: list[str] = []
        errors: list[BaseException] = []

        def run(agent: AttachBackend, x0: float) -> None:
            try:
                _fill_half(agent, x0, "t-shared", stale)
            except BaseException as exc:  # reported below
                errors.append(exc)

        def person() -> None:
            for n in range(20):
                points = [(700 + n, 400), (720 + n, 450)]
                host.post("/api/op", {**stroke_op(points), "stroke_id": f"s{n}", "author": "nico"})

        threads = [
            threading.Thread(target=run, args=(a, 20)),
            threading.Thread(target=run, args=(b, 980)),
            threading.Thread(target=person),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)
        assert not errors, errors
        print(f"{len(stale)} STALE answers, each retried")
        page = ok(a, "page_get")
        by_author: dict[str, int] = {}
        for obj in page["objects"]:
            by_author[obj["author"]] = by_author.get(obj["author"], 0) + 1
        assert by_author == {"nico": 21, "agent:a#1": 10, "agent:b#1": 10}
        history = ok(a, "changes_since", rev=0)
        assert {"nico", "agent:a#1", "agent:b#1"} == set(history["authors"])
        # 1 shared note + 20 strokes + 20 batches; nothing lost, nothing doubled.
        assert history["revision"] == 41 == len(history["revisions"])


def test_undoing_a_leaves_bs_objects(tmp_path: Path) -> None:
    with stamped_host(tmp_path / "root") as host:
        a = AttachBackend(tmp_path / "root", client="a")
        b = AttachBackend(tmp_path / "root", client="b")
        made = ok(a, "apply", ops=[text_op("A", 0, 0, 90, 40)], base_revision=0)
        ok(b, "apply", ops=[text_op("B", 0, 60, 90, 40)], base_revision=0)
        pen = {**stroke_op([(0, 200), (50, 250)]), "stroke_id": "s-h", "author": "nico"}
        host.post("/api/op", pen)
        undone = ok(a, "revert", rev=made["rev"])
        assert undone["reverted"] == made["rev"] and undone["revision"] == 4
        # A's text is gone; B's text and the person's ink are as they were.
        authors = [o["author"] for o in ok(b, "page_get")["objects"]]
        assert authors == ["agent:b#1", "nico"]
        # The rollback is a revision of A's, and A cannot undo B's without saying so.
        last = ok(b, "changes_since", rev=3)["revisions"][-1]
        assert last["author"] == "agent:a#1" and last["reverts"] == made["rev"]
        error = refused(a, "revert", "REFUSED", rev=2)
        assert error["foreign"] == [ok(b, "page_get")["objects"][0]["id"]]
