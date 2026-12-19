"""A board with one object of every kind that needs no extra, and ops that change it.

Shared by ``test_revision_records.py`` and ``test_revert.py``: each entry of
``SCENARIOS`` is a batch that applies to :func:`board`, between them covering
every op that is not live ink (and not math, which needs the ``[math]`` extra).
"""

from __future__ import annotations

from typing import Any

from apeSketch.document import Document
from apeSketch.types import Page

HUMAN = "nico"
A = "agent:a#1"
B = "agent:b#1"

PTS = [[0.0, 0.0, 0.0, 0.5], [40.0, 30.0, 16.0, 0.5], [80.0, 10.0, 32.0, 0.5]]


def stroke(stroke_id: str, dx: float = 0.0, **more: Any) -> dict[str, Any]:
    points = [[x + dx, y, t, p] for x, y, t, p in PTS]
    return {"op": "add_stroke", "stroke_id": stroke_id, "points": points, **more}


def text(text_id: str, content: str = "note", y: float = 0.0, **more: Any) -> dict[str, Any]:
    return {
        "op": "add_text",
        "text_id": text_id,
        "content": content,
        "x": 0,
        "y": y,
        "width": 200,
        "height": 40,
        **more,
    }


def shape(shape_id: str, x: float = 300.0, **more: Any) -> dict[str, Any]:
    return {
        "op": "add_shape",
        "shape_id": shape_id,
        "shape": "rect",
        "x": x,
        "y": 100,
        "width": 120,
        "height": 60,
        "content": shape_id,
        **more,
    }


def table(table_id: str = "tb") -> dict[str, Any]:
    return {
        "op": "add_table",
        "table_id": table_id,
        "x": 500,
        "y": 300,
        "columns": [{"id": "c1"}, {"id": "c2"}, {"id": "c3"}],
        "rows": [
            {"id": "r1", "cells": {"c1": "Load", "c2": "kN", "c3": "note"}},
            {"id": "r2", "cells": {"c1": "Dead", "c2": "12"}},
            {"id": "r3", "cells": {"c1": "Live", "c2": "8"}},
        ],
        "header_rows": 1,
    }


def question(question_id: str = "q1", y: float = 600.0, **more: Any) -> dict[str, Any]:
    """A question card at (40, y): its band 40 tall, its zone the 200 below."""
    return {
        "op": "add_question",
        "question_id": question_id,
        "content": "Which load case governs?",
        "x": 40,
        "y": y,
        "width": 400,
        "height": 240,
        "prompt_height": 40,
        **more,
    }


def board() -> Document:
    """Revision 1: strokes, texts, shapes, an image, a frame holding two, a group, a
    connector bound to two shapes, a table, a question, a scale bound to the image and a
    dimension from the image to a shape, all the person's. And two
    more pages (spec item 17): ``pg2`` ("Two") with a frame holding a text and a shape,
    a connector between them, a group, a question and a view suggestion, and ``pg3``,
    empty."""
    doc = Document()
    doc.apply_batch(
        [
            stroke("s1"),
            stroke("s2", 100),
            stroke("s3", 200),
            text("t1", "first"),
            text("t2", "second", 60),
            shape("sh1"),
            shape("sh2", 600),
            {
                "op": "add_image",
                "image_id": "i1",
                "asset_id": "a-0123456789abcdef",
                "x": 40,
                "y": 400,
                "width": 64,
                "height": 48,
            },
            {
                "op": "add_frame",
                "frame_id": "f1",
                "x": 280,
                "y": 80,
                "width": 480,
                "height": 120,
                "title": "Loads",
                "children": ["sh1", "t2"],
            },
            {
                "op": "add_connector",
                "connector_id": "k1",
                "start": {"object_id": "sh1", "side": "right", "anchor": 0.5},
                "end": {"object_id": "sh2", "side": "left", "anchor": 0.5},
            },
            table(),
            {
                "op": "add_view_suggestion",
                "suggestion_id": "vs1",
                "x": 10,
                "y": 500,
                "width": 300,
                "height": 200,
                "label": "look here",
                "created": 1.0,
            },
            {"op": "group", "group_id": "g1", "ids": ["s2", "s3"]},
            question(),
            {"op": "add_scale", "scale_id": "sc1", "image_id": "i1", "px_per_m": 10},
            {
                "op": "add_dimension",
                "dimension_id": "d1",
                "start": {"object_id": "i1", "u": 0, "v": 0},
                "end": {"object_id": "sh2", "u": 0.5, "v": 1},
                "offset": 12,
            },
            {"op": "add_page", "page_id": "pg2", "name": "Two"},
            text("w1", "on page two", page_id="pg2"),
            shape("w2", page_id="pg2"),
            {
                "op": "add_frame",
                "frame_id": "w3",
                "x": 0,
                "y": 0,
                "width": 600,
                "height": 300,
                "children": ["w1", "w2"],
                "page_id": "pg2",
            },
            {
                "op": "add_connector",
                "connector_id": "w4",
                "start": {"object_id": "w1", "side": "right", "anchor": 0.5},
                "end": {"object_id": "w2", "side": "left", "anchor": 0.5},
                "page_id": "pg2",
            },
            {"op": "group", "group_id": "wg", "ids": ["w1", "w2"], "page_id": "pg2"},
            question("wq", y=400, page_id="pg2"),
            {
                "op": "add_view_suggestion",
                "suggestion_id": "wv",
                "x": 700,
                "y": 0,
                "width": 300,
                "height": 200,
                "label": "on page two",
                "created": 1.0,
                "page_id": "pg2",
            },
            {"op": "add_page", "page_id": "pg3"},
        ],
        author=HUMAN,
        note="the board",
    )
    return doc


