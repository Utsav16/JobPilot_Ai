"""Opportunity state machine (CONTRACTS §11): discover, set_stage, advance (incl. approval handling)."""
from __future__ import annotations

from datetime import timedelta

import pytest
from ops_fakes import FakeStore
from test_runtime_helpers import (NOW, events, iso, local_store, make_settings, ready_package, seed_job,
                                  seed_opportunity, seed_verification, tasks)

from jobpilot import live
from jobpilot.agent import machine, queue
from jobpilot.config import AgentConfig


@pytest.fixture()
def env(tmp_path):
    settings = make_settings(tmp_path)
    store = local_store(tmp_path, settings)
    yield settings, store
    store.close()


# --------------------------------------------------------------------------------------------- priority
def test_priority_formula():
    assert machine.compute_priority(80, 0.9) == 84.0                 # 0.6*80 + 40*0.9
    assert machine.compute_priority(80, None) == 48.0
    assert machine.compute_priority(80, 0.9, pursued=True) == 94.0
    assert machine.compute_priority(100, 1.0, pursued=True) == 100.0  # clamped


# --------------------------------------------------------------------------------------------- discover
def test_discover_picks_strong_eligible_unskipped_matches(env):
    settings, store = env
    _, strong = seed_job(store, title="FDE", score=82)
    _, weak = seed_job(store, title="Weak", score=40)
    _, skipped = seed_job(store, title="Skipped", score=90, decided="skip")
    _, us_only = seed_job(store, title="US only", score=90, eligibility="us_only")
    _, filtered = seed_job(store, title="Filtered", score=90, status="filtered_out")
    _, pursued_low = seed_job(store, title="Pursued", score=50, decided="pursue", status="pursuing")
    seed_verification(store, strong, score=0.8)
    ids = machine.discover(store, settings, now=NOW)
    opps = {o["job_id"]: o for o in store.select("opportunities")}
    assert set(opps) == {strong["id"], pursued_low["id"]} and len(ids) == 2
    first = store.select("opportunities", {"id": ids[0]})[0]
    assert first["job_id"] == pursued_low["id"]                       # the owner's pursue goes first
    assert opps[pursued_low["id"]]["priority"] == 40.0                # 0.6*50 + 10
    assert opps[strong["id"]]["priority"] == 81.2                     # 0.6*82 + 40*0.8
    o = opps[strong["id"]]
    assert o["stage"] == "discovered" and o["company_id"] == strong["company_id"] and o["package"]["outreach_ids"] == []
    assert o["autonomy"] == "approve_package" and o["next_action"] == "verify"
    ev = [e for e in events(store, "stage_changed") if e["payload"]["opportunity_id"] == o["id"]]
    assert ev[0]["payload"]["from"] is None and ev[0]["payload"]["to"] == "discovered"
    assert "match score 82" in ev[0]["payload"]["reason"]
    assert machine.discover(store, settings, now=NOW) == []           # nothing new the second time
    for job in (weak, skipped, us_only, filtered):
        assert job["id"] not in opps


def test_discover_respects_max_active_opportunities(env, tmp_path):
    settings, store = env
    settings = settings.model_copy(update={"agent": AgentConfig(max_active_opportunities=2)})
    for i in range(4):
        seed_job(store, title=f"Role {i}", score=60 + i)
    assert len(machine.discover(store, settings, now=NOW)) == 2
    assert {o["priority"] for o in store.select("opportunities")} == {37.8, 37.2}
    assert machine.discover(store, settings, now=NOW) == []
    closed = store.select("opportunities")[0]
    machine.set_stage(store, closed["id"], "closed", reason="test", now=NOW)
    assert len(machine.discover(store, settings, now=NOW)) == 1      # a closed one frees a slot


def test_discover_uses_the_owners_min_score_from_the_settings_row(env):
    settings, store = env
    seed_job(store, score=60)
    store.upsert("settings", [{"preferences": {"min_score": 70}}])
    assert machine.discover(store, settings, now=NOW) == []


