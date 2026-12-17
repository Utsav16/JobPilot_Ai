"""Task handlers: what each one calls (through injected entrypoints) and how it moves the opportunity."""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from test_runtime_helpers import (CHAT_ID, NOW, FakeBrowser, FakeMail, FakeTeams, events, iso, local_store,
                                  make_settings, ready_package, seed_contact, seed_job, seed_opportunity,
                                  seed_outreach, seed_verification, tasks, telegram_settings)

from jobpilot.agent import handlers as h
from jobpilot.agent import machine
from jobpilot.agent.common import MissingModule
from jobpilot.notify.telegram import FakeTelegram


@pytest.fixture()
def env(tmp_path):
    settings = make_settings(tmp_path)
    store = local_store(tmp_path, settings)
    yield settings, store
    store.close()


def ctx_for(store, settings, teams=None, *, offline=True, clients=None, injected=frozenset(), without=()):
    teams = teams or FakeTeams()
    base = {"http": None, "gmail": FakeMail(), "browser": FakeBrowser(), "search": None, "finder": None,
            "telegram": None}
    base.update(clients or {})
    return h.TaskContext(store=store, settings=settings, now=NOW, offline=offline, runner="test", clients=base,
                         injected=frozenset(injected), entrypoints=teams.entrypoints(without=without))


def task_for(opp, type_, **payload):
    return {"id": 1, "type": type_, "opportunity_id": opp["id"] if opp else None, "payload": payload}


# --------------------------------------------------------------------------------------------- verify
@pytest.mark.parametrize("verdict,trust,stage,reason", [
    ("verified", 0.9, "verified", "verdict verified"),
    ("unknown", 0.3, "verified", "verdict unknown"),
    ("suspicious", 0.5, "blocked", "verification suspicious (trust 50%)"),
    ("scam", 0.05, "closed", "scam: scam_phrases"),
])
def test_verify_moves_by_verdict(env, verdict, trust, stage, reason):
    settings, store = env
    teams = FakeTeams(verdict=verdict, trust=trust)
    _, job = seed_job(store, score=80)
    opp = seed_opportunity(store, job)
    result = h.handle_verify(ctx_for(store, settings, teams), task_for(opp, "verify"))
    row = machine.get(store, opp["id"])
    assert result["verdict"] == verdict and row["stage"] == stage
    assert row["priority"] == machine.compute_priority(80, trust)
    assert reason in (events(store, "stage_changed")[-1]["payload"]["reason"] or "")
    if verdict == "scam":
        alert = store.select("notifications", {"type": "alert"})[0]
        assert "looks like a scam" in alert["payload"]["text"] and "Never send money" in alert["payload"]["text"]


def test_verify_reuses_a_fresh_check_unless_the_owner_asks(env):
    settings, store = env
    teams = FakeTeams()
    _, job = seed_job(store)
    seed_verification(store, job, checked_at=NOW - timedelta(hours=2))
    opp = seed_opportunity(store, job)
    assert h.handle_verify(ctx_for(store, settings, teams), task_for(opp, "verify"))["reused"] is True
    assert teams.names() == []
    store.update("opportunities", {"id": opp["id"]}, {"stage": "blocked"})
    h.handle_verify(ctx_for(store, settings, teams), task_for(opp, "verify", by="owner"))
    assert teams.names() == ["verify.check_job"] and machine.get(store, opp["id"])["stage"] == "verified"


def test_missing_module_raises_missing_module(env):
    settings, store = env
    _, job = seed_job(store)
    opp = seed_opportunity(store, job)
    with pytest.raises(MissingModule, match=r"module jobpilot\.verify not available yet"):
        h.handle_verify(ctx_for(store, settings, without=("verify.check_job",)), task_for(opp, "verify"))


