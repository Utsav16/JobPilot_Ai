"""Artifact-idea prompt (versioned) and schema."""
from __future__ import annotations

from typing import Any

from ..ai.guard import untrusted
from ..ai.prompts import build, kv_lines, section, source_line

IDEAS_PROMPT_VERSION = "ideas-v1"

IDEAS_SYSTEM = """You help a job seeker choose a small proof-of-work artifact for one specific company: something \
they can build in at most 4 hours, using only public resources, that shows they understand the company's problem.
Rules:
- Exactly 3 ideas, each different in kind (for example an evaluation, a prototype, an integration or analysis).
- Ground each idea in the BRIEF or JOB DESCRIPTION; say in "why" which problem it addresses.
- effort_hours is a realistic estimate between 0.5 and 4.
- resources: public URLs the idea uses, preferably from ALLOWED RESOURCES; never private data.
- fact_ids: 1-2 ids from OWNER FACTS that make the owner credible for this idea."""


def _obj(props: dict[str, Any]) -> dict:
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


IDEAS_SCHEMA: dict = _obj({
    "ideas": {"type": "array", "minItems": 3, "maxItems": 3, "items": _obj({
        "title": {"type": "string", "maxLength": 90},
        "idea": {"type": "string", "maxLength": 700},
        "why": {"type": "string", "maxLength": 400},
        "effort_hours": {"type": "number", "minimum": 0.5, "maximum": 4},
        "resources": {"type": "array", "maxItems": 4, "items": {"type": "string"}},
        "fact_ids": {"type": "array", "maxItems": 3, "items": {"type": "string"}},
    })},
})


def brief_block(brief: dict, domains: list[str] | None = None) -> str:
    """The brief as 'key: value' lines (it was written from outside text, so callers wrap it as untrusted)."""
    lines = [f"summary: {brief.get('summary') or ''}", f"product: {brief.get('product') or ''}"]
    lines += [f"problem: {p.get('problem')} | evidence: {p.get('evidence_url')}" for p in brief.get("problems") or []]
    lines += [f"recent: {r.get('title')} | {r.get('date') or ''} | {r.get('url')}" for r in brief.get("recent") or []]
    if domains:
        lines.append(f"domains: {', '.join(domains)}")
    return "\n".join(lines)


def build_prompt(*, company: dict, job: dict | None, brief: dict, facts: list[Any], resources: list[str]) -> str:
    return build(
        section("TASK", "Propose 3 artifact ideas as JSON for the company below."),
        section("COMPANY", kv_lines({"name": company.get("name"), "website": company.get("website")})),
        section("ROLE", kv_lines({"title": (job or {}).get("title"), "url": (job or {}).get("url")})),
        section("OWNER FACTS", [f.prompt_line() for f in facts] or ["(none)"]),
        section("ALLOWED RESOURCES", [source_line(u) for u in resources] or ["(none)"]),
        section("BRIEF", untrusted(brief_block(brief, list(company.get("domain_tags") or [])),
                                   source=f"brief {brief.get('id')}")),
        section("JOB DESCRIPTION", untrusted(((job or {}).get("description") or "")[:3000],
                                             source=(job or {}).get("url"))) if job and job.get("description") else "",
    )
