"""Outreach drafting (CONTRACTS §4, v2 §11/§14/§22): `draft()`, `package()`, `followups()`, `draft_reply()`.

Every draft is written by the LLM (`task="write"`, schema with claims), checked (facts, them, links, rubric, length;
see `outreach.checks`), rewritten once if a check fails, and stored as `outreach.status='draft'` with its checks.
The AI's final draft is also kept in `checks["original"]`, so owner edits can be compared later (brain.memory).
Nothing here approves or sends: the owner approves in the dashboard and only the sender sends (CONTRACTS §3, §9).

v2 recipients (`contacts.pick_people`): at most 2 people per company per round, decision-makers first; channel
"email"/"referral" only for addresses `jobpilot.recipients.email_ok` allows (verified, wrote to the owner, or a
proven-source legacy row); a person without a usable address but with a LinkedIn link gets a `linkedin_manual`
draft (connection note <= 200 characters in `subject`, the longer message in `body`) that the owner pastes by hand.
`package()` builds the outreach part of an opportunity package for the runtime's `prepare` task.
"""
from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from .. import ai, rag
from ..ai.support import as_now, first, iso, local_day_start, log_event, parse_ts, select_since
from ..ai.textutil import iter_unique, short
from ..brain import context as brain_context
from ..brain.memory import with_original
from ..learn import bandit
from ..rag.profile import Profile, load_profile
from ..research import best_job
from . import linkedin
from .checks import feedback, run_checks
from .contacts import Recipient, pick_contact, pick_people
from .context import BUILT, DraftContext
from .prompts import HOOKS, TEMPLATES, WRITE_PROMPT_VERSION, WRITE_SCHEMA, WRITER_SYSTEM, writer_prompt

log = logging.getLogger(__name__)

FOLLOWUP_DAYS = {"followup1": 4, "followup2": 10}
_ARTIFACT_RANK = {"built": 0, "shared": 0, "scaffolded": 1, "chosen": 2}
_STARTED = ("draft", "approved", "sent")
_PENDING = ("draft", "approved")


# ------------------------------------------------------------------------------------------------- helpers
def _latest_brief(store: Any, company_id: int) -> dict | None:
    return first(store.select("briefs", {"company_id": company_id}, order="created_at", desc=True, limit=1))


def best_artifact(store: Any, company_id: int) -> dict | None:
    """Built/shared > scaffolded > chosen (proposed ideas are not used until the owner chooses one)."""
    arts = [a for a in store.select("artifacts", {"company_id": company_id}) if a.get("status") in _ARTIFACT_RANK]
    arts.sort(key=lambda a: (_ARTIFACT_RANK[a["status"]], -int(a["id"])))
    return arts[0] if arts else None


def _created_today(store: Any, settings: Any, now: Any = None) -> int:
    return len(select_since(store, "outreach", "created_at", local_day_start(settings, now)))


def eligible_templates(ctx: DraftContext) -> list[str]:
    out = []
    for tid, spec in TEMPLATES.items():
        if ctx.channel not in spec["channels"]:
            continue
        need = spec["needs"]
        if need == "artifact" and not ctx.artifact:
            continue
        if need == "problem" and not (ctx.brief or {}).get("problems"):
            continue
        if need == "warm" and not (ctx.channel == "referral" or (ctx.channel == "linkedin_manual" and
                                                                   (ctx.contact or {}).get("warm_path"))):
            continue
        out.append(tid)
    return out or ["proof_first"]


def eligible_hooks(ctx: DraftContext) -> list[str]:
    brief = ctx.brief or {}
    have = {"product": bool(brief.get("product") or brief.get("summary")), "recent": bool(brief.get("recent")),
            "github": any("github.com" in u for u in ctx.sources),
            "domain": bool(ctx.company.get("domain_tags")), "job": bool((ctx.job or {}).get("url"))}
    out = [h for h, spec in HOOKS.items() if have.get(spec["needs"] or "", True)]
    return out or ["job_post"]


