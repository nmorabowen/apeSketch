"""Revision journal and last-touched index of one Document (ADR 0016 §3, §7, §9).

Every committed revision, a single op or a whole batch, leaves one
:class:`Revision` record: who, a one-line note, how many ops, and the ids it
created, edited or erased on each page. ``Document.changes_since`` reads the
journal; the rebase check of ``Document.apply_batch`` reads the index.

Both live in memory. A save writes the newest records (a compact revision
log, ``Document.to_dict``) and a load restores them with ``History.restore``:
``floor`` is the revision before the oldest restored record (the loaded
revision when there are none), and nothing is known about what changed at or
before it. The journal keeps the newest ``JOURNAL_LIMIT`` records; the index
is never trimmed, so the rebase check stays exact within one run.

**Before and after records (ADR 0016 A2).** Every revision but live ink also
keeps each object it created, edited or erased as it was before and after
(:class:`RevisionRecords`), which is what rolling a revision back reads
(``apeSketch.revert``, ``Document.revert_batch``). A stroke drawn live is
recorded once, by its ``end_stroke``; ``begin_stroke`` and ``append_points``
record nothing. Such a revision is a *recorded* revision and has a second log
of its own (``History.recorded_log``), so a batch stays in reach however much
ink is drawn after it. The bounds, oldest dropped first:

- the newest ``RECORD_LOG_LIMIT`` recorded revisions keep their log entry
  (author, note, touched ids);
- the newest ``RECORDS_LIMIT`` of them keep their records, in memory and in
  a save;
- the records in memory weigh at most ``RECORDS_MEMORY_BYTES``, an estimate
  (:func:`approx_bytes`), the newest revision's always kept;
- a save writes at most ``RECORDS_SAVE_BYTES`` of records and
  ``RECORD_LOG_SAVE_BYTES`` of touched ids in its log (:func:`save_records`).

A revision past a bound keeps its log entry and loses its records: it can no
longer be rolled back, and the host says so.

**What stands in the way of a rollback.** :meth:`History.touched_after` and
:meth:`History.pages_after` say what later revisions changed of what one
revision touched. Only a revision that *changed* an object counts: one whose
records do not hold the object (it named it and left it as it was, a no-op
``set_lock`` say) is no obstacle, and neither is a revision rolled back since.

A person may empty all of it (:meth:`History.purge`, ``Document.purge_history``):
the states the records keep include what was erased from the board.
"""

from __future__ import annotations

import json
import logging
import time
from collections import deque
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import islice
from types import MappingProxyType
from typing import Any, Literal, cast

from apeSketch import limits
from apeSketch.kinds import PageObject, kind_spec, spec_of
from apeSketch.ops._base import PART_SEP, OpIds, part_ancestors
from apeSketch.types import Page

JOURNAL_LIMIT = 20_000
"""Revisions the journal keeps. Live ink makes one per ``append_points``."""

RECORDS_LIMIT = 500
"""Recorded revisions that keep their before and after records (the newest), in memory
and in a save. A stroke drawn live is one of them (its ``end_stroke``), so this is also
how many strokes a person can draw before an older batch can no longer be rolled back.
``Document.records_limit`` overrides it for one document."""

RECORDS_SAVE_BYTES = 1_000_000
"""Most bytes of object states a save writes as records, counted as compact JSON. The
saved file is indented, so on disk they take about twice that for text and shapes and
four to five times for ink: a few MB at most. The newest records are written first; a
revision that does not fit, and every older one, is saved with its log entry only (it
can still be rolled back until the host restarts). An object a revision left as the
page still holds it costs nothing: it is saved as a reference to the page
(``after_live``). ``Document.records_save_bytes`` overrides it for one document."""

RECORD_LOG_LIMIT = 2000
"""Recorded revisions whose log entry (author, note, touched ids) is kept at all."""

RECORDS_MEMORY_BYTES = 128_000_000
"""Most bytes the records may weigh in memory, as ``RevisionRecords.weight`` estimates
them: one state per changed object (the other is shared with the page or with the next
record), counted from its numbers, characters and points, never serialised. The oldest
records go first; the newest recorded revision always keeps its own, however large.
``Document.records_memory_bytes`` overrides it for one document. Without it 200 batches
that each moved a thousand strokes of 200 points held 5 GB; with it about 100 MB."""

RECORD_LOG_SAVE_BYTES = 1_000_000
"""Most bytes of touched ids a save writes in its ``records`` log (each id counted as
its length plus the quotes and comma). The newest entries are written whole; once the
budget is spent an entry keeps the ids that still fit and counts the rest per page
(``touched_more``), so the log entry itself, with its author and note, always stays."""

_LIVE_COST = 18
"""What ``"after_live":true`` costs a save, in bytes."""

_log = logging.getLogger(__name__)

RevisionKind = Literal["op", "batch"]

