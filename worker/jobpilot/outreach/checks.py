"""Draft checks stored in `outreach.checks` (CONTRACTS §6):

    {"facts": {"ok", "unsupported": [...]}, "them": {"ok", "unsourced": [...]}, "rubric": {"score", "notes"},
     "length_words": int, "ok": bool, ...extras: "links", "max_words", "claims", "rewrites", "context"}

Why both lexical and LLM checks: the lexical rules (fact id exists and is usable, every number in the claim appears
in the fact, enough token overlap) cannot be talked out of their verdict by a prompt injection or a lenient model;
the LLM check catches paraphrases that change meaning. A claim must pass both. If the LLM check cannot run, the facts
check fails closed. The body is scanned too: a first-person achievement sentence that the writer did not list as a
claim must still be backed by a fact, so "forgetting" to declare a claim does not bypass the checker.
"""
from __future__ import annotations

import logging
import re
from typing import Any

from .. import ai
from ..ai.textutil import (draft_rubric, emails, iter_unique, sentences, support_score, unsupported_numbers,
                           url_key, urls, word_count)
from .context import DraftContext
from .prompts import CHECK_PROMPT_VERSION, CHECK_SCHEMA, CHECK_SYSTEM, CRITIC_PROMPT_VERSION, CRITIC_SCHEMA, \
    CRITIC_SYSTEM, check_prompt, critic_prompt

log = logging.getLogger(__name__)

LEXICAL_MIN = 0.5          # share of a claim's content words that must appear in the cited fact
SENTENCE_MIN = 0.5         # same, for undeclared first-person sentences in the body
RUBRIC_MIN = 4.0           # minimum combined rubric score for checks.ok

_FIRST_PERSON = re.compile(r"(?<![\w'’])(i|i'm|i’m|i've|i’ve|i'd|i’d|my|me|we|we've|we’ve|our)(?![\w'’])", re.I)
_ACHIEVEMENT = re.compile(
    r"\b(built|shipped|led|launched|trained|designed|developed|created|deployed|reduced|cut|increased|grew|"
    r"improved|automated|migrated|managed|delivered|founded|ran|owned|wrote|published|won|scaled|saved|detected|"
    r"replaced|implemented|architected|worked|spent|traced|removed|turned|years?|experience|expert|certified|"
    r"degree|graduated|award\w*|promoted|hired|mentored|taught)\b", re.I)
_INTENT = re.compile(r"\b(would like to|'d like to|’d like to|plan to|happy to|glad to|can|could|will|'ll|’ll|"
                     r"want to|hope to|would love to)\b", re.I)


_QUANTITY = re.compile(r"\d+(?:[.,]\d+)?\s*(?:\+|%|x\b|k\b|m\b|b\b|years?|months?|users?|customers?|clients?|"
                       r"engineers?|people|tables?|transactions?|sites?|reports?|leaders?|teams?|companies|"
                       r"countries|projects?|models?|million|thousand)", re.I)


def _strip_links(text: str) -> str:
    out = text
    for u in urls(text):
        out = out.replace(u, " ")
    for e in emails(text):
        out = re.sub(re.escape(e), " ", out, flags=re.I)
    return out


def _strip_entities(text: str, entities: list[str]) -> str:
    """Remove names (company, role title, artifact, contact): "Forward Deployed Engineer" is not a claim."""
    out = text
    for name in sorted((e for e in entities if e and len(e) > 2), key=len, reverse=True):
        out = re.sub(re.escape(name), " ", out, flags=re.I)
    return out


def claim_like(sentence: str, entities: list[str] | None = None) -> bool:
    """A first-person statement of experience or achievement.

    Intentions ("I'd like to build") and logistics ("a 15-minute call") are not claims; a number only counts when
    it quantifies something (years, users, %, 1M+ ...).
    """
    s = _strip_entities(_strip_links(sentence), entities or [])
    if not _FIRST_PERSON.search(s):
        return False
    quantity = bool(_QUANTITY.search(s))
    if _INTENT.search(s) and not quantity:
        return False
    return bool(_ACHIEVEMENT.search(s) or quantity)


