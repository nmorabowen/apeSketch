"""The ``connector`` kind: a line between two ends, each bound to an object or free (spec item 8).

An end is **bound** (``{object_id, side, anchor}``: ``side`` is ``top``,
``right``, ``bottom``, ``left``, ``center`` or ``auto``, ``anchor`` 0..1 along
that side) or **free** (``{x, y}``). The route is ``straight`` or ``elbow``;
the style is ``color``, ``width``, ``dash``, ``head_start``, ``head_end`` and
``opacity`` (the line vocabulary strokes use, ``kinds/_render.py``). An optional
label (rich runs, as a text box's) is wrapped at ``label_width`` by the text
layout, centred on the route's midpoint, on a knock-out of the page background.

**Geometry is derived, never stored.** A bound end's point comes from its
object's current box (``KindSpec.bbox`` of any kind with a box), so moving the
object moves the end with no write to the connector; ``apeSketch.routing`` does
the placing and routing, and the board does the same (``static/kinds/routing.js``).
The connector keeps the page it is on (``KindSpec.attach``) to read those boxes.

**What can be bound:** any object on the same page that has a box: shapes, text,
images, frames (a collapsed one by its title bar) and strokes (their box), but
not a connector (a box derived from another derived box, and loops), and never
the connector itself. Binding to another actor's object is a reference, not an
edit: it needs no ``allow_foreign`` and is not refused by the object's lock.

**Erasing a bound object frees the end** at the point it had just before the
erase (``KindSpec.pin`` / ``release``, around each op that erases it). The connector changes,
so the erasing op names it in its footprint as a *dependent*
(``OpIds.dependents``): a batch based on an earlier revision that edited the
connector, or that edits it after the erase, is stale. It is a consequence of
the erase, not an edit asked for: the connector's lock does not refuse the
erase and an agent needs no ``allow_foreign`` for another actor's connector.
The drawn line does not move when its end is freed (a straight route keeps its
exact geometry; an elbow keeps its end points). The board's undo of the erase
binds the end again (``static/kinds/structure.js`` ``structureOps``).

The pure geometry here needs no fonts; the label's layout imports
``apeSketch.textlayout`` when it runs, never at the top.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, ClassVar, cast

from apeSketch import limits
from apeSketch.kinds._base import (
    BBox,
    KindSpec,
    ObjectKind,
    envelope_dict,
    parse_envelope,
    register_kind,
    spec_of,
)
from apeSketch.kinds._render import (
    DASHES,
    HEADS,
    HeadPart,
    PdfOut,
    SvgOut,
    dash_array,
    end_direction,
    head_parts,
    head_size,
    num,
    rgb,
    svg_color,
    xml_escape,
)
from apeSketch.kinds.text import TextBlock, flatten_blocks, parse_blocks
from apeSketch.routing import ROUTES, SIDES, EndGeom, Routed, midpoint, points_box, route

DEFAULT_COLOR = "#111111"
DEFAULT_WIDTH = 2.0
LABEL_SIZE = 16.0
"""Default label font size, page px."""
LABEL_WIDTH = 200.0
"""Default width a label wraps at (the text box width rule, padding included)."""
LABEL_COLOR = "#111111"
DEFAULT_BACKGROUND = "#f4f0e6"
"""The page background a label's knock-out uses when the connector is on no page."""


# ---------------------------------------------------------------- ends


@dataclass(frozen=True, slots=True)
class ConnectorEnd:
    """One end: bound when ``object_id`` is set (``side``, ``anchor``), else free at ``x, y``."""

    object_id: str | None = None
    side: str = "auto"
    anchor: float = 0.5
    x: float = 0.0
    y: float = 0.0

    @property
    def bound(self) -> bool:
        return self.object_id is not None

    def to_dict(self) -> dict[str, object]:
        if self.object_id is not None:
            return {"object_id": self.object_id, "side": self.side, "anchor": self.anchor}
        return {"x": self.x, "y": self.y}

    @classmethod
    def free(cls, x: float, y: float) -> ConnectorEnd:
        # Inside ±COORD_MAX: a pinned end (an object's anchor) can lie past it, and a
        # load would clamp it, so the saved file would come back different.
        return cls(x=limits.clamp_coord(float(x)), y=limits.clamp_coord(float(y)))


def _finite(name: str, value: object) -> float:
    """A number inside the bound of its field (``apeSketch.limits``): ``DocumentError`` is a
    ``ValueError``, so callers that wrap a ``ValueError`` keep working."""
    return limits.finite(name, value, limits.limit_for(name.rsplit(".", 1)[-1]))


