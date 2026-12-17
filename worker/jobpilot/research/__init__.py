"""Company research (CONTRACTS §4): `run(store, settings, *, company_ids=None, limit=None, http=None) -> [brief ids]`.

For each target company (explicit `company_ids`, else shortlisted/pursued companies without a brief from the last
14 days; pursued first), up to `caps.research_per_day` briefs per local day:
1. fetch public sources politely (see `research.sources`; robots.txt, <= 1 request/second/host, page cap);
2. ask the LLM (`task="research"`) for a brief with every outside text wrapped as untrusted;
3. keep only what can be traced: problems/recent/team must cite a URL we actually fetched (or that a feed/API we
   fetched returned), team names must appear in fetched text, fit items must use existing public fact ids;
4. store the brief, update the company's stage/domain_tags/website, ingest brief + pages into RAG, log events.
Research only reads: it never writes outreach and never sends anything (CONTRACTS §9).

`http`: an httpx.Client (tests and the demo pass a MockTransport client). With `http=None` and the fake LLM, a
synthetic offline web is used so offline runs never touch the network.

v2 (CONTRACTS §14): with a search client (`search=` or `search.get_client(settings)`; FakeSearch or nothing when
offline) the brief also gets search results for recent news / funding / launches and the founders' public talks and
posts, and a GitHub org found through search when the site links none. They are extra **untrusted** sources with
URLs; v1's checks still hold (cited URLs must be fetched or returned, team names must appear in fetched page text).
Without a search client research behaves exactly as v1.
"""
from __future__ import annotations

import logging
from collections import Counter
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx

from .. import ai, rag
from ..ai.guard import injection_signals
from ..ai.support import first, local_day_start, log_event, select_since, utcnow
from ..ai.textutil import iter_unique, short, site_key, url_key, urls as find_urls
from ..rag.profile import Profile, load_profile
from ..schema import ENUMS
from ..search import FakeSearch, get_client
from .fetch import Fetcher
from .offline import offline_http, slug
from .prompts import BRIEF_SCHEMA, RESEARCH_PROMPT_VERSION, RESEARCH_PROMPT_VERSION_V2, RESEARCH_SYSTEM, build_prompt
from .sources import (Collected, collect_site, github, github_org_from_pages, github_org_from_search, google_news,
                      hn_launches, search_sources)

log = logging.getLogger(__name__)

FRESH_DAYS = 14
_STAGES = set(ENUMS[("companies", "stage")])
_NOT_COMPANY_SITES = {"greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "smartrecruiters.com",
                      "linkedin.com", "twitter.com", "x.com", "facebook.com", "instagram.com", "youtube.com",
                      "glassdoor.com", "indeed.com", "wellfound.com", "ycombinator.com", "google.com", "goo.gl",
                      "bit.ly", "github.com", "medium.com", "notion.so", "notion.site", "remoteok.com",
                      "remotive.com", "eeoc.gov", "w3.org"}


def _as_httpx(http: Any) -> httpx.Client | None:
    if http is None or isinstance(http, httpx.Client):
        return http
    inner = getattr(http, "_client", None) or getattr(http, "client", None)
    if isinstance(inner, httpx.Client):
        return inner
    raise TypeError(f"research.run(http=...) expects an httpx.Client, not {type(http).__name__}")


def _scores(store: Any, job_ids: list[int]) -> dict[int, float]:
    if not job_ids:
        return {}
    return {m["job_id"]: float(m.get("score") or 0) for m in store.select("matches", {"job_id": ("in", job_ids)})}


def best_job(store: Any, company_id: int) -> dict | None:
    """The company's most relevant job: pursuing > applied > shortlisted, then match score."""
    jobs = store.select("jobs", {"company_id": company_id})
    if not jobs:
        return None
    scores = _scores(store, [j["id"] for j in jobs])
    rank = {"pursuing": 0, "applied": 1, "shortlisted": 2}
    jobs.sort(key=lambda j: (rank.get(j.get("status"), 3), -scores.get(j["id"], 0.0), j["id"]))
    return jobs[0]


