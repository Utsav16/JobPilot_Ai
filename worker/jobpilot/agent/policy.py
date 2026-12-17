"""What the agent may do right now (CONTRACTS §11, §13): kill switch, daily caps, quiet hours, the auto gate.

`allowed(store, settings, action)` -> (ok, reason) for an action (a task type). Checks, in order:
1. the kill switch (`live.agent_enabled`: DB settings.agent_enabled and no data/STOP);
2. the caps that apply to the action (effective values from `live.caps`), counted for *today* in
   `settings.timezone`: emails sent, applications submitted, verifications, people lookups, research briefs,
   drafts, search queries (`ai_runs` task 'search') and LLM cost (`ai_runs.cost_usd`);
3. quiet hours (settings row `quiet_hours`, default 21:00-08:00) for `send` and `apply`.
`check()` returns the same as a `Decision` with the time the action becomes possible again (the runner defers the
task until then).

`auto_approvable(store, settings, opportunity)` implements every gate of autonomy `auto` (§11). It returns
(True, the gates that passed) or (False, the gates that failed). Approval stays the owner's act in every other
case, and follow-ups and replies to people who answered always need the owner.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta, tzinfo
from typing import Any

from .. import live, recipients
from . import package as pkg
from .common import (EPOCH, UTC, as_now, first, get_row, iso, local_day_start, next_local_midnight, parse_ts,
                     settings_row, zone)

AUTONOMY_ORDER: dict[str, int] = {"approve_each": 0, "approve_package": 1, "auto": 2}
QUIET_ACTIONS: frozenset[str] = frozenset({"send", "apply"})

# Cap key (config `caps` / settings.caps) -> usage counter key.
CAP_USAGE: dict[str, str] = {
    "send_per_day": "emails_sent",
    "applications_per_day": "applications",
    "verifications_per_day": "verifications",
    "people_lookups_per_day": "people_lookups",
    "research_per_day": "research",
    "drafts_per_day": "drafts",
    "search_queries_per_day": "search_queries",
    "max_llm_cost_usd_per_day": "llm_cost_usd",
}
LLM = "max_llm_cost_usd_per_day"
SEARCH = "search_queries_per_day"

# Action (task type) -> caps that bound it.
LIMITS: dict[str, tuple[str, ...]] = {
    "collect": (), "screen": (), "qualify": (), "notify": (), "report": (),
    "verify": ("verifications_per_day", SEARCH, LLM),
    "research": ("research_per_day", SEARCH, LLM),
    "find_people": ("people_lookups_per_day", SEARCH, LLM),
    "prepare": ("drafts_per_day", LLM),
    "apply": ("applications_per_day",),
    "send": ("send_per_day",),
    "inbox": (LLM,),
    "followups": (LLM,),
    "reflect": (LLM,),
    "sprint": (LLM,),
}
STOPPED_REASON = "kill switch: the agent is stopped (dashboard, Telegram, `jobpilot agent stop` or data/STOP)"


@dataclass(frozen=True)
class Decision:
    """ok, why not, what kind of limit ('stopped' | 'cap' | 'quiet' | 'config'), and when to try again."""

    ok: bool
    reason: str = "ok"
    kind: str = "ok"
    retry_at: datetime | None = None


# --------------------------------------------------------------------------------------------- usage today
def _since(store: Any, table: str, column: str, start: datetime, where: dict | None = None) -> list[dict]:
    flt = dict(where or {})
    flt[column] = ("gte", iso(start))
    return [r for r in store.select(table, flt) if (parse_ts(r.get(column)) or EPOCH) >= start]


def usage(store: Any, settings: Any, *, now: datetime | str | None = None,
          keys: list[str] | tuple[str, ...] | None = None) -> dict[str, float]:
    """Today's counters (local day of `settings.timezone`); only `keys` (usage names) when given."""
    now = as_now(now)
    start = local_day_start(settings, now)
    want = set(keys) if keys is not None else set(CAP_USAGE.values())
    out: dict[str, float] = {}
    if "emails_sent" in want:
        sent = _since(store, "outreach", "sent_at", start, {"status": "sent", "channel": "email"})
        in_flight = store.count("outreach", {"status": "approved", "error": ("ilike", "sending:%")})
        out["emails_sent"] = len(sent) + in_flight
    if "applications" in want:
        done = _since(store, "applications", "submitted_at", start, {"status": "submitted"})
        out["applications"] = len(done) + store.count("applications", {"status": "submitting"})
    if "verifications" in want:
        out["verifications"] = len(_since(store, "verifications", "checked_at", start))
    if "people_lookups" in want:
        out["people_lookups"] = len(_since(store, "tasks", "locked_at", start,
                                           {"type": "find_people", "status": ("in", ["done", "failed"])}))
    if "research" in want:
        out["research"] = len(_since(store, "briefs", "created_at", start))
    if "drafts" in want:
        out["drafts"] = len(_since(store, "outreach", "created_at", start))
    if "search_queries" in want or "llm_cost_usd" in want:
        runs = _since(store, "ai_runs", "created_at", start)
        out["search_queries"] = sum(1 for r in runs if r.get("task") == "search")
        out["llm_cost_usd"] = round(sum(float(r.get("cost_usd") or 0) for r in runs), 6)
    return out


