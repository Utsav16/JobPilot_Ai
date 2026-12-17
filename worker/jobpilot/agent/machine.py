"""The opportunity state machine (CONTRACTS §11). Runtime owns the transitions; other modules call `set_stage`.

    discovered → verified → qualified → researched → people_found → prepared → awaiting_approval
       → applied | outreach_sent → following_up → interviewing → offer
    terminal: rejected, closed          side state: blocked (needs the owner; blocked_reason says why)

- `discover` turns shortlisted matches (score ≥ preferences.min_score, eligible, not skipped; the owner's pursue
  adds +10 priority and counts even below the score bar) into opportunities, at most
  `agent.max_active_opportunities` being worked at once.
- `set_stage` validates the transition, sets `stage_updated_at`, `next_action`, `blocked_reason`/`closed_reason`
  and logs `stage_changed`. Outcomes (interviewing, offer, rejected, closed) and `blocked` are reachable from every
  open stage, because inbox classification and the owner can decide at any time; `blocked` can go anywhere (the
  owner decided).
- `advance` queues the next task for the stage. At `awaiting_approval` it notices the owner's approval
  (`approved_at`, or every item decided one by one in approve_each), asks the `auto` policy when autonomy is
  `auto`, and then queues `apply` for an approved application and `send` for approved emails.

priority = 0.6 × match score + 40 × verification trust (+10 when the owner pursued the job), clamped to 0–100.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from .. import live
from ..schema import ENUMS
from . import package as pkg
from . import policy, queue
from .common import as_now, first, get_row, iso, log_event, parse_ts, short

STAGES: tuple[str, ...] = ENUMS[("opportunities", "stage")]
PIPELINE: tuple[str, ...] = ("discovered", "verified", "qualified", "researched", "people_found", "prepared",
                             "awaiting_approval")
WORKING: tuple[str, ...] = PIPELINE + ("blocked",)        # count toward agent.max_active_opportunities
EXECUTED: tuple[str, ...] = ("applied", "outreach_sent", "following_up")
TERMINAL: tuple[str, ...] = ("rejected", "closed")
OUTCOMES: frozenset[str] = frozenset({"interviewing", "offer", "rejected", "closed", "blocked"})

_FORWARD: dict[str, set[str]] = {
    "discovered": {"verified"},
    "verified": {"qualified"},
    "qualified": {"researched"},
    "researched": {"people_found"},
    "people_found": {"prepared"},
    "prepared": {"awaiting_approval"},
    "awaiting_approval": {"prepared", "applied", "outreach_sent"},
    "applied": {"following_up"},
    "outreach_sent": {"applied", "following_up"},
    "following_up": {"applied"},
    "interviewing": {"offer", "rejected", "closed", "blocked"},
    "offer": {"closed", "rejected"},
    "rejected": {"closed"},
    "closed": set(),
}
TRANSITIONS: dict[str, frozenset[str]] = {
    stage: frozenset((nxt | (OUTCOMES if stage in PIPELINE + EXECUTED else set())) - {stage})
    for stage, nxt in _FORWARD.items()
}
TRANSITIONS["blocked"] = frozenset(s for s in STAGES if s != "blocked")

NEXT_TASK: dict[str, str] = {"discovered": "verify", "verified": "qualify", "qualified": "research",
                             "researched": "find_people", "people_found": "prepare"}
NEXT_ACTION: dict[str, str | None] = {
    "discovered": "verify", "verified": "qualify", "qualified": "research", "researched": "find people",
    "people_found": "prepare the package", "prepared": "request approval",
    "awaiting_approval": "owner approves the package", "applied": "follow up", "outreach_sent": "follow up",
    "following_up": "wait for a reply", "interviewing": "interview", "offer": "decide on the offer",
    "blocked": "owner decides", "rejected": None, "closed": None,
}
EXECUTE_PRIORITY = 95
MAX_EXECUTIONS = 3            # apply/send tasks per approved package before the owner is asked


class InvalidTransition(ValueError):
    """The requested stage change is not allowed from the current stage."""


class ConcurrentChange(RuntimeError):
    """Another writer changed the opportunity's stage at the same time."""


