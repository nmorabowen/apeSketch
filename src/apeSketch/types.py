"""The page and the objects it holds.

Each kind of object lives in its own module under ``apeSketch.kinds``
(``stroke``, ``image``, ``text``, ``shape``) and registers itself there; this module
re-exports their classes and defines the ``Page`` that holds them.

Every object on a page shares one envelope (ADR 0016, spec 0.1):

``id``
    Stable id, unique on its page across every kind. Kept as the legacy
    ``<kind>_id`` field too (``stroke_id``, ``image_id``, ``text_id``), which
    the ops and ``board.js`` use.
``kind``
    A registered kind name (``apeSketch.kinds.kind_names()``).
``author``, ``layer``, ``locked``
    As before; strokes gain ``locked``.
``z``
    Integer stacking key. It increases strictly along ``Page.z_order``
    (bottom first); a new object gets the top of the stack; transforms keep it.
``group_id``
    The group the object is in, or ``None``. A group is the set of objects
    sharing that id; it is not an object itself (``apeSketch.structure``).
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, TypeVar, cast

from apeSketch.errors import DocumentError
from apeSketch.kinds import (
    KindSpec,
    ObjectKind,
    PageObject,
    kind_names,
    kind_spec,
    kind_specs,
    spec_for_class,
    spec_of,
)
from apeSketch.kinds.connector import ConnectorEnd, ConnectorObject
from apeSketch.kinds.dimension import DimensionObject
from apeSketch.kinds.equation import EquationObject
from apeSketch.kinds.frame import FrameObject
from apeSketch.kinds.image import ImageObject
from apeSketch.kinds.question import QuestionObject
from apeSketch.kinds.scale import ScaleObject
from apeSketch.kinds.shape import ShapeObject
from apeSketch.kinds.stroke import InkPoint, Stroke, StrokeStyle
from apeSketch.kinds.table import TableObject
from apeSketch.kinds.text import (
    TextBlock,
    TextObject,
    TextRun,
    blocks_from_plain_content,
    flatten_blocks,
    parse_blocks,
)
from apeSketch.kinds.viewsuggestion import ViewSuggestionObject

__all__ = [
    "OBJECT_KINDS",
    "ConnectorEnd",
    "ConnectorObject",
    "EquationObject",
    "ImageObject",
    "InkPoint",
    "ObjectKind",
    "Page",
    "PageObject",
    "QuestionObject",
    "ShapeObject",
    "Stroke",
    "StrokeStyle",
    "TableObject",
    "TextBlock",
    "TextObject",
    "TextRun",
    "blocks_from_plain_content",
    "flatten_blocks",
    "parse_blocks",
]

OBJECT_KINDS: tuple[ObjectKind, ...] = kind_names()
"""Every registered kind name, in registration order."""

V0_DRAW_ORDER: tuple[tuple[ObjectKind, str], ...] = (
    ("image", "image_order"),
    ("text", "text_order"),
    ("stroke", "stroke_order"),
)
"""Schema v0's kinds and order lists, in the order ``export.page_to_svg`` drew v0 pages.

v0 is closed: a kind registered later never appears in a v0 file.
"""

V0_COLLECTIONS: frozenset[str] = frozenset({"strokes", "images", "texts"})
"""The per-kind maps every saved page carries, even empty (schema v0 and pre-Phase-1 v1).

A kind registered later writes its map only when it holds something, so
re-saving a file that never used it gives the same bytes (``Page.to_dict``).
"""

_log = logging.getLogger(__name__)

_T = TypeVar("_T")


def _float_field(data: dict[str, object], key: str, default: float) -> float:
    value = data.get(key, default)
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(f"page {key} must be a number")
    return float(value)


def _page_name(data: dict[str, object]) -> str:
    """A saved page's name; anything but a string reads as no name (a board always opens)."""
    value = data.get("name", "")
    return value.strip() if isinstance(value, str) else ""


