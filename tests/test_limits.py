"""Numeric bounds (``apeSketch.limits``): no finite input overflows to ``Infinity``.

A finite ``1e308`` is a trap: two of them sum to ``Infinity`` in a layout, and the
snapshot every board parses with a strict ``JSON.parse`` would no longer parse.
So every number is bounded at the door, an old file is clamped on load, and a
message is serialised so that a bad number can never reach a board.
"""

from __future__ import annotations

import copy
import json
import logging
import time
from pathlib import Path
from typing import Any

import pytest
from websockets.sync.client import connect

from apeSketch import limits, mathrender
from apeSketch.document import Document
from apeSketch.errors import DocumentError
from apeSketch.ops import REGISTRY, op_from_dict
from apeSketch.session import SketchSession
from apeSketch.textlayout import pages_layout
from livehost import LiveHost

BIG = 1e308
HUGE = 10**400  # a JSON integer no float can hold: float(HUGE) raises OverflowError


def _strict(text: str | bytes) -> Any:
    """Parse as a browser's ``JSON.parse`` does: ``NaN`` and ``Infinity`` are errors."""

    def refuse(name: str) -> object:
        raise AssertionError(f"{name} in JSON a board would parse")

    return json.loads(text, parse_constant=refuse)


def _snapshot_text(document: Document) -> str:
    """What a board is sent on connecting: the snapshot, as the host serialises it."""
    return limits.safe_dumps(SketchSession(document).snapshot_message())


def _table(**fields: Any) -> dict[str, Any]:
    return {"op": "add_table", "table_id": "tb", "rows": 2, "columns": 2, **fields}


def _connector(**fields: Any) -> dict[str, Any]:
    end = {"x": 0, "y": 0}
    return {
        "op": "add_connector",
        "connector_id": "k",
        "start": end,
        "end": {"x": 10, "y": 10},
        **fields,
    }