def get(store: Any, opportunity_id: int) -> dict[str, Any]:
    """The opportunity row (LookupError if it does not exist)."""
    row = get_row(store, "opportunities", opportunity_id)
    if row is None:
        raise LookupError(f"opportunity {opportunity_id} not found")
    return row


# --------------------------------------------------------------------------------------------- priority
def compute_priority(match_score: float | None, trust: float | None, *, pursued: bool = False) -> float:
    """0.6 × match score + 40 × trust (+10 when pursued by the owner), clamped to 0–100."""
    value = 0.6 * float(match_score or 0.0) + 40.0 * float(trust or 0.0) + (10.0 if pursued else 0.0)
    return round(min(max(value, 0.0), 100.0), 1)


def job_signals(store: Any, job_id: int) -> tuple[float, float | None, bool]:
    """(match score, verification trust or None, pursued by the owner) for a job."""
    match = first(store.select("matches", {"job_id": int(job_id)}, limit=1)) or {}
    v = first(store.select("verifications", {"job_id": int(job_id)}, limit=1))
    trust = float(v["score"]) if v and v.get("score") is not None else None
    return float(match.get("score") or 0.0), trust, match.get("decided") == "pursue"


def refresh_priority(store: Any, opportunity: dict[str, Any]) -> float:
    """Recompute and store the opportunity's priority from its match and verification."""
    score, trust, pursued = job_signals(store, opportunity["job_id"])
    value = compute_priority(score, trust, pursued=pursued)
    if float(opportunity.get("priority") or 0) != value:
        store.update("opportunities", {"id": opportunity["id"]}, {"priority": value})
    return value


# --------------------------------------------------------------------------------------------- discover
def _chunks(ids: list[int], n: int = 100) -> list[list[int]]:
    return [ids[i:i + n] for i in range(0, len(ids), n)]


def discover(store: Any, settings: Any, *, now: datetime | str | None = None) -> list[int]:
    """Open opportunities for the best new matches (see module docstring); returns the new opportunity ids."""
    from ..screen import effective_config          # core; imported here to keep this module light

    now = as_now(now)
    prefs, _ = effective_config(store, settings)
    existing = store.select("opportunities")
    have = {o["job_id"] for o in existing}
    room = int(settings.agent.max_active_opportunities) - sum(1 for o in existing if o.get("stage") in WORKING)
    if room <= 0:
        return []
    candidates = store.select("matches", {"decided": ("is", None), "score": ("gte", float(prefs.min_score))})
    candidates += store.select("matches", {"decided": "pursue"})
    by_job = {m["job_id"]: m for m in candidates if m["job_id"] not in have}
    if not by_job:
        return []
    jobs: dict[int, dict] = {}
    for chunk in _chunks(sorted(by_job)):
        jobs.update({j["id"]: j for j in store.select("jobs", {"id": ("in", chunk),
                                                               "status": ("in", ["shortlisted", "pursuing"])})})
    trust: dict[int, float] = {}
    for chunk in _chunks(sorted(jobs)):
        trust.update({v["job_id"]: float(v.get("score") or 0) for v in
                      store.select("verifications", {"job_id": ("in", chunk)})})
    eligible = set(prefs.eligible)
    picks: list[tuple[bool, float, int]] = []
    for job_id, job in jobs.items():
        match = by_job[job_id]
        pursued = match.get("decided") == "pursue"
        if not pursued and job.get("eligibility") not in eligible:
            continue
        picks.append((pursued, compute_priority(match.get("score"), trust.get(job_id), pursued=pursued), job_id))
    picks.sort(key=lambda p: (not p[0], -p[1], p[2]))
    autonomy = live.autonomy(store, settings)
    rows = []
    for pursued, priority, job_id in picks[:room]:
        rows.append({"job_id": job_id, "company_id": jobs[job_id].get("company_id"), "stage": "discovered",
                     "stage_updated_at": iso(now), "priority": priority, "autonomy": autonomy, "package": pkg.empty(),
                     "next_action": NEXT_ACTION["discovered"], "next_action_at": iso(now)})
    if not rows:
        return []
    created = store.upsert("opportunities", rows)
    for row, (pursued, priority, job_id) in zip(created, picks[:room]):
        score = float(by_job[job_id].get("score") or 0)
        reason = "the owner pursued this job" if pursued else f"match score {score:.0f} ≥ {float(prefs.min_score):.0f}"
        log_event(store, "stage_changed", company_id=row.get("company_id"), job_id=job_id,
                  opportunity_id=row["id"], **{"from": None, "to": "discovered"}, reason=reason, priority=priority)
    return [int(r["id"]) for r in created]


