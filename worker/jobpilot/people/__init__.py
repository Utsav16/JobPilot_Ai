"""The people who decide on a role, with evidence and checked emails (CONTRACTS §14, playbook find_people).

    ids = people.find(store, settings, company_id=7)                 # contacts ids, best first, at most 4
    people.verify_email(store, settings, "priya@acme.example")      # {"status","confidence","source"}
    people.guess_emails("Priya", "Nair", "acme.example")            # ["priya@acme.example", "priya.nair@…", …]

Sources, best first: the company's team/about/leadership pages (links discovered from the homepage; robots.txt,
<= 1 request/second per host), the job post (hiring manager, "report to our CTO"), search results ("<company>"
founder / CEO / CTO / head of engineering or AI) and Hunter when keyed (domain search, email finder, verifier, under
`caps.email_finder_per_day`). Names come from heuristics plus an optional `ai.call(task="extract")` on untrusted page
text; every name must literally appear in the text it came from.

Email status is exactly CONTRACTS §14 (see `people.emails`); there is no SMTP probing. LinkedIn URLs from search
results are stored only in `profile_urls` (link + snippet) and never requested.
People are deduped by (company, normalised name) before insert (contacts is unique on email; NULL emails do not
collide), at most 4 are kept, and the owner's own data (manual entries, LinkedIn export, replies) is never
overwritten. `caps.people_lookups_per_day` is enforced (CapReached); event `people_found`. People finding only
reads: it never contacts anyone.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin

from .. import events
from ..ai.support import first
from ..ai.textutil import emails as find_emails
from ..ai.textutil import short, site_key, url_key
from ..rag.html import Page, parse_html
from ..recipients import PROVEN_SOURCES, inbound_addresses
from ..research import best_job
from ..research.fetch import Fetcher, open_client
from ..research.sources import same_site
from ..search import FakeSearch, SearchCapReached, SearchError, get_client
from ..search import web as search_web
from ..search.limits import CapReached, cap, events_today, require
from ..search.net import Api, is_linkedin, throttle_for
from ..verify.domain import lookup_mx, normalize_domain
from .emails import (STATUS_RANK, apply_pattern, clean_domain, guess_emails, is_generic, name_key, name_parts,
                     pattern_of, status_from_hunter, valid_email)
from .extract import Found, job_post_people, llm_people, people_in_text, search_result_people, valid_name
from .finder import FakeFinder, FinderError, HunterFinder, call as finder_call, get_finder
from .rank import rank, size_bucket

log = logging.getLogger(__name__)

MAX_PEOPLE = 4
MAX_LLM_PAGES = 2
SOURCE_ORDER = ("team_page", "job_post", "hunter", "search", "existing")
_TEAM = re.compile(r"(?<![a-z])(team|leadership|people|founders?|management|meet-the-team|our-team|who-we-are)"
                   r"(?![a-z])")
_ABOUT = re.compile(r"(?<![a-z])(about|about-us|company|our-story|mission)(?![a-z])")
FALLBACK_PATHS = ("/team", "/about", "/leadership", "/about-us", "/company")
OWNER_SOURCES = PROVEN_SOURCES - {"team_page"}      # the owner's own data: never overwritten


@dataclass
class Candidate:
    """One person while sources are merged."""
    name: str
    key: str
    title: str | None = None
    is_founder: bool = False
    hiring_manager: bool = False
    sources: set[str] = field(default_factory=set)
    evidence: list[dict] = field(default_factory=list)
    profile_urls: list[dict] = field(default_factory=list)
    email: str | None = None
    email_status: str | None = None
    email_confidence: float | None = None
    email_source: str | None = None
    contact: dict | None = None
    warm_path: str | None = None
    _title_rank: int = 99

    def set_email(self, email: str | None, status: str, confidence: float | None, source: str) -> None:
        """Take an address (or a better status for the same address); never downgrade."""
        cur = STATUS_RANK.get(self.email_status or "", -1)
        new = STATUS_RANK.get(status, -1)
        if email and self.email and email != self.email and new <= cur:
            return
        if email == self.email and new < cur:
            return
        self.email, self.email_status, self.email_confidence, self.email_source = email, status, confidence, source

    def primary_source(self) -> str:
        return next((s for s in SOURCE_ORDER if s in self.sources), "search")


class Book:
    """Candidates keyed by normalised name, plus an index of addresses."""

    def __init__(self, company: str):
        self.company = company
        self.people: dict[str, Candidate] = {}

    def add(self, name: str, *, source: str, title: str | None = None, url: str | None = None, note: str = "",
            founder: bool = False, hiring_manager: bool = False, profile: dict | None = None) -> Candidate | None:
        key = name_key(name)
        if not key or " " not in key:
            return None
        c = self.people.get(key)
        if c is None:
            c = self.people[key] = Candidate(name=name, key=key)
        rank_ = SOURCE_ORDER.index(source) if source in SOURCE_ORDER else 9
        if title and rank_ < c._title_rank:
            c.title, c._title_rank = title, rank_
        c.is_founder = c.is_founder or founder or bool(title and "founder" in title.lower())
        c.hiring_manager = c.hiring_manager or hiring_manager
        c.sources.add(source)
        entry = {"url": url, "note": note or source}
        if (url or note) and entry not in c.evidence:
            c.evidence.append(entry)
        if profile and url_key(profile.get("url")) not in {url_key(p.get("url")) for p in c.profile_urls}:
            c.profile_urls.append(profile)
        return c

    def add_contact(self, row: dict) -> None:
        """An existing contacts row joins the ranking with its stored facts (never deleted, owner data kept)."""
        name = (row.get("name") or "").strip()
        key = name_key(name)
        if not key or " " not in key:
            return
        c = self.people.get(key) or Candidate(name=name, key=key)
        self.people[key] = c
        c.contact = row
        c.sources.add("existing")
        title = row.get("title") or row.get("role")
        if title and not c.title:
            c.title, c._title_rank = title, SOURCE_ORDER.index("existing")
        c.is_founder = c.is_founder or bool(row.get("is_founder"))
        c.warm_path = row.get("warm_path")
        if row.get("email"):
            c.email, c.email_status = str(row["email"]).lower(), row.get("email_status") or "unknown"
            c.email_confidence, c.email_source = row.get("email_confidence"), row.get("email_source")

    def by_email(self, email: str) -> Candidate | None:
        e = email.lower()
        return next((c for c in self.people.values() if c.email == e), None)

    def match_email(self, email: str, domain: str | None) -> Candidate | None:
        """The single candidate whose name patterns produce this address ('priya@' -> Priya Nair)."""
        if is_generic(email):
            return None
        hits = [c for c in self.people.values() if pattern_of(email, *name_parts(c.name))]
        return hits[0] if len(hits) == 1 else None


# ------------------------------------------------------------------------------------------------ helpers
def _company_site(company: dict) -> tuple[str | None, str | None]:
    """(domain, homepage URL) for the company."""
    domain = normalize_domain(company.get("domain")) or normalize_domain(company.get("website"))
    website = str(company.get("website") or "").strip()
    if website and not website.startswith(("http://", "https://")):
        website = f"https://{website}"
    return domain, (website or (f"https://{domain}/" if domain else None))


def _page_emails(page: Page) -> list[str]:
    found = list(find_emails(page.text))
    for href, _ in page.links:
        if href.lower().startswith("mailto:"):
            addr = href[7:].split("?", 1)[0].strip().lower()
            if valid_email(addr) and addr not in found:
                found.append(addr)
    return found


def people_pages(fetcher: Fetcher, website: str, max_pages: int) -> list[tuple[str, str, Page]]:
    """Homepage + team/about/leadership pages found from its links (fallback paths when none are linked)."""
    home = fetcher.get(website)
    if home is None or "html" not in (home.content_type or "html"):
        return []
    page = parse_html(home.text, home.final_url)
    out = [(home.final_url, "homepage", page)]
    found: list[tuple[int, str, str]] = []
    seen = {url_key(home.final_url)}
    for href, text in page.links:
        if not href.startswith(("http://", "https://")) or not same_site(href, home.final_url):
            continue
        hay = f"{href.lower().replace('_', '-')} {text.lower().replace(' ', '-')}"
        label = "team" if _TEAM.search(hay) else "about" if _ABOUT.search(hay) else None
        if label and url_key(href) not in seen:
            seen.add(url_key(href))
            found.append((0 if label == "team" else 1, href, label))
    found.sort(key=lambda x: x[0])
    targets = [(u, lab) for _, u, lab in found]
    if not targets:
        targets = [(urljoin(home.final_url, p), "team" if p in ("/team", "/leadership") else "about")
                   for p in FALLBACK_PATHS]
    for url, label in targets:
        if len(out) >= max_pages or fetcher.requests >= max_pages * 3:
            break
        got = fetcher.get(url)
        if got is not None and "html" in (got.content_type or "html") and url_key(got.final_url) not in {
                url_key(u) for u, _, _ in out}:
            out.append((got.final_url, label, parse_html(got.text, got.final_url)))
    return out


def _search_client(settings: Any, search: Any, client: Any, offline: bool) -> Any:
    if search is not None:
        return search
    if offline:
        return FakeSearch() if settings.search.provider == "fake" else None
    return get_client(settings, http=client)


def _finder(settings: Any, finder: Any, client: Any, offline: bool) -> Any:
    if finder is not None:
        return finder
    if offline:
        return FakeFinder() if settings.people.email_finder == "fake" else None
    return get_finder(settings, http=client)


def _merge_list(old: Any, new: list[dict], key: str | None = None) -> list[dict]:
    out = [x for x in (old or []) if isinstance(x, dict)]
    for item in new:
        if key:
            if url_key(item.get(key)) not in {url_key(o.get(key)) for o in out}:
                out.append(item)
        elif item not in out:
            out.append(item)
    return out


def _owner_owned(row: dict) -> bool:
    return bool({row.get("source") or "", row.get("email_source") or ""} & OWNER_SOURCES)


def _update_values(c: Candidate, row: dict, taken: dict[str, int]) -> dict:
    """Fields to change on an existing contact: fill gaps, upgrade email status, merge evidence; never downgrade."""
    vals: dict[str, Any] = {}
    if c.title and not row.get("title"):
        vals["title"] = c.title
    if c.title and not row.get("role"):
        vals["role"] = c.title
    if c.is_founder and not row.get("is_founder"):
        vals["is_founder"] = True
    cur_email = (row.get("email") or "").lower() or None
    cur_rank = STATUS_RANK.get(row.get("email_status") or "unknown", 1)
    new_rank = STATUS_RANK.get(c.email_status or "", -1)
    email_free = c.email and taken.get(c.email) in (None, row.get("id"))
    if c.email and c.email != cur_email and email_free and (
            cur_email is None or (not _owner_owned(row) and new_rank > cur_rank)):
        vals.update(email=c.email, email_status=c.email_status, email_confidence=c.email_confidence,
                    email_source=c.email_source)
    elif c.email and c.email == cur_email and new_rank > cur_rank and c.email_status:
        vals.update(email_status=c.email_status, email_confidence=c.email_confidence, email_source=c.email_source)
    elif not c.email and not cur_email and c.email_status == "invalid" and row.get("email_status") != "invalid":
        vals.update(email_status="invalid", email_source=c.email_source)
    evidence = _merge_list(row.get("evidence"), c.evidence)
    if evidence != (row.get("evidence") or []):
        vals["evidence"] = evidence
    profiles = _merge_list(row.get("profile_urls"), c.profile_urls, key="url")
    if profiles != (row.get("profile_urls") or []):
        vals["profile_urls"] = profiles
    return vals


def _new_row(c: Candidate, company_id: int, taken: dict[str, int]) -> dict:
    email = c.email if c.email and c.email not in taken else None
    if email:
        status, conf, source = c.email_status or "risky", c.email_confidence, c.email_source
    elif c.email_status == "invalid" and not c.email:
        status, conf, source = "invalid", None, c.email_source
    else:
        status, conf, source = "unknown", None, None
    return {"company_id": company_id, "name": c.name, "role": c.title, "title": c.title, "email": email,
            "email_status": status, "email_confidence": conf, "email_source": source, "source": c.primary_source(),
            "is_founder": bool(c.is_founder), "evidence": c.evidence, "profile_urls": c.profile_urls}


# ------------------------------------------------------------------------------------------------ entrypoints
def find(store: Any, settings: Any, *, company_id: int, http: Any = None, search: Any = None, finder: Any = None,
         now: Any = None) -> list[int]:
    """Find up to 4 decision-makers for a company; returns their contacts ids, best first.

    `http`: httpx.Client (tests: MockTransport); None -> offline synthetic web with the fake LLM, else a real client.
    `search`: SearchClient (None -> `search.get_client`); `finder`: HunterFinder/FakeFinder (None ->
    `people.get_finder`). Raises ValueError for an unknown company, CapReached past `caps.people_lookups_per_day`,
    ai.BudgetExceeded when the daily LLM budget is spent. `now` is accepted for the runtime's clock; nothing here
    depends on it (caps count the owner's real local day).
    """
    require(store, settings, "people_lookups_per_day", events_today(store, settings, ("people_found",)))
    company = first(store.select("companies", {"id": int(company_id)}, limit=1))
    if company is None:
        raise ValueError(f"company {company_id} not found; pass an id from the companies table")
    name = str(company.get("name") or "").strip()
    domain, website = _company_site(company)
    job = best_job(store, company["id"])
    bucket = size_bucket(company.get("size_hint"))
    book = Book(name)
    existing = store.select("contacts", {"company_id": company["id"]})
    for row in existing:
        book.add_contact(row)
    stats: dict[str, Any] = {"pages": 0, "job_post": 0, "search_results": 0, "hunter": 0, "llm_pages": 0}
    skipped: list[str] = []
    hints: list[str] = []
    published: dict[str, str] = {}          # address -> page on the company's own site

    with open_client(settings, http) as (client, offline):
        fetcher = Fetcher(client, settings.user_agent, throttle=throttle_for(offline))
        api = Api(client, settings.user_agent, throttle=throttle_for(offline))
        if website:
            pages = people_pages(fetcher, website, max(int(cap(store, settings, "fetch_pages_per_company")), 1))
            stats["pages"] = len(pages)
            for url, label, page in pages:
                found = people_in_text(page.text, name)
                if label in ("team", "about") and len(found) < 2 and stats["llm_pages"] < MAX_LLM_PAGES:
                    stats["llm_pages"] += 1
                    known = {f.name for f in found}
                    found += [f for f in llm_people(store, settings, company=name, domain=domain, url=url,
                                                    text=page.text) if f.name not in known]
                for f in found:
                    book.add(f.name, source="team_page", title=f.title, url=url, founder=f.founder,
                             note=f.note or f"named on the company's {label} page")
                if domain and site_key(url) == site_key(domain):
                    for addr in _page_emails(page):
                        if site_key(addr.rsplit("@", 1)[-1]) == site_key(domain):
                            published.setdefault(addr, url)
        else:
            skipped.append("no company website or domain")
        if job and (job.get("description") or "").strip():
            found, hints = job_post_people(job["description"], name)
            stats["job_post"] = len(found)
            for f in found:
                book.add(f.name, source="job_post", title=f.title, url=job.get("url"), founder=f.founder,
                         hiring_manager=f.hiring_manager, note=f.note)
            if domain and job.get("url") and site_key(job["url"]) == site_key(domain):
                for addr in find_emails(job["description"]):
                    if site_key(addr.rsplit("@", 1)[-1]) == site_key(domain):
                        published.setdefault(addr, job["url"])
        for addr, url in published.items():
            c = book.by_email(addr) or book.match_email(addr, domain)
            if c is not None:
                c.set_email(addr, "verified", 0.95, "team_page")
                if {"url": url, "note": "email published on the company's own site"} not in c.evidence:
                    c.evidence.append({"url": url, "note": "email published on the company's own site"})

        _search_people(store, settings, _search_client(settings, search, client, offline), book, company, bucket,
                       stats, skipped)
        fnd = _finder(settings, finder, client, offline)
        pattern = _hunter_people(store, settings, fnd, book, domain, stats, skipped) if fnd and domain else None
        if pattern is None:
            pattern = _published_pattern(book, published)
        top = rank([c for c in book.people.values() if valid_name(c.name, name) or c.contact], bucket, hints)
        top = top[:MAX_PEOPLE]
        _emails_for(store, settings, top, fnd, api, domain, pattern, existing)

    ids = _write(store, company["id"], top, existing)
    events.log(store, "people_found", company_id=company["id"], job_id=job["id"] if job else None, count=len(ids),
               people=[{"contact_id": i, "name": c.name, "title": c.title, "email_status": c.email_status or "unknown",
                        "sources": sorted(c.sources)} for i, c in zip(ids, top)],
               size=bucket, hints=hints, skipped=skipped, **stats)
    log.info("people for %s: %d kept (%s)", name, len(ids), ", ".join(c.name for c in top))
    return ids


def _search_people(store: Any, settings: Any, client: Any, book: Book, company: dict, bucket: str,
                   stats: dict[str, Any], skipped: list[str]) -> None:
    if client is None:
        skipped.append("search not configured")
        return
    name = str(company.get("name") or "")
    queries = [f'"{name}" founder OR CEO OR CTO',
               f'"{name}" "head of engineering" OR "head of AI" OR "VP engineering"']
    for i, q in enumerate(queries):
        named = sum(1 for c in book.people.values() if c.sources - {"existing"})
        if i == 1 and bucket == "small" and named >= 2:
            break
        try:
            results = search_web(store, settings, q, count=8, client=client, company_id=company.get("id"))
        except SearchCapReached:
            skipped.append("search: daily cap reached")
            return
        except SearchError as exc:
            skipped.append(f"search failed: {short(str(exc), 120)}")
            return
        stats["search_results"] += len(results)
        for r in results:
            li = is_linkedin(r.get("url"))
            for f in search_result_people(r, name):
                if li:      # kept as a link + snippet for the owner; LinkedIn is never requested
                    book.add(f.name, source="search", title=f.title, founder=f.founder,
                             note="LinkedIn search result (link kept in profile_urls, never opened)",
                             profile={"url": r["url"], "title": short(r.get("title"), 160),
                                      "snippet": short(r.get("snippet"), 300)})
                else:
                    book.add(f.name, source="search", title=f.title, url=r.get("url"), founder=f.founder,
                             note=f"search result: {short(r.get('title'), 100)}")


def _hunter_people(store: Any, settings: Any, fnd: Any, book: Book, domain: str, stats: dict[str, Any],
                   skipped: list[str]) -> str | None:
    """People and addresses Hunter knows for the domain; returns the domain's email pattern if Hunter has one."""
    data = finder_call(store, settings, fnd, "domain-search", lambda: fnd.domain_search(domain))
    if data is None:
        skipped.append("email finder: daily cap reached or the finder failed")
        return None
    stats["hunter"] += 1
    for e in data.get("emails") or []:
        if not isinstance(e, dict) or (e.get("type") or "personal") != "personal":
            continue
        addr = str(e.get("value") or "").lower()
        full = " ".join(x for x in (e.get("first_name"), e.get("last_name")) if x)
        if not valid_email(addr) or not full:
            continue
        sources = [s.get("uri") for s in e.get("sources") or [] if isinstance(s, dict) and s.get("uri")
                   and not is_linkedin(s.get("uri"))]
        c = book.by_email(addr) or book.add(full, source="hunter", title=e.get("position") or None,
                                             url=sources[0] if sources else None, note="Hunter domain search")
        if c is None:
            continue
        conf = e.get("confidence")
        c.set_email(addr, "risky", round(float(conf) / 100, 2) if isinstance(conf, (int, float)) else None, "hunter")
    pattern = data.get("pattern")
    return str(pattern) if pattern else None


def _published_pattern(book: Book, published: dict[str, str]) -> str | None:
    for c in book.people.values():
        if c.email in published:
            p = pattern_of(c.email, *name_parts(c.name))
            if p:
                return p
    return None


def _emails_for(store: Any, settings: Any, top: list[Candidate], fnd: Any, api: Api, domain: str | None,
                pattern: str | None, existing: list[dict]) -> None:
    """Best available address for each kept person: published > Hunter (top 2) > pattern guess with MX."""
    mode = getattr(settings.people, "email_finder", "pattern")
    taken = {str(r["email"]).lower() for r in existing if r.get("email")}
    mx_memo: dict[str, Any] = {}
    for i, c in enumerate(top):
        if c.email_status == "verified" or (c.contact and _owner_owned(c.contact) and c.email):
            taken.add(c.email or "")
            continue
        first_name, last = name_parts(c.name)
        if fnd is not None and domain and i < 2:
            if c.email is None:
                data = finder_call(store, settings, fnd, "email-finder",
                                   lambda f=first_name, l=last, d=domain: fnd.email_finder(f, l, d))
                addr = str((data or {}).get("email") or "").lower()
                if valid_email(addr) and addr not in taken:
                    verdict = status_from_hunter({**((data or {}).get("verification") or {}),
                                                  "score": (data or {}).get("score")})
                    status, conf = verdict or ("risky", None)
                    c.set_email(addr, status, conf, "hunter")
            if c.email and c.email_source == "hunter" and c.email_status != "verified":
                res = finder_call(store, settings, fnd, "email-verifier", lambda e=c.email: fnd.verify(e))
                verdict = status_from_hunter(res)
                if verdict:
                    # The verifier's answer about this very address is the check itself, so it may also lower the
                    # finder's provisional status: Hunter `invalid` means invalid (CONTRACTS §14), not risky.
                    c.email_status, c.email_confidence, c.email_source = verdict[0], verdict[1], "hunter"
        if c.email is None and domain and mode != "none":
            options = [apply_pattern(pattern, first_name, last, domain), *guess_emails(first_name, last, domain)]
            guesses = [g for g in options if g and g not in taken]
            if guesses:
                mx = lookup_mx(api, domain, mx_memo).mx
                if mx:
                    c.set_email(guesses[0], "risky", 0.5 if pattern else 0.3, "pattern+mx")
                elif mx is False:
                    c.email_status, c.email_source = "invalid", "pattern"
        if c.email:
            taken.add(c.email)


def _write(store: Any, company_id: int, top: list[Candidate], existing: list[dict]) -> list[int]:
    taken = {str(r["email"]).lower(): r["id"] for r in existing if r.get("email")}
    ids: list[int] = []
    for c in top:
        if c.contact is not None:
            vals = _update_values(c, c.contact, taken)
            if vals:
                store.update("contacts", {"id": c.contact["id"]}, vals)
                if vals.get("email"):
                    taken[vals["email"]] = c.contact["id"]
            ids.append(int(c.contact["id"]))
            continue
        row = store.insert("contacts", [_new_row(c, company_id, taken)])[0]
        if row.get("email"):
            taken[str(row["email"]).lower()] = row["id"]
        ids.append(int(row["id"]))
    return ids


def _published_on_site(store: Any, email: str) -> str | None:
    """URL of a stored company page (or a team-page contact) that shows this address on the email's own site."""
    domain = email.rsplit("@", 1)[-1]
    for doc in store.select("documents", {"kind": "company_page", "content": ("ilike", f"%{email}%")}):
        if email in (doc.get("content") or "").lower() and doc.get("source_url") and \
                site_key(doc["source_url"]) == site_key(domain):
            return doc["source_url"]
    for row in store.select("contacts", {"email": email}):
        if row.get("email_source") == "team_page" and row.get("email_status") == "verified":
            evidence = [e.get("url") for e in row.get("evidence") or [] if isinstance(e, dict) and e.get("url")]
            return evidence[0] if evidence else "team_page"
    return None


def verify_email(store: Any, settings: Any, email: str, *, http: Any = None, finder: Any = None) -> dict:
    """{"status": verified|risky|invalid|unknown, "confidence": 0-1, "source"} for one address (CONTRACTS §14).

    Order: the person emailed the owner -> published on the company's own site -> Hunter verifier (if keyed and under
    `caps.email_finder_per_day`) -> MX lookup over DNS-over-HTTPS. No SMTP probing.
    """
    addr = (email or "").strip().lower()
    if not valid_email(addr):
        return {"status": "invalid", "confidence": 0.0, "source": "syntax"}
    if addr in inbound_addresses(store):
        return {"status": "verified", "confidence": 1.0, "source": "reply"}
    if _published_on_site(store, addr):
        return {"status": "verified", "confidence": 0.95, "source": "team_page"}
    domain = clean_domain(addr.rsplit("@", 1)[-1]) or addr.rsplit("@", 1)[-1]
    with open_client(settings, http) as (client, offline):
        fnd = _finder(settings, finder, client, offline)
        if fnd is not None:
            verdict = status_from_hunter(finder_call(store, settings, fnd, "email-verifier", lambda: fnd.verify(addr)))
            if verdict:
                return {"status": verdict[0], "confidence": verdict[1], "source": fnd.name}
        mx = lookup_mx(Api(client, settings.user_agent, throttle=throttle_for(offline)), domain).mx
    if mx is None:
        return {"status": "unknown", "confidence": 0.0, "source": "dns_error"}
    return {"status": "risky", "confidence": 0.3, "source": "mx"} if mx else \
        {"status": "invalid", "confidence": 0.0, "source": "mx"}


__all__ = ["Candidate", "CapReached", "FakeFinder", "FinderError", "Found", "HunterFinder", "MAX_PEOPLE", "find",
           "get_finder", "guess_emails", "people_pages", "verify_email"]
