"""Learning from outcomes (CONTRACTS §4): bandit arms for outreach and the preference ranker for matches.

    learn.update(store, settings) -> dict              # recompute bandit arms, (re)train ranker, refresh model_score
    learn.model_scores(store, settings, jobs) -> list  # P(pursue) per job, None until the ranker is trained
"""
from __future__ import annotations

from typing import Any

from ..ai.support import chunked
from . import bandit, ranker


def _components(store: Any, jobs: list[dict]) -> dict[int, dict]:
    """job id -> match components (jobs may already carry `components`, e.g. joined rows)."""
    out = {j["id"]: j["components"] for j in jobs if isinstance(j.get("components"), dict) and j.get("id") is not None}
    missing = [j["id"] for j in jobs if j.get("id") is not None and j["id"] not in out]
    for ids in chunked(missing, 200):
        for m in store.select("matches", {"job_id": ("in", ids)}):
            out[m["job_id"]] = m.get("components") or {}
    return out


def model_scores(store: Any, settings: Any, jobs: list[dict]) -> list[float | None]:
    """Learned probability that the owner pursues each job; None for every job until the ranker is trained."""
    model = ranker.load(settings)
    if model is None:
        return [None] * len(jobs)
    comps = _components(store, jobs)
    return [round(ranker.predict(model, comps[j["id"]]), 4) if j.get("id") in comps else None for j in jobs]


def update(store: Any, settings: Any) -> dict:
    """Recompute bandit arms, retrain the ranker when enough labels exist, and refresh matches.model_score.

    Returns a flat summary (numbers/strings) for the CLI and the daily digest.
    """
    arms = bandit.recompute(store, settings)
    decided = [t for t in bandit.trials(store) if t[1] is not None]
    info = ranker.train(store, settings)
    refreshed = 0
    model = ranker.load(settings) if info.get("trained") else None
    if model is not None:
        for m in store.select("matches"):
            p = round(ranker.predict(model, m.get("components")), 4)
            old = m.get("model_score")
            if old is None or abs(float(old) - p) > 1e-4:
                store.update("matches", {"job_id": m["job_id"]}, {"model_score": p})
                refreshed += 1
    summary: dict[str, Any] = {"arms": len(arms), "outreach_outcomes": len(decided),
                               "ranker": "trained" if info.get("trained") else "not trained",
                               "labels": info.get("labels", 0), "model_scores_updated": refreshed}
    if info.get("trained"):
        summary["train_accuracy"] = info["train_accuracy"]
    elif info.get("needed"):
        summary["labels_needed"] = info["needed"]
    return summary


__all__ = ["bandit", "model_scores", "ranker", "update"]