_NO_MORE: Mapping[str, int] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class Revision:
    """One committed revision.

    ``touched`` maps a page id to the ids the revision created, edited or
    erased there, in first-touched order. ``pages`` lists the pages it changed
    as a whole (``clear_page``, ``set_background``); read such a page again.
    """

    rev: int
    kind: RevisionKind
    author: str
    note: str
    ops: int
    touched: Mapping[str, tuple[str, ...]]
    pages: tuple[str, ...] = ()
    reverts: int | None = None
    """The revision this one rolled back (``Document.revert_batch``), else ``None``."""
    touched_more: Mapping[str, int] = _NO_MORE
    """Per page, how many touched ids a save left out of ``touched`` (its log budget,
    :func:`save_records`). Only a loaded log entry has any: such a revision may have
    touched anything on that page."""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "rev": self.rev,
            "kind": self.kind,
            "author": self.author,
            "note": self.note,
            "ops": self.ops,
            "touched": {page_id: list(ids) for page_id, ids in self.touched.items()},
            "pages": list(self.pages),
        }
        if self.reverts is not None:
            out["reverts"] = self.reverts
        if self.touched_more:
            out["touched_more"] = dict(self.touched_more)
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Revision:
        """Read a saved record; ``KeyError``, ``TypeError`` or ``ValueError`` when malformed."""
        rev, kind, ops = data["rev"], data["kind"], data["ops"]
        author, note = data["author"], data["note"]
        if isinstance(rev, bool) or not isinstance(rev, int) or rev < 1:
            raise ValueError("rev must be a positive int")
        if kind not in ("op", "batch"):
            raise ValueError("kind must be op or batch")
        if isinstance(ops, bool) or not isinstance(ops, int) or ops < 1:
            raise ValueError("ops must be a positive int")
        if not isinstance(author, str) or not isinstance(note, str):
            raise ValueError("author and note must be strings")
        touched_raw, pages_raw = data["touched"], data["pages"]
        if not isinstance(touched_raw, dict) or not isinstance(pages_raw, list):
            raise ValueError("touched must be an object and pages a list")
        touched: dict[str, tuple[str, ...]] = {}
        for page_id, ids in cast("dict[object, object]", touched_raw).items():
            if not isinstance(page_id, str) or not isinstance(ids, list):
                raise ValueError("touched maps page ids to lists of ids")
            names = cast("list[object]", ids)
            if not all(isinstance(name, str) for name in names):
                raise ValueError("touched ids must be strings")
            touched[page_id] = tuple(cast("list[str]", names))
        page_names = cast("list[object]", pages_raw)
        if not all(isinstance(name, str) for name in page_names):
            raise ValueError("pages must be strings")
        reverts: object = data.get("reverts")
        if reverts is not None and (
            isinstance(reverts, bool) or not isinstance(reverts, int) or not 0 < reverts < rev
        ):
            raise ValueError("reverts must name an earlier revision")
        more: dict[str, int] = {}
        more_raw: object = data.get("touched_more")
        if more_raw is not None:
            if not isinstance(more_raw, dict):
                raise ValueError("touched_more must map page ids to counts")
            for page_id, count in cast("dict[object, object]", more_raw).items():
                if (
                    not isinstance(page_id, str)
                    or isinstance(count, bool)
                    or not isinstance(count, int)
                    or count < 1
                ):
                    raise ValueError("touched_more must map page ids to counts")
                more[page_id] = count
        return cls(
            rev=rev,
            kind=kind,
            author=author,
            note=note,
            ops=ops,
            touched=MappingProxyType(touched),
            pages=tuple(cast("list[str]", page_names)),
            reverts=reverts,
            touched_more=MappingProxyType(more) if more else _NO_MORE,
        )


# ---------------------------------------------------------------- before and after records


def record_copy(obj: PageObject) -> PageObject:
    """A private copy of ``obj`` for a record: on no page, and never changed afterwards."""
    copy = obj.copy()
    attach = spec_of(copy).attach
    if attach is not None:
        attach(copy, None)  # a connector keeps its page: the record must not hold one
    return copy


def _json_size(value: object) -> int:
    return len(json.dumps(value, separators=(",", ":"), sort_keys=True))


_SAMPLE = 8
"""Items of a long list that :func:`approx_bytes` weighs; the rest are taken to be alike."""

_WEIGHED = 96
"""Records of one page that ``RevisionRecords.weight`` weighs; more are sampled."""


def approx_bytes(value: object) -> int:
    """About how many bytes ``value`` holds in memory: counted, never serialised.

    Numbers, the characters of strings, and the items of lists, tuples and
    mappings; an object by its dataclass fields. A list longer than twice
    ``_SAMPLE`` is weighed from ``_SAMPLE`` items spread over it (a stroke's
    points are all alike), so the cost does not grow with the number of points.
    """
    if value is None or isinstance(value, (bool, int, float)):
        return 24
    if isinstance(value, str):
        return 49 + len(value)
    if isinstance(value, (list, tuple)):
        items = cast("Sequence[object]", value)
        count = len(items)
        if count <= 2 * _SAMPLE:
            return 56 + 8 * count + sum(approx_bytes(item) for item in items)
        step = count // _SAMPLE
        sample = sum(approx_bytes(items[n * step]) for n in range(_SAMPLE))
        return 56 + 8 * count + sample * count // _SAMPLE
    if isinstance(value, Mapping):
        entries = cast("Mapping[object, object]", value)
        count = len(entries)
        if count <= 2 * _SAMPLE:
            return 64 + sum(72 + approx_bytes(item) for item in entries.values())
        sample = sum(approx_bytes(item) for item in islice(entries.values(), _SAMPLE))
        return 64 + 72 * count + sample * count // _SAMPLE
    fields: object = getattr(type(value), "__dataclass_fields__", None)
    if not isinstance(fields, dict):
        return 56
    return 56 + sum(
        approx_bytes(getattr(value, name, None)) for name in cast("dict[str, object]", fields)
    )


def _shared_bytes(before: object, after: object) -> int:
    """What :func:`approx_bytes` counts twice for two states of one object.

    A copy shares what never changes with the object it was copied from: a
    restyled stroke's two states hold the same points. Fields that are the
    same object, and lists whose first and last items are, are counted once.
    """
    fields: object = getattr(type(before), "__dataclass_fields__", None)
    if type(before) is not type(after) or not isinstance(fields, dict):
        return 0
    shared = 0
    for name in cast("dict[str, object]", fields):
        was: object = getattr(before, name, None)
        now: object = getattr(after, name, None)
        if was is None or isinstance(was, (bool, int, float, str)):
            continue
        if was is now:
            shared += approx_bytes(was)
        elif isinstance(was, (list, tuple)) and isinstance(now, (list, tuple)):
            old, new = cast("Sequence[object]", was), cast("Sequence[object]", now)
            if old and len(old) == len(new) and old[0] is new[0] and old[-1] is new[-1]:
                shared += approx_bytes(old) - 56 - 8 * len(old)
    return shared


def _parse_state(raw: object) -> PageObject:
    """One saved object state; ``ValueError`` (or a ``DocumentError``) when it does not read."""
    if not isinstance(raw, dict):
        raise ValueError("an object state must be an object")
    state = {str(k): v for k, v in cast("dict[object, object]", raw).items()}
    kind = state.get("kind")
    if not isinstance(kind, str):
        raise ValueError("an object state needs its kind")
    obj: PageObject = kind_spec(kind).from_dict(limits.repair_numbers(state))
    return obj


