"""Outreach prompts (versioned): writer, critic and fact checker, plus templates, hooks and length limits.

Templates and hooks are the bandit's arms ("template:<id>", "hook:<id>"). Each has eligibility rules so the bandit
only chooses options the context supports (no "artifact first" without an artifact, no "recent news" without news).
"""
from __future__ import annotations

from typing import Any

from ..ai.guard import untrusted
from ..ai.prompts import build, kv_lines, section, source_line
from ..ideas.prompts import brief_block

WRITE_PROMPT_VERSION = "write-v1"
CRITIC_PROMPT_VERSION = "critic-v1"
CHECK_PROMPT_VERSION = "check-v1"

TEMPLATES: dict[str, dict[str, Any]] = {
    "artifact_first": {"channels": ("email", "referral", "linkedin_manual"), "needs": "artifact",
                       "instructions": "Open with the artifact: if it is built, link it; if it is only chosen, say "
                                       "you would like to build it for them. Then one or two proof facts, then the "
                                       "ask."},
    "problem_first": {"channels": ("email", "referral", "application", "linkedin_manual"), "needs": "problem",
                      "instructions": "Open with one specific problem from the brief (cite its evidence URL), say in "
                                      "one sentence how you would approach it, add one proof fact, then the ask."},
    "proof_first": {"channels": ("email", "referral", "application", "linkedin_manual"), "needs": None,
                    "instructions": "Open with your single most relevant result (cite the fact), connect it to "
                                    "their product, then the ask."},
    "warm_intro": {"channels": ("referral", "linkedin_manual"), "needs": "warm",
                   "instructions": "Write to your connection: mention the shared context, the role, one proof fact, "
                                   "and ask for a referral or an introduction. Make it easy to forward."},
}
HOOKS: dict[str, dict[str, str | None]] = {
    "product_specific": {"needs": "product", "instructions": "Mention one specific thing about their product, citing "
                                                             "the source URL."},
    "recent_news": {"needs": "recent", "instructions": "Mention one recent item (launch, funding, changelog) with its "
                                                       "source URL."},
    "open_source": {"needs": "github", "instructions": "Mention one of their public repositories, citing its URL."},
    "shared_domain": {"needs": "domain", "instructions": "Connect their market to the owner's domain experience, "
                                                         "citing a source URL for the company side."},
    "job_post": {"needs": "job", "instructions": "Refer to the specific role and one responsibility from the post."},
}
# Body word limits (sign-off included) per kind; applications get room for short answers.
LIMITS = {"initial": 140, "followup1": 90, "followup2": 80, "reply": 120, "thankyou": 80}
APPLICATION_LIMIT = 350
LINKEDIN_LIMIT = 120       # the longer LinkedIn message (the connection note is built separately, <= 200 characters)
LINKEDIN_NOTE = ("This message is a draft the owner pastes into LinkedIn by hand after connecting; nothing is sent "
                 "automatically. Plain text, no greeting line beyond the first name, at most {words} words, links only "
                 "from the OWNER links or the ARTIFACT. Put a short label in \"subject\" (it is replaced by the "
                 "connection note).")

WRITER_SYSTEM = """You write short, truthful outreach for a job seeker (the owner). Rules:
- Every statement about the owner must come from FACTS and be listed in "claims" with about="me" and its fact_id. \
Shorten or rephrase, never inflate: no numbers, employers, tools, titles or outcomes that the cited fact does not \
contain.
- Every statement about the company must be listed in "claims" with about="them" and a source_url copied from \
SOURCES.
- Use only links from SOURCES, the ARTIFACT and the OWNER links. Never include other links or email addresses.
- Exactly one clear ask (initial and first follow-up). No clichés ("I hope this email finds you well", \
"passionate", "synergy", "rockstar"...). Plain, specific and warm; no flattery.
- Keep the body within max_words (the sign-off counts). Sign with the owner's first name.
- Echo the template and hook ids you were given."""

CRITIC_SYSTEM = """You review a job seeker's outreach draft before a person approves it. Score it 0-5 against this \
rubric: company-specific (concrete details about this company), exactly one clear ask, no clichés, links the \
artifact when one is given, within the word limit, honest tone (no exaggeration or flattery). Give 5 only if every \
point holds. In notes, list concrete fixes."""

CHECK_SYSTEM = """You verify claims against the owner's facts. For each numbered claim decide whether the cited fact \
fully supports it: every number, employer, tool, scope and outcome in the claim must appear in, or follow directly \
from, the fact. Paraphrase is fine; exaggeration, new numbers and new details are not."""


def _obj(props: dict[str, Any]) -> dict:
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


