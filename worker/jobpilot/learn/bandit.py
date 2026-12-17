"""Thompson-sampling bandit over outreach templates and hooks (`bandit_arms`: arm, alpha, beta).

Arms are named "template:<id>" and "hook:<id>". Each sent initial outreach is one trial for its template arm and
its hook arm:
- success: a real reply (not an auto-reply) within 14 days of `sent_at`;
- failure: 14 days passed without one (a later reply still counts as a failure for that message);
- pending: younger than 14 days without a reply (not counted yet).
alpha = 1 + successes, beta = 1 + failures (uniform Beta(1, 1) prior, as in the SQL defaults).

`recompute()` rebuilds every arm from the outreach/messages history instead of incrementing, so running it twice,
or after a crash, can never double count. Sampling uses a seeded numpy Generator so drafts are reproducible.
"""
from __future__ import annotations

import hashlib
from collections import defaultdict
from datetime import timedelta
from typing import Any

import numpy as np

from ..ai.support import as_now, iso, parse_ts

PRIOR = (1.0, 1.0)
WINDOW = timedelta(days=14)


def arms_of(outreach: dict) -> list[str]:
    """Bandit arms a sent outreach row is a trial for."""
    arms = []
    if outreach.get("template_id"):
        arms.append(f"template:{outreach['template_id']}")
    if outreach.get("hook"):
        arms.append(f"hook:{outreach['hook']}")
    return arms


def _reply_times(store: Any, outreach: list[dict]) -> dict[int, list]:
    """outreach id -> received times of real (non auto-reply) inbound messages in its thread."""
    by_thread = {o["gmail_thread_id"]: o["id"] for o in outreach if o.get("gmail_thread_id")}
    ids = {o["id"] for o in outreach}
    out: dict[int, list] = defaultdict(list)
    for m in store.select("messages", {"direction": "in"}):
        if m.get("classification") == "auto_reply":
            continue
        oid = m.get("outreach_id")
        if oid not in ids:                      # linked to a follow-up (or not linked): use the thread
            oid = by_thread.get(m.get("gmail_thread_id"))
        when = parse_ts(m.get("received_at")) or parse_ts(m.get("created_at"))
        if oid is not None and when is not None:
            out[oid].append(when)
    return out


def outcome(outreach: dict, replies: list, now: Any) -> bool | None:
    """True = success, False = failure, None = still pending (see module docstring)."""
    sent = parse_ts(outreach.get("sent_at"))
    if sent is None:
        return None
    if any(r >= sent - timedelta(minutes=5) and r - sent <= WINDOW for r in replies):
        return True
    if as_now(now) - sent >= WINDOW:
        return False
    return None


def trials(store: Any, now: Any = None) -> list[tuple[dict, bool | None]]:
    """(sent initial outreach, outcome) pairs."""
    sent = store.select("outreach", {"kind": "initial", "status": "sent"})
    replies = _reply_times(store, sent)
    return [(o, outcome(o, replies.get(o["id"], []), now)) for o in sent]


def recompute(store: Any, settings: Any = None, now: Any = None) -> dict[str, tuple[float, float]]:
    """Rebuild all arms from history and upsert them; returns {arm: (alpha, beta)}."""
    counts: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for o, result in trials(store, now):
        for arm in arms_of(o):
            counts[arm]           # register the arm even while pending
            if result is True:
                counts[arm][0] += 1
            elif result is False:
                counts[arm][1] += 1
    for row in store.select("bandit_arms"):
        counts[row["arm"]]
    stamp = iso(as_now(now))
    arms = {arm: (PRIOR[0] + s, PRIOR[1] + f) for arm, (s, f) in counts.items()}
    if arms:
        store.upsert("bandit_arms", [{"arm": a, "alpha": ab[0], "beta": ab[1], "updated_at": stamp}
                                     for a, ab in sorted(arms.items())])
    return arms


def posteriors(store: Any) -> dict[str, tuple[float, float]]:
    """Current {arm: (alpha, beta)} from the table."""
    return {r["arm"]: (float(r.get("alpha") or PRIOR[0]), float(r.get("beta") or PRIOR[1]))
            for r in store.select("bandit_arms")}


def posterior_mean(alpha: float, beta: float) -> float:
    return alpha / (alpha + beta)


def rng_for(settings: Any, *parts: Any) -> np.random.Generator:
    """Deterministic generator from the owner id plus context (e.g. company id and day)."""
    key = "|".join([str(getattr(settings, "owner_id", "") or "")] + [str(p) for p in parts])
    return np.random.default_rng(int(hashlib.sha256(key.encode("utf-8")).hexdigest()[:16], 16))


def thompson(candidates: list[str], arms: dict[str, tuple[float, float]], rng: np.random.Generator) -> str:
    """Sample Beta(alpha, beta) for each candidate arm and return the best (ties -> first candidate)."""
    if not candidates:
        raise ValueError("thompson() needs at least one candidate arm")
    best, best_draw = candidates[0], -1.0
    for arm in candidates:
        a, b = arms.get(arm, PRIOR)
        draw = float(rng.beta(a, b))
        if draw > best_draw:
            best, best_draw = arm, draw
    return best


def choose(store: Any, candidates: list[str], rng: np.random.Generator) -> str:
    """Thompson choice among candidate arms using the stored posteriors."""
    return thompson(candidates, posteriors(store), rng)
