"""Screening: score components, gates, screen.run writes, re-screens, settings overrides, the learned ranker hook."""
from __future__ import annotations

import sys
import types
from datetime import datetime, timedelta, timezone

import pytest
from core_helpers import local_store, make_settings

from jobpilot import screen
from jobpilot.collect.normalize import iso
from jobpilot.config import Preferences, Weights
from jobpilot.screen.profile import ProfileSummary, load_profile
from jobpilot.screen.scoring import (MODEL_WEIGHT, artifact_component, domain_component, evaluate, family_component,
                                     freshness_component, stage_component, warm_component, yoe_component)

NOW = datetime(2026, 12, 16, 6, 0, tzinfo=timezone.utc)
GOOD_JD = ("We build LLM agents for logistics and supply chain teams.\n"
           "• 2+ years of experience shipping software\n• Python, SQL, RAG and evals\n"
           "Our public API and SDK are on GitHub.")


def make_job(**kw):
    row = {"id": 1, "title": "Forward Deployed Engineer", "family": "fde", "location_text": "Bengaluru, India",
           "remote_flag": False, "description": GOOD_JD, "posted_at": iso(NOW - timedelta(days=2)),
           "first_seen_at": iso(NOW - timedelta(days=1)), "company_id": 1}
    row.update(kw)
    return row


COMPANY = {"id": 1, "name": "Acme", "stage": "series_a", "domain_tags": ["logistics"], "notes": None}


@pytest.fixture(scope="module")
def profile():
    from core_helpers import EXAMPLE_PROFILE
    return load_profile(EXAMPLE_PROFILE)


# --------------------------------------------------------------------------------------------- components
@pytest.mark.parametrize("yoe_min, expected", [(None, 0.7), (2.0, 1.0), (3.0, 0.7), (4.0, 0.4)])
def test_yoe_component(yoe_min, expected):
    assert yoe_component(yoe_min, 2.3)[0] == expected


@pytest.mark.parametrize("family, expected", [("fde", 1.0), ("mle", 0.5), ("ds", 0.5), ("other", 0.2), (None, 0.2)])
def test_family_component(family, expected):
    assert family_component(family, ["fde", "aie", "sol"])[0] == expected


@pytest.mark.parametrize("stage, expected", [("series_a", 1.0), (None, 0.5), ("unknown", 0.5), ("pre_seed", 0.7),
                                             ("series_c", 0.7), ("growth", 0.4), ("public", 0.2)])
def test_stage_component(stage, expected):
    assert stage_component(stage, ["seed", "series_a", "series_b"])[0] == expected


def test_freshness_component():
    assert freshness_component(make_job(posted_at=iso(NOW - timedelta(days=3))), NOW, 14)[0] == 1.0
    assert freshness_component(make_job(posted_at=iso(NOW - timedelta(days=28))), NOW, 14)[0] == pytest.approx(0.5)
    assert freshness_component(make_job(posted_at=iso(NOW - timedelta(days=90))), NOW, 14)[0] == 0.0
    assert freshness_component(make_job(posted_at=None, first_seen_at=None), NOW, 14)[0] == 0.5
    assert "posted 3 days ago" in freshness_component(make_job(posted_at=iso(NOW - timedelta(days=3))), NOW, 14)[1]


def test_domain_warm_and_artifact_components():
    edge = ["logistics", "fintech", "operations"]
    assert domain_component("", {"domain_tags": ["Logistics"]}, edge) == (1.0, "Domain: logistics (company focus)")
    assert domain_component("We automate payments and freight.", {"domain_tags": []}, edge)[0] == 0.75
    assert domain_component("We sell shoes.", None, edge)[0] == 0.0
    assert warm_component(0)[0] == 0.0 and warm_component(2) == (1.0, "Warm path: 2 contacts with a warm path at "
                                                                         "this company")
    assert artifact_component("Nothing public.", None)[0] == 0.2
    assert artifact_component("We have an SDK.", None)[0] == 0.6
    assert artifact_component("Public API docs and an SDK on GitHub.", None)[0] == 1.0