# --------------------------------------------------------------------------------------------- set_stage
def test_set_stage_validates_and_logs(env):
    settings, store = env
    _, job = seed_job(store)
    opp = seed_opportunity(store, job)
    row = machine.set_stage(store, opp["id"], "verified", reason="verdict verified", now=NOW + timedelta(hours=1))
    assert row["stage"] == "verified" and row["stage_updated_at"].startswith("2026-12-16T07:30")
    assert row["next_action"] == "qualify"
    with pytest.raises(machine.InvalidTransition, match="verified → awaiting_approval is not allowed"):
        machine.set_stage(store, opp["id"], "awaiting_approval")
    with pytest.raises(ValueError, match="unknown stage"):
        machine.set_stage(store, opp["id"], "hired")
    blocked = machine.set_stage(store, opp["id"], "blocked", reason="question: pursue?", now=NOW)
    assert blocked["blocked_reason"] == "question: pursue?" and blocked["next_action"] == "owner decides"
    again = machine.set_stage(store, opp["id"], "blocked", reason="new question", now=NOW)    # reason refresh only
    assert again["blocked_reason"] == "new question"
    qualified = machine.set_stage(store, opp["id"], "qualified", reason="owner said yes", now=NOW)   # blocked → any
    assert qualified["blocked_reason"] is None
    closed = machine.set_stage(store, opp["id"], "closed", reason="scam: fees", now=NOW)
    assert closed["closed_reason"] == "scam: fees"
    with pytest.raises(machine.InvalidTransition, match="none"):
        machine.set_stage(store, opp["id"], "verified")
    moves = [(e["payload"]["from"], e["payload"]["to"]) for e in events(store, "stage_changed")]
    assert moves == [("discovered", "verified"), ("verified", "blocked"), ("blocked", "qualified"),
                     ("qualified", "closed")]
    assert machine.set_stage(store, opp["id"], "closed")["stage"] == "closed"     # same stage: no-op, no event
    assert len(events(store, "stage_changed")) == 4


def test_outcomes_are_reachable_from_every_open_stage(env):
    for stage in machine.PIPELINE + machine.EXECUTED:
        for outcome in ("interviewing", "offer", "rejected", "closed", "blocked"):
            assert outcome in machine.TRANSITIONS[stage], (stage, outcome)
    assert machine.TRANSITIONS["closed"] == frozenset()
    assert "prepared" in machine.TRANSITIONS["awaiting_approval"]             # rebuild after edits


def test_set_stage_detects_a_concurrent_change():
    store = FakeStore(owner_id="test-owner")
    _, job = seed_job(store)
    opp = seed_opportunity(store, job, stage="discovered")

    def dashboard(table, where, values):
        if table == "opportunities" and values.get("stage") == "verified":
            store.before_update = None
            store.update("opportunities", {"id": opp["id"]}, {"stage": "closed"})

    store.before_update = dashboard
    with pytest.raises(machine.ConcurrentChange, match="moved to closed"):
        machine.set_stage(store, opp["id"], "verified", now=NOW)


# --------------------------------------------------------------------------------------------- advance
def test_advance_queues_the_next_task_per_stage(env):
    settings, store = env
    expected = {"discovered": "verify", "verified": "qualify", "qualified": "research", "researched": "find_people",
                "people_found": "prepare"}
    for i, (stage, task_type) in enumerate(expected.items()):
        _, job = seed_job(store, title=f"Role {i}")
        opp = seed_opportunity(store, job, stage=stage, priority=77.6)
        assert machine.advance(store, settings, opp["id"], now=NOW) == task_type
        assert machine.advance(store, settings, opp["id"], now=NOW) is None           # dedupe
        t = tasks(store, opportunity_id=opp["id"])[0]
        assert t["type"] == task_type and t["priority"] == 78
    for stage in ("applied", "outreach_sent", "following_up", "interviewing", "offer", "rejected", "closed",
                  "blocked"):
        _, job = seed_job(store, title=f"Done {stage}")
        opp = seed_opportunity(store, job, stage=stage)
        assert machine.advance(store, settings, opp["id"], now=NOW) is None
        assert tasks(store, opportunity_id=opp["id"]) == []


