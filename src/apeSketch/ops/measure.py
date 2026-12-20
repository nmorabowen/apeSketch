"""Scale and dimension ops (spec item 18): ``add_scale``, ``set_scale``, ``add_dimension``,
``set_dimension``.

Each changes one page and carries its own ``apply(page)``. Erasing, moving,
locking, grouping and restacking a scale or a dimension go through the generic
ops (``ops/structure.py``).

**Scales** (``kinds/scale.py``). The ops take positions on the page (``x``,
``y``, ``ref_points``) and the scale stores them in its frame. ``px_per_m`` may
be left out when ``ref_points`` and ``ref_length`` are given: it is then the
reference line's length in px over ``ref_length`` (a person drew a line of
known length); when all three are given ``px_per_m`` wins. ``image_id`` binds
the scale to an image (``null`` in ``set_scale`` unbinds it), which must be an
image on the page with no other scale. Binding, rebinding or unbinding keeps
the scale's current value (pulled into the range a scale stores); setting
``px_per_m`` on a bound scale sets it at the image's current size, or, with
``ref_width`` and ``ref_height`` (both, and only with ``px_per_m``), at that
size: the scale's exact state, as the board's undo puts it back.

**Dimensions** (``kinds/dimension.py``). A bound point names its object in
``start`` / ``end`` and ``scale_id`` names a scale (``Footprint.refs``:
``"$<k>"`` there is what op ``k`` of the batch made, and binding to another
actor's object needs no ``allow_foreign``). The object must be on the page,
have a box, and not be a connector, scale or dimension; ``scale_id`` must be a
scale on the page. ``set_dimension`` with ``precision`` or ``scale_id``
``null`` goes back to the scale's precision / the rule's scale.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, ClassVar, Final

from apeSketch import limits, measure
from apeSketch.errors import DocumentError
from apeSketch.kinds import dimension as dk
from apeSketch.kinds import scale as sk
from apeSketch.kinds.dimension import DimEnd, DimensionObject
from apeSketch.kinds.image import ImageObject
from apeSketch.kinds.scale import ScaleObject
from apeSketch.ops._base import Footprint, register, require_id, require_str
from apeSketch.types import Page

Point = tuple[float, float]
RefPoints = tuple[Point, Point]


class _Unset:
    """Marks a field the op leaves alone (``None`` there means "clear it")."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "UNSET"


UNSET: Final = _Unset()

BAR_BELOW = 8.0
"""A new bound scale's bar sits this far below its image's bottom left, px."""
BAR_DEFAULT: Point = (40.0, 40.0)
"""A new page scale's bar, with no position and no reference line."""


