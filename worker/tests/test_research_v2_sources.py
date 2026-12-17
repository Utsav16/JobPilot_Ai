"""Research v2: search results (news, funding, launches, founder talks) and a search-found GitHub org as extra
untrusted sources with URLs, while v1's traceability checks still hold."""
from __future__ import annotations

import json

import httpx
import pytest

from ai_fakes import FakeClock, FakeWeb, MemoryStore, acme_web, make_settings, seed_company, seed_job
from fixtures.research_v2.web import load, virtual_time
from jobpilot import research
from jobpilot.ai import client as ai_client
from jobpilot.ai.guard import strip_untrusted
from jobpilot.ai.providers.fake import FakeProvider
from jobpilot.ai.types import Completion
from jobpilot.ai.textutil import url_key
from jobpilot.search import FakeSearch

NEWS_Q = '"Acme Freight" funding OR raises OR launch OR launches'
TALKS_Q = '"Acme Freight" founder talk OR podcast OR interview OR blog'
GITHUB_Q = '"Acme Freight" site:github.com'
LAUNCH = {"title": "Acme Freight launches carrier email parsing for 3PLs",
          "url": "https://logisticsweekly.example/acme-launch", "published": "2026-12-01",
          "snippet": "Acme Freight made carrier email parsing generally available.", "source": "Logistics Weekly"}
TALK = {"title": "Priya Nair on building freight agents", "url": "https://opspodcast.example/episodes/12",
        "snippet": "Acme Freight co-founder Priya Nair explains how operations teams review agent actions.",
        "published": "2026-10-20", "source": "Ops Podcast"}
CANNED = {
    f"news:{NEWS_Q}": [LAUNCH,
                       {"title": "Priya Nair - Acme Freight | LinkedIn", "url": "https://www.linkedin.com/in/priya-x",
                        "snippet": "Acme Freight"},
                       {"title": "Freight rates fall", "url": "https://news.example/rates", "snippet": "Spot rates."}],
    TALKS_Q: [TALK],
    GITHUB_Q: [],
}


class Recording(FakeProvider):
    def __init__(self):
        super().__init__()
        self.calls: list[tuple[str, str, str]] = []

    def complete(self, *, system, prompt, schema, max_tokens, task):
        self.calls.append((task, system, prompt))
        return super().complete(system=system, prompt=prompt, schema=schema, max_tokens=max_tokens, task=task)


@pytest.fixture
def clock(monkeypatch):
    return virtual_time(monkeypatch, FakeClock())


@pytest.fixture
def llm(monkeypatch):
    rec = Recording()
    monkeypatch.setattr(ai_client, "get_llm", lambda s, t: rec)
    return rec


def _world(tmp_path, **caps):
    settings = make_settings(tmp_path, caps={"research_per_day": 5, "fetch_pages_per_company": 6, **caps})
    store = MemoryStore()
    company = seed_company(store)
    job = seed_job(store, company)
    return settings, store, company, job


def _prompt(rec: Recording) -> str:
    return next(p for t, _, p in rec.calls if t == "research")


def test_search_results_become_untrusted_cited_sources(tmp_path, clock, llm):
    settings, store, company, _ = _world(tmp_path)
    web = acme_web(clock)
    fake = FakeSearch(CANNED, synthesize=False)
    ids = research.run(store, settings, http=web.client(), search=fake)
    brief = store.tables["briefs"][0]
    keys = {url_key(u) for u in brief["sources"]}
    assert ids and url_key(LAUNCH["url"]) in keys and url_key(TALK["url"]) in keys
    assert not any("linkedin" in u or "news.example/rates" in u for u in brief["sources"])
    recent = {r["url"]: r for r in brief["recent"]}
    assert recent[LAUNCH["url"]]["date"] == "2026-12-01" and TALK["url"] in recent
    prompt = _prompt(llm)
    assert "### SEARCH RESULTS" in prompt and TALK["snippet"] in prompt
    assert TALK["snippet"] not in strip_untrusted(prompt)                     # only inside <untrusted>
    assert f"- {LAUNCH['url']} — search: news" in prompt                     # listed as a citable SOURCE
    run = next(r for r in store.tables["ai_runs"] if r["task"] == "research")
    assert run["prompt_version"] == "research-v2"
    assert [r["meta"]["kind"] for r in store.tables["ai_runs"] if r["task"] == "search"] == ["news", "web", "web"]
    event = next(e for e in store.tables["events"] if e["type"] == "researched")
    assert event["payload"]["search"] == 2 and "search_skipped" not in event["payload"]
    assert not any("linkedin" in u for u in web.urls())


def _beta_site(clock, org_profile: dict) -> FakeWeb:
    site = "https://betaledger.example"
    web = FakeWeb(clock)
    web.add(f"{site}/robots.txt", "User-agent: *\nAllow: /\n", content_type="text/plain")
    home = ("<html><head><title>Beta Ledger</title></head><body><h1>Beta Ledger</h1><p>Ledgers for 3PLs.</p>"
            "</body></html>")
    web.add(f"{site}/", home).add(site, home)
    web.add("https://api.github.com/orgs/beta-ledger-hq", json.dumps(org_profile), content_type="application/json")
    web.add("https://api.github.com/orgs/beta-ledger-hq/repos", json.dumps([
        {"name": "ledger-sdk", "html_url": "https://github.com/beta-ledger-hq/ledger-sdk", "description": "SDK",
         "stargazers_count": 3, "pushed_at": "2026-12-01T00:00:00Z", "fork": False, "archived": False}]),
        content_type="application/json")
    return web


