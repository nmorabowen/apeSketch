"""Image ops: placed raster objects backed by the asset store."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

from apeSketch import limits
from apeSketch.assets import is_asset_id
from apeSketch.errors import DocumentError
from apeSketch.ops._base import Footprint, register, require_id, require_str

if TYPE_CHECKING:
    from apeSketch.types import Page


def _check_size(width: float, height: float) -> None:
    """A picture's box: positive, and at least ``limits.SIZE_MIN`` (a scale divides by it)."""
    if width <= 0 or height <= 0:
        raise DocumentError("image width/height must be positive")
    if width < limits.SIZE_MIN or height < limits.SIZE_MIN:
        raise DocumentError(f"image width/height must be at least {limits.SIZE_MIN:g}")


@register
@dataclass(frozen=True, slots=True)
class AddImage:
    kind: ClassVar[str] = "add_image"
    footprint: ClassVar[Footprint] = Footprint(creates="image_id")

    image_id: str
    asset_id: str
    x: float
    y: float
    width: float
    height: float
    author: str = ""
    layer: str = "images"
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "image_id", require_id("image_id", self.image_id))
        object.__setattr__(self, "asset_id", require_asset_id(self.asset_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        object.__setattr__(self, "layer", self.layer.strip() or "images")
        for name in ("x", "y", "width", "height"):
            limits.field(name, getattr(self, name))
        _check_size(self.width, self.height)

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.kind,
            "image_id": self.image_id,
            "asset_id": self.asset_id,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "author": self.author,
            "layer": self.layer,
            "page_id": self.page_id,
        }

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> AddImage:
        image_id = data.get("image_id")
        asset_id = data.get("asset_id")
        if not isinstance(image_id, str) or not isinstance(asset_id, str):
            raise DocumentError("image_id/asset_id must be strings")
        x = data.get("x", 0.0)
        y = data.get("y", 0.0)
        width = data.get("width")
        height = data.get("height")
        author = data.get("author", "")
        layer = data.get("layer", "images")
        if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
            raise DocumentError("image x/y must be numbers")
        if not isinstance(width, (int, float)) or not isinstance(height, (int, float)):
            raise DocumentError("image width/height must be numbers")
        if not isinstance(author, str) or not isinstance(layer, str):
            raise DocumentError("author/layer must be strings")
        return cls(
            image_id=image_id,
            asset_id=asset_id,
            x=limits.field("x", x),
            y=limits.field("y", y),
            width=limits.field("width", width),
            height=limits.field("height", height),
            author=author,
            layer=layer,
            page_id=page_id,
        )


@register
@dataclass(frozen=True, slots=True)
class EraseImage:
    kind: ClassVar[str] = "erase_image"
    footprint: ClassVar[Footprint] = Footprint(targets=("image_id",), erases=True)

    image_id: str
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "image_id", require_id("image_id", self.image_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))

    def to_dict(self) -> dict[str, Any]:
        return {"op": self.kind, "image_id": self.image_id, "page_id": self.page_id}

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> EraseImage:
        return cls(image_id=require_str(data, "image_id"), page_id=page_id)


@register
@dataclass(frozen=True, slots=True)
class TransformImage:
    kind: ClassVar[str] = "transform_image"
    footprint: ClassVar[Footprint] = Footprint(targets=("image_id",))

    image_id: str
    x: float
    y: float
    width: float
    height: float
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "image_id", require_id("image_id", self.image_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))
        for name in ("x", "y", "width", "height"):
            limits.field(name, getattr(self, name))
        _check_size(self.width, self.height)

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.kind,
            "image_id": self.image_id,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "page_id": self.page_id,
        }

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> TransformImage:
        image_id = require_str(data, "image_id")
        x = data.get("x")
        y = data.get("y")
        width = data.get("width")
        height = data.get("height")
        if (
            not isinstance(x, (int, float))
            or not isinstance(y, (int, float))
            or not isinstance(width, (int, float))
            or not isinstance(height, (int, float))
        ):
            raise DocumentError("transform_image needs numeric x/y/width/height")
        return cls(
            image_id=image_id,
            x=limits.field("x", x),
            y=limits.field("y", y),
            width=limits.field("width", width),
            height=limits.field("height", height),
            page_id=page_id,
        )


@register
@dataclass(frozen=True, slots=True)
class SetImageLock:
    """Lock or unlock one image; an alias of ``set_lock`` kept for old clients."""

    kind: ClassVar[str] = "set_image_lock"
    footprint: ClassVar[Footprint] = Footprint(targets=("image_id",), edits=())

    image_id: str
    locked: bool
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "image_id", require_id("image_id", self.image_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.kind,
            "image_id": self.image_id,
            "locked": self.locked,
            "page_id": self.page_id,
        }

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> SetImageLock:
        image_id = require_str(data, "image_id")
        locked = data.get("locked")
        if not isinstance(locked, bool):
            raise DocumentError("locked must be a bool")
        return cls(image_id=image_id, locked=locked, page_id=page_id)


@register
@dataclass(frozen=True, slots=True)
class ReplaceImageSource:
    """Show another asset in an image: its id, box, z, lock and author stay.

    Refused on an unknown or locked image (a lock stops edits: the Document
    checks it for every op through the footprint). The asset may
    be of any stored type; it is not looked up here (``add_image`` does not
    either), so a missing one draws as nothing until it arrives.
    """

    kind: ClassVar[str] = "replace_image_source"
    footprint: ClassVar[Footprint] = Footprint(targets=("image_id",))

    image_id: str
    asset_id: str
    page_id: str = "p0"

    def __post_init__(self) -> None:
        object.__setattr__(self, "image_id", require_id("image_id", self.image_id))
        object.__setattr__(self, "asset_id", require_asset_id(self.asset_id))
        object.__setattr__(self, "page_id", require_id("page_id", self.page_id))

    def to_dict(self) -> dict[str, Any]:
        return {
            "op": self.kind,
            "image_id": self.image_id,
            "asset_id": self.asset_id,
            "page_id": self.page_id,
        }

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> ReplaceImageSource:
        return cls(
            image_id=require_str(data, "image_id"),
            asset_id=require_str(data, "asset_id"),
            page_id=page_id,
        )

    def apply(self, page: Page) -> None:
        image = page.images.get(self.image_id)
        if image is None:
            raise DocumentError(f"unknown image {self.image_id!r}")
        image.asset_id = self.asset_id


def require_asset_id(value: str) -> str:
    """A well-formed asset id, or ``DocumentError`` (no path can hide in one)."""
    stripped = require_id("asset_id", value)
    if not is_asset_id(stripped):
        raise DocumentError(f"asset_id {stripped!r} is not a valid asset id")
    return stripped
