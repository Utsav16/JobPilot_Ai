"""What the inbox does with a classified email (v2): link it, move stages, create jobs and opportunities.

* linking: the company from the sender's contact row, else the sender's domain, else a pipeline company named in
  the sender name / subject / body, else the company the model extracted; the job from that company's only active
  opportunity (or the one whose title the email names);
* stage moves (through `machine.set_stage`): interview_invite -> interviewing, rejection -> rejected,
  offer -> offer. Never out of a terminal stage, never back down the funnel. A rejection also cancels pending
  follow-ups to that company (constitution §3.2: a "no" stops it for the company);
* job alerts -> new `jobs` rows (`source_kind='email_alert'`, only titles the collector's family classifier keeps),
  then screened; links are stored, never opened;
* recruiter emails -> company + job + opportunity (stage `discovered`) + the recruiter as a contact whose address is
  proven (they wrote to the owner: `email_status='verified'`, `email_source='reply'`).
"""
from __future__ import annotations

import hashlib
import logging
import re
from typing import Any

from ..ai.support import as_now, first, iso
from ..ai.textutil import short, site_key, urls
from ..apply.common import TERMINAL_STAGES, event, set_stage, stage_index
from ..collect import CompanyBook
from ..collect.families import classify_title
from ..collect.normalize import company_key, content_hash, guess_domain, title_key
from .alerts import AlertJob
from .rules import ATS_DOMAINS, FREE_MAIL, JOB_ALERT_DOMAINS

log = logging.getLogger(__name__)

STAGE_FOR = {"interview_invite": "interviewing", "rejection": "rejected", "offer": "offer"}
INACTIVE = ("rejected", "closed")
_PENDING_FOLLOWUPS = ("draft", "approved")


# ------------------------------------------------------------------------------------------------- pipeline
def pipeline_companies(store: Any) -> dict[int, dict]:
    """Companies the owner is working on: opportunities, applications, sent outreach, pursued or applied jobs."""
    ids: set[int] = set()
    for o in store.select("opportunities", {"stage": ("neq", "closed")}):
        if o.get("company_id"):
            ids.add(int(o["company_id"]))
    job_ids = {a["job_id"] for a in store.select("applications") if a.get("job_id")}
    for o in store.select("outreach", {"status": "sent"}):
        if o.get("company_id"):
            ids.add(int(o["company_id"]))
    for j in store.select("jobs", {"status": ("in", ["pursuing", "applied"])}):
        if j.get("company_id"):
            ids.add(int(j["company_id"]))
    if job_ids:
        for j in store.select("jobs", {"id": ("in", sorted(job_ids))}):
            if j.get("company_id"):
                ids.add(int(j["company_id"]))
    if not ids:
        return {}
    return {c["id"]: c for c in store.select("companies", {"id": ("in", sorted(ids))})}


def company_domains(companies: dict[int, dict]) -> list[str]:
    """Own domains of pipeline companies (no free-mail, ATS or job-board domains)."""
    out = []
    for c in companies.values():
        d = site_key(c.get("domain") or c.get("website") or "")
        if d and d not in FREE_MAIL and d not in ATS_DOMAINS and d not in JOB_ALERT_DOMAINS:
            out.append(d)
    return sorted(set(out))


def _named(text: str, companies: dict[int, dict]) -> int | None:
    """The one pipeline company whose name appears in `text` (longest name wins; ambiguous -> None)."""
    norm = f" {company_key(text)} "
    hits = []
    for c in companies.values():
        key = company_key(c.get("name"))
        if len(key) >= 3 and f" {key} " in norm:
            hits.append((len(key), c["id"]))
    if not hits:
        return None
    hits.sort(reverse=True)
    if len(hits) > 1 and hits[0][0] == hits[1][0]:
        return None
    return hits[0][1]


def link_company(store: Any, *, sender: str, sender_name: str, subject: str, body: str, extracted: dict,
                 companies: dict[int, dict]) -> int | None:
    """Company id for an email (see module docstring), or None."""
    contact = first(store.select("contacts", {"email": sender}, limit=1)) if sender else None
    if contact and contact.get("company_id"):
        return int(contact["company_id"])
    domain = site_key(sender.rsplit("@", 1)[-1]) if "@" in sender else ""
    if domain and domain not in FREE_MAIL and domain not in ATS_DOMAINS:
        for c in store.select("companies", {"domain": ("ilike", f"%{domain}")}):
            if site_key(c.get("domain") or "") == domain:
                return int(c["id"])
    named = _named(f"{sender_name}\n{subject}\n{body[:3000]}", companies)
    if named is not None:
        return named
    name = (extracted or {}).get("company")
    if name:
        key = company_key(name)
        for c in companies.values():
            if company_key(c.get("name")) == key:
                return int(c["id"])
    return None