def _normalise(data: dict | None) -> dict:
    data = dict(data or {})
    data["subject"] = " ".join(str(data.get("subject") or "").split())
    data["body"] = str(data.get("body") or "").strip()
    data["claims"] = [c for c in data.get("claims") or [] if isinstance(c, dict)]
    return data


def write_checked(store: Any, settings: Any, ctx: DraftContext) -> tuple[dict, dict]:
    """Write, check, and rewrite once with concrete feedback if any check fails. Returns (draft, checks).

    The LLM calls run inside `brain.context.scope(company_id=...)`, so the brain adds the company's segment lessons.
    """
    with brain_context.scope(company_id=ctx.company.get("id")):
        res = ai.call(store, settings, task="write", system=WRITER_SYSTEM, prompt=writer_prompt(ctx),
                      schema=WRITE_SCHEMA, max_tokens=1200, prompt_version=WRITE_PROMPT_VERSION)
        data = _normalise(res.data)
        checks = run_checks(store, settings, ctx, data)
        if checks["ok"]:
            return data, checks
        ctx.feedback = feedback(checks)
        res = ai.call(store, settings, task="write", system=WRITER_SYSTEM, prompt=writer_prompt(ctx),
                      schema=WRITE_SCHEMA, max_tokens=1200, prompt_version=WRITE_PROMPT_VERSION)
        ctx.feedback = []
        data = _normalise(res.data)
        return data, run_checks(store, settings, ctx, data, rewrites=1)


def _facts_for(store: Any, settings: Any, profile: Profile, ctx: DraftContext, k: int = 4) -> list:
    brief = ctx.brief or {}
    query = " ".join([(ctx.job or {}).get("title") or "", brief.get("summary") or "", brief.get("product") or "",
                      " ".join(p.get("problem", "") for p in brief.get("problems") or []),
                      (ctx.artifact or {}).get("title") or ""])
    facts = rag.relevant_facts(store, settings, profile, query, k=k)
    if ctx.channel == "application":
        facts += [f for f in profile.usable(("person",)) if f.id in ("person.notice_period_days",
                                                                       "person.work_authorization")]
    return facts


# ------------------------------------------------------------------------------------------------- initial drafts
def _targets(store: Any, company_ids: list[int] | None) -> list[dict]:
    if company_ids:
        ids = iter_unique(int(i) for i in company_ids)
    else:
        ids = iter_unique(j["company_id"] for j in store.select("jobs", {"status": "pursuing"}, order="id")
                          if j.get("company_id") is not None)
    started = {o["company_id"] for o in store.select("outreach", {"kind": "initial", "status": ("in", list(_STARTED))})}
    ids = [i for i in ids if i not in started]
    if not ids:
        return []
    companies = {c["id"]: c for c in store.select("companies", {"id": ("in", ids)})}
    briefed = {b["company_id"] for b in store.select("briefs", {"company_id": ("in", ids)})}
    scored = []
    for pos, cid in enumerate(ids):
        if cid not in companies:
            continue
        if cid not in briefed:
            log.info("draft: %s has no brief yet; run research first", companies[cid]["name"])
            continue
        art = best_artifact(store, cid)
        scored.append((_ARTIFACT_RANK.get((art or {}).get("status"), 3), pos, companies[cid]))
    scored.sort(key=lambda x: (x[0], x[1]))
    return [c for _, _, c in scored]


