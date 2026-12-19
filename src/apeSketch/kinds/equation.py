"""The ``equation`` kind: a display equation, Typst math rendered by the host (spec item 11).

The Document stores the source (Typst math, without the dollars), the font
size, the colour and the box. The box starts as the render's size
(``add_equation`` fills it in) and the author may scale it; the picture is
drawn stretched to the box. The render itself is never stored in the
Document: ``apeSketch.mathrender`` makes it again from the source (cached),
the board asks the host for it (``POST /api/math/render``) and draws the SVG
asset, and export embeds the same SVG: a ``data:`` URI ``<image>`` in SVG
(vector, its ids kept inside it, as pictures are), paths in PDF
(``svgpdf.draw_svg``).

Without the ``[math]`` extra, or for a source that no longer renders, an
equation is drawn as its source text in the board's font, from its top left
corner, the same on the board and in export.
"""

from __future__ import annotations

import base64
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, ClassVar

from apeSketch.kinds._base import (
    BBox,
    KindSpec,
    ObjectKind,
    envelope_dict,
    parse_envelope,
    register_kind,
)
from apeSketch.kinds._render import PdfOut, SvgOut, num, xml_escape

DEFAULT_FONT_SIZE = 28.0
DEFAULT_COLOR = "#111111"


@dataclass(slots=True)
class EquationObject:
    """A display equation placed in a box."""

    KIND: ClassVar[ObjectKind] = "equation"

    equation_id: str
    source: str
    x: float
    y: float
    width: float
    height: float
    font_size: float = DEFAULT_FONT_SIZE
    color: str = DEFAULT_COLOR
    author: str = ""
    layer: str = "equations"
    locked: bool = False
    z: int = 0
    group_id: str | None = None

    @property
    def id(self) -> str:
        return self.equation_id

    @property
    def kind(self) -> ObjectKind:
        return self.KIND

    def copy(self) -> EquationObject:
        """An independent copy."""
        return replace(self)

    def to_dict(self) -> dict[str, object]:
        return {
            **envelope_dict(self.equation_id, self.KIND, z=self.z, group_id=self.group_id),
            "equation_id": self.equation_id,
            "source": self.source,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "font_size": self.font_size,
            "color": self.color,
            "author": self.author,
            "layer": self.layer,
            "locked": self.locked,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> EquationObject:
        """Read a saved equation. The source is not checked here: a file is opened
        whatever it holds, and a source that does not render draws as text."""
        equation_id, z, group_id = parse_envelope(data, kind=cls.KIND, legacy_key="equation_id")
        source = data.get("source", "")
        x = data.get("x", 0.0)
        y = data.get("y", 0.0)
        width = data.get("width", 1.0)
        height = data.get("height", 1.0)
        font_size = data.get("font_size", DEFAULT_FONT_SIZE)
        color = data.get("color", DEFAULT_COLOR)
        author = data.get("author", "")
        layer = data.get("layer", "equations")
        locked = data.get("locked", False)
        if not isinstance(source, str):
            raise ValueError("equation source must be a string")
        numbers = (x, y, width, height, font_size)
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in numbers):
            raise ValueError("equation x/y/width/height/font_size must be numbers")
        if float(width) <= 0 or float(height) <= 0 or float(font_size) <= 0:  # pyright: ignore[reportArgumentType]
            raise ValueError("equation width/height/font_size must be positive")
        if not isinstance(color, str) or color.strip() == "":
            raise ValueError("equation color must be a non-empty string")
        if not isinstance(author, str) or not isinstance(layer, str):
            raise ValueError("author/layer must be strings")
        if not isinstance(locked, bool):
            raise ValueError("locked must be a bool")
        return cls(
            equation_id=equation_id,
            source=source,
            x=float(x),  # pyright: ignore[reportArgumentType]
            y=float(y),  # pyright: ignore[reportArgumentType]
            width=float(width),  # pyright: ignore[reportArgumentType]
            height=float(height),  # pyright: ignore[reportArgumentType]
            font_size=float(font_size),  # pyright: ignore[reportArgumentType]
            color=color.strip(),
            author=author,
            layer=layer or "equations",
            locked=locked,
            z=z,
            group_id=group_id,
        )


def equation_bbox(eq: EquationObject) -> BBox:
    """Its box."""
    return BBox.from_rect(eq.x, eq.y, eq.width, eq.height)


def equation_render(eq: EquationObject) -> Any:
    """The equation's render (``mathrender.MathRender``), or ``None``: draw its source as text."""
    from apeSketch import mathrender  # export and summaries only; kinds import low

    return mathrender.metrics(eq.source, eq.font_size, color=eq.color, display=True)


def _source_line(eq: EquationObject) -> Any:
    """The source as one line of text at the box's top left (``textlayout.DrawnLine``)."""
    from apeSketch.textlayout import LINE_HEIGHT, DrawnLine, PlacedRun, measure_text

    width = measure_text(eq.source, font_size=eq.font_size)
    run = PlacedRun(eq.source, eq.x, width, eq.font_size, False, False, eq.color)
    return DrawnLine(top=eq.y, height=eq.font_size * LINE_HEIGHT, runs=(run,))


def equation_svg(eq: EquationObject, out: SvgOut) -> None:
    render = equation_render(eq)
    if render is None:
        from apeSketch.kinds.text import lines_svg

        out.parts.append(f'<g data-equation-id="{xml_escape(eq.equation_id)}">')
        out.parts.extend(lines_svg([_source_line(eq)], out))
        out.parts.append("</g>")
        return
    data = base64.b64encode(render.svg).decode("ascii")
    out.parts.append(
        f'<image data-equation-id="{xml_escape(eq.equation_id)}" '
        f'data-asset-id="{render.asset_id}" '
        f'x="{num(eq.x)}" y="{num(eq.y)}" width="{num(eq.width)}" height="{num(eq.height)}" '
        f'preserveAspectRatio="none" href="data:image/svg+xml;base64,{data}"/>'
    )


def equation_pdf(eq: EquationObject, out: PdfOut) -> None:
    from apeSketch import svgpdf
    from apeSketch.kinds.text import lines_pdf

    render = equation_render(eq)
    if render is not None and svgpdf.draw_svg(out.pdf, render.svg, eq.x, eq.y, eq.width, eq.height):
        return
    lines_pdf([_source_line(eq)], out.pdf)


def equation_summary(eq: EquationObject, layout: Mapping[str, Any]) -> dict[str, Any]:
    """Source, style, box, and whether this host renders it."""
    del layout
    render = equation_render(eq)
    out: dict[str, Any] = {
        "source": eq.source,
        "font_size": eq.font_size,
        "color": eq.color,
        "box": {"x": eq.x, "y": eq.y, "width": eq.width, "height": eq.height},
        "rendered": render is not None,
    }
    if render is not None:
        out["natural"] = {"width": render.width, "height": render.height}
    return out


def equation_text(eq: EquationObject) -> str:
    return eq.source


EQUATION = register_kind(
    KindSpec(
        name=EquationObject.KIND,
        cls=EquationObject,
        collection="equations",
        id_field="equation_id",
        from_dict=EquationObject.from_dict,
        bbox=equation_bbox,
        svg=equation_svg,
        pdf=equation_pdf,
        summary=equation_summary,
        search_text=equation_text,
    )
)
