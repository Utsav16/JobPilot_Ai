"""Prompt and schema for resume bullet rewrites (`task="tailor"`) and their fact check (`task="check"`).

The model may only reword: each bullet keeps the fact's numbers, scope and claims, may use the job's own words when
they describe the same thing, and never adds a skill, tool, employer or result. The checker then verifies every
rewrite lexically and with `task="check"`; anything that fails falls back to the fact's own text.
"""
from __future__ import annotations

from ..ai.guard import untrusted
from ..ai.prompts import build, kv_lines, section

TAILOR_PROMPT_VERSION = "tailor-v1"
CHECK_PROMPT_VERSION = "tailor-check-v1"
MAX_BULLET_CHARS = 230

TAILOR_SYSTEM = """You tailor the owner's resume bullets to one job. For each fact listed under FACTS write one \
resume bullet. Rules:
- Use only that fact's content. Keep every number exactly as written. Same scope, same result, same employer.
- Start with a strong past-tense verb. Use the job's own words (KEYWORDS) only where they describe what the fact \
already says. Never add a skill, tool, technology, employer, title, number or outcome that the fact does not state.
- At most 230 characters per bullet, no first person, no trailing period needed.
- Return one bullet per fact id you were given; if a fact cannot be improved, return its text unchanged."""

CHECK_SYSTEM = """You verify resume bullets against the owner's facts. For each numbered bullet decide whether the \
cited fact fully supports it: every number, tool, scope and outcome in the bullet must appear in, or follow directly \
from, the fact. Rewording is fine; exaggeration, new numbers, new tools and new details are not."""


def _obj(props: dict) -> dict:
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


TAILOR_SCHEMA: dict = _obj({
    "bullets": {"type": "array", "maxItems": 24, "items": _obj({
        "fact_id": {"type": "string", "maxLength": 80},
        "text": {"type": "string", "maxLength": 400},
    })},
})

CHECK_SCHEMA: dict = _obj({
    "results": {"type": "array", "items": _obj({
        "index": {"type": "integer"},
        "supported": {"type": "boolean"},
        "reason": {"type": "string", "maxLength": 300},
    })},
})


def tailor_prompt(*, job: dict, company: dict, keywords: list[str], fact_lines: list[str]) -> str:
    """Prompt for `task="tailor"`; the job post is outside text and is wrapped untrusted."""
    return build(
        section("TASK", "Rewrite each fact as one resume bullet for this job.\n" +
                kv_lines({"company": company.get("name"), "role": job.get("title"), "max_chars": MAX_BULLET_CHARS})),
        section("KEYWORDS", ", ".join(keywords) or "(none)"),
        section("FACTS", fact_lines),
        section("JOB POST", untrusted(f"{job.get('title') or ''}\n\n{job.get('description') or ''}",
                                      source="job post", limit=6000)),
    )


def check_prompt(items: list[tuple[int, str, str, str]]) -> str:
    """items: (index, bullet text, fact id, fact corpus). Bullets came from a model, so they are wrapped."""
    lines = []
    for i, text, fact_id, corpus in items:
        lines.append(f"[{i}] fact {fact_id}: {' '.join(corpus.split())}")
        lines.append(untrusted(text, source=f"claim {i}"))
    return build(section("TASK", "Decide for each bullet whether its fact supports it."), section("CLAIMS", lines))


__all__ = ["CHECK_PROMPT_VERSION", "CHECK_SCHEMA", "CHECK_SYSTEM", "MAX_BULLET_CHARS", "TAILOR_PROMPT_VERSION",
           "TAILOR_SCHEMA", "TAILOR_SYSTEM", "check_prompt", "tailor_prompt"]
