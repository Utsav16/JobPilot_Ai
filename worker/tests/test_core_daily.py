"""daily.run orchestration with AI/ops modules missing, stubbed, failing or out of budget."""
from __future__ import annotations

import sys
import types
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from core_helpers import Router, fixture, local_store, make_settings, write_sources

from jobpilot import daily
from jobpilot.collect.normalize import iso

MONDAY = datetime(2026, 12, 14, 6, 0, tzinfo=timezone.utc)      # 11:30 IST
SUNDAY = datetime(2026, 12, 20, 6, 0, tzinfo=timezone.utc)
AI_MODULES = ["research", "ideas", "outreach", "inbox", "learn", "gmail", "rag"]


class BudgetExceeded(RuntimeError):
    """Same name as the AI layer's exception (daily matches on the name, not the import)."""


@pytest.fixture()
def env(tmp_path, monkeypatch):
    for name in AI_MODULES:
        monkeypatch.setitem(sys.modules, f"jobpilot.{name}", None)
    settings = make_settings(tmp_path)
    store = local_store(tmp_path, settings)
    a, b, c = store.insert("companies", [{"name": "Acme"}, {"name": "Beta"}, {"name": "Gamma"}])
    base = {"source_kind": "manual", "company_name": "x", "title": "Forward Deployed Engineer", "family": "fde",
            "location_text": "Bengaluru, India", "description": "• 2+ years of experience with Python and LLMs"}
    jobs = store.insert("jobs", [
        {**base, "external_id": "1", "company_id": a["id"], "url": "https://e.example/1", "status": "pursuing"},
        {**base, "external_id": "2", "company_id": b["id"], "url": "https://e.example/2", "status": "shortlisted"},
        {**base, "external_id": "3", "company_id": c["id"], "url": "https://e.example/3"},        # new
    ])
    store.insert("matches", [{"job_id": jobs[0]["id"], "score": 80, "decided": "pursue"},
                             {"job_id": jobs[1]["id"], "score": 70}])
    yield settings, store, (a["id"], b["id"], c["id"])
    store.close()


def stub(monkeypatch, name: str, **functions):
    module = types.ModuleType(f"jobpilot.{name}")
    for attr, fn in functions.items():
        setattr(module, attr, fn)
    monkeypatch.setitem(sys.modules, f"jobpilot.{name}", module)
    return module


def test_missing_modules_are_skipped_and_core_steps_run(env):
    settings, store, _ = env
    r = daily.run(store, settings, offline=True, now=MONDAY)
    steps = {k: (v["status"], v["detail"]) for k, v in r["steps"].items()}
    assert steps["collect"] == ("skipped", "skipped: offline (no network)")
    assert steps["screen"][0] == "ok" and "1 shortlisted" in steps["screen"][1]
    for name, module in (("research", "research"), ("ideas", "ideas"), ("draft", "outreach"),
                         ("followups", "outreach"), ("inbox", "inbox")):
        assert steps[name] == ("skipped", f"skipped: not installed (jobpilot.{module})"), name
    assert steps["learn"] == ("skipped", "skipped: runs on Sundays")
    assert r["ok"] is True and r["offline"] is True
    assert r["digest"].startswith("JobPilot daily - Mon 14 Dec 2026") and "Top matches:" in r["digest"]
    note = store.select("events", {"type": "note"})[-1]["payload"]
    assert note["kind"] == "daily_digest" and note["steps"]["screen"] == "ok"


def test_ai_steps_get_targets_caps_offline_http_and_fake_gmail(env, monkeypatch):
    settings, store, (acme, beta, gamma) = env
    calls: dict[str, dict] = {}

    def recorder(name, result):
        def fn(store_, settings_, **kw):
            calls[name] = {"kw": kw, "provider": settings_.llm.provider}
            if "http" in kw:                                   # offline: a client that refuses the network
                with pytest.raises(httpx.ConnectError, match="offline"):
                    kw["http"].get("https://example.com/")
                calls[name]["http_checked"] = True
            return result
        return fn

    class FakeGmail:
        pass

    stub(monkeypatch, "research", run=recorder("research", [acme, beta]))
    stub(monkeypatch, "ideas", run=recorder("ideas", [11, 12]))
    stub(monkeypatch, "outreach", draft=recorder("draft", [21]), followups=recorder("followups", []))
    stub(monkeypatch, "inbox", sync=recorder("inbox", {"new": 1, "replies": 1}))
    stub(monkeypatch, "learn", update=recorder("learn", {"arms": 4}))
    stub(monkeypatch, "gmail", FakeGmail=FakeGmail)
    r = daily.run(store, settings, offline=True, now=SUNDAY)
    assert all(v["status"] in ("ok", "skipped") for v in r["steps"].values()) and r["ok"]
    research = calls["research"]["kw"]
    # pursued company first, then the best undecided matches (screening just scored Gamma's new job)
    assert research["company_ids"][0] == acme and set(research["company_ids"]) == {acme, beta, gamma}
    assert research["limit"] == settings.caps.research_per_day
    assert calls["research"]["http_checked"] and calls["research"]["provider"] == "fake"
    assert calls["ideas"]["kw"] == {"company_ids": [acme], "limit": settings.caps.ideas_per_day}
    assert calls["draft"]["kw"] == {"company_ids": [acme], "limit": settings.caps.drafts_per_day}
    assert calls["followups"]["kw"] == {"now": SUNDAY}
    assert isinstance(calls["inbox"]["kw"]["gmail"], FakeGmail) and calls["inbox"]["kw"]["now"] == SUNDAY
    assert r["steps"]["inbox"]["detail"] == "new: 1, replies: 1"
    assert r["steps"]["learn"]["status"] == "ok" and r["steps"]["research"]["detail"] == "2 companies researched"


