"""Daily reflection: turn the last 24 hours of outcomes into lessons (CONTRACTS §17).

    daily(store, settings, *, now=None) -> dict          # one agent_runs row, kind 'reflection'

1. Gather outcomes in [now - 24h, now): replies (positive / negative), bounces, interviews, offers, rejections,
   package skips, owner edits to drafts (found by comparing each draft with the AI's original), needs_human and
   failed applications, and first emails whose 14-day reply window closed without a reply.
2. Propose lessons with evidence (outcome ids):
   - deterministic rules from those outcomes (works offline): e.g. a positive reply to a short first email supports
     "Short first emails (100 words or fewer) get positive replies"; a closed window without a reply contradicts it;
     shortening edits support "The owner shortens first-email drafts ..."; bounces flag an email source as risky;
   - `ai.call(task="reflect")` over a structured summary (no email bodies, ids only), whose lessons must cite ids
     of the outcomes it was shown (anything else is dropped).
3. Match each proposal against live lessons (normalised similarity, `lessons.observe`): support or contradict;
   promote at support >= 3 and contradict <= support / 3, retire when contradicted. Each outcome counts once per
   lesson, so running the reflection twice on the same day changes nothing.
Lesson text is checked with `constitution.violations` before it is stored. Nothing here sends or approves anything.
"""
from __future__ import annotations

import logging
import math
import re
from datetime import timedelta
from typing import Any

from .. import ai, live
from ..ai import textutil as tu
from ..ai.prompts import build, section
from ..ai.support import as_now, iso, parse_ts, select_since
from . import PLAYBOOK_NAMES, constitution, lessons, memory

log = logging.getLogger(__name__)

WINDOW = timedelta(hours=24)
REPLY_WINDOW = timedelta(days=14)
POSITIVE = frozenset({"interested", "referral", "interview_invite", "offer", "scheduling", "assessment"})
NEGATIVE = frozenset({"rejection", "not_now"})
SHORT_WORDS = 100
# Reply-rate lessons compare rates, not counts (a positive reply arrives in hours, a non-reply only "arrives" when
# the reply window closes, so counting supports promoted pure luck in the first weeks). Only emails whose window
# has closed count; a lesson needs at least RATE_MIN_N emails on each side, a posterior probability of at least
# RATE_SUPPORT_P that the feature's rate is higher, a lift of RATE_MIN_LIFT, and the same direction (≥ RATE_HALF_P)
# in both halves of the data. It is contradicted when that probability falls below RATE_CONTRADICT_P.
RATE_LOOKBACK = timedelta(days=120)
RATE_MIN_N = 20
RATE_SUPPORT_P = 0.99
RATE_HALF_P = 0.9
RATE_MIN_LIFT = 0.08
RATE_CONTRADICT_P = 0.6
_BOUNCE_FROM = re.compile(r"mailer-daemon|postmaster|mail delivery (?:subsystem|system)", re.I)
_BOUNCE_SUBJECT = re.compile(r"undeliverable|delivery status notification|mail delivery failed|returned mail|"
                             r"address not found|delivery (?:has )?failed|message not delivered", re.I)
_FOUNDER = re.compile(r"\b(?:co-?founder|founder|ceo|cto|founding)\b", re.I)
HOOK_TEXT = {"product_specific": "one specific detail about their product",
             "recent_news": "a recent launch or funding item with its source",
             "open_source": "one of their public repositories",
             "shared_domain": "the owner's experience in their market",
             "job_post": "a responsibility from the job post"}
STAGE_TEXT = {"pre_seed": "pre-seed", "seed": "seed-stage", "series_a": "Series A", "series_b": "Series B",
              "series_c": "Series C", "growth": "growth-stage", "public": "public"}

REFLECT_SYSTEM = """You review one day of a job seeker's outreach outcomes and propose short, general lessons \
that would make the next drafts, research or people-finding better. Rules:
- Each lesson is one sentence, at most 25 words, about what works or fails for this owner (no names, no addresses).
- Cite the outcome ids that support it in "evidence" (only ids from OUTCOMES). No evidence, no lesson.
- If an outcome agrees with an EXISTING LESSON, repeat that lesson's exact text and scope with stance "support";
  if it goes against it, stance "contradict".
- scope: "global", "skill:<playbook>" (PLAYBOOKS lists them) or "segment:<stage or domain>".
- Never propose anything that skips the owner's approval, raises limits, contacts unverified addresses, automates
  LinkedIn, bypasses checks or adds claims the facts do not support."""