@pytest.mark.parametrize("blog,name,accepted", [("https://betaledger.example", "Beta Ledger HQ", True),
                                                ("", "Beta Ledger", True),
                                                ("https://unrelated.example", "Someone Else", False)])
def test_a_github_org_from_search_must_point_back_at_the_company(tmp_path, clock, llm, blog, name, accepted):
    settings = make_settings(tmp_path)
    store = MemoryStore()
    company = seed_company(store, name="Beta Ledger", website="https://betaledger.example")
    seed_job(store, company)
    profile = {**load("github_org.json"), "login": "beta-ledger-hq", "blog": blog, "name": name}
    web = _beta_site(clock, profile)
    fake = FakeSearch({'"Beta Ledger" site:github.com': [
        {"title": "Beta Ledger · GitHub", "url": "https://github.com/beta-ledger-hq",
         "snippet": "Beta Ledger has 3 repositories available."}]}, synthesize=False)
    research.run(store, settings, http=web.client(), search=fake)
    brief = store.tables["briefs"][0]
    repo = "https://github.com/beta-ledger-hq/ledger-sdk"
    assert (repo in brief["sources"]) is accepted
    assert any(u.startswith("https://api.github.com/orgs/beta-ledger-hq/repos") for u in web.urls()) is accepted


def test_without_a_search_client_research_is_exactly_v1(tmp_path, clock, llm):
    settings, store, _, _ = _world(tmp_path)
    research.run(store, settings, http=acme_web(clock).client())
    assert "SEARCH RESULTS" not in _prompt(llm)
    assert next(r for r in store.tables["ai_runs"] if r["task"] == "research")["prompt_version"] == "research-v1"
    assert not [r for r in store.tables["ai_runs"] if r["task"] == "search"]
    assert next(e for e in store.tables["events"] if e["type"] == "researched")["payload"]["search"] == 0


def test_the_search_cap_stops_searching_but_the_brief_is_still_written(tmp_path, clock, llm):
    settings, store, _, _ = _world(tmp_path, search_queries_per_day=1)
    ids = research.run(store, settings, http=acme_web(clock).client(), search=FakeSearch(CANNED, synthesize=False))
    event = next(e for e in store.tables["events"] if e["type"] == "researched")
    assert ids and event["payload"]["search_skipped"] == "search: daily cap reached"
    assert event["payload"]["search"] == 1                                    # the news query ran first


class Fooled(FakeProvider):
    """A research model that copies people and links out of search snippets."""

    def complete(self, *, system, prompt, schema, max_tokens, task):
        if task == "research":
            return Completion(json.dumps({
                "summary": "Acme Freight builds AI agents.", "product": "Freight agents.",
                "recent": [{"title": "Profile", "url": "https://www.linkedin.com/in/priya-x", "date": ""},
                           {"title": LAUNCH["title"], "url": LAUNCH["url"], "date": "2026-12-01"}],
                "problems": [], "fit": [], "stage": "unknown", "domain_tags": [], "sources": [LAUNCH["url"]],
                "team": [{"name": "Omar Haddad", "role": "Head of AI", "source_url": TALK["url"]},
                         {"name": "Priya Nair", "role": "Co-founder & CEO",
                          "source_url": "https://acmefreight.example/about"}]}),
                self.model, 10, 10)
        return super().complete(system=system, prompt=prompt, schema=schema, max_tokens=max_tokens, task=task)


def test_v1_checks_still_hold_for_search_sourced_claims(tmp_path, clock, monkeypatch):
    monkeypatch.setattr(ai_client, "get_llm", lambda s, t: Fooled())
    settings, store, _, _ = _world(tmp_path)
    canned = {**CANNED, TALKS_Q: [{**TALK, "snippet": "Omar Haddad, head of AI at Acme Freight, spoke about agents."}]}
    research.run(store, settings, http=acme_web(clock).client(), search=FakeSearch(canned, synthesize=False))
    brief = store.tables["briefs"][0]
    assert [t["name"] for t in brief["team"]] == ["Priya Nair"]               # Omar is only in a search snippet
    assert all("linkedin" not in r["url"] for r in brief["recent"])
    assert any(r["url"] == LAUNCH["url"] for r in brief["recent"])            # returned by search: citable


def test_offline_research_uses_fake_search_and_no_network(tmp_path, clock, monkeypatch):
    def no_network(*a, **k):
        raise AssertionError("tests must not touch the network")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", no_network)
    settings, store, _, _ = _world(tmp_path)
    settings = settings.model_copy(update={"search": settings.search.model_copy(update={"provider": "fake"})})
    assert len(research.run(store, settings)) == 1
    brief = store.tables["briefs"][0]
    assert any("startupdaily.example" in u for u in brief["sources"])        # FakeSearch's synthetic news
    assert all(u.split("/")[2].endswith((".example", "news.google.com", "github.com", "ycombinator.com",
                                         "greenhouse.io")) for u in brief["sources"])