# --------------------------------------------------------------------------------------------- quiet hours
@dataclass(frozen=True)
class QuietHours:
    start: time
    end: time
    tz_name: str
    tz: tzinfo

    def active(self, now: datetime) -> bool:
        """True inside the window (it may wrap past midnight; start == end means never quiet)."""
        if self.start == self.end:
            return False
        local = now.astimezone(self.tz).time().replace(tzinfo=None)
        if self.start < self.end:
            return self.start <= local < self.end
        return local >= self.start or local < self.end

    def ends(self, now: datetime) -> datetime:
        """The next end of the window after `now` (UTC)."""
        local = now.astimezone(self.tz)
        end = local.replace(hour=self.end.hour, minute=self.end.minute, second=0, microsecond=0)
        if end <= local:
            end += timedelta(days=1)
        return end.astimezone(UTC)

    def describe(self) -> str:
        return f"{self.start:%H:%M}-{self.end:%H:%M} {self.tz_name}"


def _hhmm(value: Any, name: str) -> time:
    match = re.match(r"^(\d{1,2}):(\d{2})$", str(value).strip())
    if not match or int(match.group(1)) > 23 or int(match.group(2)) > 59:
        raise ValueError(f"settings.quiet_hours.{name} must be 'HH:MM' (24-hour), got {value!r}")
    return time(int(match.group(1)), int(match.group(2)))


def quiet_hours(store: Any, settings: Any) -> QuietHours:
    """The owner's quiet window from the settings row (default 21:00-08:00 in settings.timezone)."""
    raw = settings_row(store).get("quiet_hours") or {}
    if not isinstance(raw, dict):
        raise ValueError('settings.quiet_hours must be an object like {"start": "21:00", "end": "08:00"}')
    tz_name = str(raw.get("tz") or settings.timezone)
    return QuietHours(start=_hhmm(raw.get("start", "21:00"), "start"), end=_hhmm(raw.get("end", "08:00"), "end"),
                      tz_name=tz_name, tz=zone(tz_name))


# --------------------------------------------------------------------------------------------- decisions
def check(store: Any, settings: Any, action: str, *, now: datetime | str | None = None,
          kill_switch: bool = True) -> Decision:
    """The full decision for `action` (see module docstring). `kill_switch=False` is for the owner's own CLI."""
    if action not in LIMITS:
        raise ValueError(f"unknown action {action!r}; allowed: {', '.join(sorted(LIMITS))}")
    now = as_now(now)
    if kill_switch and not live.agent_enabled(store, settings):
        return Decision(False, STOPPED_REASON, "stopped")
    limits = LIMITS[action]
    if limits:
        caps = live.caps(store, settings)
        used = usage(store, settings, now=now, keys=[CAP_USAGE[k] for k in limits])
        for key in limits:
            cap = caps.get(key)
            if cap is None:
                continue
            value = used[CAP_USAGE[key]]
            if value >= float(cap):
                shown = f"${value:.4f} of ${float(cap):.2f}" if key == LLM else f"{value:g}/{cap:g}"
                return Decision(False, f"cap reached: {shown} today ({key})", "cap",
                                next_local_midnight(settings, now))
    if action in QUIET_ACTIONS:
        try:
            window = quiet_hours(store, settings)
        except ValueError as exc:
            return Decision(False, f"quiet hours are misconfigured: {exc}", "config", now + timedelta(hours=1))
        if window.active(now):
            return Decision(False, f"quiet hours ({window.describe()})", "quiet", window.ends(now))
    return Decision(True)


def allowed(store: Any, settings: Any, action: str, *, now: datetime | str | None = None) -> tuple[bool, str]:
    """(ok, reason) for `action` now: kill switch, caps, quiet hours (CONTRACTS §13)."""
    d = check(store, settings, action, now=now)
    return d.ok, d.reason


# --------------------------------------------------------------------------------------------- autonomy
def stricter(a: str | None, b: str | None) -> str:
    """The stricter of two autonomy levels (unknown values count as approve_each)."""
    ra = AUTONOMY_ORDER.get(a or "", 0)
    rb = AUTONOMY_ORDER.get(b or "", 0)
    level = min(ra, rb)
    return next(k for k, v in AUTONOMY_ORDER.items() if v == level)


def effective_autonomy(store: Any, settings: Any, opportunity: dict[str, Any] | None = None) -> str:
    """The owner's setting (DB row wins over config), never looser than the opportunity's own snapshot."""
    level = live.autonomy(store, settings)
    if opportunity is not None and opportunity.get("autonomy"):
        level = stricter(level, opportunity.get("autonomy"))
    return level


