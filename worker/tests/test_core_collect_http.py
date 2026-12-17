"""PoliteClient: RFC 9309 robots.txt, per-host spacing, retries with backoff, offline transport."""
from __future__ import annotations

import httpx
import pytest
from core_helpers import FakeClock, Router, polite, responder

from jobpilot.collect.http import FetchError, PoliteClient, RobotsBlocked, RobotsRules, ensure_client, offline_http
from jobpilot.config import Settings

REMOTIVE_STYLE = """
        User-agent: *
        Sitemap:https://remotive.example/sitemap.xml
        Disallow: /website/translations
        Disallow: /api/*
        Disallow: /*search=
"""
SMARTRECRUITERS_STYLE = "User-agent: LinkedInBot\nAllow: /v1/companies/\n\nUser-agent: *\nDisallow: /\n"


@pytest.mark.parametrize("robots, agent, path, allowed", [
    (REMOTIVE_STYLE, "jobpilot", "/api/remote-jobs?category=software-dev", False),   # wildcard (stdlib misses it)
    (REMOTIVE_STYLE, "jobpilot", "/remote-jobs/software-dev", True),
    (REMOTIVE_STYLE, "jobpilot", "/jobs?search=ai", False),
    (SMARTRECRUITERS_STYLE, "jobpilot", "/v1/companies/X/postings", False),
    (SMARTRECRUITERS_STYLE, "linkedinbot", "/v1/companies/X/postings", True),
    ("User-agent: *\nDisallow: /private\nAllow: /private/ok", "jobpilot", "/private/ok/1", True),  # longest wins
    ("User-agent: *\nDisallow: /x\nAllow: /x", "jobpilot", "/x", True),                            # tie: allow
    ("User-agent: *\nDisallow: /*.json$", "jobpilot", "/a.json", False),
    ("User-agent: *\nDisallow: /*.json$", "jobpilot", "/a.json?x=1", True),
    ("User-agent: *\nDisallow:", "jobpilot", "/anything", True),                                    # empty = allow
    ("User-agent: JobPilot\nDisallow: /\n\nUser-agent: *\nAllow: /", "jobpilot", "/a", False),     # our group
    ("# only comments\n", "jobpilot", "/a", True),
    ("User-agent: *\nDisallow: /\n", "jobpilot", "/robots.txt", True),
])
def test_robots_rules(robots, agent, path, allowed):
    assert RobotsRules.parse(robots, agent).allowed(path) is allowed


def test_crawl_delay_is_honoured():
    clock = FakeClock()
    router = Router({("api.lever.co", "/robots.txt"): "User-agent: *\nAllow: /\nCrawl-delay: 3\n",
                     ("api.lever.co", "/a"): {"ok": 1}, ("api.lever.co", "/b"): {"ok": 2}})
    client = polite(router, clock=clock)
    client.get_json("https://api.lever.co/a")
    client.get_json("https://api.lever.co/b")
    assert sum(clock.sleeps) >= 3.0


@pytest.mark.parametrize("status, blocked", [(401, False), (403, False), (404, False), (500, True), (503, True)])
def test_robots_status_codes_follow_rfc_9309(status, blocked):
    router = Router({("api.example", "/robots.txt"): (status, "nope"), ("api.example", "/data"): {"ok": True}})
    client = polite(router, retries=0)
    if blocked:
        with pytest.raises(RobotsBlocked, match="unreachable"):
            client.get("https://api.example/data")
    else:
        assert client.get_json("https://api.example/data") == {"ok": True}


def test_retries_with_backoff_and_retry_after():
    clock = FakeClock()
    answers = [httpx.Response(503), httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200, json=[1])]
    router = Router({("api.example", "/x"): lambda req: answers.pop(0)})
    client = polite(router, clock=clock, min_interval=0, respect_robots=False)
    assert client.get_json("https://api.example/x") == [1]
    assert clock.sleeps == [1.0, 7.0]                       # backoff 1 s, then Retry-After beats 2 s


def test_gives_up_after_retries_and_does_not_retry_4xx():
    clock = FakeClock()
    router = Router({("api.example", "/down"): (502, {}), ("api.example", "/gone"): (404, {})})
    client = polite(router, clock=clock, min_interval=0, retries=2, respect_robots=False)
    with pytest.raises(FetchError, match="gave up after 3 attempts: HTTP 502"):
        client.get("https://api.example/down")
    calls_before = len(router.calls)
    with pytest.raises(FetchError, match="HTTP 404") as err:
        client.get("https://api.example/gone?token=SECRET")
    assert len(router.calls) == calls_before + 1 and "SECRET" not in str(err.value)
    assert err.value.status == 404


def test_transport_errors_are_retried_then_reported():
    def boom(request):
        raise httpx.ConnectError("connection refused", request=request)

    client = PoliteClient(user_agent="JobPilot/0.1", transport=httpx.MockTransport(boom), retries=1,
                          respect_robots=False, sleep=lambda s: None)
    with pytest.raises(FetchError, match="ConnectError"):
        client.get("https://api.example/x")
    assert client.requests == 2


def test_non_json_is_an_explicit_error():
    client = polite(Router({("api.example", "/html"): "<html>nope</html>"}), respect_robots=False)
    with pytest.raises(FetchError, match="not JSON"):
        client.get_json("https://api.example/html")


def test_offline_http_refuses_the_network():
    with pytest.raises(httpx.ConnectError, match="offline"):
        offline_http().get("https://example.com/")


def test_ensure_client_accepts_httpx_and_polite_clients():
    settings = Settings()
    raw = httpx.Client(transport=httpx.MockTransport(responder(200, {})))
    wrapped, owned = ensure_client(raw, settings)
    assert isinstance(wrapped, PoliteClient) and not owned and wrapped.user_agent == settings.user_agent
    p = PoliteClient(user_agent="x")
    assert ensure_client(p, settings) == (p, False)
    fresh, owned = ensure_client(None, settings)
    assert owned
    fresh.close()
    with pytest.raises(TypeError):
        ensure_client("not a client", settings)
