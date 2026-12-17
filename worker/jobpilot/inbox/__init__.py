"""Inbox sync (CONTRACTS §4 signature, §15 v2 behaviour): `sync(store, settings, *, gmail=None, now=None) -> dict`.

Reads only job mail, through narrow Gmail queries (see `inbox.rules`): replies from people we emailed, ATS senders,
job-alert senders, the domains of companies in the pipeline, and a few job keywords in subjects, each bounded by
`newer_than:`. Every returned message is checked again; anything else is ignored and never stored.

Replies to our outreach (same Gmail thread, or a new thread from an address we emailed) keep the v1 flow:
a `messages` row, `task="classify_reply"` (after the v2 rules for auto-replies, offers, rejections, assessments,
interview invites and calendar mail), follow-ups cancelled, a reply draft for the owner to approve, referral
contacts only on the company's own domain, a `replied` event, bandit arms recomputed.

Other job mail: rules first, else `task="classify_email"` (schema; the email is untrusted). The `messages` row gets
`classification`, `extracted` (company, job title, interview time, next step, links, postings; only URLs that
appear in the email) and `job_id`. Then:
  * interview_invite -> stage interviewing, rejection -> rejected (and the company's follow-ups stop), offer -> offer;
  * job_alert -> new `jobs` rows (`source_kind='email_alert'`), screened at once; LinkedIn links stay data;
  * recruiter -> company + job + opportunity (`discovered`) + a verified contact (they wrote to the owner);
  * verification_code -> stored without its content and never acted on;
  * an email with instruction-like text (prompt injection) keeps its label for the owner but moves nothing.
Every message logs `inbox_classified`. Returns counts, including `label_<classification>` for every label seen.
Logs carry ids and labels only, never message text.
"""
from __future__ import annotations

import logging
from collections import Counter
from email.utils import parseaddr, parsedate_to_datetime
from typing import Any

from .. import ai, outreach
from ..ai.support import as_now, chunked, first, iso, log_event, parse_ts
from ..ai.textutil import emails, short, site_key, url_key, urls
from ..apply.common import event
from ..gmail import GmailAuthError, GmailError
from ..learn import bandit
from ..rag.profile import load_profile
from . import rules
from .rules import injection_signals
from .actions import (cancel_company_followups, company_domains, jobs_from_alert, link_company, link_opportunity,
                      move_stage, pipeline_companies, recruiter_job, screen_new)
from .alerts import AlertJob, fallback_id, job_link, parse_alert
from .prompts import (CLASSIFY_EMAIL_PROMPT_VERSION, CLASSIFY_EMAIL_SCHEMA, CLASSIFY_EMAIL_SYSTEM,
                      CLASSIFY_PROMPT_VERSION, CLASSIFY_SCHEMA, CLASSIFY_SYSTEM, build_email_prompt, build_prompt)

log = logging.getLogger(__name__)

QUERY = f"in:inbox newer_than:{rules.REPLY_DAYS}d"     # v1 name: the replies window
MAX_LIST = 50          # ids per query
MAX_NEW = 150          # new messages handled per sync (oldest first; the rest wait for the next sync)
MAX_LLM = 40           # classify_email calls per sync (the daily LLM budget still applies)
DRAFTABLE = frozenset({"interested", "not_now", "referral", "rejection", "interview_invite", "scheduling",
                       "assessment", "offer"})
NEEDS_OWNER = frozenset({"interested", "not_now", "referral", "rejection", "interview_invite", "assessment", "offer",
                         "scheduling", "recruiter"})
CODE_PLACEHOLDER = "(verification code email: content not stored, never used)"


def _received(msg: dict, now: Any) -> str:
    """ISO receive time: the contract's ISO `date` (GmailClient), an RFC 2822 date, else now."""
    value = msg.get("date") or ""
    parsed = parse_ts(value)
    if parsed is not None:
        return iso(parsed)
    try:
        return iso(parsedate_to_datetime(value))
    except (TypeError, ValueError, IndexError):
        return iso(as_now(now))


def _threads(store: Any) -> dict[str, dict]:
    """gmail_thread_id -> the outreach row of that conversation (the initial message when there is one)."""
    out: dict[str, dict] = {}
    for o in store.select("outreach", {"status": "sent", "gmail_thread_id": ("not_null", True)}, order="id"):
        tid = o["gmail_thread_id"]
        if tid not in out or (o.get("kind") == "initial" and out[tid].get("kind") != "initial"):
            out[tid] = o
    return out


