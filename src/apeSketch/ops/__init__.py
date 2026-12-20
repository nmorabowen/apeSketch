"""Typed ink operations. The ops log is the document writer.

Ops are grouped by domain (stroke, image, text, page). Each op class
declares its own wire format (``kind``, ``to_dict``, ``from_payload``)
and registers itself, so adding an op means adding one class in one
domain module plus a Document handler — no central dispatch to edit.
"""

from __future__ import annotations

from typing import Any

from apeSketch import limits
from apeSketch.errors import DocumentError
from apeSketch.ops._base import REGISTRY
from apeSketch.ops.connector import (
    AddConnector,
    EraseConnector,
    SetConnectorEnds,
    SetConnectorStyle,
)
from apeSketch.ops.equation import AddEquation, SetEquationSource
from apeSketch.ops.frame import AddFrame, EraseFrame, SetFrame
from apeSketch.ops.image import (
    AddImage,
    EraseImage,
    ReplaceImageSource,
    SetImageLock,
    TransformImage,
)
from apeSketch.ops.measure import AddDimension, AddScale, SetDimension, SetScale
from apeSketch.ops.page import (
    AddPage,
    ClearPage,
    DeletePage,
    MovePage,
    RenamePage,
    SetBackground,
)
from apeSketch.ops.question import AddQuestion, SetAnswerOf, SetQuestion, SetRecognisedText
from apeSketch.ops.shape import AddShape, EraseShape, SetShapeStyle, SetShapeText, TransformShape
from apeSketch.ops.stroke import (
    AddStroke,
    AppendPoints,
    BeginStroke,
    EndStroke,
    EraseStroke,
    MoveStrokes,
    ReplaceStrokePoints,
    SetStrokeStyle,
)
from apeSketch.ops.structure import Erase, Group, Move, Reorder, SetLock, Ungroup
from apeSketch.ops.table import (
    AddTable,
    DeleteColumn,
    DeleteRow,
    InsertColumn,
    InsertRow,
    SetCell,
    SetColumn,
    SetTableStyle,
)
from apeSketch.ops.text import (
    AddText,
    EraseText,
    SetTextContent,
    SetTextLock,
    SetTextStyle,
    TransformText,
)
from apeSketch.ops.viewsuggestion import AddViewSuggestion, DismissViewSuggestion

SCHEMA_ID = "apeSketch.document.v1"
"""Schema ``Document.to_dict`` writes. ``Document.from_dict`` also reads v0."""
SCHEMA_V0 = "apeSketch.document.v0"
"""The schema before the object envelope and single z-order (spec 0.1)."""
UNITS = "css_px"

OP_NAMES: tuple[str, ...] = tuple(REGISTRY)
"""Every registered op name: what ``op_from_dict`` accepts and ``schema/ops.v1.json`` describes."""

Op = (
    BeginStroke
    | AppendPoints
    | EndStroke
    | EraseStroke
    | ClearPage
    | SetBackground
    | AddStroke
    | ReplaceStrokePoints
    | AddImage
    | EraseImage
    | TransformImage
    | SetImageLock
    | AddText
    | SetTextContent
    | SetTextStyle
    | TransformText
    | EraseText
    | SetTextLock
    | MoveStrokes
    | SetStrokeStyle
    | AddFrame
    | SetFrame
    | EraseFrame
    | Move
    | Erase
    | Reorder
    | SetLock
    | Group
    | Ungroup
    | ReplaceImageSource
    | AddShape
    | SetShapeStyle
    | SetShapeText
    | TransformShape
    | EraseShape
    | AddEquation
    | SetEquationSource
    | AddConnector
    | SetConnectorEnds
    | SetConnectorStyle
    | EraseConnector
    | AddTable
    | SetCell
    | InsertRow
    | DeleteRow
    | InsertColumn
    | DeleteColumn
    | SetColumn
    | SetTableStyle
    | AddPage
    | RenamePage
    | MovePage
    | DeletePage
    | AddViewSuggestion
    | DismissViewSuggestion
    | AddQuestion
    | SetQuestion
    | SetAnswerOf
    | SetRecognisedText
    | AddScale
    | SetScale
    | AddDimension
    | SetDimension
)

__all__ = [
    "AddViewSuggestion",
    "DismissViewSuggestion",
    "AddEquation",
    "SetEquationSource",
    "OP_NAMES",
    "SCHEMA_ID",
    "SCHEMA_V0",
    "UNITS",
    "AddConnector",
    "AddFrame",
    "AddImage",
    "AddShape",
    "AddStroke",
    "AddText",
    "AppendPoints",
    "BeginStroke",
    "ClearPage",
    "EndStroke",
    "Erase",
    "EraseConnector",
    "EraseFrame",
    "EraseImage",
    "EraseShape",
    "EraseStroke",
    "EraseText",
    "Group",
    "Move",
    "MoveStrokes",
    "Op",
    "Reorder",
    "ReplaceImageSource",
    "ReplaceStrokePoints",
    "SetBackground",
    "SetConnectorEnds",
    "SetConnectorStyle",
    "SetFrame",
    "SetImageLock",
    "SetLock",
    "SetShapeStyle",
    "SetShapeText",
    "SetStrokeStyle",
    "SetTextContent",
    "SetTextLock",
    "SetTextStyle",
    "TransformImage",
    "TransformShape",
    "TransformText",
    "Ungroup",
    "AddTable",
    "DeleteColumn",
    "DeleteRow",
    "InsertColumn",
    "InsertRow",
    "SetCell",
    "SetColumn",
    "SetTableStyle",
    "AddPage",
    "DeletePage",
    "MovePage",
    "RenamePage",
    "AddQuestion",
    "SetAnswerOf",
    "SetQuestion",
    "SetRecognisedText",
    "AddDimension",
    "AddScale",
    "SetDimension",
    "SetScale",
    "op_from_dict",
    "op_to_dict",
]


def op_to_dict(op: Op) -> dict[str, Any]:
    kind = getattr(op, "kind", None)
    if not isinstance(kind, str) or REGISTRY.get(kind) is not type(op):
        raise DocumentError(f"unknown op type {type(op)!r}")
    return op.to_dict()


def op_from_dict(data: dict[str, Any]) -> Op:
    kind = data.get("op")
    if not isinstance(kind, str):
        raise DocumentError("op field must be a string")
    page_id = data.get("page_id", "p0")
    if not isinstance(page_id, str):
        raise DocumentError("page_id must be a string")
    cls = REGISTRY.get(kind)
    if cls is None:
        raise DocumentError(f"unknown op {kind!r}")
    # Every op from a client passes here: its numbers are finite and bounded
    # before any class reads them (and ``float()`` of a huge integer raises).
    limits.check_wire_numbers(data)
    op: Op = cls.from_payload(data, page_id)
    return op
