"""A move never puts a coordinate past ``COORD_MAX`` (Phase 2 review 2).

A load clamps such a coordinate, so a saved file would come back different from the
board. The move is refused instead, before anything moves.
"""

from __future__ import annotations

import json

import pytest

from apeSketch.document import Document
from apeSketch.errors import DocumentError
from apeSketch.limits import COORD_MAX


def _board() -> Document:
    doc = Document()
    doc.apply_dict({"op": "add_shape", "shape_id": "sh", "shape": "rect",
                    "x": COORD_MAX - 10, "y": 0, "width": 5, "height": 5})
    doc.apply_dict({"op": "add_stroke", "stroke_id": "s",
                    "points": [[0, 0, 0], [10, COORD_MAX - 1, 1]]})
    return doc


@pytest.mark.parametrize(("ids", "dx", "dy"), [(["sh"], 20, 0), (["s"], 0, 5), (["sh", "s"], 0, 5)])
def test_a_move_past_the_limit_is_refused_and_moves_nothing(
    ids: list[str], dx: float, dy: float
) -> None:
    doc = _board()
    before = json.dumps(doc.to_dict(), sort_keys=True)
    with pytest.raises(DocumentError, match="coordinate limit"):
        doc.apply_dict({"op": "move", "ids": ids, "dx": dx, "dy": dy})
    assert json.dumps(doc.to_dict(), sort_keys=True) == before


def test_a_move_inside_the_limit_saves_and_loads_the_same() -> None:
    doc = _board()
    doc.apply_dict({"op": "move", "ids": ["sh", "s"], "dx": 5, "dy": -5})
    saved = doc.to_dict()
    assert Document.from_dict(json.loads(json.dumps(saved))).to_dict() == saved