# --------------------------------------------------------------------------------------------- qualify
@pytest.mark.parametrize("score,trust,decided,stage", [
    (85, 0.9, None, "qualified"),       # 51 + 36 = 87 >= 75
    (70, 0.5, None, "blocked"),         # 42 + 20 = 62: gray zone (55-75)
    (60, 0.2, None, "closed"),          # 36 + 8 = 44 < 55
    (50, 0.2, "pursue", "qualified"),   # the owner pursued it
])
def test_qualify(env, score, trust, decided, stage):
    settings, store = env
    _, job = seed_job(store, score=score, decided=decided, status="pursuing" if decided else "shortlisted")
    seed_verification(store, job, score=trust)
    opp = seed_opportunity(store, job, stage="verified")
    result = h.handle_qualify(ctx_for(store, settings), task_for(opp, "qualify"))
    assert result["stage"] == stage and machine.get(store, opp["id"])["stage"] == stage
    if stage == "blocked":
        assert machine.get(store, opp["id"])["blocked_reason"].startswith("question: pursue this job? priority 62")
    if stage == "qualified":
        assert events(store, "qualified")[-1]["payload"]["opportunity_id"] == opp["id"]


def test_qualify_owner_override_unblocks(env):
    settings, store = env
    _, job = seed_job(store, score=60)
    seed_verification(store, job, verdict="suspicious", score=0.5)
    opp = seed_opportunity(store, job, stage="blocked")
    assert h.handle_qualify(ctx_for(store, settings), task_for(opp, "qualify"))["skipped"].startswith("blocked")
    result = h.handle_qualify(ctx_for(store, settings), task_for(opp, "qualify", by="owner", override="verification"))
    assert result["stage"] == "qualified" and "override: verification" in result["reason"]


# --------------------------------------------------------------------------------------------- research / people
def test_research_calls_the_research_team_once_per_company(env):
    settings, store = env
    teams = FakeTeams()
    _, job = seed_job(store)
    opp = seed_opportunity(store, job, stage="qualified")
    result = h.handle_research(ctx_for(store, settings, teams), task_for(opp, "research"))
    assert result["ran"] is True and machine.get(store, opp["id"])["stage"] == "researched"
    name, kw = teams.calls[0]
    assert name == "research.run" and kw["company_ids"] == [job["company_id"]] and kw["limit"] == 1
    assert kw["http"] is None                              # offline: research uses its own synthetic web
    _, job2 = seed_job(store, title="Second role")         # same company: the brief is reused
    opp2 = seed_opportunity(store, job2, stage="qualified")
    assert h.handle_research(ctx_for(store, settings, teams), task_for(opp2, "research"))["ran"] is False
    assert len(teams.calls) == 1


def test_research_without_a_brief_raises(env):
    settings, store = env

    class NoBrief(FakeTeams):
        def research_run(self, store, settings, **kw):
            return []

    _, job = seed_job(store)
    opp = seed_opportunity(store, job, stage="qualified")
    with pytest.raises(RuntimeError, match="research saved no brief"):
        h.handle_research(ctx_for(store, settings, NoBrief()), task_for(opp, "research"))
    assert machine.get(store, opp["id"])["stage"] == "qualified"


def test_find_people_zero_people_is_fine(env):
    settings, store = env
    teams = FakeTeams(people=0)
    _, job = seed_job(store)
    opp = seed_opportunity(store, job, stage="researched")
    assert h.handle_find_people(ctx_for(store, settings, teams), task_for(opp, "find_people"))["people"] == 0
    assert machine.get(store, opp["id"])["stage"] == "people_found"


# --------------------------------------------------------------------------------------------- prepare
def _people_found(store, *, verified=True):
    company, job = seed_job(store)
    seed_verification(store, job)
    if verified:
        seed_contact(store, company)
    return company, job, seed_opportunity(store, job, stage="people_found", priority=87)