def link_opportunity(store: Any, company_id: int | None, *, job_id: int | None = None, subject: str = "",
                     extracted: dict | None = None) -> dict | None:
    """The opportunity an email is about: by job, else the company's only active one, else the one it names."""
    if job_id is not None:
        opp = first(store.select("opportunities", {"job_id": job_id}, limit=1))
        if opp:
            return opp
    if company_id is None:
        return None
    active = [o for o in store.select("opportunities", {"company_id": company_id}, order="id")
              if o.get("stage") not in INACTIVE]
    if len(active) == 1:
        return active[0]
    if not active:
        return None
    wanted = title_key(((extracted or {}).get("job_title") or "") + " " + subject)
    for o in active:
        job = first(store.select("jobs", {"id": o["job_id"]}, limit=1)) or {}
        key = title_key(job.get("title"))
        if key and key in wanted:
            return o
    return None


def move_stage(store: Any, opp: dict | None, label: str, *, message_id: int, now: Any) -> str | None:
    """Apply the label's stage move; returns the new stage, or None when nothing moved."""
    target = STAGE_FOR.get(label)
    if opp is None or target is None:
        return None
    current = opp.get("stage")
    if current in TERMINAL_STAGES or current == target:
        return None
    if target in ("interviewing", "offer") and stage_index(current) >= stage_index(target):
        return None
    try:
        set_stage(store, int(opp["id"]), target, reason=f"inbox: {label} (message {message_id})", now=now)
    except (ValueError, RuntimeError, LookupError) as exc:     # refused or concurrent move: reported, not fatal
        event(store, "error", company_id=opp.get("company_id"), job_id=opp.get("job_id"), stage="inbox.stage",
              opportunity_id=opp["id"], error=short(str(exc), 200))
        return None
    return target


def cancel_company_followups(store: Any, company_id: int | None, *, reason: str) -> list[int]:
    """Cancel draft/approved follow-ups to a company (a 'no' stops the sequence for the company)."""
    if company_id is None:
        return []
    rows = store.select("outreach", {"company_id": company_id, "kind": ("in", ["followup1", "followup2"]),
                                     "status": ("in", list(_PENDING_FOLLOWUPS))})
    ids = [r["id"] for r in rows]
    for oid in ids:
        store.update("outreach", {"id": oid}, {"status": "cancelled", "error": short(reason, 200)})
    if ids:
        event(store, "note", company_id=company_id, kind="followups_cancelled", outreach_ids=ids, reason=reason)
    return ids


# ------------------------------------------------------------------------------------------------- new jobs
def _job_row(*, source_token: str, external_id: str, company_id: int, company: str, title: str, url: str,
             location: str | None, description: str, family: str, now: str) -> dict[str, Any]:
    return {"source_kind": "email_alert", "source_token": source_token, "external_id": external_id,
            "company_id": company_id, "company_name": company, "title": title, "url": url,
            "location_text": location, "remote_flag": True if location and re.search(r"remote", location, re.I)
            else None, "first_seen_at": now, "last_seen_at": now, "description": description, "family": family,
            "status": "new", "content_hash": content_hash(company, title, description)}


def _duplicate(store: Any, company_id: int, title: str) -> dict | None:
    """An open job of the same company with the same title (e.g. already collected from its ATS board)."""
    key = title_key(title)
    for j in store.select("jobs", {"company_id": company_id, "status": ("neq", "closed")}):
        if title_key(j.get("title")) == key:
            return j
    return None


def jobs_from_alert(store: Any, postings: list[AlertJob], *, now: Any) -> dict[str, list[int]]:
    """Create jobs for new postings; {"new": [...], "seen": [...], "skipped": [...titles not kept...]}."""
    stamp = iso(as_now(now))
    book = CompanyBook(store)
    out: dict[str, list[Any]] = {"new": [], "seen": [], "skipped": []}
    for p in postings:
        cls = classify_title(p.title, company=p.company)
        if not cls.keep:
            out["skipped"].append(p.title)
            continue
        existing = first(store.select("jobs", {"source_kind": "email_alert", "external_id": p.external_id}, limit=1))
        if existing:
            store.update("jobs", {"id": existing["id"]}, {"last_seen_at": stamp})
            out["seen"].append(existing["id"])
            continue
        cid = book.ensure(p.company, url=p.url if guess_domain(p.url) else None)
        dup = _duplicate(store, cid, p.title)
        if dup:
            out["seen"].append(dup["id"])
            continue
        row = store.upsert("jobs", [_job_row(source_token=p.source, external_id=p.external_id, company_id=cid,
                                             company=p.company, title=p.title, url=p.url, location=p.location,
                                             description="", family=cls.family or "other", now=stamp)])[0]
        out["new"].append(row["id"])
    return out