def draft_initial(store: Any, settings: Any, profile: Profile, company: dict, *, now: Any = None,
                  recipient: Recipient | None = None, job: dict | None = None, seq: int = 0) -> int:
    """Write, check and store the first message for one company; returns the outreach id.

    Without `recipient` the v1 rule picks one (`pick_contact`); with one (v2 `pick_people`) the draft goes to that
    person on that channel. `seq` > 0 varies the template/hook draw for the second person of the same company.
    """
    now = as_now(now)
    job = job or best_job(store, company["id"])
    if recipient is None:
        channel, contact, to_email = pick_contact(store, company["id"], settings)
        profile_url = None
    else:
        channel, contact, to_email = recipient.channel, recipient.contact, recipient.to_email
        profile_url = recipient.linkedin_url
    ctx = DraftContext(profile=profile, company=company, job=job, brief=_latest_brief(store, company["id"]),
                       artifact=best_artifact(store, company["id"]), contact=contact, channel=channel,
                       to_email=to_email, kind="initial")
    ctx.facts = _facts_for(store, settings, profile, ctx)
    parts: list[Any] = ["draft", company["id"], now.date().isoformat()] + ([contact.get("id"), seq] if seq else [])
    rng = bandit.rng_for(settings, *parts)
    ctx.template = bandit.choose(store, [f"template:{t}" for t in eligible_templates(ctx)], rng).split(":", 1)[1]
    ctx.hook = bandit.choose(store, [f"hook:{h}" for h in eligible_hooks(ctx)], rng).split(":", 1)[1]
    data, checks = write_checked(store, settings, ctx)
    subject = data["subject"] or f"{(job or {}).get('title') or 'Role'} at {company['name']}"
    if channel == "linkedin_manual":
        subject = linkedin.connection_note(profile, contact, company, job)
        checks["linkedin"] = linkedin.check(subject, contact, profile_url)
        checks["ok"] = bool(checks["ok"] and checks["linkedin"]["ok"])
    if recipient is not None:
        checks["recipient"] = {"channel": channel, "reason": recipient.reason}
    checks = with_original(checks, subject=subject, body=data["body"])
    row = store.insert("outreach", [{
        "company_id": company["id"], "job_id": (job or {}).get("id"), "contact_id": (contact or {}).get("id"),
        "artifact_id": (ctx.artifact or {}).get("id"), "channel": channel, "kind": "initial", "to_email": to_email,
        "subject": subject, "body": data["body"], "template_id": ctx.template, "hook": ctx.hook, "checks": checks,
        "status": "draft", "created_at": iso(now), "updated_at": iso(now)}])[0]
    log_event(store, "drafted", company_id=company["id"], job_id=(job or {}).get("id"), outreach_id=row["id"],
              kind="initial", channel=channel, template=ctx.template, hook=ctx.hook, checks_ok=checks["ok"],
              rewrites=checks["rewrites"])
    return int(row["id"])


def draft_company(store: Any, settings: Any, profile: Profile, company: dict, *, room: int, job: dict | None = None,
                  now: Any = None) -> list[int]:
    """One outreach round for a company: up to 2 people (email or LinkedIn drafts), else the v1 single draft
    (referral without an address, or the application-form answers). At most `room` rows."""
    if room <= 0:
        return []
    people, _ = pick_people(store, settings, company["id"], company=company)
    if not people:
        return [draft_initial(store, settings, profile, company, now=now, job=job)]
    return [draft_initial(store, settings, profile, company, now=now, recipient=r, job=job, seq=i)
            for i, r in enumerate(people[:room])]


def draft(store: Any, settings: Any, *, company_ids: list[int] | None = None, limit: int | None = None) -> list[int]:
    """Draft first messages for pursued companies (built/chosen artifact first); returns outreach ids.

    `limit` caps the number of companies; `caps.drafts_per_day` caps the number of rows.
    """
    room = max(int(settings.caps.drafts_per_day) - _created_today(store, settings), 0)
    n = room if limit is None else min(int(limit), room)
    if n <= 0:
        return []
    targets = _targets(store, company_ids)[:n]
    if not targets:
        return []
    profile = load_profile(settings)
    out: list[int] = []
    for company in targets:
        if room <= 0:
            break
        try:
            ids = draft_company(store, settings, profile, company, room=room)
            out += ids
            room -= len(ids)
        except ai.BudgetExceeded:
            raise
        except Exception as exc:  # one company failing must not block the rest; the error is logged
            log.warning("draft failed for %s: %s", company.get("name"), exc)
            log_event(store, "error", company_id=company["id"], stage="draft", error=short(str(exc), 300))
    return out


