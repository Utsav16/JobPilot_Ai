"""Screener: eligibility gate + YOE gate + weighted score for new jobs.

Contract (CONTRACTS §4): `run(store, settings, *, job_ids=None) -> dict`.
* default: every job with status `new`; with `job_ids`: those jobs again, unless the owner already acted on them
  (pursuing / skipped / applied / closed jobs are never touched);
* writes `jobs.eligibility`, `eligibility_reason`, `yoe_min`, and `status` = `shortlisted` | `filtered_out`;
* writes `matches` (score, components, reasons, model_score) for shortlisted jobs, never touching `decided`;
* asks `jobpilot.learn.model_scores` (ai team) for learned scores when that module exists.
Preferences and weights come from config, overridden by the dashboard-editable `settings` row.
"""
from __future__ import annotations

from collections import Counter
from typing import Any

from pydantic import BaseModel, ValidationError

from .. import events
from ..collect.normalize import utcnow
from ..config import Preferences, Weights
from ..store.base import Row, Store
from .eligibility import Eligibility, classify_eligibility
from .profile import ProfileSummary, load_profile
from .scoring import Verdict, blend_reason, evaluate, valid_probability
from .yoe import parse_yoe_min

RESCREENABLE = ["new", "shortlisted", "filtered_out"]
_CHUNK = 100

__all__ = ["run", "classify_eligibility", "parse_yoe_min", "evaluate", "effective_config", "Eligibility",
           "ProfileSummary", "load_profile", "Verdict"]


def _merge(model: type[BaseModel], base: BaseModel, overrides: dict[str, Any], name: str) -> Any:
    known = {k: v for k, v in (overrides or {}).items() if k in model.model_fields}
    try:
        return model(**{**base.model_dump(), **known})
    except ValidationError as exc:
        raise ValueError(f"invalid {name} in the settings table: {exc}") from exc


def effective_config(store: Store, settings: Any) -> tuple[Preferences, Weights]:
    """Config preferences/weights with the owner's dashboard edits (settings row) on top."""
    rows = store.select("settings", limit=1)
    row = rows[0] if rows else {}
    prefs = _merge(Preferences, settings.preferences, row.get("preferences") or {}, "settings.preferences")
    weights = _merge(Weights, settings.weights, row.get("scoring_weights") or {}, "settings.scoring_weights")
    return prefs, weights


def _chunks(ids: list[int]) -> list[list[int]]:
    return [ids[i:i + _CHUNK] for i in range(0, len(ids), _CHUNK)]


def _jobs_to_screen(store: Store, job_ids: list[int] | None) -> list[Row]:
    if job_ids is None:
        return store.select("jobs", {"status": "new"}, order="id")
    rows: list[Row] = []
    for chunk in _chunks(sorted(set(job_ids))):
        rows += store.select("jobs", {"id": ("in", chunk), "status": ("in", RESCREENABLE)}, order="id")
    return rows


def _companies(store: Store, jobs: list[Row]) -> dict[int, Row]:
    ids = sorted({j["company_id"] for j in jobs if j.get("company_id")})
    found: dict[int, Row] = {}
    for chunk in _chunks(ids):
        found.update({c["id"]: c for c in store.select("companies", {"id": ("in", chunk)})})
    return found


def _warm_paths(store: Store) -> Counter:
    return Counter(c["company_id"] for c in store.select("contacts", {"warm_path": ("not_null", True)})
                   if c.get("company_id"))


