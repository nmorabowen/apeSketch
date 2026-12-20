"""Every kind of page object, one module each, and the registry that finds them.

``kinds/<kind>.py`` holds one kind: its object class, its boxes, its export
renderers and its agent summary, registered as a :class:`KindSpec`. The board
client mirrors this layout in ``host/static/kinds/<kind>.js``. Adding a kind:
``AProjects/guides/adding-an-object-kind.md``.
"""

from __future__ import annotations

from apeSketch.kinds._base import (
    BBox,
    KindSpec,
    ObjectKind,
    PageObject,
    kind_names,
    kind_spec,
    kind_specs,
    register_kind,
    spec_for_class,
    spec_of,
)

# The registration line: importing a kind module registers it. The order is
# the order of the per-kind maps in a saved page.
from apeSketch.kinds import stroke, image, text, shape, frame, equation, connector, table  # noqa: E402, I001  # isort: skip
from apeSketch.kinds import viewsuggestion  # noqa: E402, I001  # isort: skip
from apeSketch.kinds import question  # noqa: E402, I001  # isort: skip
from apeSketch.kinds import scale, dimension  # noqa: E402, I001  # isort: skip

__all__ = [
    "BBox",
    "equation",
    "KindSpec",
    "ObjectKind",
    "PageObject",
    "question",
    "connector",
    "dimension",
    "frame",
    "image",
    "kind_names",
    "kind_spec",
    "kind_specs",
    "register_kind",
    "scale",
    "shape",
    "spec_for_class",
    "spec_of",
    "stroke",
    "table",
    "text",
    "viewsuggestion",
]