@dataclass(slots=True)
class ObjectRecord:
    """One object as a revision found it and as it left it. Treat as immutable.

    ``before`` is ``None`` when the revision created the object and ``after``
    when it erased it; both are private copies (:func:`record_copy`).
    ``above`` is the id the object sat directly above before the revision
    (``None``: it was at the bottom, or did not exist), which is where a
    rollback puts it back; ``moved`` says the revision changed its place in
    the stack.
    """

    before: PageObject | None
    after: PageObject | None
    above: str | None = None
    moved: bool = False
    _sizes: tuple[int, int] | None = field(default=None, compare=False, repr=False)

    def sizes(self) -> tuple[int, int]:
        """Bytes of the before and after states as compact JSON (measured once)."""
        found = self._sizes
        if found is None:
            found = (
                0 if self.before is None else _json_size(self.before.to_dict()),
                0 if self.after is None else _json_size(self.after.to_dict()),
            )
            self._sizes = found
        return found

    def weight(self) -> int:
        """About how many bytes this record alone holds in memory (:func:`approx_bytes`).

        One state, the larger, not two: a state is a copy that shares its
        points and runs with the page it was copied from, so ``after`` is the
        page's until the object changes again, and then it is the next
        record's ``before``. What the two states share with each other (a
        restyled stroke's points) is the page's as well and counts for nothing.
        """
        before = 0 if self.before is None else approx_bytes(self.before)
        after = 0 if self.after is None else approx_bytes(self.after)
        larger = max(before, after)
        if self.before is not None and self.after is not None:
            larger -= min(larger, _shared_bytes(self.before, self.after))
        return 96 + larger

    def to_dict(self, live: PageObject | None = None) -> tuple[dict[str, Any], int]:
        """The saved form and its cost in bytes.

        ``live`` is the object the saved page holds under this id: when it
        equals ``after`` the record says ``after_live`` and the state is
        written once, on the page.
        """
        out: dict[str, Any] = {}
        before_size, after_size = self.sizes()
        if self.before is not None:
            out["before"] = self.before.to_dict()
            out["above"] = self.above
        if self.moved:
            out["moved"] = True
        if self.after is not None:
            if live is not None and live == self.after:
                out["after_live"] = True
                after_size = _LIVE_COST
            else:
                out["after"] = self.after.to_dict()
        return out, before_size + after_size

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], live: PageObject | None) -> ObjectRecord:
        """Read a saved record; ``ValueError`` (or a ``DocumentError``) when malformed."""
        before = _parse_state(data["before"]) if "before" in data else None
        above: object = data.get("above")
        if above is not None and not isinstance(above, str):
            raise ValueError("above must be an id or null")
        after: PageObject | None = None
        if data.get("after_live") is True:
            if live is None:
                raise ValueError("after_live names an object the page does not hold")
            after = record_copy(live)
        elif "after" in data:
            after = _parse_state(data["after"])
        return cls(
            before=before,
            after=after,
            above=above if before is not None else None,
            moved=data.get("moved") is True,
        )


@dataclass(frozen=True, slots=True)
class PageHeader:
    """A page without its objects: what a rollback needs to make it again (spec item 17)."""

    name: str
    width: float
    height: float
    background: str

    @classmethod
    def of(cls, page: Page) -> PageHeader:
        return cls(name=page.name, width=page.width, height=page.height, background=page.background)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "width": self.width,
            "height": self.height,
            "background": self.background,
        }

    @classmethod
    def from_dict(cls, data: object) -> PageHeader:
        """Read a saved header; ``ValueError`` when malformed."""
        if not isinstance(data, dict):
            raise ValueError("a page header must be an object")
        fields = {str(k): v for k, v in cast("dict[object, object]", data).items()}
        name, background = fields.get("name", ""), fields.get("background")
        width, height = fields.get("width"), fields.get("height")
        if not isinstance(name, str) or not isinstance(background, str) or not background:
            raise ValueError("a page header needs a name and a background")
        return cls(
            name=name,
            width=limits.size("width", width),
            height=limits.size("height", height),
            background=background,
        )


@dataclass(frozen=True, slots=True)
class PageRecord:
    """One page as a revision found it and left it (``add_page`` .. ``delete_page``).

    ``before`` is ``None`` when the revision added the page and ``after`` when
    it deleted it. ``after_page`` is the page it followed in the order before
    the revision (``None``: it was first, or did not exist) and ``index`` its
    place then: a rollback puts it back after ``after_page``, or at ``index``
    when that page is gone. ``moved`` says the revision changed its place.
    The objects of a deleted page are object records of the same revision.
    """

    before: PageHeader | None
    after: PageHeader | None
    after_page: str | None = None
    index: int = 0
    moved: bool = False

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"after_page": self.after_page, "index": self.index}
        if self.before is not None:
            out["before"] = self.before.to_dict()
        if self.after is not None:
            out["after"] = self.after.to_dict()
        if self.moved:
            out["moved"] = True
        return out

    @classmethod
    def from_dict(cls, data: object) -> PageRecord:
        """Read a saved page record; ``ValueError`` when malformed."""
        if not isinstance(data, dict):
            raise ValueError("a page record must be an object")
        fields = {str(k): v for k, v in cast("dict[object, object]", data).items()}
        after_page, index = fields.get("after_page"), fields.get("index", 0)
        if after_page is not None and not isinstance(after_page, str):
            raise ValueError("after_page must be a page id or null")
        if isinstance(index, bool) or not isinstance(index, int) or index < 0:
            raise ValueError("index must be a non-negative int")
        return cls(
            before=PageHeader.from_dict(fields["before"]) if "before" in fields else None,
            after=PageHeader.from_dict(fields["after"]) if "after" in fields else None,
            after_page=after_page,
            index=index,
            moved=fields.get("moved") is True,
        )


_NO_BACKGROUNDS: Mapping[str, tuple[str, str]] = MappingProxyType({})
_NO_PAGES: Mapping[str, PageRecord] = MappingProxyType({})


