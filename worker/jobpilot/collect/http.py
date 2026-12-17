"""The one HTTP client the collectors use: identifies itself, waits ≥ 1 s between requests to a host, retries
transient failures with backoff, and honours robots.txt (CONTRACTS §9).

Why a wrapper instead of plain httpx: the politeness rules must hold for every source, and tests must be able to
run the whole collector against `httpx.MockTransport` without real sleeping (inject `sleep`/`clock`).

robots.txt follows RFC 9309, not `urllib.robotparser`: the stdlib parser ignores `*` wildcards (Remotive uses
`Disallow: /api/*`) and treats 401/403 as "disallow all" (Ashby's API host answers robots.txt with 401). RFC 9309
says 4xx = no rules, 5xx/unreachable = assume everything is disallowed.
"""
from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx

RETRY_STATUSES = {429, 500, 502, 503, 504}


class FetchError(RuntimeError):
    """A request failed for good (after retries) or returned a non-retryable HTTP error."""

    def __init__(self, url: str, message: str, status: int | None = None):
        super().__init__(f"{message} ({_safe_url(url)})")
        self.url = url
        self.status = status


class RobotsBlocked(FetchError):
    """robots.txt disallows the URL for our user agent (or could not be read, RFC 9309 §2.3.1.4)."""


def _safe_url(url: str) -> str:
    """URL without the query string: keeps error messages short and free of any tokens."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


# --------------------------------------------------------------------------------------------- robots.txt
@dataclass
class RobotsRules:
    """The rules of one robots.txt group that applies to us."""
    rules: list[tuple[bool, str]] = field(default_factory=list)   # (allow?, path pattern)
    crawl_delay: float | None = None

    @classmethod
    def allow_all(cls) -> RobotsRules:
        return cls()

    @classmethod
    def disallow_all(cls) -> RobotsRules:
        return cls([(False, "/")])

    @classmethod
    def parse(cls, text: str, agent: str) -> RobotsRules:
        """Pick the group for `agent` (product token, case-insensitive), else the merged `*` groups."""
        groups = _robots_groups(text)
        token = agent.lower()
        mine = [g for agents, g in groups if token in agents]
        chosen = mine or [g for agents, g in groups if "*" in agents]
        merged = cls()
        for g in chosen:
            merged.rules.extend(g.rules)
            if g.crawl_delay is not None:
                merged.crawl_delay = max(merged.crawl_delay or 0.0, g.crawl_delay)
        return merged

    def allowed(self, path: str) -> bool:
        """Longest matching rule wins; on a tie Allow wins; no match = allowed."""
        if path == "/robots.txt":
            return True
        best_len, best_allow = -1, True
        for allow, pattern in self.rules:
            if _robots_match(pattern, path):
                n = len(pattern)
                if n > best_len or (n == best_len and allow):
                    best_len, best_allow = n, allow
        return best_allow


def _robots_groups(text: str) -> list[tuple[set[str], RobotsRules]]:
    """Split robots.txt into (user-agents, rules) groups."""
    groups: list[tuple[set[str], RobotsRules]] = []
    agents: set[str] = set()
    current: RobotsRules | None = None
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if ":" not in line:
            continue
        key, value = (s.strip() for s in line.split(":", 1))
        key = key.lower()
        if key == "user-agent":
            if current is not None:            # a new group starts after rules
                agents, current = set(), None
            agents.add(value.lower())
            continue
        if not agents:
            continue
        if current is None:
            current = RobotsRules()
            groups.append((agents, current))
        if key in ("allow", "disallow") and value:
            current.rules.append((key == "allow", value))
        elif key == "crawl-delay" and re.fullmatch(r"\d+(\.\d+)?", value):   # malformed values are ignored
            current.crawl_delay = float(value)
    return groups


def _robots_match(pattern: str, path: str) -> bool:
    """RFC 9309 path matching with `*` (any sequence) and a trailing `$` (end of path)."""
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    rx = "".join(".*" if ch == "*" else re.escape(ch) for ch in body)
    return re.match(rx + ("$" if anchored else ""), path) is not None


# --------------------------------------------------------------------------------------------- client
class PoliteClient:
    """GET-only client with per-host rate limiting, retries and robots.txt checks."""

    def __init__(self, *, user_agent: str, client: httpx.Client | None = None,
                 transport: httpx.BaseTransport | None = None, min_interval: float = 1.0, retries: int = 3,
                 backoff: float = 1.0, timeout: float = 20.0, respect_robots: bool = True,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic):
        self.user_agent = user_agent
        self._owns = client is None
        self._client = client or httpx.Client(transport=transport, follow_redirects=True,
                                              timeout=httpx.Timeout(timeout, connect=min(10.0, timeout)))
        self.min_interval = min_interval
        self.retries = retries
        self.backoff = backoff
        self.respect_robots = respect_robots
        self._sleep = sleep
        self._clock = clock
        self._next_ok: dict[str, float] = {}
        self._robots: dict[str, RobotsRules | FetchError] = {}
        self.requests = 0

    @classmethod
    def from_settings(cls, settings: Any, **kw: Any) -> PoliteClient:
        return cls(user_agent=settings.user_agent, **kw)

    # -- public API
    def get(self, url: str, *, params: dict[str, Any] | None = None) -> httpx.Response:
        """GET with politeness rules; raises FetchError / RobotsBlocked."""
        host = urlsplit(url).netloc.lower()
        if self.respect_robots:
            self._check_robots(url, host)
        return self._get_with_retries(url, host, params)

    def get_json(self, url: str, *, params: dict[str, Any] | None = None) -> Any:
        resp = self.get(url, params=params)
        try:
            return resp.json()
        except ValueError as exc:
            raise FetchError(url, f"response is not JSON: {exc}", resp.status_code) from exc

    def close(self) -> None:
        if self._owns:
            self._client.close()

    def __enter__(self) -> PoliteClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # -- internals
    def _wait_turn(self, host: str) -> None:
        wait = self._next_ok.get(host, 0.0) - self._clock()
        if wait > 0:
            self._sleep(wait)

    def _interval(self, host: str) -> float:
        rules = self._robots.get(host)
        delay = rules.crawl_delay if isinstance(rules, RobotsRules) else None
        return max(self.min_interval, delay or 0.0)

    def _send(self, url: str, host: str, params: dict[str, Any] | None) -> httpx.Response:
        self._wait_turn(host)
        try:
            self.requests += 1
            return self._client.get(url, params=params,
                                    headers={"User-Agent": self.user_agent, "Accept": "application/json"})
        finally:
            self._next_ok[host] = self._clock() + self._interval(host)

    def _get_with_retries(self, url: str, host: str, params: dict[str, Any] | None) -> httpx.Response:
        last = "no attempt made"
        for attempt in range(self.retries + 1):
            delay = self.backoff * (2 ** attempt)
            try:
                resp = self._send(url, host, params)
            except httpx.TransportError as exc:
                last = f"{type(exc).__name__}: {exc}"
            else:
                if resp.status_code < 400:
                    return resp
                if resp.status_code not in RETRY_STATUSES:
                    raise FetchError(url, f"HTTP {resp.status_code}", resp.status_code)
                last = f"HTTP {resp.status_code}"
                delay = max(delay, _retry_after(resp))
            if attempt < self.retries:
                self._sleep(delay)
        raise FetchError(url, f"gave up after {self.retries + 1} attempts: {last}")

    def _check_robots(self, url: str, host: str) -> None:
        if host not in self._robots:
            self._robots[host] = self._load_robots(url, host)
        rules = self._robots[host]
        if isinstance(rules, FetchError):
            raise RobotsBlocked(url, f"robots.txt unreachable, so not fetching ({rules})")
        parts = urlsplit(url)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        if not rules.allowed(path):
            raise RobotsBlocked(url, "blocked by robots.txt")

    def _load_robots(self, url: str, host: str) -> RobotsRules | FetchError:
        parts = urlsplit(url)
        robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
        try:
            resp = self._send(robots_url, host, None)
        except httpx.TransportError as exc:
            return FetchError(robots_url, f"{type(exc).__name__}: {exc}")
        if resp.status_code >= 500:
            return FetchError(robots_url, f"HTTP {resp.status_code}", resp.status_code)
        if resp.status_code >= 400:
            return RobotsRules.allow_all()      # RFC 9309: "unavailable" means no restrictions
        agent = self.user_agent.split("/", 1)[0].split()[0]
        return RobotsRules.parse(resp.text, agent)


def _retry_after(resp: httpx.Response) -> float:
    """Seconds from a numeric Retry-After header (capped at 60 s); 0 when absent or not numeric."""
    value = resp.headers.get("retry-after", "")
    try:
        return min(60.0, max(0.0, float(value)))
    except ValueError:
        return 0.0


# --------------------------------------------------------------------------------------------- offline
class OfflineTransport(httpx.BaseTransport):
    """Transport that refuses every request: `--offline` must never touch the network."""

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"network disabled in offline mode ({request.url.host})", request=request)


def offline_http() -> httpx.Client:
    """A plain httpx.Client that refuses every request (what `--offline` hands to research and friends)."""
    return httpx.Client(transport=OfflineTransport())


def offline_client(settings: Any) -> PoliteClient:
    """A PoliteClient that fails fast on any request (no retries, no waiting)."""
    return PoliteClient(user_agent=settings.user_agent, transport=OfflineTransport(), retries=0,
                        min_interval=0.0, respect_robots=False)


def ensure_client(http: PoliteClient | httpx.Client | None, settings: Any) -> tuple[PoliteClient, bool]:
    """Accept what callers pass as `http=` and return (client, we_own_it)."""
    if isinstance(http, PoliteClient):
        return http, False
    if isinstance(http, httpx.Client):
        return PoliteClient(user_agent=settings.user_agent, client=http), False
    if http is None:
        return PoliteClient.from_settings(settings), True
    raise TypeError(f"http must be a PoliteClient or httpx.Client, not {type(http).__name__}")