REFLECT_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["lessons", "summary"],
                  "properties": {"summary": {"type": "string", "maxLength": 400},
                                 "lessons": {"type": "array", "maxItems": 8, "items": {
                                     "type": "object", "additionalProperties": False,
                                     "required": ["text", "scope", "stance", "evidence"],
                                     "properties": {"text": {"type": "string", "maxLength": 300},
                                                    "scope": {"type": "string", "maxLength": 60},
                                                    "stance": {"type": "string", "enum": ["support", "contradict"]},
                                                    "evidence": {"type": "array", "maxItems": 10,
                                                                 "items": {"type": "string"}}}}}}}


# ------------------------------------------------------------------------------------------------- outcomes
def _first(rows: list[dict]) -> dict | None:
    return rows[0] if rows else None


class _Lookup:
    """Small caches for the rows outcomes refer to."""

    def __init__(self, store: Any):
        self.store = store
        self._cache: dict[tuple[str, Any], dict | None] = {}

    def row(self, table: str, row_id: Any) -> dict | None:
        if row_id is None:
            return None
        key = (table, row_id)
        if key not in self._cache:
            self._cache[key] = _first(self.store.select(table, {"id": row_id}, limit=1))
        return self._cache[key]

    def outreach_for_message(self, msg: dict) -> dict | None:
        row = self.row("outreach", msg.get("outreach_id"))
        if row is None and msg.get("gmail_thread_id"):
            row = _first(self.store.select("outreach", {"gmail_thread_id": msg["gmail_thread_id"],
                                                        "kind": "initial"}, limit=1))
        return row


def _features(look: _Lookup, outreach: dict | None) -> dict:
    """What a lesson can be about: length, hook, template, artifact, channel, contact role, company stage."""
    if not outreach:
        return {}
    contact = look.row("contacts", outreach.get("contact_id"))
    company = look.row("companies", outreach.get("company_id"))
    role = str((contact or {}).get("title") or (contact or {}).get("role") or "")
    return {"outreach_id": outreach.get("id"), "outreach_kind": outreach.get("kind"),
            "channel": outreach.get("channel"), "template": outreach.get("template_id"), "hook": outreach.get("hook"),
            "words": tu.word_count(outreach.get("body") or ""), "artifact": outreach.get("artifact_id") is not None,
            "founder": bool((contact or {}).get("is_founder")) or bool(_FOUNDER.search(role)),
            "email_source": (contact or {}).get("email_source") or (contact or {}).get("source"),
            "stage": (company or {}).get("stage")}


def _in_window(row: dict, since: Any, until: Any, *cols: str) -> bool:
    for col in cols:
        ts = parse_ts(row.get(col))
        if ts is not None:
            return since <= ts < until
    return False