@dataclass(frozen=True, slots=True)
class RevisionRecords:
    """What one revision changed: per page, each object before and after.

    ``objects`` maps a page id to ``{object id: ObjectRecord}`` for every
    object whose state or place in the stack the revision changed.
    ``backgrounds`` maps a page id to its ``(before, after)`` background when
    the revision changed it. ``pages`` maps a page id to its
    :class:`PageRecord` when the revision added, renamed, moved or deleted it.
    """

    objects: Mapping[str, Mapping[str, ObjectRecord]]
    backgrounds: Mapping[str, tuple[str, str]] = _NO_BACKGROUNDS
    pages: Mapping[str, PageRecord] = _NO_PAGES

    def get(self, page_id: str, obj_id: str) -> ObjectRecord | None:
        return self.objects.get(page_id, {}).get(obj_id)

    def empty(self) -> bool:
        """Whether the revision changed nothing: no object, no background, no page."""
        return not (self.objects or self.backgrounds or self.pages)

    def weight(self) -> int:
        """About how many bytes these records hold in memory (:func:`approx_bytes`).

        A page with more than ``_WEIGHED`` records is weighed from that many
        spread over it, so recording a batch that changed thousands of objects
        does not walk every one of them twice more.
        """
        total = 160 * (len(self.backgrounds) + len(self.pages))
        for records in self.objects.values():
            count = len(records)
            if count <= _WEIGHED:
                total += sum(record.weight() for record in records.values())
                continue
            step = count // _WEIGHED
            sample = sum(record.weight() for record in islice(records.values(), 0, None, step))
            total += sample * count // len(range(0, count, step))
        return total

    def to_dict(self, pages: Mapping[str, Page]) -> tuple[dict[str, Any], int]:
        """The saved form (``objects`` and, when any, ``backgrounds``) and its cost in bytes."""
        objects: dict[str, dict[str, Any]] = {}
        size = 0
        for page_id, records in self.objects.items():
            page = pages.get(page_id)
            entries: dict[str, Any] = {}
            for obj_id, record in records.items():
                live = page.get(obj_id) if page is not None and record.after is not None else None
                entries[obj_id], cost = record.to_dict(live)
                size += cost
            objects[page_id] = entries
        out: dict[str, Any] = {"objects": objects}
        if self.backgrounds:
            out["backgrounds"] = {
                page_id: {"before": before, "after": after}
                for page_id, (before, after) in self.backgrounds.items()
            }
        if self.pages:
            # Not "pages": a saved records entry also carries the revision's own "pages".
            out["page_records"] = {pid: record.to_dict() for pid, record in self.pages.items()}
            size += _json_size(out["page_records"])
        return out, size

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], pages: Mapping[str, Page]) -> RevisionRecords:
        """Read saved records; ``KeyError``, ``TypeError`` or ``ValueError`` when malformed."""
        objects_raw: object = data["objects"]
        if not isinstance(objects_raw, dict):
            raise ValueError("objects must map page ids to records")
        objects: dict[str, Mapping[str, ObjectRecord]] = {}
        for page_id, entries in cast("dict[object, object]", objects_raw).items():
            if not isinstance(page_id, str) or not isinstance(entries, dict):
                raise ValueError("objects must map page ids to records")
            page = pages.get(page_id)
            records: dict[str, ObjectRecord] = {}
            for obj_id, entry in cast("dict[object, object]", entries).items():
                if not isinstance(obj_id, str) or not isinstance(entry, dict):
                    raise ValueError("a record must be an object keyed by its object id")
                fields = {str(k): v for k, v in cast("dict[object, Any]", entry).items()}
                live = page.get(obj_id) if page is not None else None
                record = ObjectRecord.from_dict(fields, live)
                for state in (record.before, record.after):
                    if state is not None and state.id != obj_id:
                        raise ValueError(f"record keyed {obj_id!r} holds {state.id!r}")
                records[obj_id] = record
            objects[page_id] = MappingProxyType(records)
        backgrounds: dict[str, tuple[str, str]] = {}
        raw_backgrounds: object = data.get("backgrounds")
        if raw_backgrounds is not None:
            if not isinstance(raw_backgrounds, dict):
                raise ValueError("backgrounds must be an object")
            for page_id, entry in cast("dict[object, object]", raw_backgrounds).items():
                pair = cast("dict[object, object]", entry) if isinstance(entry, dict) else {}
                before, after = pair.get("before"), pair.get("after")
                if not (
                    isinstance(page_id, str) and isinstance(before, str) and isinstance(after, str)
                ):
                    raise ValueError("a background record needs before and after colours")
                backgrounds[page_id] = (before, after)
        page_records: dict[str, PageRecord] = {}
        raw_pages: object = data.get("page_records")
        if raw_pages is not None:
            if not isinstance(raw_pages, dict):
                raise ValueError("page_records must be an object")
            for page_id, entry in cast("dict[object, object]", raw_pages).items():
                if not isinstance(page_id, str):
                    raise ValueError("page_records must be keyed by page id")
                page_records[page_id] = PageRecord.from_dict(entry)
        return cls(
            objects=MappingProxyType(objects),
            backgrounds=MappingProxyType(backgrounds),
            pages=MappingProxyType(page_records),
        )


RecordedLog = tuple[tuple[Revision, RevisionRecords | None], ...]
"""The recorded revisions, oldest first, each with its records (``None`` once dropped)."""


def _log_entry(revision: Revision, room: int) -> tuple[dict[str, Any], int]:
    """A log entry as saved, its touched ids cut to ``room`` bytes, and the bytes they took."""
    entry = revision.to_dict()
    cost = sum(len(obj_id) + 3 for ids in revision.touched.values() for obj_id in ids)
    if cost <= room:
        return entry, cost
    spent = 0
    touched: dict[str, list[str]] = {}
    more: dict[str, int] = dict(revision.touched_more)
    for page_id, ids in revision.touched.items():
        kept: list[str] = []
        for obj_id in ids:
            if spent + len(obj_id) + 3 > room:
                break
            spent += len(obj_id) + 3
            kept.append(obj_id)
        touched[page_id] = kept
        if len(kept) < len(ids):
            more[page_id] = more.get(page_id, 0) + len(ids) - len(kept)
    entry["touched"] = touched
    entry["touched_more"] = more
    return entry, spent


def save_records(
    log: RecordedLog,
    pages: Mapping[str, Page],
    *,
    max_bytes: int = RECORDS_SAVE_BYTES,
    max_log_bytes: int = RECORD_LOG_SAVE_BYTES,
) -> list[dict[str, Any]]:
    """The saved ``records`` of a document: every log entry, the newest with their records.

    Records are written newest first until ``max_bytes`` of object states is
    reached; the revision that would pass it, and every older one, is saved
    with its log entry only. The log entries themselves are bounded too: the
    newest list every id they touched until ``max_log_bytes`` of ids is
    written, the rest keep what still fits and count what does not
    (``touched_more``; such an entry, and every older one, is saved without
    records). The result is oldest first and depends on nothing but ``log``
    and ``pages``, so saving twice gives the same bytes.
    """
    out: list[dict[str, Any]] = []
    spent = 0
    log_spent = 0
    full = False
    for revision, records in reversed(log):
        entry, cost = _log_entry(revision, max(0, max_log_bytes - log_spent))
        log_spent += cost
        if "touched_more" in entry:
            full = True  # a revision is not rolled back from a list of some of its ids
            max_log_bytes = log_spent  # and the older entries list none: the budget is spent
        if records is not None and not full:
            body, size = records.to_dict(pages)
            if spent + size > max_bytes:
                full = True
            else:
                spent += size
                entry.update(body)
        out.append(entry)
    out.reverse()
    return out


