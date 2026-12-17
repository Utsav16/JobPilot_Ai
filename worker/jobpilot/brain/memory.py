"""Preference memory: what the owner changes, approves and skips (CONTRACTS §17).

    record_edit(store, settings, *, outreach_id, before, after)   # owner edited a draft before approving it
    preferences(store, settings) -> dict                           # length, removed phrases, approval rates, ranker
    hints(store, settings, playbook) -> list[str]                  # short lines for brain.context

Where the data lives:
- the outreach writer stores the AI's draft in `outreach.checks["original"]` ({"subject", "body"}) when it creates
  the row, so any later difference is an owner edit (`scan_edits` finds them; `record_edit` can also be called
  directly, e.g. by the runtime when it sees an edited package);
- each recorded edit is a small summary in `outreach.checks["edits"]` (word counts, removed/added sentences,
  similarity), never sent anywhere; the event `note {kind: owner_edit}` carries only numbers, no text.
"""
from __future__ import annotations

import difflib
import hashlib
import logging
import statistics
import time
import weakref
from collections import Counter
from typing import Any

from ..ai import textutil as tu
from ..ai.guard import looks_like_injection
from ..ai.support import as_now, iso, parse_ts
from ..events import log as log_event
from . import constitution

log = logging.getLogger(__name__)

EDITS_KEEP = 10           # edit summaries kept per outreach row
SCAN_LIMIT = 300          # outreach rows looked at (newest first)
_PLAYBOOK_CHANNELS = {"write_email": ("email", "referral", "linkedin_manual"), "application_answers": ("application",)}


def with_original(checks: dict | None, *, subject: str | None, body: str | None) -> dict:
    """`checks` plus the AI's draft as `original` (what the owner saw first), unless one is already stored."""
    out = dict(checks or {})
    if not isinstance(out.get("original"), dict):
        out["original"] = {"subject": subject or "", "body": body or ""}
    return out


def _sentences(text: str) -> list[str]:
    return [" ".join(s.split()) for s in tu.sentences(text or "") if s.strip()]


def diff_summary(before: str, after: str) -> dict:
    """Numbers and short sentence lists describing one edit (no full bodies)."""
    b, a = _sentences(before), _sentences(after)
    wb, wa = tu.word_count(before), tu.word_count(after)
    # A sentence counts as removed (or added) only when its content words are gone, not when it was just shortened.
    removed = [s for s in b if s not in a and not any(tu.support_score(s, x) >= 0.5 for x in a)]
    added = [s for s in a if s not in b and not any(tu.support_score(s, x) >= 0.5 for x in b)]
    return {"words_before": wb, "words_after": wa,
            "change_pct": round(100.0 * (wa - wb) / wb, 1) if wb else None,
            "removed": [tu.short(s, 120) for s in removed[:5]], "added": [tu.short(s, 120) for s in added[:5]],
            "similarity": round(difflib.SequenceMatcher(None, before or "", after or "").ratio(), 3)}


def _edit_hash(before: str, after: str) -> str:
    return hashlib.sha256(f"{before}\x00{after}".encode("utf-8")).hexdigest()[:16]


def record_edit(store: Any, settings: Any, *, outreach_id: int, before: str, after: str, now: Any = None) -> None:
    """Remember an owner edit to a draft: the AI's original stays in checks["original"], a summary is appended to
    checks["edits"], and a `note {kind: owner_edit}` event with numbers only is logged. Idempotent per edit."""
    rows = store.select("outreach", {"id": int(outreach_id)}, limit=1)
    if not rows:
        raise ValueError(f"no outreach row with id {outreach_id}")
    if (before or "").strip() == (after or "").strip():
        return
    row = rows[0]
    checks = with_original(row.get("checks"), subject=row.get("subject"), body=before)
    edits = [e for e in (checks.get("edits") or []) if isinstance(e, dict)]
    digest = _edit_hash(before or "", after or "")
    if any(e.get("hash") == digest for e in edits):
        return
    summary = diff_summary(before or "", after or "")
    edits.append({**summary, "hash": digest, "at": iso(as_now(now)), "channel": row.get("channel"),
                  "kind": row.get("kind")})
    checks["edits"] = edits[-EDITS_KEEP:]
    store.update("outreach", {"id": int(outreach_id)}, {"checks": checks})
    forget(store)
    log_event(store, "note", company_id=row.get("company_id"), job_id=row.get("job_id"), kind="owner_edit",
              outreach_id=int(outreach_id), words_before=summary["words_before"],
              words_after=summary["words_after"], change_pct=summary["change_pct"])


