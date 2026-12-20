"""Structure on a page: groups, what a frame carries, what a collapsed frame hides, z moves.

Phase 1 item 10 (spec ``whiteboard-phases.md``). Everything here works on any
registered kind through the kind registry (``KindSpec.move``, ``children``,
``hides``); nothing names a kind.

**Groups** are not page objects. A group is the set of objects whose envelope
``group_id`` is the same string; the id is unique on its page and is never an
object id. Groups do not nest: an object belongs to one group at most.

**Frames** hold their children explicitly (``KindSpec.children``, a frame's
``children`` list): membership is data an agent reads and writes, not a
containment test redone at move time, so a batch's footprint can name every
object a frame move touches (ADR 0016 §9).

**Carrying.** Moving an object moves what it carries: a group id stands for
its members, a frame carries its children, and an object in a group brings
the rest of its group. :func:`carried` is that closure.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from apeSketch.errors import DocumentError
from apeSketch.geometry import bbox
from apeSketch.kinds import BBox, PageObject, kind_specs, spec_of
from apeSketch.types import Page

REORDER_TARGETS = ("front", "back", "forward", "backward")
"""The named places of ``reorder``'s ``to``; an int is an index in ``z_order``."""


# ---------------------------------------------------------------- groups


def group_members(page: Page, group_id: str) -> list[str]:
    """The ids in group ``group_id``, in draw order (bottom first)."""
    out: list[str] = []
    for obj in page.objects():
        if obj.group_id == group_id:
            out.append(obj.id)
    return out


def group_ids(page: Page) -> list[str]:
    """Every group on the page, in the draw order of its lowest member."""
    seen: dict[str, None] = {}
    for obj in page.objects():
        if obj.group_id is not None:
            seen.setdefault(obj.group_id, None)
    return list(seen)


def is_group(page: Page, group_id: str) -> bool:
    return page.get(group_id) is None and any(
        obj.group_id == group_id for obj in page.objects()
    )


def resolve_ids(page: Page, ids: Iterable[str]) -> list[str]:
    """Object ids for ``ids``: a group id becomes its members. Unknown ids are refused."""
    out: dict[str, None] = {}
    groups: dict[str, list[str]] | None = None
    for name in ids:
        if page.get(name) is not None:
            out[name] = None
            continue
        if groups is None:
            groups = _groups(page)
        members = groups.get(name)
        if members is None:
            raise DocumentError(f"unknown object or group {name!r} on page {page.page_id!r}")
        out.update(dict.fromkeys(members))
    return list(out)


def groups_of(page: Page, ids: Iterable[str]) -> list[str]:
    """The groups the objects ``ids`` are in, each once (unknown ids and group ids skipped).

    A group is not an object, but the ops that change membership journal its id
    as touched (``group``, ``ungroup``), and the ops that act on members name it
    too, so a batch based on a revision before someone left or joined the group
    is stale (ADR 0016 §9).
    """
    out: dict[str, None] = {}
    for name in ids:
        obj = page.get(name)
        if obj is not None and obj.group_id is not None:
            out[obj.group_id] = None
    return list(out)


def _groups(page: Page) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    for obj in page.objects():
        if obj.group_id is not None:
            groups.setdefault(obj.group_id, []).append(obj.id)
    return groups


# ---------------------------------------------------------------- frames


def children_of(obj: PageObject) -> tuple[str, ...]:
    """What ``obj`` carries when it moves (a frame's children); ``()`` for most kinds."""
    hook = spec_of(obj).children
    return hook(obj) if hook is not None else ()


def container_of(page: Page, obj_id: str) -> PageObject | None:
    """The object (a frame) that carries ``obj_id``, or ``None``."""
    for obj in page.objects():
        if obj_id in children_of(obj):
            return obj
    return None


def holders_of(page: Page, ids: Iterable[str]) -> list[str]:
    """The objects (frames) that hold any of ``ids`` as a child, each once, in map order."""
    wanted = set(ids)
    out: list[str] = []
    if not wanted:
        return out
    for spec in kind_specs():
        hook = spec.children
        if hook is None:
            continue
        for oid, obj in page.by_kind[spec.name].items():
            if oid not in wanted and wanted.intersection(hook(obj)):
                out.append(oid)
    return out


