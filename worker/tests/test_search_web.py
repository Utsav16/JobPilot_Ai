"""search.web/news: ai_runs + events per query, 24 h cache, daily cap, <= 1 rps per host, LinkedIn never requested."""
from __future__ import annotations

from collections import defaultdict

import httpx
import pytest

from ai_fakes import FakeClock, make_settings
from fixtures.research_v2.web import Web, load, virtual_time
from jobpilot import search
from jobpilot.research.fetch import Fetcher
from jobpilot.search import BraveSearch, FakeSearch, SearchCapReached, SearchError, cache as cache_mod
from jobpilot.search.net import THROTTLE, Api, LinkedInBlocked, NetError, is_linkedin
from ops_fakes import FakeStore

UA = "JobPilot/0.1 (personal job-search assistant)"
BRAVE_WEB = "https://api.search.brave.com/res/v1/web/search"
HITS = [{"title": "Acme Freight raises $12M", "url": "https://techdaily.example/acme", "snippet": "Seed <b>round</b>",
         "published": "2026-11-02T08:00:00Z", "source": "Tech Daily"},
        {"title": "dup", "url": "https://techdaily.example/acme/"},
        {"title": "not web", "url": "mailto:x@y.example"}]


@pytest.fixture
def clock(monkeypatch):
    return virtual_time(monkeypatch, FakeClock())


def _settings(tmp_path, **caps):
    s = make_settings(tmp_path)
    return s.model_copy(update={"caps": s.caps.model_copy(update=caps)}) if caps else s


def _runs(store):
    return [r for r in store.tables["ai_runs"] if r["task"] == "search"]


def test_web_normalises_results_and_logs_one_run_and_event_per_query(tmp_path, clock):
    store, settings = FakeStore(), _settings(tmp_path)
    fake = FakeSearch({'"Acme Freight"': HITS})
    out = search.web(store, settings, '  "Acme Freight"  ', client=fake, company_id=7)
    assert out == [{"title": "Acme Freight raises $12M", "url": "https://techdaily.example/acme",
                    "snippet": "Seed round", "published": "2026-11-02", "source": "Tech Daily"}]
    run = _runs(store)[0]
    assert (run["model"], run["input_tokens"], run["output_tokens"], run["cost_usd"], run["ok"]) == \
        ("fake", 0, 0, 0.0, True)
    assert run["meta"]["results"] == 1 and run["meta"]["kind"] == "web" and run["prompt_version"] == "search-v1"
    event = [e for e in store.tables["events"] if e["type"] == "searched"][0]
    assert event["company_id"] == 7 and event["payload"]["query"] == '"Acme Freight"'
    assert event["payload"]["provider"] == "fake" and event["payload"]["results"] == 1


def test_results_are_cached_for_24_hours(tmp_path, clock, monkeypatch):
    store, settings = FakeStore(), _settings(tmp_path)
    fake = FakeSearch({'"Acme"': HITS[:1]})
    t = [1_000_000.0]
    monkeypatch.setattr(cache_mod, "_time", lambda: t[0])
    first = search.web(store, settings, '"Acme"', client=fake)
    t[0] += 23 * 3600
    assert search.web(store, settings, '"Acme"', client=fake) == first
    assert len(fake.calls) == 1 and len(_runs(store)) == 1                   # cache hit: no request, no run
    assert len(list((settings.data_dir / "cache" / "search").glob("*.json"))) == 1
    search.news(store, settings, '"Acme"', client=fake)                       # another kind: another entry
    t[0] += 2 * 3600                                                          # 25 h after the first request
    search.web(store, settings, '"Acme"', client=fake)
    assert len(fake.calls) == 3 and len(_runs(store)) == 3


def test_daily_cap_counts_requests_not_cache_hits(tmp_path, clock):
    store, settings = FakeStore(), _settings(tmp_path, search_queries_per_day=2)
    fake = FakeSearch({"q1": HITS[:1], "q2": HITS[:1], "q3": HITS[:1]})
    search.web(store, settings, "q1", client=fake)
    search.web(store, settings, "q2", client=fake)
    assert search.web(store, settings, "q1", client=fake)                    # cached: still served
    with pytest.raises(SearchCapReached) as err:
        search.web(store, settings, "q3", client=fake)
    assert err.value.cap == "search_queries_per_day" and err.value.limit == 2 and "owner" in str(err.value)
    assert [c["query"] for c in fake.calls] == ["q1", "q2"]


def test_the_db_caps_row_wins_over_config(tmp_path, clock):
    store, settings = FakeStore(), _settings(tmp_path, search_queries_per_day=50)
    store.add("settings", caps={"search_queries_per_day": 1})
    search.web(store, settings, "q1", client=FakeSearch({"q1": HITS[:1]}))
    with pytest.raises(SearchCapReached):
        search.web(store, settings, "q2", client=FakeSearch({"q2": HITS[:1]}))


