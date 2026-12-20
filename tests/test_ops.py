"""Wire-format round trips for every registered op."""

from __future__ import annotations

import pytest

from apeSketch.errors import DocumentError
from apeSketch.kinds.connector import ConnectorEnd
from apeSketch.kinds.dimension import DimEnd
from apeSketch.ops import (
    AddConnector,
    AddDimension,
    AddEquation,
    AddFrame,
    AddImage,
    AddPage,
    AddQuestion,
    AddScale,
    AddShape,
    AddStroke,
    AddTable,
    AddText,
    AddViewSuggestion,
    AppendPoints,
    BeginStroke,
    ClearPage,
    DeleteColumn,
    DeletePage,
    DeleteRow,
    DismissViewSuggestion,
    EndStroke,
    Erase,
    EraseConnector,
    EraseFrame,
    EraseImage,
    EraseShape,
    EraseStroke,
    EraseText,
    Group,
    InsertColumn,
    InsertRow,
    Move,
    MovePage,
    MoveStrokes,
    Op,
    RenamePage,
    Reorder,
    ReplaceImageSource,
    ReplaceStrokePoints,
    SetAnswerOf,
    SetBackground,
    SetCell,
    SetColumn,
    SetConnectorEnds,
    SetConnectorStyle,
    SetDimension,
    SetEquationSource,
    SetFrame,
    SetImageLock,
    SetLock,
    SetQuestion,
    SetRecognisedText,
    SetScale,
    SetShapeStyle,
    SetShapeText,
    SetStrokeStyle,
    SetTableStyle,
    SetTextContent,
    SetTextLock,
    SetTextStyle,
    TransformImage,
    TransformShape,
    TransformText,
    Ungroup,
    op_from_dict,
    op_to_dict,
)
from apeSketch.ops._base import REGISTRY
from apeSketch.types import InkPoint, StrokeStyle

POINTS = (InkPoint(1.0, 2.0, 0.0, 0.4), InkPoint(3.0, 4.0, 16.0, 0.9))
STYLE = StrokeStyle(color="#224466", width=3.5, kind="fountain", tip="chisel")
STYLED = StrokeStyle(
    color="#224466", dash="dashed", head_start="bar", head_end="arrow", closed=True, fill="#ffeecc"
)