def descendants(page: Page, obj_id: str) -> set[str]:
    """Everything ``obj_id`` holds through frames, at any depth (not itself, not groups)."""
    out: set[str] = set()
    obj = page.get(obj_id)
    todo = list(children_of(obj)) if obj is not None else []
    while todo:
        name = todo.pop()
        child = page.get(name)
        if name in out or child is None:
            continue
        out.add(name)
        todo.extend(children_of(child))
    return out


def carried(page: Page, ids: Iterable[str]) -> list[str]:
    """``ids`` with everything they carry: group members, frame children, recursively.

    Group ids are allowed and stand for their members. The result is in the
    order found, each id once; an unknown id is refused.
    """
    groups = _groups(page)
    out: dict[str, None] = {}
    todo = list(ids)
    while todo:
        name = todo.pop(0)
        if name in out:
            continue
        obj = page.get(name)
        if obj is None:
            members = groups.get(name)
            if members is None:
                raise DocumentError(f"unknown object or group {name!r} on page {page.page_id!r}")
            todo.extend(members)
            continue
        out[name] = None
        if obj.group_id is not None:
            todo.extend(groups.get(obj.group_id, ()))
        todo.extend(oid for oid in children_of(obj) if page.get(oid) is not None)
    return list(out)


def hidden_ids(page: Page) -> set[str]:
    """Ids not drawn because an object hides them (a collapsed frame), recursively."""
    hidden: set[str] = set()
    todo: list[str] = []
    for obj in page.objects():
        hook = spec_of(obj).hides
        if hook is not None:
            todo.extend(hook(obj))
    while todo:
        name = todo.pop()
        if name in hidden:
            continue
        obj = page.get(name)
        if obj is None:
            continue
        hidden.add(name)
        todo.extend(children_of(obj))
    return hidden


def drawn_objects(page: Page) -> list[PageObject]:
    """``page.objects()`` without what a collapsed frame hides (what the exports draw)."""
    hidden = hidden_ids(page)
    objects = page.objects()
    return [obj for obj in objects if obj.id not in hidden] if hidden else objects


# ---------------------------------------------------------------- moving


def translate(obj: PageObject, dx: float, dy: float) -> None:
    """Move one object by ``(dx, dy)`` through its kind (``KindSpec.move``, else ``x``/``y``)."""
    hook = spec_of(obj).move
    if hook is not None:
        hook(obj, dx, dy)
        return
    x: object = getattr(obj, "x", None)
    y: object = getattr(obj, "y", None)
    if not isinstance(x, (int, float)) or not isinstance(y, (int, float)):
        raise DocumentError(f"{obj.kind} {obj.id!r} cannot be moved")
    setattr(obj, "x", float(x) + dx)  # noqa: B010 - any box kind, through the registry
    setattr(obj, "y", float(y) + dy)  # noqa: B010


def refuse_locked(page: Page, ids: Iterable[str], what: str = "") -> None:
    """Refuse when any of ``ids`` is a locked object; names the first one."""
    for name in ids:
        obj = page.get(name)
        if obj is not None and obj.locked:
            suffix = f" ({what})" if what else ""
            raise DocumentError(f"{obj.kind} {name!r} is locked{suffix}")


def refuse_locked_holders(page: Page, ids: Iterable[str]) -> None:
    """Refuse erasing any of ``ids`` while a locked frame holds it.

    A locked frame's lock protects its membership too (owner decision, spec
    item 10): its children cannot be erased or taken out of it until it is
    unlocked. A holder that is itself among ``ids`` is checked as an object.
    """
    locked_holders: dict[str, PageObject] = {}
    for obj in page.objects():
        if obj.locked:
            for child in children_of(obj):
                locked_holders.setdefault(child, obj)
    if not locked_holders:
        return
    for name in ids:
        holder = locked_holders.get(name)
        if holder is not None:
            raise DocumentError(
                f"{holder.kind} {holder.id!r} is locked and holds {name!r} "
                "(unlock the frame to take it out)"
            )


# ---------------------------------------------------------------- bindings


