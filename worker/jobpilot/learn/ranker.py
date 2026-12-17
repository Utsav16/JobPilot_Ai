"""Preference ranker: logistic regression (numpy) on match components -> P(owner pursues).

Features are the screener's score components (the `Weights` fields: yoe, skills, family, domain, stage, freshness,
warm_path, artifact_feasible), each clipped to [0, 1]. Labels are `matches.decided` (pursue = 1, skip = 0). It trains
only with >= 15 labels and both outcomes present; before that `model_scores` returns None, so the rule-based score is
used alone. Fitting is Newton's method (IRLS) with an L2 penalty, which converges in a few steps on this tiny
problem and stays finite even when the labels are perfectly separable. Weights are saved to `data/ranker.json`.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import numpy as np

from ..ai.support import iso, utcnow
from ..config import Weights

log = logging.getLogger(__name__)

FEATURES: list[str] = list(Weights.model_fields)
MIN_LABELS = 15
L2 = 0.3            # small data (15-100 labels, 8 bounded features): enough to stay finite, not so much it flattens
VERSION = 1


def model_path(settings: Any) -> Path:
    return Path(settings.data_dir) / "ranker.json"


def features(components: dict | None) -> list[float]:
    comps = components or {}
    out = []
    for name in FEATURES:
        try:
            v = float(comps.get(name) or 0.0)
        except (TypeError, ValueError):
            v = 0.0
        out.append(min(max(v, 0.0), 1.0))
    return out


def _sigmoid(z: np.ndarray) -> np.ndarray:
    return 1.0 / (1.0 + np.exp(-np.clip(z, -30.0, 30.0)))


def fit(X: np.ndarray, y: np.ndarray, *, l2: float = L2, iters: int = 50) -> tuple[np.ndarray, float]:
    """L2-regularised logistic regression by Newton/IRLS; returns (weights, bias). The bias is not penalised."""
    n, d = X.shape
    Xb = np.hstack([X, np.ones((n, 1))])
    w = np.zeros(d + 1)
    reg = np.eye(d + 1) * l2
    reg[-1, -1] = 0.0
    for _ in range(iters):
        p = _sigmoid(Xb @ w)
        grad = Xb.T @ (p - y) + reg @ w
        hess = Xb.T @ (Xb * (p * (1 - p))[:, None]) + reg + np.eye(d + 1) * 1e-9
        step = np.linalg.solve(hess, grad)
        w -= step
        if float(np.max(np.abs(step))) < 1e-8:
            break
    return w[:-1], float(w[-1])


def training_data(store: Any) -> tuple[np.ndarray, np.ndarray]:
    rows = store.select("matches", {"decided": ("in", ["pursue", "skip"])}, order="job_id")
    X = np.array([features(r.get("components")) for r in rows], dtype=float).reshape(len(rows), len(FEATURES))
    y = np.array([1.0 if r["decided"] == "pursue" else 0.0 for r in rows], dtype=float)
    return X, y


def train(store: Any, settings: Any) -> dict:
    """Train and save when there are enough labels; returns a summary (never raises for too little data)."""
    X, y = training_data(store)
    n, positives = len(y), int(y.sum())
    if n < MIN_LABELS:
        return {"trained": False, "labels": n, "needed": MIN_LABELS}
    if positives in (0, n):
        return {"trained": False, "labels": n, "reason": "needs both pursued and skipped matches"}
    w, b = fit(X, y)
    acc = float(np.mean((_sigmoid(X @ w + b) >= 0.5) == (y == 1)))
    model = {"version": VERSION, "features": FEATURES, "weights": [round(float(x), 6) for x in w], "bias": round(b, 6),
             "labels": n, "positives": positives, "train_accuracy": round(acc, 4), "l2": L2, "trained_at": iso(utcnow())}
    path = model_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(model, indent=2), encoding="utf-8")
    tmp.replace(path)
    return {"trained": True, **{k: model[k] for k in ("labels", "positives", "train_accuracy")}}


def load(settings: Any) -> dict | None:
    """The saved model, or None if missing, unreadable, under-trained or for other features."""
    path = model_path(settings)
    try:
        model = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError, OSError):
        return None
    if model.get("features") != FEATURES or int(model.get("labels") or 0) < MIN_LABELS:
        return None
    return model


def predict(model: dict, components: dict | None) -> float:
    x = np.array(features(components))
    return float(_sigmoid(np.array([x @ np.array(model["weights"]) + float(model["bias"])]))[0])