def _targets(store: Any, company_ids: list[int] | None) -> list[tuple[dict, dict | None]]:
    if company_ids:
        ids = iter_unique(int(i) for i in company_ids)
        by_id = {c["id"]: c for c in store.select("companies", {"id": ("in", ids)})}
        return [(by_id[i], best_job(store, i)) for i in ids if i in by_id]
    jobs = store.select("jobs", {"status": ("in", ["pursuing", "shortlisted"]), "company_id": ("not_null", True)})
    scores = _scores(store, [j["id"] for j in jobs])
    jobs.sort(key=lambda j: (j["status"] != "pursuing", -scores.get(j["id"], 0.0), j["id"]))
    fresh = {b["company_id"] for b in select_since(store, "briefs", "created_at", utcnow() - timedelta(days=FRESH_DAYS))}
    out, seen = [], set()
    for j in jobs:
        cid = j["company_id"]
        if cid in seen or cid in fresh:
            continue
        seen.add(cid)
        company = first(store.select("companies", {"id": cid}, limit=1))
        if company:
            out.append((company, j))
    return out


def resolve_website(company: dict, job: dict | None) -> str | None:
    """Company site from the company row, else the most-linked non-ATS site in the job description."""
    if company.get("website"):
        w = str(company["website"]).strip()
        return w if "://" in w else f"https://{w}"
    if company.get("domain"):
        return f"https://{str(company['domain']).strip().strip('/')}/"
    hosts: Counter[str] = Counter()
    for u in find_urls((job or {}).get("description") or ""):
        host = urlsplit(u).hostname
        if host and site_key(host) not in _NOT_COMPANY_SITES:
            hosts[host.removeprefix("www.")] += 1
    return f"https://{hosts.most_common(1)[0][0]}/" if hosts else None


def _clean_brief(data: dict, collected: Collected, job: dict | None, profile: Profile) -> tuple[dict, dict]:
    """Keep only traceable items; returns (brief fields, counts of dropped items)."""
    allowed_list = collected.source_urls() + ([job["url"]] if job and job.get("url") else [])
    allowed = {url_key(u): u for u in allowed_list}

    def known(u: str | None) -> str | None:
        return allowed.get(url_key(u)) if u else None

    page_text = "\n".join(p.page.text for p in collected.pages).lower()
    recent = [{**r, "url": known(r["url"])} for r in data.get("recent", []) if known(r.get("url"))]
    titles = {r["title"].lower() for r in recent}
    extra = ([{"title": n["title"], "url": collected.news_url, "date": n["date"]} for n in collected.news]
             + [{"title": i["title"], "url": i["url"], "date": i["date"]} for i in collected.feed_items]
             + [{"title": h["title"], "url": h["url"], "date": h["date"]} for h in collected.hn]
             + [{"title": r["title"], "url": r["url"], "date": r.get("published") or ""} for r in collected.search
                if r.get("kind") in ("news", "talks") and r.get("title")])
    for item in extra:
        if len(recent) >= 5:
            break
        if item["url"] and item["title"].lower() not in titles:
            recent.append(item)
            titles.add(item["title"].lower())
    problems = [{**p, "evidence_url": known(p["evidence_url"])} for p in data.get("problems", [])
                if known(p.get("evidence_url"))]
    team = [{**t, "source_url": known(t["source_url"])} for t in data.get("team", [])
            if known(t.get("source_url")) and t.get("name") and t["name"].lower() in page_text]
    fit = [f for f in data.get("fit", []) if (fact := profile.get(f.get("fact_id"))) and fact.public]
    cited = [r["url"] for r in recent] + [p["evidence_url"] for p in problems] + [t["source_url"] for t in team]
    sources = iter_unique(cited + [known(u) for u in data.get("sources", []) if known(u)] + allowed_list)
    tags = iter_unique(t.strip().lower() for t in data.get("domain_tags", []) if t and t.strip())[:6]
    stage = data.get("stage") if data.get("stage") in _STAGES else "unknown"
    brief = {"summary": (data.get("summary") or "").strip() or "No summary.", "product": (data.get("product") or "").strip(),
             "recent": recent, "problems": problems, "team": team, "fit": fit, "sources": sources,
             "stage": stage, "domain_tags": tags}
    dropped = {"recent": len(data.get("recent", [])) - len([r for r in data.get("recent", []) if known(r.get("url"))]),
               "problems": len(data.get("problems", [])) - len(problems), "team": len(data.get("team", [])) - len(team),
               "fit": len(data.get("fit", [])) - len(fit)}
    return brief, dropped