def package(store: Any, settings: Any, *, company_id: int, job_id: int | None = None,
            opportunity_id: int | None = None, now: Any = None) -> dict:
    """The outreach part of an opportunity package (CONTRACTS §11) for the runtime's `prepare` task.

    Returns {"outreach_ids": [email/referral rows], "linkedin_ids": [linkedin_manual rows], "people": [...],
    "skipped": [{"contact_id","reason"}], "reused": bool, "deferred": str|None}. Existing initial drafts of the
    company (draft/approved) are reused rather than duplicated; to rebuild, cancel them first. A company already
    contacted this round (a sent initial) gets nothing new. Nothing is approved or sent here.
    """
    now = as_now(now)
    company = first(store.select("companies", {"id": int(company_id)}, limit=1))
    if company is None:
        raise ValueError(f"no company with id {company_id}")
    result: dict[str, Any] = {"outreach_ids": [], "linkedin_ids": [], "people": [], "skipped": [], "reused": False,
                              "deferred": None, "opportunity_id": opportunity_id}
    initial = store.select("outreach", {"company_id": int(company_id), "kind": "initial",
                                        "status": ("in", ["draft", "approved", "sent"])}, order="id")
    if any(o.get("status") == "sent" for o in initial):
        result["deferred"] = "this company was already contacted in this round"
        return result
    rows = initial
    if rows:
        result["reused"] = True
    else:
        room = max(int(settings.caps.drafts_per_day) - _created_today(store, settings, now), 0)
        if room <= 0:
            result["deferred"] = "drafts_per_day cap reached; try again tomorrow"
            return result
        job = first(store.select("jobs", {"id": int(job_id)}, limit=1)) if job_id is not None else None
        people, skipped = pick_people(store, settings, int(company_id), company=company)
        result["skipped"] = skipped
        profile = load_profile(settings)
        ids = [draft_initial(store, settings, profile, company, now=now, recipient=r, job=job, seq=i)
               for i, r in enumerate(people[:room])]
        rows = store.select("outreach", {"id": ("in", ids)}, order="id") if ids else []
    for o in rows:
        key = "linkedin_ids" if o.get("channel") == "linkedin_manual" else "outreach_ids"
        if o.get("channel") in ("email", "referral", "linkedin_manual"):
            result[key].append(int(o["id"]))
            result["people"].append({"contact_id": o.get("contact_id"), "channel": o.get("channel"),
                                     "outreach_id": int(o["id"]), "checks_ok": (o.get("checks") or {}).get("ok")})
    return result


# ------------------------------------------------------------------------------------------------- follow-ups
def _same_thread(a: dict, b: dict) -> bool:
    if a.get("gmail_thread_id") and b.get("gmail_thread_id"):
        return a["gmail_thread_id"] == b["gmail_thread_id"]
    return (a.get("company_id") == b.get("company_id") and a.get("to_email") == b.get("to_email")
            and a.get("contact_id") == b.get("contact_id"))


def has_reply(store: Any, outreach: dict) -> bool:
    """A real (non auto-reply) inbound message on the outreach row or its Gmail thread."""
    msgs = store.select("messages", {"direction": "in", "outreach_id": outreach["id"]})
    if outreach.get("gmail_thread_id"):
        msgs += store.select("messages", {"direction": "in", "gmail_thread_id": outreach["gmail_thread_id"]})
    return any(m.get("classification") != "auto_reply" for m in msgs)


def cancel_pending_followups(store: Any, outreach: dict, *, reason: str) -> list[int]:
    """Cancel draft/approved follow-ups of a conversation (e.g. a reply arrived first)."""
    rows = store.select("outreach", {"kind": ("in", ["followup1", "followup2"]), "status": ("in", list(_PENDING)),
                                     "company_id": outreach.get("company_id")})
    ids = [r["id"] for r in rows if _same_thread(r, outreach)]
    for oid in ids:
        store.update("outreach", {"id": oid}, {"status": "cancelled", "error": short(reason, 200)})
    if ids:
        log_event(store, "note", company_id=outreach.get("company_id"), job_id=outreach.get("job_id"),
                  kind="followups_cancelled", outreach_ids=ids, reason=reason)
    return ids


