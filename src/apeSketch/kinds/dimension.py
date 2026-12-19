"""The ``dimension`` kind: a length measured between two points, as on a drawing (spec item 18).

Each point is **bound** to an object (``{object_id, u, v}``: the point at
fractions ``u``, left to right, and ``v``, top to bottom, of the object's box,
both 0..1) or **free** (``{x, y}``). A bound point follows its object: moving
or resizing a plan, a shape or a table moves the point with no write to the
dimension, exactly as a connector's bound end does (``kinds/connector.py``),
and through the same machinery (``KindSpec.attach`` / ``binds`` / ``pin`` /
``release``, ``Footprint.refs``, the board's ``pinErased``). **Erasing a bound
object frees the point** where it was drawn. Any object with a box can take a
point except a connector, a scale or a dimension.

``offset`` (px, signed) puts the dimension line off the measured segment
(``measure.py``: positive is above a dimension drawn left to right); ``style``
ends it with ``arrow``\\s, architectural ``tick``\\s or ``dot``\\s; ``text``
overrides the measured text (``<>`` in it stands for the measurement);
``units`` (``auto``: the scale's) and ``precision`` (``null``: the scale's)
say how the length is shown.

**Which scale governs** (first that applies):

1. ``scale_id``, when the dimension names a scale on its page;
2. the scale bound to the image a point is bound to (the start's first);
3. the scale bound to the topmost image whose box holds both points (a
   dimension drawn over a plan with free points, or bound to a shape on it);
4. the page scale: a scale bound to no image (the lowest, if there are several);
5. none: the length is shown in page px.

Naming a scale (``scale_id``) binds the dimension to it as to a point's
object: erasing the scale drops the name. The length text is derived, never
stored: it changes when a bound object moves or is resized, when a scale
changes, and when another scale starts to govern.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, ClassVar, cast

from apeSketch import limits, measure
from apeSketch.kinds._base import (
    BBox,
    KindSpec,
    ObjectKind,
    envelope_dict,
    parse_envelope,
    register_kind,
    spec_of,
)
from apeSketch.kinds._render import PdfOut, SvgOut, num, rgb, svg_color, xml_escape
from apeSketch.kinds.scale import ScaleObject, check_precision, check_units, text_line, text_width
from apeSketch.kinds.scale import factors as scale_factors

Point = tuple[float, float]

DEFAULT_COLOR = "#111111"
DEFAULT_WIDTH = 1.25
TEXT_SIZE = 14.0
UNBINDABLE_KINDS = ("connector", "scale", "dimension")


# ---------------------------------------------------------------- points


@dataclass(frozen=True, slots=True)
class DimEnd:
    """One point: bound when ``object_id`` is set (``u``, ``v``), else free at ``x, y``."""

    object_id: str | None = None
    u: float = 0.5
    v: float = 0.5
    x: float = 0.0
    y: float = 0.0

    @property
    def bound(self) -> bool:
        return self.object_id is not None

    def to_dict(self) -> dict[str, object]:
        if self.object_id is not None:
            return {"object_id": self.object_id, "u": self.u, "v": self.v}
        return {"x": self.x, "y": self.y}

    @classmethod
    def free(cls, x: float, y: float) -> DimEnd:
        # Inside ±COORD_MAX: a pinned end (an object's anchor) can lie past it, and a
        # load would clamp it, so the saved file would come back different.
        return cls(x=limits.clamp_coord(float(x)), y=limits.clamp_coord(float(y)))


def _fraction(name: str, value: object) -> float:
    number = limits.finite(name, value)
    if not 0.0 <= number <= 1.0:
        raise ValueError(f"{name} must be a number from 0 to 1")
    return number


def parse_end(raw: object, what: str = "start") -> DimEnd:
    """A point from its JSON form; ``ValueError`` names what is wrong."""
    if not isinstance(raw, Mapping):
        raise ValueError(f"{what} must be an object: {{object_id, u, v}} or {{x, y}}")
    data = cast("Mapping[str, object]", raw)
    object_id = data.get("object_id")
    if object_id is not None:
        if not isinstance(object_id, str) or object_id.strip() == "":
            raise ValueError(f"{what}.object_id must be a non-empty string")
        unknown = set(data) - {"object_id", "u", "v"}
        if unknown:
            raise ValueError(f"{what} is bound (object_id, u, v); unknown fields {sorted(unknown)}")
        return DimEnd(
            object_id=object_id.strip(),
            u=_fraction(f"{what}.u", data.get("u", 0.5)),
            v=_fraction(f"{what}.v", data.get("v", 0.5)),
        )
    unknown = set(data) - {"x", "y"}
    if unknown:
        raise ValueError(f"{what} has unknown fields {sorted(unknown)}")
    if "x" not in data or "y" not in data:
        raise ValueError(f"{what} needs object_id, or both x and y")
    return DimEnd.free(limits.coord(f"{what}.x", data["x"]), limits.coord(f"{what}.y", data["y"]))


# ---------------------------------------------------------------- checks (shared with the ops)


def check_style(value: object) -> str:
    if not isinstance(value, str) or value not in measure.STYLES:
        raise ValueError(f"style must be one of {', '.join(measure.STYLES)}")
    return value


def check_color(value: object, name: str = "color") -> str:
    if not isinstance(value, str) or value.strip() == "":
        raise ValueError(f"{name} must be a non-empty colour string")
    return value.strip()


def check_positive(name: str, value: object) -> float:
    number = limits.field(name, value)
    if number <= 0:
        raise ValueError(f"{name} must be a positive number")
    return number


def check_text(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("text must be a string")
    if len(value) > 200:
        raise ValueError("text must be at most 200 characters")
    return value


# ---------------------------------------------------------------- the object


@dataclass(slots=True)
class DimensionObject:
    """A dimension on the page: two points, an offset, how it is shown."""

    KIND: ClassVar[ObjectKind] = "dimension"

    dimension_id: str
    start: DimEnd
    end: DimEnd
    offset: float = 0.0
    text: str = ""
    units: str = "auto"
    precision: int | None = None
    style: str = "arrow"
    color: str = DEFAULT_COLOR
    width: float = DEFAULT_WIDTH
    text_size: float = TEXT_SIZE
    scale_id: str | None = None
    author: str = ""
    layer: str = "dimensions"
    locked: bool = False
    z: int = 0
    group_id: str | None = None
    page: Any = field(default=None, compare=False, repr=False)
    """The page the dimension is on (``KindSpec.attach``): where its points and scale are read."""

    @property
    def id(self) -> str:
        return self.dimension_id

    @property
    def kind(self) -> ObjectKind:
        return self.KIND

    def copy(self) -> DimensionObject:
        return replace(self)

    def ends(self) -> tuple[tuple[str, DimEnd], ...]:
        return (("start", self.start), ("end", self.end))

    def to_dict(self) -> dict[str, object]:
        return {
            **envelope_dict(self.dimension_id, self.KIND, z=self.z, group_id=self.group_id),
            "dimension_id": self.dimension_id,
            "start": self.start.to_dict(),
            "end": self.end.to_dict(),
            "offset": self.offset,
            "text": self.text,
            "units": self.units,
            "precision": self.precision,
            "style": self.style,
            "color": self.color,
            "width": self.width,
            "text_size": self.text_size,
            "scale_id": self.scale_id,
            "author": self.author,
            "layer": self.layer,
            "locked": self.locked,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> DimensionObject:
        dimension_id, z, group_id = parse_envelope(data, kind=cls.KIND, legacy_key="dimension_id")
        precision = data.get("precision")
        scale_id = data.get("scale_id")
        if scale_id is not None and (not isinstance(scale_id, str) or scale_id == ""):
            raise ValueError("scale_id must be null or a non-empty string")
        locked = data.get("locked", False)
        author = data.get("author", "")
        layer = data.get("layer", "dimensions")
        if not isinstance(locked, bool):
            raise ValueError("locked must be a bool")
        if not isinstance(author, str) or not isinstance(layer, str):
            raise ValueError("author/layer must be strings")
        return cls(
            dimension_id=dimension_id,
            start=parse_end(data.get("start"), "start"),
            end=parse_end(data.get("end"), "end"),
            offset=limits.field("offset", data.get("offset", 0.0)),
            text=check_text(data.get("text", "")),
            units=check_units(data.get("units", "auto"), auto=True),
            precision=None if precision is None else check_precision(precision),
            style=check_style(data.get("style", "arrow")),
            color=check_color(data.get("color", DEFAULT_COLOR)),
            width=check_positive("width", data.get("width", DEFAULT_WIDTH)),
            text_size=check_positive("text_size", data.get("text_size", TEXT_SIZE)),
            scale_id=scale_id,
            author=author,
            layer=layer or "dimensions",
            locked=locked,
            z=z,
            group_id=group_id,
        )


# ---------------------------------------------------------------- where it is


def bindable(obj: object) -> str | None:
    """Why ``obj`` cannot take a dimension's point, or ``None`` when it can."""
    kind = spec_of(obj).name
    if kind in UNBINDABLE_KINDS:
        return f"a dimension's point cannot be bound to a {kind}"
    if spec_of(obj).bbox(obj) is None:
        return "it has no box"
    return None


