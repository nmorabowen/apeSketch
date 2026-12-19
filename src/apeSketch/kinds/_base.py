"""The kind registry and what every kind shares: the envelope and the box type.

A *kind* is one sort of page object (``stroke``, ``image``, ``text``; Phase 1
adds more). Each lives in its own module of this package and registers one
:class:`KindSpec` at its end. Everything that used to switch on the kind of an
object (``Page``, ``geometry.bbox``, the SVG and PDF export, the agent's
summaries and ``find``) looks the kind up here instead. The procedure for a new
kind is ``AProjects/guides/adding-an-object-kind.md``.

This module sits below ``types``: it imports nothing from apeSketch but
``errors``, so every kind module can import it.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, Self

from apeSketch.errors import DocumentError

if TYPE_CHECKING:
    from apeSketch.kinds._render import PdfOut, SvgOut

ObjectKind = str
"""A registered kind name (``"stroke"``, ``"image"``, ``"text"``, ...)."""


class PageObject(Protocol):
    """What every object on a page carries: the common envelope (ADR 0016, spec 0.1)."""

    author: str
    layer: str
    locked: bool
    z: int
    group_id: str | None

    @property
    def id(self) -> str: ...

    @property
    def kind(self) -> ObjectKind: ...

    def copy(self) -> Self: ...

    def to_dict(self) -> dict[str, object]: ...


@dataclass(frozen=True, slots=True)
class BBox:
    """Axis-aligned box. ``min_*`` <= ``max_*``."""

    min_x: float
    min_y: float
    max_x: float
    max_y: float

    @property
    def width(self) -> float:
        return self.max_x - self.min_x

    @property
    def height(self) -> float:
        return self.max_y - self.min_y

    def union(self, other: BBox) -> BBox:
        return BBox(
            min(self.min_x, other.min_x),
            min(self.min_y, other.min_y),
            max(self.max_x, other.max_x),
            max(self.max_y, other.max_y),
        )

    def intersects(self, other: BBox) -> bool:
        return not (
            other.min_x > self.max_x
            or other.max_x < self.min_x
            or other.min_y > self.max_y
            or other.max_y < self.min_y
        )

    def to_dict(self) -> dict[str, float]:
        return {"x": self.min_x, "y": self.min_y, "width": self.width, "height": self.height}

    @classmethod
    def from_rect(cls, x: float, y: float, width: float, height: float) -> BBox:
        return cls(min(x, x + width), min(y, y + height), max(x, x + width), max(y, y + height))


# ---------------------------------------------------------------- the envelope


def envelope_dict(obj_id: str, kind: str, *, z: int, group_id: str | None) -> dict[str, object]:
    """The envelope fields every object's ``to_dict`` starts with."""
    return {"id": obj_id, "kind": kind, "z": z, "group_id": group_id}


def parse_envelope(
    data: dict[str, object], *, kind: str, legacy_key: str
) -> tuple[str, int, str | None]:
    """Read ``id`` / ``<kind>_id``, ``kind``, ``z`` and ``group_id`` from an object dict."""
    legacy = data.get(legacy_key)
    new_id = data.get("id")
    obj_id = legacy if legacy is not None else new_id
    if not isinstance(obj_id, str) or obj_id == "":
        raise ValueError(f"{legacy_key} must be a non-empty string")
    if new_id is not None and new_id != obj_id:
        raise ValueError(f"id {new_id!r} does not match {legacy_key} {obj_id!r}")
    raw_kind = data.get("kind", kind)
    if raw_kind != kind:
        raise ValueError(f"object {obj_id!r} has kind {raw_kind!r}, expected {kind!r}")
    z = data.get("z", 0)
    if not isinstance(z, int) or isinstance(z, bool):
        raise ValueError(f"object {obj_id!r}: z must be an int")
    group_id = data.get("group_id")
    if group_id is not None and (not isinstance(group_id, str) or group_id == ""):
        raise ValueError(f"object {obj_id!r}: group_id must be null or a non-empty string")
    return obj_id, z, group_id


# ---------------------------------------------------------------- the registry