def test_prepare_builds_the_package_and_asks_for_approval(tmp_path):
    settings = telegram_settings(tmp_path)
    store = local_store(tmp_path, settings)
    try:
        teams = FakeTeams()
        company, job, opp = _people_found(store)
        ctx = ctx_for(store, settings, teams, clients={"telegram": FakeTelegram(chat_id=CHAT_ID)})
        result = h.handle_prepare(ctx, task_for(opp, "prepare"))
        assert result["stage"] == "awaiting_approval"
        row = machine.get(store, opp["id"])
        pkg = row["package"]
        assert pkg["resume_version_id"] and pkg["application_id"] and len(pkg["outreach_ids"]) == 1
        assert len(pkg["linkedin_ids"]) == 1 and pkg["artifact_id"] is None
        assert row["stage"] == "awaiting_approval" and row["approved_at"] is None
        assert teams.names() == ["resume.tailor", "apply.detect_ats", "apply.prepare", "outreach.draft"]
        assert dict(teams.calls)["apply.prepare"]["resume_version_id"] == pkg["resume_version_id"]
        assert [(n["channel"], n["status"]) for n in store.select("notifications")] == [("dashboard", "sent"),
                                                                                     ("telegram", "pending")]
        assert [t["type"] for t in tasks(store)] == ["notify"]          # deliver the phone message this cycle
        stages = [e["payload"]["to"] for e in events(store, "stage_changed")]
        assert stages[-2:] == ["prepared", "awaiting_approval"]
        assert events(store, "prepared")[-1]["payload"]["application_id"] == pkg["application_id"]
    finally:
        store.close()


def test_prepare_without_ats_or_people_blocks(env):
    settings, store = env
    teams = FakeTeams(ats="other", linkedin=False)
    _, _, opp = _people_found(store, verified=False)
    result = h.handle_prepare(ctx_for(store, settings, teams), task_for(opp, "prepare"))
    assert result["stage"] == "blocked" and "apply.prepare" not in teams.names()
    reason = machine.get(store, opp["id"])["blocked_reason"]
    assert reason.startswith("nothing to prepare: no supported application form")
    assert store.select("notifications") == []


def test_prepare_rebuild_only_for_the_owner(env):
    settings, store = env
    teams = FakeTeams()
    _, _, opp = _people_found(store)
    h.handle_prepare(ctx_for(store, settings, teams), task_for(opp, "prepare"))
    assert h.handle_prepare(ctx_for(store, settings, teams), task_for(opp, "prepare"))["skipped"]
    result = h.handle_prepare(ctx_for(store, settings, teams), task_for(opp, "prepare", by="owner"))
    assert result["stage"] == "awaiting_approval"
    assert len(store.select("resume_versions")) == 2                     # a fresh tailored version
    assert len(store.select("outreach")) == 2                            # existing drafts are reused
    assert sum(1 for n in store.select("notifications") if n["status"] == "expired") == 1
    store.update("opportunities", {"id": opp["id"]}, {"approved_at": iso(NOW)})
    assert "already approved" in h.handle_prepare(ctx_for(store, settings, teams),
                                                  task_for(opp, "prepare", by="owner"))["skipped"]


def test_prepare_needs_every_entrypoint(env):
    settings, store = env
    _, _, opp = _people_found(store)
    with pytest.raises(MissingModule, match="resume.tailor"):
        h.handle_prepare(ctx_for(store, settings, without=("resume.tailor",)), task_for(opp, "prepare"))


# --------------------------------------------------------------------------------------------- apply / send
def _approved(store, **kw):
    w = ready_package(store, **kw)
    if w["application"]:
        store.update("applications", {"id": w["application"]["id"]}, {"status": "approved"})
    for row in w["emails"]:
        store.update("outreach", {"id": row["id"]}, {"status": "approved"})
    store.update("opportunities", {"id": w["opp"]["id"]}, {"approved_at": iso(NOW)})
    return w


