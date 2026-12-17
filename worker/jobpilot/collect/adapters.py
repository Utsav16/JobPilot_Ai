"""Applicant-tracking-system adapters: public JSON board APIs → `Posting`s.

Each adapter is `fetch(http, spec, limit) -> list[Posting]`, built from a pure `parse_*` function so tests can feed
recorded (synthetic) payloads without HTTP. Field handling follows the real shapes seen in Dec 2026 downloads.
"""
from __future__ import annotations

import html
import re
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from .families import classify_title
from .geo import RE_REMOTE
from .http import PoliteClient
from .models import Posting, SourceSpec
from .normalize import to_iso
from .text import html_to_text

MAX_DESCRIPTION = 20_000          # characters kept per posting (a few boards paste 60k-character JDs)

_COUNTRIES = {
    "IN": "India", "US": "United States", "GB": "United Kingdom", "UK": "United Kingdom", "CA": "Canada",
    "SG": "Singapore", "DE": "Germany", "FR": "France", "NL": "Netherlands", "IE": "Ireland", "AU": "Australia",
    "JP": "Japan", "AE": "United Arab Emirates", "IL": "Israel", "ES": "Spain", "PL": "Poland", "BR": "Brazil",
    "MX": "Mexico", "PT": "Portugal", "IT": "Italy", "SE": "Sweden", "CH": "Switzerland", "KR": "South Korea",
    "CN": "China", "HK": "Hong Kong", "PH": "Philippines", "ID": "Indonesia", "MY": "Malaysia", "NZ": "New Zealand",
    "AR": "Argentina", "CO": "Colombia", "CL": "Chile", "DK": "Denmark", "NO": "Norway", "FI": "Finland",
    "AT": "Austria", "BE": "Belgium", "CZ": "Czechia", "RO": "Romania", "GR": "Greece", "TR": "Turkey",
    "ZA": "South Africa", "NG": "Nigeria", "KE": "Kenya", "EG": "Egypt", "SA": "Saudi Arabia", "PK": "Pakistan",
    "BD": "Bangladesh", "LK": "Sri Lanka", "VN": "Vietnam", "TH": "Thailand", "TW": "Taiwan",
}


# --------------------------------------------------------------------------------------------- helpers
def country_name(code_or_name: str | None) -> str | None:
    """'in' / 'IN' / 'India' -> 'India' (codes are upper-cased first; unknown codes are dropped)."""
    if not code_or_name:
        return None
    s = code_or_name.strip()
    if len(s) <= 3:
        return _COUNTRIES.get(s.upper())
    return s


def workplace_label(value: str | None) -> str | None:
    """Board-specific workplace values ('OnSite', 'on-site', 'remote', 'Hybrid (Travel-Required)') -> label."""
    v = (value or "").lower()
    if "remote" in v:
        return "Remote"
    if "hybrid" in v:
        return "Hybrid"
    if "site" in v or "office" in v:
        return "On-site"
    return None


def join_locations(locs: list[str | None], *, workplace: str | None = None,
                   countries: list[str | None] | tuple[()] = (), remote_countries: list[str] | None = None) -> str | None:
    """One location string: unique places, missing country names, workplace and remote-country hints."""
    parts = list(dict.fromkeys(p.strip() for p in locs if p and p.strip()))
    joined = " | ".join(parts).lower()
    for c in countries:
        name = country_name(c)
        if name and name.lower() not in joined:
            parts.append(name)
            joined += " | " + name.lower()
    if remote_countries:
        parts.append("Remote: " + ", ".join(remote_countries))
    text = " | ".join(parts)
    if workplace and workplace.lower() not in text.lower():
        text = f"{text} ({workplace})" if text else workplace
    return text or None


def remote_flag(workplace: str | None, location_text: str | None) -> bool | None:
    """True/False from the board's workplace field, else a guess from the location text, else unknown."""
    if workplace == "Remote":
        return True
    if workplace in ("On-site", "Hybrid"):
        return False
    return True if location_text and RE_REMOTE.search(location_text) else None