@dataclass(frozen=True, slots=True)
class KindSpec:
    """Everything apeSketch's Python side needs to know about one kind of object.

    ``name``
        The ``kind`` of the envelope, and the ``<kind>`` of ``<kind>:<id>``
        selection keys on the board.
    ``cls``
        The object class. It has ``KIND = name`` and the envelope fields.
    ``collection``
        The page's map of these objects: the key in a saved page
        (``"strokes"``) and the name ``Page`` uses for it.
    ``id_field``
        The legacy ``<kind>_id`` field the object and its ops carry.
    ``from_dict``
        Parse one saved object; raises ``ValueError`` on a bad one.
    ``bbox``
        The object's box as stored, or ``None`` when it has none
        (``geometry.bbox``).
    ``drawn_bbox``
        The box the export draws into, when it differs from ``bbox`` (text:
        its measured layout). ``fit="content"`` and ``page_bounds`` use it.
    ``svg`` / ``pdf``
        Draw the object into an export (``export.page_to_svg``, which PNG
        rasterises, and ``export.page_to_pdf``). ``None`` draws nothing.
    ``summary``
        Kind-specific fields of the agent's ``page_get`` / ``find`` entry,
        given the object's entry in the snapshot's ``layout`` map (``{}``
        when it has none).
    ``search_text``
        The text ``find(text=...)`` searches; ``None`` when the kind has none.
    ``layout``
        The object's entry in the snapshot's ``layout`` map
        (``textlayout.page_layout``): how its text was measured and wrapped.
        ``None`` when the kind lays out no text.
    ``move``
        Translate the object by ``(dx, dy)`` in place (the generic ``move`` op,
        a frame carrying its children). ``None``: the object's ``x`` and ``y``
        are shifted, which suits every box kind; a kind with neither cannot be
        moved by ``move``.
    ``children``
        The ids the object carries with it when it moves (a frame's children).
        ``None`` for a kind that holds no other objects.
    ``hides``
        The ids the object keeps from being drawn (a collapsed frame's
        children). ``None`` for a kind that hides nothing.
    ``forget``
        Drop a reference to an object that left the page (``Page.remove``
        calls it on every object of the kind). ``None`` for a kind that refers
        to no other object.
    ``attach``
        The object is on ``page`` (stored there, or the page was made, loaded
        or copied with it): a kind whose geometry is derived from other
        objects keeps the page to read them (connectors). ``None`` otherwise.
    ``binds``
        The ids the object is bound to (a connector's bound ends): erasing one
        of them changes this object, so an erasing op's footprint names it
        (``ops._base.op_ids``, ``OpIds.dependents``). ``None`` for most kinds.
    ``pin`` / ``release``
        Around an op that erases something (``Document._dispatch``), for the
        objects bound to what it erases: ``pin(obj)`` notes where the
        object's bound ends are now (falsy when it has none), and after the
        op ``release(obj, pinned)`` frees each end whose object left the page
        at the noted point (``structure.pin_bindings`` / ``release_bindings``).
        Pinning routes the object, which measures what it is bound to, so it
        never runs for an op that erases nothing.
    ``restore_parts``
        For a kind whose ops change it *in part* (a table's cells, rows and
        columns; ``ops._base.part_id``): ``restore_parts(obj, before, parts)``
        puts the named parts of ``obj`` back as they are in ``before`` (the
        object as a revision found it) and leaves every other part alone, so
        rolling one revision back keeps what later revisions wrote elsewhere
        in the object (``apeSketch.revert``). ``parts`` are the part names
        without the object id (``"r1/c2"``). ``None``: the object is only
        ever rolled back whole.
    """

    name: ObjectKind
    cls: type[Any]
    collection: str
    id_field: str
    from_dict: Callable[[dict[str, object]], Any]
    bbox: Callable[[Any], BBox | None]
    drawn_bbox: Callable[[Any], BBox | None] | None = None
    svg: Callable[[Any, SvgOut], None] | None = None
    pdf: Callable[[Any, PdfOut], None] | None = None
    summary: Callable[[Any, Mapping[str, Any]], dict[str, Any]] | None = None
    search_text: Callable[[Any], str | None] | None = None
    layout: Callable[[Any], dict[str, object]] | None = None
    move: Callable[[Any, float, float], None] | None = None
    children: Callable[[Any], tuple[str, ...]] | None = None
    hides: Callable[[Any], tuple[str, ...]] | None = None
    forget: Callable[[Any, str], None] | None = None
    attach: Callable[[Any, Any], None] | None = None
    binds: Callable[[Any], tuple[str, ...]] | None = None
    pin: Callable[[Any], Any] | None = None
    release: Callable[[Any, Any], None] | None = None
    restore_parts: Callable[[Any, Any, tuple[str, ...]], None] | None = None


_KINDS: dict[str, KindSpec] = {}
_BY_CLASS: dict[type[Any], KindSpec] = {}


def register_kind(spec: KindSpec) -> KindSpec:
    """Add ``spec`` to the registry (a kind module's last line). Refuses a clash."""
    if getattr(spec.cls, "KIND", None) != spec.name:
        raise TypeError(f"{spec.cls.__name__}.KIND must be {spec.name!r}")
    for other in _KINDS.values():
        clash = (
            other.name == spec.name
            or other.collection == spec.collection
            or other.id_field == spec.id_field
            or other.cls is spec.cls
        )
        if clash:
            raise TypeError(f"kind {spec.name!r} clashes with registered kind {other.name!r}")
    _KINDS[spec.name] = spec
    _BY_CLASS[spec.cls] = spec
    return spec


def kind_specs() -> tuple[KindSpec, ...]:
    """Every registered kind, in registration order (the order of saved page maps)."""
    return tuple(_KINDS.values())


def kind_names() -> tuple[ObjectKind, ...]:
    """Every registered kind name, in registration order."""
    return tuple(_KINDS)


def kind_spec(name: str) -> KindSpec:
    """The kind called ``name``; ``DocumentError`` for an unknown one."""
    spec = _KINDS.get(name)
    if spec is None:
        raise DocumentError(f"unknown object kind {name!r}")
    return spec


def spec_of(obj: object) -> KindSpec:
    """The kind of the page object ``obj``; ``DocumentError`` for an unregistered type."""
    spec = _BY_CLASS.get(type(obj))
    if spec is None:
        raise DocumentError(f"{type(obj).__name__} is not a registered page object kind")
    return spec


def spec_for_class(cls: type[Any]) -> KindSpec:
    """The kind whose object class is ``cls``; ``DocumentError`` when none is."""
    spec = _BY_CLASS.get(cls)
    if spec is None:
        raise DocumentError(f"{cls.__name__} is not a registered page object kind")
    return spec
