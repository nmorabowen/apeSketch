"""Op registry and shared parsing helpers.

Every op class declares its wire name as ``kind`` and registers itself
with :func:`register`. ``op_from_dict`` dispatches through the registry,
so adding an op never touches a central if/elif chain.

Every op class also declares its ``footprint``: which wire fields name the
object it creates and the objects it reads or writes. Batches use it to
assign ids, resolve ``$<index>`` references, detect a stale base revision
and check ``allow_foreign`` (:func:`resolve_batch`, :func:`op_ids`).
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar, Protocol, TypeVar, cast

from apeSketch import limits
from apeSketch.errors import BatchError, DocumentError
from apeSketch.kinds import kind_specs, spec_of
from apeSketch.types import InkPoint, Page


@dataclass(frozen=True, slots=True)
class Footprint:
    """What an op class touches, by wire field name.

    ``creates``
        Field holding the id of the object the op puts on the page.
    ``targets``
        Fields holding the id (a string) or ids (a list) of objects that
        must already exist and that the op reads, edits, moves or erases.
    ``whole_page``
        The op changes the page as a whole (``clear_page``,
        ``set_background``): a batch based on an earlier revision that works
        on that page is stale.
    ``every_object``
        The op may erase any object on the page (``clear_page``): it is stale
        when anything on the page changed. Its ``expand`` names what it
        erases (not the locked objects it keeps); an agent needs
        ``allow_foreign`` for each of those that is not its own.
    ``pen``
        Live ink (``begin_stroke``, ``append_points``, ``end_stroke``): never
        refused as stale.
    ``edits``
        The target fields whose objects the op changes (moves, restyles,
        erases): a locked object there refuses the op (spec item 10). ``None``
        means every target field, plus what the op carries (``expand``); ``()``
        means the op never meets a lock (``set_lock``, ``reorder``, ``group``).
    ``edits_expanded``
        With ``edits`` a tuple: the ids ``expand`` returns are changed too
        (``set_frame`` / ``add_frame`` take a child out of its old frame, so a
        locked old frame refuses them).
    ``refs``
        Fields naming an object the op only places itself against (``reorder``'s
        ``above``) or binds to (a connector's ends: a field holding an object
        whose ``object_id`` names it): a ``$<index>`` reference resolves there,
        but the object is not read, edited, locked or checked for
        ``allow_foreign``.
    ``erases``
        The op takes its targets (and what it carries) off the page. Objects
        bound to them (a connector's ends, ``KindSpec.binds``) change as a
        consequence: they are the op's ``dependents`` (:func:`op_ids`), journaled
        and checked for staleness, but neither locked nor checked for
        ``allow_foreign``. An op that erases only sometimes defines
        ``erased(self, page) -> tuple[str, ...]`` instead.

    ``within``
        Fields holding the id of an object the op changes only *in part* (a
        table's cell, row or column). The lock and ``allow_foreign`` are checked
        on it as on a target and a ``$<index>`` reference resolves there, but
        the object as a whole is not a staleness target and is not journaled:
        the op names the parts it writes with ``expand`` and the parts it only
        depends on with ``reads`` (part ids, :func:`part_id`).
    ``assigns``
        Field holding the id of a *part* the op makes (a table's new row or
        column): in a batch ``""`` gets a host-assigned id and ``$<index>``
        names it afterwards, as for ``creates``, but it is not a page object
        (nothing is stamped with an author, and it never counts as created).

    An op class may also define ``expand(self, page) -> tuple[str, ...]``: the
    ids it touches beyond its fields, read from the page (a frame's children,
    a group's members, the parts of an object it writes). They join its
    footprint (:func:`op_ids` with a page). ``reads(self, page)`` names part
    ids the op depends on without changing them (the row a new row goes
    before): a batch is stale when one of them was written since its base, but
    two readers of one part never conflict.
    """

    creates: str | None = None
    targets: tuple[str, ...] = ()
    whole_page: bool = False
    every_object: bool = False
    pen: bool = False
    edits: tuple[str, ...] | None = None
    edits_expanded: bool = False
    refs: tuple[str, ...] = ()
    erases: bool = False
    within: tuple[str, ...] = ()
    assigns: str | None = None


class OpProtocol(Protocol):
    """Shape every op class must satisfy."""

    kind: ClassVar[str]
    footprint: ClassVar[Footprint]

    def to_dict(self) -> dict[str, Any]: ...

    @classmethod
    def from_payload(cls, data: dict[str, Any], page_id: str) -> Any: ...


_T = TypeVar("_T", bound=type)

REGISTRY: dict[str, Any] = {}


def register(cls: _T) -> _T:
    """Register an op class under its ``kind`` wire name."""
    kind = getattr(cls, "kind", None)
    if not isinstance(kind, str) or not kind:
        raise TypeError(f"{cls.__name__} must define a non-empty ClassVar 'kind'")
    if kind in REGISTRY:
        raise TypeError(f"duplicate op kind {kind!r}")
    if not isinstance(getattr(cls, "footprint", None), Footprint):
        raise TypeError(f"{cls.__name__} must define a ClassVar 'footprint' (a Footprint)")
    REGISTRY[kind] = cls
    return cls


@dataclass(frozen=True, slots=True)
class OpIds:
    """The ids one op touches: its class's :class:`Footprint` read off the op.

    ``dependents`` are objects the op changes as a consequence, not by name: a
    connector whose bound object it erases, the children an erased frame lets
    go (``Footprint.erases``, :func:`let_go`). They are journaled and make a
    batch stale like targets, but the lock and ``allow_foreign`` judge only
    the targets.
    """

    page_id: str
    created: str | None = None
    targets: tuple[str, ...] = ()
    whole_page: bool = False
    every_object: bool = False
    pen: bool = False
    dependents: tuple[str, ...] = ()
    within: tuple[str, ...] = ()
    """Objects changed in part (``Footprint.within``): locked and foreign checks only."""
    reads: tuple[str, ...] = ()
    """Part ids the op depends on without writing them: stale when written since the base."""

    def touched(self) -> tuple[str, ...]:
        """Every id the op creates, edits or erases, and what changes with them."""
        named = self.targets if self.created is None else (self.created, *self.targets)
        return (*named, *self.dependents) if self.dependents else named


def _field_ids(op: object, names: Sequence[str]) -> list[str]:
    out: list[str] = []
    for name in names:
        value: object = getattr(op, name)
        if isinstance(value, str):
            out.append(value)
        elif isinstance(value, (tuple, list)):
            for item in cast("Sequence[object]", value):
                if isinstance(item, str):
                    out.append(item)
    return out


def op_expansion(op: object, page: Page | None) -> tuple[str, ...]:
    """The ids ``op`` touches beyond its fields (its ``expand(page)``), on ``page``."""
    expand: object = getattr(op, "expand", None)
    if page is None or not callable(expand):
        return ()
    try:
        found: object = expand(page)
    except DocumentError:
        return ()  # the op itself will refuse when it applies
    return tuple(cast("Sequence[str]", found)) if isinstance(found, (tuple, list)) else ()


def op_reads(op: object, page: Page | None) -> tuple[str, ...]:
    """The part ids ``op`` depends on without writing them (its ``reads(page)``)."""
    reads: object = getattr(op, "reads", None)
    if page is None or not callable(reads):
        return ()
    try:
        found: object = reads(page)
    except DocumentError:
        return ()  # the op itself will refuse when it applies
    return tuple(cast("Sequence[str]", found)) if isinstance(found, (tuple, list)) else ()


PART_SEP = "/"
"""Separates an object id from the name of a part of it, and a part from a part inside it."""


def part_id(owner: str, *parts: str) -> str:
    """The pseudo-id of a part of the object ``owner``: ``"<owner>/<part>[/<part>]"``.

    A part id is journaled and checked for staleness like an object id, with
    one more rule (``History``): what holds a part holds its changes, so a
    write to ``a/b`` conflicts with a write to ``a`` and with one to ``a/b/c``,
    not with one to ``a/x``. An object whose parts are addressed this way keeps
    ``/`` out of its own id.
    """
    return PART_SEP.join((owner, *parts))


def part_ancestors(obj_id: str) -> tuple[str, ...]:
    """What holds the part ``obj_id``, outermost first: ``a/b/c`` gives ``("a", "a/b")``."""
    if PART_SEP not in obj_id:
        return ()
    pieces = obj_id.split(PART_SEP)
    return tuple(PART_SEP.join(pieces[:n]) for n in range(1, len(pieces)))


def edited_ids(op: object, page: Page) -> list[str]:
    """The existing objects ``op`` changes on ``page``: where a lock refuses it."""
    footprint = getattr(type(op), "footprint", None)
    if not isinstance(footprint, Footprint):
        raise DocumentError(f"unknown op type {type(op)!r}")
    if footprint.edits is not None:
        named = _field_ids(op, footprint.edits)
        if footprint.edits_expanded:
            named.extend(oid for oid in op_expansion(op, page) if oid not in named)
        return named
    return list(
        dict.fromkeys(
            [
                *_field_ids(op, footprint.targets),
                *_field_ids(op, footprint.within),
                *op_expansion(op, page),
            ]
        )
    )


def erased_ids(op: object, page: Page) -> tuple[str, ...]:
    """The ids ``op`` takes off ``page`` (``Footprint.erases``, or the op's ``erased(page)``)."""
    method: object = getattr(op, "erased", None)
    if callable(method):
        found: object = method(page)
        return tuple(cast("Sequence[str]", found)) if isinstance(found, (tuple, list)) else ()
    footprint = getattr(type(op), "footprint", None)
    if not isinstance(footprint, Footprint) or not footprint.erases:
        return ()
    return tuple(dict.fromkeys([*_field_ids(op, footprint.targets), *op_expansion(op, page)]))


def bound_to(page: Page, ids: Collection[str]) -> list[str]:
    """Objects on ``page`` bound to any of ``ids`` (``KindSpec.binds``), not themselves in it."""
    gone = set(ids)
    if not gone:
        return []
    out: list[str] = []
    for spec in kind_specs():
        hook = spec.binds
        if hook is None:
            continue
        for oid, obj in page.by_kind[spec.name].items():
            if oid not in gone and gone.intersection(hook(obj)):
                out.append(oid)
    return out


def let_go(page: Page, ids: Collection[str]) -> list[str]:
    """What the objects among ``ids`` hold that is not in ``ids`` (``KindSpec.children``).

    Erasing a frame alone leaves its children on the page and lets them go:
    their own state is as it was, but they are in no frame any more. They are
    the op's ``dependents`` too, so the journal says the erase concerned them
    (a rollback of it is refused once one of them changed, ``History.touched_after``).
    """
    gone = set(ids)
    out: dict[str, None] = {}
    for obj_id in ids:
        obj = page.get(obj_id)
        hook = spec_of(obj).children if obj is not None else None
        if hook is None:
            continue
        out.update(dict.fromkeys(child for child in hook(obj) if child not in gone))
    return list(out)


def op_ids(op: object, page: Page | None = None) -> OpIds:
    """The ids ``op`` (a registered op instance) creates, reads or writes.

    With ``page`` (the page the op will apply to), the ids it carries along
    (``expand``: a frame's children, a group's members) are targets too, and
    the objects bound to what it erases are its ``dependents``.
    """
    footprint = getattr(type(op), "footprint", None)
    page_id = getattr(op, "page_id", None)
    if not isinstance(footprint, Footprint) or not isinstance(page_id, str):
        raise DocumentError(f"unknown op type {type(op)!r}")
    created: str | None = None
    if footprint.creates is not None:
        value: object = getattr(op, footprint.creates)
        created = value if isinstance(value, str) else None
    targets = _field_ids(op, footprint.targets)
    extra = [oid for oid in op_expansion(op, page) if oid not in targets]
    targets.extend(extra)
    dependents: tuple[str, ...] = ()
    if page is not None and not footprint.pen:
        try:
            erased = erased_ids(op, page)
        except DocumentError:
            erased = ()  # the op itself will refuse when it applies
        found = dict.fromkeys((*bound_to(page, erased), *let_go(page, erased)))
        dependents = tuple(oid for oid in found if oid not in targets and oid != created)
    return OpIds(
        page_id=page_id,
        created=created,
        targets=tuple(targets),
        whole_page=footprint.whole_page,
        every_object=footprint.every_object,
        pen=footprint.pen,
        dependents=dependents,
        within=tuple(_field_ids(op, footprint.within)),
        reads=op_reads(op, page),
    )


AGENT_PREFIX = "agent:"
_TAG_UNSAFE = re.compile(r"[^A-Za-z0-9]+")
_BATCH_REF = re.compile(r"^\$(\d+)$")


def is_agent(author: str) -> bool:
    """Whether ``author`` names an agent (``agent:<client>...``) rather than a person."""
    return author.startswith(AGENT_PREFIX)


def actor_tag(author: str) -> str:
    """The id prefix for an actor: ``"agent:bot#2"`` gives ``"agent-bot-2"``; a person ``"h"``."""
    if not is_agent(author):
        return "h"
    return _TAG_UNSAFE.sub("-", author).strip("-") or "agent"


PART_TAG_MAX = 40
"""The longest actor tag in an assigned part id: ``<tag>-<n>`` must stay a valid row or
column id (``kinds.table.PART_ID_RE``, 64 characters at most)."""


def part_tag(author: str) -> str:
    """:func:`actor_tag`, cut to ``PART_TAG_MAX`` characters for a part id.

    A longer tag keeps its start and gains a hash of the whole, so two long
    tags that share a start still get different prefixes.
    """
    tag = actor_tag(author)
    if len(tag) <= PART_TAG_MAX:
        return tag
    digest = hashlib.blake2s(tag.encode("utf-8"), digest_size=4).hexdigest()
    head = tag[: PART_TAG_MAX - len(digest) - 1].rstrip("-")
    return f"{head}-{digest}"


def batch_strings(items: Sequence[Mapping[str, Any]]) -> set[str]:
    """Every string anywhere in the wire ops (keys and values, at any depth).

    What a part id assigned in the batch must not be: a row the batch names
    itself, in an ``add_table`` or an ``insert_row``, is not on any page yet.
    """
    out: set[str] = set()
    todo: list[object] = list(items)
    while todo:
        item = todo.pop()
        if isinstance(item, str):
            out.add(item)
        elif isinstance(item, Mapping):
            for key, value in cast("Mapping[object, object]", item).items():
                todo.append(key)
                todo.append(value)
        elif isinstance(item, (list, tuple)):
            todo.extend(cast("Sequence[object]", item))
    return out


def _deref_ref(value: object, *, index: int, created: Mapping[int, str]) -> object:
    """A ``refs`` field's value with ``$<k>`` resolved: an id, a list of ids, or an
    object whose ``object_id`` names one (a connector end)."""
    if isinstance(value, str):
        return _deref(value, index=index, created=created)
    if isinstance(value, list):
        return [
            _deref_ref(v, index=index, created=created) for v in cast("list[object]", value)
        ]
    if isinstance(value, Mapping):
        fields = {str(k): v for k, v in cast("Mapping[object, object]", value).items()}
        object_id = fields.get("object_id")
        if isinstance(object_id, str):
            fields["object_id"] = _deref(object_id, index=index, created=created)
        return fields
    return value


def _deref(value: str, *, index: int, created: Mapping[int, str]) -> str:
    match = _BATCH_REF.match(value)
    if match is None:
        return value
    target = int(match.group(1))
    if target >= index:
        raise BatchError(
            f"reference {value!r} must name an earlier op of the batch", index=index
        )
    if target not in created:
        raise BatchError(f"reference {value!r}: op {target} creates no object", index=index)
    return created[target]


def resolve_batch(
    items: Sequence[Mapping[str, Any]],
    *,
    author: str,
    assign: Callable[[Collection[str]], str],
    assign_part: Callable[[Collection[str], str | None, str], str] | None = None,
) -> tuple[list[dict[str, Any]], dict[int, str]]:
    """Resolve the batch-only id forms in wire ops; return the ops and the assigned ids.

    - A creating op (``add_*``, ``begin_stroke``) whose id is ``""`` gets
      ``assign(taken)``, where ``taken`` holds the ids the batch itself gives
      new objects; the returned map is ``{op index: assigned id}``.
    - An op making a part of an object (``Footprint.assigns``: a table's row)
      whose id is ``""`` gets ``assign_part(taken, owner, page_id)`` instead,
      where ``owner`` is the (resolved) id in its ``within`` field: a part id
      must be free in its own object, which ``assign`` cannot see.
    - Any target id written ``"$<k>"`` becomes the id op ``k`` created, where
      ``k`` is an earlier index in this batch. A new id may not look like that.
    - With a batch ``author``, a creating op takes it when its own ``author``
      is empty, and is refused when it names someone else.

    The input is not modified. A failure is a :class:`BatchError` naming the op index.
    """
    resolved: list[dict[str, Any]] = []
    assigned: dict[int, str] = {}
    created: dict[int, str] = {}
    footprints: list[Footprint] = []
    taken: set[str] = set()
    for index, raw in enumerate(items):
        kind: object = raw.get("op")
        if not isinstance(kind, str):
            raise BatchError("op field must be a string", index=index)
        cls = REGISTRY.get(kind)
        if cls is None:
            raise BatchError(f"unknown op {kind!r}", index=index)
        footprint: Footprint = cls.footprint
        footprints.append(footprint)
        made_field = footprint.creates if footprint.creates is not None else footprint.assigns
        named: object = raw.get(made_field) if made_field is not None else None
        if isinstance(named, str) and named != "":
            taken.add(named)
    for index, raw in enumerate(items):
        item: dict[str, Any] = {str(k): v for k, v in raw.items()}
        footprint = footprints[index]
        for name in (*footprint.targets, *footprint.within):
            value: object = item.get(name)
            if isinstance(value, str):
                item[name] = _deref(value, index=index, created=created)
            elif isinstance(value, list):
                item[name] = [
                    _deref(v, index=index, created=created) if isinstance(v, str) else v
                    for v in cast("list[object]", value)
                ]
        for name in footprint.refs:
            if name in item:
                item[name] = _deref_ref(item[name], index=index, created=created)
        made_field = footprint.creates if footprint.creates is not None else footprint.assigns
        if made_field is not None:
            value = item.get(made_field)
            if value == "" and footprint.assigns is not None and assign_part is not None:
                owner: object = item.get(footprint.within[0]) if footprint.within else None
                page_id: object = item.get("page_id", "p0")
                value = assign_part(
                    taken,
                    owner if isinstance(owner, str) else None,
                    page_id if isinstance(page_id, str) else "p0",
                )
                taken.add(value)
                item[made_field] = value
                assigned[index] = value
            elif value == "":
                value = assign(taken)
                taken.add(value)
                item[made_field] = value
                assigned[index] = value
            elif isinstance(value, str) and _BATCH_REF.match(value):
                raise BatchError(
                    f"{made_field} {value!r} is a batch reference, not an id for a new "
                    'object (send "" to have the host assign one)',
                    index=index,
                )
            if isinstance(value, str):
                created[index] = value
            if author and footprint.creates is not None:
                own: object = item.get("author", "")
                if own == "" or own is None:
                    item["author"] = author
                elif own != author:
                    raise BatchError(
                        f"op author {own!r} is not the batch author {author!r}", index=index
                    )
        resolved.append(item)
    return resolved, assigned


_SLASH_ALLOWED = frozenset({"page_id", "asset_id"})
"""Id fields that never name a page object or a group, so may hold ``/``."""


def require_id(name: str, value: str) -> str:
    """``value`` stripped; refused when empty, or when an object or group id holds ``/``.

    ``/`` separates an object's id from the name of a part of it
    (:func:`part_id`): the journal reads ``a/b`` as part ``b`` of object ``a``,
    so an object called ``a/b`` would share its changes with ``a`` (a lost
    update, or a false ``STALE``). A file saved before the rule has its ids
    renamed when it loads (``types.Page.from_dict``).
    """
    stripped = value.strip()
    if stripped == "":
        raise DocumentError(f"{name} must be a non-empty string")
    if PART_SEP in stripped and name not in _SLASH_ALLOWED:
        raise DocumentError(
            f"{name} {stripped!r} must not contain {PART_SEP!r} "
            f"(it names a part of an object, as in a table's <table>{PART_SEP}<row>)"
        )
    return stripped


JS_RESERVED_IDS: frozenset[str] = frozenset(
    {
        "__proto__",
        "__defineGetter__",
        "__defineSetter__",
        "__lookupGetter__",
        "__lookupSetter__",
        "constructor",
        "hasOwnProperty",
        "isPrototypeOf",
        "propertyIsEnumerable",
        "toLocaleString",
        "toString",
        "valueOf",
    }
)
"""Names every plain JavaScript object already answers to (``Object.prototype``).

A board keeps pages and objects in maps keyed by id; an id such as
``__proto__`` or ``constructor`` would reach the prototype instead of an
entry. The host never lets a new page, object, group or table part take one
(:func:`require_new_id`); the board guards its maps as well, for files saved
before the rule (``static/kinds/index.js`` ``safeMap``).
"""

UNSAFE_ID_CHARS = re.compile(r"[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")
"""Control characters and bidirectional overrides: never in a new id, never in a page name."""


def require_new_id(name: str, value: str) -> str:
    """``value``, the id of something new, refused when it could not be a key on the board.

    That is a name of :data:`JS_RESERVED_IDS` or one holding a control
    character or a bidirectional override (:data:`UNSAFE_ID_CHARS`). Ids
    already on a page are not judged: a file saved before the rule keeps
    loading, and its objects can still be edited and erased.
    """
    if value in JS_RESERVED_IDS:
        raise DocumentError(
            f"{name} {value!r} is a reserved name (a board's maps already use it): pick another"
        )
    if UNSAFE_ID_CHARS.search(value) is not None:
        raise DocumentError(
            f"{name} {value!r} must not contain control characters or bidirectional overrides"
        )
    return value


def require_str(data: dict[str, Any], key: str) -> str:
    value = data.get(key)
    if not isinstance(value, str):
        raise DocumentError(f"{key} must be a string")
    return value


def finite(name: str, value: object) -> float:
    """``value`` as a float: a number (not a bool) that is finite and inside the bound
    for the wire field ``name`` (:mod:`apeSketch.limits`); never ``OverflowError``."""
    return limits.field(name, value)


def points_from_raw(raw: object) -> tuple[InkPoint, ...]:
    if not isinstance(raw, list):
        raise DocumentError("points must be a list")
    points: list[InkPoint] = []
    for item in raw:
        if not isinstance(item, (list, tuple)):
            raise DocumentError("each point must be a list of numbers")
        try:
            # float() would take a string such as "nan": finite numbers only.
            points.append(InkPoint.from_list(limits.point_values(item)))
        except (TypeError, ValueError) as exc:
            raise DocumentError(f"invalid point: {exc}") from exc
    return tuple(points)


def blocks_tuple(data: dict[str, Any]) -> tuple[dict[str, Any], ...] | None:
    raw = data.get("blocks")
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise DocumentError("blocks must be a list")
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise DocumentError("each block must be an object")
        out.append({str(k): v for k, v in item.items()})
    return tuple(out)
