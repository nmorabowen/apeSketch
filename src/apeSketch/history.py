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
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import islice
from types import MappingProxyType
from typing import Any, Literal, cast

from apeSketch.ops._base import PART_SEP, OpIds, part_ancestors

JOURNAL_LIMIT = 20_000
"""Revisions the journal keeps. Live ink makes one per ``append_points``."""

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

    def to_dict(self) -> dict[str, Any]:
        return {
            "rev": self.rev,
            "kind": self.kind,
            "author": self.author,
            "note": self.note,
            "ops": self.ops,
            "touched": {page_id: list(ids) for page_id, ids in self.touched.items()},
            "pages": list(self.pages),
        }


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
        return cls(
            rev=rev,
            kind=kind,
            author=author,
            note=note,
            ops=ops,
            touched=MappingProxyType(touched),
            pages=tuple(cast("list[str]", page_names)),
        )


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
        return {
            "revision": self.revision,
            "since": self.since,
            "complete": self.complete,
            "revisions": [revision.to_dict() for revision in self.revisions],
        }


def make_revision(
    rev: int,
    kind: RevisionKind,
    footprints: Iterable[OpIds],
    *,
    author: str = "",
    note: str = "",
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
    )


def _made(made: set[tuple[str, str]], page_id: str, obj_id: str) -> bool:
    """Whether the batch itself created ``obj_id``, or the object ``obj_id`` is a part of."""
    if (page_id, obj_id) in made:
        return True
    return PART_SEP in obj_id and (page_id, obj_id.split(PART_SEP, 1)[0]) in made


class History:
    """The journal and the index. Not thread-safe: the Document's lock guards it."""

    def __init__(self, *, floor: int = 0, limit: int = JOURNAL_LIMIT) -> None:
        self.floor = floor
        self._journal: deque[Revision] = deque(maxlen=limit)
        self._object_rev: dict[str, dict[str, int]] = {}
        self._page_rev: dict[str, int] = {}
        # page id -> {id: last revision that touched a part *inside* that id}.
        self._inside_rev: dict[str, dict[str, int]] = {}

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

    def record(self, revision: Revision) -> None:
        self._journal.append(revision)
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

    def last_touched(self, page_id: str, obj_id: str, *, inside: bool = True) -> int:
        """Last revision that touched ``obj_id``; ``floor`` when the journal never saw it.

        Part ids (``ops._base.part_id``): a part was touched when anything
        that holds it was (``a/b`` by a write to ``a``), and, with ``inside``,
        when anything inside it was (``a`` by a write to ``a/b``). ``inside``
        is for what an op writes as a whole; what it only reads is not changed
        by a write to something inside it.
        """
        index = self._object_rev.get(page_id, {})
        last = max(index.get(obj_id, self.floor), self._page_rev.get(page_id, self.floor))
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