# Every op that carries a coordinate, a size, a font size or a width, with the
# offending field set to ``v``: a dict builder per field, so each entry point is named.
def _cases(v: float) -> list[tuple[str, dict[str, Any]]]:
    shape = {"op": "add_shape", "shape_id": "s", "shape": "rect", "width": 10, "height": 10}
    text = {"op": "add_text", "text_id": "tx", "content": "a", "width": 50, "height": 20}
    image = {
        "op": "add_image",
        "image_id": "i",
        "asset_id": "a" * 64,
        "x": 0,
        "y": 0,
        "width": 5,
        "height": 5,
    }
    eq = {"op": "add_equation", "equation_id": "e", "source": "x"}
    frame = {"op": "add_frame", "frame_id": "f", "x": 0, "y": 0, "width": 10, "height": 10}
    question = {"op": "add_question", "question_id": "q", "content": "Why?", "width": 300}
    scale = {"op": "add_scale", "scale_id": "sc"}
    dim = {"op": "add_dimension", "dimension_id": "d", "start": {"x": 0, "y": 0},
           "end": {"x": 10, "y": 0}}
    return [
        ("stroke x", {"op": "add_stroke", "stroke_id": "a", "points": [[v, 0, 0, 0.5]]}),
        ("stroke y", {"op": "add_stroke", "stroke_id": "a", "points": [[0, v, 0, 0.5]]}),
        ("stroke t", {"op": "add_stroke", "stroke_id": "a", "points": [[0, 0, v, 0.5]]}),
        ("stroke pressure", {"op": "add_stroke", "stroke_id": "a", "points": [[0, 0, 0, v]]}),
        ("begin_stroke style", {"op": "begin_stroke", "stroke_id": "a", "style": {"width": v}}),
        (
            "add_stroke style",
            {"op": "add_stroke", "stroke_id": "a", "points": [[0, 0, 0]], "style": {"width": v}},
        ),
        ("append_points", {"op": "append_points", "stroke_id": "a", "points": [[v, 0, 0]]}),
        (
            "replace points",
            {"op": "replace_stroke_points", "stroke_id": "a", "points": [[0, v, 0]]},
        ),
        ("move_strokes dx", {"op": "move_strokes", "stroke_ids": ["a"], "dx": v, "dy": 0}),
        ("move dy", {"op": "move", "ids": ["a"], "dx": 0, "dy": v}),
        ("stroke style width", {"op": "set_stroke_style", "stroke_ids": ["a"], "width": v}),
        ("image x", {**image, "x": v}),
        ("image width", {**image, "width": v}),
        (
            "transform_image",
            {"op": "transform_image", "image_id": "i", "x": 0, "y": 0, "width": v, "height": 1},
        ),
        ("text x", {**text, "x": v}),
        ("text width", {**text, "width": v}),
        ("text height", {**text, "height": v}),
        ("text font_size", {**text, "font_size": v}),
        (
            "transform_text",
            {"op": "transform_text", "text_id": "tx", "x": v, "y": 0, "width": 1, "height": 1},
        ),
        (
            "transform_text font",
            {
                "op": "transform_text",
                "text_id": "tx",
                "x": 0,
                "y": 0,
                "width": 1,
                "height": 1,
                "font_size": v,
            },
        ),
        ("shape x", {**shape, "x": v}),
        ("shape width", {**shape, "width": v}),
        ("shape stroke_width", {**shape, "stroke_width": v}),
        ("shape font_size", {**shape, "font_size": v}),
        (
            "transform_shape",
            {"op": "transform_shape", "shape_id": "s", "x": 0, "y": v, "width": 1, "height": 1},
        ),
        ("set_shape_style", {"op": "set_shape_style", "shape_id": "s", "stroke_width": v}),
        ("set_shape_text font", {"op": "set_shape_text", "shape_id": "s", "font_size": v}),
        ("frame x", {**frame, "x": v}),
        ("frame width", {**frame, "width": v}),
        ("set_frame", {"op": "set_frame", "frame_id": "f", "height": v}),
        ("equation x", {**eq, "x": v}),
        ("equation font_size", {**eq, "font_size": v}),
        ("equation width", {**eq, "width": v, "height": 20}),
        (
            "set_equation_source",
            {"op": "set_equation_source", "equation_id": "e", "source": "y", "font_size": v},
        ),
        ("connector start x", _connector(start={"x": v, "y": 0})),
        ("connector end y", _connector(end={"x": 0, "y": v})),
        ("connector width", _connector(width=v)),
        ("connector label_size", _connector(label="a", label_size=v)),
        ("connector label_width", _connector(label="a", label_width=v)),
        (
            "set_connector_ends",
            {"op": "set_connector_ends", "connector_id": "k", "start": {"x": v, "y": 0}},
        ),
        ("set_connector_style", {"op": "set_connector_style", "connector_id": "k", "width": v}),
        ("table x", _table(x=v)),
        ("table column width", _table(columns=[{"width": v}, {"width": 100}])),
        ("table bare column width", _table(columns=[v, 100])),
        ("table font_size", _table(font_size=v)),
        ("table border_width", _table(border_width=v)),
        ("table cell_padding", _table(cell_padding=v)),
        ("set_column", {"op": "set_column", "table_id": "tb", "col_id": "c1", "width": v}),
        ("insert_column", {"op": "insert_column", "table_id": "tb", "col_id": "c9", "width": v}),
        ("set_table_style", {"op": "set_table_style", "table_id": "tb", "font_size": v}),
        ("table pos", _table(y=v)),
        ("question x", {**question, "x": v}),
        ("question prompt_height", {**question, "prompt_height": v}),
        ("question height", {**question, "prompt_height": 20, "height": 40 + v}),
        ("question font_size", {**question, "font_size": v}),
        ("set_question y", {"op": "set_question", "question_id": "q", "y": v}),
        ("set_question prompt_height", {"op": "set_question", "question_id": "q",
                                        "prompt_height": v}),
        ("scale px_per_m", {**scale, "px_per_m": v}),
        ("scale x", {**scale, "px_per_m": 10, "x": v}),
        ("scale ref_points", {**scale, "ref_points": [[v, 0], [0, 0]], "ref_length": 1}),
        ("scale ref_length", {**scale, "ref_points": [[0, 0], [10, 0]], "ref_length": v}),
        ("set_scale px_per_m", {"op": "set_scale", "scale_id": "sc", "px_per_m": v}),
        ("set_scale y", {"op": "set_scale", "scale_id": "sc", "y": v}),
        ("dimension start x", {**dim, "start": {"x": v, "y": 0}}),
        ("dimension offset", {**dim, "offset": v}),
        ("dimension width", {**dim, "width": v}),
        ("dimension text_size", {**dim, "text_size": v}),
        ("set_dimension offset", {"op": "set_dimension", "dimension_id": "d", "offset": v}),
        ("set_dimension end y", {"op": "set_dimension", "dimension_id": "d",
                                 "end": {"x": 0, "y": v}}),
    ]


