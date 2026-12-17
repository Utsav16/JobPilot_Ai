"""Artifact ideas (CONTRACTS §4): `run(store, settings, *, company_ids=None, limit=None) -> [artifact ids]`.

For each pursued company with a brief and no live artifact ideas yet (all earlier ones dropped or none), ask the LLM
(`task="ideas"`) for 3 small proof-of-work ideas grounded in the brief, the job description and the owner's facts,
and store them as `artifacts` with status `proposed` (the owner chooses one in the dashboard). At most
`caps.ideas_per_day` companies per local day.

`artifacts` has no JSON meta column, so the fact ids and resources of an idea are kept in `notes` as readable lines
(`fact_ids: …`, `resources: …`); `parse_notes()` reads them back (used by outreach).
"""
from __future__ import annotations

import logging
from typing import Any

from .. import ai, rag
from ..ai.support import first, local_day_start, log_event, select_since
from ..ai.textutil import iter_unique, short, url_key
from ..rag.profile import load_profile
from ..research import best_job
from .prompts import IDEAS_PROMPT_VERSION, IDEAS_SCHEMA, IDEAS_SYSTEM, build_prompt

log = logging.getLogger(__name__)


def format_notes(fact_ids: list[str], resources: list[str], unverified: list[str]) -> str:
    lines = [f"fact_ids: {', '.join(fact_ids)}"]
    if resources:
        lines.append(f"resources: {', '.join(resources)}")
    if unverified:
        lines.append(f"unverified resources (not in the brief's sources): {', '.join(unverified)}")
    return "\n".join(lines)


def parse_notes(notes: str | None) -> dict[str, list[str]]:
    """{'fact_ids': [...], 'resources': [...]} from an artifact's notes (tolerates owner edits)."""
    out: dict[str, list[str]] = {"fact_ids": [], "resources": []}
    for line in (notes or "").splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().lower()
        if key in out:
            out[key] = [v.strip() for v in value.split(",") if v.strip()]
    return out


def _latest_brief(store: Any, company_id: int) -> dict | None:
    return first(store.select("briefs", {"company_id": company_id}, order="created_at", desc=True, limit=1))


def _targets(store: Any, company_ids: list[int] | None) -> list[int]:
    if company_ids:
        ids = iter_unique(int(i) for i in company_ids)
    else:
        ids = iter_unique(j["company_id"] for j in store.select("jobs", {"status": "pursuing"}, order="id")
                          if j.get("company_id") is not None)
    live = {a["company_id"] for a in store.select("artifacts", {"status": ("neq", "dropped")})}
    return [i for i in ids if i not in live]


def propose(store: Any, settings: Any, company: dict, profile: Any) -> list[int]:
    """Propose 3 ideas for one company; returns the new artifact ids ([] without a brief)."""
    brief = _latest_brief(store, company["id"])
    if brief is None:
        log.info("ideas: %s has no brief yet; run research first", company["name"])
        return []
    job = best_job(store, company["id"])
    query = " ".join([(job or {}).get("title") or "", brief.get("summary") or "",
                      " ".join(p.get("problem", "") for p in brief.get("problems") or [])])
    facts = rag.relevant_facts(store, settings, profile, query, k=6)
    resources = list(brief.get("sources") or [])
    res = ai.call(store, settings, task="ideas", system=IDEAS_SYSTEM,
                  prompt=build_prompt(company=company, job=job, brief=brief, facts=facts, resources=resources),
                  schema=IDEAS_SCHEMA, max_tokens=1800, prompt_version=IDEAS_PROMPT_VERSION)
    allowed_facts = {f.id for f in profile.usable(("fact", "project", "story"))}
    known = {url_key(u) for u in resources}
    rows = []
    for idea in (res.data or {}).get("ideas", [])[:3]:
        fact_ids = [f for f in iter_unique(idea.get("fact_ids") or []) if f in allowed_facts][:2]
        if not fact_ids and facts:
            fact_ids = [facts[0].id]
        links = [u for u in iter_unique(idea.get("resources") or []) if u.startswith(("http://", "https://"))]
        verified = [u for u in links if url_key(u) in known]
        unverified = [u for u in links if url_key(u) not in known]
        rows.append({"company_id": company["id"], "job_id": (job or {}).get("id"),
                     "title": short(idea.get("title") or "Untitled idea", 90), "idea": idea.get("idea") or "",
                     "why": idea.get("why") or "", "effort_hours": float(idea.get("effort_hours") or 0),
                     "status": "proposed", "notes": format_notes(fact_ids, verified, unverified)})
    if not rows:
        return []
    stored = store.insert("artifacts", rows)
    ids = [int(r["id"]) for r in stored]
    log_event(store, "ideas_proposed", company_id=company["id"], job_id=(job or {}).get("id"), artifact_ids=ids,
              brief_id=brief["id"], titles=[r["title"] for r in stored])
    return ids


def run(store: Any, settings: Any, *, company_ids: list[int] | None = None, limit: int | None = None) -> list[int]:
    """Propose ideas for up to `caps.ideas_per_day` companies today; returns all new artifact ids."""
    since = local_day_start(settings)
    done = {a["company_id"] for a in select_since(store, "artifacts", "created_at", since)}
    room = max(int(settings.caps.ideas_per_day) - len(done), 0)
    n = room if limit is None else min(int(limit), room)
    if n <= 0:
        return []
    targets = _targets(store, company_ids)[:n]
    if not targets:
        return []
    profile = load_profile(settings)
    companies = {c["id"]: c for c in store.select("companies", {"id": ("in", targets)})}
    out: list[int] = []
    for cid in targets:
        company = companies.get(cid)
        if company is None:
            continue
        try:
            out += propose(store, settings, company, profile)
        except ai.BudgetExceeded:
            raise
        except Exception as exc:  # keep going for other companies; make the failure visible
            log.warning("ideas failed for %s: %s", company.get("name"), exc)
            log_event(store, "error", company_id=cid, stage="ideas", error=short(str(exc), 300))
    return out


__all__ = ["format_notes", "parse_notes", "propose", "run"]
