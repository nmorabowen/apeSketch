"""The ``image`` kind: a picture placed on the page, its bytes in the AssetStore.

A raster or a sanitised SVG (``svgsafe``). SVG export embeds an SVG picture as
a ``data:image/svg+xml`` ``<image>``: still vector, and its ids and any
``<style>`` stay inside it, so two pictures can never collide. PNG rasterises
that. PDF draws it as vector paths (``svgpdf``) when it can, else as pixels at
print density, else (resvg failed or ran past ``svgpdf.RASTER_TIMEOUT``) as a
placeholder box: one picture never fails the page.
"""

from __future__ import annotations

import io
import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, ClassVar

from apeSketch.assets import is_asset_id
from apeSketch.kinds._base import (
    BBox,
    KindSpec,
    ObjectKind,
    envelope_dict,
    parse_envelope,
    register_kind,
)
from apeSketch.kinds._render import PdfOut, SvgOut, xml_escape
from apeSketch.svgsafe import SVG_MIME


@dataclass(slots=True)
class ImageObject:
    """Raster placed on the page (bytes live in AssetStore via asset_id)."""

    KIND: ClassVar[ObjectKind] = "image"

    image_id: str
    asset_id: str
    x: float
    y: float
    width: float
    height: float
    author: str = ""
    layer: str = "images"
    locked: bool = False
    z: int = 0
    group_id: str | None = None

    @property
    def id(self) -> str:
        return self.image_id

    @property
    def kind(self) -> ObjectKind:
        return self.KIND

    def copy(self) -> ImageObject:
        """An independent copy."""
        return replace(self)

    def to_dict(self) -> dict[str, object]:
        return {
            **envelope_dict(self.image_id, self.KIND, z=self.z, group_id=self.group_id),
            "image_id": self.image_id,
            "asset_id": self.asset_id,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "author": self.author,
            "layer": self.layer,
            "locked": self.locked,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> ImageObject:
        image_id, z, group_id = parse_envelope(data, kind=cls.KIND, legacy_key="image_id")
        asset_id = data.get("asset_id")
        if not isinstance(asset_id, str) or asset_id == "":
            raise ValueError("asset_id must be a non-empty string")
        if not is_asset_id(asset_id):
            raise ValueError(f"asset_id {asset_id!r} is not a valid asset id")
        x = data.get("x", 0.0)
        y = data.get("y", 0.0)
        width = data.get("width", 1.0)
        height = data.get("height", 1.0)
        author = data.get("author", "")
        layer = data.get("layer", "images")
        locked = data.get("locked", False)
        if not all(isinstance(v, (int, float)) for v in (x, y, width, height)):
            raise ValueError("image x/y/width/height must be numbers")
        if float(width) <= 0 or float(height) <= 0:
            raise ValueError("image width/height must be positive")
        if not isinstance(author, str) or not isinstance(layer, str):
            raise ValueError("author/layer must be strings")
        if not isinstance(locked, bool):
            raise ValueError("locked must be a bool")
        return cls(
            image_id=image_id,
            asset_id=asset_id,
            x=float(x),
            y=float(y),
            width=float(width),
            height=float(height),
            author=author,
            layer=layer or "images",
            locked=locked,
            z=z,
            group_id=group_id,
        )


def image_bbox(image: ImageObject) -> BBox:
    """Its placed rectangle."""
    return BBox.from_rect(image.x, image.y, image.width, image.height)


def image_svg(image: ImageObject, out: SvgOut) -> None:
    assets = out.assets
    href = None
    if assets is not None and hasattr(assets, "data_uri"):
        href = assets.data_uri(image.asset_id)
    if not href:
        href = f"/api/asset/{image.asset_id}"
    out.parts.append(
        f'<image data-image-id="{xml_escape(image.image_id)}" '
        f'data-asset-id="{xml_escape(image.asset_id)}" '
        f'href="{xml_escape(href)}" x="{image.x:.2f}" y="{image.y:.2f}" '
        f'width="{image.width:.2f}" height="{image.height:.2f}" '
        f'preserveAspectRatio="none"/>'
    )


def image_pdf(image: ImageObject, out: PdfOut) -> None:
    assets = out.assets
    item = assets.get(image.asset_id) if assets is not None and hasattr(assets, "get") else None
    if item is None:
        return
    data = item.data
    if item.mime == SVG_MIME:
        from apeSketch import svgpdf  # export only; kinds import low (ADR 0011)

        if svgpdf.draw_svg(out.pdf, data, image.x, image.y, image.width, image.height):
            return
        # Not drawable as paths here: pixels at print density for this export.
        px = 0.75 * out.scale * svgpdf.PDF_RASTER_PX_PER_PT
        timeout = svgpdf.RASTER_TIMEOUT
        if out.raster_deadline is not None:
            timeout = min(timeout, out.raster_deadline - time.monotonic())
        png = svgpdf.rasterise_svg(data, image.width * px, image.height * px, timeout=timeout)
        if png is None:  # resvg failed, ran out of time, or is missing: a placeholder box
            svgpdf.draw_placeholder(out.pdf, image.x, image.y, image.width, image.height)
            return
        data = png
    try:
        reader = out.utils.ImageReader(io.BytesIO(data))
    except Exception:  # an image reportlab/Pillow cannot decode is left out, not fatal
        return
    pdf = out.pdf
    pdf.saveState()
    pdf.translate(image.x, image.y + image.height)
    pdf.scale(1, -1)
    pdf.drawImage(reader, 0, 0, width=image.width, height=image.height, mask="auto")
    pdf.restoreState()


def image_summary(image: ImageObject, layout: Mapping[str, Any]) -> dict[str, Any]:
    del layout
    return {"asset_id": image.asset_id}


IMAGE = register_kind(
    KindSpec(
        name=ImageObject.KIND,
        cls=ImageObject,
        collection="images",
        id_field="image_id",
        from_dict=ImageObject.from_dict,
        bbox=image_bbox,
        svg=image_svg,
        pdf=image_pdf,
        summary=image_summary,
    )
)