def _entities(ctx: DraftContext) -> list[str]:
    names = [ctx.company.get("name"), (ctx.job or {}).get("title"), (ctx.artifact or {}).get("title"),
             (ctx.contact or {}).get("name"), (ctx.contact or {}).get("role")]
    return [str(n) for n in names if n]


def _claims(data: dict) -> list[dict]:
    return [c for c in (data.get("claims") or []) if isinstance(c, dict)]


def check_facts(store: Any, settings: Any, ctx: DraftContext, data: dict) -> dict:
    """Every claim about the owner cites a usable fact and is supported by it (lexical + LLM)."""
    corpora = ctx.corpora()
    unsupported: list[dict] = []
    passed: list[tuple[int, dict]] = []
    claims = _claims(data)
    me = [c for c in claims if c.get("about") == "me"]
    for c in me:
        text, fid = str(c.get("text") or "").strip(), c.get("fact_id")
        if not fid:
            unsupported.append({"text": text, "fact_id": None, "reason": "no fact id"})
            continue
        corpus = corpora.get(fid)
        if corpus is None:
            unsupported.append({"text": text, "fact_id": fid, "reason": "unknown or unusable fact id"})
            continue
        bad = sorted(unsupported_numbers(_strip_links(text), corpus))
        if bad:
            unsupported.append({"text": text, "fact_id": fid, "reason": f"numbers not in the fact: {', '.join(bad)}"})
            continue
        score = support_score(_strip_links(text), corpus)
        if score < LEXICAL_MIN:
            unsupported.append({"text": text, "fact_id": fid, "reason": f"only {score:.0%} of its words are in the fact"})
            continue
        passed.append((len(passed) + 1, c))

    cited = " ".join(corpora[c["fact_id"]] for _, c in passed if c.get("fact_id") in corpora)
    them_texts = [str(c.get("text") or "") for c in claims if c.get("about") == "them"]
    entities = _entities(ctx)
    for s in sentences(data.get("body") or ""):
        if not claim_like(s, entities):
            continue
        bare = _strip_links(s)
        if any(t and support_score(bare, t) >= 0.6 for t in them_texts):
            continue
        backed = any(support_score(bare, corpus) >= SENTENCE_MIN and not unsupported_numbers(bare, corpus)
                     for corpus in corpora.values())
        if not backed and cited:
            backed = support_score(bare, cited) >= SENTENCE_MIN and not unsupported_numbers(bare, cited)
        if not backed and not any(u["text"] and support_score(bare, u["text"]) >= 0.8 for u in unsupported):
            unsupported.append({"text": s.strip(), "fact_id": None,
                                "reason": "statement about the owner is not backed by any fact"})

    if passed:
        items = [(i, str(c.get("text") or ""), str(c["fact_id"]), corpora[c["fact_id"]]) for i, c in passed]
        try:
            res = ai.call(store, settings, task="check", system=CHECK_SYSTEM, prompt=check_prompt(items),
                          schema=CHECK_SCHEMA, max_tokens=600, prompt_version=CHECK_PROMPT_VERSION)
            verdicts = {r["index"]: r for r in (res.data or {}).get("results", [])}
            for i, c in passed:
                v = verdicts.get(i)
                if v is None or not v.get("supported"):
                    reason = (v or {}).get("reason") or "the fact checker did not confirm it"
                    unsupported.append({"text": c.get("text"), "fact_id": c.get("fact_id"), "reason": f"llm: {reason}"})
        except ai.LLMError as exc:  # fail closed: an unchecked claim is not a supported claim
            unsupported.append({"text": "(fact check unavailable)", "fact_id": None, "reason": str(exc)[:200]})
    return {"ok": not unsupported, "unsupported": unsupported}


