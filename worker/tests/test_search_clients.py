"""Search providers: Brave (web + news), Tavily and the fake, against synthetic responses shaped like the real APIs."""
from __future__ import annotations

import json

import pytest

from ai_fakes import FakeClock, make_settings
from fixtures.research_v2.web import Web, load, virtual_time
from jobpilot import search
from jobpilot.search import BraveSearch, FakeSearch, SearchError, TavilySearch

UA = "JobPilot/0.1 (personal job-search assistant)"
BRAVE_WEB = "https://api.search.brave.com/res/v1/web/search"
BRAVE_NEWS = "https://api.search.brave.com/res/v1/news/search"
TAVILY = "https://api.tavily.com/search"
KEYS = ("title", "url", "snippet", "published", "source")


@pytest.fixture
def clock(monkeypatch):
    return virtual_time(monkeypatch, FakeClock())


def test_brave_web_parses_results_and_sends_the_key_in_a_header(clock):
    web = Web(clock).add(BRAVE_WEB, load("brave_web.json"))
    results = BraveSearch("brave-test-key", user_agent=UA, http=web.client()).search('"Acme Freight"', count=5,
                                                                                    freshness="week")
    assert [tuple(r) for r in results] == [KEYS] * len(results) and len(results) == 6
    first = results[0]
    assert first["title"] == "Acme Freight raises $12M Series A to automate freight booking"      # <strong> gone
    assert first["published"] == "2026-11-02" and first["source"] == "Tech Daily"
    assert results[2]["snippet"].startswith("Co-founder & CEO at Acme Freight")                     # entities decoded
    req = web.requests[0]
    assert req["headers"]["x-subscription-token"] == "brave-test-key"
    assert "brave-test-key" not in req["url"] and req["headers"]["user-agent"] == UA
    assert "freshness=pw" in req["url"] and "count=5" in req["url"] and "text_decorations=false" in req["url"]


def test_brave_news_uses_the_news_endpoint(clock):
    web = Web(clock).add(BRAVE_NEWS, load("brave_news.json"))
    results = BraveSearch("k", user_agent=UA, http=web.client()).search('"Acme Freight" funding', kind="news",
                                                                         freshness="year")
    assert web.requests[0]["url"].startswith(BRAVE_NEWS) and "freshness=py" in web.requests[0]["url"]
    assert results[0] == {"title": "Acme Freight raises $12M Series A",
                          "url": "https://techdaily.example/2026/11/acme-freight-series-a",
                          "snippet": "The Bengaluru startup will hire forward deployed engineers.",
                          "published": "2026-11-02", "source": "techdaily.example"}


def test_tavily_posts_json_with_bearer_auth(clock):
    web = Web(clock).add(TAVILY, load("tavily_search.json"), method="POST")
    results = TavilySearch("tvly-test-key", user_agent=UA, http=web.client()).search(
        '"Acme Freight"', count=3, freshness="month", kind="news")
    req = web.requests[0]
    assert req["method"] == "POST" and req["headers"]["authorization"] == "Bearer tvly-test-key"
    body = json.loads(req["body"])
    assert body["query"] == '"Acme Freight"' and body["max_results"] == 3 and body["topic"] == "news"
    assert body["time_range"] == "month" and body["include_answer"] is False and "api_key" not in body
    assert [r["url"] for r in results] == ["https://techdaily.example/2026/11/acme-freight-series-a",
                                           "https://acmefreight.example/"]                   # ftp:// dropped
    assert results[0]["published"] == "2026-11-02" and results[0]["source"] == "techdaily.example"


@pytest.mark.parametrize("status,needle", [(401, "BRAVE_API_KEY"), (429, "quota"), (422, "rejected the request"),
                                           (500, "HTTP 500")])
def test_brave_errors_are_actionable_and_never_show_the_key(clock, status, needle):
    web = Web(clock).add(BRAVE_WEB, {"type": "ErrorResponse"}, status=status)
    with pytest.raises(SearchError) as err:
        BraveSearch("brave-secret-123", user_agent=UA, http=web.client()).search("x")
    assert needle in str(err.value) and "brave-secret-123" not in str(err.value)
    assert "brave-secret-123" not in repr(BraveSearch("brave-secret-123", user_agent=UA))


def test_tavily_plan_limit_is_reported(clock):
    web = Web(clock).add(TAVILY, {"detail": {"error": "plan limit"}}, status=432, method="POST")
    with pytest.raises(SearchError, match="quota"):
        TavilySearch("tvly-x", user_agent=UA, http=web.client()).search("x")


def test_freshness_values_are_checked():
    assert search.normalize_freshness("pw") == "week" and search.normalize_freshness(None) is None
    with pytest.raises(ValueError, match="day, week, month or year"):
        search.normalize_freshness("fortnight")


def test_get_client_picks_the_configured_provider(tmp_path):
    base = make_settings(tmp_path)
    assert search.get_client(base) is None                                      # provider none (default)
    assert search.get_client(base.model_copy(update={"search": base.search.model_copy(
        update={"provider": "brave"})})) is None                                # brave without a key: off
    brave = base.model_copy(update={"search": base.search.model_copy(update={"provider": "brave"}),
                                    "brave_api_key": "k"})
    tavily = base.model_copy(update={"search": base.search.model_copy(update={"provider": "tavily"}),
                                     "tavily_api_key": "k"})
    fake = base.model_copy(update={"search": base.search.model_copy(update={"provider": "fake"})})
    assert isinstance(search.get_client(brave), BraveSearch)
    assert isinstance(search.get_client(tavily), TavilySearch)
    assert isinstance(search.get_client(fake), FakeSearch)


def test_fake_search_is_canned_or_synthetic_and_offline():
    canned = FakeSearch({'"Acme"': [{"title": "A", "url": "https://a.example/"}]}, synthesize=False)
    assert canned.search('"Acme"') == [{"title": "A", "url": "https://a.example/"}]
    assert canned.search('"Other"') == [] and [c["query"] for c in canned.calls] == ['"Acme"', '"Other"']
    synthetic = FakeSearch().search('"Gamma Ops"', kind="news")
    assert synthetic and all(".example/" in r["url"] for r in synthetic)