def scan_edits(store: Any, settings: Any, *, since: Any = None, now: Any = None) -> int:
    """Find drafts whose body differs from the AI's original and record those edits; returns how many."""
    since_dt = parse_ts(since)
    found = 0
    for row in store.select("outreach", order="id", desc=True, limit=SCAN_LIMIT):
        if row.get("status") not in ("draft", "approved", "sent"):
            continue
        original = (row.get("checks") or {}).get("original")
        if not isinstance(original, dict):
            continue
        if since_dt is not None and (parse_ts(row.get("updated_at")) or since_dt) < since_dt:
            continue
        before, after = str(original.get("body") or ""), str(row.get("body") or "")
        if before.strip() == after.strip():
            continue
        digest = _edit_hash(before, after)
        if any(isinstance(e, dict) and e.get("hash") == digest for e in (row.get("checks") or {}).get("edits") or []):
            continue
        # Stamp the edit with the row's last update (when the owner edited it), not with the time of this scan.
        record_edit(store, settings, outreach_id=int(row["id"]), before=before, after=after,
                    now=row.get("updated_at") or now)
        found += 1
    return found


def _ranker_summary(settings: Any) -> dict:
    try:
        from ..learn import ranker
    except ImportError:      # learn/ is optional for the brain
        return {"trained": False}
    model = ranker.load(settings)
    if not model:
        return {"trained": False}
    pairs = sorted(zip(model.get("features") or [], model.get("weights") or []), key=lambda p: -abs(float(p[1])))
    return {"trained": True, "labels": model.get("labels"),
            "top_features": [{"feature": f, "weight": round(float(w), 3)} for f, w in pairs[:3]]}


def _playbook_prefs(rows: list[dict]) -> dict[str, dict[str, Any]]:
    """Per playbook: edit statistics, often-removed sentences, approvals and skips by template."""
    by_playbook: dict[str, dict[str, Any]] = {}
    for playbook, channels in _PLAYBOOK_CHANNELS.items():
        mine = [r for r in rows if r.get("channel") in channels]
        edits = [e for r in mine for e in ((r.get("checks") or {}).get("edits") or []) if isinstance(e, dict)]
        before = [int(e["words_before"]) for e in edits if isinstance(e.get("words_before"), int)]
        after = [int(e["words_after"]) for e in edits if isinstance(e.get("words_after"), int)]
        changes = [float(e["change_pct"]) for e in edits if isinstance(e.get("change_pct"), (int, float))]
        removed = Counter(s.lower() for e in edits for s in (e.get("removed") or []) if isinstance(s, str))
        shown: dict[str, str] = {}
        for e in edits:
            for s in e.get("removed") or []:
                if isinstance(s, str):
                    shown.setdefault(s.lower(), s)
        decided = [r for r in mine if r.get("status") in ("approved", "sent", "skipped")]
        templates: dict[str, dict[str, int]] = {}
        for r in decided:
            slot = templates.setdefault(str(r.get("template_id") or "none"), {"approved": 0, "skipped": 0})
            slot["approved" if r.get("status") in ("approved", "sent") else "skipped"] += 1
        approved = sum(1 for r in decided if r.get("status") in ("approved", "sent"))
        by_playbook[playbook] = {
            "edits": len(edits),
            "median_words_before": statistics.median(before) if before else None,
            "median_words_after": statistics.median(after) if after else None,
            "avg_change_pct": round(statistics.mean(changes), 1) if changes else None,
            "removed_often": [shown[s] for s, n in removed.most_common(5) if n >= 2],
            "approved": approved, "skipped": len(decided) - approved,
            "approval_rate": round(approved / len(decided), 3) if decided else None,
            "by_template": templates,
        }
    return by_playbook