def _case_ids() -> list[str]:
    return [name for name, _ in _cases(1.0)]


@pytest.mark.parametrize("index", range(len(_cases(1.0))), ids=_case_ids())
@pytest.mark.parametrize("bad", [BIG, -BIG, HUGE, -HUGE])
def test_every_op_refuses_a_number_past_its_bound(index: int, bad: float) -> None:
    """Refused as a ``DocumentError`` (a clean 400): never applied, never ``OverflowError``."""
    _, op = _cases(bad)[index]
    with pytest.raises(DocumentError):
        op_from_dict(op)
    with pytest.raises(DocumentError):
        Document().apply_dict(op)


@pytest.mark.parametrize("index", range(len(_cases(1.0))), ids=_case_ids())
@pytest.mark.parametrize("bad", [BIG, HUGE])
def test_each_op_class_checks_its_own_numbers(index: int, bad: float) -> None:
    """Behind the wire check: an op built from a payload (or by hand) refuses them too."""
    _, op = _cases(bad)[index]
    with pytest.raises(DocumentError):
        REGISTRY[op["op"]].from_payload(op, "p0")


@pytest.mark.parametrize("index", range(len(_cases(1.0))), ids=_case_ids())
def test_the_cases_are_well_formed_but_for_the_bound(index: int) -> None:
    """A case refused for its bound, not for a typo in the case: with an ordinary
    number it parses (the two column widths need to be at least 16)."""
    _, op = _cases(20.0)[index]
    op_from_dict(op)


def test_the_wire_check_names_the_field() -> None:
    with pytest.raises(DocumentError, match="width"):
        op_from_dict(_table(columns=[{"width": BIG}, {"width": BIG}]))
    with pytest.raises(DocumentError, match="x"):
        op_from_dict(_connector(start={"x": 1.7e308, "y": 0}))


def test_bounds_are_inclusive_and_what_they_allow_cannot_overflow() -> None:
    """The largest accepted input lays out to finite numbers, and the snapshot is strict JSON."""
    doc = Document()
    m, s, f = limits.COORD_MAX, limits.SIZE_MAX, limits.FONT_SIZE_MAX
    doc.apply_dict(
        {
            "op": "add_shape",
            "shape_id": "s",
            "shape": "rect",
            "x": m,
            "y": -m,
            "width": s,
            "height": s,
            "stroke_width": s,
            "font_size": f,
            "content": "a",
        }
    )
    doc.apply_dict(
        {
            "op": "add_text",
            "text_id": "t",
            "content": "a b c",
            "x": -m,
            "y": m,
            "width": s,
            "height": s,
            "font_size": f,
        }
    )
    doc.apply_dict({"op": "add_frame", "frame_id": "f", "x": m, "y": m, "width": s, "height": s})
    if mathrender.available():  # without the [math] extra an equation is UNAVAILABLE
        doc.apply_dict(
            {
                "op": "add_equation",
                "equation_id": "e",
                "source": "x",
                "x": m,
                "y": m,
                "width": s,
                "height": s,
                "font_size": mathrender.MAX_FONT_SIZE,
            }
        )
    doc.apply_dict(
        _connector(
            start={"x": -m, "y": -m},
            end={"x": m, "y": m},
            width=s,
            label="a",
            label_size=f,
            label_width=s,
        )
    )
    doc.apply_dict(_table(x=m, y=m, columns=[{"width": s}] * 200, rows=3, font_size=f))
    doc.apply_dict({"op": "add_stroke", "stroke_id": "ink", "points": [[m, -m, 1e15, 1.0]]})
    doc.apply_dict({"op": "move_strokes", "stroke_ids": ["ink"], "dx": m, "dy": -m})
    layout = pages_layout(doc.pages())
    assert "Infinity" not in json.dumps(layout)
    _strict(_snapshot_text(doc))


