"""Verification signals that need no network: `{"signal","value","weight","evidence_url"}` (CONTRACTS §14).

A weight is the signal's contribution to trust (positive = looks real, negative = doubt). Hard scam signals carry
`HARD_WEIGHT` and decide the verdict on their own (see `verify.scoring`). Weights live here, in one table, so the
verdict is explainable and the eval cases (brain/evals/verify_job.jsonl) pin them.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Iterable

from ..ai.support import parse_ts
from ..ai.textutil import content_tokens, emails, short, site_key, urls, word_count
from ..collect.models import ATS_KINDS
from ..collect.normalize import company_key, location_key, title_key
from ..search.net import host_of, is_linkedin
from .ats import Board, is_ats_host, parse_ats_url, token_matches
from .phrases import HARD_CATEGORIES, Hit, is_free_email_domain, scan

HARD_WEIGHT = -0.5
W = {
    "ats_curated": 0.40, "ats_name": 0.25, "careers_domain": 0.20, "ats_link_curated": 0.20, "ats_link_name": 0.15,
    "careers_link": 0.10, "ats_none": -0.05, "ats_other_company": -0.05,
    "fresh": 0.05, "age_45": -0.10, "age_90": -0.20, "age_180": -0.30,
    "repost_1": -0.05, "repost_2": -0.10, "repost_4": -0.15,
    "salary_ok": 0.03, "salary_inconsistent": -0.05, "salary_too_good": -0.20,
    "soft_phrase": -0.15, "phrase_on_board": -0.40,
    "recruiter_own": 0.05, "recruiter_personal": -0.10, "recruiter_other": -0.10,
    "vague": -0.05,
    "presence_3": 0.15, "presence_1": 0.08, "presence_0": -0.05, "news_red_flag": -0.10, "funding": 0.05,
    "injection": -0.05,
    "resolves": 0.05, "nxdomain": -0.25, "mx": 0.10, "no_mx": -0.10,
    "age_2y": 0.15, "age_1y": 0.08, "age_young": -0.10, "age_new": -0.25,
    "site_ok": 0.05, "site_down": -0.10,
    "llm_flag": -0.05, "llm_max": -0.15,
}
FUNDED_STAGES = {"pre_seed", "seed", "series_a", "series_b", "series_c", "growth", "public"}
# Hosts whose pages say nothing independent about an employer: job boards, ATSs, aggregators, social profiles.
NOT_INDEPENDENT = ("indeed.com", "glassdoor.com", "glassdoor.co.in", "wellfound.com", "angel.co", "ycombinator.com",
                   "workatastartup.com", "remoteok.com", "remoteok.io", "remotive.com", "weworkremotely.com",
                   "naukri.com", "instahyre.com", "cutshort.io", "hirist.com", "hirist.tech", "iimjobs.com",
                   "monster.com", "ziprecruiter.com", "simplyhired.com", "builtin.com", "otta.com",
                   "welcometothejungle.com", "himalayas.app", "jobicy.com", "foundit.in", "twitter.com", "x.com",
                   "facebook.com", "instagram.com", "youtube.com", "tiktok.com", "github.com", "greenhouse.io",
                   "lever.co", "ashbyhq.com", "workable.com", "smartrecruiters.com")
IGNORED_MAIL_DOMAINS = ("greenhouse.io", "greenhouse-mail.io", "lever.co", "ashbyhq.com", "workablemail.com",
                        "workable.com", "smartrecruiters.com", "recruitee.com", "breezy.hr", "jobvite.com",
                        "myworkday.com", "bamboohr.com")
_RED_NEWS = re.compile(r"\b(?:lay(?:s|ing)?\s*-?\s*offs?|laid\s+off|hiring\s+freeze|freez(?:es|ing)\s+hiring|lawsuits?|"
                       r"sued|fraud|scam|ponzi|shut(?:s|ting)?\s+down|bankrupt\w*|insolven\w*|winds?\s+down|"
                       r"ceases?\s+operations)\b", re.I)
_FUNDING = re.compile(r"\b(?:raises?|raised|funding|seed\s+round|pre-seed|series\s+[a-e]\b|backed\s+by|valuation|"
                      r"investors?)\b", re.I)
FX_TO_USD = {"USD": 1.0, "EUR": 1.08, "GBP": 1.27, "INR": 0.012, "CAD": 0.73, "AUD": 0.66, "SGD": 0.75, "CHF": 1.12,
             "JPY": 0.0067, "AED": 0.27, "NZD": 0.6, "SEK": 0.095, "PLN": 0.25, "BRL": 0.18}
_SYMBOLS = {"$": "USD", "us$": "USD", "usd": "USD", "€": "EUR", "eur": "EUR", "£": "GBP", "gbp": "GBP", "₹": "INR",
            "inr": "INR", "rs": "INR", "rs.": "INR"}
_PER_YEAR = {"hour": 2080, "day": 260, "week": 52, "month": 12, "year": 1}
_MONEY = re.compile(
    r"(?P<cur>US\$|\$|USD|€|EUR|£|GBP|₹|INR|Rs\.?)\s?(?P<amt>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s?"
    r"(?P<mult>k\b|m\b|lpa\b|lakhs?\b|cr\b|crores?\b)?\s*(?:/|per\s+|a\s+|an\s+|each\s+)\s*"
    r"(?P<per>hour|hr|day|week|wk|month|mo|year|yr|annum)\b", re.I)
_LPA = re.compile(r"(?<![\d.])(?P<amt>\d+(?:\.\d+)?)\s*(?:-|–|to)?\s*(?:\d+(?:\.\d+)?)?\s*"
                  r"(?:lpa|lakhs?\s+per\s+annum)\b", re.I)
_MULT = {"k": 1e3, "m": 1e6, "lpa": 1e5, "lakh": 1e5, "lakhs": 1e5, "cr": 1e7, "crore": 1e7, "crores": 1e7}


def sig(name: str, value: Any, weight: float, evidence_url: str | None = None) -> dict:
    """One signal row."""
    return {"signal": name, "value": value, "weight": round(float(weight), 2), "evidence_url": evidence_url}


# ------------------------------------------------------------------------------------------------ the posting
def ats_signal(job: dict, company_name: str | None, domain: str | None,
               curated: dict[tuple[str, str], set[str]]) -> tuple[dict, str | None]:
    """(`ats_official` signal, match kind 'curated' | 'name' | 'careers' | 'link' | None)."""
    url = job.get("url") or None
    key = company_key(company_name)
    board: Board | None = None
    if job.get("source_kind") in ATS_KINDS and job.get("source_token"):
        board = Board(job["source_kind"], str(job["source_token"]))     # the posting came from this board's API
    board = board or parse_ats_url(url)
    if board:
        names = curated.get((board.ats, board.token.lower()))
        if names and key in names:
            return sig("ats_official", f"{board.ats} board '{board.token}' (listed in your sources)",
                       W["ats_curated"], url), "curated"
        if token_matches(board.token, company_name, domain):
            return sig("ats_official", f"{board.ats} board '{board.token}'", W["ats_name"], url), "name"
        if names:
            return sig("ats_official", f"{board.ats} board '{board.token}' is listed for another company",
                       W["ats_other_company"], url), None
    host = host_of(url)
    if domain and host and not is_ats_host(host) and site_key(host) == site_key(domain):
        return sig("ats_official", f"careers page on {domain}", W["careers_domain"], url), "careers"
    for link in _links(job.get("description")):
        b = parse_ats_url(link)
        if b:
            names = curated.get((b.ats, b.token.lower()))
            if names and key in names:
                return sig("ats_official", f"apply link to {b.ats} board '{b.token}' (listed in your sources)",
                           W["ats_link_curated"], link), "link"
            if token_matches(b.token, company_name, domain):
                return sig("ats_official", f"apply link to {b.ats} board '{b.token}'", W["ats_link_name"],
                           link), "link"
        elif domain and site_key(link) == site_key(domain) and re.search(r"career|jobs?|join|apply", link, re.I):
            return sig("ats_official", f"apply link to the careers site on {domain}", W["careers_link"], link), "link"
    if board:
        return sig("ats_official", f"{board.ats} board '{board.token}' does not name {company_name or 'the company'}",
                   0.0, url), None
    return sig("ats_official", False, W["ats_none"], url), None


def _links(text: str | None) -> list[str]:
    return [u for u in urls(text or "")[:60] if not is_linkedin(u)]


def _first_seen(job: dict) -> datetime | None:
    stamps = [parse_ts(job.get("posted_at")), parse_ts(job.get("first_seen_at"))]
    stamps = [s for s in stamps if s is not None]
    return min(stamps) if stamps else None


def find_copies(store: Any, job: dict) -> list[dict]:
    """Earlier or later copies of this posting at the same company (reposts), not same-day multi-location copies."""
    if job.get("company_id"):
        rows = store.select("jobs", {"company_id": job["company_id"]})
    elif job.get("company_name"):
        rows = store.select("jobs", {"company_name": job["company_name"]})
    else:
        return []
    tk, lk = title_key(job.get("title")), location_key(job.get("location_text"))
    mine = set(content_tokens((job.get("description") or "")[:3000]))
    seen = _first_seen(job)
    out = []
    for r in rows:
        if r.get("id") == job.get("id"):
            continue
        if not (job.get("content_hash") and r.get("content_hash") == job.get("content_hash")):
            if not tk or title_key(r.get("title")) != tk:
                continue
            other = set(content_tokens((r.get("description") or "")[:3000]))
            union = mine | other
            if not union or len(mine & other) / len(union) < 0.8:
                continue
        if lk and r.get("location_text") and location_key(r.get("location_text")) != lk:
            continue
        other_seen = _first_seen(r)
        if seen and other_seen and abs((seen - other_seen).total_seconds()) < 7 * 86400:
            continue
        out.append(r)
    return out


def posting_age_signal(job: dict, copies: list[dict], now: datetime) -> dict | None:
    """Days since the posting (or its earliest copy) was first seen; ghost-job risk past 45 days."""
    stamps = [s for s in [_first_seen(job)] + [_first_seen(c) for c in copies] if s is not None]
    if not stamps:
        return None
    days = max(int((now - min(stamps)).total_seconds() // 86400), 0)
    return sig("posting_age_days", days, age_weight_days(days), job.get("url") or None)


def age_weight_days(days: int) -> float:
    return (W["fresh"] if days <= 30 else 0.0 if days <= 45 else W["age_45"] if days <= 90
            else W["age_90"] if days <= 180 else W["age_180"])


def reposts_signal(count: int, evidence_url: str | None = None) -> dict:
    weight = 0.0 if count <= 0 else W["repost_1"] if count == 1 else W["repost_2"] if count < 4 else W["repost_4"]
    return sig("reposts", int(count), weight, evidence_url)


def _period(text: str | None) -> str | None:
    t = (text or "").lower()
    for period, words in (("hour", ("hour", "hr")), ("day", ("day", "daily")), ("week", ("week", "wk")),
                          ("month", ("month", "mo")), ("year", ("year", "yr", "annual", "annum"))):
        if any(w in t for w in words):
            return period
    return None


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(str(value).replace(",", ""))
    except ValueError:
        return None


def text_pay(text: str | None) -> list[tuple[float, str, str]]:
    """(annual USD, period, matched text) for pay amounts written in a post ('$9,000/week', '25 LPA')."""
    out = []
    for m in _MONEY.finditer(text or ""):
        cur = _SYMBOLS.get(m.group("cur").lower(), "USD")
        amount = float(m.group("amt").replace(",", "")) * _MULT.get((m.group("mult") or "").lower(), 1.0)
        period = _period(m.group("per")) or "year"
        out.append((amount * _PER_YEAR[period] * FX_TO_USD[cur], period, m.group(0)))
    for m in _LPA.finditer(text or ""):
        out.append((float(m.group("amt")) * 1e5 * FX_TO_USD["INR"], "year", m.group(0)))
    return out


def salary_signal(job: dict) -> dict | None:
    """Salary sanity from `jobs.comp` and pay written in the post: plausible, inconsistent or too good to be true."""
    url = job.get("url") or None
    comp = job.get("comp") if isinstance(job.get("comp"), dict) else {}
    found: list[tuple[float, str, str]] = []
    lo, hi = _num(comp.get("min")), _num(comp.get("max"))
    label = None
    if lo or hi:
        cur = str(comp.get("currency") or "USD").upper()
        period = _period(comp.get("interval")) or "year"
        fx = FX_TO_USD.get(cur)
        label = f"{cur} {lo or hi:,.0f}" + (f"–{hi:,.0f}" if lo and hi and hi != lo else "") + f" per {period}"
        if lo and hi and lo > hi:
            return sig("salary", f"{label} (minimum above maximum)", W["salary_inconsistent"], url)
        if fx is not None:
            found.append(((hi or lo) * _PER_YEAR[period] * fx, period, label))
    found += text_pay(f"{job.get('title') or ''}\n{job.get('description') or ''}")
    if not found:
        return None
    for annual, period, text in found:
        if annual > 600_000 or (period in ("day", "week") and annual > 300_000):
            return sig("salary", f"too good to be true: {short(text, 60)} ≈ ${annual / 1000:,.0f}k a year",
                       W["salary_too_good"], url)
    annual, _, text = found[0]
    return sig("salary", f"{label or short(text, 60)} (≈ ${annual / 1000:,.0f}k a year)", W["salary_ok"], url)


def phrase_signals(text: str, *, official_channel: bool, curated_board: bool,
                   evidence_url: str | None) -> list[dict]:
    """Hard scam signals per category; soft `red_flag_phrases` when they are not hard; `scam_phrases` [] if none.

    On a board the owner listed for this company (curated), phrases are never treated as hard: a company's own ATS
    board is not where scams live, so a match there is far more likely a false positive the owner should see.
    """
    hits: list[Hit] = scan(text, official_channel=official_channel)
    if not hits:
        return [sig("scam_phrases", [], 0.0, evidence_url)]
    out, soft = [], []
    for h in hits:
        if h.hard and not curated_board:
            out.append(sig(h.category, h.snippet, HARD_WEIGHT, evidence_url))
        else:
            soft.append(f"{h.category}: {h.snippet}")
    if soft:
        weight = W["phrase_on_board"] if curated_board and any(h.hard for h in hits) else W["soft_phrase"]
        out.append(sig("red_flag_phrases", soft, weight, evidence_url))
    return out


def recruiter_signal(text: str | None, domain: str | None, evidence_url: str | None,
                     company_name: str | None = None) -> dict | None:
    """Email addresses in the post: at the company domain (+), personal (−) or another company's domain (−).

    When the company domain is unknown, an address whose domain names the company ("jobs@acmefreight.example" for
    Acme Freight) is neutral: it is probably the company's own, but lookalike domains are a scam pattern too."""
    addrs = emails(text or "")
    if not addrs:
        return None
    site = site_key(domain) if domain else ""

    def dom(a: str) -> str:
        return a.rsplit("@", 1)[-1]

    own = [a for a in addrs if site and site_key(dom(a)) == site]
    if own:
        return sig("recruiter_domain", f"email at {dom(own[0])}", W["recruiter_own"], evidence_url)
    personal = [a for a in addrs if is_free_email_domain(dom(a))]
    if personal:
        return sig("recruiter_domain", f"personal email address ({personal[0]})", W["recruiter_personal"],
                   evidence_url)
    others = [a for a in addrs if not any(site_key(dom(a)) == d or dom(a).endswith("." + d)
                                          for d in IGNORED_MAIL_DOMAINS)]
    named = [a for a in others if not site and company_name and token_matches(dom(a).split(".")[0], company_name)]
    if named and len(named) == len(others):
        return sig("recruiter_domain", f"email at {dom(named[0])} (names the company; company domain not known)",
                   0.0, evidence_url)
    if others:
        return sig("recruiter_domain", f"email at another domain ({dom(others[0])})",
                   W["recruiter_other"] if site else W["recruiter_other"] / 2, evidence_url)
    return None