def target_box(dim: DimensionObject, object_id: str) -> BBox | None:
    """The box of the object a point is bound to; ``None`` when it is gone or cannot be."""
    page = dim.page
    if page is None:
        return None
    target = page.get(object_id)
    if target is None or spec_of(target).name in UNBINDABLE_KINDS:
        return None
    return spec_of(target).bbox(target)


def end_point(dim: DimensionObject, end: DimEnd) -> Point | None:
    if end.object_id is None:
        return (end.x, end.y)
    box = target_box(dim, end.object_id)
    return None if box is None else measure.box_point(box, end.u, end.v)


def points(dim: DimensionObject) -> tuple[Point, Point]:
    """Both points on the page now. A point bound to a missing object sits on the other one
    (at ``(0, 0)`` when both are), as a connector's end does."""
    p1 = end_point(dim, dim.start)
    p2 = end_point(dim, dim.end)
    if p1 is None:
        p1 = p2 if p2 is not None else (0.0, 0.0)
    if p2 is None:
        p2 = p1
    return p1, p2


def _scales(page: Any) -> dict[str, ScaleObject]:
    return cast("dict[str, ScaleObject]", page.by_kind.get(ScaleObject.KIND, {}))


def _inside(box: BBox, p: Point) -> bool:
    return box.min_x <= p[0] <= box.max_x and box.min_y <= p[1] <= box.max_y


