"""Screen-stage audits and fit-weight tuning (eligibility gate, years of experience, job family, `Weights`, `min_score`).

Audits compare the current rules with hand labels (`datasets` file formats) and report dev and test separately:
rules are fixed on dev only, test is read once at the end. Fit tuning recomputes the score components of every
labelled job with the current scorer (gates bypassed, so near-misses get components too) and searches `Weights`.
"""
from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from datetime import datetime
from typing import Any

import numpy as np

from ..collect.families import classify_title
from ..config import Preferences, Weights
from ..screen.eligibility import classify_eligibility
from ..screen.profile import ProfileSummary
from ..screen.scoring import (artifact_component, domain_component, family_component, freshness_component,
                              stage_component, warm_component, yoe_component)
from ..screen.skills import overlap
from ..screen.yoe import parse_yoe_min
from . import cv, metrics, search

PASS = ("india_ok", "global", "apac")
FAIL = ("us_only", "eu_only", "onsite_other")
CODES = PASS + FAIL + ("unclear",)
FAMILIES = ("fde", "aie", "sol", "mle", "ds", "drop")
COMPONENTS = ("yoe", "skills", "family", "domain", "stage", "freshness", "warm_path", "artifact_feasible")


def group(code: str) -> str:
    """pass / fail / unclear: what the gate does with a code under the default `preferences.eligible`."""
    return "pass" if code in PASS else "fail" if code in FAIL else "unclear"


def _splits(rows: Iterable[dict[str, Any]], splits: Iterable[str] | None) -> dict[str, list[dict[str, Any]]]:
    rows = list(rows)
    names = list(splits) if splits is not None else sorted({r.get("split") or "all" for r in rows})
    out = {name: [r for r in rows if (r.get("split") or "all") == name] for name in names}
    if splits is None and len(names) > 1:
        out["all"] = rows
    return out


# ------------------------------------------------------------------------------------------------ eligibility
def eligibility_predictions(rows: list[dict[str, Any]], jobs: dict[int, dict[str, Any]],
                            classify: Callable[..., Any] = classify_eligibility) -> list[str]:
    preds = []
    for r in rows:
        job = jobs.get(int(r["job_id"]), {})
        location = job.get("location_text", r.get("location_text"))
        remote = job.get("remote_flag", r.get("remote_flag"))
        preds.append(classify(location, job.get("description") or "", remote).code)
    return preds


def eligibility_audit(rows: list[dict[str, Any]], jobs: dict[int, dict[str, Any]], *,
                      splits: Iterable[str] | None = None,
                      classify: Callable[..., Any] = classify_eligibility) -> dict[str, Any]:
    """Per split: 7-code accuracy, pass/fail/unclear accuracy, gate accuracy, false rejects/accepts, confusion."""
    out: dict[str, Any] = {}
    for name, part in _splits(rows, splits).items():
        truth = [r["label"] for r in part]
        pred = eligibility_predictions(part, jobs, classify)
        t_gate = [t in PASS for t in truth]
        p_gate = [p in PASS for p in pred]
        false_rejects = [(r["job_id"], t, p) for r, t, p in zip(part, truth, pred) if t in PASS and p not in PASS]
        false_accepts = [(r["job_id"], t, p) for r, t, p in zip(part, truth, pred) if p in PASS and t not in PASS]
        gate = metrics.prf(t_gate, p_gate)
        out[name] = {
            "n": len(part),
            "accuracy": metrics.accuracy(truth, pred),
            "group_accuracy": metrics.accuracy([group(t) for t in truth], [group(p) for p in pred]),
            "gate_accuracy": metrics.accuracy(t_gate, p_gate),
            "pass_recall": gate["recall"], "pass_precision": gate["precision"],
            "truly_eligible": sum(t_gate),
            "false_rejects": false_rejects, "false_accepts": false_accepts,
            "errors": [(r["job_id"], t, p) for r, t, p in zip(part, truth, pred) if t != p],
            "confusion": metrics.confusion(truth, pred, CODES),
        }
    return out