def screen_new(store: Any, settings: Any, job_ids: list[int]) -> dict[str, Any] | None:
    """Screen freshly created jobs (core's screener); a screening problem is logged, the jobs stay `new`."""
    if not job_ids:
        return None
    from .. import screen

    try:
        return screen.run(store, settings, job_ids=job_ids)
    except (ValueError, KeyError, OSError, RuntimeError) as exc:
        event(store, "error", stage="inbox.screen", job_ids=job_ids[:50], error=short(str(exc), 200))
        return None


def _company_url(sender: str, company: str) -> str | None:
    """The sender's domain as the company website when the domain clearly belongs to the company."""
    domain = site_key(sender.rsplit("@", 1)[-1]) if "@" in sender else ""
    if not domain or domain in FREE_MAIL or domain in ATS_DOMAINS or domain in JOB_ALERT_DOMAINS:
        return None
    label = domain.split(".")[0]
    return f"https://{domain}" if len(label) >= 3 and label in company_key(company).replace(" ", "") else None


def recruiter_job(store: Any, settings: Any, *, message: dict, sender: str, sender_name: str, extracted: dict,
                  now: Any) -> dict[str, Any] | None:
    """Company + job + opportunity + contact for a recruiter email; None when company or title is unknown."""
    company = " ".join(str(extracted.get("company") or "").split())[:120]
    title = " ".join(str(extracted.get("job_title") or "").split())[:150]
    if len(company) < 2 or len(title) < 3:
        return None
    stamp = iso(as_now(now))
    body = message.get("body") or ""
    job_url = extracted.get("job_url") if extracted.get("job_url") in urls(body) else None
    cid = CompanyBook(store).ensure(company, url=_company_url(sender, company))
    digest = hashlib.sha1(f"{company_key(company)}|{title_key(title)}".encode()).hexdigest()[:16]
    external_id = f"recruiter:{digest}"
    job = first(store.select("jobs", {"source_kind": "email_alert", "external_id": external_id}, limit=1)) \
        or _duplicate(store, cid, title)
    created = False
    if job is None:
        cls = classify_title(title, company=company, text=body[:2000])
        url = job_url or f"https://mail.google.com/mail/u/0/#all/{message.get('threadId') or message.get('id')}"
        job = store.upsert("jobs", [_job_row(source_token="recruiter", external_id=external_id, company_id=cid,
                                             company=company, title=title, url=url,
                                             location=extracted.get("location"), description=body[:5000],
                                             family=cls.family or "other", now=stamp)])[0]
        created = True
    opp = first(store.select("opportunities", {"job_id": job["id"]}, limit=1))
    new_opp = False
    if opp is None:
        opp = store.upsert("opportunities", [{"job_id": job["id"], "company_id": cid, "stage": "discovered",
                                              "stage_updated_at": stamp, "priority": 0.0, "next_action": "verify",
                                              "package": {}, "created_at": stamp, "updated_at": stamp}])[0]
        new_opp = True
        event(store, "stage_changed", company_id=cid, job_id=job["id"], opportunity_id=opp["id"],
              reason="recruiter email", **{"from": None, "to": "discovered"})
    contact = first(store.select("contacts", {"company_id": cid, "email": sender}, limit=1))
    if contact is None and sender:
        contact = store.upsert("contacts", [{"company_id": cid, "name": sender_name or None, "email": sender,
                                             "role": "Recruiter", "source": "reply", "email_status": "verified",
                                             "email_source": "reply",
                                             "notes": "Wrote to the owner about a role (inbox)."}])[0]
    return {"job_id": job["id"], "opportunity_id": opp["id"], "contact_id": (contact or {}).get("id"),
            "company_id": cid, "job_created": created, "opportunity_created": new_opp}


__all__ = ["STAGE_FOR", "cancel_company_followups", "company_domains", "jobs_from_alert", "link_company",
           "link_opportunity", "move_stage", "pipeline_companies", "recruiter_job", "screen_new"]