def _cap(text: str) -> str:
    return text[:MAX_DESCRIPTION]


def _salary(currency: Any, lo: Any, hi: Any, interval: Any, source: str, summary: str | None = None
            ) -> dict[str, Any] | None:
    if not lo and not hi and not summary:
        return None
    comp = {"currency": currency, "min": lo, "max": hi, "interval": interval, "source": source}
    if summary:
        comp["summary"] = summary
    return comp


def keep_title(title: str, company: str, text: str = "") -> bool:
    """Shortcut used by adapters that pay an extra request per posting (SmartRecruiters details)."""
    return classify_title(title, company=company, text=text).keep


# --------------------------------------------------------------------------------------------- Greenhouse
GREENHOUSE_URL = "https://boards-api.greenhouse.io/v1/boards/{token}/jobs"


def _greenhouse_meta(meta: list[dict[str, Any]] | None) -> tuple[str | None, list[str]]:
    """(workplace label, remote countries) from Greenhouse custom metadata fields."""
    workplace, countries = None, []
    for m in meta or []:
        name = str((m or {}).get("name") or "")
        value = (m or {}).get("value")
        if re.search(r"remote countr|remote location", name, re.I):
            vals = value if isinstance(value, list) else ([value] if value else [])
            countries += [str(v) for v in vals if v]
        elif re.search(r"location type|workplace|remote", name, re.I) and value:
            workplace = workplace_label(", ".join(map(str, value)) if isinstance(value, list) else str(value))
    return workplace, countries


def parse_greenhouse(data: dict[str, Any], spec: SourceSpec) -> list[Posting]:
    out = []
    for j in data.get("jobs") or []:
        locs = [x for x in re.split(r"\s*[|;]\s*", (j.get("location") or {}).get("name") or "") if x]
        countries = [o.get("location") for o in j.get("offices") or [] if o.get("location")]
        workplace, remote_countries = _greenhouse_meta(j.get("metadata"))
        loc = join_locations(locs, workplace=workplace, countries=countries, remote_countries=remote_countries)
        out.append(Posting(
            source_kind="greenhouse", source_token=spec.token, external_id=str(j.get("id")),
            company_name=spec.company_name or j.get("company_name") or spec.token,
            title=(j.get("title") or "").strip(), url=j.get("absolute_url") or "",
            location_text=loc, remote_flag=remote_flag(workplace, loc),
            posted_at=to_iso(j.get("first_published") or j.get("updated_at")),
            description=_cap(html_to_text(html.unescape(j.get("content") or ""))),
            department=", ".join(d.get("name", "") for d in j.get("departments") or []) or None,
            company_url=j.get("absolute_url")))
    return out


def fetch_greenhouse(http: PoliteClient, spec: SourceSpec, limit: int | None = None) -> list[Posting]:
    data = http.get_json(GREENHOUSE_URL.format(token=quote(spec.token)), params={"content": "true"})
    return parse_greenhouse(data, spec)


# --------------------------------------------------------------------------------------------- Lever
LEVER_URL = "https://api.lever.co/v0/postings/{token}"


def parse_lever(data: list[dict[str, Any]], spec: SourceSpec) -> list[Posting]:
    out = []
    for p in data if isinstance(data, list) else []:
        cat = p.get("categories") or {}
        locs = [cat.get("location")] + list(cat.get("allLocations") or [])
        workplace = workplace_label(p.get("workplaceType"))
        loc = join_locations(locs, workplace=workplace, countries=[p.get("country")])
        parts = [p.get("description") or ""]
        for li in p.get("lists") or []:
            parts.append(f"<h3>{li.get('text', '')}</h3><ul>{li.get('content', '')}</ul>")
        parts.append(p.get("additional") or "")
        sr = p.get("salaryRange") or {}
        out.append(Posting(
            source_kind="lever", source_token=spec.token, external_id=str(p.get("id")),
            company_name=spec.company_name or spec.token, title=(p.get("text") or "").strip(),
            url=p.get("hostedUrl") or "", location_text=loc, remote_flag=remote_flag(workplace, loc),
            posted_at=to_iso(p.get("createdAt")), description=_cap(html_to_text("\n".join(parts))),
            comp=_salary(sr.get("currency"), sr.get("min"), sr.get("max"), sr.get("interval"), "lever"),
            department=cat.get("team")))
    return out


