"""Policy (CONTRACTS §11, §13): kill switch, caps counted per local day, quiet hours, the `auto` gates."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from test_runtime_helpers import (NOW, UTC, iso, local_store, make_settings, ready_package, seed_job,
                                  seed_outreach, seed_verification)

from jobpilot import live
from jobpilot.agent import policy, queue
from jobpilot.config import AgentConfig, Caps

IST_MIDNIGHT = datetime(2026, 12, 15, 18, 30, tzinfo=UTC)        # 16 Dec 00:00 IST


@pytest.fixture()
def env(tmp_path):
    settings = make_settings(tmp_path)
    store = local_store(tmp_path, settings)
    yield settings, store
    store.close()


def test_kill_switch_db_and_stop_file(env):
    settings, store = env
    assert policy.allowed(store, settings, "collect", now=NOW) == (True, "ok")
    live.stop(store, settings, reason="test")
    ok, why = policy.allowed(store, settings, "collect", now=NOW)
    assert not ok and why.startswith("kill switch")
    assert policy.check(store, settings, "collect", now=NOW, kill_switch=False).ok      # the owner's own CLI
    store.update("settings", {}, {"agent_enabled": True})
    assert not policy.allowed(store, settings, "collect", now=NOW)[0]                 # data/STOP still there
    live.stop_file(settings).unlink()
    assert policy.allowed(store, settings, "collect", now=NOW)[0]


def test_unknown_action_is_an_error(env):
    settings, store = env
    with pytest.raises(ValueError, match="unknown action"):
        policy.allowed(store, settings, "post_on_linkedin", now=NOW)


def test_email_cap_counts_today_in_the_owners_timezone(env):
    settings, store = env
    settings = settings.model_copy(update={"caps": Caps(send_per_day=2)})
    company, job = seed_job(store)
    for when in (IST_MIDNIGHT - timedelta(minutes=1), IST_MIDNIGHT + timedelta(minutes=1)):   # yesterday, today
        row = seed_outreach(store, company, job, None, status="sent")
        store.update("outreach", {"id": row["id"]}, {"sent_at": iso(when)})
    assert policy.usage(store, settings, now=NOW)["emails_sent"] == 1
    assert policy.allowed(store, settings, "send", now=NOW)[0]
    claim = seed_outreach(store, company, job, None, status="approved")                # another run is sending
    store.update("outreach", {"id": claim["id"]}, {"error": f"sending:run1 at {iso(NOW)}"})
    d = policy.check(store, settings, "send", now=NOW)
    assert not d.ok and d.kind == "cap" and d.reason == "cap reached: 2/2 today (send_per_day)"
    assert d.retry_at == datetime(2026, 12, 16, 18, 30, tzinfo=UTC)                   # next IST midnight


def test_settings_row_caps_override_config(env):
    settings, store = env
    store.upsert("settings", [{"caps": {"verifications_per_day": 1}, "daily_send_cap": 0}])
    _, job = seed_job(store)
    seed_verification(store, job, checked_at=NOW - timedelta(hours=1))
    assert policy.check(store, settings, "verify", now=NOW).reason == "cap reached: 1/1 today (verifications_per_day)"
    assert policy.check(store, settings, "send", now=NOW).reason == "cap reached: 0/0 today (send_per_day)"


def test_each_counter(env):
    settings, store = env
    company, job = seed_job(store)
    t = queue.enqueue(store, "find_people", run_after=NOW)
    queue.claim(store, runner="r", now=NOW)
    assert policy.usage(store, settings, now=NOW)["people_lookups"] == 0          # running: not finished yet
    queue.complete(store, t["id"], {})
    store.insert("applications", [{"job_id": job["id"], "ats": "lever", "form_url": "https://jobs.lever.co/x",
                                   "status": "submitted", "submitted_at": iso(NOW - timedelta(hours=2))}])
    store.insert("briefs", [{"company_id": company["id"], "summary": "s", "created_at": iso(NOW)}])
    store.insert("ai_runs", [{"task": "search", "model": "brave", "cost_usd": 0.0, "created_at": iso(NOW)},
                             {"task": "write", "model": "m", "cost_usd": 0.25, "created_at": iso(NOW)},
                             {"task": "write", "model": "m", "cost_usd": 5.0,
                              "created_at": iso(IST_MIDNIGHT - timedelta(hours=1))}])
    u = policy.usage(store, settings, now=NOW)
    assert u["people_lookups"] == 1 and u["applications"] == 1 and u["research"] == 1
    assert u["search_queries"] == 1 and u["llm_cost_usd"] == 0.25


def test_llm_budget_blocks_llm_actions_only(env):
    settings, store = env
    settings = settings.model_copy(update={"caps": Caps(max_llm_cost_usd_per_day=0.2)})
    store.insert("ai_runs", [{"task": "write", "model": "m", "cost_usd": 0.25, "created_at": iso(NOW)}])
    d = policy.check(store, settings, "research", now=NOW)
    assert not d.ok and d.reason == "cap reached: $0.2500 of $0.20 today (max_llm_cost_usd_per_day)"
    assert policy.allowed(store, settings, "collect", now=NOW)[0]
    assert policy.allowed(store, settings, "notify", now=NOW)[0]


@pytest.mark.parametrize("hour_ist,quiet", [(20, False), (21, True), (23, True), (3, True), (7, True), (8, False),
                                             (12, False)])
def test_quiet_hours_for_send_and_apply(env, hour_ist, quiet):
    settings, store = env
    local = datetime(2026, 12, 16, hour_ist, 30, tzinfo=policy.zone("Asia/Kolkata"))
    now = local.astimezone(UTC)
    for action in ("send", "apply"):
        d = policy.check(store, settings, action, now=now)
        assert d.ok is (not quiet)
        if quiet:
            assert d.kind == "quiet" and d.reason == "quiet hours (21:00-08:00 Asia/Kolkata)"
            assert d.retry_at.astimezone(policy.zone("Asia/Kolkata")).hour == 8
            assert d.retry_at > now
    assert policy.check(store, settings, "research", now=now).ok                      # not a quiet-hours action


def test_quiet_hours_from_the_settings_row(env):
    settings, store = env
    store.upsert("settings", [{"quiet_hours": {"start": "11:00", "end": "13:00", "tz": "Asia/Kolkata"}}])
    assert policy.check(store, settings, "send", now=NOW).kind == "quiet"             # 12:00 IST
    store.update("settings", {}, {"quiet_hours": {"start": "10:00", "end": "10:00"}})
    assert policy.check(store, settings, "send", now=NOW).ok                          # start == end: never quiet
    store.update("settings", {}, {"quiet_hours": {"start": "25:00", "end": "08:00"}})
    d = policy.check(store, settings, "send", now=NOW)
    assert not d.ok and d.kind == "config" and "HH:MM" in d.reason


def test_effective_autonomy_is_the_stricter_one(env):
    settings, store = env
    assert policy.effective_autonomy(store, settings) == "approve_package"
    store.upsert("settings", [{"autonomy": "auto"}])
    assert policy.effective_autonomy(store, settings, {"autonomy": "approve_package"}) == "approve_package"
    assert policy.effective_autonomy(store, settings, {"autonomy": "auto"}) == "auto"
    store.update("settings", {}, {"autonomy": "approve_each"})
    assert policy.effective_autonomy(store, settings, {"autonomy": "auto"}) == "approve_each"


# --------------------------------------------------------------------------------------------- auto gates
@pytest.fixture()
def auto_env(env):
    settings, store = env
    store.upsert("settings", [{"autonomy": "auto"}])
    return settings, store


def test_auto_gates_pass_for_a_clean_package(auto_env):
    settings, store = auto_env
    w = ready_package(store, autonomy="auto")
    ok, gates = policy.auto_approvable(store, settings, w["opp"], now=NOW)
    assert ok, gates
    assert "autonomy is auto" in gates and "package complete" in gates
    assert any(g.startswith("verification verified with trust 0.90") for g in gates)
    assert any("recipient verified; email_status verified" in g for g in gates)


@pytest.mark.parametrize("case,expect", [
    ("low_trust", "verification verified with trust 0.70"),
    ("unknown", "verification unknown"),
    ("rubric", "checks failed: rubric >= 4"),
    ("risky", "email is risky"),
    ("followup", "kind followup1 (follow-ups and replies need the owner)"),
    ("answered", "the recipient wrote to the owner"),
    ("app_checks", "checks not ok"),
    ("not_auto", "autonomy is approve_package"),
    ("stopped", "agent enabled"),
    ("quiet", "send: quiet hours"),
    ("too_many", "3 email recipient(s) (at most 2 per company)"),
    ("approved", "already approved"),
])
def test_each_auto_gate_can_fail(auto_env, case, expect):
    settings, store = auto_env
    now = NOW
    kwargs = {"autonomy": "auto"}
    if case == "low_trust":
        kwargs["trust"] = 0.7
    if case == "unknown":
        kwargs["verdict"] = "unknown"
    if case == "rubric":
        kwargs["checks"] = {**{"facts": {"ok": True}, "them": {"ok": True}}, "rubric": {"score": 3}, "ok": True}
    if case == "risky":
        kwargs["email_status"] = "risky"
    if case == "too_many":
        kwargs["emails"] = 3
    w = ready_package(store, **kwargs)
    if case == "followup":
        store.update("outreach", {"id": w["emails"][0]["id"]}, {"kind": "followup1"})
    if case == "answered":
        store.insert("messages", [{"direction": "in", "gmail_message_id": "m1",
                                   "from_addr": f"Someone <{w['contacts'][0]['email'].upper()}>"}])
    if case == "app_checks":
        store.update("applications", {"id": w["application"]["id"]}, {"checks": {"ok": False}})
    if case == "not_auto":
        store.update("settings", {}, {"autonomy": "approve_package"})
    if case == "stopped":
        live.stop(store, settings)
    if case == "quiet":
        now = datetime(2026, 12, 16, 17, 0, tzinfo=UTC)           # 22:30 IST
    if case == "approved":
        store.update("opportunities", {"id": w["opp"]["id"]}, {"approved_at": iso(NOW)})
    ok, failed = policy.auto_approvable(store, settings, w["opp"], now=now)
    assert not ok
    assert any(expect in f for f in failed), failed


def test_auto_gate_trust_bar_comes_from_config(auto_env):
    settings, store = auto_env
    settings = settings.model_copy(update={"agent": AgentConfig(auto_mode_min_trust=0.95)})
    w = ready_package(store, autonomy="auto", trust=0.9)
    ok, failed = policy.auto_approvable(store, settings, w["opp"], now=NOW)
    assert not ok and any("needs verified >= 0.95" in f for f in failed)