def gather(store: Any, settings: Any, *, since: Any, until: Any) -> list[dict]:
    """Outcomes in [since, until), each {"id","kind","at", ...features} (ids like 'message:12')."""
    look = _Lookup(store)
    out: list[dict] = []
    seen: set[str] = set()

    def add(item: dict) -> None:
        if item["id"] not in seen:
            seen.add(item["id"])
            out.append(item)

    msgs = {m["id"]: m for m in select_since(store, "messages", "created_at", since, where={"direction": "in"},
                                             until=until)}
    msgs.update({m["id"]: m for m in select_since(store, "messages", "received_at", since,
                                                  where={"direction": "in"}, until=until)})
    for m in msgs.values():
        bounce = bool(_BOUNCE_FROM.search(m.get("from_addr") or "")) or bool(_BOUNCE_SUBJECT.search(m.get("subject") or ""))
        label = m.get("classification")
        kind = "bounce" if bounce else "reply_positive" if label in POSITIVE else "reply_negative" if label in NEGATIVE \
            else None
        if kind is None:
            continue
        outreach = look.outreach_for_message(m)
        add({"id": f"message:{m['id']}", "kind": kind, "classification": label, "company_id": m.get("company_id"),
             "at": m.get("received_at") or m.get("created_at"), **_features(look, outreach)})
    milestones = {"interview": "interview", "offer": "offer", "rejected": "rejected",
                  "package_skipped": "package_skipped", "needs_human": "needs_human",
                  "application_failed": "application_failed"}
    for e in select_since(store, "events", "created_at", since, where={"type": ("in", list(milestones))}, until=until):
        payload = e.get("payload") or {}
        reason = payload.get("reason") or payload.get("error") or payload.get("blocked_reason")
        add({"id": f"event:{e['id']}", "kind": milestones[e["type"]], "company_id": e.get("company_id"),
             "at": e.get("created_at"), "reason": tu.short(str(reason), 160) if reason else None,
             "ats": payload.get("ats")})
    for a in select_since(store, "applications", "updated_at", since, where={"status": ("in", ["needs_human", "failed"])},
                          until=until):
        if str(a.get("error") or "").startswith("dry run"):
            continue                       # the owner's own dry-run setting, not a failure
        add({"id": f"application:{a['id']}", "kind": "application_" + str(a["status"]), "company_id": None,
             "at": a.get("updated_at"), "reason": tu.short(str(a.get("error") or ""), 160) or None, "ats": a.get("ats")})
    memory.scan_edits(store, settings, since=since, now=until)
    for row in store.select("outreach", order="id", desc=True, limit=memory.SCAN_LIMIT):
        for n, edit in enumerate((row.get("checks") or {}).get("edits") or []):
            if not isinstance(edit, dict) or not _in_window(edit, since, until, "at"):
                continue
            add({"id": f"edit:{row['id']}:{edit.get('hash') or n}", "kind": "owner_edit", "at": edit.get("at"),
                 "company_id": row.get("company_id"), "outreach_id": row.get("id"), "channel": row.get("channel"),
                 "outreach_kind": row.get("kind"), "change_pct": edit.get("change_pct"),
                 "words_before": edit.get("words_before"), "words_after": edit.get("words_after")})
    sent = store.select("outreach", {"kind": "initial", "status": "sent",
                                     "sent_at": ("gte", iso(since - REPLY_WINDOW - timedelta(days=1)))})
    for o in sent:
        sent_at = parse_ts(o.get("sent_at"))
        if sent_at is None or not (since <= sent_at + REPLY_WINDOW < until):
            continue
        replies = [m for m in store.select("messages", {"direction": "in", "outreach_id": o["id"]})
                   if m.get("classification") != "auto_reply"]
        if o.get("gmail_thread_id"):
            replies += [m for m in store.select("messages", {"direction": "in", "gmail_thread_id": o["gmail_thread_id"]})
                        if m.get("classification") != "auto_reply"]
        if not replies:
            add({"id": f"outreach:{o['id']}:no_reply", "kind": "no_reply", "company_id": o.get("company_id"),
                 "at": iso(sent_at + REPLY_WINDOW), **_features(look, o)})
    return out


# ------------------------------------------------------------------------------------------------- rule lessons
def rule_lessons(outcomes: list[dict]) -> list[dict]:
    """Deterministic lesson proposals {"text","scope","stance","evidence"} from outcome features (offline-safe)."""
    props: dict[tuple[str, str, str], dict] = {}

    def vote(text: str, scope: str, stance: str, outcome: dict) -> None:
        key = (text, scope, stance)
        props.setdefault(key, {"text": text, "scope": scope, "stance": stance, "evidence": []})
        props[key]["evidence"].append({"id": outcome["id"], "kind": outcome["kind"]})

    for o in outcomes:
        kind = o["kind"]
        # reply-rate lessons ("X gets more replies") come from rate_lessons(), which compares rates
        if kind == "bounce" and o.get("email_source"):
            source = re.sub(r"[^a-z0-9+_\-]", "", str(o["email_source"]).lower())[:30]
            if source:
                vote(f"Addresses from the '{source}' source bounced: treat them as risky until verified.",
                     "skill:find_people", "support", o)
        elif kind == "owner_edit" and isinstance(o.get("change_pct"), (int, float)):
            playbook = "application_answers" if o.get("channel") == "application" else "write_email"
            text = ("The owner shortens application answers: keep them brief and specific." if playbook ==
                    "application_answers" else "The owner shortens first-email drafts: keep them short and specific.")
            if o["change_pct"] <= -15:
                vote(text, f"skill:{playbook}", "support", o)
            elif o["change_pct"] >= 10:
                vote(text, f"skill:{playbook}", "contradict", o)
        elif kind in ("needs_human", "application_needs_human") and re.search(r"captcha|login|bot check",
                                                                             str(o.get("reason") or ""), re.I):
            ats = re.sub(r"[^a-z0-9]", "", str(o.get("ats") or "").lower())
            where = f"{ats} application forms" if ats and ats != "other" else "Some application forms"
            vote(f"{where[0].upper() + where[1:]} stop at a CAPTCHA or login wall: hand them to the owner early.",
                 "skill:application_answers", "support", o)
    return list(props.values())