def _apply_model_scores(store: Store, settings: Any, jobs: list[Row], verdicts: list[Verdict]) -> int:
    """Blend in `learn.model_scores` when the ai module is installed; returns how many jobs got a model score."""
    from ..daily import optional          # lazy: daily imports this package

    model_scores = optional("learn", "model_scores")
    passed = [(j, v) for j, v in zip(jobs, verdicts) if v.passed]
    if model_scores is None or not passed:
        return 0
    try:
        scores = list(model_scores(store, settings, [j for j, _ in passed]))
    except Exception as exc:  # noqa: BLE001 - the ranker is optional; rules-only scores are still valid
        events.log(store, "error", stage="screen", error=f"learn.model_scores failed: {type(exc).__name__}: {exc}")
        return 0
    if len(scores) != len(passed):
        events.log(store, "error", stage="screen",
                   error=f"learn.model_scores returned {len(scores)} scores for {len(passed)} jobs; ignored")
        return 0
    used = 0
    for (_, v), raw in zip(passed, scores):
        p = valid_probability(raw)
        if p is not None:
            v.model_score = p
            v.components["model"] = round(p, 3)
            v.components["rules"] = round(v.rule_score or 0.0, 1)
            v.reasons.append(blend_reason(p))
            used += 1
    return used


def _write(store: Store, jobs: list[Row], verdicts: list[Verdict]) -> None:
    matches = []
    filtered_ids = []
    for job, v in zip(jobs, verdicts):
        reason = v.eligibility.reason if v.passed else (v.gate_reason or v.eligibility.reason)
        store.update("jobs", {"id": job["id"]}, {
            "eligibility": v.eligibility.code, "eligibility_reason": reason[:500], "yoe_min": v.yoe_min,
            "status": "shortlisted" if v.passed else "filtered_out"})
        if v.passed:
            matches.append({"job_id": job["id"], "score": v.score, "components": v.components,
                            "reasons": v.reasons, "model_score": v.model_score})
        else:
            filtered_ids.append(job["id"])
    if matches:
        store.upsert("matches", matches)
    for chunk in _chunks(filtered_ids):       # a re-screen can filter a job out; drop its undecided match
        store.delete("matches", {"job_id": ("in", chunk), "decided": ("is", None)})


def _log(store: Store, jobs: list[Row], verdicts: list[Verdict]) -> None:
    for job, v in zip(jobs, verdicts):
        if v.passed:
            events.log(store, "scored", company_id=job.get("company_id"), job_id=job["id"], score=v.score,
                       family=job.get("family"), eligibility=v.eligibility.code, title=job.get("title"))
    dropped = [(j, v) for j, v in zip(jobs, verdicts) if not v.passed]
    if dropped:
        by_reason = Counter(v.eligibility.code if (v.gate_reason or "").startswith("Not eligible") else
                            "experience" for _, v in dropped)
        events.log(store, "filtered_out", count=len(dropped), by_reason=dict(by_reason),
                   job_ids=[j["id"] for j, _ in dropped][:200])


def run(store: Store, settings: Any, *, job_ids: list[int] | None = None) -> dict[str, Any]:
    """Screen jobs (see module docstring). Returns counts, eligibility mix and the top matches."""
    now = utcnow()
    jobs = _jobs_to_screen(store, job_ids)
    if not jobs:
        return {"screened": 0, "shortlisted": 0, "filtered_out": 0, "by_eligibility": {}, "model_scored": 0,
                "top": []}
    prefs, weights = effective_config(store, settings)
    profile = load_profile(settings.profile_dir)
    companies = _companies(store, jobs)
    warm = _warm_paths(store)
    verdicts = [evaluate(j, company=companies.get(j.get("company_id")), profile=profile, prefs=prefs,
                         weights=weights, warm_contacts=warm.get(j.get("company_id"), 0), now=now) for j in jobs]
    model_scored = _apply_model_scores(store, settings, jobs, verdicts)
    _write(store, jobs, verdicts)
    _log(store, jobs, verdicts)
    ranked = sorted((v for v in verdicts if v.passed), key=lambda v: -(v.score or 0))
    by_id = {j["id"]: j for j in jobs}
    return {
        "screened": len(jobs),
        "shortlisted": sum(v.passed for v in verdicts),
        "filtered_out": sum(not v.passed for v in verdicts),
        "by_eligibility": dict(Counter(v.eligibility.code for v in verdicts)),
        "model_scored": model_scored,
        "profile_found": profile.found,
        "top": [{"job_id": v.job_id, "title": by_id[v.job_id].get("title"),
                 "company": by_id[v.job_id].get("company_name"), "score": v.score} for v in ranked[:5]],
    }