def test_advance_does_not_requeue_blocked_tasks_and_blocks_when_stuck(env):
    settings, store = env
    _, job = seed_job(store)
    opp = seed_opportunity(store, job, stage="discovered")
    t = queue.enqueue(store, "verify", opportunity_id=opp["id"], run_after=NOW)
    queue.block(store, t["id"], "module jobpilot.verify not available yet")
    assert machine.advance(store, settings, opp["id"], now=NOW) is None           # waits for the module
    store.update("tasks", {"id": t["id"]}, {"status": "done"})                    # done, but the stage did not move
    assert machine.advance(store, settings, opp["id"], now=NOW) is None
    row = machine.get(store, opp["id"])
    assert row["stage"] == "blocked"
    assert "verify finished but the opportunity stayed discovered" in row["blocked_reason"]


def test_advance_closes_when_the_posting_is_gone_or_the_owner_skipped(env):
    settings, store = env
    _, gone = seed_job(store, title="Gone")
    _, skipped = seed_job(store, title="Skipped")
    a = seed_opportunity(store, gone)
    b = seed_opportunity(store, skipped, stage="qualified")
    store.update("jobs", {"id": gone["id"]}, {"status": "closed"})
    store.update("matches", {"job_id": skipped["id"]}, {"decided": "skip"})
    machine.advance(store, settings, a["id"], now=NOW)
    machine.advance(store, settings, b["id"], now=NOW)
    assert machine.get(store, a["id"])["closed_reason"] == "posting gone"
    assert machine.get(store, b["id"])["closed_reason"] == "skipped by owner"


def test_awaiting_approval_waits_for_the_owner(env):
    settings, store = env
    w = ready_package(store)
    assert machine.advance(store, settings, w["opp"]["id"], now=NOW) is None
    assert tasks(store) == []


def test_approved_package_queues_apply_and_send_then_settles(env):
    settings, store = env
    w = ready_package(store)
    store.update("outreach", {"id": w["emails"][0]["id"]}, {"status": "approved"})
    store.update("applications", {"id": w["application"]["id"]}, {"status": "approved"})
    store.update("opportunities", {"id": w["opp"]["id"]}, {"approved_at": iso(NOW)})
    store.insert("notifications", [{"channel": "dashboard", "type": "approval_request",
                                    "opportunity_id": w["opp"]["id"], "payload": {}, "status": "sent"}])
    assert machine.advance(store, settings, w["opp"]["id"], now=NOW) == "apply,send"
    apply_t, send_t = tasks(store)
    assert apply_t["payload"] == {"application_id": w["application"]["id"]} and apply_t["priority"] == 95
    assert send_t["payload"] == {"outreach_ids": [w["emails"][0]["id"]]}
    assert store.select("notifications")[0]["status"] == "expired"
    assert machine.advance(store, settings, w["opp"]["id"], now=NOW) is None      # tasks are open: wait
    # executed: application submitted, email sent
    store.update("tasks", {}, {"status": "done"})
    store.update("applications", {"id": w["application"]["id"]}, {"status": "submitted"})
    store.update("outreach", {"id": w["emails"][0]["id"]}, {"status": "sent"})
    assert machine.advance(store, settings, w["opp"]["id"], now=NOW) is None
    assert machine.get(store, w["opp"]["id"])["stage"] == "applied"


def test_approved_package_with_only_sent_email_settles_as_outreach_sent(env):
    settings, store = env
    w = ready_package(store, application=False, linkedin=False)
    store.update("outreach", {"id": w["emails"][0]["id"]}, {"status": "sent"})
    store.update("opportunities", {"id": w["opp"]["id"]}, {"approved_at": iso(NOW)})
    machine.advance(store, settings, w["opp"]["id"], now=NOW)
    assert machine.get(store, w["opp"]["id"])["stage"] == "outreach_sent"


def test_execution_loop_guard_blocks_after_three_send_tasks(env):
    settings, store = env
    w = ready_package(store, application=False, linkedin=False)
    store.update("outreach", {"id": w["emails"][0]["id"]}, {"status": "approved"})
    store.update("opportunities", {"id": w["opp"]["id"]}, {"approved_at": iso(NOW)})
    for _ in range(3):
        assert machine.advance(store, settings, w["opp"]["id"], now=NOW) == "send"
        store.update("tasks", {"status": "queued"}, {"status": "done"})
    assert machine.advance(store, settings, w["opp"]["id"], now=NOW) is None
    assert "not executed after 3 send tasks" in machine.get(store, w["opp"]["id"])["blocked_reason"]