def test_apply_submits_only_approved_applications(env):
    settings, store = env
    teams = FakeTeams()
    w = ready_package(store)
    t = task_for(w["opp"], "apply", application_id=w["application"]["id"])
    assert "not approved" in h.handle_apply(ctx_for(store, settings, teams), t)["skipped"]
    assert teams.names() == []
    store.update("applications", {"id": w["application"]["id"]}, {"status": "approved"})
    assert h.handle_apply(ctx_for(store, settings, teams), t)["status"] == "submitted"
    assert machine.get(store, w["opp"]["id"])["stage"] == "applied"
    assert isinstance(dict(teams.calls)["apply.submit"]["browser"], FakeBrowser)


def test_apply_needs_human_blocks_and_alerts(env):
    settings, store = env
    teams = FakeTeams(submit_status="needs_human")
    w = _approved(store)
    h.handle_apply(ctx_for(store, settings, teams), task_for(w["opp"], "apply"))
    opp = machine.get(store, w["opp"]["id"])
    assert opp["stage"] == "blocked" and opp["blocked_reason"] == "application needs human: CAPTCHA on the form"
    assert "the application needs you" in store.select("notifications", {"type": "alert"})[0]["payload"]["text"]


def test_apply_offline_never_opens_a_real_browser(env):
    settings, store = env
    w = _approved(store)
    with pytest.raises(MissingModule, match="apply.browser"):
        h.handle_apply(ctx_for(store, settings, clients={"browser": None}), task_for(w["opp"], "apply"))


def test_send_sends_only_the_packages_approved_emails(env):
    settings, store = env
    teams = FakeTeams()
    w = _approved(store, application=False)
    other_company, other_job = seed_job(store, company="Other Co", domain="other.example")
    stray = seed_outreach(store, other_company, other_job, seed_contact(store, other_company, email="x@other.example"),
                          status="approved")
    result = h.handle_send(ctx_for(store, settings, teams), task_for(w["opp"], "send",
                                                                     outreach_ids=[w["emails"][0]["id"]]))
    assert result["sent"] == 1 and teams.gmail_sent[0]["to"] == w["contacts"][0]["email"]
    assert store.select("outreach", {"id": stray["id"]})[0]["status"] == "approved"
    assert machine.get(store, w["opp"]["id"])["stage"] == "outreach_sent"
    assert h.handle_send(ctx_for(store, settings, teams), task_for(w["opp"], "send"))["note"] == \
        "nothing approved to send"


def test_send_defers_while_emails_wait(env):
    settings, store = env

    class Quiet(FakeTeams):
        def send_approved(self, store, settings, **kw):
            return {"sent": [], "skipped": [{"id": i, "reason": "quiet hours (21:00-08:00 Asia/Kolkata)"}
                                            for i in kw["outreach_ids"]], "failed": [], "quiet_hours": True}

    w = _approved(store, application=False)
    with pytest.raises(h.Defer) as info:
        h.handle_send(ctx_for(store, settings, Quiet()), task_for(w["opp"], "send"))
    assert "1 approved email(s) not sent yet: quiet hours" in info.value.reason
    assert info.value.until == NOW + timedelta(hours=1)


def test_send_live_without_gmail_or_with_the_switch_off_defers(env):
    settings, store = env
    w = _approved(store, application=False)
    ctx = ctx_for(store, settings, offline=False, clients={"gmail": None})
    with pytest.raises(h.Defer, match="Gmail is not configured"):
        h.handle_send(ctx, task_for(w["opp"], "send"))
    configured = settings.model_copy(update={"gmail_client_id": "id", "gmail_client_secret": "s",
                                             "gmail_refresh_token": "r"})
    ctx = ctx_for(store, configured, offline=False, clients={"gmail": None})
    with pytest.raises(h.Defer, match="send_enabled is off"):
        h.handle_send(ctx, task_for(w["opp"], "send"))


# --------------------------------------------------------------------------------------------- periodic handlers
def test_collect_offline_skips_the_network_but_screens(env):
    settings, store = env
    teams = FakeTeams()
    seed_job(store, status="new")
    result = h.handle_collect(ctx_for(store, settings, teams), {"id": 1, "type": "collect", "payload": {}})
    assert result["collect"] == "skipped: offline (no network)" and result["screen"]["screened"] == 1
    assert "collect.run" not in teams.names()
    h.handle_collect(ctx_for(store, settings, teams, injected={"http"}), {"id": 2, "type": "collect", "payload": {}})
    assert "collect.run" in teams.names()