# --------------------------------------------------------------------------------------------- stages
def set_stage(store: Any, opportunity_id: int, stage: str, *, reason: str | None = None,
              now: datetime | str | None = None) -> dict[str, Any]:
    """Move an opportunity to `stage` (validated); logs `stage_changed`. Same stage = no change (a blocked
    opportunity gets the new reason)."""
    if stage not in STAGES:
        raise ValueError(f"unknown stage {stage!r}; allowed: {', '.join(STAGES)}")
    now = as_now(now)
    opp = get(store, opportunity_id)
    current = opp.get("stage")
    if current == stage:
        if stage == "blocked" and reason and short(reason, 300) != opp.get("blocked_reason"):
            return store.update("opportunities", {"id": opp["id"]}, {"blocked_reason": short(reason, 300)})[0]
        return opp
    if stage not in TRANSITIONS.get(current, frozenset()):
        allowed = ", ".join(sorted(TRANSITIONS.get(current, frozenset()))) or "none (terminal)"
        raise InvalidTransition(f"opportunity {opp['id']}: {current} → {stage} is not allowed (allowed: {allowed})")
    values: dict[str, Any] = {"stage": stage, "stage_updated_at": iso(now), "next_action": NEXT_ACTION.get(stage),
                              "next_action_at": iso(now)}
    if stage == "blocked":
        values["blocked_reason"] = short(reason or "needs the owner", 300)
    elif current == "blocked":
        values["blocked_reason"] = None
    if stage in TERMINAL:
        values["closed_reason"] = short(reason or stage, 300)
    rows = store.update("opportunities", {"id": opp["id"], "stage": current}, values)
    if not rows:
        fresh = get(store, opp["id"])
        if fresh.get("stage") == stage:
            return fresh
        raise ConcurrentChange(f"opportunity {opp['id']} moved to {fresh.get('stage')} while setting {stage}")
    log_event(store, "stage_changed", company_id=opp.get("company_id"), job_id=opp.get("job_id"),
              opportunity_id=opp["id"], **{"from": current, "to": stage}, reason=short(reason, 300) if reason else None)
    return rows[0]


# --------------------------------------------------------------------------------------------- advance
def _stuck(store: Any, opp: dict[str, Any], task_type: str) -> bool:
    """A task of this type already finished during the current stage but the stage did not move."""
    since = parse_ts(opp.get("stage_updated_at"))
    for t in store.select("tasks", {"type": task_type, "opportunity_id": opp["id"], "status": "done"}):
        ran = parse_ts(t.get("run_after"))
        if since is None or (ran is not None and ran >= since):
            return True
    return False


def task_priority(opp: dict[str, Any]) -> int:
    """Per-opportunity tasks run in opportunity priority order (1–100)."""
    return int(min(max(round(float(opp.get("priority") or 50)), 1), 100))


