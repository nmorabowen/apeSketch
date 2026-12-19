"""Phase 0 acceptance, first case (spec): an agent makes a page of 40 objects in one
``apply``, text measured first so nothing overlaps, renders it and checks the render.

Done as an agent would through the tools, in attach mode on a live host.
"""

from __future__ import annotations

import importlib.util
from itertools import combinations
from pathlib import Path
from typing import Any

import pytest
from agentkit import ok, png_image, stamped_host, stroke_op, text_op

from apeSketch.agent.attach import AttachBackend

pytestmark = pytest.mark.skipif(
    importlib.util.find_spec("resvg_py") is None or importlib.util.find_spec("PIL") is None,
    reason="the [render] extra and Pillow are not installed",
)

NOTES = [
    "Column C1: Pu = 2450 kN",
    "Beam B3 spans 7.20 m between axes 2 and 3; check deflection with Ie",
    "φMn ≥ Mu at midspan",
    "Slab 200 mm, two-way",
    "Shear wall W2 boundary elements needed: c > lw / (600 (δu/hw))",
    "Footing F4 on 250 kPa allowable",
    "Ask: confirm the storey height at level 3",
    "Drift limit 0.020 hsx",
    "Use 4 #8 top over support",
    "P-M diagram of C1 below",
    "Rebar lap class B",
    "Connector plates PL 12",
    "Load combination 1.2D + 1.6L governs the beam",
    "Torsion threshold not reached",
    "Punching shear at C1 slab: vc from Table 22.6.5.2",
    "Note: cover 40 mm",
    "Diaphragm chords at grid A and E",
    "Anchor bolts 4 x 25 mm",
    "Check the stair opening",
    "Open question for Nico: is the transfer girder still in?",
]
WIDTH = 260.0
GAP = 24.0
COLUMNS = 4


def _overlap(a: dict[str, float], b: dict[str, float]) -> bool:
    return (
        a["x"] < b["x"] + b["width"]
        and b["x"] < a["x"] + a["width"]
        and a["y"] < b["y"] + b["height"]
        and b["y"] < a["y"] + a["height"]
    )


def test_one_apply_of_40_objects_without_overlap_then_render(tmp_path: Path) -> None:
    with stamped_host(tmp_path / "root") as host:
        agent = AttachBackend(tmp_path / "root", client="acceptance")
        base = ok(agent, "page_get")["revision"]

        # Plan: measure every note at the card width, then lay the cards out row by row.
        heights = [
            ok(agent, "measure", content=note, width=WIDTH, font_size=20)["content_height"]
            for note in NOTES
        ]
        ops: list[dict[str, Any]] = []
        y = 40.0
        for row in range(0, len(NOTES), COLUMNS):
            row_height = max(heights[row : row + COLUMNS])
            for col, index in enumerate(range(row, min(row + COLUMNS, len(NOTES)))):
                x = 40.0 + col * (WIDTH + GAP)
                ops.append(text_op(NOTES[index], x, y, WIDTH, heights[index]))
                # An underline beneath the card, clear of its text box.
                line_y = y + row_height + 8
                ops.append(stroke_op([(x + 4, line_y), (x + WIDTH - 4, line_y)]))
            y += row_height + 8 + GAP
        assert len(ops) == 40

        done = ok(agent, "apply", ops=ops, base_revision=base, note="40 cards")
        assert done["applied"] == 40 and len(done["ids"]) == 40
        assert host.session.document.revision == base + 1  # one revision

        page = ok(agent, "page_get")
        objects = page["objects"]
        assert len(objects) == 40
        assert all(o["author"] == agent.actor for o in objects)
        texts = [o for o in objects if o["kind"] == "text"]
        assert len(texts) == 20 and not any(t["overflow"] for t in texts)
        for first, second in combinations(objects, 2):
            assert not _overlap(first["bbox"], second["bbox"]), (first["id"], second["id"])

        # Render the content and check the picture.
        shot = ok(agent, "render", fit="content")
        image = png_image(shot)
        assert image.size == (shot["width"], shot["height"])
        view, m = shot["view"], shot["pixel_to_page"]
        for obj in objects:
            box = obj["bbox"]
            assert view["x"] <= box["x"] and box["x"] + box["width"] <= view["x"] + view["width"]
            assert view["y"] <= box["y"] and box["y"] + box["height"] <= view["y"] + view["height"]
        # Every text card has dark glyph pixels inside its box in the PNG.
        for text in texts:
            box = text["bbox"]
            left = int((box["x"] - m["x0"]) / m["page_per_px_x"])
            top = int((box["y"] - m["y0"]) / m["page_per_px_y"])
            right = int((box["x"] + box["width"] - m["x0"]) / m["page_per_px_x"])
            bottom = int((box["y"] + box["height"] - m["y0"]) / m["page_per_px_y"])
            crop = image.crop((left, top, right, bottom)).convert("L")
            darkest, _ = crop.getextrema()
            assert darkest < 100, text["content"]


def test_an_agent_reads_and_adds_to_a_real_board_copy(real_board: Path, tmp_path: Path) -> None:
    """The private real board (APESKETCH_REAL_BOARD): read, find free space, add, render."""
    from apeSketch.agent.local import LocalBackend

    board = tmp_path / "board.apesketch.json"
    board.write_bytes(real_board.read_bytes())
    agent = LocalBackend(file=board, client="acceptance")
    page = ok(agent, "page_get")
    before = page["objects"]
    assert before and all(o["bbox"]["width"] >= 0 for o in before)
    bottom = max(o["bbox"]["y"] + o["bbox"]["height"] for o in before)
    left = min(o["bbox"]["x"] for o in before)
    height = ok(agent, "measure", content=NOTES[1], width=WIDTH, font_size=20)["content_height"]
    done = ok(
        agent,
        "apply",
        ops=[text_op(NOTES[1], left, bottom + GAP, WIDTH, height)],
        base_revision=page["revision"],
        note="below everything",
    )
    after = ok(agent, "page_get")["objects"]
    assert len(after) == len(before) + 1
    added = next(o for o in after if o["id"] == done["ids"]["0"])
    assert not added["overflow"]
    assert not any(_overlap(added["bbox"], o["bbox"]) for o in before)
    shot = ok(agent, "render", fit="content")
    assert png_image(shot).size == (shot["width"], shot["height"])
