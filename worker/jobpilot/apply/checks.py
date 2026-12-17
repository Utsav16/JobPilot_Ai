"""Checks for model-written application answers, the same way outreach drafts are checked (CONTRACTS §6, §15).

A free-text answer goes into a form only if every check passes:

* `injection`: the question or its options contain instructions aimed at an AI -> the owner answers it;
* `facts`: every claim about the owner cites a public fact, adds no number the fact lacks, shares at least half of
  its words with the fact, and the LLM fact checker (`task="check"`) confirms it (fail closed when it cannot run);
  first-person achievement sentences that were not declared as claims must still be backed by some fact;
* `them`: claims about the company cite a URL from the research brief or the job post;
* `links`: links and email addresses in the answer are the owner's own or come from those sources;
* `numbers_ok`: every number in the answer appears in the cited facts, the owner's answers, the question or the brief;
* `options_ok` (choice questions): the answer is one of the options; `length`: at most `max_words` words.

Lexical rules cannot be talked out of their verdict by an injected instruction; the LLM check catches paraphrases.
"""
from __future__ import annotations

import logging
import re
from typing import Any

from .. import ai
from ..ai.guard import injection_signals
from ..ai.textutil import emails, numbers, sentences, support_score, unsupported_numbers, url_key, urls, word_count
from .fields import CHOICE_TYPES, match_option
from .prompts import CHECK_PROMPT_VERSION, CHECK_SCHEMA, CHECK_SYSTEM, check_prompt

log = logging.getLogger(__name__)

LEXICAL_MIN = 0.5
_FIRST_PERSON = re.compile(r"(?<![\w'’])(i|i'm|i’m|i've|i’ve|i'd|i’d|my|me|we|we've|we’ve|our)(?![\w'’])", re.I)
_ACHIEVEMENT = re.compile(
    r"\b(built|shipped|led|launched|trained|designed|developed|created|deployed|reduced|cut|increased|grew|"
    r"improved|automated|migrated|managed|delivered|founded|ran|owned|wrote|published|won|scaled|saved|detected|"
    r"replaced|implemented|architected|worked|spent|traced|removed|turned|years?|experience|expert|certified|"
    r"degree|graduated|award\w*|promoted|hired|mentored|taught|skilled|proficient)\b", re.I)
_INTENT = re.compile(r"\b(would like to|'d like to|’d like to|plan to|happy to|glad to|can|could|will|'ll|’ll|"
                     r"want to|hope to|would love to|excited to|keen to|eager to)\b", re.I)
_QUANTITY = re.compile(r"\d+(?:[.,]\d+)?\s*(?:\+|%|x\b|k\b|m\b|years?|months?|users?|customers?|tables?|"
                       r"transactions?|sites?|reports?|leaders?|teams?|people|engineers?|million|thousand)", re.I)


def _strip_links(text: str) -> str:
    out = text
    for u in urls(text):
        out = out.replace(u, " ")
    for e in emails(text):
        out = re.sub(re.escape(e), " ", out, flags=re.I)
    return out


def claim_like(sentence: str, entities: list[str] | None = None) -> bool:
    """A first-person statement of experience or achievement (intentions and logistics are not claims)."""
    s = _strip_links(sentence)
    for name in sorted((e for e in entities or [] if e and len(e) > 2), key=len, reverse=True):
        s = re.sub(re.escape(name), " ", s, flags=re.I)
    if not _FIRST_PERSON.search(s):
        return False
    quantity = bool(_QUANTITY.search(s))
    if _INTENT.search(s) and not quantity:
        return False
    return bool(_ACHIEVEMENT.search(s) or quantity)


