"""Turn one job into gates, score components (each 0..1) and plain-English reasons.

Score = 100 × Σ wᵢ·cᵢ / Σ wᵢ with the weights from config (`Weights`, overridable in the settings table). With the
default weights (sum = 1) this is exactly 100 × Σ wᵢ·cᵢ; dividing by the sum keeps 0–100 when the owner edits them.
Gates come first and are not weights: an ineligible location, or a stated minimum above `max_yoe_required`,
filters the job out whatever its score would be.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..collect.families import FAMILY_LABELS
from ..collect.normalize import days_between
from ..config import Preferences, Weights
from .eligibility import Eligibility, classify_eligibility
from .profile import ProfileSummary
from .skills import LABELS as SKILL_LABELS
from .skills import overlap
from .yoe import parse_yoe_min

STAGE_ORDER = ["pre_seed", "seed", "series_a", "series_b", "series_c", "growth", "public"]
STAGE_LABELS = {"pre_seed": "Pre-seed", "seed": "Seed", "series_a": "Series A", "series_b": "Series B",
                "series_c": "Series C", "growth": "Growth stage", "public": "Public company", "unknown": "Unknown"}
ADJACENT_FAMILIES = {"fde": {"sol", "ds", "aie"}, "sol": {"fde", "ds"}, "aie": {"mle", "fde"}, "mle": {"aie"},
                     "ds": {"fde", "sol"}}
MODEL_WEIGHT = 0.25          # share of the learned ranker in the final score once it is trained

DOMAIN_SYNONYMS: dict[str, list[str]] = {
    "logistics": [r"logistics", r"shipping", r"freight", r"fleet", r"last[- ]mile", r"warehous\w*",
                  r"fulfil?ment", r"courier", r"parcel", r"3pl", r"trucking"],
    "supply chain": [r"supply[- ]chains?", r"procurement", r"inventory", r"demand planning"],
    "e-commerce": [r"e-?commerce", r"online retail", r"marketplaces?", r"d2c", r"shopify", r"retail"],
    "fintech": [r"fintech", r"payments?", r"banking", r"lending", r"ledgers?", r"accounting", r"insurtech",
                r"financial services", r"invoic\w*", r"treasury"],
    "operations": [r"operations[- ]heavy", r"ops teams?", r"back[- ]office", r"workflow automation",
                   r"operational (efficiency|workflows?)", r"field operations"],
    "ride-hailing": [r"ride[- ]hailing", r"ride[- ]?sharing", r"rideshare", r"mobility"],
}
ARTIFACT_SIGNALS: dict[str, str] = {
    "public API": r"\b(public|open|rest(ful)?|graphql)\s+apis?\b|\bapi\s+(docs|documentation|reference)\b|"
                  r"\bdeveloper\s+(docs|portal|platform)\b",
    "SDK": r"\bsdks?\b",
    "GitHub": r"\bgithub\b",
    "open source": r"\bopen[- ]source\b",
    "docs site": r"\b(docs|developers?)\.[a-z0-9-]+\.[a-z]{2,}\b",
    "sandbox / free tier": r"\b(free tier|sandbox|playground|try it free)\b",
}


@dataclass
class Verdict:
    """Screening outcome for one job."""
    job_id: int
    eligibility: Eligibility
    yoe_min: float | None
    passed: bool
    gate_reason: str | None = None
    rule_score: float | None = None
    model_score: float | None = None
    components: dict[str, float] = field(default_factory=dict)
    reasons: list[str] = field(default_factory=list)

    @property
    def score(self) -> float | None:
        if self.rule_score is None:
            return None
        if self.model_score is None:
            return round(self.rule_score, 1)
        return round((1 - MODEL_WEIGHT) * self.rule_score + MODEL_WEIGHT * 100 * self.model_score, 1)


def _years(x: float) -> str:
    return f"{x:g}"


def yoe_component(yoe_min: float | None, yours: float) -> tuple[float, str]:
    if yoe_min is None:
        return 0.7, "Experience: no minimum stated"
    if yoe_min <= yours:
        return 1.0, f"Experience: asks {_years(yoe_min)}+ years; you have {_years(yours)}"
    if yoe_min - yours <= 1:
        return 0.7, f"Experience: asks {_years(yoe_min)}+ years; you have {_years(yours)} (close)"
    return 0.4, f"Experience: asks {_years(yoe_min)}+ years; you have {_years(yours)} (a stretch)"


def family_component(family: str | None, preferred: list[str]) -> tuple[float, str]:
    label = FAMILY_LABELS.get(family or "other", "Other")
    if family in preferred:
        return 1.0, f"Role: {label} (a family you target)"
    if any(family in ADJACENT_FAMILIES.get(p, set()) for p in preferred):
        return 0.5, f"Role: {label} (next to the families you target)"
    return 0.2, f"Role: {label} (not a family you target)"


def _domain_patterns(term: str) -> list[str]:
    return DOMAIN_SYNONYMS.get(term.lower(), [re.escape(term.lower())])


def domain_component(description: str, company: dict[str, Any] | None, domain_edge: list[str]) -> tuple[float, str]:
    tags = {str(t).lower() for t in (company or {}).get("domain_tags") or []}
    tagged = [d for d in domain_edge if d.lower() in tags or any(re.fullmatch(p, t) for p in _domain_patterns(d)
                                                                   for t in tags)]
    if tagged:
        return 1.0, f"Domain: {', '.join(tagged)} (company focus)"
    text = description or ""
    hits = [d for d in domain_edge
            if any(re.search(r"\b" + p + r"\b", text, re.I) for p in _domain_patterns(d))]
    if not hits:
        return 0.0, "Domain: no overlap with your domains"
    return min(1.0, 0.5 + 0.25 * (len(hits) - 1)), f"Domain: mentions {', '.join(hits)}"


def stage_component(stage: str | None, preferred: list[str]) -> tuple[float, str]:
    if not stage or stage == "unknown":
        return 0.5, "Stage: unknown"
    label = STAGE_LABELS.get(stage, stage)
    if stage in preferred:
        return 1.0, f"Stage: {label} (preferred)"
    known = [STAGE_ORDER.index(p) for p in preferred if p in STAGE_ORDER]
    if stage in STAGE_ORDER and known:
        distance = min(abs(STAGE_ORDER.index(stage) - k) for k in known)
        return {1: 0.7, 2: 0.4}.get(distance, 0.2), f"Stage: {label}"
    return 0.3, f"Stage: {label}"


def freshness_component(job: dict[str, Any], now: datetime, fresh_days: int) -> tuple[float, str]:
    age = days_between(job.get("posted_at") or job.get("first_seen_at"), now)
    if age is None:
        return 0.5, "Freshness: posting date unknown"
    age = max(0.0, age)
    days = int(round(age))
    when = "today" if days == 0 else f"{days} day{'s' if days != 1 else ''} ago"
    if age <= fresh_days:
        return 1.0, f"Fresh: posted {when}"
    return max(0.0, 1 - (age - fresh_days) / (2 * fresh_days)), f"Older posting: {when}"


def warm_component(warm_contacts: int) -> tuple[float, str]:
    if warm_contacts <= 0:
        return 0.0, "Warm path: none yet"
    plural = "s" if warm_contacts > 1 else ""
    return 1.0, f"Warm path: {warm_contacts} contact{plural} with a warm path at this company"


def artifact_component(description: str, company: dict[str, Any] | None) -> tuple[float, str]:
    text = (description or "") + " " + ((company or {}).get("notes") or "")
    found = [name for name, rx in ARTIFACT_SIGNALS.items() if re.search(rx, text, re.I)]
    if not found:
        return 0.2, "Artifact: no public API/SDK/docs mentioned (harder to build a demo)"
    score = 1.0 if len(found) >= 2 else 0.6
    return score, f"Artifact: {', '.join(found)} mentioned (a small demo is feasible)"


def evaluate(job: dict[str, Any], *, company: dict[str, Any] | None, profile: ProfileSummary, prefs: Preferences,
             weights: Weights, warm_contacts: int, now: datetime) -> Verdict:
    """Gate and score one job (pure: no store access)."""
    description = job.get("description") or ""
    elig = classify_eligibility(job.get("location_text"), description, job.get("remote_flag"))
    yoe_min = parse_yoe_min(description)
    verdict = Verdict(job_id=job["id"], eligibility=elig, yoe_min=yoe_min, passed=True)
    if elig.code not in prefs.eligible:
        verdict.passed, verdict.gate_reason = False, f"Not eligible ({elig.code}): {elig.reason}"
        return verdict
    if yoe_min is not None and yoe_min > prefs.max_yoe_required:
        verdict.passed = False
        verdict.gate_reason = (f"Asks for {_years(yoe_min)}+ years; your limit is "
                               f"{_years(prefs.max_yoe_required)}")
        return verdict
    skills = overlap(description, profile)
    parts = {
        "yoe": yoe_component(yoe_min, prefs.your_yoe),
        "skills": (skills.score, _skills_reason(skills, profile.found)),
        "family": family_component(job.get("family"), prefs.families),
        "domain": domain_component(description, company, prefs.domain_edge),
        "stage": stage_component((company or {}).get("stage"), prefs.preferred_stages),
        "freshness": freshness_component(job, now, prefs.fresh_days),
        "warm_path": warm_component(warm_contacts),
        "artifact_feasible": artifact_component(description, company),
    }
    w = weights.model_dump()
    total = sum(w.values())
    verdict.rule_score = 100 * sum(w[k] * parts[k][0] for k in parts) / total if total > 0 else 0.0
    verdict.components = {"eligibility": 1.0, **{k: round(v[0], 3) for k, v in parts.items()}}
    verdict.reasons = [f"Eligible: {elig.reason}"] + [parts[k][1] for k in parts]
    return verdict


def _skills_reason(s: Any, profile_found: bool) -> str:
    if not profile_found:
        return "Skills: profile/facts.yaml not found, scored neutral"
    if not s.matched and not s.missing:
        extra = f"; your {', '.join(s.literal)} mentioned" if s.literal else ""
        return f"Skills: no specific tech stack named{extra}"
    asked = len(s.matched) + len(s.missing)
    text = f"Skills: {len(s.matched)}/{asked} match"
    if s.matched:
        text += " (" + ", ".join(SKILL_LABELS[k] for k in s.matched[:6]) + ")"
    if s.missing:
        text += "; gaps: " + ", ".join(SKILL_LABELS[k] for k in s.missing[:4])
    return text


def blend_reason(model_score: float) -> str:
    pct = int(round(100 * model_score))
    return f"Learned ranker: {pct}% likely to be a role you pursue ({int(MODEL_WEIGHT * 100)}% of the score)"


def valid_probability(x: Any) -> float | None:
    """Model outputs we can trust as probabilities; anything else is ignored."""
    if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and 0.0 <= x <= 1.0:
        return float(x)
    return None