def parse_end(raw: object, what: str = "end") -> ConnectorEnd:
    """An end from its JSON form; ``ValueError`` names what is wrong."""
    if not isinstance(raw, Mapping):
        raise ValueError(f"{what} must be an object: {{object_id, side, anchor}} or {{x, y}}")
    data = cast("Mapping[str, object]", raw)
    object_id = data.get("object_id")
    if object_id is not None:
        if not isinstance(object_id, str) or object_id.strip() == "":
            raise ValueError(f"{what}.object_id must be a non-empty string")
        if "x" in data or "y" in data:
            raise ValueError(f"{what} is bound (object_id) or free (x, y), not both")
        unknown = set(data) - {"object_id", "side", "anchor"}
        if unknown:
            raise ValueError(f"{what} has unknown fields {sorted(unknown)}")
        side = check_side(data.get("side", "auto"))
        anchor = check_anchor(_finite(f"{what}.anchor", data.get("anchor", 0.5)))
        return ConnectorEnd(object_id=object_id.strip(), side=side, anchor=anchor)
    unknown = set(data) - {"x", "y"}
    if unknown:
        raise ValueError(f"{what} has unknown fields {sorted(unknown)}")
    if "x" not in data or "y" not in data:
        raise ValueError(f"{what} needs object_id, or both x and y")
    return ConnectorEnd.free(_finite(f"{what}.x", data["x"]), _finite(f"{what}.y", data["y"]))


# ---------------------------------------------------------------- checks (shared with the ops)


def check_side(value: object) -> str:
    if not isinstance(value, str) or value not in SIDES:
        raise ValueError(f"side must be one of {', '.join(SIDES)}")
    return value


def check_anchor(value: float) -> float:
    if not 0.0 <= value <= 1.0:
        raise ValueError("anchor must be a number from 0 to 1")
    return value


def check_route(value: object) -> str:
    if not isinstance(value, str) or value not in ROUTES:
        raise ValueError(f"route must be one of {', '.join(ROUTES)}")
    return value


def check_dash(value: object) -> str:
    if not isinstance(value, str) or value not in DASHES:
        raise ValueError(f"dash must be one of {', '.join(DASHES)}")
    return value


def check_head(name: str, value: object) -> str:
    if not isinstance(value, str) or value not in HEADS:
        raise ValueError(f"{name} must be one of {', '.join(HEADS)}")
    return value


def check_positive(name: str, value: object) -> float:
    number = _finite(name, value)
    if number <= 0:
        raise ValueError(f"{name} must be a positive number")
    return number


def check_opacity(value: object) -> float:
    number = _finite("opacity", value)
    if not 0.0 <= number <= 1.0:
        raise ValueError("opacity must be a number from 0 to 1")
    return number


def check_color(name: str, value: object) -> str:
    if not isinstance(value, str) or value.strip() == "":
        raise ValueError(f"{name} must be a non-empty colour string")
    return value.strip()


# ---------------------------------------------------------------- the object


