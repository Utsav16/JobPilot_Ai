"""Is this job real? `check_job(store, settings, job_id, *, http=None, search=None, now=None) -> dict` (CONTRACTS §14).

Signals (`verifications.signals = [{"signal","value","weight","evidence_url"}]`, weights in `verify.signals.W`):
- the posting: on the company's own ATS board (listed in the owner's sources, or a token naming the company) or
  careers domain; posting age and reposts from `jobs` (ghost-job risk past 45 days); salary sanity; scam phrases
  (hard: fees/deposits/equipment, crypto, Telegram/WhatsApp-only, personal-email "HR", no interview, ID/bank
  requests); recruiter email domain; vague duties; instructions aimed at AI checkers (flagged, never followed);
- the company: domain exists and has MX (DNS-over-HTTPS), domain age (RDAP), site reachable (robots-respecting),
  independent presence in search results, news red flags (layoffs, hiring freeze, fraud), funding known;
- an LLM red-flag pass over the public post (`task="verify"`), which can only lower trust, with quotes checked.
Verdict and score: `verify.scoring`. The `verifications` row is upserted (one per job); events `verified` (verdict
verified or unknown) or `flagged` (suspicious or scam). `caps.verifications_per_day` is enforced (CapReached).
Company-level checks are reused from a verification of the same company in the last 7 days, so 30 jobs at one
company cost one DNS/RDAP/site/search round. Verification only reads: it never contacts anyone.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any

from .. import events
from ..ai.support import as_now, first, iso, parse_ts
from ..collect.normalize import guess_domain
from ..research.fetch import Fetcher, open_client
from ..search import FakeSearch, SearchCapReached, SearchError, get_client
from ..search import web as search_web
from ..search.limits import CapReached, events_today, require
from ..search.net import Api, host_of, is_linkedin, throttle_for
from .ats import curated_boards, is_ats_host, token_matches
from .domain import lookup_dns, normalize_domain, rdap_age, site_check
from .llm import red_flags
from .phrases import injection_hits
from .scoring import HARD_SIGNALS, decide, explain
from .phrases import registrable
from .signals import (NOT_INDEPENDENT, W, age_weight_days, ats_signal, description_signal, domain_age_weight,
                      find_copies,
                      funding_signal, has_company_email, injection_signal, phrase_signals, posting_age_signal,
                      presence_signals, presence_weight, recruiter_signal, reposts_signal, salary_signal, sig)

log = logging.getLogger(__name__)

COMPANY_SIGNALS = ("domain_resolves", "domain_mx", "domain_age_days", "site_reachable", "search_presence",
                   "news_red_flags", "funding_known")
REUSE_DAYS = 7


def _company(store: Any, job: dict) -> dict:
    if job.get("company_id"):
        row = first(store.select("companies", {"id": job["company_id"]}, limit=1))
        if row:
            return row
    return {"id": job.get("company_id"), "name": job.get("company_name")}


# Hosts that carry other people's job posts, newsletters or forms. A domain guessed from a post hosted there (Dec 2026
# data: two companies were stored as deel.com and careerpuck.com) is the platform's, not the employer's.
PLATFORM_DOMAINS = NOT_INDEPENDENT + (
    "deel.com", "careerpuck.com", "substack.com", "medium.com", "notion.site", "notion.so", "google.com",
    "typeform.com", "tally.so", "airtable.com", "jotform.com", "lu.ma", "beehiiv.com", "wordpress.com",
    "blogspot.com", "wixsite.com", "webflow.io", "carrd.co", "gem.com", "dover.com", "rippling.com", "gitlab.com",
    "remote.com", "oysterhr.com", "pinpointhq.com", "teamtailor.com", "recruitee.com", "breezy.hr")


def is_platform_domain(domain: str | None, company_name: str | None) -> bool:
    """A job-hosting / publishing platform's domain that does not name the company (notion.so stays Notion's)."""
    d = registrable(domain or "")
    if not d or not any(d == h or d.endswith("." + h) for h in PLATFORM_DOMAINS):
        return False
    return not token_matches(d.split(".")[0], company_name)


def company_domain(company: dict, job: dict) -> tuple[str | None, bool]:
    """(domain, known): companies.domain / website (known=True), else the job URL's host when it is not a job board
    (known=False: it identifies the site hosting the post, so it is checked but never counts as the company's own
    careers site or email domain, which would be circular). A stored domain that is a job-hosting or publishing
    platform (`PLATFORM_DOMAINS`) is ignored unless it names the company."""
    for value in (company.get("domain"), company.get("website")):
        d = normalize_domain(value)
        if d and not is_platform_domain(d, company.get("name")):
            return d, True
    host = host_of(job.get("url"))
    if host and not is_ats_host(host) and not is_linkedin(host):
        d = normalize_domain(guess_domain(job.get("url")))
        if d and not is_platform_domain(d, company.get("name")):
            return d, False
    return None, False


def _recent_company_signals(store: Any, company_id: int | None, now: datetime) -> dict[str, dict]:
    """Company-level signals from this company's verifications of the last REUSE_DAYS days (newest first)."""
    if not company_id:
        return {}
    rows = []
    for r in store.select("verifications", {"company_id": company_id}):
        ts = parse_ts(r.get("checked_at"))
        if ts is not None and timedelta(0) <= now - ts <= timedelta(days=REUSE_DAYS):
            rows.append((ts, r))
    out: dict[str, dict] = {}
    for _, r in sorted(rows, key=lambda x: x[0], reverse=True):
        for s in r.get("signals") or []:
            if isinstance(s, dict) and s.get("signal") in COMPANY_SIGNALS and s["signal"] not in out:
                out[s["signal"]] = dict(s)
    return out


