"""Reading questions and their answers (spec item 14): what ``changes_since`` and agents see.

The question kind, its zone and the linking rule are ``kinds/question.py``.
This module reads the result: :func:`question_events` turns the revisions
after a base into one event per question that was asked, changed or answered
since (``Document.changes_since`` adds them as ``questions``), and
:func:`question_view` describes a question and its answers for an agent
(the MCP tool ``questions``).

An event names the question as it is now::

    {"question": "q3", "page_id": "p0", "content": "Which load case governs?",
     "status": "open", "answered": true, "answers": ["h-12", "t-4"],
     "agent_answers": [], "changed": ["h-12"], "by": "human", "rev": 17}

``answered`` says it has at least one answer on the page now (``status`` says
whether it still takes more); ``answers`` lists them all, bottom of the
z-order first; ``agent_answers`` those of them an agent wrote (questions are
for the person: an agent answers only with ``allow_foreign``, and these are
not the person's words); ``changed`` the answers touched since the base (new,
edited, unlinked or erased); ``by`` and ``rev`` the actor and revision of the latest
of those changes, or of the latest change of the question itself when no
answer changed. A question that is no longer on the page has no event. An empty text box
linked to a question is no answer yet (``kinds.question.counts_as_answer``):
placing one reports nothing; typing in it does.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from apeSketch.geometry import bbox
from apeSketch.history import Revision, RevisionRecords
from apeSketch.kinds.question import (
    QuestionObject,
    answer_region,
    answers_of,
    counts_as_answer,
)
from apeSketch.ops._base import PART_SEP, is_agent
from apeSketch.types import Page


def _answer_targets(states: Iterable[object]) -> set[str]:
    out: set[str] = set()
    for state in states:
        target = getattr(state, "answer_of", None)
        if isinstance(target, str) and counts_as_answer(state):
            out.add(target)
    return out


def question_events(
    revisions: Iterable[Revision],
    pages: Mapping[str, Page],
    records_of: Callable[[int], RevisionRecords | None],
) -> tuple[dict[str, Any], ...]:
    """One event per question asked, changed or answered in ``revisions`` (oldest first).

    An object a revision touched counts for a question when it is the question,
    or when it answers it now, or answered it before or after that revision (the
    revision's records, where they are kept: an answer unlinked or erased since
    still counts). Read under the Document lock, on the live pages.
    """
    if not any(page.questions for page in pages.values()):
        return ()
    # (page_id, question id) -> what the revisions did to it, in first-seen order.
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    for revision in revisions:
        records = records_of(revision.rev)
        for page_id, ids in revision.touched.items():
            page = pages.get(page_id)
            if page is None or not page.questions:
                continue
            for name in ids:
                oid = name.split(PART_SEP, 1)[0]
                now = page.get(oid)
                if isinstance(now, QuestionObject):
                    entry = seen.setdefault((page_id, oid), {"changed": {}})
                    entry["asked_by"] = (revision.author, revision.rev)
                    continue
                states: list[object] = [now]
                record = records.get(page_id, oid) if records is not None else None
                if record is not None:
                    states.extend((record.before, record.after))
                for qid in _answer_targets(states):
                    if qid not in page.questions:
                        continue
                    entry = seen.setdefault((page_id, qid), {"changed": {}})
                    entry["changed"][oid] = None
                    entry["answered_by"] = (revision.author, revision.rev)
    events: list[dict[str, Any]] = []
    for (page_id, qid), entry in seen.items():
        question = pages[page_id].questions[qid]
        found = answers_of(pages[page_id], qid)
        answers = [obj.id for obj in found]
        by, rev = entry.get("answered_by") or entry["asked_by"]
        events.append(
            {
                "question": qid,
                "page_id": page_id,
                "content": question.content,
                "status": question.status,
                "answered": bool(answers),
                "answers": answers,
                "agent_answers": [obj.id for obj in found if is_agent(obj.author)],
                "changed": list(entry["changed"]),
                "by": by,
                "rev": rev,
            }
        )
    return tuple(events)


def answer_view(obj: Any) -> dict[str, Any]:
    """One answer for an agent: what it is, who wrote it, where, and any text it carries."""
    box = bbox(obj)
    out: dict[str, Any] = {
        "id": obj.id,
        "kind": obj.kind,
        "author": obj.author,
        "bbox": None if box is None else box.to_dict(),
    }
    if obj.kind == "text":
        out["content"] = obj.content
    elif obj.kind == "stroke":
        out["points"] = len(obj.points)
        if obj.recognised_text is not None:
            out["recognised_text"] = obj.recognised_text
    return out


def question_view(page: Page, question: QuestionObject) -> dict[str, Any]:
    """A question and its answers as the agent tool ``questions`` returns them.

    ``answer_region`` is the zone grown to hold every answer: ``render`` it
    (``fit="region"``) to read handwriting. ``typed`` joins the answers that
    are text boxes and ``recognised`` the distinct recognised texts of the
    strokes, in z-order, for a quick read.
    """
    answers = answers_of(page, question.question_id)
    views = [answer_view(obj) for obj in answers]
    typed = [view["content"] for view in views if view["kind"] == "text" and view["content"]]
    recognised = list(
        dict.fromkeys(
            view["recognised_text"] for view in views if view.get("recognised_text")
        )
    )
    zx, zy, zw, zh = question.zone()
    return {
        "id": question.question_id,
        "page_id": page.page_id,
        "content": question.content,
        "status": question.status,
        "author": question.author,
        "box": {
            "x": question.x,
            "y": question.y,
            "width": question.width,
            "height": question.height,
        },
        "zone": {"x": zx, "y": zy, "width": zw, "height": zh},
        "answered": bool(answers),
        "answers": views,
        "ink": sum(1 for view in views if view["kind"] == "stroke"),
        "typed": typed,
        "recognised": recognised,
        "answer_region": answer_region(question, answers),
    }