# ------------------------------------------------------------------------------------------------- rate lessons
def p_better(r1: int, n1: int, r2: int, n2: int) -> float:
    """P(rate1 > rate2) under Beta(1 + r, 1 + n - r) posteriors (normal approximation; deterministic)."""
    a1, b1, a2, b2 = 1 + r1, 1 + n1 - r1, 1 + r2, 1 + n2 - r2
    m1, m2 = a1 / (a1 + b1), a2 / (a2 + b2)
    v1 = a1 * b1 / ((a1 + b1) ** 2 * (a1 + b1 + 1))
    v2 = a2 * b2 / ((a2 + b2) ** 2 * (a2 + b2 + 1))
    z = (m1 - m2) / math.sqrt(v1 + v2)
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _closed_first_emails(store: Any, now: Any) -> list[tuple[dict, dict, bool]]:
    """(outreach, features, replied positively) for first emails sent RATE_LOOKBACK..REPLY_WINDOW ago."""
    look = _Lookup(store)
    rows = store.select("outreach", {"kind": "initial", "status": "sent",
                                     "sent_at": ("gte", iso(now - RATE_LOOKBACK))}, order="sent_at")
    out = []
    for o in rows:
        sent_at = parse_ts(o.get("sent_at"))
        if sent_at is None or sent_at + REPLY_WINDOW > now or o.get("channel") not in ("email", "referral"):
            continue
        msgs = store.select("messages", {"direction": "in", "outreach_id": o["id"]})
        if o.get("gmail_thread_id"):
            msgs += store.select("messages", {"direction": "in", "gmail_thread_id": o["gmail_thread_id"]})
        replied = any(m.get("classification") in POSITIVE and (parse_ts(m.get("received_at") or m.get("created_at"))
                                                                or sent_at) <= sent_at + REPLY_WINDOW for m in msgs)
        out.append((o, _features(look, o), replied))
    return out


def _rate_features(f: dict) -> dict[tuple[str, str], bool]:
    """Binary features of one first email: (lesson text, scope) -> has the feature."""
    out: dict[tuple[str, str], bool] = {}
    words = f.get("words")
    if isinstance(words, int) and words > 0:
        out[("Short first emails (100 words or fewer) get more positive replies than longer ones.",
             "skill:write_email")] = words <= SHORT_WORDS
    out[("First emails that offer a company-specific artifact get more positive replies than those that don't.",
         "skill:write_email")] = bool(f.get("artifact"))
    for hook, text in HOOK_TEXT.items():
        out[(f"First emails that open with {text} get more positive replies than other openings.",
             "skill:write_email")] = f.get("hook") == hook
    for stage, text in STAGE_TEXT.items():
        out[(f"At {text} companies, first emails to a founder get more positive replies than emails to others.",
             f"segment:{stage}")] = bool(f.get("founder")) and f.get("stage") == stage
    return out