def image_scales(page: Any) -> dict[str, ScaleObject]:
    """The scale of each image that has one (the lowest, should one have two).

    A scale whose ``image_id`` names no image now (it is gone, or the id is
    another kind of object's since) measures nothing, as on the board
    (``scale.js`` ``boundImage``).
    """
    out: dict[str, ScaleObject] = {}
    for scale in _scales(page).values():
        if scale.image_id is None:
            continue
        if getattr(page.get(scale.image_id), "kind", None) != "image":
            continue
        held = out.get(scale.image_id)
        if held is None or scale.z < held.z:
            out[scale.image_id] = scale
    return out


def page_scale(page: Any) -> ScaleObject | None:
    """The page's own scale: the lowest scale bound to no image."""
    found: ScaleObject | None = None
    for scale in _scales(page).values():
        if scale.image_id is None and (found is None or scale.z < found.z):
            found = scale
    return found


def governing_scale(dim: DimensionObject) -> ScaleObject | None:
    """The scale that measures ``dim`` (the module's rule), or ``None``."""
    page = dim.page
    if page is None:
        return None
    scales = _scales(page)
    if not scales:
        return None
    if dim.scale_id is not None:
        named = scales.get(dim.scale_id)
        if named is not None:
            return named
    by_image = image_scales(page)
    for _, end in dim.ends():
        if end.object_id is not None and end.object_id in by_image:
            return by_image[end.object_id]
    if by_image:
        p1, p2 = points(dim)
        best: ScaleObject | None = None
        best_z = -1
        for image_id, scale in by_image.items():
            image = page.get(image_id)
            box = spec_of(image).bbox(image)
            if box is None or not (_inside(box, p1) and _inside(box, p2)):
                continue
            if best is None or image.z > best_z:
                best = scale
                best_z = image.z
        if best is not None:
            return best
    return page_scale(page)


@dataclass(frozen=True, slots=True)
class Measured:
    """A dimension measured now: its points, length, what it shows and how."""

    p1: Point
    p2: Point
    px: float
    metres: float | None
    measured: str
    text: str
    scale_id: str | None
    units: str
    precision: int


def measured(dim: DimensionObject) -> Measured:
    p1, p2 = points(dim)
    scale = governing_scale(dim)
    if scale is None:
        units = "px"
        precision = dim.precision if dim.precision is not None else 0
        found = None
    else:
        units = dim.units if dim.units != "auto" else scale.units
        precision = dim.precision if dim.precision is not None else scale.precision
        found = scale_factors(scale)
    metres, text = measure.measured_text(p1, p2, found, units, precision)
    return Measured(
        p1=p1,
        p2=p2,
        px=measure.page_length(p1, p2),
        metres=metres,
        measured=text,
        text=measure.shown_text(dim.text, text),
        scale_id=None if scale is None else scale.scale_id,
        units=units,
        precision=precision,
    )