def has_company_email(text: str | None, domain: str | None) -> bool:
    site = site_key(domain) if domain else ""
    return bool(site) and any(site_key(a.rsplit("@", 1)[-1]) == site for a in emails(text or ""))


def description_signal(job: dict) -> dict | None:
    """Vague posts (few words, no duties) are a ghost-job sign."""
    words = word_count(job.get("description"))
    if words >= 40:
        return None
    return sig("description_detail", f"only {words} words: vague duties", W["vague"], job.get("url") or None)


# ------------------------------------------------------------------------------------------------ the company
def _mentions(name: str, text: str) -> bool:
    return bool(name) and re.search(rf"(?<![a-z0-9]){re.escape(name.lower())}(?![a-z0-9])", text.lower()) is not None


def independent_results(results: Iterable[dict], company_name: str, domain: str | None) -> list[dict]:
    """Results that mention the company on a site that is not its own, not a job board and not social media."""
    site = site_key(domain) if domain else ""
    out = []
    for r in results:
        url = r.get("url") or ""
        host = host_of(url)
        if not host or is_linkedin(host) or (site and site_key(host) == site):
            continue
        if any(host == d or host.endswith("." + d) for d in NOT_INDEPENDENT):
            continue
        if _mentions(company_name, f"{r.get('title') or ''} {r.get('snippet') or ''}"):
            out.append(r)
    return out


