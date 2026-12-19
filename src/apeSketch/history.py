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
ink is drawn after it. Three bounds, oldest dropped first:

- the newest ``RECORD_LOG_LIMIT`` recorded revisions keep their log entry
  (author, note, touched ids);
- the newest ``RECORDS_LIMIT`` of them keep their records, in memory and in
  a save;
- a save writes at most ``RECORDS_SAVE_BYTES`` of records (:func:`save_records`).

A revision past a bound keeps its log entry and loses its records: it can no
longer be rolled back, and the host says so.
"""

from __future__ import annotations

import json
import logging
import time
from collections import deque
from collections.abc import Iterable, Mapping, Sequence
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

_LIVE_COST = 18
"""What ``"after_live":true`` costs a save, in bytes."""

_log = logging.getLogger(__name__)

RevisionKind = Literal["op", "batch"]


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
        return cls(
            rev=rev,
            kind=kind,
            author=author,
            note=note,
            ops=ops,
            touched=MappingProxyType(touched),
            pages=tuple(cast("list[str]", page_names)),
            reverts=reverts,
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


def save_records(
    log: RecordedLog, pages: Mapping[str, Page], *, max_bytes: int = RECORDS_SAVE_BYTES
) -> list[dict[str, Any]]:
    """The saved ``records`` of a document: every log entry, the newest with their records.

    Records are written newest first until ``max_bytes`` of object states is
    reached; the revision that would pass it, and every older one, is saved
    with its log entry only. The result is oldest first and depends on nothing
    but ``log`` and ``pages``, so saving twice gives the same bytes.
    """
    out: list[dict[str, Any]] = []
    spent = 0
    full = False
    for revision, records in reversed(log):
        entry = revision.to_dict()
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
) -> Revision:
    """Fold the footprints of a revision's ops into its journal record."""
    touched: dict[str, dict[str, None]] = {}
    pages: dict[str, None] = {}
    count = 0
    for ids in footprints:
        count += 1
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


def _without(
    rollback: Revision, target: Revision, records: RevisionRecords | None
) -> Revision:
    """``rollback`` without the ids ``target`` touched or changed: what it only put back."""
    touched: dict[str, tuple[str, ...]] = {}
    for page_id, ids in rollback.touched.items():
        back = set(target.touched.get(page_id, ()))
        if records is not None:
            back.update(records.objects.get(page_id, ()))
        rest = tuple(obj_id for obj_id in ids if obj_id not in back)
        if rest:
            touched[page_id] = rest
    return Revision(
        rev=rollback.rev,
        kind=rollback.kind,
        author=rollback.author,
        note=rollback.note,
        ops=rollback.ops,
        touched=MappingProxyType(touched),
        pages=(),
        reverts=rollback.reverts,
    )


class History:
    """The journal and the index. Not thread-safe: the Document's lock guards it."""

    def __init__(
        self,
        *,
        floor: int = 0,
        limit: int = JOURNAL_LIMIT,
        records_limit: int = RECORDS_LIMIT,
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

    @property
    def records_limit(self) -> int:
        return self._records_limit

    @records_limit.setter
    def records_limit(self, value: int) -> None:
        self._records_limit = max(0, value)
        self._trim_records()

    def _trim_records(self) -> None:
        while len(self._recorded) > RECORD_LOG_LIMIT:
            oldest = next(iter(self._recorded))
            del self._recorded[oldest]
            self._records.pop(oldest, None)
            self._times.pop(oldest, None)
        while len(self._records) > self._records_limit:
            del self._records[next(iter(self._records))]

    def restore_recorded(self, log: RecordedLog) -> None:
        """Take a loaded document's recorded revisions (``load_records``), oldest first."""
        self._recorded = {revision.rev: revision for revision, _ in log}
        self._records = {
            revision.rev: records for revision, records in log if records is not None
        }
        self._trim_records()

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
        found: int | None = None
        for revision in self._recorded.values():
            if revision.reverts == rev:
                found = revision.rev
        return found

    def touched_after(self, revision: Revision) -> dict[str, tuple[str, ...]]:
        """The ids ``revision`` touched that a later revision touched too, per page.

        Read from the index (part ids nest, as in :meth:`last_touched`; a
        whole-page change such as a new background does not count). A later
        revision that was itself rolled back does not count, and neither does
        its rollback for what it put back: the two cancel, so revisions can be
        rolled back newest first, one after the other. When the journal does
        not reach back to ``revision`` (a document loaded since), the recorded
        revisions after it are replayed instead: live ink in between is then
        unknown, which the state check of a rollback covers.
        """
        rev = revision.rev
        index = self
        if rev < self.floor or any(
            r.reverts is not None and r.rev > rev for r in self._recorded.values()
        ):
            index = self._replayed_after(rev)
        out: dict[str, tuple[str, ...]] = {}
        for page_id, ids in revision.touched.items():
            later = tuple(
                obj_id
                for obj_id in ids
                if index.last_touched(page_id, obj_id, whole_page=False) > rev
            )
            if later:
                out[page_id] = later
        return out

    def _undone(self) -> set[int]:
        """The revisions rolled back and not brought back since."""
        by = {r.reverts: r.rev for r in self._recorded.values() if r.reverts is not None}
        undone: set[int] = set()
        for target in sorted(by, reverse=True):  # a rollback is newer than what it rolls back
            if by[target] not in undone:
                undone.add(target)
        return undone

    def _replayed_after(self, rev: int) -> History:
        """An index of the revisions after ``rev`` that still stand.

        Left out: a revision rolled back since, and from its rollback the ids
        it put back (what else the rollback changed, a connector it freed,
        stays in).
        """
        later = {r.rev: r for r in self._recorded.values() if r.rev > rev}
        later.update({r.rev: r for r in self._journal if r.rev > rev})
        undone = self._undone()
        replay = History(floor=rev)
        for number in sorted(later):
            entry = later[number]
            if number in undone:
                continue
            target = later.get(entry.reverts) if entry.reverts is not None else None
            if target is not None:
                entry = _without(entry, target, self._records.get(target.rev))
            replay.record(entry)
        return replay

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
            self._records[revision.rev] = records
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