def _has_task(store: Any, opp_id: int, task_type: str) -> bool:
    return queue.open_task(store, task_type, opportunity_id=opp_id,
                           statuses=("queued", "running", "blocked")) is not None


def _expire_requests(store: Any, opp_id: int, *, keep: int | None = None) -> None:
    for n in store.select("notifications", {"opportunity_id": opp_id, "type": "approval_request",
                                            "status": ("in", ["pending", "sent"])}):
        if n["id"] != keep:
            store.update("notifications", {"id": n["id"]}, {"status": "expired"})


def _request_approval(store: Any, settings: Any, opp: dict[str, Any], now: datetime) -> None:
    """Stage `prepared` (a package exists): ask the owner, then wait at awaiting_approval."""
    from .. import notify

    items = pkg.load(store, opp.get("package"))
    if items.is_empty:
        set_stage(store, opp["id"], "blocked", now=now,
                  reason="nothing to approve: the package is empty (no supported application form and no message)")
        return
    notify.request_approval(store, settings, opp["id"], now=now)
    set_stage(store, opp["id"], "awaiting_approval", reason="approval requested", now=now)


def _settle(store: Any, opp: dict[str, Any], items: pkg.Items, now: datetime) -> None:
    """Nothing left to execute for an approved package: move to the stage that says what happened."""
    app = items.application
    sent = [o for o in items.emails if o.get("status") == "sent"]
    failed = [o for o in items.emails if o.get("status") == "failed"]
    by_hand = [o for o in items.messages if o.get("status") == "approved" and o.get("channel") != "email"]
    if app is not None and app.get("status") == "submitted":
        set_stage(store, opp["id"], "applied", reason="application submitted", now=now)
    elif sent:
        set_stage(store, opp["id"], "outreach_sent", reason=f"{len(sent)} email(s) sent", now=now)
    elif app is not None and app.get("status") in ("needs_human", "failed"):
        set_stage(store, opp["id"], "blocked", now=now,
                  reason=f"application {app['status']}: {short(app.get('error') or 'see the application', 200)}")
    elif failed:
        set_stage(store, opp["id"], "blocked", now=now,
                  reason=f"{len(failed)} email(s) failed: {short(failed[0].get('error') or 'see the outreach', 200)}")
    elif by_hand:
        set_stage(store, opp["id"], "outreach_sent", now=now,
                  reason=f"{len(by_hand)} approved message(s) for the owner to send by hand")
    else:
        set_stage(store, opp["id"], "closed", reason="nothing was approved to send or submit", now=now)


def _advance_approval(store: Any, settings: Any, opp: dict[str, Any], now: datetime) -> str | None:
    from . import approvals

    items = pkg.load(store, opp.get("package"))
    if not opp.get("approved_at"):
        decided = pkg.decision(items)
        if decided == "skipped":
            set_stage(store, opp["id"], "closed", reason="skipped by owner", now=now)
            log_event(store, "package_skipped", company_id=opp.get("company_id"), job_id=opp.get("job_id"),
                      opportunity_id=opp["id"], by="owner:dashboard", via="every item skipped")
            _expire_requests(store, opp["id"])
            return None
        if decided == "approved":
            rows = store.update("opportunities", {"id": opp["id"], "approved_at": ("is", None)},
                                {"approved_at": iso(now), "next_action": "execute the approved package"})
            if rows:
                log_event(store, "package_approved", company_id=opp.get("company_id"), job_id=opp.get("job_id"),
                          opportunity_id=opp["id"], by="owner:dashboard", via="every item decided")
        elif policy.effective_autonomy(store, settings, opp) == "auto":
            ok, _gates = policy.auto_approvable(store, settings, opp, now=now)
            if not ok:
                return None
            approvals.approve_package(store, settings, opp["id"], by="policy:auto", now=now)
        else:
            return None
        opp = get(store, opp["id"])
        items = pkg.load(store, opp.get("package"))
    _expire_requests(store, opp["id"])
    queued: list[str] = []
    app = items.application
    need_apply = app is not None and app.get("status") == "approved"
    emails = [o["id"] for o in items.emails if o.get("status") == "approved"]
    for task_type, needed, payload in (("apply", need_apply, {"application_id": (app or {}).get("id")}),
                                        ("send", bool(emails), {"outreach_ids": emails})):
        if not needed or _has_task(store, opp["id"], task_type):
            continue
        if _done_since_approval(store, opp, task_type) >= MAX_EXECUTIONS:
            set_stage(store, opp["id"], "blocked", now=now,
                      reason=f"the approved package was not executed after {MAX_EXECUTIONS} {task_type} tasks; "
                             "check `jobpilot tasks`")
            return None
        if queue.enqueue(store, task_type, opportunity_id=opp["id"], payload=payload, priority=EXECUTE_PRIORITY,
                         run_after=now):
            queued.append(task_type)
    if queued:
        return ",".join(queued)
    if need_apply or emails or _has_task(store, opp["id"], "apply") or _has_task(store, opp["id"], "send"):
        return None                                   # waiting for a queued, deferred or blocked task
    _settle(store, opp, items, now)
    return None


