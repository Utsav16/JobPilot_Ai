"""The runner (CONTRACTS §13): a full cycle with fakes, the kill switch, the constitution, scheduling, failures,
blocked modules, limits, and run_forever's stop conditions."""
from __future__ import annotations

import hashlib
import threading
from datetime import datetime, timedelta

import pytest
from test_runtime_helpers import (CHAT_ID, NOW, UTC, FakeBrowser, FakeMail, FakeTeams, events, iso, local_store,
                                  make_settings, ready_package, seed_job, seed_opportunity, tasks, telegram_settings)

from jobpilot import live
from jobpilot.agent import machine, queue, runner
from jobpilot.config import AgentConfig, Caps
from jobpilot.notify.telegram import FakeTelegram


def fake_report(store, settings, *, now=None):
    return "# JobPilot weekly report\n"


def entrypoints(teams: FakeTeams, **extra):
    return {**teams.entrypoints(), "report.weekly": fake_report, **extra}


@pytest.fixture()
def env(tmp_path):
    settings = make_settings(tmp_path)
    store = local_store(tmp_path, settings)
    yield settings, store
    store.close()


def cycle(store, settings, teams, now=NOW, **kw):
    kw.setdefault("clients", {"browser": FakeBrowser(), "gmail": FakeMail()})
    kw.setdefault("entrypoints", entrypoints(teams))
    return runner.run_cycle(store, settings, offline=True, now=now, **kw)


# --------------------------------------------------------------------------------------------- the whole story
def test_from_a_match_to_an_approval_request_and_after_the_owners_tap_to_applied(tmp_path):
    settings = telegram_settings(tmp_path)
    store = local_store(tmp_path, settings)
    try:
        teams = FakeTeams()
        phone = FakeTelegram(chat_id=CHAT_ID, clock=lambda: NOW.timestamp())
        clients = {"browser": FakeBrowser(), "gmail": FakeMail(), "telegram": phone}
        _, job = seed_job(store, score=85)
        first = cycle(store, settings, teams, clients=clients)
        assert first["ok"] and not first["stopped"], first
        opp = store.select("opportunities")[0]
        assert opp["job_id"] == job["id"] and opp["stage"] == "awaiting_approval"
        assert opp["priority"] == machine.compute_priority(85, 0.9)
        stages = [e["payload"]["to"] for e in events(store, "stage_changed")]
        assert stages == ["discovered", "verified", "qualified", "researched", "people_found", "prepared",
                          "awaiting_approval"]
        assert {"verify.check_job", "research.run", "people.find", "resume.tailor", "apply.prepare",
                "outreach.draft"} <= set(teams.names())
        approval = next(m for m in phone.sent if m["text"].startswith("JobPilot: Approve package"))
        assert [b["text"] for row in approval["buttons"] for b in row] == ["Approve", "Skip", "Stop agent"]
        assert "apply.submit" not in teams.names() and teams.gmail_sent == []       # nothing before approval
        stats = first["stats"]
        assert stats["by_type"]["verify"] == {"done": 1} and stats["by_type"]["prepare"] == {"done": 1}
        assert set(stats["scheduled"]) >= {"notify", "inbox", "collect", "followups", "report"}

        phone.press("Approve", message=phone.sent.index(approval))
        second = cycle(store, settings, teams, now=NOW + timedelta(minutes=30), clients=clients)
        assert second["ok"], second
        opp = machine.get(store, opp["id"])
        assert opp["stage"] == "applied" and opp["approved_at"] is not None
        assert events(store, "package_approved")[-1]["payload"]["by"] == "owner:telegram"
        assert store.select("applications")[0]["status"] == "submitted"
        assert [m["to"] for m in teams.gmail_sent] == ["lead0@acmefreight.example"]
        assert store.count("outreach", {"channel": "linkedin_manual", "status": "approved"}) == 1   # pasted by hand
        runs = store.select("agent_runs", order="id")
        assert [r["kind"] for r in runs] == ["cycle", "heartbeat", "cycle", "heartbeat"]
        sha = hashlib.sha256((settings.brain_dir / "constitution.md").read_bytes()).hexdigest()
        assert all(r["stats"]["constitution_sha256"] == sha for r in runs)
        assert runs[0]["finished_at"] and runs[0]["ok"] is True and "task(s)" in runs[0]["summary"]
        assert runs[1]["stats"]["cycle_run_id"] == runs[0]["id"] and runs[1]["stats"]["agent_enabled"] is True
    finally:
        store.close()


