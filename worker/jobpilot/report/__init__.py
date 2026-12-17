"""Weekly report (CONTRACTS §4): `weekly(store, settings, *, now=None) -> str` (markdown).

Sections: funnel (last 7 days and all time), the agent funnel (v2: opportunities by stage, applications, replies by
kind, interviews), reply rate with a Wilson 95% interval (overall, per template, per hook;
only messages whose 14-day window has closed or that got a reply count, so recent sends do not drag the rate down),
LLM cost per day from `ai_runs`, pending actions for the owner, and skill gaps (skills that pursued job descriptions
ask for but no fact shows).
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from datetime import timedelta
from typing import Any

from ..ai.support import as_now, local_tz, parse_ts, select_since
from ..ai.textutil import find_skills, has_skill, short
from ..learn import bandit
from ..rag.profile import load_profile

Z95 = 1.959963984540054


def wilson(k: int, n: int, z: float = Z95) -> tuple[float, float]:
    """Wilson score interval for k successes out of n (0..1); (0, 1) when n == 0."""
    if n <= 0:
        return (0.0, 1.0)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def _pct(x: float) -> str:
    return f"{100 * x:.0f}%"


def _table(header: list[str], rows: list[list[Any]]) -> list[str]:
    out = ["| " + " | ".join(header) + " |", "|" + "|".join("---" for _ in header) + "|"]
    out += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return out


def _in_window(rows: list[dict], col: str, start: Any, end: Any) -> int:
    n = 0
    for r in rows:
        ts = parse_ts(r.get(col))
        if ts is not None and start <= ts <= end:
            n += 1
    return n


def _funnel(store: Any, start: Any, end: Any) -> list[str]:
    jobs = store.select("jobs")
    shortlisted = [j for j in jobs if j.get("status") not in ("new", "filtered_out")]
    pursued = store.select("matches", {"decided": "pursue"})
    briefs = store.select("briefs")
    artifacts = store.select("artifacts")
    initial = store.select("outreach", {"kind": "initial"})
    sent = [o for o in store.select("outreach", {"status": "sent"}) if o.get("sent_at")]
    replies = [m for m in store.select("messages", {"direction": "in"}) if m.get("classification") != "auto_reply"]
    events = store.select("events", {"type": ("in", ["approved", "interview", "offer"])})
    by_type: dict[str, list[dict]] = defaultdict(list)
    for e in events:
        by_type[e["type"]].append(e)
    approved_all = store.count("outreach", {"status": ("in", ["approved", "sent"])})
    rows = [
        ["Jobs found", _in_window(jobs, "first_seen_at", start, end), len(jobs)],
        ["Shortlisted", _in_window(shortlisted, "first_seen_at", start, end), len(shortlisted)],
        ["Pursued", _in_window(pursued, "decided_at", start, end), len(pursued)],
        ["Companies researched", _in_window(briefs, "created_at", start, end), len({b["company_id"] for b in briefs})],
        ["Artifact ideas", _in_window(artifacts, "created_at", start, end), len(artifacts)],
        ["First drafts", _in_window(initial, "created_at", start, end), len(initial)],
        ["Approved", _in_window(by_type["approved"], "created_at", start, end), max(approved_all, len(by_type["approved"]))],
        ["Sent", _in_window(sent, "sent_at", start, end), len(sent)],
        ["Replies (not auto)", _in_window(replies, "received_at", start, end), len(replies)],
        ["Interviews", _in_window(by_type["interview"], "created_at", start, end), len(by_type["interview"])],
        ["Offers", _in_window(by_type["offer"], "created_at", start, end), len(by_type["offer"])],
    ]
    return ["## Funnel", ""] + _table(["Stage", "Last 7 days", "All time"], rows)


STAGE_LABELS: dict[str, str] = {
    "discovered": "Discovered", "verified": "Verified", "qualified": "Qualified", "researched": "Researched",
    "people_found": "People found", "prepared": "Package prepared", "awaiting_approval": "Waiting for your approval",
    "applied": "Applied", "outreach_sent": "Outreach sent", "following_up": "Following up",
    "interviewing": "Interviewing", "offer": "Offer", "rejected": "Rejected", "closed": "Closed",
    "blocked": "Needs you (blocked)",
}
REPLY_CLASSES: tuple[tuple[str, str], ...] = (
    ("interested", "interested"), ("interview_invite", "interview invites"), ("assessment", "assessments"),
    ("scheduling", "scheduling"), ("referral", "referrals"), ("recruiter", "recruiters"), ("not_now", "not now"),
    ("rejection", "rejections"), ("offer", "offers"),
)


def _agent_funnel(store: Any, start: Any, end: Any) -> list[str]:
    """v2: opportunities by stage, applications, classified replies, interviews and offers."""
    lines = ["## Agent funnel", ""]
    opps = store.select("opportunities")
    if not opps:
        lines.append("The agent has not opened any opportunities yet.")
        return lines
    now_by = Counter(o.get("stage") for o in opps)
    moved_by = Counter(o.get("stage") for o in opps
                       if (ts := parse_ts(o.get("stage_updated_at"))) is not None and start <= ts <= end)
    rows = [[label, now_by.get(stage, 0), moved_by.get(stage, 0)] for stage, label in STAGE_LABELS.items()
            if now_by.get(stage) or moved_by.get(stage)]
    lines += _table(["Stage", "Now", "Moved there in the last 7 days"], rows)
    apps = store.select("applications")
    app_by = Counter(a.get("status") for a in apps)
    submitted_week = _in_window([a for a in apps if a.get("status") == "submitted"], "submitted_at", start, end)
    lines += ["", f"Applications: {app_by.get('submitted', 0)} submitted ({submitted_week} in the last 7 days), "
                  f"{app_by.get('needs_human', 0)} waiting for you, {app_by.get('failed', 0)} failed, "
                  f"{app_by.get('prepared', 0) + app_by.get('approved', 0)} prepared or approved."]
    inbound = store.select("messages", {"direction": "in"})
    parts = []
    for cls, label in REPLY_CLASSES:
        rows_cls = [m for m in inbound if m.get("classification") == cls]
        if rows_cls:
            parts.append(f"{label} {_in_window(rows_cls, 'received_at', start, end)}/{len(rows_cls)}")
    lines.append("Replies by kind (last 7 days/all time): " + (", ".join(parts) if parts else "none yet") + ".")
    invites = sum(1 for m in inbound if m.get("classification") == "interview_invite")
    interviewing = now_by.get("interviewing", 0)
    lines.append(f"Interviews: {interviewing} opportunit{'y' if interviewing == 1 else 'ies'} interviewing now, "
                 f"{invites} interview invite(s) received; offers: {now_by.get('offer', 0)}.")
    return lines


def _rate_rows(groups: dict[str, list[bool]]) -> list[list[Any]]:
    rows = []
    for name, results in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        k, n = sum(results), len(results)
        lo, hi = wilson(k, n)
        rows.append([name, n, k, _pct(k / n) if n else "–", f"{_pct(lo)}–{_pct(hi)}"])
    return rows


def _reply_rates(store: Any, now: Any) -> list[str]:
    trials = bandit.trials(store, now)
    decided = [(o, r) for o, r in trials if r is not None]
    pending = len(trials) - len(decided)
    lines = ["## Reply rate", ""]
    if not decided:
        lines.append(f"No outreach has finished its 14-day window yet ({pending} pending).")
        return lines
    k, n = sum(1 for _, r in decided if r), len(decided)
    lo, hi = wilson(k, n)
    lines.append(f"Overall: **{k}/{n} = {_pct(k / n)}** (Wilson 95% CI {_pct(lo)}–{_pct(hi)}); {pending} still "
                 f"inside their 14-day window.")
    by_template: dict[str, list[bool]] = defaultdict(list)
    by_hook: dict[str, list[bool]] = defaultdict(list)
    for o, r in decided:
        by_template[o.get("template_id") or "(none)"].append(bool(r))
        by_hook[o.get("hook") or "(none)"].append(bool(r))
    header = ["", "Sent", "Replies", "Rate", "95% CI"]
    lines += ["", "By template:", ""] + _table(["Template"] + header[1:], _rate_rows(by_template))
    lines += ["", "By hook:", ""] + _table(["Hook"] + header[1:], _rate_rows(by_hook))
    return lines


def _costs(store: Any, settings: Any, now: Any) -> list[str]:
    tz = local_tz(settings)
    today = now.astimezone(tz).date()
    start_day = today - timedelta(days=6)
    rows_by_day: dict[Any, list[dict]] = defaultdict(list)
    since = now - timedelta(days=8)
    for r in select_since(store, "ai_runs", "created_at", since):
        day = parse_ts(r["created_at"]).astimezone(tz).date()
        if start_day <= day <= today:
            rows_by_day[day].append(r)
    rows, total = [], 0.0
    for i in range(7):
        day = start_day + timedelta(days=i)
        runs = rows_by_day.get(day, [])
        cost = sum(float(r.get("cost_usd") or 0) for r in runs)
        total += cost
        rows.append([day.isoformat(), len(runs), sum(1 for r in runs if not r.get("ok")),
                     sum(int(r.get("input_tokens") or 0) for r in runs),
                     sum(int(r.get("output_tokens") or 0) for r in runs), f"${cost:.4f}"])
    cap = float(settings.caps.max_llm_cost_usd_per_day)
    lines = ["## LLM cost (last 7 days)", ""] + _table(["Day", "Calls", "Failed", "Tokens in", "Tokens out", "Cost"], rows)
    by_task = Counter()
    for runs in rows_by_day.values():
        for r in runs:
            by_task[r.get("task") or "?"] += float(r.get("cost_usd") or 0)
    lines += ["", f"Total ${total:.4f} (daily cap ${cap:.2f})."]
    if by_task:
        lines.append("By task: " + ", ".join(f"{t} ${c:.4f}" for t, c in by_task.most_common()))
    return lines


def _pending(store: Any, settings: Any, now: Any) -> list[str]:
    names = {c["id"]: c["name"] for c in store.select("companies")}
    lines = ["## Waiting for you", ""]
    drafts = store.select("outreach", {"status": "draft"}, order="created_at")
    approved = store.count("outreach", {"status": "approved"})
    if drafts:
        lines.append(f"- {len(drafts)} draft(s) to review:")
        for d in drafts[:5]:
            ok = (d.get("checks") or {}).get("ok")
            lines.append(f"  - {names.get(d.get('company_id'), '?')}: {d['kind']} — \"{short(d.get('subject') or '', 70)}\""
                         f" (checks {'passed' if ok else 'need attention'})")
    if approved:
        lines.append(f"- {approved} approved message(s) waiting for the sender (quiet hours or daily cap).")
    arts = store.select("artifacts")
    by_company: dict[int, set[str]] = defaultdict(set)
    for a in arts:
        by_company[a["company_id"]].add(a["status"])
    choose = [names.get(c, "?") for c, st in by_company.items() if "proposed" in st and not st & {"chosen", "built",
                                                                                                    "shared", "scaffolded"}]
    building = [a for a in arts if a["status"] in ("chosen", "scaffolded")]
    if choose:
        lines.append(f"- Choose an artifact idea for: {', '.join(sorted(choose)[:8])}.")
    if building:
        lines.append(f"- {len(building)} chosen artifact(s) not built yet: "
                     + ", ".join(f"{short(a['title'], 40)} ({names.get(a['company_id'], '?')})" for a in building[:5]))
    min_score = float(settings.preferences.min_score)
    strong = [m for m in store.select("matches", {"decided": ("is", None)}) if float(m.get("score") or 0) >= min_score]
    if strong:
        lines.append(f"- {len(strong)} strong match(es) (score >= {min_score:.0f}) waiting for pursue/skip.")
    unhandled = store.count("messages", {"direction": "in", "handled": False})
    if unhandled:
        lines.append(f"- {unhandled} reply/replies not marked handled.")
    due = 0
    followups = store.select("outreach", {"kind": "followup1"})
    for o, result in bandit.trials(store, now):
        sent = parse_ts(o.get("sent_at"))
        if result is None and sent and now - sent >= timedelta(days=4) and not any(
                f.get("gmail_thread_id") == o.get("gmail_thread_id") for f in followups):
            due += 1
    if due:
        lines.append(f"- {due} follow-up(s) due (run `followups`).")
    if len(lines) == 2:
        lines.append("Nothing pending.")
    return lines


def _skill_gaps(store: Any, settings: Any) -> list[str]:
    lines = ["## Skill gaps", ""]
    pursued_ids = {m["job_id"] for m in store.select("matches", {"decided": "pursue"})}
    jobs = [j for j in store.select("jobs", {"status": ("in", ["pursuing", "applied"])})] + \
        [j for j in (store.select("jobs", {"id": ("in", list(pursued_ids))}) if pursued_ids else [])]
    seen, unique_jobs = set(), []
    for j in jobs:
        if j["id"] not in seen:
            seen.add(j["id"])
            unique_jobs.append(j)
    if not unique_jobs:
        lines.append("No pursued jobs yet.")
        return lines
    profile = load_profile(settings, required=False)
    evidence = profile.evidence_text()
    counts: Counter[str] = Counter()
    for j in unique_jobs:
        counts.update(set(find_skills(j.get("description") or "")))
    gaps = [(s, n) for s, n in counts.most_common() if not has_skill(evidence, s)]
    if not gaps:
        lines.append(f"Every skill named in {len(unique_jobs)} pursued job(s) has evidence in your facts.")
        return lines
    rows = [[s, f"{n}/{len(unique_jobs)}"] for s, n in gaps[:10]]
    lines += [f"Skills named in pursued job descriptions with no evidence in facts.yaml ({len(unique_jobs)} job(s)):",
              ""] + _table(["Skill", "Jobs mentioning it"], rows)
    lines += ["", "Add a fact only for skills you have really used; otherwise these are learning priorities."]
    return lines


def weekly(store: Any, settings: Any, *, now: Any = None) -> str:
    """The weekly markdown report (see module docstring)."""
    now = as_now(now)
    start = now - timedelta(days=7)
    tz = local_tz(settings)
    title = (f"# JobPilot weekly report: {start.astimezone(tz).date().isoformat()} to "
             f"{now.astimezone(tz).date().isoformat()}")
    parts = [[title, ""], _funnel(store, start, now), _agent_funnel(store, start, now), _reply_rates(store, now),
             _costs(store, settings, now), _pending(store, settings, now), _skill_gaps(store, settings)]
    return "\n".join("\n".join(p) + "\n" for p in parts).rstrip() + "\n"


__all__ = ["weekly", "wilson"]
