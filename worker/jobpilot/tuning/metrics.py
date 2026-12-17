"""Metrics for the tuners: confusion matrices, accuracy, precision/recall/F1, NDCG@k, ROC AUC, bootstrap CIs.

Pure Python + numpy, no scikit-learn (CONTRACTS §1: keep dependencies small). Every function is deterministic for a
given seed so reports are reproducible.
"""
from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Sequence
from typing import Any

import numpy as np


# ------------------------------------------------------------------------------------------------ classification
def confusion(truth: Sequence[Any], pred: Sequence[Any], labels: Sequence[Any] | None = None
              ) -> dict[str, Any]:
    """{"labels": [...], "matrix": rows = truth, columns = prediction} (counts)."""
    if len(truth) != len(pred):
        raise ValueError(f"confusion: {len(truth)} truths but {len(pred)} predictions")
    labs = list(labels) if labels is not None else sorted(set(truth) | set(pred), key=str)
    index = {lab: i for i, lab in enumerate(labs)}
    matrix = [[0] * len(labs) for _ in labs]
    for t, p in zip(truth, pred):
        if t not in index or p not in index:
            raise ValueError(f"confusion: label {t if t not in index else p!r} is not in {labs}")
        matrix[index[t]][index[p]] += 1
    return {"labels": labs, "matrix": matrix}


def accuracy(truth: Sequence[Any], pred: Sequence[Any]) -> float:
    if not truth:
        return float("nan")
    return sum(t == p for t, p in zip(truth, pred)) / len(truth)


def prf(truth: Sequence[bool], pred: Sequence[bool]) -> dict[str, float]:
    """Precision, recall, F1 and the counts for a binary task (positive = True)."""
    tp = sum(1 for t, p in zip(truth, pred) if t and p)
    fp = sum(1 for t, p in zip(truth, pred) if p and not t)
    fn = sum(1 for t, p in zip(truth, pred) if t and not p)
    tn = len(truth) - tp - fp - fn
    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"precision": precision, "recall": recall, "f1": f1, "tp": tp, "fp": fp, "fn": fn, "tn": tn}


def per_class(truth: Sequence[Any], pred: Sequence[Any]) -> dict[Any, dict[str, float]]:
    """Precision / recall / F1 / support for every label that occurs."""
    out = {}
    for lab in sorted(set(truth) | set(pred), key=str):
        r = prf([t == lab for t in truth], [p == lab for p in pred])
        out[lab] = {"precision": r["precision"], "recall": r["recall"], "f1": r["f1"],
                    "support": sum(1 for t in truth if t == lab)}
    return out


# ------------------------------------------------------------------------------------------------ ranking
def dcg(relevances: Sequence[float], k: int | None = None) -> float:
    rel = list(relevances)[: k if k is not None else len(relevances)]
    return float(sum((2 ** r - 1) / math.log2(i + 2) for i, r in enumerate(rel)))


def ndcg_at_k(scores: Sequence[float], relevances: Sequence[float], k: int = 10) -> float:
    """NDCG@k of ranking items by `scores` (descending; ties keep input order) against graded `relevances`.

    1.0 when no item is relevant (nothing to rank), so empty folds don't drag the mean down."""
    if len(scores) != len(relevances):
        raise ValueError("ndcg_at_k: scores and relevances differ in length")
    order = sorted(range(len(scores)), key=lambda i: -float(scores[i]))
    ideal = dcg(sorted(relevances, reverse=True), k)
    if ideal <= 0:
        return 1.0
    return dcg([relevances[i] for i in order], k) / ideal


def auc(scores: Sequence[float], positives: Sequence[bool]) -> float:
    """ROC AUC = P(score of a random positive > score of a random negative), ties count half (Mann-Whitney).

    NaN when one class is missing."""
    pos = [float(s) for s, p in zip(scores, positives) if p]
    neg = [float(s) for s, p in zip(scores, positives) if not p]
    if not pos or not neg:
        return float("nan")
    ranks = _ranks([*pos, *neg])
    rank_pos = sum(ranks[: len(pos)])
    return (rank_pos - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg))


def _ranks(values: Sequence[float]) -> list[float]:
    """1-based ranks with ties averaged."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def best_threshold(scores: Sequence[float], positives: Sequence[bool], *, grid: Sequence[float] | None = None,
                   prefer: float | None = None) -> tuple[float, float]:
    """(threshold, F1) maximising F1 of `score >= threshold`; ties go to the threshold nearest `prefer`."""
    candidates = sorted(set(grid if grid is not None else [round(float(s), 1) for s in scores]))
    if not candidates:
        return (prefer if prefer is not None else 0.0), 0.0
    best: tuple[float, float, float] | None = None       # (f1, -distance, threshold)
    for t in candidates:
        f1 = prf(list(positives), [float(s) >= t for s in scores])["f1"]
        key = (round(f1, 9), -abs(t - prefer) if prefer is not None else 0.0, t)
        if best is None or key > best:
            best = key
    assert best is not None
    return best[2], best[0]


# ------------------------------------------------------------------------------------------------ uncertainty
def bootstrap_ci(stat: Callable[[np.ndarray], float], n: int, *, reps: int = 2000, seed: int = 7,
                 alpha: float = 0.05) -> tuple[float, float]:
    """Percentile CI of `stat(indices)` over `reps` resamples (with replacement) of range(n). NaN draws are dropped."""
    if n <= 0:
        return float("nan"), float("nan")
    rng = np.random.default_rng(seed)
    draws = []
    for _ in range(reps):
        v = stat(rng.integers(0, n, size=n))
        if v == v:                                     # not NaN
            draws.append(v)
    if not draws:
        return float("nan"), float("nan")
    lo, hi = np.quantile(draws, [alpha / 2, 1 - alpha / 2])
    return float(lo), float(hi)


def wilson(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson score interval for a proportion (better than the normal approximation for small n)."""
    if n == 0:
        return float("nan"), float("nan")
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def counts(values: Sequence[Any]) -> dict[Any, int]:
    return dict(sorted(Counter(values).items(), key=lambda kv: str(kv[0])))


__all__ = ["accuracy", "auc", "best_threshold", "bootstrap_ci", "confusion", "counts", "dcg", "ndcg_at_k",
           "per_class", "prf", "wilson"]