def rate_lessons(store: Any, settings: Any, *, now: Any) -> list[dict]:
    """Reply-rate lessons from closed reply windows (see RATE_* above); proposals like rule_lessons()."""
    emails = _closed_first_emails(store, now)
    groups: dict[tuple[str, str], list[tuple[dict, bool, bool]]] = {}
    for o, f, replied in emails:
        for key, has in _rate_features(f).items():
            groups.setdefault(key, []).append((o, has, replied))
    props = []
    for (text, scope), rows in groups.items():
        with_ = [(o, r) for o, has, r in rows if has]
        without = [(o, r) for o, has, r in rows if not has]
        if len(with_) < RATE_MIN_N or len(without) < RATE_MIN_N:
            continue
        r1, r2 = sum(r for _, r in with_), sum(r for _, r in without)
        p = p_better(r1, len(with_), r2, len(without))
        lift = r1 / len(with_) - r2 / len(without)
        half = len(rows) // 2
        halves = [rows[:half], rows[half:]]
        replicated = all(
            p_better(sum(r for _, h, r in part if h), sum(1 for _, h, _ in part if h),
                     sum(r for _, h, r in part if not h), sum(1 for _, h, _ in part if not h)) >= RATE_HALF_P
            for part in halves if any(h for _, h, _ in part) and any(not h for _, h, _ in part)) and \
            all(any(h for _, h, _ in part) and any(not h for _, h, _ in part) for part in halves)
        if p >= RATE_SUPPORT_P and lift >= RATE_MIN_LIFT and replicated:
            ev = [{"id": f"outreach:{o['id']}:replied", "kind": "reply_positive"} for o, r in with_ if r]
            props.append({"text": text, "scope": scope, "stance": "support", "evidence": ev,
                          "rate": {"with": [r1, len(with_)], "without": [r2, len(without)], "p": round(p, 3)}})
        elif p < RATE_CONTRADICT_P:
            ev = [{"id": f"outreach:{o['id']}:no_reply", "kind": "no_reply"} for o, r in with_ if not r]
            props.append({"text": text, "scope": scope, "stance": "contradict", "evidence": ev,
                          "rate": {"with": [r1, len(with_)], "without": [r2, len(without)], "p": round(p, 3)}})
    return props


# ------------------------------------------------------------------------------------------------- llm lessons
def _outcome_line(o: dict) -> str:
    keys = ("kind", "classification", "channel", "outreach_kind", "template", "hook", "words", "artifact", "founder",
            "stage", "email_source", "change_pct", "reason", "ats")
    fields = [f"{k}={o[k]}" for k in keys if o.get(k) not in (None, "", [], {})]
    return f"- {o['id']}: " + ", ".join(fields)


def llm_lessons(store: Any, settings: Any, outcomes: list[dict]) -> tuple[list[dict], str | None]:
    """Lessons from `task="reflect"` with evidence restricted to the given outcome ids; (lessons, summary)."""
    live_rows = store.select("brain_lessons", {"status": ("in", ["active", "proposed"])}, order="id", desc=True,
                             limit=30)
    prompt = build(section("PLAYBOOKS", ", ".join(PLAYBOOK_NAMES)),
                   section("EXISTING LESSONS", [f"- [{r.get('scope')}] {r.get('text')} (support {r.get('support')}, "
                                                f"contradict {r.get('contradict')}, {r.get('status')})"
                                                for r in live_rows] or ["(none yet)"]),
                   section("OUTCOMES", [_outcome_line(o) for o in outcomes[:60]]))
    res = ai.call(store, settings, task="reflect", system=REFLECT_SYSTEM, prompt=prompt, schema=REFLECT_SCHEMA,
                  max_tokens=1200, prompt_version="reflect-v1")
    data = res.data or {}
    by_id = {o["id"]: o for o in outcomes}
    out = []
    for item in data.get("lessons") or []:
        ids = [str(i) for i in item.get("evidence") or [] if str(i) in by_id]
        if not ids:
            continue
        try:
            scope = lessons.check_scope(item.get("scope"))
        except lessons.LessonError:
            scope = "global"
        out.append({"text": str(item.get("text") or ""), "scope": scope, "stance": item.get("stance") or "support",
                    "evidence": [{"id": i, "kind": by_id[i]["kind"]} for i in ids]})
    return out, (str(data.get("summary") or "") or None)