def test_refused_ops_leave_a_strict_snapshot() -> None:
    doc = Document()
    doc.apply_dict(
        {
            "op": "add_shape",
            "shape_id": "s",
            "shape": "rect",
            "x": 5,
            "y": 5,
            "width": 20,
            "height": 20,
        }
    )
    for _, op in _cases(BIG):
        with pytest.raises(DocumentError):
            doc.apply_dict(op)
    assert [o for o in doc.page().by_kind["shape"]] == ["s"]
    assert doc.revision == 1
    parsed = _strict(_snapshot_text(doc))
    assert parsed["type"] == "snapshot"


def test_a_batch_with_an_overflowing_op_is_refused_whole() -> None:
    doc = Document()
    good = {"op": "add_text", "text_id": "ok", "content": "a", "width": 5, "height": 5}
    with pytest.raises(DocumentError):
        doc.apply_batch([good, _table(x=HUGE)])
    assert doc.page().get("ok") is None


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -float("inf")])
def test_non_finite_numbers_are_still_refused(bad: float) -> None:
    for name, op in _cases(bad):
        if name in {"set_equation_source"}:
            continue
        with pytest.raises(DocumentError):
            op_from_dict(op)


def test_math_font_size_overflow_is_a_refusal() -> None:
    with pytest.raises(mathrender.MathSourceError):
        mathrender.check_font_size(HUGE)
    with pytest.raises(ValueError, match="font_size"):
        mathrender.render_request({"source": "x", "font_size": HUGE}, None)


def test_the_limits_module_table() -> None:
    assert limits.limit_for("x") == limits.COORD_MAX
    assert limits.limit_for("dy") == limits.COORD_MAX
    assert limits.limit_for("label_width") == limits.SIZE_MAX
    assert limits.limit_for("font_size") == limits.FONT_SIZE_MAX
    assert limits.limit_for("opacity") == limits.WIRE_NUMBER_MAX
    assert limits.finite("n", 5) == 5.0
    for bad in (True, "1", None, float("nan"), HUGE, 2e15):
        with pytest.raises(DocumentError):
            limits.finite("n", bad)


# ---------------------------------------------------------------- a file from before the bounds


def _old_file() -> dict[str, Any]:
    """A saved v1 board holding numbers no op would accept today."""
    doc = Document()
    doc.apply_dict(
        {
            "op": "add_shape",
            "shape_id": "s",
            "shape": "rect",
            "x": 1,
            "y": 2,
            "width": 30,
            "height": 40,
        }
    )
    doc.apply_dict({"op": "add_text", "text_id": "t", "content": "a", "width": 50, "height": 20})
    doc.apply_dict(_connector(start={"x": 0, "y": 0}, end={"x": 9, "y": 9}))
    doc.apply_dict(_table(rows=2, columns=2))
    doc.apply_dict(
        {"op": "add_stroke", "stroke_id": "ink", "points": [[1, 2, 3, 0.5], [4, 5, 6, 0.5]]}
    )
    return doc.to_dict()


def _poison(data: dict[str, Any]) -> dict[str, Any]:
    bad = copy.deepcopy(data)
    page = bad["pages"]["p0"]
    shape = page["shapes"]["s"]
    shape["x"], shape["width"], shape["font_size"] = 1.7e308, float("inf"), float("nan")
    text = page["texts"]["t"]
    text["x"], text["width"] = -1e300, 10**400
    conn = page["connectors"]["k"]
    conn["start"] = {"x": -1.7e308, "y": 0}
    conn["end"] = {"x": 1.7e308, "y": 0}
    conn["width"] = 1e308
    table = page["tables"]["tb"]
    table["x"] = 1.7e308
    for column in table["columns"]:
        column["width"] = 1e308
    page["strokes"]["ink"]["points"][0] = [1e308, float("nan"), float("inf"), 0.5]
    return bad


