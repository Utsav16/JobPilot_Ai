"""The owner says "I applied myself" (e.g. after a CAPTCHA): an owner `apply` task with manual=True is recorded."""
from __future__ import annotations

import pytest
from test_runtime_handlers import _approved, ctx_for, task_for
from test_runtime_helpers import FakeTeams, events, local_store, make_settings

from jobpilot.agent import handlers as h
from jobpilot.agent import machine


@pytest.fixture()
def env(tmp_path):
    settings = make_settings(tmp_path)
    store = local_store(tmp_path, settings)
    yield settings, store
    store.close()


def test_owner_manual_apply_after_captcha_is_recorded_without_a_browser(env):
    settings, store = env
    teams = FakeTeams(submit_status="needs_human")
    w = _approved(store)
    h.handle_apply(ctx_for(store, settings, teams), task_for(w["opp"], "apply"))
    assert machine.get(store, w["opp"]["id"])["stage"] == "blocked"
    calls_before = len(teams.calls)
    out = h.handle_apply(ctx_for(store, settings, teams), task_for(w["opp"], "apply", manual=True, by="owner"))
    app = store.select("applications", {"id": w["application"]["id"]})[0]
    assert out["status"] == "submitted" and app["status"] == "submitted"
    assert app["confirmation"] == "submitted by the owner" and app["error"] is None
    assert machine.get(store, w["opp"]["id"])["stage"] == "applied"
    assert len(teams.calls) == calls_before          # no browser, no apply.submit
    assert events(store, "applied")[-1]["payload"]["by"] == "owner"


def test_manual_flag_without_owner_is_ignored(env):
    settings, store = env
    teams = FakeTeams()
    w = _approved(store)
    out = h.handle_apply(ctx_for(store, settings, teams), task_for(w["opp"], "apply", manual=True, by="claude-code"))
    assert out["status"] == "submitted"               # went through the normal, approved-only submit path
    assert "apply.submit" in dict(teams.calls)