def _object_dict(raw: object, what: str) -> dict[str, dict[str, object]]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f"{what} must be an object")
    out: dict[str, dict[str, object]] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, dict):
            raise ValueError(f"invalid {what} entry")
        out[key] = {str(k): v for k, v in value.items()}
    return out


def _id_list(raw: object, what: str) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError(f"{what} must be a list")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str):
            raise ValueError(f"{what} entries must be strings")
        out.append(item)
    return out


def _empty_collections() -> dict[ObjectKind, dict[str, PageObject]]:
    return {name: {} for name in kind_names()}


@dataclass(slots=True)
class Page:
    """One page: a map of objects per kind plus a single z-ordered id list.

    ``z_order`` is the draw order, bottom first, across every kind. It lists
    each object on the page exactly once; ids are unique across kinds.
    ``by_kind`` maps each registered kind name to its objects, keyed by id;
    ``strokes`` / ``images`` / ``texts`` (and ``of_kind(cls)`` for any kind)
    are those maps. ``stroke_order`` / ``image_order`` / ``text_order`` are
    read-only views of ``z_order`` filtered by kind (schema v0 stored them; v1
    does not).
    """

    page_id: str
    width: float = 1280.0
    height: float = 800.0
    background: str = "#f4f0e6"
    z_order: list[str] = field(default_factory=list[str])
    by_kind: dict[ObjectKind, dict[str, PageObject]] = field(default_factory=_empty_collections)
    name: str = ""
    """The page's name as the board shows it (spec item 17); ``""`` when it has none."""
    # Each object this page has erased, as it was saved (id -> ``to_dict()``),
    # so a person's undo may bring an agent's object back, unchanged, under its
    # own author (``Document.may_restore``). An entry goes when the id is on the
    # page again. Kept in memory only: never saved, not compared.
    erased: dict[str, dict[str, object]] = field(
        default_factory=dict[str, dict[str, object]], compare=False, repr=False
    )
    # How many times the draw order may have been permuted: ``restack`` with
    # another order, ``shift``, and an id this page erased coming back (it may
    # land at another depth). A revision's record reads it to know whether
    # anything changed place (``Document``); kept in memory only: never saved,
    # not compared.
    shuffles: int = field(default=0, compare=False, repr=False)

    def __post_init__(self) -> None:
        for name in kind_names():
            self.by_kind.setdefault(name, {})
        # Kinds that read other objects (a connector's bound ends) keep this page.
        for spec in kind_specs():
            if spec.attach is not None:
                for obj in self.by_kind[spec.name].values():
                    spec.attach(obj, self)

    # ---- per-kind maps

    def of_kind(self, cls: type[_T]) -> dict[str, _T]:
        """The map of objects of class ``cls`` (a registered kind), keyed by id."""
        return cast("dict[str, _T]", self.by_kind[spec_for_class(cls).name])

    def collection(self, kind: ObjectKind) -> dict[str, PageObject]:
        """The map of objects of the kind called ``kind``, keyed by id."""
        return self.by_kind[kind_spec(kind).name]

    @property
    def strokes(self) -> dict[str, Stroke]:
        return self.of_kind(Stroke)

    @property
    def images(self) -> dict[str, ImageObject]:
        return self.of_kind(ImageObject)

    @property
    def texts(self) -> dict[str, TextObject]:
        return self.of_kind(TextObject)

    @property
    def shapes(self) -> dict[str, ShapeObject]:
        return self.of_kind(ShapeObject)

    @property
    def frames(self) -> dict[str, FrameObject]:
        return self.of_kind(FrameObject)

    @property
    def equations(self) -> dict[str, EquationObject]:
        return self.of_kind(EquationObject)

    @property
    def connectors(self) -> dict[str, ConnectorObject]:
        return self.of_kind(ConnectorObject)

    @property
    def tables(self) -> dict[str, TableObject]:
        return self.of_kind(TableObject)

    @property
    def view_suggestions(self) -> dict[str, ViewSuggestionObject]:
        return self.of_kind(ViewSuggestionObject)

    @property
    def questions(self) -> dict[str, QuestionObject]:
        return self.of_kind(QuestionObject)

    @property
    def scales(self) -> dict[str, ScaleObject]:
        return self.of_kind(ScaleObject)

    @property
    def dimensions(self) -> dict[str, DimensionObject]:
        return self.of_kind(DimensionObject)

    # ---- queries

    def order_of(self, kind: ObjectKind) -> list[str]:
        """The ids of one kind, in draw order."""
        objs = self.collection(kind)
        return [oid for oid in self.z_order if oid in objs]

    @property
    def stroke_order(self) -> list[str]:
        return self.order_of("stroke")

    @property
    def image_order(self) -> list[str]:
        return self.order_of("image")

    @property
    def text_order(self) -> list[str]:
        return self.order_of("text")

    def get(self, obj_id: str) -> PageObject | None:
        for objs in self.by_kind.values():
            obj = objs.get(obj_id)
            if obj is not None:
                return obj
        return None

    def kind_of(self, obj_id: str) -> ObjectKind | None:
        obj = self.get(obj_id)
        return None if obj is None else obj.kind

    def objects(self) -> list[PageObject]:
        """Every object in draw order (bottom first)."""
        out: list[PageObject] = []
        for oid in self.z_order:
            obj = self.get(oid)
            if obj is not None:
                out.append(obj)
        return out

    def top_z(self) -> int | None:
        if not self.z_order:
            return None
        top = self.get(self.z_order[-1])
        return None if top is None else top.z

    def copy(self) -> Page:
        """An independent copy: changing it, or any object on it, leaves this page alone.

        ``Document.apply_batch`` applies a batch to such a copy and swaps it in
        only when every op succeeded. Every kind is copied by its own ``copy``.
        """
        return Page(
            page_id=self.page_id,
            width=self.width,
            height=self.height,
            background=self.background,
            name=self.name,
            z_order=list(self.z_order),
            by_kind={
                name: {oid: obj.copy() for oid, obj in objs.items()}
                for name, objs in self.by_kind.items()
            },
            erased=dict(self.erased),
            shuffles=self.shuffles,
        )

    # ---- mutation (the Document calls these; ops are the only writer)

    def add(self, obj: PageObject) -> None:
        """Put ``obj`` on top of the stack. Refuses an id already on this page."""
        self._refuse_known_id(obj.id)
        top = self.top_z()
        obj.z = 0 if top is None else top + 1
        self._store(obj)
        self.z_order.append(obj.id)

    def insert_above(self, obj: PageObject, ref_id: str) -> None:
        """Put ``obj`` directly above ``ref_id`` in the z-order, not on top.

        Refuses an id already on the page and a ``ref_id`` that is not on it,
        before changing anything. Every z after the insert is renumbered
        (``z`` is the position in ``z_order``).
        """
        self._refuse_known_id(obj.id)
        if ref_id not in self.z_order:
            raise DocumentError(f"unknown object {ref_id!r} on page {self.page_id!r}")
        self._store(obj)
        self.z_order.insert(self.z_order.index(ref_id) + 1, obj.id)
        self.restack(list(self.z_order))

    def _refuse_known_id(self, obj_id: str) -> None:
        existing = self.kind_of(obj_id)
        if existing is not None:
            raise DocumentError(
                f"id {obj_id!r} already exists on page {self.page_id!r} as {existing}"
            )
        # A group id is never an object id (apeSketch.structure).
        for objs in self.by_kind.values():
            for obj in objs.values():
                if obj.group_id == obj_id:
                    raise DocumentError(
                        f"id {obj_id!r} is a group on page {self.page_id!r}"
                    )

    def holder_of(self, obj_id: str) -> PageObject | None:
        """The object holding ``obj_id`` (a frame, through ``KindSpec.children``), or ``None``."""
        for spec in kind_specs():
            hook = spec.children
            if hook is None:
                continue
            for other in self.by_kind[spec.name].values():
                if other.id != obj_id and obj_id in hook(other):
                    return other
        return None

    def _store(self, obj: PageObject) -> None:
        spec = spec_of(obj)
        self.by_kind[spec.name][obj.id] = obj
        if self.erased.pop(obj.id, None) is not None:
            # Erased and back, perhaps at another depth (a rollback, or an erase and
            # an add in one batch): the revision's records must look at the order.
            self.shuffles += 1
        if spec.attach is not None:
            spec.attach(obj, self)

    def place(self, obj: PageObject, index: int) -> None:
        """Put ``obj`` back in the stack at ``index`` of ``z_order``, as it is (a rollback).

        Refuses an id already on the page. ``obj.z`` is kept when it still
        fits between its new neighbours, so an object erased and put back
        saves byte for byte; otherwise every z is renumbered (``restack``).
        """
        self._refuse_known_id(obj.id)
        index = max(0, min(index, len(self.z_order)))
        self._store(obj)
        self.z_order.insert(index, obj.id)
        self._settle_z(index)

    def place_all(self, objs: Sequence[PageObject]) -> None:
        """Put ``objs`` on top of the stack, in order, as they are but for ``z`` (a restore).

        ``place`` for many at once: the page is read once, not once per object,
        so bringing back a few thousand erased objects stays quick. Refuses,
        before changing anything, an id already on the page or used by a group.
        """
        names = {obj.id for obj in objs}
        groups = {
            obj.group_id for held in self.by_kind.values() for obj in held.values()
        }
        for name in names:
            if self.kind_of(name) is not None or name in groups:
                self._refuse_known_id(name)
        if len(names) != len(objs):
            raise DocumentError(f"the same id twice on page {self.page_id!r}")
        top = self.top_z()
        z = -1 if top is None else top
        for obj in objs:
            z += 1
            obj.z = z
            self._store(obj)
            self.z_order.append(obj.id)

    def swap(self, obj: PageObject) -> None:
        """Replace the object whose id is ``obj.id`` with ``obj``, where it is in the stack."""
        old = self.get(obj.id)
        if old is None:
            raise DocumentError(f"unknown object {obj.id!r} on page {self.page_id!r}")
        if old.kind != obj.kind:
            del self.by_kind[old.kind][obj.id]
        obj.z = old.z
        self._store(obj)

    def shift(self, obj_id: str, index: int) -> None:
        """Move ``obj_id`` to ``index`` of ``z_order`` (counted without it); z follows."""
        if obj_id not in self.z_order:
            raise DocumentError(f"unknown object {obj_id!r} on page {self.page_id!r}")
        at = self.z_order.index(obj_id)
        index = max(0, min(index, len(self.z_order) - 1))
        if at == index:
            return
        self.z_order.pop(at)
        self.z_order.insert(index, obj_id)
        self.shuffles += 1
        self._settle_z(index)

    def _settle_z(self, index: int) -> None:
        """Renumber every z unless the object at ``index`` already sits between its neighbours."""
        obj = self.get(self.z_order[index])
        assert obj is not None
        below = self.get(self.z_order[index - 1]) if index > 0 else None
        above = self.get(self.z_order[index + 1]) if index + 1 < len(self.z_order) else None
        if (below is None or below.z < obj.z) and (above is None or obj.z < above.z):
            return
        for z, oid in enumerate(self.z_order):
            item = self.get(oid)
            assert item is not None
            item.z = z

    def remove(self, obj_id: str, *, force: bool = False) -> PageObject:
        """Take ``obj_id`` off the page. A locked frame holding it refuses, before any change
        (not with ``force``: a rollback takes back what its revision put there)."""
        obj = self.get(obj_id)
        if obj is None:
            raise DocumentError(f"unknown object {obj_id!r} on page {self.page_id!r}")
        holder = None if force else self.holder_of(obj_id)
        if holder is not None and holder.locked:
            raise DocumentError(
                f"{holder.kind} {holder.id!r} is locked and holds {obj_id!r} "
                "(unlock the frame to take it out)"
            )
        del self.by_kind[obj.kind][obj_id]
        self.z_order.remove(obj_id)
        self.erased[obj_id] = obj.to_dict()
        # Objects that refer to it (a frame's children) let it go.
        for spec in kind_specs():
            if spec.forget is not None:
                for other in self.by_kind[spec.name].values():
                    spec.forget(other, obj_id)
        return obj

    def clear(self) -> None:
        for objs in self.by_kind.values():
            for oid, obj in objs.items():
                self.erased[oid] = obj.to_dict()
            objs.clear()
        self.z_order.clear()

    def retain(self, keep: Collection[str]) -> None:
        """Remove every object not in ``keep``, in one pass (``clear_page`` keeping locked ones).

        Objects that refer to a removed one let it go (``KindSpec.forget``), as
        ``remove`` does; the kept objects keep their draw order and z.
        """
        kept = set(keep)
        if not kept:
            self.clear()
            return
        gone: list[str] = []
        for objs in self.by_kind.values():
            drop = [oid for oid in objs if oid not in kept]
            for oid in drop:
                self.erased[oid] = objs[oid].to_dict()
                del objs[oid]
            gone.extend(drop)
        if not gone:
            return
        self.z_order = [oid for oid in self.z_order if oid in kept]
        for spec in kind_specs():
            if spec.forget is None or spec.children is None:
                continue
            for other in self.by_kind[spec.name].values():
                for child in spec.children(other):
                    if child not in kept:
                        spec.forget(other, child)

    def restack(self, order: list[str]) -> None:
        """Replace the draw order with ``order`` (a permutation) and renumber z 0..n-1."""
        if sorted(order) != sorted(self.z_order):
            raise DocumentError("restack needs a permutation of the page's ids")
        if order != self.z_order:
            self.shuffles += 1
        self.z_order = list(order)
        for z, oid in enumerate(self.z_order):
            obj = self.get(oid)
            assert obj is not None
            obj.z = z

    # ---- JSON

    def to_dict(self) -> dict[str, object]:
        out: dict[str, object] = {
            "page_id": self.page_id,
            "width": self.width,
            "height": self.height,
            "background": self.background,
            "z_order": list(self.z_order),
        }
        if self.name:
            out["name"] = self.name  # absent when unnamed: an older file re-saves byte for byte
        for spec in kind_specs():
            objs = self.by_kind[spec.name]
            if not objs and spec.collection not in V0_COLLECTIONS:
                continue  # a later kind, unused: a pre-Phase-1 file re-saves byte for byte
            out[spec.collection] = {
                oid: objs[oid].to_dict() for oid in self.z_order if oid in objs
            }
        return out

    @staticmethod
    def _header(data: dict[str, object]) -> tuple[str, float, float, str]:
        page_id = data.get("page_id")
        if not isinstance(page_id, str) or page_id == "":
            raise ValueError("page_id must be a non-empty string")
        width = _float_field(data, "width", 1280.0)
        height = _float_field(data, "height", 800.0)
        background = data.get("background", "#f4f0e6")
        if not isinstance(background, str) or background == "":
            raise ValueError("background must be a non-empty string")
        return page_id, width, height, background

    @staticmethod
    def _collections(
        page_id: str, data: dict[str, object]
    ) -> dict[ObjectKind, dict[str, PageObject]]:
        """Every kind's map, parsed; an id used by two kinds is refused."""
        by_kind: dict[ObjectKind, dict[str, PageObject]] = {
            spec.name: _keyed(data.get(spec.collection), spec) for spec in kind_specs()
        }
        _refuse_shared_ids(page_id, by_kind)
        return by_kind

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> Page:
        """Load a page in either shape: v1 (``z_order``) or v0 (three order lists)."""
        data = _without_slashes(data)
        if "z_order" not in data:
            return cls.from_v0_dict(data)
        page_id, width, height, background = cls._header(data)
        name = _page_name(data)
        by_kind = cls._collections(page_id, data)
        order = _id_list(data.get("z_order"), "z_order")
        known: dict[str, PageObject] = {}
        for objs in by_kind.values():
            known.update(objs)
        if len(set(order)) != len(order):
            dupes = sorted({oid for oid in order if order.count(oid) > 1})
            raise DocumentError(f"page {page_id!r}: z_order repeats {', '.join(dupes)}")
        unknown = [oid for oid in order if oid not in known]
        if unknown:
            raise DocumentError(f"page {page_id!r}: z_order names unknown ids {unknown}")
        missing = [oid for oid in known if oid not in order]
        if missing:
            raise DocumentError(f"page {page_id!r}: z_order misses ids {missing}")
        page = cls(
            page_id=page_id,
            width=width,
            height=height,
            background=background,
            z_order=order,
            by_kind=by_kind,
            name=name,
        )
        zs = [known[oid].z for oid in order]
        if any(b <= a for a, b in zip(zs, zs[1:])):
            # Stored z disagrees with the list; the list is the draw order.
            page.restack(order)
        page.repair_structure()
        return page

    @classmethod
    def from_v0_dict(cls, data: dict[str, object]) -> Page:
        """Map a schema-v0 page to one z-order: images, then text, then strokes.

        That is the order ``export.page_to_svg`` drew v0 pages in. Within
        each kind the v0 order list wins; objects it misses follow in map order.
        """
        data = _without_slashes(data)
        page_id, width, height, background = cls._header(data)
        by_kind = cls._collections(page_id, data)
        order: list[str] = []
        v0_kinds = {kind for kind, _ in V0_DRAW_ORDER}
        later = tuple((name, "") for name in by_kind if name not in v0_kinds)
        for kind, key in (*V0_DRAW_ORDER, *later):
            objs = by_kind[kind]
            listed = [oid for oid in _id_list(data.get(key), key) if oid in objs] if key else []
            seen: set[str] = set()
            for oid in [*listed, *objs]:
                if oid not in seen:
                    seen.add(oid)
                    order.append(oid)
        page = cls(
            page_id=page_id,
            width=width,
            height=height,
            background=background,
            z_order=list(order),
            by_kind=by_kind,
            name=_page_name(data),
        )
        page.restack(order)
        page.repair_structure()
        return page

    def repair_structure(self) -> list[str]:
        """Mend frame membership and group ids a loaded file got wrong; say what changed.

        The ops never produce these, but a hand-edited or foreign file can, and
        refusing to open someone's board is worse than mending it. Each repair
        is logged as a warning and returned:

        - a frame child that is not on the page, or the frame itself, is dropped;
        - a child held by two frames stays in the first (draw order) only;
        - a child that would close a loop (a frame inside itself) is dropped;
        - a group id equal to an object id is renamed to a free id.
        """
        notes: list[str] = []
        holder_of: dict[str, str] = {}
        held: dict[str, list[str]] = {}
        for oid in self.z_order:
            obj = self.get(oid)
            if obj is None:
                continue
            spec = spec_of(obj)
            if spec.children is None or spec.forget is None:
                continue
            for child in list(spec.children(obj)):
                problem = ""
                if child == oid:
                    problem = "lists itself"
                elif self.get(child) is None:
                    problem = "names a missing object"
                elif child in holder_of:
                    problem = f"is also held by {holder_of[child]!r}"
                elif _reaches(held, child, oid):
                    problem = "would hold a frame that holds it"
                if problem:
                    spec.forget(obj, child)
                    notes.append(f"frame {oid!r}: child {child!r} {problem}; dropped")
                    continue
                holder_of[child] = oid
                held.setdefault(oid, []).append(child)
        taken = {gid for gid in (o.group_id for o in self.objects()) if gid is not None}
        for gid in sorted(taken):
            if self.get(gid) is None:
                continue
            n = 1
            while f"{gid}-group{n}" in taken or self.get(f"{gid}-group{n}") is not None:
                n += 1
            new = f"{gid}-group{n}"
            taken.add(new)
            for obj in self.objects():
                if obj.group_id == gid:
                    obj.group_id = new
            notes.append(f"group {gid!r} is also an object id; renamed {new!r}")
        for note in notes:
            _log.warning("page %r: %s", self.page_id, note)
        return notes