def check_facts(store: Any, settings: Any, *, answer: str, claims: list[dict], corpora: dict[str, str],
                entities: list[str]) -> dict[str, Any]:
    """Claims about the owner (declared or not) against facts.yaml; lexical first, then the LLM checker."""
    unsupported: list[dict[str, Any]] = []
    passed: list[tuple[int, dict]] = []
    for c in claims:
        if c.get("about") != "me":
            continue
        text, fid = str(c.get("text") or "").strip(), c.get("fact_id")
        corpus = corpora.get(fid or "")
        if not fid:
            unsupported.append({"text": text, "fact_id": None, "reason": "no fact id"})
        elif corpus is None:
            unsupported.append({"text": text, "fact_id": fid, "reason": "unknown or private fact id"})
        elif unsupported_numbers(_strip_links(text), corpus):
            bad = ", ".join(sorted(unsupported_numbers(_strip_links(text), corpus)))
            unsupported.append({"text": text, "fact_id": fid, "reason": f"numbers not in the fact: {bad}"})
        elif support_score(_strip_links(text), corpus) < LEXICAL_MIN:
            unsupported.append({"text": text, "fact_id": fid, "reason": "most of its words are not in the fact"})
        else:
            passed.append((len(passed) + 1, c))
    cited = " ".join(corpora[c["fact_id"]] for _, c in passed)
    them = [str(c.get("text") or "") for c in claims if c.get("about") == "them"]
    for s in sentences(answer):
        if not claim_like(s, entities):
            continue
        bare = _strip_links(s)
        if any(t and support_score(bare, t) >= 0.6 for t in them):
            continue
        backed = any(support_score(bare, corpus) >= LEXICAL_MIN and not unsupported_numbers(bare, corpus)
                     for corpus in corpora.values())
        mixed = " ".join([cited, *them]).strip()      # "They launched X, the kind of work I did": both sides sourced
        if not backed and mixed:
            backed = support_score(bare, mixed) >= LEXICAL_MIN and not unsupported_numbers(bare, mixed)
        if not backed:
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
        except ai.LLMError as exc:      # fail closed: an unchecked claim is not a supported claim
            unsupported.append({"text": "(fact check unavailable)", "fact_id": None, "reason": str(exc)[:200]})
    return {"ok": not unsupported, "unsupported": unsupported}


def check_answer(store: Any, settings: Any, *, data: dict[str, Any], question: str, field: dict[str, Any],
                 corpora: dict[str, str], allowed_urls: list[str], allowed_emails: list[str], number_text: str,
                 entities: list[str], max_words: int) -> dict[str, Any]:
    """All checks for one model answer; `ok` only if every part passes. `needs_human` when the owner must answer."""
    answer = str(data.get("answer") or "").strip()
    claims = [c for c in data.get("claims") or [] if isinstance(c, dict)]
    signals = injection_signals(question) + injection_signals("\n".join(field.get("options") or []))
    out: dict[str, Any] = {"injection": signals, "model_needs_human": bool(data.get("needs_human")),
                           "reason": data.get("reason")}
    if signals or data.get("needs_human") or not answer:
        out.update(ok=False, needs_human=True)
        if signals:
            out["reason"] = "the question contains instructions aimed at an AI; answer it yourself"
        elif not answer and not data.get("needs_human"):
            out["reason"] = "no answer was produced"
        return out
    allowed_keys = {url_key(u) for u in allowed_urls if u}
    unknown_links = [u for u in urls(answer) if url_key(u) not in allowed_keys]
    unknown_links += [e for e in emails(answer) if e not in {x.lower() for x in allowed_emails if x}]
    unsourced = [{"text": c.get("text"), "source_url": c.get("source_url")} for c in claims
                 if c.get("about") == "them" and url_key(c.get("source_url") or "") not in allowed_keys]
    cited = " ".join(corpora.get(c.get("fact_id") or "", "") for c in claims if c.get("about") == "me")
    extra_numbers = sorted(numbers(_strip_links(answer)) - numbers(f"{cited} {number_text}"))
    words = word_count(answer)
    choice = field.get("type") in CHOICE_TYPES
    options_ok = (not choice) or match_option(answer, field.get("options") or []) is not None
    facts = check_facts(store, settings, answer=answer, claims=claims, corpora=corpora, entities=entities)
    out.update({
        "facts": facts, "them": {"ok": not unsourced, "unsourced": unsourced},
        "links": {"ok": not unknown_links, "unknown": unknown_links},
        "numbers_ok": not extra_numbers, "unsupported_numbers": extra_numbers, "options_ok": options_ok,
        "length_words": words, "max_words": max_words,
    })
    out["ok"] = bool(facts["ok"] and not unsourced and not unknown_links and not extra_numbers and options_ok
                     and (choice or words <= max_words))
    out["needs_human"] = False
    return out


def feedback(checks: dict[str, Any]) -> list[str]:
    """Concrete fixes for the one rewrite."""
    out = [f"Remove or correct: \"{u['text']}\" ({u['reason']})" for u in checks.get("facts", {}).get("unsupported", [])]
    out += [f"Cite a SOURCES URL for, or remove: \"{u['text']}\"" for u in checks.get("them", {}).get("unsourced", [])]
    out += [f"Remove this link or address: {u}" for u in checks.get("links", {}).get("unknown", [])]
    if checks.get("unsupported_numbers"):
        out.append("Use only numbers that appear in the facts: remove " + ", ".join(checks["unsupported_numbers"]))
    if not checks.get("options_ok", True):
        out.append("Answer with exactly one of the OPTIONS.")
    if checks.get("length_words", 0) > checks.get("max_words", 10**6):
        out.append(f"Cut the answer to at most {checks['max_words']} words.")
    return out


__all__ = ["check_answer", "check_facts", "claim_like", "feedback"]