def check_them(ctx: DraftContext, data: dict) -> dict:
    """Every claim about the company cites a URL from the brief's sources (or the job post)."""
    allowed = {url_key(u) for u in ctx.sources}
    unsourced = [{"text": c.get("text"), "source_url": c.get("source_url")} for c in _claims(data)
                 if c.get("about") == "them" and (not c.get("source_url") or url_key(c["source_url"]) not in allowed)]
    return {"ok": not unsourced, "unsourced": unsourced}


def check_links(ctx: DraftContext, data: dict) -> dict:
    """Links and email addresses in the draft must be allow-listed (blocks injected links/recipients)."""
    text = f"{data.get('subject') or ''}\n{data.get('body') or ''}"
    allowed = ctx.allowed_link_keys()
    unknown = [u for u in urls(text) if url_key(u) not in allowed]
    unknown += [e for e in emails(text) if e not in ctx.allowed_emails()]
    return {"ok": not unknown, "unknown": iter_unique(unknown)}


def rubric(store: Any, settings: Any, ctx: DraftContext, data: dict) -> dict:
    """Critic score (LLM) floored by the deterministic rubric, so neither alone can pass a weak draft."""
    subject, body = data.get("subject") or "", data.get("body") or ""
    det = draft_rubric(subject, body, company=ctx.company.get("name"), artifact_url=ctx.artifact_url(),
                       max_words=ctx.max_words, kind=ctx.kind)
    notes = list(det["notes"])
    score = det["score"]
    try:
        res = ai.call(store, settings, task="critic", system=CRITIC_SYSTEM, prompt=critic_prompt(ctx, subject, body),
                      schema=CRITIC_SCHEMA, max_tokens=500, prompt_version=CRITIC_PROMPT_VERSION)
        data_ = res.data or {}
        score = min(score, float(data_.get("score", score)))
        notes += [n for n in data_.get("notes", []) if n]
    except ai.LLMError as exc:
        notes.append(f"critic unavailable: {str(exc)[:120]}")
    return {"score": round(score, 1), "notes": iter_unique(notes)[:8],
            "criteria": {k: det[k] for k in ("company_specific", "one_ask", "no_cliches", "links_artifact",
                                             "within_length")}}


def run_checks(store: Any, settings: Any, ctx: DraftContext, data: dict, *, rewrites: int = 0) -> dict:
    """All checks for one draft; `ok` only if every part passes."""
    facts = check_facts(store, settings, ctx, data)
    them = check_them(ctx, data)
    links = check_links(ctx, data)
    rub = rubric(store, settings, ctx, data)
    words = word_count(data.get("body") or "")
    ok = facts["ok"] and them["ok"] and links["ok"] and words <= ctx.max_words and rub["score"] >= RUBRIC_MIN
    return {"facts": facts, "them": them, "rubric": rub, "length_words": words, "ok": bool(ok),
            "links": links, "max_words": ctx.max_words, "rewrites": rewrites,
            "claims": _claims(data), "context": ctx.describe()}


def feedback(checks: dict) -> list[str]:
    """Concrete fixes for the one rewrite."""
    out = []
    for u in checks["facts"]["unsupported"]:
        ref = f" [{u['fact_id']}]" if u.get("fact_id") else ""
        out.append(f"Remove or correct this unsupported statement about the owner{ref}: \"{u['text']}\" ({u['reason']})")
    for u in checks["them"]["unsourced"]:
        out.append(f"Cite a SOURCES URL for, or remove: \"{u['text']}\"")
    for u in checks["links"]["unknown"]:
        out.append(f"Remove this link or address (not allowed): {u}")
    if checks["length_words"] > checks["max_words"]:
        out.append(f"Cut the body to at most {checks['max_words']} words (now {checks['length_words']} words).")
    if checks["rubric"]["score"] < RUBRIC_MIN:
        out += [f"Rubric: {n}" for n in checks["rubric"]["notes"]]
    return out