def brief_text(company: dict, brief: dict) -> str:
    """Readable brief for RAG and prompts."""
    lines = [f"# {company['name']} brief", brief.get("summary", ""), f"Product: {brief.get('product', '')}"]
    lines += [f"- Problem: {p['problem']} (evidence: {p['evidence_url']})" for p in brief.get("problems") or []]
    lines += [f"- Recent: {r['title']} ({r.get('date', '')}) {r['url']}" for r in brief.get("recent") or []]
    lines += [f"- Team: {t['name']}, {t['role']}" for t in brief.get("team") or []]
    return "\n".join(x for x in lines if x)


def _update_company(store: Any, company: dict, brief: dict, website: str | None, trusted_site: bool) -> None:
    updates: dict[str, Any] = {}
    if (company.get("stage") in (None, "", "unknown")) and brief["stage"] != "unknown":
        updates["stage"] = brief["stage"]
    tags = iter_unique(list(company.get("domain_tags") or []) + brief["domain_tags"])[:8]
    if tags != list(company.get("domain_tags") or []):
        updates["domain_tags"] = tags
    if trusted_site and website and not company.get("website"):
        updates["website"] = website
        if not company.get("domain"):
            updates["domain"] = (urlsplit(website).hostname or "").removeprefix("www.") or None
    if updates:
        store.update("companies", {"id": company["id"]}, updates)


def research_company(store: Any, settings: Any, fetcher: Fetcher, profile: Profile, company: dict,
                     job: dict | None, *, offline_site: bool = False, search: Any = None) -> int:
    """Research one company and store its brief; returns the brief id. `search`: v2 search client or None."""
    website = resolve_website(company, job)
    trusted_site = website is not None
    if website is None and offline_site:
        website = f"https://{slug(company['name'])}.example/"
    collected = Collected()
    if website:
        collected.pages, collected.feed_items = collect_site(fetcher, website,
                                                             int(settings.caps.fetch_pages_per_company))
    collected.news_url, collected.news = google_news(fetcher, company["name"])
    org = github_org_from_pages(collected.pages)
    if org:
        collected.github_org = org
        collected.repos, collected.issues = github(fetcher, org, settings.github_token)
    collected.hn_url, collected.hn = hn_launches(fetcher, company["name"])
    if search is not None:
        collected.search, orgs, collected.search_skipped = search_sources(store, settings, search, company)
        if not collected.github_org and orgs:
            site = collected.pages[0].url if collected.pages else website
            org = github_org_from_search(fetcher, orgs, company, site, settings.github_token)
            if org:
                collected.github_org = org
                collected.repos, collected.issues = github(fetcher, org, settings.github_token)

    facts = profile.usable(("fact", "project", "story"))
    prompt = build_prompt(company=company, job=job, facts=facts, domains=list(settings.preferences.domain_edge),
                          collected=collected)
    res = ai.call(store, settings, task="research", system=RESEARCH_SYSTEM, prompt=prompt, schema=BRIEF_SCHEMA,
                  max_tokens=2500,
                  prompt_version=RESEARCH_PROMPT_VERSION_V2 if collected.search else RESEARCH_PROMPT_VERSION)
    brief, dropped = _clean_brief(res.data or {}, collected, job, profile)
    row = store.insert("briefs", [{"company_id": company["id"], "job_id": job["id"] if job else None,
                                   "summary": brief["summary"], "product": brief["product"],
                                   "recent": brief["recent"], "problems": brief["problems"], "team": brief["team"],
                                   "fit": brief["fit"], "sources": brief["sources"], "model": res.model}])[0]
    home = collected.pages[0].url if collected.pages else website
    _update_company(store, company, brief, home, trusted_site)
    try:
        rag.ingest_document(store, settings, kind="brief", title=f"brief {company['id']}: {company['name']}",
                            content=brief_text(company, brief), company_id=company["id"],
                            meta={"brief_id": row["id"]})
        for p in collected.pages:
            rag.ingest_document(store, settings, kind="company_page", title=short(p.url, 300),
                                content=f"{p.page.title}\n{p.page.text}"[:20000], company_id=company["id"],
                                source_url=p.url, meta={"label": p.label})
    except ai.BudgetExceeded:
        raise
    except Exception as exc:  # retrieval is secondary: keep the brief, surface the problem
        log_event(store, "error", company_id=company["id"], stage="research.ingest", error=short(str(exc), 300))

    flags = [(p.url, injection_signals(p.page.text)) for p in collected.pages]
    if job and job.get("description"):
        flags.append((job.get("url") or "job description", injection_signals(job["description"])))
    skipped = Counter(reason for _, reason in fetcher.skipped)
    log_event(store, "researched", company_id=company["id"], job_id=job["id"] if job else None, brief_id=row["id"],
              pages=len(collected.pages), news=len(collected.news), repos=len(collected.repos),
              issues=len(collected.issues), hn=len(collected.hn), sources=len(brief["sources"]),
              dropped=dropped, skipped=dict(skipped), model=res.model, search=len(collected.search),
              **({"search_skipped": collected.search_skipped} if collected.search_skipped else {}))
    for url, signals in flags:
        if signals:
            log_event(store, "note", company_id=company["id"], kind="prompt_injection_warning", url=url,
                      signals=signals[:3])
    log.info("researched %s: brief %s (%d pages, %d sources)", company["name"], row["id"], len(collected.pages),
             len(brief["sources"]))
    return int(row["id"])