@dataclass(slots=True)
class ConnectorObject:
    """A connector on the page: two ends, a route, a line style and an optional label."""

    KIND: ClassVar[ObjectKind] = "connector"

    connector_id: str
    start: ConnectorEnd
    end: ConnectorEnd
    route: str = "straight"
    color: str = DEFAULT_COLOR
    width: float = DEFAULT_WIDTH
    dash: str = "solid"
    head_start: str = "none"
    head_end: str = "arrow"
    opacity: float = 1.0
    label: str = ""
    label_blocks: list[TextBlock] = field(default_factory=list[TextBlock])
    label_size: float = LABEL_SIZE
    label_color: str = LABEL_COLOR
    label_width: float = LABEL_WIDTH
    author: str = ""
    layer: str = "connectors"
    locked: bool = False
    z: int = 0
    group_id: str | None = None
    page: Any = field(default=None, compare=False, repr=False)
    """The page the connector is on (``KindSpec.attach``): where its bound ends are read."""

    def __post_init__(self) -> None:
        if not self.label_blocks:
            self.label_blocks = parse_blocks(None, content=self.label)

    @property
    def id(self) -> str:
        return self.connector_id

    @property
    def kind(self) -> ObjectKind:
        return self.KIND

    def copy(self) -> ConnectorObject:
        """An independent copy (label blocks included); the page is set again where it lands."""
        return replace(self, label_blocks=[block.copy() for block in self.label_blocks])

    def ends(self) -> tuple[tuple[str, ConnectorEnd], ...]:
        return (("start", self.start), ("end", self.end))

    def has_label(self) -> bool:
        """Whether the label holds any visible character."""
        return any(run.text.strip() for block in self.label_blocks for run in block.runs)

    def to_dict(self) -> dict[str, object]:
        return {
            **envelope_dict(self.connector_id, self.KIND, z=self.z, group_id=self.group_id),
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
            "label_blocks": [block.to_dict() for block in self.label_blocks],
            "label_size": self.label_size,
            "label_color": self.label_color,
            "label_width": self.label_width,
            "author": self.author,
            "layer": self.layer,
            "locked": self.locked,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ConnectorObject:
        connector_id, z, group_id = parse_envelope(data, kind=cls.KIND, legacy_key="connector_id")
        start = parse_end(data.get("start"), "start")
        end = parse_end(data.get("end"), "end")
        label = data.get("label", "")
        if not isinstance(label, str):
            raise ValueError("label must be a string")
        blocks = parse_blocks(data.get("label_blocks"), content=label)
        locked = data.get("locked", False)
        if not isinstance(locked, bool):
            raise ValueError("locked must be a bool")
        author = data.get("author", "")
        layer = data.get("layer", "connectors")
        if not isinstance(author, str) or not isinstance(layer, str):
            raise ValueError("author/layer must be strings")
        return cls(
            connector_id=connector_id,
            start=start,
            end=end,
            route=check_route(data.get("route", "straight")),
            color=check_color("color", data.get("color", DEFAULT_COLOR)),
            width=check_positive("width", data.get("width", DEFAULT_WIDTH)),
            dash=check_dash(data.get("dash", "solid")),
            head_start=check_head("head_start", data.get("head_start", "none")),
            head_end=check_head("head_end", data.get("head_end", "arrow")),
            opacity=check_opacity(data.get("opacity", 1.0)),
            label=label if label else flatten_blocks(blocks),
            label_blocks=blocks,
            label_size=check_positive("label_size", data.get("label_size", LABEL_SIZE)),
            label_color=check_color("label_color", data.get("label_color", LABEL_COLOR)),
            label_width=check_positive("label_width", data.get("label_width", LABEL_WIDTH)),
            author=author,
            layer=layer or "connectors",
            locked=locked,
            z=z,
            group_id=group_id,
        )


# ---------------------------------------------------------------- geometry


def bindable(obj: object) -> str | None:
    """Why ``obj`` cannot take a connector end, or ``None`` when it can (it has a box)."""
    if isinstance(obj, ConnectorObject):
        return "a connector cannot be bound to another connector"
    if spec_of(obj).bbox(obj) is None:
        return "it has no box"
    return None


def target_box(conn: ConnectorObject, object_id: str) -> BBox | None:
    """The box of the object an end is bound to; ``None`` when it is gone or has none."""
    page = conn.page
    if page is None:
        return None
    target = page.get(object_id)
    if target is None or isinstance(target, ConnectorObject):
        return None
    return spec_of(target).bbox(target)


def end_geom(conn: ConnectorObject, end: ConnectorEnd) -> EndGeom:
    if end.object_id is None:
        return EndGeom(point=(end.x, end.y))
    box = target_box(conn, end.object_id)
    if box is None:
        return EndGeom()
    return EndGeom(box=box, side=end.side, anchor=end.anchor)


def routed(conn: ConnectorObject) -> Routed:
    """Where the connector runs now, on its page."""
    return route(end_geom(conn, conn.start), end_geom(conn, conn.end), conn.route)


def label_layout(conn: ConnectorObject) -> Any:
    """The label wrapped at ``label_width`` (``textlayout.TextLayout``), or ``None`` without one."""
    if not conn.has_label():
        return None
    from apeSketch.textlayout import layout_blocks

    return layout_blocks(
        conn.label_blocks,
        width=conn.label_width,
        font_size=conn.label_size,
        color=conn.label_color,
    )


def label_box(points: tuple[tuple[float, float], ...], layout: Any) -> BBox | None:
    """The label's box: the text as wrapped (padding included), centred on the route's midpoint."""
    if layout is None:
        return None
    mx, my = midpoint(points)
    w = float(layout.text_width)
    h = float(layout.text_height)
    return BBox(mx - w / 2, my - h / 2, mx + w / 2, my + h / 2)


def line_pad(conn: ConnectorObject) -> float:
    """How far the drawn line reaches past its points: half the width, or a head."""
    pad = conn.width / 2
    if conn.head_start != "none" or conn.head_end != "none":
        pad = max(pad, head_size(conn.width) + conn.width / 2)
    return pad


def connector_bbox(conn: ConnectorObject) -> BBox:
    """The route's points grown by the line (and heads), with the label's box."""
    points = routed(conn).points
    box = points_box(points)
    pad = line_pad(conn)
    out = BBox(box.min_x - pad, box.min_y - pad, box.max_x + pad, box.max_y + pad)
    label = label_box(points, label_layout(conn))
    return out if label is None else out.union(label)


def connector_binds(conn: ConnectorObject) -> tuple[str, ...]:
    return tuple(end.object_id for _, end in conn.ends() if end.object_id is not None)


def connector_attach(conn: ConnectorObject, page: Any) -> None:
    conn.page = page


def connector_pin(conn: ConnectorObject) -> dict[str, tuple[float, float]]:
    """Where each bound end is now (``KindSpec.pin``); empty when no end is bound."""
    if not conn.start.bound and not conn.end.bound:
        return {}
    points = routed(conn).points
    out: dict[str, tuple[float, float]] = {}
    if conn.start.bound:
        out["start"] = points[0]
    if conn.end.bound:
        out["end"] = points[-1]
    return out


def connector_release(conn: ConnectorObject, pinned: Mapping[str, tuple[float, float]]) -> None:
    """Free each end whose object left the page, at its pinned point (``KindSpec.release``)."""
    page = conn.page
    for name, end in conn.ends():
        point = pinned.get(name)
        if point is None or end.object_id is None:
            continue
        if page is not None and page.get(end.object_id) is not None:
            continue
        setattr(conn, name, ConnectorEnd.free(*point))


def move_connector(conn: ConnectorObject, dx: float, dy: float) -> None:
    """The generic ``move``: free ends shift; bound ends follow their objects."""
    for name, end in conn.ends():
        if end.object_id is None:
            setattr(conn, name, ConnectorEnd.free(end.x + dx, end.y + dy))


# ---------------------------------------------------------------- layout


def layout_entry(conn: ConnectorObject) -> dict[str, object]:
    """The connector's entry in the snapshot ``layout`` map: its route and label as placed."""
    result = routed(conn)
    layout = label_layout(conn)
    label = label_box(result.points, layout)
    entry: dict[str, object] = {
        "bbox": connector_bbox(conn).to_dict(),
        "points": [[x, y] for x, y in result.points],
        "start_side": result.start_side,
        "end_side": result.end_side,
        "label": None if label is None else label.to_dict(),
        "lines": 0 if layout is None else len(layout.lines),
    }
    if layout is not None and layout.missing:
        entry["missing"] = [f"U+{ord(ch):04X}" for ch in layout.missing]
    return entry


def label_lines(conn: ConnectorObject, points: tuple[tuple[float, float], ...]) -> list[Any]:
    """The label's lines as drawn (``textlayout.DrawnLine``), centred in its box."""
    layout = label_layout(conn)
    box = label_box(points, layout)
    if layout is None or box is None:
        return []
    from apeSketch.textlayout import label_draw_lines

    return label_draw_lines(
        layout,
        left=box.min_x,
        top=box.min_y,
        width=box.width,
        box_size=conn.label_size,
        color=conn.label_color,
    )


def _background(conn: ConnectorObject) -> str:
    page = conn.page
    background: object = getattr(page, "background", None) if page is not None else None
    return background if isinstance(background, str) else DEFAULT_BACKGROUND


# ---------------------------------------------------------------- drawing


def _heads(conn: ConnectorObject, points: tuple[tuple[float, float], ...]) -> list[HeadPart]:
    out: list[HeadPart] = []
    pts = list(points)
    for name, at_start in ((conn.head_start, True), (conn.head_end, False)):
        end = end_direction(pts, at_start)
        if name != "none" and end is not None:
            out.extend(head_parts(name, *end, conn.width))
    return out


def connector_svg(conn: ConnectorObject, out: SvgOut) -> None:
    """The line (dash, round caps), its heads, then the label on its knock-out."""
    result = routed(conn)
    points = result.points
    cid = xml_escape(conn.connector_id)
    color = svg_color(conn.color)
    alpha = f' stroke-opacity="{num(conn.opacity)}"' if conn.opacity < 1.0 else ""
    fill_alpha = f' fill-opacity="{num(conn.opacity)}"' if conn.opacity < 1.0 else ""
    parts = [f'<g data-connector-id="{cid}">']
    d = " ".join(f"{'M' if i == 0 else 'L'}{num(x)},{num(y)}" for i, (x, y) in enumerate(points))
    dashes = dash_array(conn.dash, conn.width)
    dash = f' stroke-dasharray="{" ".join(num(v) for v in dashes)}"' if dashes else ""
    parts.append(
        f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{num(conn.width)}"'
        f' stroke-linecap="round" stroke-linejoin="round"{dash}{alpha}/>'
    )
    for part in _heads(conn, points):
        if part.shape == "circle":
            cx, cy = part.points[0]
            parts.append(
                f'<circle data-part="head" cx="{num(cx)}" cy="{num(cy)}" r="{num(part.r)}"'
                f' fill="{color}" stroke="none"{fill_alpha}/>'
            )
            continue
        pts = " ".join(f"{num(x)},{num(y)}" for x, y in part.points)
        if part.shape == "filled":
            parts.append(
                f'<polygon data-part="head" points="{pts}" fill="{color}" stroke="{color}"'
                f' stroke-width="{num(conn.width * 0.5)}" stroke-linejoin="round"'
                f"{alpha}{fill_alpha}/>"
            )
        else:
            parts.append(
                f'<polyline data-part="head" points="{pts}" fill="none" stroke="{color}"'
                f' stroke-width="{num(conn.width)}" stroke-linecap="round"'
                f' stroke-linejoin="round"{alpha}/>'
            )
    layout = label_layout(conn)
    box = label_box(points, layout)
    if box is not None:
        from apeSketch.kinds.text import lines_svg

        parts.append(
            f'<rect data-part="label" x="{num(box.min_x)}" y="{num(box.min_y)}"'
            f' width="{num(box.width)}" height="{num(box.height)}"'
            f' fill="{svg_color(_background(conn))}" stroke="none"/>'
        )
        parts.extend(lines_svg(label_lines(conn, points), out))
    parts.append("</g>")
    out.parts.extend(parts)


def connector_pdf(conn: ConnectorObject, out: PdfOut) -> None:
    from apeSketch.kinds.text import lines_pdf

    pdf = out.pdf
    points = routed(conn).points
    pdf.saveState()
    pdf.setStrokeColorRGB(*rgb(conn.color))
    pdf.setFillColorRGB(*rgb(conn.color))
    pdf.setStrokeAlpha(conn.opacity)
    pdf.setFillAlpha(conn.opacity)
    pdf.setLineWidth(conn.width)
    pdf.setLineCap(1)
    pdf.setLineJoin(1)
    dashes = dash_array(conn.dash, conn.width)
    if dashes:
        pdf.setDash(list(dashes), 0)
    path = pdf.beginPath()
    path.moveTo(*points[0])
    for point in points[1:]:
        path.lineTo(*point)
    pdf.drawPath(path, stroke=1, fill=0)
    pdf.setDash([], 0)
    for part in _heads(conn, points):
        if part.shape == "circle":
            cx, cy = part.points[0]
            pdf.circle(cx, cy, part.r, stroke=0, fill=1)
            continue
        filled = part.shape == "filled"
        pdf.setLineWidth(conn.width * 0.5 if filled else conn.width)
        head = pdf.beginPath()
        head.moveTo(*part.points[0])
        for point in part.points[1:]:
            head.lineTo(*point)
        if filled:
            head.close()
        pdf.drawPath(head, stroke=1, fill=1 if filled else 0)
    pdf.restoreState()
    lines = label_lines(conn, points)
    box = label_box(points, label_layout(conn))
    if lines and box is not None:
        pdf.saveState()
        pdf.setFillColorRGB(*rgb(_background(conn)))
        pdf.rect(box.min_x, box.min_y, box.width, box.height, stroke=0, fill=1)
        lines_pdf(lines, pdf)
        pdf.restoreState()


# ---------------------------------------------------------------- agents


def connector_summary(conn: ConnectorObject, layout: Mapping[str, Any]) -> dict[str, Any]:
    """Its ends as stored, style and label, and where it runs now (the layout's points)."""
    return {
        "start": conn.start.to_dict(),
        "end": conn.end.to_dict(),
        "route": conn.route,
        "color": conn.color,
        "width": conn.width,
        "dash": conn.dash,
        "head_start": conn.head_start,
        "head_end": conn.head_end,
        "opacity": conn.opacity,
        "label": conn.label,
        "points": layout.get("points"),
        "start_side": layout.get("start_side"),
        "end_side": layout.get("end_side"),
        "label_box": layout.get("label"),
    }


def connector_label(conn: ConnectorObject) -> str:
    return conn.label


CONNECTOR = register_kind(
    KindSpec(
        name=ConnectorObject.KIND,
        cls=ConnectorObject,
        collection="connectors",
        id_field="connector_id",
        from_dict=ConnectorObject.from_dict,
        bbox=connector_bbox,
        svg=connector_svg,
        pdf=connector_pdf,
        summary=connector_summary,
        search_text=connector_label,
        layout=layout_entry,
        move=move_connector,
        attach=connector_attach,
        binds=connector_binds,
        pin=connector_pin,
        release=connector_release,
    )
)