def pin_bindings(page: Page, only: Iterable[str] | None = None) -> dict[str, object]:
    """Where the bound ends on ``page`` are now (``KindSpec.pin``), by object id.

    ``Document._dispatch`` notes this before an op that erases something and
    hands it to :func:`release_bindings` after: an end whose object the op
    erased is freed at the point it had (a connector, ``kinds/connector.py``).
    Every end is noted from the page as it was before the op, so an op that
    erases several objects frees each end exactly where it was drawn.

    ``only`` limits it to those objects (``ops._base.bound_to`` what the op
    erases): pinning routes a connector, which measures what its ends are
    bound to, so pinning every connector before every op made one unrelated
    op cost a layout of every bound table.
    """
    wanted = None if only is None else set(only)
    pins: dict[str, object] = {}
    if wanted is not None and not wanted:
        return pins
    for spec in kind_specs():
        hook = spec.pin
        if hook is None:
            continue
        for oid, obj in page.by_kind[spec.name].items():
            if wanted is not None and oid not in wanted:
                continue
            pinned = hook(obj)
            if pinned:
                pins[oid] = pinned
    return pins


def release_bindings(page: Page, pins: Mapping[str, object]) -> None:
    """Free the ends whose object left ``page`` at their pinned points (``KindSpec.release``)."""
    for oid, pinned in pins.items():
        obj = page.get(oid)
        if obj is None:
            continue
        hook = spec_of(obj).release
        if hook is not None:
            hook(obj, pinned)


def kept_by_clear(page: Page) -> set[str]:
    """What ``clear_page`` keeps: locked objects and what a locked frame holds directly.

    Everything else on the page goes (owner decision: clear keeps locked
    objects, as the board's Delete does; a locked frame's children cannot be
    erased).
    """
    keep: set[str] = set()
    for obj in page.objects():
        if obj.locked:
            keep.add(obj.id)
            keep.update(oid for oid in children_of(obj) if page.get(oid) is not None)
    return keep


# ---------------------------------------------------------------- stacking


def reorder(
    page: Page,
    ids: Sequence[str],
    *,
    to: str | int | None = None,
    above: str | None = None,
) -> None:
    """Restack ``ids`` (object ids) on ``page`` as ``reorder`` says.

    The selected ids keep their order relative to each other, and so does
    everything else. ``front`` / ``back`` put the selection on top / at the
    bottom; ``forward`` / ``backward`` move each selected object one step past
    the nearest unselected object above / below it that overlaps it (the nearest
    one when none overlaps); an int is the index the lowest selected object gets
    in the result (clamped); ``above`` puts the selection directly above that
    object (an object not selected), as one run.
    """
    if not ids:
        return
    selected = list(dict.fromkeys(ids))
    chosen = set(selected)
    order = list(page.z_order)
    by_order = [oid for oid in order if oid in chosen]
    rest = [oid for oid in order if oid not in chosen]
    if above is not None:
        if above in chosen:
            raise DocumentError(f"reorder: {above!r} cannot be above itself")
        if above not in rest:
            raise DocumentError(f"unknown object {above!r} on page {page.page_id!r}")
        at = rest.index(above) + 1
        page.restack(rest[:at] + by_order + rest[at:])
        return
    if to == "front":
        page.restack(rest + by_order)
    elif to == "back":
        page.restack(by_order + rest)
    elif isinstance(to, int) and not isinstance(to, bool):
        at = max(0, min(to, len(rest)))
        page.restack(rest[:at] + by_order + rest[at:])
    elif to == "forward":
        page.restack(_step(page, order, chosen, up=True))
    elif to == "backward":
        page.restack(_step(page, order, chosen, up=False))
    else:
        raise DocumentError(f"reorder: to must be one of {', '.join(REORDER_TARGETS)} or an int")


def _step(page: Page, order: list[str], chosen: set[str], *, up: bool) -> list[str]:
    """One overlap-aware step for every selected id, the farthest one first."""
    work = list(order) if up else list(reversed(order))
    # Walk from the far end so a selected id never jumps another selected id.
    for index in range(len(work) - 1, -1, -1):
        oid = work[index]
        if oid not in chosen:
            continue
        box = _box(page, oid)
        target: int | None = None
        nearest: int | None = None
        for j in range(index + 1, len(work)):
            other = work[j]
            if other in chosen:
                break
            if nearest is None:
                nearest = j
            other_box = _box(page, other)
            if box is not None and other_box is not None and box.intersects(other_box):
                target = j
                break
        dest = target if target is not None else nearest
        if dest is None:
            continue
        work.insert(dest, work.pop(index))
    return work if up else list(reversed(work))


def _box(page: Page, oid: str) -> BBox | None:
    obj = page.get(oid)
    return None if obj is None else bbox(obj)
