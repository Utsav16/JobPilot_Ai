"""Email finders: Hunter (if keyed) and a fake for tests and offline runs.

Hunter API v2 (https://api.hunter.io/v2), key in the `X-API-KEY` header (never in the URL, so it cannot leak into
logs): `domain-search` (people + emails Hunter knows for a domain, and the domain's pattern), `email-finder`
(first + last + domain -> address with a score) and `email-verifier` (status valid / invalid / accept_all / webmail
/ disposable / unknown, score 0-100). Hunter does its own checks server-side; JobPilot itself never probes SMTP.

Every finder call writes one `ai_runs` row (task "email_finder", model = finder name, tokens and cost 0) and counts
against `caps.email_finder_per_day`; past the cap the call is skipped (pattern + MX checks are not capped).
"""
from __future__ import annotations

import logging
import time
from typing import Any, Callable

import httpx

from ..ai.budget import log_run
from ..search.limits import cap, runs_today
from ..search.net import Api, LinkedInBlocked, NetError, as_httpx

log = logging.getLogger(__name__)

TASK = "email_finder"
PROMPT_VERSION = "email-finder-v1"     # ai_runs.prompt_version for finder rows; meta.endpoint names the call


class FinderError(RuntimeError):
    """The email finder failed; the message names the provider and what to check, never the key."""


class HunterFinder:
    """Hunter.io client (domain search, email finder, email verifier)."""

    name = "hunter"
    BASE = "https://api.hunter.io/v2"

    def __init__(self, api_key: str, *, user_agent: str, http: httpx.Client | None = None, timeout: float = 20.0):
        if not api_key:
            raise ValueError("HunterFinder needs an API key: set HUNTER_API_KEY in .env")
        self._key = api_key
        self.user_agent = user_agent
        self.http = http
        self.timeout = timeout

    def __repr__(self) -> str:
        return "HunterFinder(key=***)"

    def _get(self, endpoint: str, params: dict[str, Any]) -> dict:
        try:
            with Api(self.http, self.user_agent, timeout=self.timeout) as api:
                status, data = api.get_json(f"{self.BASE}/{endpoint}", params=params,
                                            headers={"X-API-KEY": self._key})
        except (NetError, LinkedInBlocked) as exc:
            raise FinderError(f"Hunter {endpoint} request failed: {exc}") from None
        if status in (401, 403):
            raise FinderError(f"Hunter rejected the API key (HTTP {status}); check HUNTER_API_KEY in .env")
        if status == 429:
            raise FinderError("Hunter rate limit or monthly quota reached (HTTP 429); try again later")
        if status == 202:                       # verifier still working: Hunter asks to retry later
            return {"status": "unknown", "score": None}
        if status != 200 or not isinstance(data, dict):
            raise FinderError(f"Hunter {endpoint} failed (HTTP {status})")
        body = data.get("data")
        return body if isinstance(body, dict) else {}

    def domain_search(self, domain: str, *, limit: int = 10) -> dict:
        return self._get("domain-search", {"domain": domain, "limit": limit, "type": "personal"})

    def email_finder(self, first: str, last: str | None, domain: str) -> dict:
        params = {"domain": domain, "first_name": first}
        if last:
            params["last_name"] = last
        return self._get("email-finder", params)

    def verify(self, email: str) -> dict:
        return self._get("email-verifier", {"email": email})


class FakeFinder:
    """Canned Hunter-shaped answers; records calls. Unknown lookups return 'nothing found' / status unknown."""

    name = "fake"

    def __init__(self, *, domains: dict[str, dict] | None = None, finds: dict[tuple[str, str, str], dict] | None = None,
                 verifications: dict[str, dict] | None = None):
        self.domains = {k.lower(): v for k, v in (domains or {}).items()}
        self.finds = {tuple(x.lower() for x in k): v for k, v in (finds or {}).items()}
        self.verifications = {k.lower(): v for k, v in (verifications or {}).items()}
        self.calls: list[tuple[str, tuple]] = []

    def domain_search(self, domain: str, *, limit: int = 10) -> dict:
        self.calls.append(("domain-search", (domain,)))
        return dict(self.domains.get(domain.lower(), {"domain": domain, "pattern": None, "emails": []}))

    def email_finder(self, first: str, last: str | None, domain: str) -> dict:
        self.calls.append(("email-finder", (first, last, domain)))
        return dict(self.finds.get(((first or "").lower(), (last or "").lower(), domain.lower()),
                                   {"email": None, "score": None}))

    def verify(self, email: str) -> dict:
        self.calls.append(("email-verifier", (email,)))
        return dict(self.verifications.get(email.lower(), {"email": email, "status": "unknown", "score": None}))


def get_finder(settings: Any, *, http: Any = None) -> Any:
    """Hunter when `people.email_finder` is hunter and HUNTER_API_KEY is set; FakeFinder for 'fake'; else None."""
    mode = getattr(settings.people, "email_finder", "pattern")
    if mode == "fake":
        return FakeFinder()
    if mode == "hunter":
        if not settings.hunter_api_key:
            log.warning("people.email_finder is 'hunter' but HUNTER_API_KEY is not set: using pattern + MX only")
            return None
        return HunterFinder(settings.hunter_api_key, user_agent=settings.user_agent, http=as_httpx(http))
    return None


def finder_room(store: Any, settings: Any) -> int:
    """Finder calls left today under `caps.email_finder_per_day`."""
    return max(cap(store, settings, "email_finder_per_day") - runs_today(store, settings, TASK), 0)


def call(store: Any, settings: Any, finder: Any, endpoint: str, fn: Callable[[], dict]) -> dict | None:
    """Run one finder call under the daily cap with `ai_runs` accounting; None when capped or failed."""
    if finder is None:
        return None
    if finder_room(store, settings) <= 0:
        log.info("email finder: daily cap reached; skipping %s", endpoint)
        return None
    name = str(getattr(finder, "name", "") or type(finder).__name__.lower())
    started = time.monotonic()
    try:
        data = fn()
    except FinderError as exc:
        elapsed = int((time.monotonic() - started) * 1000)
        log_run(store, task=TASK, model=name, prompt_version=PROMPT_VERSION, latency_ms=elapsed, ok=False,
                error=str(exc), meta={"endpoint": endpoint})
        log.warning("email finder %s failed: %s", endpoint, exc)
        return None
    elapsed = int((time.monotonic() - started) * 1000)
    log_run(store, task=TASK, model=name, prompt_version=PROMPT_VERSION, latency_ms=elapsed, ok=True,
            meta={"endpoint": endpoint})
    return data if isinstance(data, dict) else {}


__all__ = ["FakeFinder", "FinderError", "HunterFinder", "TASK", "call", "finder_room", "get_finder"]