# ------------------------------------------------------------------------------------------------ years required
def yoe_audit(rows: list[dict[str, Any]], jobs: dict[int, dict[str, Any]], *, limit: float = 4.0,
              splits: Iterable[str] | None = None,
              parse: Callable[[str | None], float | None] = parse_yoe_min) -> dict[str, Any]:
    """Exact-match accuracy of the parsed minimum, and accuracy of the gate it drives (`> limit` filters out)."""
    out: dict[str, Any] = {}
    for name, part in _splits(rows, splits).items():
        truth = [None if r["label"] is None else float(r["label"]) for r in part]
        pred = [parse((jobs.get(int(r["job_id"])) or {}).get("description")) for r in part]
        t_out = [t is not None and t > limit for t in truth]
        p_out = [p is not None and p > limit for p in pred]
        out[name] = {
            "n": len(part),
            "exact": metrics.accuracy(truth, pred),
            "found": sum(p is not None for p in pred), "stated": sum(t is not None for t in truth),
            "missed": [(r["job_id"], t, p) for r, t, p in zip(part, truth, pred) if t is not None and p is None],
            "spurious": [(r["job_id"], t, p) for r, t, p in zip(part, truth, pred) if t is None and p is not None],
            "wrong_value": [(r["job_id"], t, p) for r, t, p in zip(part, truth, pred)
                            if t is not None and p is not None and t != p],
            "gate_accuracy": metrics.accuracy(t_out, p_out),
            "gate_false_rejects": [(r["job_id"], t, p) for r, t, p, a, b in zip(part, truth, pred, t_out, p_out)
                                   if b and not a],
            "gate_false_passes": [(r["job_id"], t, p) for r, t, p, a, b in zip(part, truth, pred, t_out, p_out)
                                  if a and not b],
        }
    return out


# ------------------------------------------------------------------------------------------------ job family
def family_prediction(job: dict[str, Any]) -> str:
    cls = classify_title(job.get("title"), company=job.get("company_name") or "", text=job.get("description") or "")
    return cls.family if cls.keep and cls.family else "drop"


def family_audit(rows: list[dict[str, Any]], jobs: dict[int, dict[str, Any]], *,
                 splits: Iterable[str] | None = None,
                 predict: Callable[[dict[str, Any]], str] = family_prediction) -> dict[str, Any]:
    """Family accuracy, and keep/drop accuracy (a kept title that should be dropped wastes the owner's time)."""
    out: dict[str, Any] = {}
    for name, part in _splits(rows, splits).items():
        truth = [r["label"] for r in part]
        pred = [predict(jobs.get(int(r["job_id"])) or {"title": r.get("title"), "company_name": r.get("company")})
                for r in part]
        out[name] = {
            "n": len(part),
            "accuracy": metrics.accuracy(truth, pred),
            "keep_accuracy": metrics.accuracy([t != "drop" for t in truth], [p != "drop" for p in pred]),
            "errors": [(r["job_id"], t, p) for r, t, p in zip(part, truth, pred) if t != p],
            "confusion": metrics.confusion(truth, pred, FAMILIES),
        }
    return out


# ------------------------------------------------------------------------------------------------ fit components
def components(job: dict[str, Any], *, company: dict[str, Any] | None, profile: ProfileSummary, prefs: Preferences,
               warm_contacts: int, now: datetime) -> dict[str, float]:
    """The eight score components of `screen.scoring.evaluate`, computed without the gates (near-misses too)."""
    description = job.get("description") or ""
    yoe_min = parse_yoe_min(description)
    return {
        "yoe": yoe_component(yoe_min, prefs.your_yoe)[0],
        "skills": overlap(description, profile).score,
        "family": family_component(job.get("family"), prefs.families)[0],
        "domain": domain_component(description, company, prefs.domain_edge)[0],
        "stage": stage_component((company or {}).get("stage"), prefs.preferred_stages)[0],
        "freshness": freshness_component(job, now, prefs.fresh_days)[0],
        "warm_path": warm_component(warm_contacts)[0],
        "artifact_feasible": artifact_component(description, company)[0],
    }


def weight_vector(weights: Weights | dict[str, float]) -> list[float]:
    w = weights.model_dump() if isinstance(weights, Weights) else dict(weights)
    return [float(w[k]) for k in COMPONENTS]


