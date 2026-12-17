"""Web and news search for verification, people finding and research (CONTRACTS §14).

    from jobpilot import search
    client = search.get_client(settings)                 # None when search.provider is none or the key is missing
    hits = search.web(store, settings, '"Acme Freight"', count=5, client=client)
    news = search.news(store, settings, '"Acme Freight" funding', freshness="year", client=client)
    # -> [{"title", "url", "snippet", "published", "source"}]

Rules:
- Each provider request writes one `ai_runs` row (task "search", model = provider, tokens and cost 0) and one
  `searched` event, and counts against `caps.search_queries_per_day` (`jobpilot.live.caps`). Past the cap,
  `SearchCapReached` is raised; callers treat search as "not checked" rather than "nothing found".
- Results are cached for 24 h under `settings.data_dir/cache/search/` (sha256 of provider + query); cache hits are
  free and make no request.
- Requests go through `search.net.Api`: our user agent, <= 1 request/second per host, timeouts, never LinkedIn.
- With no client configured, `web`/`news` return [] (search is optional everywhere).
Search only reads. Results are untrusted: callers wrap snippets in `<untrusted>` and never fetch LinkedIn results.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

import httpx

from .. import events
from ..ai.budget import log_run
from ..ai.textutil import short
from .cache import SearchCache, cache_key
from .clients import (BraveSearch, FakeSearch, SearchClient, SearchError, TavilySearch, clean, iso_date, make_result,
                      normalize_freshness, synthetic_results, tidy)
from .limits import CapReached, cap, runs_today
from .net import LinkedInBlocked, NetError, as_httpx, is_linkedin

log = logging.getLogger(__name__)

PROMPT_VERSION = "search-v1"     # ai_runs.prompt_version for search rows
MAX_QUERY_CHARS = 400            # Brave's documented maximum


class SearchCapReached(SearchError, CapReached):
    """`caps.search_queries_per_day` is used up for today."""


def get_client(settings: Any, *, http: Any = None) -> SearchClient | None:
    """The configured provider (`search.provider`: brave | tavily | fake | none), or None when off / no key."""
    provider = getattr(settings.search, "provider", "none")
    client = as_httpx(http)
    if provider == "fake":
        return FakeSearch()
    if provider == "brave":
        if not settings.brave_api_key:
            log.warning("search.provider is 'brave' but BRAVE_API_KEY is not set: search is off")
            return None
        return BraveSearch(settings.brave_api_key, user_agent=settings.user_agent, http=client)
    if provider == "tavily":
        if not settings.tavily_api_key:
            log.warning("search.provider is 'tavily' but TAVILY_API_KEY is not set: search is off")
            return None
        return TavilySearch(settings.tavily_api_key, user_agent=settings.user_agent, http=client)
    return None


def _cache(settings: Any) -> SearchCache:
    return SearchCache(Path(settings.data_dir) / "cache" / "search")


def _query(store: Any, settings: Any, query: str, *, kind: str, count: int, freshness: str | None,
           client: SearchClient | None, company_id: int | None, job_id: int | None) -> list[dict]:
    q = " ".join(str(query or "").split())[:MAX_QUERY_CHARS]
    if not q:
        raise ValueError("search query is empty")
    n = max(1, min(int(count), 20))
    fresh = normalize_freshness(freshness)
    client = client if client is not None else get_client(settings)
    if client is None:
        return []
    provider = str(getattr(client, "name", "") or type(client).__name__.lower())
    cache = _cache(settings)
    hit = cache.get(provider, kind, q, n, fresh)
    if hit is not None:
        return hit
    used = runs_today(store, settings, "search")
    limit = cap(store, settings, "search_queries_per_day")
    if used >= limit:
        log.info("search: daily cap reached (%d/%d)", used, limit)
        raise SearchCapReached("search_queries_per_day", limit, used)
    started = time.monotonic()
    meta: dict[str, Any] = {"kind": kind, "query": short(q, 200), "count": n, "freshness": fresh}
    try:
        results = tidy(client.search(q, count=n, freshness=fresh, kind=kind), n)
    except (SearchError, NetError, LinkedInBlocked, httpx.HTTPError) as exc:
        message = str(exc) if isinstance(exc, (SearchError, NetError, LinkedInBlocked)) else type(exc).__name__
        log_run(store, task="search", model=provider, prompt_version=PROMPT_VERSION,
                latency_ms=int((time.monotonic() - started) * 1000), ok=False, error=message,
                meta={**meta, "results": 0})
        if isinstance(exc, SearchError):
            raise
        raise SearchError(f"{provider} search failed: {message}") from None
    log_run(store, task="search", model=provider, prompt_version=PROMPT_VERSION,
            latency_ms=int((time.monotonic() - started) * 1000), ok=True, meta={**meta, "results": len(results)})
    cache.put(provider, kind, q, n, fresh, results)
    events.log(store, "searched", company_id=company_id, job_id=job_id, query=short(q, 200), provider=provider,
               kind=kind, results=len(results))
    return results


def web(store: Any, settings: Any, query: str, *, count: int = 5, freshness: str | None = None,
        client: SearchClient | None = None, company_id: int | None = None, job_id: int | None = None) -> list[dict]:
    """Web search: [{"title","url","snippet","published","source"}] (CONTRACTS §14).

    `client=None` uses `get_client(settings)`; with no provider configured the result is []. `freshness` is
    day | week | month | year. `company_id`/`job_id` only link the `searched` event to a timeline.
    Raises SearchCapReached past `caps.search_queries_per_day` and SearchError when the provider fails.
    """
    return _query(store, settings, query, kind="web", count=count, freshness=freshness, client=client,
                  company_id=company_id, job_id=job_id)


def news(store: Any, settings: Any, query: str, *, count: int = 5, freshness: str | None = None,
         client: SearchClient | None = None, company_id: int | None = None, job_id: int | None = None) -> list[dict]:
    """News search (Brave news endpoint, Tavily topic "news"); same contract, cache and cap as `web`."""
    return _query(store, settings, query, kind="news", count=count, freshness=freshness, client=client,
                  company_id=company_id, job_id=job_id)


__all__ = ["BraveSearch", "CapReached", "FakeSearch", "LinkedInBlocked", "PROMPT_VERSION", "SearchCache",
           "SearchCapReached", "SearchClient", "SearchError", "TavilySearch", "cache_key", "clean", "get_client",
           "is_linkedin", "iso_date", "make_result", "news", "normalize_freshness", "synthetic_results", "tidy",
           "web"]