def test_an_old_file_with_out_of_range_numbers_loads_clamped() -> None:
    old = _poison(_old_file())
    text = json.dumps(old)  # Python writes NaN / Infinity, as an old host did
    assert "Infinity" in text
    doc = Document.from_json(text)
    page = doc.page()
    shape = page.by_kind["shape"]["s"]
    assert shape.x == limits.COORD_MAX
    assert shape.width == limits.SIZE_MAX
    assert shape.font_size == 1.0  # NaN: a size stays positive
    assert page.by_kind["text"]["t"].x == -limits.COORD_MAX
    assert page.by_kind["text"]["t"].width == limits.SIZE_MAX
    table = page.by_kind["table"]["tb"]
    assert table.x == limits.COORD_MAX
    assert all(column.width == limits.SIZE_MAX for column in table.columns)
    point = page.by_kind["stroke"]["ink"].points[0]
    assert (point.x, point.y) == (limits.COORD_MAX, 0.0)
    # What a board is sent, and what is saved, are strict JSON again.
    _strict(_snapshot_text(doc))
    _strict(doc.to_json())


def test_repair_leaves_a_clean_file_untouched() -> None:
    data = _old_file()
    assert limits.repair_numbers(data) is data


def test_an_old_op_log_with_out_of_range_numbers_loads() -> None:
    data = {
        "schema": "apeSketch.document.v0",
        "ops": [
            {
                "op": "add_text",
                "text_id": "t",
                "content": "a",
                "x": 1e308,
                "y": 0,
                "width": 1e308,
                "height": 10,
            }
        ],
    }
    doc = Document.from_dict(data)
    text = doc.page().by_kind["text"]["t"]
    assert (text.x, text.width) == (limits.COORD_MAX, limits.SIZE_MAX)
    _strict(_snapshot_text(doc))


# ---------------------------------------------------------------- the last guard


def test_safe_dumps_never_emits_a_non_finite_number(caplog: pytest.LogCaptureFixture) -> None:
    payload = {"layout": {"t": {"x": float("inf"), "w": [1.0, float("nan")]}}, "rev": 3}
    with caplog.at_level(logging.ERROR, logger="apeSketch"):
        text = limits.safe_dumps(payload)
    assert _strict(text) == {"layout": {"t": {"x": 0.0, "w": [1.0, 0.0]}}, "rev": 3}
    assert "non-finite" in caplog.text
    assert limits.safe_dumps({"a": 1}) == '{"a": 1}'


def test_safe_dumps_still_refuses_what_is_not_a_number_problem() -> None:
    circular: dict[str, Any] = {}
    circular["me"] = circular
    with pytest.raises(ValueError, match="Circular"):
        limits.safe_dumps(circular)


# ---------------------------------------------------------------- the live host


