"""Screen tuning on synthetic fixtures: audits, component parity with the scorer, the ranking objective, nested CV."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np
import pytest
from core_helpers import EXAMPLE_PROFILE

from jobpilot.collect.normalize import iso
from jobpilot.config import Preferences, Weights
from jobpilot.screen.profile import load_profile
from jobpilot.screen.scoring import evaluate
from jobpilot.tuning import datasets, metrics
from jobpilot.tuning import screen as ts

NOW = datetime(2026, 12, 17, 6, 0, tzinfo=timezone.utc)
ROWS = datasets.load_jsonl(datasets.FIXTURES_DIR / "screen_cases.jsonl")
JOBS = {int(r["job"]["id"]): r["job"] for r in ROWS if r.get("job")}


def labelled(kind: str) -> list[dict]:
    return [{"job_id": r["job"]["id"], "label": r["label"], "split": r["split"]} for r in ROWS if r["kind"] == kind]


def fit_xy() -> tuple[np.ndarray, np.ndarray]:
    fit = [r for r in ROWS if r["kind"] == "fit"]
    return (np.array([[r["components"][k] for k in ts.COMPONENTS] for r in fit]),
            np.array([float(r["fit"]) for r in fit]))


def test_fixture_is_synthetic_and_covers_every_stage():
    kinds = {r["kind"] for r in ROWS}
    assert kinds == {"eligibility", "yoe", "family", "fit"}
    assert sum(r["kind"] == "fit" for r in ROWS) >= 30
    assert all(r.get("job", {}).get("company_name", "Acme Freight") in ("Acme Freight", "Anthropic") for r in ROWS)


def test_eligibility_audit_counts_false_rejects_and_accepts():
    audit = ts.eligibility_audit(labelled("eligibility"), JOBS, splits=["dev", "test"])
    dev, test = audit["dev"], audit["test"]
    assert dev["n"] == 8 and test["n"] == 8
    # dev: a US-only location with an India line in the description passes (the description rule wins)
    assert [(t, p) for _, t, p in dev["false_accepts"]] == [("us_only", "india_ok")]
    # test: "can be done from anywhere" under a Europe location is the known residual false reject
    assert [(t, p) for _, t, p in test["false_rejects"]] == [("global", "eu_only")]
    assert test["gate_accuracy"] == pytest.approx(7 / 8) and sum(map(sum, test["confusion"]["matrix"])) == 8
    assert ts.group("apac") == "pass" and ts.group("eu_only") == "fail" and ts.group("unclear") == "unclear"


def test_yoe_and_family_audits():
    yoe = ts.yoe_audit(labelled("yoe"), JOBS, splits=["dev", "test"])
    assert yoe["dev"]["exact"] == 1.0 and yoe["test"]["exact"] == 1.0 and not yoe["test"]["gate_false_rejects"]
    fam = ts.family_audit(labelled("family"), JOBS, splits=["dev", "test"])
    assert fam["dev"]["accuracy"] == 1.0 and fam["test"]["accuracy"] == 1.0


def test_components_match_the_scorer_for_a_passing_job():
    profile = load_profile(EXAMPLE_PROFILE)
    job = {"id": 1, "title": "Forward Deployed Engineer", "family": "fde", "location_text": "Bengaluru, India",
           "description": "We build LLM agents for logistics teams.\n• 2+ years of experience\n• Python, SQL, RAG",
           "posted_at": iso(NOW - timedelta(days=3)), "first_seen_at": iso(NOW - timedelta(days=1))}
    company = {"stage": "seed", "domain_tags": ["logistics"]}
    verdict = evaluate(job, company=company, profile=profile, prefs=Preferences(), weights=Weights(),
                       warm_contacts=1, now=NOW)
    comp = ts.components(job, company=company, profile=profile, prefs=Preferences(), warm_contacts=1, now=NOW)
    assert verdict.passed and {k: round(v, 3) for k, v in comp.items()} == {k: verdict.components[k] for k in comp}
    assert ts.score(comp, ts.weight_vector(Weights())) == pytest.approx(verdict.rule_score)


def test_rank_objective_matches_the_scalar_metrics():
    rng = np.random.default_rng(0)
    X, y = rng.uniform(size=(30, 8)), rng.integers(0, 4, size=30).astype(float)
    W = rng.dirichlet(np.ones(8), size=4)
    obj = ts.RankObjective(X, y)
    for i, w in enumerate(W):
        s = 100 * X @ w
        assert obj.auc(W)[i] == pytest.approx(metrics.auc(list(s), list(y >= 2)))
        assert obj.ndcg(W)[i] == pytest.approx(metrics.ndcg_at_k(list(s + obj.jitter), list(y), 10))


def test_tuning_learns_the_direction_hidden_in_the_synthetic_labels():
    X, y = fit_xy()
    free = ts.varying(X)
    assert not free[ts.COMPONENTS.index("stage")] and not free[ts.COMPONENTS.index("warm_path")]
    w = ts.tune_weights(X, y, lam=0.0, seed=0, n_random=400)
    d = ts.DEFAULT_WEIGHTS
    yoe, fam, skills = (ts.COMPONENTS.index(k) for k in ("yoe", "family", "skills"))
    assert (w >= 0).all() and w.sum() == pytest.approx(1.0)
    assert w[yoe] + w[fam] > d[yoe] + d[fam] and w[skills] < d[skills]     # labels were made from yoe + family
    assert ts.tune_threshold(100 * X @ d, y) in ts.THRESHOLD_GRID


def test_nested_cv_is_deterministic_and_reports_cis():
    X, y = fit_xy()
    a = ts.fit_cross_validation(X, y, repeats=1, seed=1, n_random=200, lambdas=(0.0, 0.2))
    b = ts.fit_cross_validation(X, y, repeats=1, seed=1, n_random=200, lambdas=(0.0, 0.2))
    assert np.allclose(a["tuned_scores"], b["tuned_scores"]) and len(a["chosen"]) == 5
    summary = ts.summarize_fit_cv(a, reps=100)
    for key in ("ndcg_default", "auc_tuned", "f1_default", "f1_threshold_only_diff"):
        lo, hi = summary["ci95"][key]
        assert lo <= summary["point"][key] + 1e-9 and summary["point"][key] <= hi + 1e-9


def test_the_proposal_leaves_weights_alone_and_lowers_min_score():
    assert ts.PROPOSED_WEIGHTS is None and ts.PROPOSED_MIN_SCORE == ts.DEFAULT_MIN_SCORE == 50.0   # applied
    assert Preferences().min_score == ts.DEFAULT_MIN_SCORE                 # config.py is not edited here