# --------------------------------------------------------------------------------------------- evaluate
def test_evaluate_scores_with_the_configured_weights(profile):
    v = evaluate(make_job(), company=COMPANY, profile=profile, prefs=Preferences(), weights=Weights(),
                 warm_contacts=1, now=NOW)
    assert v.passed and v.eligibility.code == "india_ok" and v.yoe_min == 2.0
    w = Weights().model_dump()
    expected = 100 * sum(w[k] * v.components[k] for k in w)
    assert v.score == pytest.approx(round(expected, 1))
    assert v.components["eligibility"] == 1.0 and set(w) < set(v.components)
    assert v.reasons[0].startswith("Eligible: Location includes India")
    assert any(r.startswith("Skills: ") and "Python" in r for r in v.reasons)
    only_skills = Weights(**{k: 0.0 for k in w} | {"skills": 2.0})       # sums to 2: still a 0-100 score
    v2 = evaluate(make_job(), company=COMPANY, profile=profile, prefs=Preferences(), weights=only_skills,
                  warm_contacts=0, now=NOW)
    assert v2.score == pytest.approx(round(100 * v2.components["skills"], 1))


def test_gates_filter_before_scoring(profile):
    us = evaluate(make_job(location_text="Remote (US only)"), company=COMPANY, profile=profile, prefs=Preferences(),
                  weights=Weights(), warm_contacts=0, now=NOW)
    assert not us.passed and us.score is None and us.gate_reason.startswith("Not eligible (us_only)")
    senior = evaluate(make_job(description="• 7+ years of experience with Python"), company=COMPANY,
                      profile=profile, prefs=Preferences(), weights=Weights(), warm_contacts=0, now=NOW)
    assert not senior.passed and senior.gate_reason == "Asks for 7+ years; your limit is 4"
    assert senior.eligibility.code == "india_ok" and senior.yoe_min == 7.0


def test_missing_profile_scores_skills_neutral():
    v = evaluate(make_job(), company=COMPANY, profile=ProfileSummary(found=False), prefs=Preferences(),
                 weights=Weights(), warm_contacts=0, now=NOW)
    assert v.components["skills"] == 0.5 and any("facts.yaml not found" in r for r in v.reasons)


# --------------------------------------------------------------------------------------------- screen.run
@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "jobpilot.learn", None)     # "not installed" unless a test installs a stub
    settings = make_settings(tmp_path)
    store = local_store(tmp_path, settings)
    co = store.insert("companies", [{"name": "Acme", "stage": "series_a", "domain_tags": ["logistics"]}])[0]
    base = {"source_kind": "greenhouse", "company_id": co["id"], "company_name": "Acme", "description": GOOD_JD,
            "family": "fde", "posted_at": iso(datetime.now(timezone.utc) - timedelta(days=2))}
    store.insert("jobs", [
        {**base, "external_id": "1", "title": "Forward Deployed Engineer", "url": "https://e.example/1",
         "location_text": "Bengaluru, India"},
        {**base, "external_id": "2", "title": "Applied AI Engineer", "url": "https://e.example/2",
         "location_text": "Remote (US only)", "family": "aie"},
        {**base, "external_id": "3", "title": "ML Engineer", "url": "https://e.example/3", "location_text": "Remote",
         "family": "mle"},
        {**base, "external_id": "4", "title": "Senior FDE", "url": "https://e.example/4",
         "location_text": "Remote (Worldwide)", "description": "• 8+ years of experience"},
    ])
    yield settings, store, co
    store.close()


def statuses(store):
    return {j["external_id"]: (j["status"], j["eligibility"]) for j in store.select("jobs")}


def test_run_sets_status_eligibility_and_matches(env):
    settings, store, co = env
    r = screen.run(store, settings)
    assert r["screened"] == 4 and r["shortlisted"] == 1 and r["filtered_out"] == 3
    assert statuses(store) == {"1": ("shortlisted", "india_ok"), "2": ("filtered_out", "us_only"),
                               "3": ("filtered_out", "unclear"), "4": ("filtered_out", "global")}
    jobs = {j["external_id"]: j for j in store.select("jobs")}
    assert jobs["4"]["eligibility_reason"] == "Asks for 8+ years; your limit is 4" and jobs["4"]["yoe_min"] == 8.0
    assert jobs["2"]["eligibility_reason"].startswith("Not eligible (us_only)")
    matches = store.select("matches")
    assert [m["job_id"] for m in matches] == [jobs["1"]["id"]]
    m = matches[0]
    assert 0 < m["score"] <= 100 and m["model_score"] is None and m["decided"] is None
    assert m["components"]["eligibility"] == 1.0 and len(m["reasons"]) == 9
    assert r["top"][0]["title"] == "Forward Deployed Engineer" and r["by_eligibility"]["us_only"] == 1
    scored = store.select("events", {"type": "scored"})
    assert len(scored) == 1 and scored[0]["job_id"] == jobs["1"]["id"]
    dropped = store.select("events", {"type": "filtered_out"})[0]["payload"]
    assert dropped["count"] == 3 and dropped["by_reason"] == {"us_only": 1, "unclear": 1, "experience": 1}
    assert screen.run(store, settings)["screened"] == 0                 # nothing new left