# --------------------------------------------------------------------------------------------- stop + constitution
def test_kill_switch_stops_the_cycle_at_once(env):
    settings, store = env
    seed_job(store)
    live.stop(store, settings, reason="test")
    teams = FakeTeams()
    result = cycle(store, settings, teams)
    assert result["stopped"] is True and result["ok"] is True and "kill switch" in result["summary"]
    assert tasks(store) == [] and store.select("opportunities") == [] and teams.calls == []
    heartbeat = store.select("agent_runs", {"kind": "heartbeat"})[0]
    assert heartbeat["stats"]["agent_enabled"] is False


def test_stop_pressed_during_a_cycle_ends_it_before_the_next_task(env):
    settings, store = env
    seen = []

    def stopping_collect(ctx, task):
        seen.append(task["type"])
        live.stop(ctx.store, ctx.settings, reason="owner pressed stop")
        return {}

    queue.enqueue(store, "report", priority=10, run_after=NOW)
    result = cycle(store, settings, FakeTeams(), handlers={"collect": stopping_collect, "notify": lambda c, t: {}},
                   clients={"browser": FakeBrowser(), "gmail": None})
    assert result["stopped"] is True and result["stats"]["stopped"] == "kill switch"
    assert "collect" in seen and queue.counts(store)["queued"] >= 1


def test_refuses_to_run_without_the_constitution(env, tmp_path):
    settings, store = env
    settings = settings.model_copy(update={"brain_dir": tmp_path / "no-brain"})
    seed_job(store)
    teams = FakeTeams()
    result = cycle(store, settings, teams)
    assert result["refused"] is True and result["ok"] is False
    run = store.select("agent_runs", {"kind": "cycle"})[0]
    assert "refuses to run without its constitution" in run["error"] and run["stats"]["constitution_sha256"] is None
    assert tasks(store) == [] and teams.calls == []


def test_constitution_fallback_without_the_brain_module(env, tmp_path):
    settings, _ = env
    brain = tmp_path / "brain"
    brain.mkdir()
    (brain / "constitution.md").write_text("# rules\n1.1 Truth.\n", encoding="utf-8")
    s = settings.model_copy(update={"brain_dir": brain})
    sha, why = runner.constitution(s, {"brain.constitution.load": None})
    assert why is None and sha == hashlib.sha256((brain / "constitution.md").read_bytes()).hexdigest()
    (brain / "constitution.md").write_text("  \n", encoding="utf-8")
    assert "is empty" in runner.constitution(s, {"brain.constitution.load": None})[1]


# --------------------------------------------------------------------------------------------- blocked modules
def test_a_missing_module_blocks_the_task_until_it_is_installed(env):
    settings, store = env
    seed_job(store)
    teams = FakeTeams()
    missing = entrypoints(teams, **{"verify.check_job": None})
    cycle(store, settings, teams, entrypoints=missing)
    blocked = tasks(store, type="verify")
    assert len(blocked) == 1 and blocked[0]["status"] == "blocked"
    assert blocked[0]["error"] == "module jobpilot.verify not available yet (needs jobpilot.verify.check_job)"
    cycle(store, settings, teams, now=NOW + timedelta(minutes=30), entrypoints=missing)
    assert len(tasks(store, type="verify")) == 1                      # no new task every cycle
    third = cycle(store, settings, teams, now=NOW + timedelta(hours=1))
    assert third["stats"]["resumed"] == [blocked[0]["id"]]
    assert tasks(store, type="verify")[0]["status"] == "done"
    assert store.select("opportunities")[0]["stage"] == "awaiting_approval"


