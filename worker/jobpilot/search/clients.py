"""Search providers behind one small interface (CONTRACTS §14).

    client.search(query, *, count=5, freshness=None, kind="web") -> [{"title","url","snippet","published","source"}]

- `BraveSearch`: GET https://api.search.brave.com/res/v1/web/search (and /res/v1/news/search for kind="news"),
  key in the `X-Subscription-Token` header; `freshness` pd/pw/pm/py; web `count` <= 20, news <= 50.
- `TavilySearch`: POST https://api.tavily.com/search, key as `Authorization: Bearer tvly-…` (Tavily's documented
  auth; checked 17 Dec 2026), `topic` general/news, `time_range` day/week/month/year, `max_results` <= 20.
- `FakeSearch`: canned or synthetic results (tests, `--offline`, the demo); never touches the network.

Results are untrusted text from the open web: callers wrap snippets in `<untrusted>` before any prompt, and never
fetch LinkedIn URLs that a result points to.
"""
from __future__ import annotations

import html
import re
from datetime import datetime
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Protocol, runtime_checkable
from urllib.parse import urlsplit

import httpx

from ..ai.support import parse_ts
from ..ai.textutil import short, url_key
from .net import Api, NetError

KINDS = ("web", "news")
# provider-neutral freshness -> (Brave code, Tavily time_range)
FRESHNESS: dict[str, tuple[str, str]] = {"day": ("pd", "day"), "week": ("pw", "week"), "month": ("pm", "month"),
                                         "year": ("py", "year")}
_FRESH_ALIASES = {"pd": "day", "pw": "week", "pm": "month", "py": "year", "d": "day", "w": "week", "m": "month",
                  "y": "year", "past_day": "day", "past_week": "week", "past_month": "month", "past_year": "year"}
_TAG = re.compile(r"<[^>]+>")


class SearchError(RuntimeError):
    """A search could not be completed. The message names the provider and what to check, never the key."""


@runtime_checkable
class SearchClient(Protocol):
    name: str

    def search(self, query: str, *, count: int = 5, freshness: str | None = None,
               kind: str = "web") -> list[dict]:
        """Normalised results for one query."""


def normalize_freshness(value: Any) -> str | None:
    """'day' | 'week' | 'month' | 'year' | None (Brave codes pd/pw/pm/py are accepted too)."""
    if value in (None, ""):
        return None
    v = str(value).strip().lower()
    v = _FRESH_ALIASES.get(v, v)
    if v not in FRESHNESS:
        raise ValueError(f"freshness must be day, week, month or year (or pd/pw/pm/py), not {value!r}")
    return v


def clean(text: Any, limit: int = 500) -> str:
    """Plain text: tags stripped (Brave marks matches with <strong>), entities decoded, whitespace collapsed."""
    t = html.unescape(_TAG.sub("", str(text or "")))
    return short(" ".join(t.split()), limit)


def iso_date(value: Any) -> str | None:
    """'YYYY-MM-DD' from ISO timestamps, RFC 2822 dates or 'November 2, 2026'; None for '2 days ago' and junk."""
    if value in (None, ""):
        return None
    s = str(value).strip()
    ts = parse_ts(s) if re.match(r"^\d{4}-\d{2}-\d{2}", s) else None
    if ts is None:
        try:
            ts = parsedate_to_datetime(s)
        except (TypeError, ValueError, IndexError):
            ts = None
    if ts is None:
        for fmt in ("%B %d, %Y", "%b %d, %Y", "%d %B %Y", "%d %b %Y"):
            try:
                ts = datetime.strptime(s, fmt)
                break
            except ValueError:
                continue
    return ts.date().isoformat() if ts is not None else None


def site_of(url: str) -> str:
    """Host without 'www.' ('' when the URL has none)."""
    host = (urlsplit(url).hostname or "").lower() if url else ""
    return host[4:] if host.startswith("www.") else host


def make_result(title: Any, url: Any, snippet: Any = "", published: Any = None, source: Any = None) -> dict | None:
    """One result in the contract shape, or None for non-http(s) URLs."""
    link = str(url or "").strip()
    if not link.lower().startswith(("http://", "https://")):
        return None
    try:
        fallback = site_of(link)
    except ValueError:
        return None
    return {"title": clean(title, 200) or fallback, "url": link, "snippet": clean(snippet, 500),
            "published": iso_date(published), "source": clean(source, 80) or fallback}