def load_records(raw: object, pages: Mapping[str, Page], *, revision: int) -> RecordedLog:
    """Read a saved ``records`` list. A board always opens: what does not read is dropped.

    Entries are read newest first. The first one that is malformed, out of
    order or ahead of ``revision`` ends the log (it and every older entry are
    dropped); the first whose records do not read ends the records (it and
    every older entry keep their log entry only). Each drop is logged.
    """
    if raw is None:
        return ()
    if not isinstance(raw, list):
        _log.warning("saved records are not a list; dropped")
        return ()
    found: list[tuple[Revision, RevisionRecords | None]] = []
    newest = revision + 1
    keep_records = True
    for item in reversed(cast("list[object]", raw)):
        try:
            if not isinstance(item, dict):
                raise ValueError("a records entry must be an object")
            fields = {str(k): v for k, v in cast("dict[object, Any]", item).items()}
            entry = Revision.from_dict(fields)
            if entry.rev >= newest:
                raise ValueError(f"revision {entry.rev} is out of order")
        except (KeyError, TypeError, ValueError) as exc:
            _log.warning("saved records: %s; it and the older entries are dropped", exc)
            break
        newest = entry.rev
        records: RevisionRecords | None = None
        if keep_records and "objects" in fields:
            try:
                records = RevisionRecords.from_dict(fields, pages)
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                _log.warning(
                    "saved records of revision %d do not read (%s); "
                    "it and the older revisions cannot be rolled back",
                    entry.rev,
                    exc,
                )
        if records is None:
            keep_records = False
        found.append((entry, records))
    found.reverse()
    return tuple(found)


@dataclass(frozen=True, slots=True)
class Changes:
    """What ``Document.changes_since(since)`` answers.

    ``revision`` is the Document's current revision and ``revisions`` the
    records after ``since``, oldest first. ``complete`` is false when the
    journal does not reach back to ``since`` (the Document was loaded later,
    the journal was trimmed, or ``since`` is ahead of ``revision``): read the
    page again instead of trusting the list.
    """

    revision: int
    since: int
    complete: bool
    revisions: tuple[Revision, ...]
    questions: tuple[dict[str, Any], ...] = ()
    """Questions asked, answered or changed after ``since`` (``apeSketch.questions``)."""

    def touched(self) -> dict[str, tuple[str, ...]]:
        """Every id touched after ``since``, per page, in first-touched order."""
        merged: dict[str, dict[str, None]] = {}
        for revision in self.revisions:
            for page_id, ids in revision.touched.items():
                merged.setdefault(page_id, {}).update(dict.fromkeys(ids))
        return {page_id: tuple(ids) for page_id, ids in merged.items()}

    def pages(self) -> tuple[str, ...]:
        """Every page changed as a whole after ``since``."""
        merged: dict[str, None] = {}
        for revision in self.revisions:
            merged.update(dict.fromkeys(revision.pages))
        return tuple(merged)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "revision": self.revision,
            "since": self.since,
            "complete": self.complete,
            "revisions": [revision.to_dict() for revision in self.revisions],
        }
        if self.questions:
            out["questions"] = [dict(event) for event in self.questions]
        return out


def make_revision(
    rev: int,
    kind: RevisionKind,
    footprints: Iterable[OpIds],
    *,
    author: str = "",
    note: str = "",
    reverts: int | None = None,
    changed: bool = True,
) -> Revision:
    """Fold the footprints of a revision's ops into its journal record.

    ``changed`` false is a revision that left everything as it was (its
    records are empty): it is journaled, with its author, note and op count,
    and touches nothing, so it makes no batch stale and blocks no rollback.
    """
    touched: dict[str, dict[str, None]] = {}
    pages: dict[str, None] = {}
    count = 0
    for ids in footprints:
        count += 1
        if not changed:
            continue
        if ids.whole_page:
            pages[ids.page_id] = None
        names = ids.touched()
        if names:
            touched.setdefault(ids.page_id, {}).update(dict.fromkeys(names))
    return Revision(
        rev=rev,
        kind=kind,
        author=author,
        note=note,
        ops=count,
        # Read-only: the record is shared by everyone who asks the journal.
        touched=MappingProxyType({page_id: tuple(ids) for page_id, ids in touched.items()}),
        pages=tuple(pages),
        reverts=reverts,
    )


def _made(made: set[tuple[str, str]], page_id: str, obj_id: str) -> bool:
    """Whether the batch itself created ``obj_id``, or the object ``obj_id`` is a part of."""
    if (page_id, obj_id) in made:
        return True
    return PART_SEP in obj_id and (page_id, obj_id.split(PART_SEP, 1)[0]) in made


def _put_back(target: Revision, records: RevisionRecords | None, page_id: str) -> set[str]:
    """The ids on ``page_id`` a rollback of ``target`` only put back: what it touched or changed."""
    back = set(target.touched.get(page_id, ()))
    if records is not None:
        back.update(records.objects.get(page_id, ()))
    return back


def _owner(obj_id: str) -> str:
    """The object a journaled id belongs to: itself, or what it is a part of."""
    return obj_id.split(PART_SEP, 1)[0] if PART_SEP in obj_id else obj_id


def _relinked(entries: Mapping[str, ObjectRecord]) -> frozenset[str]:
    """The ids these records changed without a record of their own.

    The objects taken into or out of a holder (``KindSpec.children``: their
    own state is as it was, the frame's says where they are), and the groups
    that gained or lost a member (a group is not an object: it is its
    members' ``group_id``).
    """
    out: set[str] = set()
    for record in entries.values():
        before, after = record.before, record.after
        was = before.group_id if before is not None else None
        now = after.group_id if after is not None else None
        if was != now:
            out.update(group for group in (was, now) if group is not None)
        held: list[set[str]] = []
        for state in (before, after):
            hook = spec_of(state).children if state is not None else None
            held.append(set(hook(state)) if hook is not None and state is not None else set())
        out |= held[0] ^ held[1]
    return frozenset(out)