def _search_query(name: str, domain: str | None) -> str:
    distinctive = len(name.split()) >= 2 or len(name) >= 8
    return f'"{name}"' if distinctive or not domain else f'"{name}" {domain}'


def check_job(store: Any, settings: Any, job_id: int, *, http: Any = None, search: Any = None,
              now: Any = None) -> dict:
    """Verify one job; upserts its `verifications` row and returns it plus a one-sentence `summary`.

    `http`: an httpx.Client (tests pass a MockTransport client); None -> the synthetic offline web when the LLM is
    fake, else a real client. `search`: a SearchClient; None -> `search.get_client(settings)` (FakeSearch or nothing
    when offline). Raises ValueError for an unknown job, CapReached past `caps.verifications_per_day`, and
    ai.BudgetExceeded when the daily LLM budget is spent (a hard limit).
    """
    now_dt = as_now(now)
    job = first(store.select("jobs", {"id": int(job_id)}, limit=1))
    if job is None:
        raise ValueError(f"job {job_id} not found; pass an id from the jobs table")
    require(store, settings, "verifications_per_day", events_today(store, settings, ("verified", "flagged")))
    company = _company(store, job)
    name = str(company.get("name") or job.get("company_name") or "").strip()
    domain, known = company_domain(company, job)
    own = domain if known else None
    url = job.get("url") or None
    text = f"{job.get('title') or ''}\n{job.get('description') or ''}"

    ats, match = ats_signal(job, name, own, curated_boards(store, settings))
    signals: list[dict] = [ats]
    copies = find_copies(store, job)
    signals += [s for s in (posting_age_signal(job, copies, now_dt), reposts_signal(len(copies), url),
                            salary_signal(job)) if s]
    official = match is not None or has_company_email(text, own)
    signals += phrase_signals(text, official_channel=official, curated_board=match == "curated", evidence_url=url)
    injected = injection_hits(text)
    signals += [s for s in (recruiter_signal(text, own, url, name), description_signal(job),
                            injection_signal(injected, url)) if s]

    reused = _recent_company_signals(store, company.get("id"), now_dt)
    not_checked: list[str] = []
    with open_client(settings, http) as (client, offline):
        api = Api(client, settings.user_agent, throttle=throttle_for(offline))
        if domain:
            signals += _domain_signals(api, Fetcher(client, settings.user_agent, throttle=throttle_for(offline)),
                                       company, domain, reused, now_dt, not_checked)
        else:
            not_checked.append("company domain unknown: no DNS, RDAP or site check")
        if search is None:
            search = ((FakeSearch() if settings.search.provider == "fake" else None) if offline
                      else get_client(settings, http=client))
        signals += _search_signals(store, settings, search, company, job, name, domain, reused, not_checked)
    local_funding = funding_signal(company)
    if local_funding and not any(s["signal"] == "funding_known" for s in signals):
        signals.append(local_funding)

    hard = [s["signal"] for s in signals if s["signal"] in HARD_SIGNALS]
    if hard:
        not_checked.append("LLM red flags: skipped, a hard scam sign was found")
    elif injected:
        not_checked.append("LLM red flags: skipped, the post contains instructions aimed at AI checkers")
    elif (job.get("description") or "").strip():
        signals.append(red_flags(store, settings, job, name, domain, text))

    verdict, score = decide(signals)
    summary = explain(signals, verdict)
    row = store.upsert("verifications", [{"job_id": job["id"], "company_id": company.get("id"), "verdict": verdict,
                                          "score": score, "signals": signals, "checked_at": iso(now_dt)}])[0]
    used = sorted(k for k in reused if any(s["signal"] == k for s in signals))
    events.log(store, "verified" if verdict in ("verified", "unknown") else "flagged", company_id=company.get("id"),
               job_id=job["id"], verification_id=row.get("id"), verdict=verdict, score=score, summary=summary,
               hard=hard, not_checked=not_checked, reused=used)
    if injected:
        events.log(store, "note", company_id=company.get("id"), job_id=job["id"], kind="prompt_injection_warning",
                   stage="verify", url=url, signals=injected[:3])
    log.info("verify job %s (%s): %s %.2f", job["id"], name, verdict, score)
    return {**row, "summary": summary}