def test_periodic_tasks_of_missing_modules_are_not_scheduled(env):
    settings, store = env
    teams = FakeTeams()
    result = cycle(store, settings, teams, entrypoints=entrypoints(teams, **{"brain.reflect.daily": None}))
    assert result["stats"]["scheduled"]["reflect"].startswith("module jobpilot.brain.reflect not available yet")
    assert tasks(store, type="reflect") == []


# --------------------------------------------------------------------------------------------- failures + limits
class Broken(FakeTeams):
    def check_job(self, store, settings, job_id, **kw):
        raise RuntimeError("upstream rejected api_key=sk-test-abcdefghijklmnop0123 for this request")


def test_a_failing_task_is_retried_then_blocks_the_opportunity(env):
    settings, store = env
    seed_job(store)
    teams = Broken()
    for minutes in (0, 3, 10):
        cycle(store, settings, teams, now=NOW + timedelta(minutes=minutes))
    t = tasks(store, type="verify")
    assert len(t) == 1 and t[0]["status"] == "failed" and t[0]["attempts"] == 3
    fails = [e["payload"] for e in events(store, "task_failed")]
    assert [f["final"] for f in fails] == [False, False, True] and fails[0]["task_type"] == "verify"
    assert all("sk-test-abcdefghijklmnop0123" not in f["error"] for f in fails)
    assert "sk-test" not in t[0]["error"]
    opp = store.select("opportunities")[0]
    assert opp["stage"] == "blocked" and opp["blocked_reason"].startswith("verify failed 3 time(s): RuntimeError")
    assert store.select("notifications", {"type": "alert"})


class BudgetExceeded(RuntimeError):
    """Same class name as ai.BudgetExceeded (the runner matches names)."""


class CapReached(RuntimeError):
    pass


class SearchCapReached(CapReached):
    pass


@pytest.mark.parametrize("exc", [BudgetExceeded("daily cap $1.00"), SearchCapReached("search_queries_per_day")])
def test_daily_limits_defer_to_the_next_local_day(env, exc):
    settings, store = env
    seed_job(store)

    class Limited(FakeTeams):
        def check_job(self, store, settings, job_id, **kw):
            raise exc

    result = cycle(store, settings, Limited())
    t = tasks(store, type="verify")[0]
    assert t["status"] == "queued" and t["attempts"] == 0
    assert t["run_after"] == "2026-12-16T18:30:00+00:00"              # midnight IST
    assert result["stats"]["by_type"]["verify"] == {"deferred": 1}
    assert events(store, "task_failed") == []


def test_caps_and_quiet_hours_defer_tasks(env):
    settings, store = env
    settings = settings.model_copy(update={"caps": Caps(verifications_per_day=0)})
    seed_job(store)
    cycle(store, settings, FakeTeams())
    t = tasks(store, type="verify")[0]
    assert t["status"] == "queued" and t["result"]["deferred"] == "cap reached: 0/0 today (verifications_per_day)"
    # an approved email at 22:30 IST waits for 08:00 IST
    w = ready_package(store, application=False, linkedin=False)
    store.update("outreach", {"id": w["emails"][0]["id"]}, {"status": "approved"})
    store.update("opportunities", {"id": w["opp"]["id"]}, {"approved_at": iso(NOW)})
    late = datetime(2026, 12, 16, 17, 0, tzinfo=UTC)
    teams = FakeTeams()
    cycle(store, settings, teams, now=late)
    send = tasks(store, type="send")[0]
    assert send["status"] == "queued" and send["run_after"] == "2026-12-17T02:30:00+00:00"
    assert send["result"]["deferred"].startswith("quiet hours") and teams.gmail_sent == []
    cycle(store, settings, teams, now=datetime(2026, 12, 17, 2, 31, tzinfo=UTC))
    assert len(teams.gmail_sent) == 1 and machine.get(store, w["opp"]["id"])["stage"] == "outreach_sent"


def test_max_tasks_bounds_a_cycle(env):
    settings, store = env
    for i in range(3):
        seed_job(store, title=f"Role {i}")
    result = cycle(store, settings, FakeTeams(), max_tasks=2)
    assert sum(result["stats"]["outcomes"].values()) == 2 and result["stats"]["max_tasks_reached"] is True