def draft_followup(store: Any, settings: Any, profile: Profile, initial: dict, kind: str, now: Any) -> int:
    """Draft follow-up 1 (day 4) or 2 (day 10) in the same thread as the initial message."""
    now = as_now(now)
    company = first(store.select("companies", {"id": initial["company_id"]}, limit=1)) or {"id": initial["company_id"],
                                                                                         "name": ""}
    job = first(store.select("jobs", {"id": initial["job_id"]}, limit=1)) if initial.get("job_id") else None
    contact = first(store.select("contacts", {"id": initial["contact_id"]}, limit=1)) if initial.get("contact_id") else None
    artifact = (first(store.select("artifacts", {"id": initial["artifact_id"]}, limit=1))
                if initial.get("artifact_id") else None) or best_artifact(store, company["id"])
    ctx = DraftContext(profile=profile, company=company, job=job, brief=_latest_brief(store, company["id"]),
                       artifact=artifact, contact=contact, channel=initial["channel"], to_email=initial.get("to_email"),
                       kind=kind, previous=initial, template=kind, hook=initial.get("hook"))
    used = {c.get("fact_id") for c in (initial.get("checks") or {}).get("claims", []) if c.get("about") == "me"}
    facts = _facts_for(store, settings, profile, ctx, k=5)
    ctx.facts = [f for f in facts if f.id not in used] + [f for f in facts if f.id in used]
    data, checks = write_checked(store, settings, ctx)
    sent_at = parse_ts(initial.get("sent_at")) or now
    due = max(now, sent_at + timedelta(days=FOLLOWUP_DAYS[kind]))
    subject = data["subject"] or (initial.get("subject") or "")
    if initial.get("subject") and not subject.lower().startswith("re:"):
        subject = f"Re: {initial['subject']}"
    row = store.insert("outreach", [{
        "company_id": company["id"], "job_id": initial.get("job_id"), "contact_id": initial.get("contact_id"),
        "artifact_id": (artifact or {}).get("id"), "channel": initial["channel"], "kind": kind,
        "to_email": initial.get("to_email"), "subject": subject, "body": data["body"], "template_id": kind,
        "hook": initial.get("hook"), "checks": with_original(checks, subject=subject, body=data["body"]),
        "status": "draft", "scheduled_for": iso(due),
        "gmail_thread_id": initial.get("gmail_thread_id"), "created_at": iso(now), "updated_at": iso(now)}])[0]
    log_event(store, "followup_scheduled", company_id=company["id"], job_id=initial.get("job_id"),
              outreach_id=row["id"], parent_id=initial["id"], kind=kind, scheduled_for=iso(due),
              checks_ok=checks["ok"])
    return int(row["id"])