@dataclass(frozen=True, slots=True)
class _Later:
    """One revision after another that still stands, as a rollback of the earlier one sees it."""

    revision: Revision
    records: RevisionRecords | None
    """Its records (``None``: live ink, or dropped: then the journal alone decides)."""
    target: Revision | None = None
    """The revision it rolled back, when that one is later too: what it put back cancels."""
    target_records: RevisionRecords | None = None


class History:
    """The journal and the index. Not thread-safe: the Document's lock guards it."""

    def __init__(
        self,
        *,
        floor: int = 0,
        limit: int = JOURNAL_LIMIT,
        records_limit: int = RECORDS_LIMIT,
        records_memory_bytes: int = RECORDS_MEMORY_BYTES,
    ) -> None:
        self.floor = floor
        self._journal: deque[Revision] = deque(maxlen=limit)
        self._object_rev: dict[str, dict[str, int]] = {}
        self._page_rev: dict[str, int] = {}
        # page id -> {id: last revision that touched a part *inside* that id}.
        self._inside_rev: dict[str, dict[str, int]] = {}
        # The recorded revisions (every one but live ink), oldest first, and the
        # records of the newest of them. Both keyed by revision, in order.
        self._recorded: dict[int, Revision] = {}
        self._records: dict[int, RevisionRecords] = {}
        # When each recorded revision of this run was made (epoch seconds). Memory
        # only: a save does not keep it, so a loaded revision has no time.
        self._times: dict[int, float] = {}
        self._records_limit = max(0, records_limit)
        # What each revision's records weigh (``RevisionRecords.weight``), and the sum.
        self._weights: dict[int, int] = {}
        self._weight = 0
        self._records_memory_bytes = max(0, records_memory_bytes)
        # Per revision with records, the ids it changed that have no record of their own,
        # per page (``_relinked``): a frame's children taken in or let go, a group.
        self._relinked: dict[int, dict[str, frozenset[str]]] = {}
        # Read from the recorded log on demand, dropped when it changes (``_log_changed``).
        self._rollback_of: dict[int, int] | None = None
        self._undone_now: set[int] | None = None

    @property
    def records_limit(self) -> int:
        return self._records_limit

    @records_limit.setter
    def records_limit(self, value: int) -> None:
        self._records_limit = max(0, value)
        self._trim_records()

    @property
    def records_memory_bytes(self) -> int:
        return self._records_memory_bytes

    @records_memory_bytes.setter
    def records_memory_bytes(self, value: int) -> None:
        self._records_memory_bytes = max(0, value)
        self._trim_records()

    @property
    def records_weight(self) -> int:
        """What the records kept now weigh, in estimated bytes (``approx_bytes``)."""
        return self._weight

    def _keep_records(self, rev: int, records: RevisionRecords) -> None:
        self._records[rev] = records
        weight = records.weight()
        self._weights[rev] = weight
        self._weight += weight
        relinked = {
            page_id: ids
            for page_id, entries in records.objects.items()
            if (ids := _relinked(entries))
        }
        if relinked:
            self._relinked[rev] = relinked

    def _drop_records(self, rev: int) -> None:
        if self._records.pop(rev, None) is not None:
            self._weight -= self._weights.pop(rev, 0)
            self._relinked.pop(rev, None)

    def _trim_records(self) -> None:
        while len(self._recorded) > RECORD_LOG_LIMIT:
            oldest = next(iter(self._recorded))
            del self._recorded[oldest]
            self._log_changed()
            self._drop_records(oldest)
            self._times.pop(oldest, None)
        while len(self._records) > self._records_limit:
            self._drop_records(next(iter(self._records)))
        # The newest revision keeps its records whatever they weigh: a batch can
        # always be rolled back right after it was made.
        while self._weight > self._records_memory_bytes and len(self._records) > 1:
            self._drop_records(next(iter(self._records)))

    def restore_recorded(self, log: RecordedLog) -> None:
        """Take a loaded document's recorded revisions (``load_records``), oldest first."""
        self._recorded = {revision.rev: revision for revision, _ in log}
        self._log_changed()
        self._records = {}
        self._weights = {}
        self._weight = 0
        self._relinked = {}
        for revision, records in log:
            if records is not None:
                self._keep_records(revision.rev, records)
        self._trim_records()

    def purge(self, *, revision: int) -> int:
        """Forget every revision: the journal, the log and all records. Returns how many went.

        For a person who wants what was erased from the board gone from its
        history too (the records keep each erased object as it was). The
        history starts again at ``revision``, as for a document just loaded
        without a log: nothing before it can be rolled back or restored to,
        and a batch based on an earlier revision is stale.
        """
        gone = len(self._recorded)
        self.floor = revision
        self._journal.clear()
        self._object_rev = {}
        self._page_rev = {}
        self._inside_rev = {}
        self._recorded = {}
        self._log_changed()
        self._records = {}
        self._times = {}
        self._weights = {}
        self._weight = 0
        self._relinked = {}
        return gone

    def authors(self) -> set[str]:
        """Everyone the history names: the authors of its revisions and of every recorded state.

        A new agent must not be given the actor of any of them: it would own
        their revisions, and could roll them back as its own.
        """
        names = {revision.author for revision in self._journal}
        names.update(revision.author for revision in self._recorded.values())
        for records in self._records.values():
            for entries in records.objects.values():
                for record in entries.values():
                    for state in (record.before, record.after):
                        if state is not None:
                            names.add(state.author)
        names.discard("")
        return names

    def recorded_log(self) -> RecordedLog:
        """Every recorded revision, oldest first, with its records (``None`` once dropped)."""
        return tuple((revision, self._records.get(rev)) for rev, revision in self._recorded.items())

    def revision(self, rev: int) -> Revision | None:
        """The log entry of revision ``rev`` when it is a recorded one still in the log."""
        return self._recorded.get(rev)

    def records_of(self, rev: int) -> RevisionRecords | None:
        """The before and after records of revision ``rev``; ``None`` when there are none."""
        return self._records.get(rev)

    def time_of(self, rev: int) -> float | None:
        """When recorded revision ``rev`` was made, in epoch seconds, if this run made it."""
        return self._times.get(rev)

    def undone(self) -> set[int]:
        """The revisions rolled back and not brought back since (``Document.revert_batch``)."""
        return self._undone()

    def reverted_by(self, rev: int) -> int | None:
        """The newest revision that rolled ``rev`` back, if any."""
        return self._rollbacks().get(rev)

    def _rollbacks(self) -> dict[int, int]:
        """``{revision: the newest revision that rolled it back}``, read from the log once."""
        found = self._rollback_of
        if found is None:
            found = {r.reverts: r.rev for r in self._recorded.values() if r.reverts is not None}
            self._rollback_of = found
        return found

    def touched_after(
        self, revision: Revision, *, first: bool = False
    ) -> dict[str, tuple[str, ...]]:
        """The ids ``revision`` touched that a later revision changed too, per page.

        Part ids nest as in :meth:`last_touched`; a whole-page change such as a
        new background does not count (:meth:`pages_after` reads the pages).
        What does not count either:

        - a later revision that changed nothing of the object: its records do
          not hold it (a ``set_lock`` to the value it had, a connector bound
          to it). Naming an object is not changing it. Taking it into or out
          of a frame is: the frame's record says so (``_relinked``);
        - a later revision that was itself rolled back, and its rollback for
          what it put back: the two cancel, so revisions can be rolled back
          newest first, one after the other.

        A later revision whose records are gone, and live ink, is judged by
        the ids it named. When the journal does not reach back to ``revision``
        (a document loaded since) the recorded revisions after it are read
        instead: live ink in between is then unknown, which the state check of
        a rollback covers.

        With ``first`` the answer stops at the first later revision that
        changed something: enough to say *whether* anything stands in the way
        (``Document.history_page``), without reading the rest of the log.
        """
        rev = revision.rev
        if not revision.touched:
            return {}
        if rev >= self.floor and not any(
            self.last_touched(page_id, obj_id, whole_page=False) > rev
            for page_id, ids in revision.touched.items()
            for obj_id in ids
        ):
            return {}  # the index names every later touch: none, so nothing changed
        found: dict[str, dict[str, None]] = {}
        wanted: dict[str, tuple[set[str], dict[str, list[str]], set[str]]] = {}
        for page_id, ids in revision.touched.items():
            holders: dict[str, list[str]] = {}
            for obj_id in ids:
                for holder in part_ancestors(obj_id):
                    holders.setdefault(holder, []).append(obj_id)
            wanted[page_id] = (set(ids), holders, {_owner(obj_id) for obj_id in ids})
        for later in self._standing_after(rev):
            entry = later.revision
            for page_id in wanted.keys() & (entry.touched.keys() | entry.touched_more.keys()):
                exact, holders, owners = wanted[page_id]
                hit = found.setdefault(page_id, {})
                if len(hit) == len(exact):
                    continue
                changed: Collection[str] | None = None
                if later.records is not None:
                    changed = later.records.objects.get(page_id, {})
                    linked = self._relinked.get(entry.rev, {}).get(page_id)
                    if linked:
                        changed = {*changed, *linked}
                    if not changed or (
                        owners.isdisjoint(changed)
                        if len(changed) <= len(owners)
                        else not any(owner in changed for owner in owners)
                    ):
                        continue  # it named them and changed none of them
                back: set[str] = set()
                if later.target is not None:
                    back = _put_back(later.target, later.target_records, page_id)
                if page_id in entry.touched_more:
                    # A loaded entry that lists only some of its ids: anything it changed.
                    hit.update(
                        dict.fromkeys(
                            obj_id
                            for obj_id in exact
                            if obj_id not in back
                            and (changed is None or _owner(obj_id) in changed)
                        )
                    )
                    continue
                for name in entry.touched.get(page_id, ()):
                    if name in back or (changed is not None and _owner(name) not in changed):
                        continue
                    if name in exact:
                        hit[name] = None
                    inside = holders.get(name)
                    if inside is not None:
                        hit.update(dict.fromkeys(inside))  # it wrote what holds them
                    if PART_SEP in name:
                        for holder in part_ancestors(name):
                            if holder in exact:
                                hit[holder] = None  # it wrote a part of it
            if first and any(found.values()):
                break
        out: dict[str, tuple[str, ...]] = {}
        for page_id, ids in revision.touched.items():
            hit = found.get(page_id)
            if hit:
                out[page_id] = tuple(obj_id for obj_id in ids if obj_id in hit)
        return out

    def pages_after(self, revision: Revision, pages: Collection[str]) -> tuple[str, ...]:
        """Which of ``pages`` a later revision added, renamed, moved or deleted.

        ``pages`` are the pages ``revision`` did that to (its page records): a
        rollback would put their name and place back over what the later
        revision made of them. Read from the later revisions' own page records
        (from the pages they changed as a whole when their records are gone);
        a revision rolled back since does not count, nor its rollback.
        """
        if not pages:
            return ()
        found: dict[str, None] = {}
        for later in self._standing_after(revision.rev):
            entry = later.revision
            if later.records is not None:
                named: Collection[str] = later.records.pages
            else:
                named = entry.pages
            if later.target is not None and later.target_records is not None:
                named = [pid for pid in named if pid not in later.target_records.pages]
            found.update(dict.fromkeys(pid for pid in named if pid in pages))
        return tuple(pid for pid in pages if pid in found)

    def _undone(self) -> set[int]:
        """The revisions rolled back and not brought back since (read from the log once)."""
        if self._undone_now is None:
            by = self._rollbacks()
            undone: set[int] = set()
            for target in sorted(by, reverse=True):  # a rollback is newer than its target
                if by[target] not in undone:
                    undone.add(target)
            self._undone_now = undone
        return self._undone_now

    def _log_changed(self) -> None:
        """The recorded log gained or lost an entry: what was read from it is stale."""
        self._rollback_of = None
        self._undone_now = None

    def _standing_after(self, rev: int) -> Iterator[_Later]:
        """The revisions after ``rev`` that still stand, oldest first, read as they are asked for.

        Left out: a revision rolled back since. Its rollback stays, with the
        revision it rolled back when that one is after ``rev`` too (what it
        put back cancels; what else it changed, a connector it freed, counts).
        The journal is every revision since it began; before that (a document
        loaded since) only the recorded revisions are known.
        """
        undone = self._undone()
        journal = self._journal
        begins = journal[0].rev if journal else None

        def standing(entry: Revision) -> _Later:
            target: Revision | None = None
            if entry.reverts is not None and entry.reverts > rev:
                target = self._recorded.get(entry.reverts)
            return _Later(
                revision=entry,
                records=self._records.get(entry.rev),
                target=target,
                target_records=self._records.get(target.rev) if target is not None else None,
            )

        if begins is None or begins > rev + 1:
            for number, entry in self._recorded.items():
                if begins is not None and number >= begins:
                    break
                if number > rev and number not in undone:
                    yield standing(entry)
        if begins is not None:
            # The journal is contiguous: skip straight to the first revision after rev.
            for entry in islice(journal, max(0, rev - (begins - 1)), None):
                if entry.rev not in undone:
                    yield standing(self._recorded.get(entry.rev, entry))

    @classmethod
    def restore(cls, records: Sequence[Revision], *, revision: int) -> History:
        """The history of a document loaded at ``revision`` from its saved ``records``.

        Only the newest run of contiguous records that ends exactly at
        ``revision`` is usable (a file whose log stops short, or has gaps,
        keeps what follows the gap). The journal then reaches back to the
        oldest of them, and the index is rebuilt from them. ``floor`` is the
        revision before the oldest kept record, or ``revision`` with none.
        Staleness is therefore exact for a base at or after that floor: an
        object last touched before it reads as touched at the floor, so a
        base older than the floor stays stale, as for a document with no log.
        """
        kept: list[Revision] = []
        expected = revision
        for record in reversed(records):
            if record.rev != expected:
                break
            kept.append(record)
            expected -= 1
        kept.reverse()
        history = cls(floor=kept[0].rev - 1 if kept else revision)
        for record in kept:
            history.record(record)
        return history

    def records(self, limit: int | None = None) -> tuple[Revision, ...]:
        """The newest ``limit`` journal records (all when ``None``), oldest first."""
        journal = self._journal
        if limit is None or limit >= len(journal):
            return tuple(journal)
        if limit <= 0:
            return ()
        return tuple(islice(journal, len(journal) - limit, None))

    def record(self, revision: Revision, records: RevisionRecords | None = None) -> None:
        """Journal ``revision``; with ``records`` it is a recorded revision (not live ink)."""
        self._journal.append(revision)
        if records is not None:
            self._recorded[revision.rev] = revision
            self._log_changed()
            self._keep_records(revision.rev, records)
            self._times[revision.rev] = time.time()
            self._trim_records()
        for page_id, ids in revision.touched.items():
            index = self._object_rev.setdefault(page_id, {})
            for obj_id in ids:
                index[obj_id] = revision.rev
                if PART_SEP in obj_id:
                    inside = self._inside_rev.setdefault(page_id, {})
                    for holder in part_ancestors(obj_id):
                        inside[holder] = revision.rev
        for page_id in revision.pages:
            self._page_rev[page_id] = revision.rev

    def since(self, rev: int, *, current: int) -> Changes:
        journal = self._journal
        oldest = journal[0].rev - 1 if journal else current
        complete = oldest <= rev <= current
        if not journal or rev >= current:
            return Changes(revision=current, since=rev, complete=complete, revisions=())
        # Records are contiguous: one per revision, in order.
        start = max(0, rev - oldest)
        return Changes(
            revision=current,
            since=rev,
            complete=complete,
            revisions=tuple(islice(journal, start, None)),
        )

    def last_touched(
        self, page_id: str, obj_id: str, *, inside: bool = True, whole_page: bool = True
    ) -> int:
        """Last revision that touched ``obj_id``; ``floor`` when the journal never saw it.

        Part ids (``ops._base.part_id``): a part was touched when anything
        that holds it was (``a/b`` by a write to ``a``), and, with ``inside``,
        when anything inside it was (``a`` by a write to ``a/b``). ``inside``
        is for what an op writes as a whole; what it only reads is not changed
        by a write to something inside it. With ``whole_page`` a change to the
        page as a whole (``clear_page``, ``set_background``) counts as a touch
        of everything on it, as the rebase check reads it.
        """
        index = self._object_rev.get(page_id, {})
        last = index.get(obj_id, self.floor)
        if whole_page:
            last = max(last, self._page_rev.get(page_id, self.floor))
        if PART_SEP in obj_id:
            for holder in part_ancestors(obj_id):
                last = max(last, index.get(holder, self.floor))
        if inside:
            last = max(last, self._inside_rev.get(page_id, {}).get(obj_id, self.floor))
        return last

    def knows(self, obj_id: str) -> bool:
        """Whether any page ever had ``obj_id`` touched (erased ids included)."""
        return any(obj_id in index for index in self._object_rev.values())

    def changed_since(
        self,
        base: int,
        footprints: Sequence[OpIds],
        *,
        made: Iterable[tuple[str, str]] = (),
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """What a batch based on revision ``base`` would read or write that changed since.

        Returns ``(ids, pages)``: the ids its ops target (or change as a
        consequence: ``OpIds.dependents``; or read, for parts: ``OpIds.reads``)
        that were touched after ``base``, and the pages it works on that
        changed as a whole after ``base``. Both empty means the batch can be
        rebased. Pen ops and the objects the batch itself creates never count
        (``made``: those earlier ops of the batch created, when ``footprints``
        is a part of it); nor do the parts of such an object.

        An op on every object of a page (``clear_page``) targets all of them:
        any change to the page makes it stale. An op on the page itself only
        (``set_background``) conflicts with another whole-page change, not
        with ink landing meanwhile.
        """
        changed: dict[str, None] = {}
        pages: dict[str, None] = {}
        made = set(made)
        for ids in footprints:
            page_id = ids.page_id
            if not ids.pen:
                if self._page_rev.get(page_id, self.floor) > base:
                    pages[page_id] = None
                index = self._object_rev.get(page_id, {})
                if ids.every_object:
                    changed.update(
                        dict.fromkeys(
                            obj_id
                            for obj_id, rev in index.items()
                            if rev > base and (page_id, obj_id) not in made
                        )
                    )
                for obj_id in (*ids.targets, *ids.dependents):
                    if _made(made, page_id, obj_id):
                        continue
                    if self.last_touched(page_id, obj_id) > base:
                        changed[obj_id] = None
                for obj_id in ids.reads:
                    if _made(made, page_id, obj_id):
                        continue
                    if self.last_touched(page_id, obj_id, inside=False) > base:
                        changed[obj_id] = None
            if ids.created is not None:
                made.add((page_id, ids.created))
        return tuple(changed), tuple(pages)