# --------------------------------------------------------------------------------------------- scheduling
def test_schedule_rules():
    s = make_settings_tmp()
    every = runner.Every(timedelta(hours=6))
    assert every.due(None, NOW, s) and not every.due(NOW - timedelta(hours=5), NOW, s)
    assert every.due(NOW - timedelta(hours=6), NOW, s)
    daily = runner.At(22, 0)                                            # 22:00 IST = 16:30 UTC
    assert daily.slot(NOW, s) == datetime(2026, 12, 15, 16, 30, tzinfo=UTC)
    assert not daily.due(datetime(2026, 12, 15, 17, 0, tzinfo=UTC), NOW, s)
    assert daily.due(datetime(2026, 12, 15, 16, 0, tzinfo=UTC), NOW, s)
    sunday = runner.At(18, 0, weekday=6)                                # Sunday 18:00 IST
    assert sunday.slot(NOW, s) == datetime(2026, 12, 13, 12, 30, tzinfo=UTC)
    monday = runner.At(8, 0, weekday=0)
    assert monday.slot(NOW, s) == datetime(2026, 12, 14, 2, 30, tzinfo=UTC)
    assert monday.slot(datetime(2026, 12, 14, 2, 0, tzinfo=UTC), s) == datetime(2026, 12, 7, 2, 30, tzinfo=UTC)


def make_settings_tmp():
    from jobpilot.config import Settings
    return Settings(timezone="Asia/Kolkata")


def test_periodic_tasks_are_scheduled_once_per_period(env):
    settings, store = env
    teams = FakeTeams()
    cycle(store, settings, teams)
    cycle(store, settings, teams, now=NOW + timedelta(minutes=5))
    counts = {t: len(tasks(store, type=t)) for t in ("collect", "inbox", "notify", "followups", "reflect", "sprint",
                                                     "report")}
    assert counts == {"collect": 1, "inbox": 1, "notify": 2, "followups": 1, "reflect": 1, "sprint": 1, "report": 1}
    cycle(store, settings, teams, now=NOW + timedelta(minutes=20))
    assert len(tasks(store, type="inbox")) == 2 and len(tasks(store, type="collect")) == 1
    cycle(store, settings, teams, now=NOW + timedelta(hours=6, minutes=1))
    assert len(tasks(store, type="collect")) == 2
    cycle(store, settings, teams, now=datetime(2026, 12, 16, 16, 31, tzinfo=UTC))    # 22:01 IST
    assert len(tasks(store, type="reflect")) == 2 and len(tasks(store, type="report")) == 1


def test_no_gmail_no_inbox_task(env, tmp_path):
    settings, store = env
    cycle(store, settings, FakeTeams(), clients={"browser": FakeBrowser(), "gmail": None})
    assert tasks(store, type="inbox") == []


# --------------------------------------------------------------------------------------------- run_forever
class Clock:
    def __init__(self, on_sleep=None):
        self.t = 0.0
        self.sleeps = 0
        self.on_sleep = on_sleep

    def monotonic(self):
        return self.t

    def sleep(self, seconds):
        self.sleeps += 1
        self.t += seconds
        if self.on_sleep:
            self.on_sleep(self)


def forever(store, settings, clock, **kw):
    settings = settings.model_copy(update={"agent": AgentConfig(cycle_minutes=1)})
    teams = FakeTeams()
    runner.run_forever(store, settings, offline=True, clients={"browser": FakeBrowser(), "gmail": None},
                       entrypoints=entrypoints(teams), sleep=clock.sleep, monotonic=clock.monotonic, **kw)
    return events(store, "agent_stopped")[-1]["payload"]


def test_run_forever_stops_on_the_event(env):
    settings, store = env
    stop = threading.Event()
    clock = Clock(on_sleep=lambda c: stop.set() if c.sleeps == 3 else None)
    assert forever(store, settings, clock, stop_event=stop)["reason"] == "stop requested"
    assert events(store, "agent_started")[0]["payload"]["offline"] is True
    assert store.count("agent_runs", {"kind": "cycle"}) == 1