def presence_signals(results: list[dict], company_name: str, domain: str | None) -> list[dict]:
    """`search_presence`, plus `news_red_flags` and `funding_known` when results say so."""
    indep = independent_results(results, company_name, domain)
    n = len(indep)
    weight = W["presence_3"] if n >= 3 else W["presence_1"] if n >= 1 else W["presence_0"]
    out = [sig("search_presence", n, weight, indep[0]["url"] if indep else None)]
    red = [r for r in results if _mentions(company_name, r.get("title") or "") and
           _RED_NEWS.search(f"{r.get('title') or ''} {r.get('snippet') or ''}")]
    if red:
        out.append(sig("news_red_flags", [short(r.get("title"), 120) for r in red[:3]], W["news_red_flag"],
                       red[0].get("url")))
    fund = [r for r in indep if _FUNDING.search(f"{r.get('title') or ''} {r.get('snippet') or ''}")]
    if fund:
        out.append(sig("funding_known", short(fund[0].get("title"), 120), W["funding"], fund[0].get("url")))
    return out


def funding_signal(company: dict) -> dict | None:
    """Funding the company row already knows (research or the owner set it)."""
    funding = company.get("funding")
    if isinstance(funding, dict) and funding:
        label = funding.get("stage") or funding.get("round") or funding.get("amount") or "known"
        return sig("funding_known", str(label), W["funding"], funding.get("source_url") or funding.get("url"))
    if company.get("stage") in FUNDED_STAGES:
        return sig("funding_known", company["stage"], W["funding"], None)
    return None


def injection_signal(hits: list[str], evidence_url: str | None) -> dict | None:
    if not hits:
        return None
    return sig("prompt_injection", hits[:3], W["injection"], evidence_url)


def domain_age_weight(days: int) -> float:
    return (W["age_2y"] if days >= 730 else W["age_1y"] if days >= 365 else 0.0 if days >= 180
            else W["age_young"] if days >= 30 else W["age_new"])


def presence_weight(n: int) -> float:
    return W["presence_3"] if n >= 3 else W["presence_1"] if n >= 1 else W["presence_0"]


__all__ = ["FUNDED_STAGES", "HARD_CATEGORIES", "HARD_WEIGHT", "W", "age_weight_days", "ats_signal",
           "description_signal", "domain_age_weight", "find_copies", "funding_signal", "has_company_email",
           "independent_results", "injection_signal", "phrase_signals", "posting_age_signal", "presence_signals",
           "presence_weight", "recruiter_signal", "reposts_signal", "salary_signal", "sig", "text_pay"]