# ------------------------------------------------------------------------------------------------- daily
def _start_run(store: Any, settings: Any, kind: str, started: Any, stats: dict) -> dict | None:
    rows = store.insert("agent_runs", [{"kind": kind, "runner": settings.agent.runner_name, "started_at": iso(started),
                                        "stats": stats}])
    return rows[0] if rows else None


def _finish_run(store: Any, run: dict | None, *, ok: bool, summary: str, stats: dict, error: str | None,
                finished: Any) -> None:
    if run and run.get("id") is not None:
        store.update("agent_runs", {"id": run["id"]}, {"finished_at": iso(finished), "ok": ok,
                                                       "summary": summary[:500], "stats": stats,
                                                       "error": (error or None) and error[:500]})


def daily(store: Any, settings: Any, *, now: Any = None) -> dict:
    """Reflect on the last 24 hours; returns a small summary (also stored in an agent_runs row, kind reflection)."""
    charter = constitution.load(settings)
    now = as_now(now)
    since = now - WINDOW
    if not live.agent_enabled(store, settings):
        return {"ok": False, "skipped": "agent stopped (kill switch)", "outcomes": 0}
    stats: dict[str, Any] = {"constitution_sha256": charter.sha256, "window": [iso(since), iso(now)]}
    run = _start_run(store, settings, "reflection", now, stats)
    counts = {"added": 0, "supported": 0, "contradicted": 0, "duplicate": 0, "ignored": 0, "rejected": 0,
              "promoted": 0, "retired": 0}
    error = None
    llm_used = False
    summary_llm = None
    try:
        outcomes = gather(store, settings, since=since, until=now)
        proposals = rule_lessons(outcomes) + rate_lessons(store, settings, now=now)
        if outcomes:
            try:
                extra, summary_llm = llm_lessons(store, settings, outcomes)
                proposals += extra
                llm_used = True
            except ai.BudgetExceeded as exc:
                error = f"reflect LLM skipped (daily LLM budget reached): {str(exc)[:200]}"
            except ai.LLMError as exc:
                error = f"reflect LLM failed: {str(exc)[:200]}"
        for p in proposals:
            try:
                res = lessons.observe(store, settings, text=p["text"], scope=p["scope"], stance=p["stance"],
                                      evidence=p["evidence"], source="reflection", now=now)
            except lessons.LessonError as exc:
                log.info("reflection: lesson skipped (%s)", exc)
                continue
            counts[res["action"]] = counts.get(res["action"], 0) + 1
            if res.get("status") == "active" and res.get("previous") != "active":
                counts["promoted"] += 1
            if res.get("status") == "retired" and res.get("previous") != "retired":
                counts["retired"] += 1
        kinds: dict[str, int] = {}
        for o in outcomes:
            kinds[o["kind"]] = kinds.get(o["kind"], 0) + 1
        stats.update({"outcomes": kinds, "lessons": counts, "llm": llm_used})
        summary = (f"{len(outcomes)} outcome(s); lessons: {counts['added']} added, {counts['supported']} supported, "
                   f"{counts['contradicted']} contradicted, {counts['promoted']} promoted, {counts['retired']} "
                   f"retired, {counts['rejected']} rejected")
        if summary_llm:
            stats["llm_summary"] = tu.short(summary_llm, 300)
        _finish_run(store, run, ok=True, summary=summary, stats=stats, error=error, finished=now)
        return {"ok": True, "agent_run_id": (run or {}).get("id"), "outcomes": len(outcomes), "by_kind": kinds,
                "lessons": counts, "llm": llm_used, "summary": summary, "warning": error}
    except ai.BudgetExceeded as exc:
        _finish_run(store, run, ok=False, summary="stopped: daily LLM budget reached", stats=stats, error=str(exc),
                    finished=now)
        raise
    except Exception as exc:  # record the failed run, then let the runner see the error (task_failed)
        _finish_run(store, run, ok=False, summary="reflection failed", stats=stats,
                    error=f"{type(exc).__name__}: {str(exc)[:300]}", finished=now)
        raise


__all__ = ["HOOK_TEXT", "POSITIVE", "NEGATIVE", "REFLECT_SCHEMA", "daily", "gather", "llm_lessons", "rule_lessons"]