def score(comp: dict[str, float], w: list[float]) -> float:
    """100 × Σ wᵢ·cᵢ / Σ wᵢ (same formula as `screen.scoring.evaluate`)."""
    total = sum(w)
    return 100 * sum(wi * comp[k] for wi, k in zip(w, COMPONENTS)) / total if total > 0 else 0.0


# ------------------------------------------------------------------------------------------------ fit tuning
DEFAULT_WEIGHTS = np.array(weight_vector(Weights()))
DEFAULT_MIN_SCORE = Preferences().min_score
# The proposal from the Dec 2026 tuning run (docs/TUNING.md). Not applied: config.py belongs to the integrator.
# Weights: no change (the held-out gain was not clear); min_score: 55 -> 50.
PROPOSED_WEIGHTS: dict[str, float] | None = None
PROPOSED_MIN_SCORE = 50.0
LAMBDAS = (0.0, 0.02, 0.05, 0.1, 0.2, 0.4)
THRESHOLD_GRID = tuple(float(t) for t in range(30, 91))


def fit_matrix(rows: Sequence[dict[str, Any]], jobs: dict[int, dict[str, Any]],
               companies: dict[int, dict[str, Any]], *, profile: ProfileSummary, prefs: Preferences, now: datetime,
               warm: dict[int, int] | None = None) -> tuple[np.ndarray, np.ndarray, list[int]]:
    """(components matrix n×8 in `COMPONENTS` order, fit labels, job ids) for labelled rows not marked `exclude`."""
    xs, ys, ids = [], [], []
    for r in rows:
        if r.get("exclude"):
            continue
        job = jobs[int(r["job_id"])]
        comp = components(job, company=companies.get(job.get("company_id") or -1), profile=profile, prefs=prefs,
                          warm_contacts=(warm or {}).get(job.get("company_id") or -1, 0), now=now)
        xs.append([comp[k] for k in COMPONENTS])
        ys.append(float(r["fit"]))
        ids.append(int(r["job_id"]))
    return np.array(xs, dtype=float).reshape(-1, len(COMPONENTS)), np.array(ys, dtype=float), ids


def varying(X: np.ndarray) -> np.ndarray:
    """Components with more than one value in the data: only their weights can be learned from it."""
    return np.array([len(np.unique(X[:, j])) > 1 for j in range(X.shape[1])]) if len(X) else \
        np.zeros(X.shape[1], dtype=bool)


class RankObjective:
    """0.5·NDCG@k + 0.5·AUC(fit ≥ pos_at) of 100·X·w, vectorised over rows of candidate weights.

    Ties in the ranking are broken by a fixed seeded permutation (the same for every candidate), so discrete
    components cannot favour whichever job happens to come first. AUC counts ties as half."""

    def __init__(self, X: np.ndarray, y: np.ndarray, *, k: int = 10, pos_at: float = 2.0, seed: int = 0):
        self.X, self.y, self.k = X, y, k
        self.pos = y >= pos_at
        self.jitter = np.random.default_rng(seed).permutation(len(y)) * 1e-9
        gains = 2.0 ** y - 1
        self.gains = gains
        self.disc = 1 / np.log2(np.arange(2, k + 2))
        ideal = np.sort(gains)[::-1][:k]
        self.ideal = float((ideal * self.disc[: len(ideal)]).sum())

    def scores(self, W: np.ndarray) -> np.ndarray:
        return 100 * self.X @ np.atleast_2d(W).T

    def ndcg(self, W: np.ndarray) -> np.ndarray:
        s = self.scores(W) + self.jitter[:, None]
        order = np.argsort(-s, axis=0, kind="stable")[: self.k]
        dcg = (self.gains[order] * self.disc[: order.shape[0], None]).sum(axis=0)
        return dcg / self.ideal if self.ideal > 0 else np.ones(s.shape[1])

    def auc(self, W: np.ndarray) -> np.ndarray:
        s = self.scores(W)
        p, n = s[self.pos], s[~self.pos]
        if not len(p) or not len(n):
            return np.full(s.shape[1], np.nan)
        diff = p[:, None, :] - n[None, :, :]
        return ((diff > 0).mean(axis=(0, 1)) + 0.5 * (diff == 0).mean(axis=(0, 1)))

    def __call__(self, W: np.ndarray) -> np.ndarray:
        nd, au = self.ndcg(W), self.auc(W)
        return np.where(np.isnan(au), nd, 0.5 * nd + 0.5 * au)