def _by_recipient(store: Any) -> dict[str, dict]:
    """address -> the latest sent outreach to it (a reply that started a new thread still belongs to it)."""
    out: dict[str, dict] = {}
    for o in store.select("outreach", {"status": "sent"}, order="id"):
        addr = rules.address(o.get("to_email"))
        if addr:
            out[addr] = o
    return out


def _company_site(company: dict) -> str:
    return site_key(company.get("domain") or company.get("website") or "")


def _sender_contact(store: Any, company: dict, original: dict, name: str, addr: str, *,
                    create: bool = True) -> dict | None:
    """The contact who replied (existing one, else a new 'reply' contact: they wrote to the owner, so verified).

    `create=False` only links an existing contact: automatic mail (bounces from mailer-daemon, ticket receipts from
    a shared inbox) and suspected injection mail never become verified contacts."""
    if not addr:
        return None
    found = first(store.select("contacts", {"company_id": company["id"], "email": addr}, limit=1))
    if found:
        return found
    if original.get("contact_id"):
        linked = first(store.select("contacts", {"id": original["contact_id"]}, limit=1))
        if linked and (linked.get("email") or "").lower() == addr:
            return linked
    if not create:
        return None
    return store.upsert("contacts", [{"company_id": company["id"], "name": name or None, "email": addr,
                                      "source": "reply", "email_status": "verified", "email_source": "reply",
                                      "notes": f"Replied to outreach #{original['id']}"}])[0]


def _referral_contact(store: Any, company: dict, data: dict, sender: str) -> dict | None:
    """Referred person -> contact, only for addresses on the company's own domain; not verified until checked."""
    email = (data.get("referral_email") or "").strip().lower()
    if not email or email == sender or email not in emails(email):
        return None
    site = _company_site(company)
    if not site or site_key(email.split("@", 1)[1]) != site:
        log.info("referral address not on the company domain; not added as a contact")
        return None
    return store.upsert("contacts", [{"company_id": company["id"], "name": data.get("referral_name") or None,
                                      "email": email, "source": "referral", "email_source": "referral",
                                      "email_status": "unknown",
                                      "notes": "Referred in a reply; check before writing to them."}])[0]


def _source_of(addr: str, subject: str, *, emailed: set[str], domains: set[str]) -> str | None:
    """Why a message counts as job mail (the same rules as the queries), or None."""
    if addr in emailed:
        return "contact"
    if rules.is_alert_sender(addr):
        return "alerts"
    if rules.is_ats_sender(addr):
        return "ats"
    if rules.domain_of(addr) in domains:
        return "companies"
    if rules.JOB_SUBJECT.search(subject or ""):
        return "keywords"
    return None


def _in_body(url: Any, body_urls: list[str]) -> str | None:
    """The email's own version of a URL the model returned (None when the email does not contain it)."""
    if not isinstance(url, str) or not url:
        return None
    key = url_key(url)
    return next((u for u in body_urls if url_key(u) == key), None)


def _extracted(data: dict | None, body: str) -> dict[str, Any]:
    """Model extraction kept only where the email backs it (links and postings must appear in the email)."""
    data = data or {}
    body_urls = urls(body)
    when = parse_ts(data.get("interview_at")) if data.get("interview_at") else None
    jobs = []
    for j in data.get("jobs") or []:
        url = _in_body(j.get("url"), body_urls)
        if url and str(j.get("title") or "").strip() and str(j.get("company") or "").strip():
            jobs.append({"title": short(j["title"], 150), "company": short(j["company"], 120), "url": url,
                         "location": j.get("location")})
    return {"summary": short(data.get("summary") or "", 300) or None, "company": data.get("company"),
            "job_title": data.get("job_title"), "job_url": _in_body(data.get("job_url"), body_urls),
            "location": data.get("location"), "interview_at": iso(when) if when else None,
            "next_step": data.get("next_step"),
            "links": [u for u in (_in_body(x, body_urls) for x in data.get("links") or []) if u][:10],
            "jobs": jobs[:25], "confidence": data.get("confidence")}


def _postings_from_model(extracted: dict) -> list[AlertJob]:
    out = []
    for j in extracted.get("jobs") or []:
        link = job_link(j["url"])
        url, ext, source = link if link else (j["url"], fallback_id(j["company"], j["title"], j["url"]), "email")
        out.append(AlertJob(title=j["title"], company=j["company"], location=j.get("location"), url=url,
                            external_id=ext, source=source))
    return out