def test_inbox_screens_job_alert_jobs(env):
    settings, store = env
    teams = FakeTeams()

    class Alerts(FakeTeams):
        def inbox_sync(self, store, settings, *, gmail=None, now=None):
            store.insert("jobs", [{"source_kind": "email_alert", "external_id": "alert-1", "company_name": "Beta",
                                   "title": "Forward Deployed Engineer", "url": "https://beta.example/jobs/1",
                                   "location_text": "Remote, India", "family": "fde",
                                   "description": "Python and LLM work."}])
            return {"new": 1, "job_alert": 1}

    result = h.handle_inbox(ctx_for(store, settings, Alerts()), {"id": 1, "type": "inbox", "payload": {}})
    assert result["inbox"] == {"new": 1, "job_alert": 1} and result["screen"]["screened"] == 1
    assert h.handle_inbox(ctx_for(store, settings, teams, offline=False, clients={"gmail": None}),
                          {"id": 2, "type": "inbox", "payload": {}}) == {"skipped": "Gmail not configured"}


def test_followups_move_to_following_up_and_alert(env):
    settings, store = env
    w = _approved(store, application=False)
    store.update("outreach", {"id": w["emails"][0]["id"]}, {"status": "sent"})
    store.update("opportunities", {"id": w["opp"]["id"]}, {"stage": "outreach_sent"})

    class Due(FakeTeams):
        def followups(self, store, settings, *, now=None):
            row = seed_outreach(store, w["company"], w["job"], w["contacts"][0], kind="followup1")
            return [row["id"]]

    result = h.handle_followups(ctx_for(store, settings, Due()), {"id": 1, "type": "followups", "payload": {}})
    assert result == {"drafted": 1, "opportunities": [w["opp"]["id"]]}
    assert machine.get(store, w["opp"]["id"])["stage"] == "following_up"
    assert "follow-ups always need you" in store.select("notifications", {"type": "alert"})[0]["payload"]["text"]


def test_report_writes_a_file_and_a_digest(env):
    settings, store = env
    ctx = ctx_for(store, settings, entrypoints_report := FakeTeams())
    ctx.entrypoints = {**ctx.entrypoints, "report.weekly": lambda store, settings, now=None: "# Weekly\n\nok\n"}
    result = h.handle_report(ctx, {"id": 1, "type": "report", "payload": {}})
    assert Path(result["path"]).read_text(encoding="utf-8") == "# Weekly\n\nok\n"
    assert Path(result["path"]).name == "weekly-2026-12-16.md"
    digest = store.select("notifications", {"type": "digest"})[0]
    assert digest["payload"]["title"] == "Weekly report 2026-12-16" and digest["payload"]["path"] == result["path"]
    assert entrypoints_report.calls == []


def test_brain_and_notify_handlers(env):
    settings, store = env
    teams = FakeTeams()
    ctx = ctx_for(store, settings, teams)
    assert h.handle_reflect(ctx, {"id": 1, "type": "reflect"}) == {"reflection": {"lessons": 0}}
    assert h.handle_sprint(ctx, {"id": 2, "type": "sprint"}) == {"sprint": {"candidates": 0}}
    assert h.handle_notify(ctx, {"id": 3, "type": "notify"}) == {"skipped": "telegram not configured"}
    with pytest.raises(MissingModule, match="brain.reflect"):
        h.handle_reflect(ctx_for(store, settings, without=("brain.reflect.daily",)), {"id": 4, "type": "reflect"})


def test_every_task_type_has_a_handler_and_requirements():
    from jobpilot.schema import ENUMS

    assert set(h.HANDLERS) == set(ENUMS[("tasks", "type")]) == set(h.REQUIRES)