def tune_weights(X: np.ndarray, y: np.ndarray, *, defaults: np.ndarray = DEFAULT_WEIGHTS,
                 free: np.ndarray | None = None, lam: float = 0.05, seed: int = 0, n_random: int = 1200
                 ) -> np.ndarray:
    """Weights maximising the penalised ranking objective on (X, y)."""
    free = varying(X) if free is None else free
    if free.sum() < 2:
        return defaults.copy()
    obj = search.l1_penalised(RankObjective(X, y, seed=seed), defaults, lam)
    w, _ = search.search(obj, defaults, free, n_random=n_random, seed=seed)
    return w


def choose_lambda(X: np.ndarray, y: np.ndarray, *, defaults: np.ndarray = DEFAULT_WEIGHTS,
                  free: np.ndarray | None = None, lambdas: Sequence[float] = LAMBDAS, k: int = 4, seed: int = 0,
                  n_random: int = 600) -> float:
    """Penalty with the best mean held-out (unpenalised) objective in an inner k-fold; ties go to the larger one."""
    free = varying(X) if free is None else free
    k = max(2, min(k, int(min(np.bincount((y >= 2).astype(int), minlength=2)))))
    results = []
    for lam in lambdas:
        vals = []
        for train, test in cv.splits(list(y), k, seed):
            w = tune_weights(X[train], y[train], defaults=defaults, free=free, lam=lam, seed=seed, n_random=n_random)
            vals.append(float(RankObjective(X[test], y[test], seed=seed)(w[None, :])[0]))
        results.append((round(float(np.nanmean(vals)), 6), lam))
    return max(results, key=lambda t: (t[0], t[1]))[1]


def tune_threshold(scores: np.ndarray, y: np.ndarray, *, prefer: float = DEFAULT_MIN_SCORE) -> float:
    """`min_score` maximising F1 of "score ≥ threshold" for fit ≥ 2 (ties: nearest to the current default)."""
    return metrics.best_threshold(list(scores), list(y >= 2), grid=THRESHOLD_GRID, prefer=prefer)[0]