class _Run:
    """One sync: shared state and counters."""

    def __init__(self, store: Any, settings: Any, now: Any) -> None:
        self.store = store
        self.settings = settings
        self.now = now
        self.labels: Counter[str] = Counter()
        self.summary: dict[str, Any] = {"listed": 0, "new": 0, "ignored": 0, "drafts": 0, "cancelled": 0,
                                        "queries": 0, "jobs_created": 0, "opportunities_created": 0,
                                        "stage_moves": 0, "llm_calls": 0, "deferred": 0}
        self.replied = False
        self.companies = pipeline_companies(store)

    # -- replies to our outreach (v1 flow + v2 rules and stage moves)
    def reply(self, msg: dict, original: dict, name: str, addr: str) -> None:
        store, settings = self.store, self.settings
        company = first(store.select("companies", {"id": original["company_id"]}, limit=1)) or {
            "id": original["company_id"], "name": ""}
        mid = msg.get("id")
        body = msg.get("body") or ""
        rule = rules.rule_label(sender=addr, subject=msg.get("subject") or "", body=body, thread=True)
        if rule is not None:
            label, rule_name = rule
            data: dict[str, Any] = {"label": label, "confidence": 0.9, "summary": None, "referral_name": None,
                                    "referral_email": None}
        else:
            res = ai.call(store, settings, task="classify_reply", system=CLASSIFY_SYSTEM,
                          prompt=build_prompt(company=company, outreach=original, message=msg),
                          schema=CLASSIFY_SCHEMA, max_tokens=300, prompt_version=CLASSIFY_PROMPT_VERSION)
            data = res.data or {}
            label, rule_name = data.get("label", "other"), None
        code = label == "verification_code"
        signals = [] if code else injection_signals(f"{msg.get('subject') or ''}\n{body}")
        contact = _sender_contact(store, company, original, name, addr,
                                  create=label not in ("auto_reply", "verification_code") and not signals)
        extracted: dict[str, Any] = {"summary": None if code else data.get("summary"), "rule": rule_name,
                                     "source": "thread", "confidence": data.get("confidence")}
        if signals:
            extracted["injection_suspected"] = True
        kept_subject, kept_body, kept_snippet = rules.scrub_codes(msg.get("subject"), body, msg.get("snippet"))
        row = store.upsert("messages", [{
            "outreach_id": original["id"], "company_id": original["company_id"],
            "contact_id": (contact or {}).get("id"), "direction": "in", "gmail_message_id": mid,
            "gmail_thread_id": msg.get("threadId"), "from_addr": addr or None,
            "to_addr": rules.address(msg.get("to")) or None,
            "subject": short(rules.redact_codes(msg.get("subject")) if code else kept_subject, 300),
            "snippet": CODE_PLACEHOLDER if code else short(kept_snippet or kept_body, 300),
            "body": None if code else kept_body[:20000], "received_at": _received(msg, self.now),
            "classification": label, "handled": label in ("auto_reply", "verification_code"),
            "job_id": original.get("job_id"), "extracted": extracted}])[0]
        self.summary["new"] += 1
        self.labels[label] += 1
        self.replied = True
        cancelled: list[int] = []
        if label not in ("auto_reply", "verification_code"):
            # A reply stops this person's sequence (constitution §3.2); that only ever stops mail, so it also holds
            # for a reply with instruction-like text. Everything else below is skipped for such a reply.
            cancelled = outreach.cancel_pending_followups(store, original, reason=f"reply received ({label})")
        if label == "rejection" and not signals:
            cancelled += cancel_company_followups(store, original.get("company_id"),
                                                  reason="the company said no (inbox)")
        self.summary["cancelled"] += len(cancelled)
        if signals:     # instruction-like text: the label is kept for the owner, no stage moves, no new contacts
            event(store, "note", company_id=original.get("company_id"), kind="email_injection_suspected",
                  message_id=row["id"], classification=label, signals=len(signals), source="thread")
        referral = _referral_contact(store, company, data, addr) if label == "referral" and not signals else None
        draft_id = None
        if label in DRAFTABLE:      # a draft for the owner to approve, to the sender only (never steered by the text)
            try:
                draft_id = outreach.draft_reply(store, settings, message=row, original=original, label=label,
                                                referral_name=data.get("referral_name"), contact=contact,
                                                now=self.now)
            except ai.BudgetExceeded:
                raise
            except Exception as exc:  # the reply is stored; drafting can be retried, so report and continue
                log_event(store, "error", company_id=original["company_id"], stage="inbox.reply_draft",
                          error=short(str(exc), 300))
        if draft_id:
            self.summary["drafts"] += 1
        log_event(store, "replied", company_id=original["company_id"], job_id=original.get("job_id"),
                  outreach_id=original["id"], message_id=row["id"], classification=label,
                  confidence=data.get("confidence"), reply_draft_id=draft_id, followups_cancelled=cancelled,
                  referral_contact_id=(referral or {}).get("id"),
                  **({"injection_suspected": True} if signals else {}))
        opp = link_opportunity(store, original.get("company_id"), job_id=original.get("job_id"))
        stage = None if signals else move_stage(store, opp, label, message_id=row["id"], now=self.now)
        self.summary["stage_moves"] += 1 if stage else 0
        event(store, "inbox_classified", company_id=original.get("company_id"), job_id=original.get("job_id"),
              message_id=row["id"], classification=label, source="thread", rule=rule_name,
              opportunity_id=(opp or {}).get("id"), stage=stage)
        log.info("reply %s on outreach %s classified %s", row["id"], original["id"], label)

    # -- every other job mail
    def job_mail(self, msg: dict, name: str, addr: str, source: str) -> None:
        store, settings = self.store, self.settings
        subject, body = msg.get("subject") or "", msg.get("body") or ""
        rule = rules.rule_label(sender=addr, subject=subject, body=body)
        data: dict[str, Any] | None = None
        if rule is not None:
            label, rule_name = rule
        else:
            self.summary["llm_calls"] += 1
            res = ai.call(store, settings, task="classify_email", system=CLASSIFY_EMAIL_SYSTEM,
                          prompt=build_email_prompt(message=msg, known_companies=[
                              c.get("name") or "" for c in self.companies.values()]),
                          schema=CLASSIFY_EMAIL_SCHEMA, max_tokens=900, prompt_version=CLASSIFY_EMAIL_PROMPT_VERSION)
            data = res.data or {}
            label, rule_name = data.get("label") or "other", None
        code = label == "verification_code"
        minimal = code or (label in ("newsletter", "other") and source == "keywords")
        extracted = {} if minimal else _extracted(data, body)
        extracted.update({"rule": rule_name, "source": source})
        signals = [] if code else injection_signals(f"{subject}\n{body}")
        if signals:
            extracted["injection_suspected"] = True
        company_id = None if code else link_company(store, sender=addr, sender_name=name, subject=subject,
                                                    body=body, extracted=extracted, companies=self.companies)
        rec = None
        new_jobs: list[int] = []
        if label == "job_alert":
            postings = parse_alert(body) or _postings_from_model(extracted)
            if signals:         # an alert with instruction-like text: the postings are counted, no job is created
                made: dict[str, list[Any]] = {"new": [], "seen": [], "skipped": [p.title for p in postings]}
            else:
                made = jobs_from_alert(store, postings, now=self.now)
            new_jobs = made["new"]
            screen_new(store, settings, new_jobs)
            self.summary["jobs_created"] += len(new_jobs)
            extracted["postings"] = {"found": len(postings), "new": len(new_jobs), "seen": len(made["seen"]),
                                     "not_kept": len(made["skipped"])}
        elif label == "recruiter" and not signals:
            rec = recruiter_job(store, settings, message=msg, sender=addr, sender_name=name, extracted=extracted,
                                now=self.now)
            if rec:
                company_id = rec["company_id"]
                self.summary["jobs_created"] += 1 if rec["job_created"] else 0
                self.summary["opportunities_created"] += 1 if rec["opportunity_created"] else 0
                screen_new(store, settings, [rec["job_id"]] if rec["job_created"] else [])
        opp = None if code or label == "job_alert" else link_opportunity(
            store, company_id, job_id=(rec or {}).get("job_id"), subject=subject, extracted=extracted)
        contact = first(store.select("contacts", {"email": addr}, limit=1)) if addr and not code else None
        kept_subject, kept_body, kept_snippet = rules.scrub_codes(subject, body, msg.get("snippet"))
        row = store.upsert("messages", [{
            "outreach_id": None, "company_id": company_id, "contact_id": (contact or {}).get("id"),
            "direction": "in", "gmail_message_id": msg.get("id"), "gmail_thread_id": msg.get("threadId"),
            "from_addr": addr or None, "to_addr": rules.address(msg.get("to")) or None,
            "subject": short(rules.redact_codes(subject), 300) if code else (None if minimal else
                                                                            short(kept_subject, 300)),
            "snippet": CODE_PLACEHOLDER if code else (None if minimal else short(kept_snippet or kept_body, 300)),
            "body": None if minimal else kept_body[:20000], "received_at": _received(msg, self.now),
            "classification": label, "handled": label not in NEEDS_OWNER,
            "job_id": (rec or {}).get("job_id") or (opp or {}).get("job_id"), "extracted": extracted}])[0]
        self.summary["new"] += 1
        self.labels[label] += 1
        stage = None
        if signals:      # instruction-like text: the label is kept for the owner, nothing is acted on
            event(store, "note", company_id=company_id, kind="email_injection_suspected", message_id=row["id"],
                  classification=label, signals=len(signals))
        else:
            stage = move_stage(store, opp, label, message_id=row["id"], now=self.now)
            if label == "rejection":
                self.summary["cancelled"] += len(cancel_company_followups(store, company_id,
                                                                          reason="the company said no (inbox)"))
        self.summary["stage_moves"] += 1 if stage else 0
        if label == "job_alert":
            event(store, "job_alert", message_id=row["id"], source=rules.domain_of(addr),
                  postings=extracted["postings"]["found"], new_jobs=new_jobs[:50])
        event(store, "inbox_classified", company_id=company_id, job_id=row.get("job_id"), message_id=row["id"],
              classification=label, source=source, rule=rule_name, opportunity_id=(opp or {}).get("id"),
              stage=stage, recruiter_opportunity_id=(rec or {}).get("opportunity_id"))
        log.info("inbox message %s (%s) classified %s", row["id"], source, label)


