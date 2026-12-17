"""Choose and order resume content. Bullets are built only from a fact's own text and metrics (trimmed, never
reworded), so every bullet maps to exactly one fact id and the truth check can verify it word by word."""
from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from typing import Any

from .. import rag
from ..ai.textutil import content_tokens, find_skills, has_skill
from ..rag.profile import Fact, Profile

log = logging.getLogger(__name__)

FAMILY_TAGS: dict[str, tuple[str, ...]] = {
    "fde": ("llm", "agents", "integration", "deploy", "customer", "sql", "etl", "dashboards", "operations",
            "logistics", "python", "text-to-sql"),
    "aie": ("llm", "rag", "evals", "agents", "text-to-sql", "lora", "grpo", "pytorch", "rl"),
    "sol": ("customer", "dashboards", "sql", "integration", "etl", "stakeholders", "operations"),
    "mle": ("pytorch", "rl", "grpo", "lora", "training", "evals", "anomaly-detection"),
    "ds": ("sql", "anomaly-detection", "dashboards", "pandas", "statistics", "forecasting", "pipelines"),
    "other": (),
}
MAX_BULLET = 230
_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]


@dataclass
class Bullet:
    fact_id: str
    text: str
    score: float = 0.0


@dataclass
class Role:
    org: str
    role: str
    period: str
    bullets: list[Bullet] = field(default_factory=list)


def _trim(text: str, limit: int) -> str:
    """Cut at the last clause boundary (; , —) before `limit`, else at a word boundary. Only removes text."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    for sep in ("; ", ", ", " — ", " - "):
        cut = head.rfind(sep)
        if cut > limit * 0.5:
            return head[:cut].rstrip()
    return head.rsplit(" ", 1)[0].rstrip(",;:- ")


def make_bullet(fact: Fact, limit: int = MAX_BULLET) -> str:
    """Fact text + any metrics not already stated in it, e.g. 'Built X over 12 tables (answer time down 55%).'"""
    text = " ".join(fact.text.split()).rstrip(".")
    have = set(content_tokens(text))
    extra = [m for m in fact.metrics if not set(content_tokens(m)) <= have]
    full = f"{text} ({'; '.join(extra)})" if extra else text
    if len(full) > limit and extra:
        full = f"{text} ({extra[0]})"
    if len(full) > limit:
        full = _trim(text, limit)
    return full + "."


def format_period(period: str | None) -> str:
    """'2024-07..2025-09' -> 'Jul 2024 – Sep 2025'; 'present' -> 'Present'."""
    if not period:
        return ""

    def one(p: str) -> str:
        p = p.strip()
        if p.lower() == "present":
            return "Present"
        m = re.fullmatch(r"(\d{4})-(\d{1,2})", p)
        if m and 1 <= int(m.group(2)) <= 12:
            return f"{_MONTHS[int(m.group(2)) - 1]} {m.group(1)}"
        return p

    parts = [one(p) for p in re.split(r"\.\.|–|—", period) if p.strip()]
    return " – ".join(parts)


def _period_key(period: str | None) -> tuple[int, int]:
    end = re.split(r"\.\.", period or "")[-1].strip().lower()
    if end == "present":
        return (9999, 12)
    m = re.match(r"(\d{4})(?:-(\d{1,2}))?", end)
    return (int(m.group(1)), int(m.group(2) or 0)) if m else (0, 0)


def rank_facts(store: Any, settings: Any, profile: Profile, job: dict | None, family: str) -> list[tuple[Fact, float]]:
    """Relevance = RAG rank + job-required skills the fact shows + family tags + quantified results."""
    facts = profile.usable(("fact", "project"))
    description = (job or {}).get("description") or ""
    query = f"{(job or {}).get('title') or ''}\n{description[:1500]}" if job else " ".join(FAMILY_TAGS.get(family, ()))
    try:
        rag_ids = rag.search_facts(store, settings, query, k=max(len(facts), 1)) if query.strip() else []
    except Exception as exc:  # retrieval is optional here
        log.warning("resume: fact search failed (%s); using tags only", exc)
        rag_ids = []
    rag_rank = {fid: i for i, fid in enumerate(rag_ids)}
    wanted = set(find_skills(description)) if job else set()
    tags = set(FAMILY_TAGS.get(family, ()))
    scored = []
    for i, f in enumerate(facts):
        s = 3.0 / (1 + rag_rank[f.id]) if f.id in rag_rank else 0.0
        s += 1.0 * len({t.lower() for t in f.tags} & tags)
        s += 1.5 * len({k for k in wanted if has_skill(f.corpus, k)})
        s += 0.5 if re.search(r"\d", f.text + " ".join(f.metrics)) else 0.0
        scored.append((f, round(s, 4), i))
    scored.sort(key=lambda x: (-x[1], x[2]))
    return [(f, s) for f, s, _ in scored]


def build_sections(ranked: list[tuple[Fact, float]]) -> tuple[list[Role], list[Bullet]]:
    """Experience grouped by (org, role, period), newest first; projects by relevance."""
    roles: dict[tuple[str, str, str], Role] = {}
    projects: list[Bullet] = []
    for fact, score in ranked:
        if fact.kind == "project":
            label = fact.title or fact.id
            projects.append(Bullet(fact.id, f"{label}: {make_bullet(fact)}" if fact.title else make_bullet(fact), score))
            continue
        key = (fact.org or "", fact.role or "", fact.period or "")
        roles.setdefault(key, Role(*key)).bullets.append(Bullet(fact.id, make_bullet(fact), score))
    ordered = sorted(roles.values(), key=lambda r: _period_key(r.period), reverse=True)
    return ordered, projects


def estimate_pages(roles: list[Role], projects: list[Bullet], skill_lines: int, extra_lines: int = 0) -> float:
    """Rough A4 page count at 10.5pt (about 95 characters per line, 52 lines per page)."""
    lines = 6 + extra_lines + (2 + skill_lines)
    if roles:
        lines += 2 + sum(1 + sum(math.ceil(len(b.text) / 95) for b in r.bullets) for r in roles)
    if projects:
        lines += 2 + sum(math.ceil(len(b.text) / 95) for b in projects)
    return round(lines / 52, 2)


def fit_pages(roles: list[Role], projects: list[Bullet], skill_lines: int, extra_lines: int = 0,
              max_pages: float = 2.0) -> tuple[list[Role], list[Bullet], float]:
    """Drop the least relevant bullets (keeping one per role) until the estimate fits."""
    pages = estimate_pages(roles, projects, skill_lines, extra_lines)
    while pages > max_pages:
        candidates = [(b.score, "p", i) for i, b in enumerate(projects)]
        candidates += [(b.score, "r", (ri, bi)) for ri, r in enumerate(roles) for bi, b in enumerate(r.bullets)
                       if len(r.bullets) > 1]
        if not candidates:
            break
        _, where, idx = min(candidates, key=lambda c: c[0])
        if where == "p":
            projects.pop(idx)
        else:
            roles[idx[0]].bullets.pop(idx[1])
        pages = estimate_pages(roles, projects, skill_lines, extra_lines)
    return roles, projects, pages


def ordered_skills(profile: Profile, job: dict | None) -> list[tuple[str, list[str]]]:
    """Skills by category, job-relevant ones first within each category."""
    wanted = find_skills((job or {}).get("description") or "")
    out = []
    for cat, values in profile.skills.items():
        if not values:
            continue
        ranked = sorted(values, key=lambda v: (not any(has_skill(v, w) or w in v.lower() for w in wanted),
                                               values.index(v)))
        out.append((cat.replace("_", " ").title(), ranked))
    return out