def tidy(items: Any, count: int) -> list[dict]:
    """Normalise any client's output: contract keys only, http(s) only, unique URLs, at most `count`."""
    out: list[dict] = []
    seen: set[str] = set()
    for it in items or []:
        if not isinstance(it, dict):
            continue
        r = make_result(it.get("title"), it.get("url"), it.get("snippet", ""), it.get("published"), it.get("source"))
        if r is None or url_key(r["url"]) in seen:
            continue
        seen.add(url_key(r["url"]))
        out.append(r)
        if len(out) >= count:
            break
    return out


def _check_status(provider: str, status: int, env: str) -> None:
    if status == 200:
        return
    if status in (401, 403):
        raise SearchError(f"{provider} rejected the API key (HTTP {status}); check {env} in .env")
    if status in (429, 432, 433):
        raise SearchError(f"{provider} rate limit or plan quota reached (HTTP {status}); try again later")
    if status in (400, 422):
        raise SearchError(f"{provider} rejected the request (HTTP {status}); check the query and parameters")
    raise SearchError(f"{provider} search failed (HTTP {status})")


class BraveSearch:
    """Brave Search API client (web + news)."""

    name = "brave"
    WEB_URL = "https://api.search.brave.com/res/v1/web/search"
    NEWS_URL = "https://api.search.brave.com/res/v1/news/search"

    def __init__(self, api_key: str, *, user_agent: str, http: httpx.Client | None = None, timeout: float = 15.0):
        if not api_key:
            raise ValueError("BraveSearch needs an API key: set BRAVE_API_KEY in .env")
        self._key = api_key
        self.user_agent = user_agent
        self.http = http
        self.timeout = timeout

    def __repr__(self) -> str:
        return "BraveSearch(key=***)"

    def search(self, query: str, *, count: int = 5, freshness: str | None = None, kind: str = "web") -> list[dict]:
        fresh = normalize_freshness(freshness)
        news = kind == "news"
        params: dict[str, Any] = {"q": query, "count": max(1, min(int(count), 50 if news else 20))}
        if fresh:
            params["freshness"] = FRESHNESS[fresh][0]
        if not news:
            params["text_decorations"] = "false"
        headers = {"Accept": "application/json", "X-Subscription-Token": self._key}
        try:
            with Api(self.http, self.user_agent, timeout=self.timeout) as api:
                status, data = api.get_json(self.NEWS_URL if news else self.WEB_URL, params=params, headers=headers)
        except NetError as exc:
            raise SearchError(f"Brave search request failed: {exc}") from None
        _check_status("Brave", status, "BRAVE_API_KEY")
        data = data if isinstance(data, dict) else {}
        items = data.get("results") if news else (data.get("web") or {}).get("results")
        out = []
        for it in items or []:
            if not isinstance(it, dict):
                continue
            profile = it.get("profile") or {}
            meta = it.get("meta_url") or {}
            snippet = it.get("description") or " ".join(str(s) for s in (it.get("extra_snippets") or [])[:2])
            r = make_result(it.get("title"), it.get("url"), snippet, it.get("page_age") or it.get("age"),
                            profile.get("name") or meta.get("hostname"))
            if r:
                out.append(r)
        return out


class TavilySearch:
    """Tavily Search API client (topic general or news)."""

    name = "tavily"
    URL = "https://api.tavily.com/search"

    def __init__(self, api_key: str, *, user_agent: str, http: httpx.Client | None = None, timeout: float = 20.0):
        if not api_key:
            raise ValueError("TavilySearch needs an API key: set TAVILY_API_KEY in .env")
        self._key = api_key
        self.user_agent = user_agent
        self.http = http
        self.timeout = timeout

    def __repr__(self) -> str:
        return "TavilySearch(key=***)"

    def search(self, query: str, *, count: int = 5, freshness: str | None = None, kind: str = "web") -> list[dict]:
        fresh = normalize_freshness(freshness)
        body: dict[str, Any] = {"query": query, "max_results": max(1, min(int(count), 20)),
                                "search_depth": "basic", "topic": "news" if kind == "news" else "general",
                                "include_answer": False, "include_raw_content": False, "include_images": False,
                                "include_published_date": True}
        if fresh:
            body["time_range"] = FRESHNESS[fresh][1]
        try:
            with Api(self.http, self.user_agent, timeout=self.timeout) as api:
                status, data = api.post_json(self.URL, body, headers={"Authorization": f"Bearer {self._key}"})
        except NetError as exc:
            raise SearchError(f"Tavily search request failed: {exc}") from None
        _check_status("Tavily", status, "TAVILY_API_KEY")
        items = data.get("results") if isinstance(data, dict) else None
        out = []
        for it in items or []:
            if isinstance(it, dict):
                r = make_result(it.get("title"), it.get("url"), it.get("content"), it.get("published_date"))
                if r:
                    out.append(r)
        return out


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").lower()) or "company"