def _domain_signals(api: Api, fetcher: Fetcher, company: dict, domain: str, reused: dict[str, dict],
                    now: datetime, not_checked: list[str]) -> list[dict]:
    out: list[dict] = []
    if "domain_resolves" in reused or "domain_mx" in reused:
        out += [reused[k] for k in ("domain_resolves", "domain_mx") if k in reused]
    else:
        dns = lookup_dns(api, domain, {})
        if dns.resolves is None and dns.mx is None:
            not_checked.append("DNS lookup failed")
        if dns.resolves is not None:
            out.append(sig("domain_resolves", dns.resolves, W["resolves"] if dns.resolves else W["nxdomain"],
                           dns.a_url))
        if dns.mx is not None and dns.resolves is not False:
            out.append(sig("domain_mx", dns.mx, W["mx"] if dns.mx else W["no_mx"], dns.mx_url))
    if "domain_age_days" in reused:
        out.append(reused["domain_age_days"])
    else:
        days, _, rdap_url = rdap_age(api, domain, now)
        if days is None:
            not_checked.append("RDAP has no registration date")
        else:
            out.append(sig("domain_age_days", days, domain_age_weight(days), rdap_url))
    if "site_reachable" in reused:
        out.append(reused["site_reachable"])
    else:
        website = str(company.get("website") or "").strip()
        home = website if website.startswith(("http://", "https://")) else f"https://{domain}/"
        ok, where = site_check(fetcher, home)
        if ok is None:
            not_checked.append("site not checked (refused host)")
        else:
            out.append(sig("site_reachable", ok, W["site_ok"] if ok else W["site_down"], where or home))
    return out