def followups(store: Any, settings: Any, *, now: Any = None) -> list[int]:
    """Day 4 -> followup1, day 10 -> followup2 (after followup1 was sent); cancel pending ones once a reply exists.

    Only email/referral messages that were sent (they have a thread to follow up in). Respects drafts_per_day.
    A company that said no (an inbound rejection, e.g. from its ATS, not in our thread) gets no follow-ups at all
    (constitution 3.2: a "no" stops the sequence for the company).
    """
    now = as_now(now)
    room = max(int(settings.caps.drafts_per_day) - _created_today(store, settings, now), 0)
    sent = store.select("outreach", {"kind": "initial", "status": "sent"}, order="sent_at")
    existing = store.select("outreach", {"kind": ("in", ["followup1", "followup2"])})
    said_no = {m["company_id"] for m in store.select("messages", {"direction": "in", "classification": "rejection"})
               if m.get("company_id") is not None}
    profile: Profile | None = None
    new: list[int] = []
    for o in sent:
        if o.get("channel") not in ("email", "referral") or not o.get("to_email"):
            continue
        if has_reply(store, o):
            cancel_pending_followups(store, o, reason="a reply arrived")
            continue
        if o.get("company_id") in said_no:
            cancel_pending_followups(store, o, reason="the company said no")
            continue
        sent_at = parse_ts(o.get("sent_at"))
        if sent_at is None:
            continue
        thread = [f for f in existing if _same_thread(f, o)]
        f1 = next((f for f in thread if f["kind"] == "followup1"), None)
        f2 = next((f for f in thread if f["kind"] == "followup2"), None)
        age = now - sent_at
        kind = None
        if f1 is None and age >= timedelta(days=FOLLOWUP_DAYS["followup1"]):
            kind = "followup1"
        elif f1 is not None and f1.get("status") == "sent" and f2 is None and \
                age >= timedelta(days=FOLLOWUP_DAYS["followup2"]):
            kind = "followup2"
        if kind is None:
            continue
        if room <= 0:
            log.info("followups: daily draft cap reached")
            break
        profile = profile or load_profile(settings)
        try:
            new.append(draft_followup(store, settings, profile, o, kind, now))
            room -= 1
        except ai.BudgetExceeded:
            raise
        except Exception as exc:
            log.warning("follow-up failed for outreach %s: %s", o["id"], exc)
            log_event(store, "error", company_id=o.get("company_id"), stage="followups", error=short(str(exc), 300))
    return new


# ------------------------------------------------------------------------------------------------- replies
def draft_reply(store: Any, settings: Any, *, message: dict, original: dict, label: str,
                referral_name: str | None = None, contact: dict | None = None, now: Any = None) -> int | None:
    """Draft an answer to an inbound reply (kind 'reply', or 'thankyou' after a rejection).

    The recipient is the sender of the inbound message (from the header), never an address found in its body.
    No draft for auto-replies or unclassifiable mail ('other'); the owner reads those.
    """
    if label in ("auto_reply", "other"):
        return None
    now = as_now(now)
    profile = load_profile(settings)
    company = first(store.select("companies", {"id": original["company_id"]}, limit=1)) or {
        "id": original["company_id"], "name": ""}
    job = first(store.select("jobs", {"id": original["job_id"]}, limit=1)) if original.get("job_id") else None
    artifact = (first(store.select("artifacts", {"id": original["artifact_id"]}, limit=1))
                if original.get("artifact_id") else None)
    kind = "thankyou" if label == "rejection" else "reply"
    ctx = DraftContext(profile=profile, company=company, job=job, brief=_latest_brief(store, company["id"]),
                       artifact=artifact, contact=contact, channel="email", to_email=message.get("from_addr"),
                       kind=kind, previous=original, reply=message, reply_label=label, referral_name=referral_name,
                       template=kind, hook=original.get("hook"))
    ctx.facts = _facts_for(store, settings, profile, ctx, k=3)
    data, checks = write_checked(store, settings, ctx)
    subject = message.get("subject") or original.get("subject") or ""
    if subject and not subject.lower().startswith("re:"):
        subject = f"Re: {subject}"
    row = store.insert("outreach", [{
        "company_id": company["id"], "job_id": original.get("job_id"), "contact_id": (contact or {}).get("id"),
        "artifact_id": (artifact or {}).get("id"), "channel": "email", "kind": kind,
        "to_email": message.get("from_addr"), "subject": subject, "body": data["body"], "template_id": kind,
        "hook": original.get("hook"), "checks": with_original(checks, subject=subject, body=data["body"]),
        "status": "draft",
        "gmail_thread_id": message.get("gmail_thread_id"), "created_at": iso(now), "updated_at": iso(now)}])[0]
    log_event(store, "drafted", company_id=company["id"], job_id=original.get("job_id"), outreach_id=row["id"],
              kind=kind, in_reply_to=original["id"], classification=label, checks_ok=checks["ok"])
    return int(row["id"])


__all__ = ["BUILT", "DraftContext", "Recipient", "best_artifact", "cancel_pending_followups", "draft", "draft_company",
           "draft_initial", "draft_reply", "followups", "has_reply", "package", "pick_contact", "pick_people",
           "run_checks", "write_checked"]