def _wait_for(done: Any, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not done():
        assert time.monotonic() < deadline, "the host did not apply the op"
        time.sleep(0.02)


def _raw_ws_messages(host: LiveHost, count: int = 1, timeout: float = 5.0) -> list[bytes | str]:
    with connect(host.ws_url(), proxy=None, open_timeout=10) as connection:
        return [connection.recv(timeout=timeout) for _ in range(count)]


def test_every_entry_point_answers_an_overflowing_number_and_stays_up(tmp_path: Path) -> None:
    """HTTP ``/api/op``, ``/api/ops``, ``/api/math/render`` and a WebSocket ``op`` / ``ops``
    each get a refusal for a number no float can hold; the connection and the host live on."""
    with LiveHost(tmp_path / "root") as host:
        status, body = host.post("/api/op", _table(x=HUGE))
        assert status == 400
        assert "x" in body["error"]
        status, body = host.post(
            "/api/ops",
            {
                "base_revision": 0,
                "idempotency_key": "k1",
                "ops": [_connector(start={"x": HUGE, "y": 0})],
            },
        )
        assert status == 400
        status, body = host.post("/api/op", _table(columns=[{"width": BIG}, {"width": BIG}]))
        assert status == 400
        status, body = host.post("/api/math/render", {"source": "x", "font_size": HUGE})
        assert status == 400
        status, body = host.post("/api/measure", {"content": "a", "width": HUGE})
        assert status == 400
        status, body = host.post("/api/measure", {"content": "a", "width": BIG})
        assert status == 400
        with host.ws() as ws:
            ws.send({"type": "op", "op": _table(x=HUGE)})
            reply = ws.recv()
            assert reply["type"] == "error"
            ws.send({"type": "ops", "ops": [_connector(width=BIG)]})
            assert ws.recv()["type"] == "error"
            ws.send(
                {
                    "type": "op",
                    "op": {
                        "op": "add_text",
                        "text_id": "after",
                        "content": "a",
                        "width": 50,
                        "height": 20,
                    },
                }
            )
            _wait_for(lambda: host.session.document.page().get("after") is not None)
        assert host.session.document.page().get("after") is not None
        assert host.session.document.page().get("tb") is None


def test_the_snapshot_every_board_gets_is_strict_json_after_refusals(tmp_path: Path) -> None:
    with LiveHost(tmp_path / "root") as host:
        host.post(
            "/api/op",
            {"op": "add_shape", "shape_id": "s", "shape": "rect", "width": 9, "height": 9},
        )
        for _, op in _cases(BIG):
            host.post("/api/op", op)
        status, _, raw = host.raw("GET", "/api/snapshot")
        assert status == 200
        assert _strict(raw)["type"] == "snapshot"
        (first,) = _raw_ws_messages(host)
        snapshot = _strict(first)
        assert snapshot["type"] == "snapshot"
        assert list(snapshot["document"]["pages"]["p0"]["shapes"]) == ["s"]


def test_a_board_that_loaded_an_old_file_is_sent_strict_json(tmp_path: Path) -> None:
    doc = Document.from_json(json.dumps(_poison(_old_file())))
    with LiveHost(tmp_path / "root", document=doc) as host:
        (first,) = _raw_ws_messages(host)
        _strict(first)
        _strict(host.raw("GET", "/api/snapshot")[2])


def test_a_bad_number_that_gets_past_every_check_still_cannot_blind_a_board(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The last guard: a layout holding ``Infinity`` is sent with 0 in its place."""
    import apeSketch.session as session_module

    real = session_module.pages_layout

    def poisoned(pages: Any) -> dict[str, Any]:
        out = real(pages)
        out.setdefault("p0", {})["bad"] = {"x": float("inf")}
        return out

    monkeypatch.setattr(session_module, "pages_layout", poisoned)
    with LiveHost(tmp_path / "root") as host:
        (first,) = _raw_ws_messages(host)
        assert _strict(first)["layout"]["p0"]["bad"] == {"x": 0.0}
        status, _, raw = host.raw("GET", "/api/snapshot")
        assert status == 200
        assert _strict(raw)["layout"]["p0"]["bad"] == {"x": 0.0}


# ---------------------------------------------------------------- an exception nobody expected


def test_an_unexpected_exception_is_a_500_without_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    secret = r"C:\Users\someone\secret\path.py"

    def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError(secret)

    with LiveHost(tmp_path / "root") as host:
        monkeypatch.setattr(host.session, "apply_dict", boom)
        monkeypatch.setattr(host.session, "apply_batch_payload", boom)
        with caplog.at_level(logging.ERROR, logger="apeSketch"):
            for path, body in (
                (
                    "/api/op",
                    {"op": "add_text", "text_id": "a", "content": "a", "width": 5, "height": 5},
                ),
                ("/api/ops", {"ops": []}),
            ):
                status, headers, raw = host.raw("POST", path, body)
                assert status == 500
                assert headers["Content-Type"].startswith("application/json")
                assert secret not in raw.decode("utf-8")
                assert "Traceback" not in raw.decode("utf-8")
                answer = json.loads(raw)
                assert answer["code"] == "INTERNAL"
        assert secret in caplog.text  # the host's log has it
        # The host is still serving.
        status, _ = host.get("/api/host")
        assert status == 200


def test_an_unexpected_exception_does_not_end_a_websocket(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    secret = r"C:\Users\someone\secret\path.py"
    calls = {"n": 0}
    with LiveHost(tmp_path / "root") as host:
        real = host.session.apply_dict

        def flaky(data: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError(secret)
            return real(data, **kwargs)

        monkeypatch.setattr(host.session, "apply_dict", flaky)
        op = {"op": "add_text", "text_id": "a", "content": "a", "width": 5, "height": 5}
        with host.ws() as ws, caplog.at_level(logging.ERROR, logger="apeSketch"):
            ws.send({"type": "op", "op": op})
            reply = ws.recv()
            assert reply["type"] == "error"
            assert reply["status"] == 500
            assert reply["code"] == "INTERNAL"
            assert secret not in json.dumps(reply)
            # The same connection carries the next op.
            ws.send({"type": "op", "op": op})
            _wait_for(lambda: host.session.document.page().get("a") is not None)
        assert host.session.document.page().get("a") is not None
        assert secret in caplog.text
