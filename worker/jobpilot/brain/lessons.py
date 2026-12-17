"""Semantic memory: lessons (`brain_lessons`, CONTRACTS §17).

A lesson is one short sentence the agent learned from outcomes ("First emails under 100 words get positive
replies"), with a scope (`global`, `skill:<playbook>` or `segment:<label>`, e.g. `segment:seed`), evidence (the
outcome ids it rests on) and two counters:

- `support` grows when a later outcome agrees, `contradict` when one disagrees (each outcome counts once);
- a lesson becomes `active` at support >= 3 and contradict <= support / 3 (only active lessons reach prompts);
- it is `retired` once contradicted (contradict > support / 3). Retired lessons are history: new evidence starts a
  new lesson instead of reviving them.

Every lesson text passes `constitution.violations` before it is stored or used, so a lesson can never smuggle in
"skip approval" or "email the guessed address".
"""
from __future__ import annotations

import difflib
import logging
import re
from typing import Any, Iterable

from ..ai import textutil as tu
from ..ai.support import as_now, iso
from ..events import log as log_event
from . import PLAYBOOK_NAMES, constitution

log = logging.getLogger(__name__)

MAX_TEXT = 300
MAX_EVIDENCE = 50
SIMILAR = 0.75          # normalised similarity at which two lesson texts are the same lesson
STANCES = ("support", "contradict")
_SCOPE_RE = re.compile(r"^(?:global|skill:[a-z_]+|segment:[a-z0-9_.\-]{1,40})$")


class LessonError(ValueError):
    """Bad lesson text, scope or evidence (the message says what to fix)."""


def check_scope(scope: str | None) -> str:
    """'global' | 'skill:<playbook>' | 'segment:<label>' (lower case); raises LessonError otherwise."""
    s = (scope or "global").strip().lower()
    if not _SCOPE_RE.match(s):
        raise LessonError(f"bad scope {scope!r}: use 'global', 'skill:<playbook>' or 'segment:<label>'")
    if s.startswith("skill:") and s.split(":", 1)[1] not in PLAYBOOK_NAMES:
        raise LessonError(f"bad scope {scope!r}: skill must be one of {', '.join(PLAYBOOK_NAMES)}")
    return s


def clean_text(text: str | None) -> str:
    """One line, at most MAX_TEXT characters."""
    t = " ".join((text or "").split())
    return t if len(t) <= MAX_TEXT else tu.short(t, MAX_TEXT)


def status_for(support: int, contradict: int) -> str:
    """'retired' when contradicted, 'active' at support >= 3 (and contradict <= support/3), else 'proposed'."""
    if contradict >= 1 and contradict > support / 3:
        return "retired"
    if support >= 3:
        return "active"
    return "proposed"


def _tokens(text: str) -> list[str]:
    return tu.content_tokens(text)


def similarity(a: str, b: str) -> float:
    """0..1: mean of token-set Jaccard and sequence similarity of the stemmed content words.

    Lessons that mention different numbers ('under 100 words' vs 'under 150 words') are never the same lesson.
    """
    if tu.numbers(a) != tu.numbers(b):
        return 0.0
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    sa, sb = set(ta), set(tb)
    jaccard = len(sa & sb) / len(sa | sb)
    seq = difflib.SequenceMatcher(None, " ".join(ta), " ".join(tb)).ratio()
    return round((jaccard + seq) / 2, 4)


def find_similar(store: Any, text: str, scope: str, *, statuses: tuple[str, ...] = ("proposed", "active"),
                 threshold: float = SIMILAR) -> dict | None:
    """The most similar live lesson in the same scope (or, at a higher bar, any scope), or None."""
    rows = store.select("brain_lessons", {"status": ("in", list(statuses))})
    best: tuple[float, dict] | None = None
    for row in rows:
        score = similarity(text, row.get("text") or "")
        bar = threshold if row.get("scope") == scope else max(threshold, 0.9)
        if score >= bar and (best is None or score > best[0]):
            best = (score, row)
    return best[1] if best else None


def _evidence_ids(row: dict) -> set[str]:
    return {str(e.get("id")) for e in (row.get("evidence") or []) if isinstance(e, dict) and e.get("id")}


def _clean_evidence(evidence: Iterable[Any] | None, stance: str, now: str) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for item in evidence or []:
        entry = dict(item) if isinstance(item, dict) else {"id": str(item)}
        eid = str(entry.get("id") or "").strip()
        if not eid or eid in seen:
            continue
        seen.add(eid)
        entry = {k: v for k, v in entry.items() if isinstance(v, (str, int, float, bool)) or v is None}
        entry.update({"id": eid[:80], "stance": stance, "at": entry.get("at") or now})
        out.append(entry)
    return out