def preferences(store: Any, settings: Any) -> dict:
    """What the owner's behaviour says so far: edits (length, removed phrases), approvals vs skips, match decisions,
    and the learned match ranker (`learn.ranker`) when it is trained."""
    rows = store.select("outreach", order="id", desc=True, limit=SCAN_LIMIT)
    pursued = store.count("matches", {"decided": "pursue"})
    skipped = store.count("matches", {"decided": "skip"})
    return {"playbooks": _playbook_prefs(rows), "matches": {"pursued": pursued, "skipped": skipped},
            "ranker": _ranker_summary(settings)}


# hints() runs on every write/critic LLM call: cache the outreach scan per store object for a short time.
_HINT_TTL = 120.0
_HINT_ROWS = 150
_hint_cache: "weakref.WeakKeyDictionary[Any, tuple[float, dict]]" = weakref.WeakKeyDictionary()


def _cached_playbook_prefs(store: Any) -> dict[str, dict[str, Any]]:
    now = time.monotonic()
    try:
        hit = _hint_cache.get(store)
    except TypeError:                      # store cannot be weakly referenced: no cache
        hit = None
    if hit is not None and now - hit[0] < _HINT_TTL:
        return hit[1]
    prefs = _playbook_prefs(store.select("outreach", order="id", desc=True, limit=_HINT_ROWS))
    try:
        _hint_cache[store] = (now, prefs)
    except TypeError:
        pass
    return prefs


def forget(store: Any) -> None:
    """Drop cached hints for a store (after an edit was recorded)."""
    try:
        _hint_cache.pop(store, None)
    except TypeError:
        pass


def hints(store: Any, settings: Any, playbook: str, *, prefs: dict | None = None, limit: int = 4) -> list[str]:
    """Short, playbook-specific lines from the owner's behaviour (empty until there is enough of it)."""
    if playbook not in _PLAYBOOK_CHANNELS:
        return []
    by_playbook = prefs["playbooks"] if prefs is not None else _cached_playbook_prefs(store)
    p = by_playbook.get(playbook) or {}
    out: list[str] = []
    change, after = p.get("avg_change_pct"), p.get("median_words_after")
    if p.get("edits", 0) >= 2 and isinstance(change, (int, float)) and change <= -10 and after:
        out.append(f"The owner shortens these drafts by about {abs(round(change))}%: aim for about "
                   f"{int(round(after / 10.0) * 10)} words.")
    elif p.get("edits", 0) >= 2 and isinstance(change, (int, float)) and change >= 15:
        out.append(f"The owner adds detail to these drafts (about +{round(change)}%): include one more concrete, "
                   "sourced specific.")
    best = [(tid, s) for tid, s in (p.get("by_template") or {}).items()
            if tid != "none" and s["approved"] + s["skipped"] >= 3]
    best.sort(key=lambda x: -(x[1]["approved"] / (x[1]["approved"] + x[1]["skipped"])))
    if best and best[0][1]["approved"] / (best[0][1]["approved"] + best[0][1]["skipped"]) >= 0.7:
        out.append(f"Drafts shaped as '{best[0][0]}' are usually approved by the owner.")
    quoted = 0
    for phrase in p.get("removed_often") or []:
        # Quoted draft text goes into a system prompt: never quote links, addresses or instruction-like text.
        if quoted >= 2 or tu.urls(phrase) or tu.emails(phrase) or looks_like_injection(phrase) \
                or constitution.violations(phrase):
            continue
        out.append(f"The owner removes sentences like \"{tu.short(phrase, 80)}\"; leave them out.")
        quoted += 1
    return out[:limit]


__all__ = ["EDITS_KEEP", "diff_summary", "forget", "hints", "preferences", "record_edit", "scan_edits",
           "with_original"]