def run(store: Any, settings: Any, *, company_ids: list[int] | None = None, limit: int | None = None,
        http: Any = None, search: Any = None) -> list[int]:
    """Research up to `caps.research_per_day` companies today; returns the new brief ids.

    `search` (v2, optional keyword): a SearchClient; None -> `search.get_client(settings)`, or FakeSearch / nothing
    in offline runs (fake LLM without an http client), so offline research never reaches a real search API.
    """
    done_today = len(select_since(store, "briefs", "created_at", local_day_start(settings)))
    room = max(int(settings.caps.research_per_day) - done_today, 0)
    n = room if limit is None else min(int(limit), room)
    if n <= 0:
        log.info("research: daily cap reached (%d today)", done_today)
        return []
    targets = _targets(store, company_ids)[:n]
    if not targets:
        return []
    client = _as_httpx(http)
    own_client = client is None
    offline = own_client and settings.llm.provider == "fake"
    if offline:
        sites = {}
        for company, job in targets:
            site = resolve_website(company, job) or f"https://{slug(company['name'])}.example/"
            sites[(urlsplit(site).hostname or "").lower()] = company["name"]
        client = offline_http(sites)
    elif own_client:
        client = httpx.Client(timeout=httpx.Timeout(20.0, connect=10.0))
    fetcher = Fetcher(client, settings.user_agent)
    profile = load_profile(settings, required=False)
    if search is None:
        search = ((FakeSearch() if settings.search.provider == "fake" else None) if offline
                  else get_client(settings, http=client))
    out: list[int] = []
    try:
        for company, job in targets:
            try:
                out.append(research_company(store, settings, fetcher, profile, company, job, offline_site=offline,
                                            **({"search": search} if search is not None else {})))
            except ai.BudgetExceeded:
                raise
            except Exception as exc:  # one company failing must not stop the others; the error is visible
                log.warning("research failed for %s: %s", company.get("name"), exc)
                log_event(store, "error", company_id=company["id"], stage="research", error=short(str(exc), 300))
    finally:
        if own_client:
            client.close()
    return out


__all__ = ["FRESH_DAYS", "best_job", "brief_text", "offline_http", "research_company", "resolve_website", "run"]
