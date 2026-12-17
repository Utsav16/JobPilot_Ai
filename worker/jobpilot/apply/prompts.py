"""Prompts and schemas for application answers (`task="answer"`) and their fact check (`task="check"`).

The form's question and options come from the ATS, so they are untrusted and wrapped like any web text. The owner's
facts and canonical answers are trusted lines. The answer schema asks the model to list every claim about the owner
with the fact id it rests on, and to say `needs_human` when no true answer exists (never guess).
"""
from __future__ import annotations

from typing import Any

from ..ai.guard import untrusted
from ..ai.prompts import build, kv_lines, section, source_line

ANSWER_PROMPT_VERSION = "answer-v1"
CHECK_PROMPT_VERSION = "apply-check-v1"
MAX_WORDS = 150
COVER_LETTER_WORDS = 200

ANSWER_SYSTEM = """You fill in one job-application question for the owner, in the owner's own first-person voice.
Rules:
- Use only the owner's FACTS and ANSWERS below. Every statement about the owner (experience, results, skills,
  employers, numbers) must be one of `claims`, citing the id of the fact it comes from. Keep numbers exactly as the
  fact states them. Rewording is fine; adding substance is not.
- Statements about the company cite a URL from SOURCES (claims with about="them").
- If the question asks for something the facts and answers do not contain (for example a clearance, a licence, a
  preference or a personal detail), set needs_human=true, give the reason, and leave the answer empty. Never guess.
- For a question with OPTIONS, the answer must be exactly one of the options.
- Plain text, no markdown, no links except those listed in SOURCES or the owner's own links."""

COVER_LETTER_SYSTEM = ANSWER_SYSTEM + """
This question is a cover letter: up to 200 words, specific to the company and role, one or two proof facts, a
short close. No greeting cliches, no "I am writing to apply"."""

CHECK_SYSTEM = """You verify claims against the owner's facts. For each numbered claim decide whether the cited fact \
fully supports it: every number, employer, tool, scope and outcome in the claim must appear in, or follow directly \
from, the fact. Paraphrase is fine; exaggeration, new numbers and new details are not."""


def _obj(props: dict[str, Any]) -> dict:
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


ANSWER_SCHEMA: dict = _obj({
    "answer": {"type": "string", "maxLength": 2500},
    "claims": {"type": "array", "maxItems": 10, "items": _obj({
        "text": {"type": "string", "maxLength": 400},
        "about": {"type": "string", "enum": ["me", "them"]},
        "fact_id": {"type": ["string", "null"]},
        "source_url": {"type": ["string", "null"]},
    })},
    "needs_human": {"type": "boolean"},
    "reason": {"type": ["string", "null"], "maxLength": 300},
})

CHECK_SCHEMA: dict = _obj({
    "results": {"type": "array", "items": _obj({
        "index": {"type": "integer"},
        "supported": {"type": "boolean"},
        "reason": {"type": "string", "maxLength": 300},
    })},
})


def answer_prompt(*, question: str, field_type: str, options: list[str], required: bool, company: dict,
                  job: dict | None, fact_lines: list[str], canonical: dict[str, Any], sources: list[str],
                  brief_text: str, max_words: int, feedback: list[str] | None = None) -> str:
    """Prompt for `task="answer"`; outside text (question, options, job post, brief) is wrapped untrusted."""
    task = kv_lines({"company": company.get("name"), "role": (job or {}).get("title"), "field_type": field_type,
                     "required": "yes" if required else "no", "max_words": max_words})
    parts = [
        section("TASK", "Answer the application question below as the owner.\n" + task),
        section("QUESTION", untrusted(question, source="application form", limit=2000)),
    ]
    if options:
        parts.append(section("OPTIONS", untrusted("\n".join(options), source="application form", limit=3000)))
    parts += [
        section("FACTS", fact_lines or ["(no facts)"]),
        section("ANSWERS", kv_lines(canonical) or "(none)"),
    ]
    if sources:
        parts.append(section("SOURCES", [source_line(u) for u in sources]))
    if brief_text:
        parts.append(section("COMPANY BRIEF", untrusted(brief_text, source="research brief", limit=3000)))
    if job and job.get("description"):
        parts.append(section("JOB POST", untrusted(job.get("description"), source="job post", limit=5000)))
    if feedback:
        parts.append(section("FIX THESE PROBLEMS", ["- " + f for f in feedback]))
    return build(*parts)


def check_prompt(items: list[tuple[int, str, str, str]]) -> str:
    """items: (index, claim text, fact id, fact corpus). Claims came from a model, so they are wrapped."""
    lines = []
    for i, claim, fact_id, corpus in items:
        lines.append(f"[{i}] fact {fact_id}: {' '.join(corpus.split())}")
        lines.append(untrusted(claim, source=f"claim {i}"))
    return build(section("TASK", "Decide for each claim whether its fact supports it."), section("CLAIMS", lines))


__all__ = ["ANSWER_PROMPT_VERSION", "ANSWER_SCHEMA", "ANSWER_SYSTEM", "CHECK_PROMPT_VERSION", "CHECK_SCHEMA",
           "CHECK_SYSTEM", "COVER_LETTER_SYSTEM", "COVER_LETTER_WORDS", "MAX_WORDS", "answer_prompt", "check_prompt"]