def test_run_forever_stops_on_the_stop_file_quickly(env):
    settings, store = env
    clock = Clock(on_sleep=lambda c: live.stop_file(settings).write_text("x") if c.sleeps == 2 else None)
    live.stop_file(settings).parent.mkdir(parents=True, exist_ok=True)
    payload = forever(store, settings, clock)
    assert payload["reason"] == "kill switch (data/STOP)" and clock.sleeps <= 3


def test_run_forever_cycles_and_max_cycles(env):
    settings, store = env
    payload = forever(store, settings, Clock(), max_cycles=2)
    assert payload == {"runner": "worker", "reason": "2 cycle(s) done", "cycles": 2}
    assert store.count("agent_runs", {"kind": "cycle"}) == 2


def test_run_forever_ctrl_c_is_clean(env):
    settings, store = env

    def interrupt(clock):
        raise KeyboardInterrupt

    assert forever(store, settings, Clock(on_sleep=interrupt))["reason"] == "interrupted (Ctrl+C)"


def test_run_forever_does_not_start_when_stopped(env):
    settings, store = env
    live.stop(store, settings)
    assert forever(store, settings, Clock())["reason"] == "kill switch"
    assert store.count("agent_runs") == 0


def test_offline_cycle_builds_fakes_and_never_opens_a_real_browser(env):
    settings, store = env
    clients, injected, owned = runner.build_clients(settings, offline=True)
    try:
        assert injected == frozenset()
        assert type(clients["telegram"]).__name__ == "FakeTelegram"
        assert clients["browser"] is None or getattr(clients["browser"], "real", False) is False
        with pytest.raises(Exception, match="offline"):
            clients["http"].get("https://example.com/")
    finally:
        runner._close(owned)


def test_unknown_task_types_without_a_handler_are_blocked(env):
    settings, store = env
    _, job = seed_job(store)
    opp = seed_opportunity(store, job, stage="blocked")
    queue.enqueue(store, "screen", run_after=NOW)
    registry_without_screen = {"screen": None}
    result = cycle(store, settings, FakeTeams(), handlers=registry_without_screen)
    t = tasks(store, type="screen")[0]
    assert t["status"] == "blocked" and t["error"] == "no handler for task type screen"
    assert result["stats"]["by_type"]["screen"] == {"blocked": 1}
    assert machine.get(store, opp["id"])["stage"] == "blocked"


def test_blocked_tasks_of_closed_opportunities_are_cancelled_not_resumed(env):
    settings, store = env
    _, job = seed_job(store)
    opp = seed_opportunity(store, job)
    t = queue.enqueue(store, "verify", opportunity_id=opp["id"], run_after=NOW)
    queue.block(store, t["id"], "module jobpilot.verify not available yet (needs jobpilot.verify.check_job)")
    machine.set_stage(store, opp["id"], "closed", reason="owner closed it", now=NOW)
    result = cycle(store, settings, FakeTeams())
    assert result["stats"]["resumed"] == [] and queue.get(store, t["id"])["status"] == "cancelled"


def test_a_task_deferred_by_the_kill_switch_is_ready_when_the_owner_restarts(env):
    settings, store = env
    seen = []

    def stop_then_more(ctx, task):
        seen.append(task["id"])
        live.stop(ctx.store, ctx.settings)
        return {}

    queue.enqueue(store, "screen", priority=99, run_after=NOW)
    later_task = queue.enqueue(store, "report", priority=98, run_after=NOW)
    # the kill switch is checked before each claim, so a task claimed in the same instant is deferred to "now"
    from jobpilot.agent import handlers as h
    ctx = h.TaskContext(store=store, settings=settings, now=NOW, offline=True)
    claimed = queue.claim(store, runner="r", types=["report"], now=NOW)
    live.stop(store, settings)
    assert runner._run_task(ctx, claimed, {**h.HANDLERS, "report": stop_then_more}) == "stopped"
    row = queue.get(store, later_task["id"])
    assert row["status"] == "queued" and row["run_after"] == iso(NOW) and row["attempts"] == 0
    assert seen == []