def test_approve_each_item_decisions_approve_or_skip_the_package(env):
    settings, store = env
    w = ready_package(store)
    store.update("outreach", {"id": w["emails"][0]["id"]}, {"status": "approved"})
    assert machine.advance(store, settings, w["opp"]["id"], now=NOW) is None      # linkedin + resume + app undecided
    store.update("outreach", {"id": w["linkedin"]["id"]}, {"status": "skipped"})
    store.update("applications", {"id": w["application"]["id"]}, {"status": "withdrawn"})
    store.update("resume_versions", {"id": w["resume"]["id"]}, {"status": "approved"})
    assert machine.advance(store, settings, w["opp"]["id"], now=NOW) == "send"
    opp = machine.get(store, w["opp"]["id"])
    assert opp["approved_at"] is not None
    ev = events(store, "package_approved")[-1]["payload"]
    assert ev["by"] == "owner:dashboard" and ev["via"] == "every item decided"
    # every item skipped -> closed
    w2 = ready_package(store, application=False, linkedin=False)
    store.update("outreach", {"id": w2["emails"][0]["id"]}, {"status": "skipped"})
    assert machine.advance(store, settings, w2["opp"]["id"], now=NOW) is None
    assert machine.get(store, w2["opp"]["id"])["closed_reason"] == "skipped by owner"
    assert events(store, "package_skipped")[-1]["payload"]["via"] == "every item skipped"


def test_auto_autonomy_approves_only_when_every_gate_passes(env):
    settings, store = env
    store.upsert("settings", [{"autonomy": "auto"}])
    good = ready_package(store, autonomy="auto")
    assert machine.advance(store, settings, good["opp"]["id"], now=NOW) == "apply,send"
    ev = events(store, "package_approved")[-1]["payload"]
    assert ev["by"] == "policy:auto" and any("verification verified" in g for g in ev["gates"])
    risky = ready_package(store, autonomy="auto", email_status="risky")
    assert machine.advance(store, settings, risky["opp"]["id"], now=NOW) is None
    assert machine.get(store, risky["opp"]["id"])["approved_at"] is None
    snapshot = ready_package(store, autonomy="approve_package")         # prepared before auto was turned on
    assert machine.advance(store, settings, snapshot["opp"]["id"], now=NOW) is None


def test_prepared_stage_requests_approval(env):
    settings, store = env
    w = ready_package(store)
    store.update("opportunities", {"id": w["opp"]["id"]}, {"stage": "prepared"})
    machine.advance(store, settings, w["opp"]["id"], now=NOW)
    assert machine.get(store, w["opp"]["id"])["stage"] == "awaiting_approval"
    assert [n["channel"] for n in store.select("notifications")] == ["dashboard"]
    _, job = seed_job(store, title="Empty")
    empty = seed_opportunity(store, job, stage="prepared")
    machine.advance(store, settings, empty["id"], now=NOW)
    assert "package is empty" in machine.get(store, empty["id"])["blocked_reason"]


def test_kill_switch_does_not_matter_for_bookkeeping(env):
    settings, store = env
    live.stop(store, settings)
    _, job = seed_job(store)
    opp = seed_opportunity(store, job)
    assert machine.advance(store, settings, opp["id"], now=NOW) == "verify"     # the runner refuses to run it


def test_failed_emails_block_instead_of_closing(env):
    settings, store = env
    w = ready_package(store, application=False, linkedin=False)
    store.update("outreach", {"id": w["emails"][0]["id"]}, {"status": "failed", "error": "to_email is empty"})
    store.update("opportunities", {"id": w["opp"]["id"]}, {"approved_at": iso(NOW)})
    machine.advance(store, settings, w["opp"]["id"], now=NOW)
    opp = machine.get(store, w["opp"]["id"])
    assert opp["stage"] == "blocked" and opp["blocked_reason"] == "1 email(s) failed: to_email is empty"