def shown(dim: DimensionObject) -> str:
    """The text the dimension shows now (the board draws the same)."""
    return measured(dim).text


# ---------------------------------------------------------------- drawing


def _ends(dim: DimensionObject, geom: measure.DimGeom) -> list[tuple[str, list[Point], float]]:
    """The two end marks: ``(shape, points, r)``, shape ``polygon``, ``line`` or ``circle``."""
    size = measure.end_size(dim.width)
    out: list[tuple[str, list[Point], float]] = []
    for tip, sign in ((geom.a, 1.0), (geom.b, -1.0)):
        if dim.style == "arrow":
            bx = tip[0] + sign * size * geom.ux
            by = tip[1] + sign * size * geom.uy
            half = size * 0.35
            out.append(
                (
                    "polygon",
                    [
                        tip,
                        (bx + half * geom.nx, by + half * geom.ny),
                        (bx - half * geom.nx, by - half * geom.ny),
                    ],
                    0.0,
                )
            )
        elif dim.style == "tick":
            k = size / 2 / math.sqrt(2.0)
            tx = (geom.ux + geom.nx) * k
            ty = (geom.uy + geom.ny) * k
            out.append(("line", [(tip[0] - tx, tip[1] - ty), (tip[0] + tx, tip[1] + ty)], 0.0))
        else:
            out.append(("circle", [tip], size / 3))
    return out


def _layout(dim: DimensionObject) -> tuple[Measured, measure.DimGeom, float]:
    found = measured(dim)
    geom = measure.dimension_geometry(found.p1, found.p2, dim.offset)
    return found, geom, text_width(found.text, dim.text_size) if found.text else 0.0


def dimension_bbox(dim: DimensionObject) -> BBox:
    """The measured points, the lines and marks, and the text's turned box."""
    found, geom, width = _layout(dim)
    pts: list[Point] = [found.p1, found.p2, geom.a, geom.b]
    for line in geom.ext:
        pts.extend(line)
    if width > 0:
        pts.extend(measure.text_corners(geom, width, dim.text_size))
    pad = measure.end_size(dim.width) / 2 + dim.width
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return BBox(min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)


def _degrees(geom: measure.DimGeom) -> float:
    return geom.angle * 180.0 / math.pi


def dimension_svg(dim: DimensionObject, out: SvgOut) -> None:
    from apeSketch.kinds.text import lines_svg

    found, geom, width = _layout(dim)
    did = xml_escape(dim.dimension_id)
    color = svg_color(dim.color)
    d = " ".join(
        f"M{num(p[0])},{num(p[1])} L{num(q[0])},{num(q[1])}"
        for p, q in (*geom.ext, (geom.a, geom.b))
    )
    parts = [
        f'<g data-dimension-id="{did}">',
        f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{num(dim.width)}"'
        ' stroke-linecap="butt"/>',
    ]
    for shape, pts, r in _ends(dim, geom):
        if shape == "polygon":
            ring = " ".join(f"{num(x)},{num(y)}" for x, y in pts)
            parts.append(f'<polygon data-part="end" points="{ring}" fill="{color}" stroke="none"/>')
        elif shape == "line":
            (x1, y1), (x2, y2) = pts
            parts.append(
                f'<path data-part="end" d="M{num(x1)},{num(y1)} L{num(x2)},{num(y2)}"'
                f' stroke="{color}" stroke-width="{num(dim.width * 1.5)}" fill="none"/>'
            )
        else:
            parts.append(
                f'<circle data-part="end" cx="{num(pts[0][0])}" cy="{num(pts[0][1])}"'
                f' r="{num(r)}" fill="{color}" stroke="none"/>'
            )
    if width > 0:
        mx, my = geom.mid
        top = my - measure.TEXT_GAP
        line = text_line(found.text, mx - width / 2, top, dim.text_size, dim.color)
        parts.append(
            f'<g data-part="text" transform="rotate({num(_degrees(geom))} {num(mx)} {num(my)})">'
        )
        parts.extend(lines_svg([line], out))
        parts.append("</g>")
    parts.append("</g>")
    out.parts.extend(parts)


