"""Learning: bandit arithmetic (14-day rule, idempotent), seeded Thompson sampling, logistic-regression ranker."""
from __future__ import annotations

import json
from datetime import timedelta

import numpy as np
import pytest

from ai_fakes import NOW, MemoryStore, iso, make_settings, seed_company, seed_job
from jobpilot import learn
from jobpilot.learn import bandit, ranker


def _sent(store, template, hook, *, days_ago, thread):
    return store.insert("outreach", [{"channel": "email", "kind": "initial", "body": "b", "status": "sent",
                                      "template_id": template, "hook": hook, "gmail_thread_id": thread,
                                      "sent_at": iso(NOW - timedelta(days=days_ago))}])[0]


def _reply(store, outreach, *, after_days, label="interested"):
    sent = bandit.parse_ts(outreach["sent_at"])
    store.insert("messages", [{"outreach_id": outreach["id"], "direction": "in", "classification": label,
                               "gmail_message_id": f"m{outreach['id']}-{after_days}-{label}",
                               "gmail_thread_id": outreach["gmail_thread_id"],
                               "received_at": iso(sent + timedelta(days=after_days))}])


@pytest.fixture
def history():
    store = MemoryStore()
    a = _sent(store, "t1", "h1", days_ago=20, thread="a")
    _reply(store, a, after_days=3)                                    # success
    _sent(store, "t1", "h2", days_ago=20, thread="b")                 # 14 days passed, no reply: failure
    _sent(store, "t2", "h1", days_ago=5, thread="c")                  # pending: not counted
    d = _sent(store, "t2", "h2", days_ago=20, thread="d")
    _reply(store, d, after_days=16)                                   # reply after 14 days: failure
    e = _sent(store, "t1", "h1", days_ago=20, thread="e")
    _reply(store, e, after_days=1, label="auto_reply")                # auto-reply only: failure
    store.insert("outreach", [{"channel": "email", "kind": "followup1", "body": "f", "status": "sent",
                               "template_id": "followup1", "sent_at": iso(NOW - timedelta(days=30))}])   # ignored
    return store


def test_bandit_arithmetic(history):
    arms = bandit.recompute(history, None, NOW)
    assert arms == {"template:t1": (2.0, 3.0), "template:t2": (1.0, 2.0), "hook:h1": (2.0, 2.0),
                    "hook:h2": (1.0, 3.0)}
    stored = {r["arm"]: (r["alpha"], r["beta"]) for r in history.tables["bandit_arms"]}
    assert stored == arms
    assert bandit.recompute(history, None, NOW) == arms                    # rebuilding never double counts
    assert bandit.posterior_mean(*arms["template:t1"]) == pytest.approx(0.4)


def test_pending_trial_resolves_after_14_days(history):
    later = NOW + timedelta(days=10)                                          # trial "c" is now 15 days old
    assert bandit.recompute(history, None, later)["template:t2"] == (1.0, 3.0)


def test_thompson_sampling_is_seeded_and_prefers_the_better_arm():
    arms = {"template:good": (30.0, 2.0), "template:bad": (2.0, 30.0)}
    first = [bandit.thompson(list(arms), arms, np.random.default_rng(7)) for _ in range(3)]
    assert len(set(first)) == 1                                                # same seed, same choice
    rng = np.random.default_rng(1)
    picks = [bandit.thompson(["template:bad", "template:good"], arms, rng) for _ in range(500)]
    assert picks.count("template:good") > 480
    assert bandit.thompson(["template:new"], {}, rng) == "template:new"        # unknown arms use the prior
    with pytest.raises(ValueError):
        bandit.thompson([], arms, rng)


def test_rng_for_is_deterministic_per_owner_and_context(tmp_path):
    s = make_settings(tmp_path)
    a = bandit.rng_for(s, "draft", 1, "2026-12-16").random()
    assert a == bandit.rng_for(s, "draft", 1, "2026-12-16").random()
    assert a != bandit.rng_for(s, "draft", 2, "2026-12-16").random()


# ------------------------------------------------------------------------------------------------- ranker
def _labelled(store, n, *, seed=0, threshold=0.6):
    rng = np.random.default_rng(seed)
    company = seed_company(store)
    jobs = []
    for i in range(n):
        skills = float(rng.uniform(0, 1))
        comps = {f: float(rng.uniform(0, 1)) for f in ranker.FEATURES}
        comps["skills"] = skills
        decided = "pursue" if skills > threshold else "skip"
        jobs.append(seed_job(store, company, title=f"Job {i}", external_id=f"x{i}", components=comps, decided=decided,
                             status="shortlisted"))
    return jobs


def test_ranker_needs_15_labels(tmp_path):
    s, store = make_settings(tmp_path), MemoryStore()
    jobs = _labelled(store, 10)
    assert learn.model_scores(store, s, jobs) == [None] * 10
    summary = learn.update(store, s)
    assert summary["ranker"] == "not trained" and summary["labels_needed"] == 15
    assert not (s.data_dir / "ranker.json").exists()


def test_ranker_trains_saves_and_scores(tmp_path):
    s, store = make_settings(tmp_path), MemoryStore()
    jobs = _labelled(store, 40)
    summary = learn.update(store, s)
    assert summary["ranker"] == "trained" and summary["labels"] == 40 and summary["train_accuracy"] >= 0.9
    model = json.loads((s.data_dir / "ranker.json").read_text(encoding="utf-8"))
    weights = dict(zip(model["features"], model["weights"]))
    assert model["features"] == ranker.FEATURES and max(weights, key=weights.get) == "skills" and weights["skills"] > 0
    high = {f: 0.5 for f in ranker.FEATURES} | {"skills": 0.95}
    low = {f: 0.5 for f in ranker.FEATURES} | {"skills": 0.05}
    p_high, p_low = learn.model_scores(store, s, [{"id": -1, "components": high}, {"id": -2, "components": low}])
    assert p_high > 0.5 > p_low and p_high - p_low > 0.5
    scores = learn.model_scores(store, s, jobs[:3] + [{"id": 10_000}])
    assert all(isinstance(x, float) for x in scores[:3]) and scores[3] is None
    assert all(m["model_score"] is not None for m in store.tables["matches"]) and summary["model_scores_updated"] == 40


def test_ranker_refuses_single_class_labels(tmp_path):
    s, store = make_settings(tmp_path), MemoryStore()
    _labelled(store, 20, threshold=-1.0)                                       # everything pursued
    assert ranker.train(store, s)["trained"] is False


def test_logistic_regression_fit_is_finite_on_separable_data():
    X = np.array([[0.0], [0.1], [0.9], [1.0]])
    y = np.array([0.0, 0.0, 1.0, 1.0])
    w, b = ranker.fit(X, y)
    assert np.all(np.isfinite(w)) and np.isfinite(b) and w[0] > 0
