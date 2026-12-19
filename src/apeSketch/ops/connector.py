"""Connector ops: a line between two ends, each bound to an object or free (spec item 8).

Each op changes one page and carries its own ``apply(page)``. A bound end names
its object in ``start`` / ``end`` (``Footprint.refs``): ``"$<k>"`` there is the
object op ``k`` of the batch created, and binding to another actor's object
needs no ``allow_foreign`` (the object is not changed). The object must be on
the page, have a box, and not be a connector or the connector itself
(``kinds/connector.py``). Moving or erasing a connector also works through the
generic ``move`` (free ends shift) and ``erase``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, ClassVar

from apeSketch.errors import DocumentError
from apeSketch.kinds import connector as ck
from apeSketch.kinds.connector import ConnectorEnd, ConnectorObject
from apeSketch.ops._base import Footprint, blocks_tuple, register, require_id, require_str
from apeSketch.types import Page, flatten_blocks, parse_blocks


def _checked(check: Callable[..., Any], *args: Any) -> Any:
    """``check(*args)``, its ``ValueError`` as a ``DocumentError``."""
    try:
        return check(*args)
    except ValueError as exc:
        raise DocumentError(str(exc)) from exc


def _end(data: dict[str, Any], key: str, *, required: bool) -> ConnectorEnd | None:
    if key not in data or data[key] is None:
        if required:
            raise DocumentError(f"{key} is required: {{object_id, side?, anchor?}} or {{x, y}}")
        return None
    return _checked(ck.parse_end, data[key], key)


def _opt(data: dict[str, Any], key: str) -> Any:
    return data.get(key)


def _validate_blocks(blocks: tuple[dict[str, Any], ...] | None, label: str) -> None:
    if blocks is None:
        return
    try:
        parse_blocks(list(blocks), content=label)
    except ValueError as exc:
        raise DocumentError(str(exc)) from exc


def _check_end(page: Page, end: ConnectorEnd, connector_id: str, what: str) -> None:
    """Refuse a bound end whose object is missing, boxless, a connector, or the connector."""
    if end.object_id is None:
        return
    if end.object_id == connector_id:
        raise DocumentError(f"{what}: a connector cannot be bound to itself")
    target = page.get(end.object_id)
    if target is None:
        raise DocumentError(f"{what}: unknown object {end.object_id!r} on page {page.page_id!r}")
    why = ck.bindable(target)
    if why is not None:
        raise DocumentError(f"{what}: cannot bind to {target.kind} {end.object_id!r}: {why}")


def _connector(page: Page, connector_id: str) -> ConnectorObject:
    """The connector ``connector_id`` (a locked one is refused before, by the footprint)."""
    found = page.connectors.get(connector_id)
    if found is None:
        raise DocumentError(f"unknown connector {connector_id!r}")
    return found


def _style_fields(data: dict[str, Any]) -> dict[str, Any]:
    """The optional style fields of a payload, checked (absent ones are ``None``)."""
    out: dict[str, Any] = {}
    route, dash = _opt(data, "route"), _opt(data, "dash")
    out["route"] = None if route is None else _checked(ck.check_route, route)
    out["dash"] = None if dash is None else _checked(ck.check_dash, dash)
    for name in ("head_start", "head_end"):
        value = _opt(data, name)
        out[name] = None if value is None else _checked(ck.check_head, name, value)
    for name in ("color", "label_color"):
        value = _opt(data, name)
        out[name] = None if value is None else _checked(ck.check_color, name, value)
    for name in ("width", "label_size", "label_width"):
        value = _opt(data, name)
        out[name] = None if value is None else _checked(ck.check_positive, name, value)
    opacity = _opt(data, "opacity")
    out["opacity"] = None if opacity is None else _checked(ck.check_opacity, opacity)
    label = _opt(data, "label")
    if label is not None and not isinstance(label, str):
        raise DocumentError("label must be a string")
    out["label"] = label
    out["label_blocks"] = blocks_tuple({"blocks": data.get("label_blocks")})
    return out


_STYLE_NAMES = (
    "route",
    "color",
    "width",
    "dash",
    "head_start",
    "head_end",
    "opacity",
    "label_size",
    "label_color",
    "label_width",
)


@register
@dataclass(frozen=True, slots=True)
class AddConnector:
    """Place a connector on top of the z-order. ``label_blocks`` win over ``label``."""

    kind: ClassVar[str] = "add_connector"
    footprint: ClassVar[Footprint] = Footprint(creates="connector_id", refs=("start", "end"))

    connector_id: str
    start: ConnectorEnd
    end: ConnectorEnd
    route: str = "straight"
    color: str = ck.DEFAULT_COLOR
    width: float = ck.DEFAULT_WIDTH
    dash: str = "solid"
    head_start: str = "none"
    head_end: str = "arrow"
    opacity: float = 1.0
    label: str = ""
    label_blocks: tuple[dict[str, Any], ...] | None = None
    label_size: float = ck.LABEL_SIZE
    label_color: str = ck.LABEL_COLOR
    label_width: float = ck.LABEL_WIDTH
    author: str = ""
    layer: str = "connectors"
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "connector_id", require_id("connector_id", self.connector_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        object.__setattr__(self, "layer", self.layer.strip() or "connectors")
        _checked(ck.check_route, self.route)
        _checked(ck.check_dash, self.dash)
        _checked(ck.check_head, "head_start", self.head_start)
        _checked(ck.check_head, "head_end", self.head_end)
        object.__setattr__(self, "color", _checked(ck.check_color, "color", self.color))
        object.__setattr__(
            self, "label_color", _checked(ck.check_color, "label_color", self.label_color)
        )
        for name in ("width", "label_size", "label_width"):
            _checked(ck.check_positive, name, getattr(self, name))
        _checked(ck.check_opacity, self.opacity)
        if not isinstance(self.label, str):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise DocumentError("label must be a string")
        _validate_blocks(self.label_blocks, self.label)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "op": self.kind,
            "connector_id": self.connector_id,
            "start": self.start.to_dict(),
            "end": self.end.to_dict(),
            "route": self.route,
            "color": self.color,
            "width": self.width,
            "dash": self.dash,
            "head_start": self.head_start,
            "head_end": self.head_end,
            "opacity": self.opacity,
            "label": self.label,
            "label_size": self.label_size,
            "label_color": self.label_color,
            "label_width": self.label_width,
            "author": self.author,
            "layer": self.layer,
            "page_id": self.page_id,
        }
        if self.label_blocks is not None:
            payload["label_blocks"] = list(self.label_blocks)
        return payload

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> AddConnector:
        start = _end(data, "start", required=True)
        end = _end(data, "end", required=True)
        assert start is not None and end is not None
        style = _style_fields(data)
        author = data.get("author", "")
        layer = data.get("layer", "connectors")
        if not isinstance(author, str) or not isinstance(layer, str):
            raise DocumentError("author/layer must be strings")
        defaults: dict[str, Any] = {
            "route": "straight",
            "color": ck.DEFAULT_COLOR,
            "width": ck.DEFAULT_WIDTH,
            "dash": "solid",
            "head_start": "none",
            "head_end": "arrow",
            "opacity": 1.0,
            "label_size": ck.LABEL_SIZE,
            "label_color": ck.LABEL_COLOR,
            "label_width": ck.LABEL_WIDTH,
        }
        values = {
            name: style[name] if style[name] is not None else defaults[name]
            for name in _STYLE_NAMES
        }
        return cls(
            connector_id=require_str(data, "connector_id"),
            start=start,
            end=end,
            label=style["label"] or "",
            label_blocks=style["label_blocks"],
            author=author,
            layer=layer,
            page_id=page_id,
            **values,
        )

    def apply(self, page: Page) -> None:
        _check_end(page, self.start, self.connector_id, "start")
        _check_end(page, self.end, self.connector_id, "end")
        blocks = parse_blocks(
            list(self.label_blocks) if self.label_blocks is not None else None,
            content=self.label,
        )
        page.add(
            ConnectorObject(
                connector_id=self.connector_id,
                start=self.start,
                end=self.end,
                route=self.route,
                color=self.color,
                width=self.width,
                dash=self.dash,
                head_start=self.head_start,
                head_end=self.head_end,
                opacity=self.opacity,
                label=self.label if self.label else flatten_blocks(blocks),
                label_blocks=blocks,
                label_size=self.label_size,
                label_color=self.label_color,
                label_width=self.label_width,
                author=self.author,
                layer=self.layer,
            )
        )


@register
@dataclass(frozen=True, slots=True)
class SetConnectorEnds:
    """Bind, move or free one end or both; an absent end stays."""

    kind: ClassVar[str] = "set_connector_ends"
    footprint: ClassVar[Footprint] = Footprint(targets=("connector_id",), refs=("start", "end"))

    connector_id: str
    start: ConnectorEnd | None = None
    end: ConnectorEnd | None = None
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "connector_id", require_id("connector_id", self.connector_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        if self.start is None and self.end is None:
            raise DocumentError("set_connector_ends needs start, end or both")

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"op": self.kind, "connector_id": self.connector_id}
        if self.start is not None:
            payload["start"] = self.start.to_dict()
        if self.end is not None:
            payload["end"] = self.end.to_dict()
        payload["page_id"] = self.page_id
        return payload

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> SetConnectorEnds:
        return cls(
            connector_id=require_str(data, "connector_id"),
            start=_end(data, "start", required=False),
            end=_end(data, "end", required=False),
            page_id=page_id,
        )

    def apply(self, page: Page) -> None:
        conn = _connector(page, self.connector_id)
        if self.start is not None:
            _check_end(page, self.start, self.connector_id, "start")
        if self.end is not None:
            _check_end(page, self.end, self.connector_id, "end")
        if self.start is not None:
            conn.start = self.start
        if self.end is not None:
            conn.end = self.end


@register
@dataclass(frozen=True, slots=True)
class SetConnectorStyle:
    """Change the route, the line style or the label; absent fields stay."""

    kind: ClassVar[str] = "set_connector_style"
    footprint: ClassVar[Footprint] = Footprint(targets=("connector_id",))

    connector_id: str
    route: str | None = None
    color: str | None = None
    width: float | None = None
    dash: str | None = None
    head_start: str | None = None
    head_end: str | None = None
    opacity: float | None = None
    label: str | None = None
    label_blocks: tuple[dict[str, Any], ...] | None = None
    label_size: float | None = None
    label_color: str | None = None
    label_width: float | None = None
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "connector_id", require_id("connector_id", self.connector_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        values = [getattr(self, name) for name in _STYLE_NAMES]
        if all(v is None for v in values) and self.label is None and self.label_blocks is None:
            raise DocumentError("set_connector_style needs at least one field")
        if self.route is not None:
            _checked(ck.check_route, self.route)
        if self.dash is not None:
            _checked(ck.check_dash, self.dash)
        for name in ("head_start", "head_end"):
            value = getattr(self, name)
            if value is not None:
                _checked(ck.check_head, name, value)
        for name in ("color", "label_color"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, _checked(ck.check_color, name, value))
        for name in ("width", "label_size", "label_width"):
            value = getattr(self, name)
            if value is not None:
                _checked(ck.check_positive, name, value)
        if self.opacity is not None:
            _checked(ck.check_opacity, self.opacity)
        if self.label is not None and not isinstance(self.label, str):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise DocumentError("label must be a string")
        _validate_blocks(self.label_blocks, self.label or "")

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"op": self.kind, "connector_id": self.connector_id}
        for name in (*_STYLE_NAMES, "label"):
            value = getattr(self, name)
            if value is not None:
                payload[name] = value
        if self.label_blocks is not None:
            payload["label_blocks"] = list(self.label_blocks)
        payload["page_id"] = self.page_id
        return payload

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> SetConnectorStyle:
        style = _style_fields(data)
        return cls(
            connector_id=require_str(data, "connector_id"),
            page_id=page_id,
            label=style["label"],
            label_blocks=style["label_blocks"],
            **{name: style[name] for name in _STYLE_NAMES},
        )

    def apply(self, page: Page) -> None:
        conn = _connector(page, self.connector_id)
        for name in _STYLE_NAMES:
            value = getattr(self, name)
            if value is not None:
                setattr(conn, name, value)
        if self.label is not None or self.label_blocks is not None:
            blocks = parse_blocks(
                list(self.label_blocks) if self.label_blocks is not None else None,
                content=self.label or "",
            )
            conn.label_blocks = blocks
            conn.label = self.label if self.label else flatten_blocks(blocks)


@register
@dataclass(frozen=True, slots=True)
class EraseConnector:
    kind: ClassVar[str] = "erase_connector"
    footprint: ClassVar[Footprint] = Footprint(targets=("connector_id",), erases=True)

    connector_id: str
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "connector_id", require_id("connector_id", self.connector_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))

    def to_dict(self) -> dict[str, Any]:
        return {"op": self.kind, "connector_id": self.connector_id, "page_id": self.page_id}

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> EraseConnector:
        return cls(connector_id=require_str(data, "connector_id"), page_id=page_id)

    def apply(self, page: Page) -> None:
        _connector(page, self.connector_id)
        page.remove(self.connector_id)
