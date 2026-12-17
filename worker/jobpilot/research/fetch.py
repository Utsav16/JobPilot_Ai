"""Polite HTTP fetching for research (CONTRACTS §9): robots.txt, <= 1 request/second per host, our user agent.

- robots.txt is fetched once per origin and applied to every URL, including each redirect hop.
- Throttling is per host and also covers the robots.txt request itself.
- Redirects are followed manually (max 5) so robots and host checks apply to the final URL too.
- Non-public hosts (localhost, private/link-local IP literals, *.local/*.internal) are refused: company websites come
  from job boards and pages we do not control, and must not be able to point research at internal services.
- LinkedIn (linkedin.com and every subdomain, lnkd.in, licdn.com) is never requested, not even its robots.txt:
  `get` returns None and records the skip as "linkedin"; the low-level request raises `LinkedInBlocked`.
- Bodies are capped (2 MB) and decoded leniently; only URLs are logged, never headers (they may hold a token).
- `throttle=search.net.THROTTLE` shares the per-host limit with every other v2 helper in the process (verify, people);
  without it the fetcher keeps its own per-instance limit (v1 behaviour).
"""
from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator
from urllib.parse import urljoin, urlsplit

import httpx

from ..search.net import LinkedInBlocked, Throttle, as_httpx, is_linkedin, is_public_host, refuse_linkedin
from .robots import Robots

log = logging.getLogger(__name__)

_sleep = time.sleep          # patched in tests (virtual time)
_clock = time.monotonic
_REDIRECTS = (301, 302, 303, 307, 308)


@dataclass
class Fetched:
    url: str
    final_url: str
    status: int
    content_type: str
    text: str


class Fetcher:
    """GET with robots.txt, per-host rate limiting, redirect checks and size limits."""

    def __init__(self, http: httpx.Client, user_agent: str, *, min_interval: float = 1.0,
                 max_bytes: int = 2_000_000, max_redirects: int = 5, throttle: Throttle | None = None):
        self.http = http
        self.user_agent = user_agent
        self.min_interval = min_interval
        self.max_bytes = max_bytes
        self.max_redirects = max_redirects
        self.throttle = throttle
        self._last: dict[str, float] = {}
        self._robots: dict[str, Robots] = {}
        self.robots_state: dict[str, str] = {}      # origin -> "ok" | "missing" (4xx) | "unreachable" (5xx/network)
        self.requests = 0
        self.skipped: list[tuple[str, str]] = []    # (url, reason) for summaries and tests

    def _throttle(self, host: str) -> None:
        if self.throttle is not None:
            self.throttle.wait(host)
            return
        last = self._last.get(host)
        if last is not None:
            wait = self.min_interval - (_clock() - last)
            if wait > 0:
                _sleep(wait)
        self._last[host] = _clock()

    def _raw(self, url: str, headers: dict | None = None) -> httpx.Response | None:
        refuse_linkedin(url)                     # defence in depth: get() already skips LinkedIn
        host = (urlsplit(url).hostname or "").lower()
        self._throttle(host)
        self.requests += 1
        try:
            return self.http.get(url, headers={"User-Agent": self.user_agent, **(headers or {})},
                                 follow_redirects=False, timeout=20.0)
        except httpx.HTTPError as exc:
            log.info("fetch failed %s: %s", url, type(exc).__name__)
            return None

    def robots_for(self, url: str) -> Robots:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}".lower()
        cached = self._robots.get(origin)
        if cached is not None:
            return cached
        target = origin + "/robots.txt"
        robots = Robots.allow_all()
        state = "missing"
        for _ in range(self.max_redirects + 1):
            if is_linkedin(target):                  # a robots.txt redirect into LinkedIn: never follow it
                robots, state = Robots.disallow_all(), "unreachable"
                break
            resp = self._raw(target)
            if resp is None or resp.status_code >= 500:
                robots = Robots.disallow_all()       # unreachable: assume complete disallow (RFC 9309 §2.3.1.4)
                state = "unreachable"
                break
            if resp.status_code in _REDIRECTS and resp.headers.get("location"):
                target = urljoin(target, resp.headers["location"])
                continue
            if resp.status_code == 200:
                robots = Robots.parse(resp.text[:500_000])
                state = "ok"
            break                                    # 4xx (or too many redirects): unavailable -> allow
        self._robots[origin] = robots
        self.robots_state[origin] = state
        return robots

    def allowed(self, url: str) -> bool:
        return self.robots_for(url).allowed(url, self.user_agent)

    def get(self, url: str, *, headers: dict | None = None) -> Fetched | None:
        """Fetch a URL politely; None when blocked by robots/host rules, on errors or on non-200 responses."""
        current = url
        for _ in range(self.max_redirects + 1):
            parts = urlsplit(current)
            if is_linkedin(parts.hostname):
                self.skipped.append((current, "linkedin"))
                log.warning("refusing to fetch %s: LinkedIn is never fetched (CONTRACTS §14)", parts.hostname)
                return None
            if parts.scheme not in ("http", "https") or not is_public_host(parts.hostname):
                self.skipped.append((current, "host"))
                return None
            if not self.allowed(current):
                self.skipped.append((current, "robots"))
                log.info("robots.txt disallows %s", current)
                return None
            resp = self._raw(current, headers)
            if resp is None:
                self.skipped.append((current, "error"))
                return None
            if resp.status_code in _REDIRECTS and resp.headers.get("location"):
                current = urljoin(current, resp.headers["location"])
                continue
            if resp.status_code != 200:
                self.skipped.append((current, f"http {resp.status_code}"))
                return None
            body = resp.content[: self.max_bytes]
            encoding = resp.encoding or "utf-8"
            try:
                text = body.decode(encoding, errors="replace")
            except LookupError:
                text = body.decode("utf-8", errors="replace")
            return Fetched(url=url, final_url=current, status=200,
                           content_type=resp.headers.get("content-type", ""), text=text)
        self.skipped.append((url, "redirects"))
        return None


@contextmanager
def open_client(settings: Any, http: Any = None, *,
                sites: dict[str, str] | None = None) -> Iterator[tuple[httpx.Client, bool]]:
    """Yield (httpx client, offline) for one unit of work.

    A caller's client (tests, the runtime's `clients["http"]`) is used as is and never closed here. Without one,
    offline runs (fake LLM) get the synthetic web from `research.offline` so nothing leaves the process; live runs
    get a real client with timeouts, closed at the end.
    """
    client = as_httpx(http)
    if client is not None:
        yield client, False
        return
    if settings.llm.provider == "fake":
        from .offline import offline_http

        client, offline = offline_http(sites or {}), True
    else:
        client, offline = httpx.Client(timeout=httpx.Timeout(20.0, connect=10.0)), False
    try:
        yield client, offline
    finally:
        client.close()


__all__ = ["Fetched", "Fetcher", "LinkedInBlocked", "is_public_host", "open_client"]