def fetch_lever(http: PoliteClient, spec: SourceSpec, limit: int | None = None) -> list[Posting]:
    data = http.get_json(LEVER_URL.format(token=quote(spec.token)), params={"mode": "json"})
    return parse_lever(data, spec)


# --------------------------------------------------------------------------------------------- Ashby
ASHBY_URL = "https://api.ashbyhq.com/posting-api/job-board/{token}"


def _ashby_comp(comp: dict[str, Any] | None) -> dict[str, Any] | None:
    comp = comp or {}
    for c in comp.get("summaryComponents") or []:
        if c.get("compensationType") == "Salary" and (c.get("minValue") or c.get("maxValue")):
            return _salary(c.get("currencyCode"), c.get("minValue"), c.get("maxValue"), c.get("interval"), "ashby",
                           comp.get("scrapeableCompensationSalarySummary") or comp.get("compensationTierSummary"))
    return None


def parse_ashby(data: dict[str, Any], spec: SourceSpec) -> list[Posting]:
    out = []
    for j in data.get("jobs") or []:
        if j.get("isListed") is False:
            continue
        locs = [j.get("location")]
        countries = [((j.get("address") or {}).get("postalAddress") or {}).get("addressCountry")]
        for s in j.get("secondaryLocations") or []:
            locs.append(s.get("location"))
            countries.append(((s.get("address") or {}).get("postalAddress") or {}).get("addressCountry"))
        workplace = workplace_label(j.get("workplaceType")) or ("Remote" if j.get("isRemote") else None)
        loc = join_locations(locs, workplace=workplace, countries=countries)
        out.append(Posting(
            source_kind="ashby", source_token=spec.token, external_id=str(j.get("id")),
            company_name=spec.company_name or spec.token, title=(j.get("title") or "").strip(),
            url=j.get("jobUrl") or "", location_text=loc, remote_flag=remote_flag(workplace, loc),
            posted_at=to_iso(j.get("publishedAt")),
            description=_cap(html_to_text(j.get("descriptionHtml")) or (j.get("descriptionPlain") or "")),
            comp=_ashby_comp(j.get("compensation")),
            department=" / ".join(x for x in (j.get("department"), j.get("team")) if x) or None))
    return out


def fetch_ashby(http: PoliteClient, spec: SourceSpec, limit: int | None = None) -> list[Posting]:
    data = http.get_json(ASHBY_URL.format(token=quote(spec.token)), params={"includeCompensation": "true"})
    return parse_ashby(data, spec)


# --------------------------------------------------------------------------------------------- Workable
WORKABLE_URL = "https://apply.workable.com/api/v1/widget/accounts/{token}"