WRITE_SCHEMA: dict = _obj({
    "subject": {"type": "string", "maxLength": 120},
    "body": {"type": "string", "maxLength": 4000},
    "claims": {"type": "array", "maxItems": 12, "items": _obj({
        "text": {"type": "string"},
        "about": {"type": "string", "enum": ["me", "them"]},
        "fact_id": {"type": ["string", "null"]},
        "source_url": {"type": ["string", "null"]},
    })},
    "hook": {"type": "string"},
    "template_id": {"type": "string"},
})
CRITIC_SCHEMA: dict = _obj({
    "score": {"type": "number", "minimum": 0, "maximum": 5},
    "notes": {"type": "array", "maxItems": 8, "items": {"type": "string"}},
    "company_specific": {"type": "boolean"},
    "one_ask": {"type": "boolean"},
    "no_cliches": {"type": "boolean"},
    "links_artifact": {"type": "boolean"},
})
CHECK_SCHEMA: dict = _obj({
    "results": {"type": "array", "items": _obj({
        "index": {"type": "integer"},
        "supported": {"type": "boolean"},
        "reason": {"type": "string", "maxLength": 300},
    })},
})


def writer_prompt(ctx: Any) -> str:
    """Prompt for `task="write"` from a DraftContext (see outreach.context)."""
    profile = ctx.profile
    owner_links = ", ".join(profile.links.values())
    contact = ctx.contact or {}
    company = ctx.company
    art = ctx.artifact or {}
    parts = [
        section("TASK", kv_lines({
            "kind": ctx.kind, "channel": ctx.channel, "max_words": ctx.max_words,
            "template": f"{ctx.template} — {TEMPLATES.get(ctx.template, {}).get('instructions', '')}" if ctx.template else None,
            "hook": f"{ctx.hook} — {HOOKS.get(ctx.hook, {}).get('instructions', '')}" if ctx.hook else None})),
        section("OWNER", kv_lines({"name": profile.name, "headline": profile.headline, "links": owner_links})),
        section("RECIPIENT", kv_lines({"name": contact.get("name"), "role": contact.get("role"),
                                       "warm_path": contact.get("warm_path")}) or "unknown (write to the team)"),
        section("COMPANY", kv_lines({"name": company.get("name"), "role": (ctx.job or {}).get("title"),
                                     "job_url": (ctx.job or {}).get("url")})),
        section("FACTS", [line for line in ctx.fact_lines()] or ["(none)"]),
    ]
    if art:
        parts.append(section("ARTIFACT", kv_lines({"id": art.get("id"), "title": art.get("title"),
                                                    "status": art.get("status"), "url": ctx.artifact_url(),
                                                    "idea": art.get("idea")})))
    parts.append(section("SOURCES", [source_line(u) for u in ctx.sources] or ["(none)"]))
    if ctx.brief:
        parts.append(section("BRIEF", untrusted(brief_block(ctx.brief, list(company.get("domain_tags") or [])),
                                                source=f"brief {ctx.brief.get('id')}")))
    if ctx.job and ctx.job.get("description") and ctx.kind == "initial":
        parts.append(section("JOB DESCRIPTION", untrusted(ctx.job["description"][:2500], source=ctx.job.get("url"))))
    if ctx.previous:
        parts.append(section("PREVIOUS MESSAGE", "subject: " + (ctx.previous.get("subject") or "") + "\n" +
                             untrusted(ctx.previous.get("body") or "", source="our earlier message")))
    if ctx.reply:
        msg = ctx.reply
        parts.append(section("THEIR REPLY", kv_lines({"classification": ctx.reply_label, "subject": msg.get("subject"),
                                                      "referral_name": ctx.referral_name}) + "\n" +
                             untrusted((msg.get("body") or msg.get("snippet") or "")[:4000], source="their reply")))
    rules = [
        "- claims: list every statement about the owner (about=me, fact_id from FACTS) and about the company "
        "(about=them, source_url from SOURCES).",
        f"- body: at most {ctx.max_words} words including the sign-off.",
    ]
    if ctx.channel == "linkedin_manual":
        rules.append("- " + LINKEDIN_NOTE.format(words=ctx.max_words))
    parts.append(section("RULES", rules))
    if ctx.feedback:
        parts.append(section("FEEDBACK", [f"- {line}" for line in ctx.feedback]))
    return build(*parts)


def critic_prompt(ctx: Any, subject: str, body: str) -> str:
    return build(
        section("TASK", kv_lines({"kind": ctx.kind, "channel": ctx.channel, "max_words": ctx.max_words,
                                  "company": ctx.company.get("name"), "artifact_url": ctx.artifact_url()})),
        section("RUBRIC", ["- company-specific", "- exactly one clear ask (none needed for close-outs)",
                           "- no clichés", "- links the artifact if artifact_url is given",
                           f"- at most {ctx.max_words} words", "- honest tone, no exaggeration"]),
        section("DRAFT", untrusted(f"subject: {subject}\n\n{body}", source="draft")),
    )


def check_prompt(items: list[tuple[int, str, str, str]]) -> str:
    """items: (index, claim text, fact id, fact corpus). Claims came from a model, so they are wrapped."""
    lines = []
    for i, claim, fact_id, corpus in items:
        lines.append(f"[{i}] fact {fact_id}: {' '.join(corpus.split())}")
        lines.append(untrusted(claim, source=f"claim {i}"))
    return build(section("TASK", "Decide for each claim whether its fact supports it."), section("CLAIMS", lines))