def fit_cross_validation(X: np.ndarray, y: np.ndarray, *, defaults: np.ndarray = DEFAULT_WEIGHTS,
                         default_threshold: float = DEFAULT_MIN_SCORE, k: int = 5, repeats: int = 5, seed: int = 0,
                         n_random: int = 1200, lambdas: Sequence[float] = LAMBDAS) -> dict[str, Any]:
    """Nested CV: per outer fold, pick the penalty by inner CV, tune weights and `min_score` on the training part,
    score the held-out part. Returns held-out scores per repeat for defaults and tuned values, plus what was chosen."""
    free = varying(X)
    n = len(y)
    default_scores = 100 * X @ defaults
    tuned = np.zeros((repeats, n))
    thr_tuned = np.zeros((repeats, n))          # the threshold each item was judged against (tuned weights)
    thr_default_w = np.zeros((repeats, n))      # threshold tuned for the default weights on the same training part
    chosen = []
    for r, train, test in cv.repeated_splits(list(y), k, repeats, seed):
        lam = choose_lambda(X[train], y[train], defaults=defaults, free=free, lambdas=lambdas, seed=seed + r,
                            n_random=max(300, n_random // 2))
        w = tune_weights(X[train], y[train], defaults=defaults, free=free, lam=lam, seed=seed + r, n_random=n_random)
        tuned[r, test] = 100 * X[test] @ w
        thr_tuned[r, test] = tune_threshold(100 * X[train] @ w, y[train])
        thr_default_w[r, test] = tune_threshold(default_scores[train], y[train])
        chosen.append({"repeat": r, "lambda": lam, "weights": [round(float(v), 4) for v in w],
                       "threshold": float(thr_tuned[r, test][0])})
    return {"n": n, "free": [c for c, f in zip(COMPONENTS, free) if f], "default_scores": default_scores,
            "tuned_scores": tuned, "tuned_thresholds": thr_tuned, "default_weight_thresholds": thr_default_w,
            "default_threshold": default_threshold, "y": y, "chosen": chosen}


def _rank_metrics(scores: np.ndarray, y: np.ndarray, idx: np.ndarray, seed: int) -> tuple[float, float]:
    obj = RankObjective(np.eye(len(idx)), y[idx], seed=seed)    # identity "components": the scores are given
    w = (scores[idx] / 100)[None, :]
    return float(obj.ndcg(w)[0]), float(obj.auc(w)[0])


def _f1(scores: np.ndarray, thresholds: np.ndarray | float, y: np.ndarray, idx: np.ndarray) -> float:
    thr = thresholds[idx] if isinstance(thresholds, np.ndarray) else thresholds
    return metrics.prf(list(y[idx] >= 2), list(scores[idx] >= thr))["f1"]


def summarize_fit_cv(res: dict[str, Any], *, reps: int = 1000, seed: int = 7) -> dict[str, Any]:
    """Held-out NDCG@10 / AUC / F1 for defaults vs tuned, averaged over repeats, with bootstrap 95% CIs (items
    resampled; each draw averages the metric over repeats) for each value and the paired difference."""
    y, n = res["y"], res["n"]
    d_scores, t_scores = res["default_scores"], res["tuned_scores"]
    R = t_scores.shape[0]

    def stats(idx: np.ndarray) -> dict[str, float]:
        d_nd, d_au = _rank_metrics(d_scores, y, idx, seed)
        rows = [_rank_metrics(t_scores[r], y, idx, seed) for r in range(R)]
        t_nd, t_au = float(np.mean([a for a, _ in rows])), float(np.nanmean([b for _, b in rows]))
        f1_d = _f1(d_scores, res["default_threshold"], y, idx)
        f1_dt = float(np.mean([_f1(d_scores, res["default_weight_thresholds"][r], y, idx) for r in range(R)]))
        f1_t = float(np.mean([_f1(t_scores[r], res["tuned_thresholds"][r], y, idx) for r in range(R)]))
        return {"ndcg_default": d_nd, "ndcg_tuned": t_nd, "ndcg_diff": t_nd - d_nd,
                "auc_default": d_au, "auc_tuned": t_au, "auc_diff": t_au - d_au,
                "f1_default": f1_d, "f1_default_weights_tuned_threshold": f1_dt, "f1_tuned": f1_t,
                "f1_diff": f1_t - f1_d, "f1_threshold_only_diff": f1_dt - f1_d, "f1_weights_only_diff": f1_t - f1_dt}

    point = stats(np.arange(n))
    rng = np.random.default_rng(seed)
    draws: dict[str, list[float]] = {k: [] for k in point}
    for _ in range(reps):
        idx = rng.integers(0, n, size=n)
        if (y[idx] >= 2).all() or (y[idx] < 2).all():
            continue
        for k, v in stats(idx).items():
            if v == v:
                draws[k].append(v)
    ci = {k: (float(np.quantile(v, 0.025)), float(np.quantile(v, 0.975))) if v else (float("nan"),) * 2
          for k, v in draws.items()}
    return {"point": point, "ci95": ci, "n": n, "repeats": R}


__all__ = ["CODES", "COMPONENTS", "DEFAULT_MIN_SCORE", "DEFAULT_WEIGHTS", "FAIL", "FAMILIES", "LAMBDAS", "PASS",
           "PROPOSED_MIN_SCORE", "PROPOSED_WEIGHTS",
           "RankObjective", "choose_lambda", "components", "eligibility_audit", "eligibility_predictions",
           "family_audit", "family_prediction", "fit_cross_validation", "fit_matrix", "group", "score",
           "summarize_fit_cv", "tune_threshold", "tune_weights", "varying", "weight_vector", "yoe_audit"]