def parse_workable(data: dict[str, Any], spec: SourceSpec) -> list[Posting]:
    out = []
    for j in data.get("jobs") or []:
        locs = [", ".join(x for x in (loc.get("city"), loc.get("region"), loc.get("country")) if x)
                for loc in j.get("locations") or [] if not loc.get("hidden")]
        if not any(locs):
            locs = [", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x)]
        workplace = "Remote" if str(j.get("telecommuting")).lower() == "true" else None
        loc = join_locations(locs, workplace=workplace)
        out.append(Posting(
            source_kind="workable", source_token=spec.token, external_id=str(j.get("shortcode")),
            company_name=spec.company_name or data.get("name") or spec.token, title=(j.get("title") or "").strip(),
            url=j.get("url") or j.get("shortlink") or "", location_text=loc, remote_flag=remote_flag(workplace, loc),
            posted_at=to_iso(j.get("published_on") or j.get("created_at")),
            description=_cap(html_to_text(j.get("description"))), department=j.get("department")))
    return out


def fetch_workable(http: PoliteClient, spec: SourceSpec, limit: int | None = None) -> list[Posting]:
    data = http.get_json(WORKABLE_URL.format(token=quote(spec.token)), params={"details": "true"})
    return parse_workable(data, spec)


# --------------------------------------------------------------------------------------------- SmartRecruiters
SR_LIST_URL = "https://api.smartrecruiters.com/v1/companies/{token}/postings"
SR_DETAIL_URL = "https://api.smartrecruiters.com/v1/companies/{token}/postings/{id}"
SR_MAX_PAGES = 10
SR_MAX_DETAILS = 30       # the list has no descriptions; each detail is one more request (≥ 1 s apart)


def parse_smartrecruiters_detail(d: dict[str, Any], spec: SourceSpec) -> Posting:
    loc = d.get("location") or {}
    secs = (d.get("jobAd") or {}).get("sections") or {}
    body = "\n".join(f"<h3>{(secs[k] or {}).get('title', '')}</h3>{(secs[k] or {}).get('text', '')}"
                     for k in ("companyDescription", "jobDescription", "qualifications", "additionalInformation")
                     if secs.get(k))
    workplace = "Remote" if loc.get("remote") else ("Hybrid" if loc.get("hybrid") else None)
    text = join_locations([loc.get("fullLocation")], workplace=workplace, countries=[loc.get("country")])
    comp = d.get("compensation") or {}
    return Posting(
        source_kind="smartrecruiters", source_token=spec.token, external_id=str(d.get("id")),
        company_name=spec.company_name or (d.get("company") or {}).get("name") or spec.token,
        title=(d.get("name") or "").strip(), url=d.get("postingUrl") or d.get("applyUrl") or "",
        location_text=text, remote_flag=remote_flag(workplace, text), posted_at=to_iso(d.get("releasedDate")),
        description=_cap(html_to_text(body)),
        comp=_salary(comp.get("currency"), comp.get("min"), comp.get("max"), comp.get("period"), "smartrecruiters"))


def _sr_candidates(http: PoliteClient, spec: SourceSpec) -> list[dict[str, Any]]:
    """Page through the posting list and keep titles worth a detail request."""
    found, offset = [], 0
    for _ in range(SR_MAX_PAGES):
        page = http.get_json(SR_LIST_URL.format(token=quote(spec.token)), params={"limit": 100, "offset": offset})
        content = page.get("content") or []
        company = spec.company_name or spec.token
        found += [p for p in content if keep_title(p.get("name") or "", company)
                  or re.search(r"solution|deploy|implementation", p.get("name") or "", re.I)]
        offset += len(content)
        if not content or offset >= int(page.get("totalFound") or 0):
            break
    return found


def fetch_smartrecruiters(http: PoliteClient, spec: SourceSpec, limit: int | None = None) -> list[Posting]:
    cap = min(SR_MAX_DETAILS, limit) if limit else SR_MAX_DETAILS
    out = []
    for p in _sr_candidates(http, spec)[:cap]:
        detail = http.get_json(SR_DETAIL_URL.format(token=quote(spec.token), id=quote(str(p.get("id")))))
        out.append(parse_smartrecruiters_detail(detail, spec))
    return out


Fetcher = Callable[[PoliteClient, SourceSpec, "int | None"], list[Posting]]
ATS_FETCHERS: dict[str, Fetcher] = {
    "greenhouse": fetch_greenhouse,
    "lever": fetch_lever,
    "ashby": fetch_ashby,
    "workable": fetch_workable,
    "smartrecruiters": fetch_smartrecruiters,
}