def test_provider_failures_are_logged_and_raised(tmp_path, clock):
    store, settings = FakeStore(), _settings(tmp_path)
    web = Web(clock).add(BRAVE_WEB, {"type": "ErrorResponse"}, status=401)
    with pytest.raises(SearchError, match="BRAVE_API_KEY"):
        search.web(store, settings, "q", client=BraveSearch("secret-key-1", user_agent=UA, http=web.client()))
    run = _runs(store)[0]
    assert run["ok"] is False and "secret-key-1" not in (run["error"] or "")
    assert not [e for e in store.tables["events"] if e["type"] == "searched"]


def test_without_a_provider_search_is_simply_off(tmp_path, clock):
    store, settings = FakeStore(), _settings(tmp_path)
    assert search.web(store, settings, '"Acme"') == [] and not store.tables["ai_runs"]
    with pytest.raises(ValueError, match="empty"):
        search.web(store, settings, "   ", client=FakeSearch())


def test_requests_wait_one_second_per_host(tmp_path, clock):
    store, settings = FakeStore(), _settings(tmp_path)
    web = Web(clock).add(BRAVE_WEB, load("brave_web.json")).add("https://other.example/x", {"ok": True})
    brave = BraveSearch("k", user_agent=UA, http=web.client())
    for q in ("a", "b", "c"):
        search.web(store, settings, q, client=brave)
    with Api(web.client(), UA) as api:
        api.get_json("https://other.example/x")                               # another host: no wait
    times = defaultdict(list)
    for r in web.requests:
        times[r["host"]].append(r["t"])
    brave_times = times["api.search.brave.com"]
    assert [b - a for a, b in zip(brave_times, brave_times[1:])] == [1.0, 1.0]
    assert times["other.example"] == [brave_times[-1]]
    assert all(r["headers"]["user-agent"] == UA for r in web.requests)


# ------------------------------------------------------------------------------------------------ LinkedIn guard
@pytest.mark.parametrize("url", ["https://www.linkedin.com/in/someone", "http://linkedin.com",
                                 "https://uk.linkedin.com/x", "https://LinkedIn.COM./company/acme", "https://lnkd.in/abc",
                                 "https://media.licdn.com/a.png", "www.linkedin.com",
                                 "https://evil.example@linkedin.com/in/x"])
def test_linkedin_hosts_are_recognised(url):
    assert is_linkedin(url)


@pytest.mark.parametrize("url", ["https://linkedin.com.evil.example/", "https://notlinkedin.com/",
                                 "https://acme.example/linkedin", "https://linkedin.com@acme.example/"])
def test_lookalikes_are_not_linkedin(url):
    assert not is_linkedin(url)


def test_api_refuses_linkedin_before_any_request(clock):
    web = Web(clock).add("https://www.linkedin.com/in/x", "profile")
    with Api(web.client(), UA) as api:
        with pytest.raises(LinkedInBlocked, match="never fetched"):
            api.get_json("https://www.linkedin.com/in/x")
        web.add("https://short.example/go", "", status=302, headers={"location": "https://lnkd.in/xyz"})
        with pytest.raises(LinkedInBlocked):
            api.get_json("https://short.example/go", follow_redirects=True)
        with pytest.raises(NetError, match="not a public"):
            api.get_json("http://169.254.169.254/latest/meta-data")
    assert not any("linkedin" in u or "lnkd.in" in u or "169.254" in u for u in web.urls())


def test_fetcher_refuses_linkedin_pages_redirects_and_robots(clock):
    web = Web(clock).site("acme.example", {"/": "<p>home</p>"})
    web.add("https://acme.example/team", "", status=301, headers={"location": "https://www.linkedin.com/company/acme"})
    fetcher = Fetcher(web.client(), UA, throttle=THROTTLE)
    assert fetcher.get("https://www.linkedin.com/in/someone") is None
    assert fetcher.get("https://acme.example/team") is None
    assert ("https://www.linkedin.com/in/someone", "linkedin") in fetcher.skipped
    assert ("https://www.linkedin.com/company/acme", "linkedin") in fetcher.skipped
    with pytest.raises(LinkedInBlocked):
        fetcher._raw("https://in.linkedin.com/robots.txt")
    assert not any("linkedin" in u for u in web.urls())                      # not even robots.txt


def test_cross_host_redirects_drop_credentials(clock):
    web = Web(clock).add("https://api.one.example/x", "", status=302, headers={"location": "https://two.example/y"})
    web.add("https://two.example/y", {"ok": True})
    with Api(web.client(), UA) as api:
        status, data = api.get_json("https://api.one.example/x", headers={"X-API-KEY": "secret"},
                                    follow_redirects=True)
    assert status == 200 and data == {"ok": True}
    assert web.requests[0]["headers"].get("x-api-key") == "secret"
    assert "x-api-key" not in web.requests[1]["headers"]


def test_network_errors_name_the_host_not_the_query(clock):
    refusing = httpx.Client(transport=httpx.MockTransport(
        lambda r: (_ for _ in ()).throw(httpx.ConnectError("boom", request=r))))
    with Api(refusing, UA) as api:
        with pytest.raises(NetError) as err:
            api.get_json("https://api.example.test/v1?api_key=SECRET&q=Priya+Nair")
    assert "api.example.test/v1" in str(err.value) and "SECRET" not in str(err.value)