SCENARIOS: dict[str, list[dict[str, Any]]] = {
    "add_stroke": [stroke("n-s", 300)],
    "add_stroke_above": [stroke("n-s", 300, above="s1")],
    "erase_stroke": [{"op": "erase_stroke", "stroke_id": "s1"}],
    "replace_stroke_points": [
        {"op": "replace_stroke_points", "stroke_id": "s1", "points": PTS[:2]}
    ],
    "replace_stroke_points_empty": [
        {"op": "replace_stroke_points", "stroke_id": "s1", "points": []}
    ],
    "move_strokes": [{"op": "move_strokes", "stroke_ids": ["s1", "s2"], "dx": 5, "dy": 7}],
    "set_stroke_style": [{"op": "set_stroke_style", "stroke_ids": ["s1"], "color": "#225588"}],
    "add_text": [text("n-t", "new", 200)],
    "set_text_content": [{"op": "set_text_content", "text_id": "t1", "content": "changed"}],
    "set_text_style": [{"op": "set_text_style", "text_id": "t1", "bold": True}],
    "transform_text": [
        {"op": "transform_text", "text_id": "t1", "x": 9, "y": 9, "width": 99, "height": 44}
    ],
    "erase_text": [{"op": "erase_text", "text_id": "t1"}],
    "erase_text_in_a_frame": [{"op": "erase_text", "text_id": "t2"}],
    "set_text_lock": [{"op": "set_text_lock", "text_id": "t1", "locked": True}],
    "add_image": [
        {
            "op": "add_image",
            "image_id": "n-i",
            "asset_id": "a-fedcba9876543210",
            "x": 1,
            "y": 2,
            "width": 30,
            "height": 20,
        }
    ],
    "transform_image": [
        {"op": "transform_image", "image_id": "i1", "x": 5, "y": 6, "width": 70, "height": 50}
    ],
    "set_image_lock": [{"op": "set_image_lock", "image_id": "i1", "locked": True}],
    "replace_image_source": [
        {"op": "replace_image_source", "image_id": "i1", "asset_id": "a-fedcba9876543210"}
    ],
    "erase_image": [{"op": "erase_image", "image_id": "i1"}],
    "add_shape": [shape("n-sh", 900)],
    "set_shape_style": [{"op": "set_shape_style", "shape_id": "sh1", "fill": "#d6ecff"}],
    "set_shape_text": [{"op": "set_shape_text", "shape_id": "sh1", "content": "Shear"}],
    "transform_shape": [
        {"op": "transform_shape", "shape_id": "sh1", "x": 310, "y": 110, "width": 99, "height": 50}
    ],
    "erase_shape_bound_and_held": [{"op": "erase_shape", "shape_id": "sh1"}],
    "add_frame": [
        {
            "op": "add_frame",
            "frame_id": "n-f",
            "x": 0,
            "y": 0,
            "width": 300,
            "height": 300,
            "children": ["t1", "sh1"],
        }
    ],
    "set_frame": [{"op": "set_frame", "frame_id": "f1", "title": "L", "collapsed": True}],
    "set_frame_children": [
        {"op": "set_frame", "frame_id": "f1", "add": ["t1"], "remove": ["t2"]}
    ],
    "a_frame_takes_a_child_from_another": [
        {"op": "add_frame", "frame_id": "n-f", "x": 0, "y": 0, "width": 300, "height": 300},
        {"op": "set_frame", "frame_id": "n-f", "add": ["sh1"]},
    ],
    "erase_frame": [{"op": "erase_frame", "frame_id": "f1"}],
    "erase_frame_and_children": [{"op": "erase_frame", "frame_id": "f1", "children": True}],
    "add_connector": [
        {
            "op": "add_connector",
            "connector_id": "n-k",
            "start": {"x": 10, "y": 10},
            "end": {"object_id": "sh2", "side": "top", "anchor": 0.5},
        }
    ],
    "set_connector_ends": [
        {"op": "set_connector_ends", "connector_id": "k1", "end": {"x": 700, "y": 20}}
    ],
    "set_connector_style": [{"op": "set_connector_style", "connector_id": "k1", "dash": "dotted"}],
    "erase_connector": [{"op": "erase_connector", "connector_id": "k1"}],
    "move_a_frame": [{"op": "move", "ids": ["f1"], "dx": 30, "dy": -10}],
    "move_a_group": [{"op": "move", "ids": ["g1"], "dx": 3, "dy": 4}],
    "erase_many": [{"op": "erase", "ids": ["g1", "t1", "sh2"]}],
    "reorder_back": [{"op": "reorder", "ids": ["sh2"], "to": "back"}],
    "reorder_front": [{"op": "reorder", "ids": ["s1", "t1"], "to": "front"}],
    "reorder_above": [{"op": "reorder", "ids": ["s3"], "above": "sh1"}],
    "set_lock": [{"op": "set_lock", "ids": ["i1", "s1"], "locked": True}],
    "group": [{"op": "group", "group_id": "n-g", "ids": ["t1", "s1"]}],
    "regroup": [
        {"op": "ungroup", "ids": ["g1"]},
        {"op": "group", "group_id": "n-g", "ids": ["s2", "t1"]},
    ],
    "ungroup": [{"op": "ungroup", "ids": ["g1"]}],
    "add_table": [table("n-tb")],
    "set_cell": [
        {"op": "set_cell", "table_id": "tb", "row_id": "r2", "col_id": "c2", "content": "15"}
    ],
    "insert_row": [
        {
            "op": "insert_row",
            "table_id": "tb",
            "row_id": "n-r",
            "before": "r2",
            "cells": {"c1": "Snow"},
        }
    ],
    "insert_header_row": [
        {"op": "insert_row", "table_id": "tb", "row_id": "n-r", "before": "r1"}
    ],
    "delete_row": [{"op": "delete_row", "table_id": "tb", "row_id": "r2"}],
    "delete_header_row": [{"op": "delete_row", "table_id": "tb", "row_id": "r1"}],
    "insert_column": [
        {
            "op": "insert_column",
            "table_id": "tb",
            "col_id": "n-c",
            "before": "c2",
            "cells": {"r1": "Factor"},
        }
    ],
    "delete_column": [{"op": "delete_column", "table_id": "tb", "col_id": "c2"}],
    "set_column": [
        {"op": "set_column", "table_id": "tb", "col_id": "c2", "width": 110, "align": "center"}
    ],
    "set_table_style": [
        {"op": "set_table_style", "table_id": "tb", "border_color": "#2f5d50", "header_rows": 2}
    ],
    "table_parts_together": [
        {"op": "delete_row", "table_id": "tb", "row_id": "r3"},
        {"op": "insert_column", "table_id": "tb", "col_id": "n-c", "cells": {"r2": "x"}},
        {"op": "set_cell", "table_id": "tb", "row_id": "r1", "col_id": "c1", "content": "L"},
        {"op": "set_column", "table_id": "tb", "col_id": "c1", "width": 77},
    ],
    "add_view_suggestion": [
        {
            "op": "add_view_suggestion",
            "suggestion_id": "n-vs",
            "x": 20,
            "y": 30,
            "width": 400,
            "height": 300,
            "label": "check the joint",
            "created": 100.0,
        }
    ],
    "dismiss_view_suggestion": [{"op": "dismiss_view_suggestion", "suggestion_id": "vs1"}],
    "erase_view_suggestion": [{"op": "erase", "ids": ["vs1"]}],
    "add_question": [question("n-q", 900)],
    "set_question": [
        {"op": "set_question", "question_id": "q1", "content": "Which case?", "status": "answered"}
    ],
    "set_answer_of": [{"op": "set_answer_of", "ids": ["s1", "t1"], "question_id": "q1"}],
    "set_recognised_text": [{"op": "set_recognised_text", "ids": ["s2", "s3"], "text": "LC2"}],
    "answers_made_and_linked": [
        stroke("n-s", 300, answer_of="q1"),
        text("n-t", "LC2", 700, answer_of="q1"),
        {"op": "set_recognised_text", "ids": ["$0"], "text": "LC2"},
    ],
    "add_scale": [
        {
            "op": "add_scale",
            "scale_id": "n-sc",
            "ref_points": [[0, 0], [100, 0]],
            "ref_length": 5,
            "units": "mm",
        }
    ],
    "set_scale": [{"op": "set_scale", "scale_id": "sc1", "px_per_m": 30, "units": "cm"}],
    "unbind_and_move_a_scale": [
        {"op": "set_scale", "scale_id": "sc1", "image_id": None, "x": 5, "y": 5},
        {"op": "move", "ids": ["sc1"], "dx": 10, "dy": 0},
    ],
    "add_dimension": [
        {
            "op": "add_dimension",
            "dimension_id": "n-d",
            "start": {"object_id": "sh1", "u": 1, "v": 0.5},
            "end": {"x": 900, "y": 150},
            "scale_id": "sc1",
        }
    ],
    "set_dimension": [
        {
            "op": "set_dimension",
            "dimension_id": "d1",
            "end": {"x": 10, "y": 10},
            "text": "<> typ.",
            "precision": 0,
        }
    ],
    "erase_a_scale_a_dimension_names": [
        {"op": "set_dimension", "dimension_id": "d1", "scale_id": "sc1"},
        {"op": "erase", "ids": ["sc1"]},
    ],
    "erase_dimension": [{"op": "erase", "ids": ["d1"]}],
    "set_background": [{"op": "set_background", "color": "#1f2a24"}],
    "clear_page": [{"op": "clear_page"}],
    "a_mixed_batch": [
        text("n-t", "new", 200),
        {"op": "set_text_content", "text_id": "t1", "content": "changed"},
        {"op": "erase", "ids": ["s1", "sh2"]},
        {"op": "move", "ids": ["$0", "i1"], "dx": 5, "dy": 5},
        {"op": "reorder", "ids": ["t2"], "to": "front"},
        {"op": "set_background", "color": "#ffffff"},
    ],
    "add_page": [{"op": "add_page", "page_id": "n-p", "name": "New", "position": 1}],
    "add_page_with_objects": [
        {"op": "add_page", "page_id": "n-p"},
        text("n-t", "new", 200, page_id="n-p"),
        stroke("n-s", 300, page_id="n-p"),
        {"op": "set_background", "color": "#202020", "page_id": "n-p"},
    ],
    "rename_page": [{"op": "rename_page", "name": "Renamed"}],
    "rename_another_page": [{"op": "rename_page", "page_id": "pg2", "name": ""}],
    "move_page": [{"op": "move_page", "page_id": "pg3", "position": 0}],
    "delete_page": [{"op": "delete_page", "page_id": "pg3"}],
    "delete_page_and_what_it_holds": [{"op": "delete_page", "page_id": "pg2", "force": True}],
    "pages_together": [
        {"op": "rename_page", "page_id": "pg2", "name": "Loads"},
        {"op": "move_page", "page_id": "pg2", "position": 0},
        {"op": "delete_page", "page_id": "pg3"},
        {"op": "add_page", "page_id": "pg3", "name": "Again", "position": 1},
        text("n-t", "new", 200, page_id="pg3"),
    ],
    "made_and_gone_in_one_batch": [
        text("n-t", "new", 200),
        {"op": "erase_text", "text_id": "n-t"},
        {"op": "set_text_style", "text_id": "t1", "italic": True},
    ],
}
"""Batches that each apply to :func:`board`. ``$0`` names what op 0 of the batch made."""


def board_state(doc: Document, *, without: str = "") -> dict[str, Any]:
    """Every page (``page_state``, ``without`` that object) and the page order."""
    pages: dict[str, Any] = {}
    for page in doc.pages():
        if without and page.get(without) is not None:
            page = page.copy()
            page.remove(without)
        pages[page.page_id] = page_state(page)
    return {"order": list(doc.page_ids()), "pages": pages}


def page_state(page: Page) -> dict[str, Any]:
    """The page as saved, without ``z`` (restacking renumbers it): order is ``z_order``."""
    data: dict[str, Any] = page.to_dict()
    for value in data.values():
        if isinstance(value, dict):
            for obj in value.values():  # pyright: ignore[reportUnknownVariableType]
                if isinstance(obj, dict):
                    obj.pop("z", None)  # pyright: ignore[reportUnknownMemberType]
    return data