def test_rescreen_keeps_owner_decisions_and_skips_acted_jobs(env):
    settings, store, co = env
    screen.run(store, settings)
    jobs = {j["external_id"]: j for j in store.select("jobs")}
    store.update("matches", {"job_id": jobs["1"]["id"]}, {"decided": "pursue"})
    store.update("jobs", {"id": jobs["1"]["id"]}, {"status": "pursuing"})
    r = screen.run(store, settings, job_ids=[j["id"] for j in jobs.values()])
    assert r["screened"] == 3                                           # the pursued job is the owner's now
    assert store.select("matches")[0]["decided"] == "pursue"
    store.insert("contacts", [{"company_id": co["id"], "name": "Ana", "warm_path": "direct connection"}])
    store.update("jobs", {"id": jobs["1"]["id"]}, {"status": "shortlisted"})
    before = store.select("matches")[0]["components"]["warm_path"]
    screen.run(store, settings, job_ids=[jobs["1"]["id"]])
    after = store.select("matches")[0]
    assert before == 0.0 and after["components"]["warm_path"] == 1.0 and after["decided"] == "pursue"


def test_rescreen_that_filters_drops_undecided_match(env):
    settings, store, co = env
    screen.run(store, settings)
    job = store.select("jobs", {"external_id": "1"})[0]
    store.update("jobs", {"id": job["id"]}, {"location_text": "London, United Kingdom"})
    screen.run(store, settings, job_ids=[job["id"]])
    assert store.count("matches") == 0
    assert store.select("jobs", {"id": job["id"]})[0]["status"] == "filtered_out"


def test_dashboard_settings_override_config(env):
    settings, store, co = env
    store.upsert("settings", [{"preferences": {"eligible": ["india_ok", "global", "apac", "unclear"],
                                               "roles": ["ignored: not a Preferences field"]},
                               "scoring_weights": {"warm_path": 0.5}}])
    screen.run(store, settings)
    assert statuses(store)["3"] == ("shortlisted", "unclear")
    prefs, weights = screen.effective_config(store, settings)
    assert weights.warm_path == 0.5 and weights.skills == Weights().skills and "unclear" in prefs.eligible
    store.upsert("settings", [{"preferences": {"max_yoe_required": "lots"}}])
    with pytest.raises(ValueError, match="settings.preferences"):
        screen.effective_config(store, settings)


def install_learn(monkeypatch, fn):
    module = types.ModuleType("jobpilot.learn")
    module.model_scores = fn
    monkeypatch.setitem(sys.modules, "jobpilot.learn", module)


def test_learned_ranker_is_blended_when_available(env, monkeypatch):
    settings, store, co = env
    seen = {}

    def model_scores(store_, settings_, jobs):
        seen["titles"] = [j["title"] for j in jobs]
        return [0.9 for _ in jobs]

    install_learn(monkeypatch, model_scores)
    r = screen.run(store, settings)
    assert r["model_scored"] == 1 and seen["titles"] == ["Forward Deployed Engineer"]   # only jobs past the gates
    m = store.select("matches")[0]
    assert m["model_score"] == 0.9
    assert m["score"] == pytest.approx(round((1 - MODEL_WEIGHT) * m["components"]["rules"] + MODEL_WEIGHT * 90, 1),
                                       abs=0.11)
    assert any(x.startswith("Learned ranker: 90%") for x in m["reasons"])


@pytest.mark.parametrize("behaviour", ["raises", "wrong_length", "garbage"])
def test_learned_ranker_failures_fall_back_to_rules(env, monkeypatch, behaviour):
    settings, store, co = env

    def model_scores(store_, settings_, jobs):
        if behaviour == "raises":
            raise RuntimeError("model file is corrupt")
        if behaviour == "wrong_length":
            return [0.5, 0.5, 0.5]
        return ["high" for _ in jobs]

    install_learn(monkeypatch, model_scores)
    r = screen.run(store, settings)
    assert r["shortlisted"] == 1 and r["model_scored"] == 0
    assert store.select("matches")[0]["model_score"] is None
    errors = store.select("events", {"type": "error"})
    assert bool(errors) is (behaviour != "garbage")


def test_untrained_ranker_returns_none(env, monkeypatch):
    settings, store, co = env
    install_learn(monkeypatch, lambda s, st, jobs: [None for _ in jobs])
    screen.run(store, settings)
    assert store.select("matches")[0]["model_score"] is None