SAMPLES: list[Op] = [
    BeginStroke(stroke_id="s1", author="tablet", layer="ink", style=STYLE),
    AppendPoints(stroke_id="s1", points=POINTS),
    EndStroke(stroke_id="s1"),
    EraseStroke(stroke_id="s1"),
    ClearPage(),
    SetBackground(color="#101820"),
    AddPage(page_id="p-2", name="Loads", position=1),
    AddPage(page_id="p-3"),
    RenamePage(name="Sketch", page_id="p-2"),
    MovePage(position=0, page_id="p-2"),
    DeletePage(page_id="p-3"),
    DeletePage(page_id="p-2", force=True),
    AddStroke(stroke_id="s2", points=POINTS, author="pc", style=STYLE),
    AddStroke(stroke_id="s3", points=POINTS, above="s2"),
    AddStroke(stroke_id="s4", points=POINTS, style=STYLED),
    ReplaceStrokePoints(stroke_id="s2", points=POINTS),
    AddImage(image_id="i1", asset_id="a1", x=10.0, y=20.0, width=30.0, height=40.0),
    EraseImage(image_id="i1"),
    TransformImage(image_id="i1", x=1.0, y=2.0, width=3.0, height=4.0),
    SetImageLock(image_id="i1", locked=True),
    ReplaceImageSource(image_id="i1", asset_id="a-2"),
    AddText(text_id="t1", content="hola", x=5.0, y=6.0, width=100.0, height=40.0),
    SetTextContent(text_id="t1", content="adios"),
    SetTextStyle(text_id="t1", font_size=30.0, bold=True),
    TransformText(text_id="t1", x=1.0, y=2.0, width=90.0, height=35.0, font_size=22.0),
    EraseText(text_id="t1"),
    SetTextLock(text_id="t1", locked=False),
    MoveStrokes(stroke_ids=("s2",), dx=4.0, dy=-2.0),
    SetStrokeStyle(stroke_ids=("s2",), color="#ff0000", width=5.0),
    AddFrame(frame_id="f1", x=0.0, y=0.0, width=300.0, height=200.0, title="Loads",
             children=("s2", "t1"), author="agent:a#1"),
    SetFrame(frame_id="f1", title="Loads", collapsed=True, width=320.0, add=("i1",),
             remove=("s2",)),
    SetFrame(frame_id="f1", x=5.0),
    EraseFrame(frame_id="f1"),
    EraseFrame(frame_id="f1", children=True),
    Move(ids=("f1", "g1"), dx=3.0, dy=-4.0),
    Erase(ids=("g1",)),
    Reorder(ids=("s2", "t1"), to="front"),
    Reorder(ids=("s2",), to=0),
    Reorder(ids=("s2",), above="i1"),
    SetLock(ids=("s2", "i1"), locked=True),
    Group(group_id="g1", ids=("s2", "t1")),
    Ungroup(ids=("g1", "s2")),
    SetStrokeStyle(
        stroke_ids=("s2", "s3"),
        dash="dashdot",
        head_start="dot",
        head_end="triangle",
        closed=True,
        fill="#cfe8ff",
    ),
    SetStrokeStyle(stroke_ids=("s2",), closed=False, fill="none"),
    AddShape(
        shape_id="sh1", width=120.0, height=60.0, shape="ellipse", fill="#eeeeee", content="hi"
    ),
    SetShapeStyle(shape_id="sh1", fill=None, dash="dashed", opacity=0.5),
    SetShapeText(shape_id="sh1", content="adios", align="left", auto_grow=False),
    TransformShape(shape_id="sh1", x=1.0, y=2.0, width=90.0, height=35.0),
    EraseShape(shape_id="sh1"),
    AddEquation(
        equation_id="eq1", source="M_u <= phi M_n", x=4.0, y=5.0, width=120.0, height=26.0
    ),
    SetEquationSource(equation_id="eq1", source="frac(a, b)", font_size=20.0, width=30.0,
                      height=40.0, color="#c64a1a"),
    SetEquationSource(equation_id="eq1", x=7.0, y=8.0),
    AddConnector(
        connector_id="c1",
        start=ConnectorEnd(object_id="sh1", side="top", anchor=0.2),
        end=ConnectorEnd.free(10.0, 20.0),
        route="elbow",
        head_start="bar",
        label_blocks=({"kind": "p", "indent": 0, "runs": [{"text": "Q", "bold": True}]},),
    ),
    SetConnectorEnds(connector_id="c1", end=ConnectorEnd(object_id="t1")),
    SetConnectorStyle(connector_id="c1", dash="dotted", label="V", label_width=80.0),
    EraseConnector(connector_id="c1"),
    AddTable(
        table_id="tb1",
        columns=({"id": "c1", "width": 100.0}, {"width": 60.0, "align": "right"}),
        rows=(
            {"id": "r1", "cells": {"c1": "Load"}},
            {"cells": {"c2": {"content": "4", "fill": "#eee"}}},
        ),
        x=3.0,
        y=4.0,
        header_rows=1,
    ),
    SetCell(table_id="tb1", row_id="r1", col_id="c1",
            blocks=({"kind": "p", "indent": 0, "runs": [{"text": "hi", "bold": True}]},)),
    SetCell(table_id="tb1", row_id="r1", col_id="c1", fill=None),
    InsertRow(table_id="tb1", row_id="r9", before="r1", cells={"c1": {"content": "new"}}),
    InsertRow(table_id="tb1", row_id="r10"),
    DeleteRow(table_id="tb1", row_id="r1"),
    InsertColumn(table_id="tb1", col_id="c9", before="c1", width=80.0, align="center",
                 cells={"r1": {"content": "x"}}),
    DeleteColumn(table_id="tb1", col_id="c1"),
    SetColumn(table_id="tb1", col_id="c1", width=90.0),
    SetColumn(table_id="tb1", col_id="c1", align="right"),
    SetTableStyle(table_id="tb1", border_color="#123456", border_width=2.0, cell_padding=6.0,
                  font_size=18.0, text_color="#222", header_fill=None, header_rows=2),
    SetTableStyle(table_id="tb1", header_rows=0),
    AddViewSuggestion(suggestion_id="vs1", x=1.0, y=2.0, width=300.0, height=200.0,
                      label="here", created=5.0),
    DismissViewSuggestion(suggestion_id="vs1"),
    DismissViewSuggestion(suggestion_id="vs1", dismissed=False),
    AddScale(scale_id="sc1", px_per_m=50.0),
    AddScale(scale_id="sc2", image_id="i1", ref_points=((0.0, 0.0), (100.0, 0.0)),
             ref_length=2.0, units="ft-in", precision=1, bar=False, x=5.0, y=6.0),
    SetScale(scale_id="sc1", px_per_m=20.0),
    SetScale(scale_id="sc1", image_id=None, ref_points=None, ref_length=None),
    SetScale(scale_id="sc1", image_id="i1", units="cm", precision=3, bar=True, x=1.0, y=2.0),
    SetScale(scale_id="sc1", ref_points=((0.0, 0.0), (0.0, 30.0)), ref_length=3.0),
    AddDimension(dimension_id="d1", start=DimEnd.free(0.0, 0.0),
                 end=DimEnd(object_id="i1", u=1.0, v=0.5), offset=12.0, text="<>",
                 units="mm", precision=0, style="dot", scale_id="sc1"),
    AddDimension(dimension_id="d2", start=DimEnd.free(0.0, 0.0), end=DimEnd.free(5.0, 5.0)),
    SetDimension(dimension_id="d1", precision=None, scale_id=None),
    SetDimension(dimension_id="d1", start=DimEnd.free(1.0, 2.0), offset=-5.0, color="#123",
                 width=2.0, text_size=10.0, units="auto", style="tick", text=""),
    SetDimension(dimension_id="d1", end=DimEnd(object_id="sh1", u=0.0, v=0.0), precision=2,
                 scale_id="sc2"),
    AddStroke(stroke_id="s5", points=POINTS, answer_of="q1"),
    AddText(text_id="t2", content="LC2", x=5.0, y=6.0, width=100.0, height=40.0, answer_of=""),
    AddQuestion(question_id="q1", content="Which?", x=1.0, y=2.0, width=300.0, height=200.0,
                prompt_height=40.0, status="open", author="agent:a#1",
                blocks=({"kind": "p", "indent": 0, "runs": [{"text": "x", "math": True}]},)),
    SetQuestion(question_id="q1", status="answered"),
    SetQuestion(question_id="q1", content="Why?", x=3.0, y=4.0, width=320.0, height=220.0,
                prompt_height=50.0, font_size=20.0, color="#224466"),
    SetAnswerOf(ids=("s5", "t2"), question_id="q1"),
    SetAnswerOf(ids=("s5",), question_id=None),
    SetRecognisedText(ids=("s5",), text="LC2"),
    SetRecognisedText(ids=("s5",), text=None),
]


def test_every_registered_kind_has_a_sample() -> None:
    sampled = {type(op) for op in SAMPLES}
    registered = set(REGISTRY.values())
    assert sampled == registered


@pytest.mark.parametrize("op", SAMPLES, ids=lambda op: op.kind)
def test_roundtrip(op: Op) -> None:
    payload = op_to_dict(op)
    assert payload["op"] == op.kind
    assert op_from_dict(payload) == op


def test_unknown_kind_rejected() -> None:
    with pytest.raises(DocumentError):
        op_from_dict({"op": "warp_reality"})


def test_non_op_payloads_rejected() -> None:
    with pytest.raises(DocumentError):
        op_from_dict({"op": 42})
    with pytest.raises(DocumentError):
        op_from_dict({"op": "begin_stroke", "page_id": 7})


def test_op_to_dict_rejects_foreign_objects() -> None:
    with pytest.raises(DocumentError):
        op_to_dict(object())  # type: ignore[arg-type]
