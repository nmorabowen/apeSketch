"""The ``frame`` kind: a titled rectangle region that holds other objects (spec item 10).

A frame names its children explicitly (``children``, ids on the same page).
Moving the frame with the ``move`` op carries them; erasing the frame alone
leaves them where they are; a collapsed frame draws only its title bar and
hides its children (board and exports). Membership is changed by
``add_frame`` / ``set_frame`` (``add``, ``remove``); an erased child leaves
its frame (``forget``). See ``apeSketch.structure``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any, ClassVar, cast

from apeSketch.kinds._base import (
    BBox,
    KindSpec,
    ObjectKind,
    envelope_dict,
    parse_envelope,
    register_kind,
)
from apeSketch.kinds._render import PdfOut, SvgOut, num, pdf_font_name, rgb, xml_escape

TITLE_BAR = 28.0
"""Height of the title bar, page px; a collapsed frame is this tall."""
TITLE_SIZE = 15.0
TITLE_PAD = 8.0
FRAME_COLOR = "#2f5d50"
"""Border and title colour (the board's accent)."""
BAND_OPACITY = 0.08


def _number(data: Mapping[str, object], key: str, default: float) -> float:
    value = data.get(key, default)
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(f"frame {key} must be a number")
    return float(value)


@dataclass(slots=True)
class FrameObject:
    """A titled region. ``children`` are the ids it carries, in the order they joined."""

    KIND: ClassVar[ObjectKind] = "frame"

    frame_id: str
    x: float
    y: float
    width: float
    height: float
    title: str = ""
    collapsed: bool = False
    children: list[str] = field(default_factory=list[str])
    author: str = ""
    layer: str = "frames"
    locked: bool = False
    z: int = 0
    group_id: str | None = None

    @property
    def id(self) -> str:
        return self.frame_id

    @property
    def kind(self) -> ObjectKind:
        return self.KIND

    def copy(self) -> FrameObject:
        return replace(self, children=list(self.children))

    def to_dict(self) -> dict[str, object]:
        return {
            **envelope_dict(self.frame_id, self.KIND, z=self.z, group_id=self.group_id),
            "frame_id": self.frame_id,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "title": self.title,
            "collapsed": self.collapsed,
            "children": list(self.children),
            "author": self.author,
            "layer": self.layer,
            "locked": self.locked,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> FrameObject:
        frame_id, z, group_id = parse_envelope(data, kind=cls.KIND, legacy_key="frame_id")
        x, y, width, height = (
            _number(data, "x", 0.0),
            _number(data, "y", 0.0),
            _number(data, "width", 1.0),
            _number(data, "height", 1.0),
        )
        if width <= 0 or height <= 0:
            raise ValueError("frame width/height must be positive")
        title = data.get("title", "")
        collapsed = data.get("collapsed", False)
        author = data.get("author", "")
        layer = data.get("layer", "frames")
        locked = data.get("locked", False)
        raw_children = data.get("children", [])
        if not isinstance(title, str) or not isinstance(author, str) or not isinstance(layer, str):
            raise ValueError("frame title/author/layer must be strings")
        if not isinstance(collapsed, bool) or not isinstance(locked, bool):
            raise ValueError("frame collapsed/locked must be bools")
        if not isinstance(raw_children, list):
            raise ValueError("frame children must be a list")
        children: list[str] = []
        for item in cast("list[object]", raw_children):
            if not isinstance(item, str) or item == "" or item in children:
                raise ValueError("frame children must be distinct non-empty ids")
            children.append(item)
        return cls(
            frame_id=frame_id,
            x=x,
            y=y,
            width=width,
            height=height,
            title=title,
            collapsed=collapsed,
            children=children,
            author=author,
            layer=layer or "frames",
            locked=locked,
            z=z,
            group_id=group_id,
        )


def frame_bbox(frame: FrameObject) -> BBox:
    """The frame's rectangle; a collapsed frame is its title bar."""
    height = min(TITLE_BAR, frame.height) if frame.collapsed else frame.height
    return BBox.from_rect(frame.x, frame.y, frame.width, height)


def frame_children(frame: FrameObject) -> tuple[str, ...]:
    return tuple(frame.children)


def frame_hides(frame: FrameObject) -> tuple[str, ...]:
    return tuple(frame.children) if frame.collapsed else ()


def frame_forget(frame: FrameObject, obj_id: str) -> None:
    if obj_id in frame.children:
        frame.children.remove(obj_id)


# ---------------------------------------------------------------- export


def _band_height(frame: FrameObject) -> float:
    return min(TITLE_BAR, frame.height)


def frame_svg(frame: FrameObject, out: SvgOut) -> None:
    from apeSketch.textlayout import FONT_STACK, font_segments, measure_text

    fid = xml_escape(frame.frame_id)
    band = _band_height(frame)
    parts = [f'<g data-frame-id="{fid}">']
    if not frame.collapsed:
        parts.append(
            f'<rect x="{num(frame.x)}" y="{num(frame.y)}" width="{num(frame.width)}" '
            f'height="{num(frame.height)}" fill="none" stroke="{FRAME_COLOR}" '
            f'stroke-width="1.5" stroke-opacity="0.7"/>'
        )
    parts.append(
        f'<rect x="{num(frame.x)}" y="{num(frame.y)}" width="{num(frame.width)}" '
        f'height="{num(band)}" fill="{FRAME_COLOR}" fill-opacity="{BAND_OPACITY}" '
        f'stroke="{FRAME_COLOR}" stroke-width="1.5" stroke-opacity="0.7"/>'
    )
    label = _label(frame)
    if label.strip():
        clip = f"ape-clip-{out.take_clip()}"
        parts.append(
            f'<clipPath id="{clip}"><rect x="{num(frame.x)}" y="{num(frame.y)}" '
            f'width="{num(frame.width)}" height="{num(band)}"/></clipPath>'
        )
        parts.append(f'<g clip-path="url(#{clip})">')
        css_family = ", ".join(f"'{name}'" for name in FONT_STACK)
        css_fallback_first = ", ".join(f"'{name}'" for name in reversed(FONT_STACK))
        x = frame.x + TITLE_PAD
        baseline = frame.y + band / 2 + TITLE_SIZE * 0.35
        for name, segment in font_segments(label, bold=True):
            out.fonts.add(name)
            family = css_family if name.startswith("Archivo") else css_fallback_first
            parts.append(
                f'<text x="{num(x)}" y="{num(baseline)}" fill="{FRAME_COLOR}" '
                f'font-size="{num(TITLE_SIZE)}" font-weight="700" font-style="normal" '
                f'font-family="{family}" font-kerning="none">{xml_escape(segment)}</text>'
            )
            x += measure_text(segment, font_size=TITLE_SIZE, bold=True)
        parts.append("</g>")
    parts.append("</g>")
    out.parts.extend(parts)


def frame_pdf(frame: FrameObject, out: PdfOut) -> None:
    from apeSketch.textlayout import font_segments

    pdf = out.pdf
    band = _band_height(frame)
    pdf.saveState()
    pdf.setStrokeColorRGB(*rgb(FRAME_COLOR))
    pdf.setLineWidth(1.5)
    if not frame.collapsed:
        pdf.rect(frame.x, frame.y, frame.width, frame.height, stroke=1, fill=0)
    r, g, b = rgb(FRAME_COLOR)
    # The band's 8 % tint over a light page, without needing transparency.
    pdf.setFillColorRGB(
        1 - BAND_OPACITY * (1 - r), 1 - BAND_OPACITY * (1 - g), 1 - BAND_OPACITY * (1 - b)
    )
    pdf.rect(frame.x, frame.y, frame.width, band, stroke=1, fill=1)
    label = _label(frame)
    if label.strip():
        clip = pdf.beginPath()
        clip.rect(frame.x, frame.y, frame.width, band)
        pdf.clipPath(clip, stroke=0, fill=0)
        pdf.setFillColorRGB(r, g, b)
        x = frame.x + TITLE_PAD
        baseline = frame.y + band / 2 + TITLE_SIZE * 0.35
        for name, segment in font_segments(label, bold=True):
            reg = pdf_font_name(name)
            pdf.saveState()
            pdf.translate(x, baseline)
            pdf.scale(1, -1)
            pdf.setFont(reg, TITLE_SIZE)
            pdf.drawString(0, 0, segment)
            pdf.restoreState()
            x += pdf.stringWidth(segment, reg, TITLE_SIZE)
    pdf.restoreState()


def _label(frame: FrameObject) -> str:
    """The title bar's text; a collapsed frame says how much it hides."""
    if frame.collapsed and frame.children:
        return f"{frame.title} ({len(frame.children)})".strip()
    return frame.title


# ---------------------------------------------------------------- agents


def frame_summary(frame: FrameObject, layout: Mapping[str, Any]) -> dict[str, Any]:
    del layout
    return {
        "title": frame.title,
        "collapsed": frame.collapsed,
        "children": list(frame.children),
        "box": {"x": frame.x, "y": frame.y, "width": frame.width, "height": frame.height},
    }


def frame_title(frame: FrameObject) -> str:
    return frame.title


FRAME = register_kind(
    KindSpec(
        name=FrameObject.KIND,
        cls=FrameObject,
        collection="frames",
        id_field="frame_id",
        from_dict=FrameObject.from_dict,
        bbox=frame_bbox,
        svg=frame_svg,
        pdf=frame_pdf,
        summary=frame_summary,
        search_text=frame_title,
        children=frame_children,
        hides=frame_hides,
        forget=frame_forget,
    )
)