def _checks_ok(checks: Any) -> tuple[bool, str]:
    """Outreach checks (CONTRACTS §6): facts ok, them ok, rubric >= 4, overall ok."""
    c = checks if isinstance(checks, dict) else {}
    facts = (c.get("facts") or {}).get("ok") is True
    them = (c.get("them") or {}).get("ok") is True
    try:
        rubric = float((c.get("rubric") or {}).get("score"))
    except (TypeError, ValueError):
        rubric = -1.0
    problems = [name for name, ok in (("facts", facts), ("them", them), ("rubric >= 4", rubric >= 4),
                                      ("overall", c.get("ok") is True)) if not ok]
    return (not problems), ", ".join(problems)


def auto_approvable(store: Any, settings: Any, opportunity: dict[str, Any], *,
                    now: datetime | str | None = None) -> tuple[bool, list[str]]:
    """Every gate of autonomy `auto` (CONTRACTS §11). (True, gates passed) or (False, gates failed).

    `now` (default: the current time) is when caps and quiet hours are checked."""
    now = as_now(now)
    passed: list[str] = []
    failed: list[str] = []

    def gate(ok: bool, text: str) -> None:
        (passed if ok else failed).append(text)

    opp = get_row(store, "opportunities", opportunity.get("id")) or opportunity
    level = effective_autonomy(store, settings, opp)
    gate(level == "auto", f"autonomy is {level}")
    gate(live.agent_enabled(store, settings), "agent enabled")
    gate(opp.get("stage") == "awaiting_approval" and not opp.get("approved_at"),
         f"stage {opp.get('stage')}{' (already approved)' if opp.get('approved_at') else ''}")

    min_trust = float(settings.agent.auto_mode_min_trust)
    v = first(store.select("verifications", {"job_id": int(opp["job_id"])}, limit=1)) if opp.get("job_id") else None
    verdict = (v or {}).get("verdict") or "none"
    trust = float((v or {}).get("score") or 0.0)
    gate(verdict == "verified" and trust >= min_trust,
         f"verification {verdict} with trust {trust:.2f} (needs verified >= {min_trust:.2f})")

    items = pkg.load(store, opp.get("package"))
    gate(not items.is_empty and not items.missing,
         "package complete" if not items.is_empty and not items.missing else
         f"package {'empty' if items.is_empty else 'missing ' + ', '.join(items.missing)}")
    if items.resume is not None:
        rc = items.resume.get("checks") or {}
        gate(items.resume.get("status") == "draft" and rc.get("ok") is True,
             f"resume {items.resume.get('version') or items.resume['id']}: status {items.resume.get('status')}, "
             f"checks {'ok' if rc.get('ok') is True else 'not ok'}")
    if items.application is not None:
        ac = items.application.get("checks") or {}
        gate(items.application.get("status") == "prepared" and ac.get("ok") is True,
             f"application {items.application['id']}: status {items.application.get('status')}, "
             f"checks {'ok' if ac.get('ok') is True else 'not ok'}")
    inbound = recipients.inbound_addresses(store)
    for row in items.messages:
        label = f"outreach {row['id']} ({row.get('channel')})"
        gate(row.get("kind") == "initial", f"{label}: kind {row.get('kind')} (follow-ups and replies need the owner)")
        gate(row.get("status") == "draft", f"{label}: status {row.get('status')}")
        ok, problems = _checks_ok(row.get("checks"))
        gate(ok, f"{label}: checks {'ok' if ok else 'failed: ' + problems}")
    for row in items.emails:
        label = f"outreach {row['id']}"
        contact = get_row(store, "contacts", row.get("contact_id"))
        ok, why = recipients.email_ok(contact, to_email=row.get("to_email"))
        status = (contact or {}).get("email_status") or "unknown"
        gate(ok and status == "verified", f"{label}: recipient {why}; email_status {status}")
        answered = recipients.normalize(row.get("to_email")) in inbound
        gate(not answered, f"{label}: " + ("the recipient wrote to the owner (replies need the owner)" if answered
                                           else "first contact"))
    gate(len(items.emails) <= 2, f"{len(items.emails)} email recipient(s) (at most 2 per company)")
    for action, needed in (("apply", items.application is not None), ("send", bool(items.emails))):
        if needed:
            d = check(store, settings, action, now=now)
            gate(d.ok, f"{action}: {'caps and quiet hours allow it' if d.ok else d.reason}")
    return (True, passed) if not failed else (False, failed)


__all__ = ["AUTONOMY_ORDER", "CAP_USAGE", "Decision", "LIMITS", "QuietHours", "STOPPED_REASON", "allowed",
           "auto_approvable", "check", "effective_autonomy", "quiet_hours", "stricter", "usage"]