def observe(store: Any, settings: Any, *, text: str, scope: str = "global", stance: str = "support",
            evidence: Iterable[Any] | None = None, source: str = "reflection", now: Any = None) -> dict:
    """Record that outcomes support or contradict a lesson; creates the lesson when it is new (support only).

    Returns {"action": "added"|"supported"|"contradicted"|"duplicate"|"ignored"|"rejected", "lesson": row|None,
    "status": new status, "previous": status before (None for a new lesson), "violations": [...]}. Each evidence id counts once per lesson, so re-running a
    reflection over the same outcomes changes nothing. Logs lesson_added / lesson_promoted / lesson_retired.
    """
    if stance not in STANCES:
        raise LessonError(f"stance must be one of {STANCES}")
    stamp = iso(as_now(now))
    body = clean_text(text)
    scope = check_scope(scope)
    if len(body) < 12:
        raise LessonError("lesson text is too short: write one complete sentence")
    hits = constitution.violations(body)
    if hits:
        log_event(store, "note", kind="lesson_rejected", source=source, scope=scope, violations=hits[:5])
        return {"action": "rejected", "lesson": None, "status": None, "previous": None, "violations": hits}
    items = _clean_evidence(evidence, stance, stamp)
    match = find_similar(store, body, scope)
    if match is None:
        if stance == "contradict":
            return {"action": "ignored", "lesson": None, "status": None, "previous": None, "violations": []}
        support = max(len(items), 1)
        status = status_for(support, 0)
        row = store.insert("brain_lessons", [{"text": body, "scope": scope, "evidence": items[-MAX_EVIDENCE:],
                                              "support": support, "contradict": 0, "status": status,
                                              "source": source if source in ("reflection", "sprint", "owner")
                                              else "reflection"}])[0]
        log_event(store, "lesson_added", lesson_id=row.get("id"), scope=scope, source=source, support=support,
                  evidence=[e["id"] for e in items][:10])
        if status == "active":
            log_event(store, "lesson_promoted", lesson_id=row.get("id"), support=support, contradict=0)
        return {"action": "added", "lesson": row, "status": status, "previous": None, "violations": []}
    known = _evidence_ids(match)
    fresh = [e for e in items if e["id"] not in known]
    if not fresh:
        return {"action": "duplicate", "lesson": match, "status": match.get("status"),
                "previous": match.get("status"), "violations": []}
    support = int(match.get("support") or 0) + (len(fresh) if stance == "support" else 0)
    contradict = int(match.get("contradict") or 0) + (len(fresh) if stance == "contradict" else 0)
    status = status_for(support, contradict)
    evidence_rows = (list(match.get("evidence") or []) + fresh)[-MAX_EVIDENCE:]
    updated = store.update("brain_lessons", {"id": match["id"]},
                           {"support": support, "contradict": contradict, "status": status,
                            "evidence": evidence_rows, "updated_at": stamp})
    row = updated[0] if updated else {**match, "support": support, "contradict": contradict, "status": status}
    if status != match.get("status"):
        if status == "active":
            log_event(store, "lesson_promoted", lesson_id=match["id"], support=support, contradict=contradict)
        elif status == "retired":
            log_event(store, "lesson_retired", lesson_id=match["id"], support=support, contradict=contradict)
    return {"action": "supported" if stance == "support" else "contradicted", "lesson": row, "status": status,
            "previous": match.get("status"), "violations": []}


def propose(store: Any, settings: Any, *, text: str, scope: str = "global", evidence: Iterable[Any] | None = None,
            source: str = "owner", now: Any = None) -> dict:
    """A new lesson from the owner or Claude Code: stored as `proposed` (support 1), never as active.

    A near-duplicate of a live lesson is returned unchanged (`"action": "exists"`) instead of adding support, so
    proposals cannot promote a lesson; only outcomes (reflection) move the counters.
    """
    body = clean_text(text)
    scope = check_scope(scope)
    if len(body) < 12:
        raise LessonError("lesson text is too short: write one complete sentence")
    hits = constitution.violations(body)
    if hits:
        log_event(store, "note", kind="lesson_rejected", source=source, scope=scope, violations=hits[:5])
        return {"action": "rejected", "lesson": None, "status": None, "violations": hits}
    existing = find_similar(store, body, scope)
    if existing is not None:
        return {"action": "exists", "lesson": existing, "status": existing.get("status"), "violations": []}
    stamp = iso(as_now(now))
    items = _clean_evidence(evidence, "support", stamp)
    row = store.insert("brain_lessons", [{"text": body, "scope": scope, "evidence": items[-MAX_EVIDENCE:],
                                          "support": 1, "contradict": 0, "status": "proposed",
                                          "source": source if source in ("reflection", "sprint", "owner")
                                          else "owner"}])[0]
    log_event(store, "lesson_added", lesson_id=row.get("id"), scope=scope, source=source, support=1,
              evidence=[e["id"] for e in items][:10])
    return {"action": "added", "lesson": row, "status": "proposed", "violations": []}


_SPECIFICITY = {"segment": 0, "skill": 1, "global": 2}


def top(store: Any, *, scopes: Iterable[str], k: int = 6) -> list[dict]:
    """Active lessons for these scopes, most specific and best supported first (rule-breaking text dropped)."""
    wanted = [s for s in dict.fromkeys(scopes) if s]
    if not wanted or k <= 0:
        return []
    rows = store.select("brain_lessons", {"status": "active", "scope": ("in", wanted)})
    rows = [r for r in rows if r.get("text") and not constitution.violations(r["text"])]
    rows.sort(key=lambda r: (_SPECIFICITY.get(str(r.get("scope")).split(":", 1)[0], 3),
                             -(int(r.get("support") or 0) - int(r.get("contradict") or 0)), -int(r.get("id") or 0)))
    return rows[:k]


__all__ = ["LessonError", "MAX_TEXT", "SIMILAR", "STANCES", "check_scope", "clean_text", "find_similar", "observe",
           "propose", "similarity", "status_for", "top"]