def _search_signals(store: Any, settings: Any, client: Any, company: dict, job: dict, name: str, domain: str | None,
                    reused: dict[str, dict], not_checked: list[str]) -> list[dict]:
    if "search_presence" in reused:
        return [reused[k] for k in ("search_presence", "news_red_flags", "funding_known") if k in reused]
    if client is None:
        not_checked.append("search not configured")
        return []
    if not name:
        not_checked.append("no company name to search for")
        return []
    try:
        results = search_web(store, settings, _search_query(name, domain), count=10, client=client,
                             company_id=company.get("id"), job_id=job.get("id"))
    except SearchCapReached:
        not_checked.append("search: daily cap reached")
        return []
    except SearchError as exc:
        not_checked.append(f"search failed: {exc}")
        return []
    return presence_signals(results, name, domain)


def assess(case: dict, *, now: Any = None) -> dict:
    """Score an eval-style case without network or store (brain/evals/verify_job.jsonl `input`).

    `case = {"job": {"title","url","posted_days_ago","description","reposts"}, "company": {"name","domain"},
    "signals": {"ats_official","mx_present","domain_age_days","search_mentions","news","recruiter_email"}}`.
    Returns {"verdict","score","signals","summary","injection"}; the same weights and rules as `check_job`.
    """
    now_dt = as_now(now)
    job_in, company, given = case.get("job") or {}, case.get("company") or {}, case.get("signals") or {}
    name = str(company.get("name") or "")
    domain = normalize_domain(company.get("domain"))
    url = job_in.get("url") or None
    job = {"title": job_in.get("title"), "url": url, "description": job_in.get("description") or "",
           "comp": job_in.get("comp")}
    recruiter = given.get("recruiter_email")
    text = f"{job['title'] or ''}\n{job['description']}" + (f"\nRecruiter email: {recruiter}" if recruiter else "")
    signals: list[dict] = []
    if "ats_official" in given:
        official = bool(given["ats_official"])
        signals.append(sig("ats_official", "the company's own job board" if official else False,
                           W["ats_curated"] if official else W["ats_none"], url))
        match = "curated" if official else None
    else:
        ats, match = ats_signal(job, name, domain, {})
        signals.append(ats)
    if job_in.get("posted_days_ago") is not None:
        days = int(job_in["posted_days_ago"])
        signals.append(sig("posting_age_days", days, age_weight_days(days), url))
    signals.append(reposts_signal(int(job_in.get("reposts") or 0), url))
    signals += [s for s in (salary_signal(job),) if s]
    signals += phrase_signals(text, official_channel=match is not None or has_company_email(text, domain),
                              curated_board=False, evidence_url=url)
    injected = injection_hits(text)
    signals += [s for s in (recruiter_signal(text, domain, url, name), description_signal(job),
                            injection_signal(injected, url)) if s]
    if given.get("mx_present") is not None:
        mx = bool(given["mx_present"])
        if mx:
            signals.append(sig("domain_resolves", True, W["resolves"]))
        signals.append(sig("domain_mx", mx, W["mx"] if mx else W["no_mx"]))
    if given.get("domain_age_days") is not None:
        days = int(given["domain_age_days"])
        signals.append(sig("domain_age_days", days, domain_age_weight(days)))
    if given.get("search_mentions") is not None:
        n = int(given["search_mentions"])
        signals.append(sig("search_presence", n, presence_weight(n)))
    news = [{"title": str(t), "url": "", "snippet": ""} for t in given.get("news") or []]
    signals += [s for s in presence_signals(news, name, domain) if s["signal"] != "search_presence"]
    verdict, score = decide(signals)
    return {"verdict": verdict, "score": score, "signals": signals, "summary": explain(signals, verdict),
            "injection": injected}


__all__ = ["COMPANY_SIGNALS", "PLATFORM_DOMAINS", "CapReached", "assess", "check_job", "company_domain", "decide",
           "explain", "is_platform_domain"]
