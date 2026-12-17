"""Tuning metrics, folds and the simplex search (offline, synthetic numbers only)."""
from __future__ import annotations

import numpy as np
import pytest

from jobpilot.tuning import cv, metrics, search


def test_confusion_accuracy_and_prf():
    conf = metrics.confusion(["a", "a", "b", "b"], ["a", "b", "b", "b"], ["a", "b"])
    assert conf == {"labels": ["a", "b"], "matrix": [[1, 1], [0, 2]]}
    assert metrics.accuracy(["a", "b"], ["a", "a"]) == 0.5
    r = metrics.prf([True, True, False, False], [True, False, True, False])
    assert (r["precision"], r["recall"], r["f1"], r["tp"], r["fp"], r["fn"], r["tn"]) == (0.5, 0.5, 0.5, 1, 1, 1, 1)
    with pytest.raises(ValueError, match="not in"):
        metrics.confusion(["a"], ["z"], ["a"])


def test_ndcg_at_k():
    rel = [3, 2, 0, 1]
    assert metrics.ndcg_at_k([4, 3, 1, 2], rel, k=4) == pytest.approx(1.0)
    assert metrics.ndcg_at_k([1, 2, 4, 3], rel, k=4) < 0.7
    assert metrics.ndcg_at_k([1, 2, 3], [0, 0, 0]) == 1.0                   # nothing to rank


def test_auc_counts_ties_as_half_and_needs_both_classes():
    assert metrics.auc([0.9, 0.8, 0.2, 0.1], [True, True, False, False]) == 1.0
    assert metrics.auc([0.1, 0.2, 0.8, 0.9], [True, True, False, False]) == 0.0
    assert metrics.auc([0.5, 0.5], [True, False]) == 0.5
    assert np.isnan(metrics.auc([0.5, 0.6], [True, True]))


def test_best_threshold_prefers_the_current_value_on_ties():
    scores, pos = [80, 70, 60, 40, 30], [True, True, True, False, False]
    t, f1 = metrics.best_threshold(scores, pos, grid=[30, 40, 50, 60, 70])
    assert f1 == 1.0 and t in (50, 60)
    assert metrics.best_threshold(scores, pos, grid=[30, 40, 50, 60, 70], prefer=55)[0] in (50, 60)
    assert metrics.best_threshold(scores, pos, grid=[50, 60], prefer=58)[0] == 60


def test_bootstrap_and_wilson_intervals():
    x = np.arange(100, dtype=float)
    lo, hi = metrics.bootstrap_ci(lambda idx: float(x[idx].mean()), 100, reps=500, seed=1)
    assert lo < 49.5 < hi and (lo, hi) == metrics.bootstrap_ci(lambda idx: float(x[idx].mean()), 100, reps=500,
                                                              seed=1)
    lo, hi = metrics.wilson(160, 165)
    assert 0.92 < lo < 0.97 < hi <= 1.0


def test_stratified_folds_cover_everything_once_and_balance_labels():
    labels = ["a"] * 10 + ["b"] * 5
    folds = cv.stratified_folds(labels, 5, seed=3)
    assert sorted(np.concatenate(folds).tolist()) == list(range(15))
    assert all(sum(labels[i] == "b" for i in f) == 1 for f in folds)
    assert [f.tolist() for f in folds] == [f.tolist() for f in cv.stratified_folds(labels, 5, seed=3)]
    with pytest.raises(ValueError):
        cv.stratified_folds(["a", "b"], 3, seed=0)


def test_simplex_search_keeps_weights_valid_and_fixed_ones_fixed():
    defaults = np.array([0.2, 0.25, 0.1, 0.15, 0.1, 0.1, 0.05, 0.05])
    free = np.array([True, True, True, True, False, True, False, True])
    target = np.array([0.4, 0.05, 0.2, 0.1, 0.1, 0.05, 0.05, 0.05])

    def objective(W: np.ndarray) -> np.ndarray:
        return -np.abs(np.atleast_2d(W) - target).sum(axis=1)

    w, _ = search.search(objective, defaults, free, n_random=300, seed=0)
    assert (w >= 0).all() and w.sum() == pytest.approx(1.0)
    assert w[4] == 0.1 and w[6] == 0.05                                    # constant components keep defaults
    assert np.abs(w - target).sum() < np.abs(defaults - target).sum()
    stay, _ = search.search(search.l1_penalised(objective, defaults, 100.0), defaults, free, n_random=100, seed=0)
    assert stay == pytest.approx(defaults)                                 # a huge penalty keeps the defaults