def synthetic_results(query: str, kind: str = "web") -> list[dict]:
    """Small deterministic results for `"<Company>" …` queries, on fictional `.example` hosts (offline demo)."""
    m = re.search(r'"([^"]{2,80})"', query or "")
    if not m:
        return []
    name, low = m.group(1), (query or "").lower()
    s = _slug(name)
    seed = {"title": f"{name} raises seed round to automate operations work",
            "url": f"https://startupdaily.example/news/{s}-seed-round",
            "snippet": f"{name} raised a seed round to automate back-office operations for logistics teams.",
            "published": "2026-11-03", "source": "Startup Daily"}
    if kind == "news":
        return [seed, {"title": f"{name} launches carrier email parsing",
                       "url": f"https://logisticsweekly.example/{s}-carrier-email-parsing",
                       "snippet": f"{name} made carrier email parsing generally available.",
                       "published": "2026-12-01", "source": "Logistics Weekly"}]
    if "site:github.com" in low:
        return [{"title": f"{s} · GitHub", "url": f"https://github.com/{s}",
                 "snippet": f"{name} has 3 public repositories.", "published": None, "source": "github.com"}]
    if any(w in low for w in ("founder", "ceo", "cto", "head of", "talk", "podcast")):
        return [{"title": f"Maya Iyer, co-founder and CEO of {name}, on agents for operations teams",
                 "url": f"https://opspodcast.example/episodes/{s}-maya-iyer",
                 "snippet": f"Maya Iyer, co-founder and CEO of {name}, explains how operations teams review "
                            "agent actions before they run.", "published": "2026-10-20", "source": "Ops Podcast"}]
    return [seed, {"title": f"{name} – company profile", "url": f"https://companydirectory.example/{s}",
                   "snippet": f"{name} builds AI agents for operations teams. Founded in 2024.", "published": None,
                   "source": "Company Directory"},
            {"title": name, "url": f"https://{s}.example/", "snippet": f"{name} builds AI agents for operations.",
             "published": None, "source": f"{s}.example"}]


class FakeSearch:
    """Canned results; records every call in `calls`. No network, no key.

    `results` maps a query (or "news:<query>") to a list of results, or is a callable `(query, kind) -> list`.
    Other queries get `synthetic_results` unless `synthesize=False` (then they return []).
    """

    name = "fake"

    def __init__(self, results: dict[str, list[dict]] | Callable[[str, str], list[dict]] | None = None, *,
                 synthesize: bool = True):
        self.results = results
        self.synthesize = synthesize
        self.calls: list[dict[str, Any]] = []

    def search(self, query: str, *, count: int = 5, freshness: str | None = None, kind: str = "web") -> list[dict]:
        self.calls.append({"query": query, "kind": kind, "count": count, "freshness": freshness})
        if callable(self.results):
            items = self.results(query, kind)
        elif isinstance(self.results, dict) and (f"{kind}:{query}" in self.results or query in self.results):
            items = self.results.get(f"{kind}:{query}", self.results.get(query))
        else:
            items = synthetic_results(query, kind) if self.synthesize else []
        return [dict(r) for r in (items or [])][: max(int(count), 0)]


__all__ = ["BraveSearch", "FRESHNESS", "FakeSearch", "KINDS", "SearchClient", "SearchError", "TavilySearch", "clean",
           "iso_date", "make_result", "normalize_freshness", "synthetic_results", "tidy"]