def _done_since_approval(store: Any, opp: dict[str, Any], task_type: str) -> int:
    """How many `task_type` tasks finished since the package was approved (a loop guard)."""
    since = parse_ts(opp.get("approved_at"))
    rows = store.select("tasks", {"type": task_type, "opportunity_id": opp["id"], "status": "done"})
    return sum(1 for t in rows if since is None or (parse_ts(t.get("run_after")) or since) >= since)


def advance(store: Any, settings: Any, opportunity_id: int, *, now: datetime | str | None = None) -> str | None:
    """Queue the next task for the opportunity's stage; returns the task type queued ("apply,send" when both),
    or None (waiting for a task, for the owner, or nothing to do at this stage)."""
    now = as_now(now)
    opp = get(store, opportunity_id)
    stage = opp.get("stage")
    if stage not in PIPELINE:
        return None
    job = get_row(store, "jobs", opp.get("job_id"))
    match = first(store.select("matches", {"job_id": int(opp["job_id"])}, limit=1)) if opp.get("job_id") else None
    if job is None or job.get("status") == "closed":
        set_stage(store, opp["id"], "closed", reason="posting gone", now=now)
        return None
    if (job.get("status") == "skipped" or (match or {}).get("decided") == "skip") and not opp.get("approved_at"):
        set_stage(store, opp["id"], "closed", reason="skipped by owner", now=now)
        return None
    if stage == "prepared":
        _request_approval(store, settings, opp, now)
        return None
    if stage == "awaiting_approval":
        return _advance_approval(store, settings, opp, now)
    task_type = NEXT_TASK[stage]
    if _has_task(store, opp["id"], task_type):
        return None
    if _stuck(store, opp, task_type):
        set_stage(store, opp["id"], "blocked", now=now,
                  reason=f"{task_type} finished but the opportunity stayed {stage}; check the task result")
        return None
    row = queue.enqueue(store, task_type, opportunity_id=opp["id"], priority=task_priority(opp), run_after=now)
    return task_type if row else None


def active(store: Any) -> list[dict[str, Any]]:
    """Opportunities in the pipeline stages (the ones `advance` works on), highest priority first."""
    rows = store.select("opportunities", {"stage": ("in", list(PIPELINE))})
    return sorted(rows, key=lambda o: (-float(o.get("priority") or 0), int(o["id"])))


__all__ = ["ConcurrentChange", "EXECUTED", "InvalidTransition", "NEXT_ACTION", "NEXT_TASK", "PIPELINE", "STAGES",
           "TERMINAL", "TRANSITIONS", "WORKING", "active", "advance", "compute_priority", "discover", "get",
           "job_signals", "refresh_priority", "set_stage", "task_priority"]