def _checked(check: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """``check(*args)``, its ``ValueError`` as a ``DocumentError``."""
    try:
        return check(*args, **kwargs)
    except ValueError as exc:
        raise DocumentError(str(exc)) from exc


def _opt_number(data: dict[str, Any], key: str) -> float | None:
    value = data.get(key)
    return None if value is None else limits.field(key, value)


def _opt_id(name: str, value: object) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise DocumentError(f"{name} must be a string or null")
    return require_id(name, value)


def _ref_points(value: object) -> RefPoints | None:
    return _checked(sk.parse_ref_points, value)


def _ref_points_list(points: RefPoints | None) -> list[list[float]] | None:
    return None if points is None else [list(points[0]), list(points[1])]


def _derived_px_per_m(points: RefPoints | None, length: float | None) -> float | None:
    if points is None or length is None:
        return None
    px = measure.page_length(points[0], points[1])
    if px <= 0:
        raise DocumentError("ref_points must be two different points")
    return _checked(sk.check_px_per_m, px / length)


# ---------------------------------------------------------------- page lookups


def _image(page: Page, image_id: str) -> ImageObject:
    found = page.get(image_id)
    if found is None:
        raise DocumentError(f"unknown object {image_id!r} on page {page.page_id!r}")
    if not isinstance(found, ImageObject):
        raise DocumentError(f"a scale binds to an image; {image_id!r} is a {found.kind}")
    return found


def _one_scale_per_image(page: Page, image_id: str, scale_id: str) -> None:
    for other in page.scales.values():
        if other.image_id == image_id and other.scale_id != scale_id:
            raise DocumentError(
                f"image {image_id!r} already has scale {other.scale_id!r} "
                "(set_scale it, or erase it first)"
            )


def _scale(page: Page, scale_id: str) -> ScaleObject:
    found = page.scales.get(scale_id)
    if found is None:
        raise DocumentError(f"unknown scale {scale_id!r}")
    return found


def _dimension(page: Page, dimension_id: str) -> DimensionObject:
    found = page.dimensions.get(dimension_id)
    if found is None:
        raise DocumentError(f"unknown dimension {dimension_id!r}")
    return found


def _check_end(page: Page, end: DimEnd, what: str) -> None:
    """Refuse a bound point whose object is missing, boxless, or cannot take a point."""
    if end.object_id is None:
        return
    target = page.get(end.object_id)
    if target is None:
        raise DocumentError(f"{what}: unknown object {end.object_id!r} on page {page.page_id!r}")
    why = dk.bindable(target)
    if why is not None:
        raise DocumentError(f"{what}: cannot bind to {target.kind} {end.object_id!r}: {why}")


def _check_scale_ref(page: Page, scale_id: str | None) -> None:
    if scale_id is not None and scale_id not in page.scales:
        raise DocumentError(f"scale_id: unknown scale {scale_id!r} on page {page.page_id!r}")


def _end(data: dict[str, Any], key: str, *, required: bool) -> DimEnd | None:
    if key not in data or data[key] is None:
        if required:
            raise DocumentError(f"{key} is required: {{object_id, u?, v?}} or {{x, y}}")
        return None
    return _checked(dk.parse_end, data[key], key)


# ---------------------------------------------------------------- scales


@register
@dataclass(frozen=True, slots=True)
class AddScale:
    """Place a drawing scale (on top of the z-order); see the module for its fields."""

    kind: ClassVar[str] = "add_scale"
    footprint: ClassVar[Footprint] = Footprint(creates="scale_id", refs=("image_id",))

    scale_id: str
    px_per_m: float | None = None
    image_id: str | None = None
    x: float | None = None
    y: float | None = None
    ref_points: RefPoints | None = None
    ref_length: float | None = None
    units: str = "m"
    precision: int = measure.DEFAULT_PRECISION
    bar: bool = True
    author: str = ""
    layer: str = "scales"
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "scale_id", require_id("scale_id", self.scale_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        object.__setattr__(self, "image_id", _opt_id("image_id", self.image_id))
        object.__setattr__(self, "layer", self.layer.strip() or "scales")
        for name in ("x", "y"):
            value = getattr(self, name)
            if value is not None:
                limits.coord(name, value)
        if self.ref_length is not None:
            _checked(sk.check_length, self.ref_length)
        _checked(sk.check_units, self.units)
        _checked(sk.check_precision, self.precision)
        if not isinstance(self.bar, bool):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise DocumentError("bar must be a bool")
        if self.px_per_m is None:
            derived = _derived_px_per_m(self.ref_points, self.ref_length)
            if derived is None:
                raise DocumentError(
                    "add_scale needs px_per_m, or ref_points and ref_length to derive it"
                )
            object.__setattr__(self, "px_per_m", derived)
        else:
            _checked(sk.check_px_per_m, self.px_per_m)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "op": self.kind,
            "scale_id": self.scale_id,
            "px_per_m": self.px_per_m,
            "image_id": self.image_id,
            "units": self.units,
            "precision": self.precision,
            "bar": self.bar,
            "author": self.author,
            "layer": self.layer,
            "page_id": self.page_id,
        }
        if self.x is not None:
            payload["x"] = self.x
        if self.y is not None:
            payload["y"] = self.y
        if self.ref_points is not None:
            payload["ref_points"] = _ref_points_list(self.ref_points)
        if self.ref_length is not None:
            payload["ref_length"] = self.ref_length
        return payload

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> AddScale:
        author = data.get("author", "")
        layer = data.get("layer", "scales")
        if not isinstance(author, str) or not isinstance(layer, str):
            raise DocumentError("author/layer must be strings")
        ref_length = data.get("ref_length")
        return cls(
            scale_id=require_str(data, "scale_id"),
            px_per_m=_opt_number(data, "px_per_m"),
            image_id=_opt_id("image_id", data.get("image_id")),
            x=_opt_number(data, "x"),
            y=_opt_number(data, "y"),
            ref_points=_ref_points(data.get("ref_points")),
            ref_length=None if ref_length is None else _checked(sk.check_length, ref_length),
            units=_checked(sk.check_units, data.get("units", "m")),
            precision=_checked(
                sk.check_precision, data.get("precision", measure.DEFAULT_PRECISION)
            ),
            bar=data.get("bar", True),
            author=author,
            layer=layer,
            page_id=page_id,
        )

    def apply(self, page: Page) -> None:
        assert self.px_per_m is not None
        frame = sk.Frame()
        ref_width: float | None = None
        ref_height: float | None = None
        if self.image_id is not None:
            image = _image(page, self.image_id)
            _one_scale_per_image(page, self.image_id, self.scale_id)
            frame = sk.frame_for_image(image)
            ref_width, ref_height = image.width, image.height
            default = (image.x, image.y + image.height + BAR_BELOW)
        elif self.ref_points is not None:
            (x1, y1), (x2, y2) = self.ref_points
            default = (min(x1, x2), max(y1, y2) + BAR_BELOW)
        else:
            default = BAR_DEFAULT
        at = (default[0] if self.x is None else self.x, default[1] if self.y is None else self.y)
        bx, by = sk.to_frame(frame, at)
        refs = None
        if self.ref_points is not None:
            refs = (sk.to_frame(frame, self.ref_points[0]), sk.to_frame(frame, self.ref_points[1]))
        page.add(
            ScaleObject(
                scale_id=self.scale_id,
                px_per_m=self.px_per_m,
                image_id=self.image_id,
                ref_width=ref_width,
                ref_height=ref_height,
                x=bx,
                y=by,
                ref_points=refs,
                ref_length=self.ref_length,
                units=self.units,
                precision=self.precision,
                bar=self.bar,
                author=self.author,
                layer=self.layer,
            )
        )


@register
@dataclass(frozen=True, slots=True)
class SetScale:
    """Recalibrate, rebind, move the bar or restyle a scale; absent fields stay."""

    kind: ClassVar[str] = "set_scale"
    footprint: ClassVar[Footprint] = Footprint(targets=("scale_id",), refs=("image_id",))

    scale_id: str
    px_per_m: float | None = None
    image_id: str | None | _Unset = UNSET
    x: float | None = None
    y: float | None = None
    ref_points: RefPoints | None | _Unset = UNSET
    ref_length: float | None | _Unset = UNSET
    units: str | None = None
    precision: int | None = None
    bar: bool | None = None
    ref_width: float | None = None
    ref_height: float | None = None
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "scale_id", require_id("scale_id", self.scale_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        if (self.ref_width is None) != (self.ref_height is None):
            raise DocumentError("set_scale needs ref_width and ref_height together")
        if self.ref_width is not None:
            if self.px_per_m is None:
                raise DocumentError("ref_width/ref_height need px_per_m (its value at that size)")
            _checked(sk.check_ref_size, self.ref_width, "ref_width")
            _checked(sk.check_ref_size, self.ref_height, "ref_height")
        if not isinstance(self.image_id, _Unset):
            object.__setattr__(self, "image_id", _opt_id("image_id", self.image_id))
        nothing = (
            self.px_per_m is None
            and isinstance(self.image_id, _Unset)
            and self.x is None
            and self.y is None
            and isinstance(self.ref_points, _Unset)
            and isinstance(self.ref_length, _Unset)
            and self.units is None
            and self.precision is None
            and self.bar is None
        )
        if nothing:
            raise DocumentError("set_scale needs at least one field")
        for name in ("x", "y"):
            value = getattr(self, name)
            if value is not None:
                limits.coord(name, value)
        if isinstance(self.ref_length, float | int) and not isinstance(self.ref_length, bool):
            _checked(sk.check_length, self.ref_length)
        if self.units is not None:
            _checked(sk.check_units, self.units)
        if self.precision is not None:
            _checked(sk.check_precision, self.precision)
        if self.bar is not None and not isinstance(self.bar, bool):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise DocumentError("bar must be a bool")
        if self.px_per_m is None:
            refs = None if isinstance(self.ref_points, _Unset) else self.ref_points
            length = None if isinstance(self.ref_length, _Unset) else self.ref_length
            derived = _derived_px_per_m(refs, length)
            if derived is not None:
                object.__setattr__(self, "px_per_m", derived)
        else:
            _checked(sk.check_px_per_m, self.px_per_m)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"op": self.kind, "scale_id": self.scale_id}
        if self.px_per_m is not None:
            payload["px_per_m"] = self.px_per_m
        if not isinstance(self.image_id, _Unset):
            payload["image_id"] = self.image_id
        for name in ("x", "y", "units", "precision", "bar"):
            value = getattr(self, name)
            if value is not None:
                payload[name] = value
        if not isinstance(self.ref_points, _Unset):
            payload["ref_points"] = _ref_points_list(self.ref_points)
        if not isinstance(self.ref_length, _Unset):
            payload["ref_length"] = self.ref_length
        if self.ref_width is not None:
            payload["ref_width"] = self.ref_width
            payload["ref_height"] = self.ref_height
        payload["page_id"] = self.page_id
        return payload

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> SetScale:
        ref_length: float | None | _Unset = UNSET
        if "ref_length" in data:
            raw = data["ref_length"]
            ref_length = None if raw is None else _checked(sk.check_length, raw)
        units = data.get("units")
        precision = data.get("precision")
        return cls(
            scale_id=require_str(data, "scale_id"),
            px_per_m=_opt_number(data, "px_per_m"),
            image_id=_opt_id("image_id", data["image_id"]) if "image_id" in data else UNSET,
            x=_opt_number(data, "x"),
            y=_opt_number(data, "y"),
            ref_points=_ref_points(data["ref_points"]) if "ref_points" in data else UNSET,
            ref_length=ref_length,
            units=None if units is None else _checked(sk.check_units, units),
            precision=None if precision is None else _checked(sk.check_precision, precision),
            bar=data.get("bar"),
            ref_width=_opt_number(data, "ref_width"),
            ref_height=_opt_number(data, "ref_height"),
            page_id=page_id,
        )

    def apply(self, page: Page) -> None:
        scale = _scale(page, self.scale_id)
        if self.ref_width is not None:
            target = scale.image_id if isinstance(self.image_id, _Unset) else self.image_id
            if target is None or not isinstance(page.get(target), ImageObject):
                raise DocumentError("ref_width/ref_height need a scale bound to an image")
        before = sk.frame_of(scale)
        bar_at = sk.to_page(before, (scale.x, scale.y))
        refs_at = sk.page_ref_points(scale)
        rebased = False
        if not isinstance(self.image_id, _Unset) and self.image_id != scale.image_id:
            kept = sk.kept_px_per_m(scale)
            if self.image_id is None:
                scale.image_id = None
                scale.ref_width = None
                scale.ref_height = None
            else:
                image = _image(page, self.image_id)
                _one_scale_per_image(page, self.image_id, self.scale_id)
                scale.image_id = self.image_id
                scale.ref_width, scale.ref_height = image.width, image.height
            scale.px_per_m = kept
            rebased = True
        if self.px_per_m is not None:
            scale.px_per_m = self.px_per_m
            image = sk.bound_image(scale)
            if image is not None:
                # At ref_width x ref_height when given (an exact state), else at its size now.
                size = (
                    (image.width, image.height)
                    if self.ref_width is None or self.ref_height is None
                    else (self.ref_width, self.ref_height)
                )
                if (scale.ref_width, scale.ref_height) != size:
                    scale.ref_width, scale.ref_height = size
                    rebased = True
        after = sk.frame_of(scale)
        if rebased or self.x is not None or self.y is not None:
            at = (bar_at[0] if self.x is None else self.x, bar_at[1] if self.y is None else self.y)
            scale.x, scale.y = sk.to_frame(after, at)
        if not isinstance(self.ref_points, _Unset):
            refs_at = self.ref_points
        if rebased or not isinstance(self.ref_points, _Unset):
            scale.ref_points = (
                None
                if refs_at is None
                else (sk.to_frame(after, refs_at[0]), sk.to_frame(after, refs_at[1]))
            )
        if not isinstance(self.ref_length, _Unset):
            scale.ref_length = self.ref_length
        if self.units is not None:
            scale.units = self.units
        if self.precision is not None:
            scale.precision = self.precision
        if self.bar is not None:
            scale.bar = self.bar


# ---------------------------------------------------------------- dimensions


_DIM_STYLE = ("offset", "text", "units", "style", "color", "width", "text_size")


@register
@dataclass(frozen=True, slots=True)
class AddDimension:
    """Place a dimension on top of the z-order; see the module and ``kinds/dimension.py``."""

    kind: ClassVar[str] = "add_dimension"
    footprint: ClassVar[Footprint] = Footprint(
        creates="dimension_id", refs=("start", "end", "scale_id")
    )

    dimension_id: str
    start: DimEnd
    end: DimEnd
    offset: float = 0.0
    text: str = ""
    units: str = "auto"
    precision: int | None = None
    style: str = "arrow"
    color: str = dk.DEFAULT_COLOR
    width: float = dk.DEFAULT_WIDTH
    text_size: float = dk.TEXT_SIZE
    scale_id: str | None = None
    author: str = ""
    layer: str = "dimensions"
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "dimension_id", require_id("dimension_id", self.dimension_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        object.__setattr__(self, "scale_id", _opt_id("scale_id", self.scale_id))
        object.__setattr__(self, "layer", self.layer.strip() or "dimensions")
        _check_style_fields(self)
        if self.precision is not None:
            _checked(sk.check_precision, self.precision)

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.kind,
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
            "page_id": self.page_id,
        }

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> AddDimension:
        start = _end(data, "start", required=True)
        end = _end(data, "end", required=True)
        assert start is not None and end is not None
        author = data.get("author", "")
        layer = data.get("layer", "dimensions")
        if not isinstance(author, str) or not isinstance(layer, str):
            raise DocumentError("author/layer must be strings")
        style = _style_payload(data)
        precision = data.get("precision")
        return cls(
            dimension_id=require_str(data, "dimension_id"),
            start=start,
            end=end,
            offset=style.get("offset", 0.0),
            text=style.get("text", ""),
            units=style.get("units", "auto"),
            precision=None if precision is None else _checked(sk.check_precision, precision),
            style=style.get("style", "arrow"),
            color=style.get("color", dk.DEFAULT_COLOR),
            width=style.get("width", dk.DEFAULT_WIDTH),
            text_size=style.get("text_size", dk.TEXT_SIZE),
            scale_id=_opt_id("scale_id", data.get("scale_id")),
            author=author,
            layer=layer,
            page_id=page_id,
        )

    def apply(self, page: Page) -> None:
        _check_end(page, self.start, "start")
        _check_end(page, self.end, "end")
        _check_scale_ref(page, self.scale_id)
        page.add(
            DimensionObject(
                dimension_id=self.dimension_id,
                start=self.start,
                end=self.end,
                offset=self.offset,
                text=self.text,
                units=self.units,
                precision=self.precision,
                style=self.style,
                color=self.color,
                width=self.width,
                text_size=self.text_size,
                scale_id=self.scale_id,
                author=self.author,
                layer=self.layer,
            )
        )


def _style_payload(data: dict[str, Any]) -> dict[str, Any]:
    """The style fields present in a payload, checked."""
    out: dict[str, Any] = {}
    if data.get("offset") is not None:
        out["offset"] = limits.field("offset", data["offset"])
    if data.get("text") is not None:
        out["text"] = _checked(dk.check_text, data["text"])
    if data.get("units") is not None:
        out["units"] = _checked(sk.check_units, data["units"], auto=True)
    if data.get("style") is not None:
        out["style"] = _checked(dk.check_style, data["style"])
    if data.get("color") is not None:
        out["color"] = _checked(dk.check_color, data["color"])
    for name in ("width", "text_size"):
        if data.get(name) is not None:
            out[name] = _checked(dk.check_positive, name, data[name])
    return out


def _check_style_fields(op: Any) -> None:
    """Check (and tidy) the style fields an op holds; ``None`` ones are left alone."""
    if op.offset is not None:
        limits.field("offset", op.offset)
    if op.text is not None:
        _checked(dk.check_text, op.text)
    if op.units is not None:
        _checked(sk.check_units, op.units, auto=True)
    if op.style is not None:
        _checked(dk.check_style, op.style)
    if op.color is not None:
        object.__setattr__(op, "color", _checked(dk.check_color, op.color))
    for name in ("width", "text_size"):
        value = getattr(op, name)
        if value is not None:
            _checked(dk.check_positive, name, value)


@register
@dataclass(frozen=True, slots=True)
class SetDimension:
    """Move or rebind its points, change the offset, text or style; absent fields stay."""

    kind: ClassVar[str] = "set_dimension"
    footprint: ClassVar[Footprint] = Footprint(
        targets=("dimension_id",), refs=("start", "end", "scale_id")
    )

    dimension_id: str
    start: DimEnd | None = None
    end: DimEnd | None = None
    offset: float | None = None
    text: str | None = None
    units: str | None = None
    precision: int | None | _Unset = UNSET
    style: str | None = None
    color: str | None = None
    width: float | None = None
    text_size: float | None = None
    scale_id: str | None | _Unset = UNSET
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "dimension_id", require_id("dimension_id", self.dimension_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        if not isinstance(self.scale_id, _Unset):
            object.__setattr__(self, "scale_id", _opt_id("scale_id", self.scale_id))
        values = [getattr(self, name) for name in _DIM_STYLE]
        if (
            self.start is None
            and self.end is None
            and all(v is None for v in values)
            and isinstance(self.precision, _Unset)
            and isinstance(self.scale_id, _Unset)
        ):
            raise DocumentError("set_dimension needs at least one field")
        _check_style_fields(self)
        if isinstance(self.precision, int):
            _checked(sk.check_precision, self.precision)

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {"op": self.kind, "dimension_id": self.dimension_id}
        if self.start is not None:
            payload["start"] = self.start.to_dict()
        if self.end is not None:
            payload["end"] = self.end.to_dict()
        for name in _DIM_STYLE:
            value = getattr(self, name)
            if value is not None:
                payload[name] = value
        if not isinstance(self.precision, _Unset):
            payload["precision"] = self.precision
        if not isinstance(self.scale_id, _Unset):
            payload["scale_id"] = self.scale_id
        payload["page_id"] = self.page_id
        return payload

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> SetDimension:
        style = _style_payload(data)
        precision: int | None | _Unset = UNSET
        if "precision" in data:
            raw = data["precision"]
            precision = None if raw is None else _checked(sk.check_precision, raw)
        return cls(
            dimension_id=require_str(data, "dimension_id"),
            start=_end(data, "start", required=False),
            end=_end(data, "end", required=False),
            precision=precision,
            scale_id=_opt_id("scale_id", data["scale_id"]) if "scale_id" in data else UNSET,
            page_id=page_id,
            **style,
        )

    def apply(self, page: Page) -> None:
        dim = _dimension(page, self.dimension_id)
        if self.start is not None:
            _check_end(page, self.start, "start")
        if self.end is not None:
            _check_end(page, self.end, "end")
        if not isinstance(self.scale_id, _Unset):
            _check_scale_ref(page, self.scale_id)
            dim.scale_id = self.scale_id
        if self.start is not None:
            dim.start = self.start
        if self.end is not None:
            dim.end = self.end
        for name in _DIM_STYLE:
            value = getattr(self, name)
            if value is not None:
                setattr(dim, name, value)
        if not isinstance(self.precision, _Unset):
            dim.precision = self.precision