def dimension_pdf(dim: DimensionObject, out: PdfOut) -> None:
    from apeSketch.kinds.text import lines_pdf

    found, geom, width = _layout(dim)
    pdf = out.pdf
    pdf.saveState()
    pdf.setStrokeColorRGB(*rgb(dim.color))
    pdf.setFillColorRGB(*rgb(dim.color))
    pdf.setLineWidth(dim.width)
    for p, q in (*geom.ext, (geom.a, geom.b)):
        pdf.line(p[0], p[1], q[0], q[1])
    for shape, pts, r in _ends(dim, geom):
        if shape == "polygon":
            path = pdf.beginPath()
            path.moveTo(*pts[0])
            for point in pts[1:]:
                path.lineTo(*point)
            path.close()
            pdf.drawPath(path, stroke=0, fill=1)
        elif shape == "line":
            pdf.setLineWidth(dim.width * 1.5)
            pdf.line(pts[0][0], pts[0][1], pts[1][0], pts[1][1])
            pdf.setLineWidth(dim.width)
        else:
            pdf.circle(pts[0][0], pts[0][1], r, stroke=0, fill=1)
    if width > 0:
        pdf.translate(*geom.mid)
        pdf.rotate(_degrees(geom))
        line = text_line(found.text, -width / 2, -measure.TEXT_GAP, dim.text_size, dim.color)
        lines_pdf([line], pdf)
    pdf.restoreState()


# ---------------------------------------------------------------- bindings


def dimension_attach(dim: DimensionObject, page: Any) -> None:
    dim.page = page


def dimension_binds(dim: DimensionObject) -> tuple[str, ...]:
    out = [end.object_id for _, end in dim.ends() if end.object_id is not None]
    if dim.scale_id is not None:
        out.append(dim.scale_id)
    return tuple(out)


def dimension_pin(dim: DimensionObject) -> dict[str, Any]:
    """Where each bound point is now, and the scale it names (``KindSpec.pin``)."""
    if not dim.start.bound and not dim.end.bound and dim.scale_id is None:
        return {}
    p1, p2 = points(dim)
    out: dict[str, Any] = {}
    if dim.start.bound:
        out["start"] = p1
    if dim.end.bound:
        out["end"] = p2
    if dim.scale_id is not None:
        out["scale_id"] = dim.scale_id
    return out


def dimension_release(dim: DimensionObject, pinned: Mapping[str, Any]) -> None:
    """Free each point whose object left the page at its pinned point; drop a gone scale."""
    page = dim.page
    for name, end in dim.ends():
        point = pinned.get(name)
        if point is None or end.object_id is None:
            continue
        if page is not None and page.get(end.object_id) is not None:
            continue
        setattr(dim, name, DimEnd.free(*point))
    if pinned.get("scale_id") is not None and dim.scale_id is not None:
        if page is None or page.get(dim.scale_id) is None:
            dim.scale_id = None


def move_dimension(dim: DimensionObject, dx: float, dy: float) -> None:
    """The generic ``move``: free points shift; bound points follow their objects."""
    for name, end in dim.ends():
        if end.object_id is None:
            setattr(dim, name, DimEnd.free(end.x + dx, end.y + dy))


# ---------------------------------------------------------------- agents


def dimension_summary(dim: DimensionObject, layout: Mapping[str, Any]) -> dict[str, Any]:
    """The points as stored and as placed now, the length and the text it shows."""
    found = measured(dim)
    return {
        "start": dim.start.to_dict(),
        "end": dim.end.to_dict(),
        "points": [list(found.p1), list(found.p2)],
        "length_px": found.px,
        "length_m": found.metres,
        "text": found.text,
        "measured_text": found.measured,
        "text_override": dim.text,
        "scale_id": found.scale_id,
        "named_scale_id": dim.scale_id,
        "units": found.units,
        "precision": found.precision,
        "offset": dim.offset,
        "style": dim.style,
    }


DIMENSION = register_kind(
    KindSpec(
        name=DimensionObject.KIND,
        cls=DimensionObject,
        collection="dimensions",
        id_field="dimension_id",
        from_dict=DimensionObject.from_dict,
        bbox=dimension_bbox,
        svg=dimension_svg,
        pdf=dimension_pdf,
        summary=dimension_summary,
        search_text=shown,
        move=move_dimension,
        attach=dimension_attach,
        binds=dimension_binds,
        pin=dimension_pin,
        release=dimension_release,
    )
)