def test_targets_skip_done_work(env):
    settings, store, (acme, beta, gamma) = env
    store.insert("briefs", [{"company_id": acme, "summary": "done"}])
    store.insert("artifacts", [{"company_id": acme, "title": "t", "idea": "i"}])
    store.insert("outreach", [{"company_id": acme, "channel": "email", "kind": "initial", "body": "hi"}])
    assert daily.research_targets(store, 5) == [beta]
    assert daily.ideas_targets(store, 5) == [] and daily.draft_targets(store, 5) == []
    store.update("artifacts", {"company_id": acme}, {"status": "dropped"})
    assert daily.ideas_targets(store, 5) == [acme]


def test_one_failing_step_does_not_stop_the_others(env, monkeypatch):
    settings, store, _ = env

    def broken(store_, settings_, **kw):
        raise RuntimeError("search provider exploded")

    stub(monkeypatch, "research", run=broken)
    stub(monkeypatch, "ideas", run=lambda s, st, **kw: [1])
    r = daily.run(store, settings, offline=True, now=MONDAY)
    assert r["steps"]["research"]["status"] == "error" and "exploded" in r["steps"]["research"]["detail"]
    assert r["steps"]["ideas"]["status"] == "ok" and r["ok"] is False
    err = store.select("events", {"type": "error"})[-1]["payload"]
    assert err["stage"] == "research" and "RuntimeError" in err["error"]


def test_budget_exceeded_skips_the_remaining_llm_steps(env, monkeypatch):
    settings, store, _ = env

    def out_of_money(store_, settings_, **kw):
        raise BudgetExceeded("daily cap $1.00 reached")

    called = []
    stub(monkeypatch, "research", run=out_of_money)
    stub(monkeypatch, "ideas", run=lambda s, st, **kw: called.append("ideas") or [])
    r = daily.run(store, settings, offline=True, now=MONDAY)
    assert r["steps"]["research"]["detail"].startswith("skipped: today's LLM budget is used up")
    assert r["steps"]["ideas"]["detail"] == "skipped: today's LLM budget is used up" and called == []
    assert r["ok"] is True


def test_live_inbox_needs_gmail_configuration(env, monkeypatch):
    settings, store, _ = env
    stub(monkeypatch, "inbox", sync=lambda s, st, **kw: {"new": 0})
    r = daily.run(store, settings, offline=False, now=MONDAY, http=httpx.Client(
        transport=httpx.MockTransport(lambda req: httpx.Response(404))))
    assert r["steps"]["inbox"]["detail"] == "skipped: Gmail not configured"


def test_offline_with_an_injected_transport_collects(env, tmp_path):
    settings, store, _ = env
    write_sources(settings.sources_path, [("Acme AI", "greenhouse", "acmeai")], {"remoteok": False})
    router = Router({("boards-api.greenhouse.io", "/v1/boards/acmeai/jobs"): fixture("greenhouse_board.json")})
    from jobpilot.collect.http import PoliteClient
    client = PoliteClient(user_agent="JobPilot/0.1 (test)", transport=router.transport(), min_interval=0)
    r = daily.run(store, settings, offline=True, now=MONDAY, http=client)
    assert r["steps"]["collect"]["status"] == "ok" and r["steps"]["collect"]["detail"].startswith("2 new")


def test_optional_import_rules(monkeypatch):
    assert daily.optional("definitely_not_a_module", "run") is None
    stub(monkeypatch, "research", run=lambda: 1)
    assert daily.optional("research", "run")() == 1
    assert daily.optional("research", "missing_attr") is None
    monkeypatch.setitem(sys.modules, "jobpilot.research", None)
    assert daily.optional("research", "run") is None
    assert daily.optional("events", "log") is not None          # real core module


def test_local_time_falls_back_to_utc_for_unknown_zones(tmp_path):
    s = make_settings(tmp_path, timezone="Mars/Olympus_Mons")
    assert daily.local_time(s, MONDAY).utcoffset() == timedelta(0)
    assert daily.local_time(make_settings(tmp_path), MONDAY).utcoffset() == timedelta(hours=5, minutes=30)


def test_digest_mentions_pending_work(env):
    settings, store, (acme, _, _) = env
    store.insert("outreach", [{"company_id": acme, "channel": "email", "kind": "initial", "body": "hi"}])
    store.insert("messages", [{"direction": "in", "received_at": iso(MONDAY)}])
    text = daily.digest(store, settings, {}, MONDAY)
    assert "Waiting for you: 1 draft(s) to review, 1 unhandled repl(ies)." in text