def _reaches(held: Mapping[str, list[str]], start: str, target: str) -> bool:
    """Whether ``target`` is ``start`` or held by it through ``held``, at any depth."""
    todo = [start]
    seen: set[str] = set()
    while todo:
        name = todo.pop()
        if name == target:
            return True
        if name in seen:
            continue
        seen.add(name)
        todo.extend(held.get(name, ()))
    return False


def _keyed(raw: object, spec: KindSpec) -> dict[str, PageObject]:
    """Parse one kind's map; each key must equal its object's id."""
    parse: Callable[[dict[str, object]], PageObject] = spec.from_dict
    out: dict[str, PageObject] = {}
    for key, value in _object_dict(raw, spec.collection).items():
        obj = parse(value)
        if obj.id != key:
            raise ValueError(f"{spec.collection} entry keyed {key!r} has id {obj.id!r}")
        out[key] = obj
    return out


_ID_LISTS = frozenset({"z_order", "children", *(key for _, key in V0_DRAW_ORDER)})
"""Saved fields that list object ids (the draw order, a frame's children, v0's orders)."""


def _without_slashes(data: dict[str, object]) -> dict[str, object]:
    """``data`` with every object and group id that holds ``/`` renamed (``/`` -> ``-``).

    Since the part ids of spec item 13, ``/`` separates an object from a part
    of it in the journal (``ops._base.require_id`` refuses it in a new id). A
    file saved before may hold such an id; it loads under a new name, free on
    the page, and every reference to it follows: map keys, ``id`` and
    ``*_id`` fields (a connector end's ``object_id``, ``group_id``), and the
    lists of ids (``z_order``, a frame's ``children``). Text is not touched.
    ``data`` is returned as it is when nothing needs renaming.
    """
    used: set[str] = set()
    for spec in kind_specs():
        objs = data.get(spec.collection)
        if not isinstance(objs, dict):
            continue
        for key, obj in cast("dict[object, object]", objs).items():
            if isinstance(key, str):
                used.add(key)
            if isinstance(obj, dict):
                group = cast("dict[str, object]", obj).get("group_id")
                if isinstance(group, str):
                    used.add(group)
    bad = sorted(oid for oid in used if "/" in oid)
    if not bad:
        return data
    rename: dict[str, str] = {}
    for old in bad:
        base = old.replace("/", "-")
        new, n = base, 2
        while new in used:
            new, n = f"{base}-{n}", n + 1
        used.add(new)
        rename[old] = new
    _log.warning("page ids renamed on load (an id may not hold '/'): %s", rename)

    def fix(value: object, key: str | None) -> object:
        if isinstance(value, dict):
            return {
                (rename.get(k, k) if isinstance(k, str) and key in collections else k): fix(
                    v, k if isinstance(k, str) else None
                )
                for k, v in cast("dict[object, object]", value).items()
            }
        if isinstance(value, list):
            items = cast("list[object]", value)
            if key in _ID_LISTS:
                return [rename.get(v, v) if isinstance(v, str) else fix(v, None) for v in items]
            return [fix(v, None) for v in items]
        if isinstance(value, str) and key is not None and (key == "id" or key.endswith("_id")):
            return rename.get(value, value)
        return value

    collections = {spec.collection for spec in kind_specs()}
    return cast("dict[str, object]", fix(data, None))


def _refuse_shared_ids(page_id: str, by_kind: Mapping[ObjectKind, Mapping[str, Any]]) -> None:
    counts = Counter(oid for objs in by_kind.values() for oid in objs)
    shared = sorted(oid for oid, n in counts.items() if n > 1)
    if shared:
        raise DocumentError(f"page {page_id!r} uses the same id for two kinds: {', '.join(shared)}")