def sync(store: Any, settings: Any, *, gmail: Any = None, now: Any = None) -> dict:
    """Fetch, filter, classify and act on job mail; returns counts for the CLI/digest (see module docstring)."""
    now = as_now(now)
    run = _Run(store, settings, now)
    summary = run.summary
    owned = None
    if gmail is None:
        if not settings.gmail_configured:
            summary["skipped"] = "gmail not configured"
            return summary
        from ..gmail import GmailClient

        gmail = owned = GmailClient(settings)
    try:
        threads = _threads(store)
        if not threads:
            summary["skipped"] = "no sent outreach to match replies to (other job mail is still checked)"
        recipients = _by_recipient(store)
        domains = company_domains(run.companies)
        queries = rules.queries(emailed=sorted(recipients), company_domains=domains)
        ids: list[str] = []
        seen: set[str] = set()
        for _source, query in queries:
            for mid in gmail.list_ids(query, max_results=MAX_LIST):
                if mid not in seen:
                    seen.add(mid)
                    ids.append(mid)
        summary["queries"] = len(queries)
        summary["listed"] = len(ids)
        known: set[str] = set()
        for batch in chunked(ids, 100):
            known |= {m["gmail_message_id"] for m in store.select("messages", {"gmail_message_id": ("in", batch)})}
        fresh = [m for m in ids if m not in known]
        summary["deferred"] = max(0, len(fresh) - MAX_NEW)
        messages = []
        for mid in fresh[:MAX_NEW]:
            try:
                messages.append(gmail.get(mid))
            except GmailAuthError:
                raise
            except GmailError as exc:       # e.g. deleted since it was listed: skip it, keep the rest
                summary["errors"] = summary.get("errors", 0) + 1
                log.warning("inbox: could not read message (%s)", type(exc).__name__)
        messages.sort(key=lambda m: _received(m, now))
        profile_email = load_profile(settings, required=False).email if messages else None   # only with mail
        own = {e.lower() for e in (settings.sender_email, profile_email) if e}
        emailed = set(recipients)
        domain_set = set(domains)
        for msg in messages:
            name, addr = parseaddr(msg.get("from") or "")
            addr = addr.lower()
            if addr in own:
                continue
            original = threads.get(msg.get("threadId")) or recipients.get(addr)
            if original is not None:
                run.reply(msg, original, name, addr)
                continue
            source = _source_of(addr, msg.get("subject") or "", emailed=emailed, domains=domain_set)
            if source is None:
                summary["ignored"] += 1
                continue
            if summary["llm_calls"] >= MAX_LLM and rules.rule_label(sender=addr, subject=msg.get("subject") or "",
                                                                     body=msg.get("body") or "") is None:
                summary["deferred"] += 1
                continue
            run.job_mail(msg, name, addr, source)
        if run.replied:
            bandit.recompute(store, settings, now)
    finally:
        if owned is not None:
            owned.close()
    summary["classified"] = dict(sorted(run.labels.items()))
    summary.update({f"label_{k}": v for k, v in sorted(run.labels.items())})
    return summary


__all__ = ["QUERY", "sync"]
