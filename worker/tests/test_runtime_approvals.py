"""approve_package / skip_package (CONTRACTS §11): the owner's act, all writes together, strict `by`."""
from __future__ import annotations

import pytest
from ops_fakes import FakeStore
from test_runtime_helpers import NOW, events, iso, local_store, make_settings, ready_package

from jobpilot.agent import approvals, machine


@pytest.fixture(params=["local", "fake"])
def env(request, tmp_path):
    settings = make_settings(tmp_path)
    if request.param == "fake":
        yield settings, FakeStore(owner_id="test-owner")
        return
    store = local_store(tmp_path, settings)
    yield settings, store
    store.close()


def _note(store, opp_id, channel="dashboard", status="sent"):
    return store.insert("notifications", [{"channel": channel, "type": "approval_request", "opportunity_id": opp_id,
                                           "payload": {}, "status": status}])[0]


def test_approve_sets_every_item_and_approved_at(env):
    settings, store = env
    w = ready_package(store)
    dash, tg = _note(store, w["opp"]["id"]), _note(store, w["opp"]["id"], "telegram")
    result = approvals.approve_package(store, settings, w["opp"]["id"], by="owner:cli", now=NOW)
    assert result["already"] is False and result["approved_at"] == iso(NOW)
    assert result["resume_version_id"] == w["resume"]["id"] and result["application_id"] == w["application"]["id"]
    assert result["outreach_ids"] == [w["emails"][0]["id"]] and result["linkedin_ids"] == [w["linkedin"]["id"]]
    assert store.select("resume_versions", {"id": w["resume"]["id"]})[0]["status"] == "approved"
    assert store.select("applications", {"id": w["application"]["id"]})[0]["status"] == "approved"
    assert {o["status"] for o in store.select("outreach")} == {"approved"}
    opp = machine.get(store, w["opp"]["id"])
    assert opp["approved_at"] is not None and opp["stage"] == "awaiting_approval"
    ev = events(store, "package_approved")[-1]
    assert ev["payload"]["by"] == "owner:cli" and ev["job_id"] == w["job"]["id"] and "gates" not in ev["payload"]
    assert {n["status"] for n in store.select("notifications", {"id": ("in", [dash["id"], tg["id"]])})} == {"expired"}
    again = approvals.approve_package(store, settings, w["opp"]["id"], by="owner:telegram", now=NOW)
    assert again["already"] is True and len(events(store, "package_approved")) == 1


def test_approve_keeps_items_the_owner_skipped(env):
    settings, store = env
    w = ready_package(store)
    store.update("outreach", {"id": w["linkedin"]["id"]}, {"status": "skipped"})
    result = approvals.approve_package(store, settings, w["opp"]["id"], by="owner:dashboard", now=NOW)
    assert result["linkedin_ids"] == []
    assert store.select("outreach", {"id": w["linkedin"]["id"]})[0]["status"] == "skipped"


@pytest.mark.parametrize("by", ["owner", "agent", "policy:manual", "", "Owner:CLI"])
def test_by_must_be_one_of_the_allowed_strings(env, by):
    settings, store = env
    w = ready_package(store)
    with pytest.raises(ValueError, match="by must be one of"):
        approvals.approve_package(store, settings, w["opp"]["id"], by=by)
    with pytest.raises(ValueError, match="by must be one of"):
        approvals.skip_package(store, settings, w["opp"]["id"], by=by)
    assert store.select("outreach", {"status": "approved"}) == []


def test_only_packages_awaiting_approval(env):
    settings, store = env
    w = ready_package(store)
    store.update("opportunities", {"id": w["opp"]["id"]}, {"stage": "prepared"})
    with pytest.raises(approvals.ApprovalError, match="stage prepared"):
        approvals.approve_package(store, settings, w["opp"]["id"], by="owner:cli")
    with pytest.raises(LookupError):
        approvals.approve_package(store, settings, 999, by="owner:cli")
    assert store.select("outreach", {"status": "approved"}) == []


def test_nothing_left_to_approve(env):
    settings, store = env
    w = ready_package(store, application=False, linkedin=False)
    store.update("outreach", {"id": w["emails"][0]["id"]}, {"status": "skipped"})
    with pytest.raises(approvals.ApprovalError, match="nothing left to approve"):
        approvals.approve_package(store, settings, w["opp"]["id"], by="owner:cli")
    assert machine.get(store, w["opp"]["id"])["approved_at"] is None


def test_policy_auto_rechecks_every_gate(env):
    settings, store = env
    w = ready_package(store)                                    # autonomy approve_package: auto is not allowed
    with pytest.raises(approvals.ApprovalError, match="auto-approval refused: autonomy is approve_package"):
        approvals.approve_package(store, settings, w["opp"]["id"], by="policy:auto", now=NOW)
    assert store.select("outreach", {"status": "approved"}) == []
    store.upsert("settings", [{"autonomy": "auto", "agent_enabled": True}])   # FakeStore has no v2 column defaults
    store.update("opportunities", {"id": w["opp"]["id"]}, {"autonomy": "auto"})
    result = approvals.approve_package(store, settings, w["opp"]["id"], by="policy:auto", now=NOW)
    assert result["by"] == "policy:auto"
    assert events(store, "package_approved")[-1]["payload"]["gates"]


def test_skip_closes_and_withdraws(env):
    settings, store = env
    w = ready_package(store)
    note = _note(store, w["opp"]["id"])
    result = approvals.skip_package(store, settings, w["opp"]["id"], by="owner:dashboard", reason="not my domain",
                                    now=NOW)
    assert set(result["skipped_outreach_ids"]) == {w["emails"][0]["id"], w["linkedin"]["id"]}
    assert result["withdrawn_application_id"] == w["application"]["id"]
    assert {o["status"] for o in store.select("outreach")} == {"skipped"}
    assert store.select("applications")[0]["status"] == "withdrawn"
    opp = machine.get(store, w["opp"]["id"])
    assert opp["stage"] == "closed" and opp["closed_reason"] == "skipped by owner: not my domain"
    assert events(store, "package_skipped")[-1]["payload"]["by"] == "owner:dashboard"
    assert store.select("notifications", {"id": note["id"]})[0]["status"] == "expired"
    with pytest.raises(approvals.ApprovalError):
        approvals.skip_package(store, settings, w["opp"]["id"], by="owner:dashboard")


def test_close_requests_marks_the_answered_one(env):
    settings, store = env
    w = ready_package(store)
    a, b = _note(store, w["opp"]["id"], "telegram"), _note(store, w["opp"]["id"])
    approvals.close_requests(store, w["opp"]["id"], response="approve", now=NOW, answered_id=a["id"])
    rows = {n["id"]: n for n in store.select("notifications")}
    assert rows[a["id"]]["status"] == "answered" and rows[a["id"]]["response"] == "approve"
    assert rows[b["id"]]["status"] == "expired"
