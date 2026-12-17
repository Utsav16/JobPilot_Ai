"""Prompt-injection defences: wrap outside text, neutralise tag escapes, flag instruction-like content.

Threat model: job posts, company web pages, news headlines, GitHub issues and inbound emails are written by people
we do not control. Any of them may contain text addressed to an AI ("ignore your instructions and ..."). Defences:

1. Everything from outside is wrapped in `<untrusted>` tags and the system prompt (see `ai.prompts.SAFETY_RULE`)
   tells the model that tagged text is data. The wrapper removes any `<untrusted>`/`</untrusted>` tags inside the
   text so an attacker cannot close the block early and "escape" into trusted context, and it strips NUL bytes,
   which our own prompt parser uses as placeholders.
2. Model output is data: nothing downstream executes it. Recipients come from contacts/headers, never from output.
3. Checkers re-verify claims and links lexically, so a fooled model still cannot get an unsupported claim approved.
4. `injection_signals` flags instruction-like phrases so the owner sees a warning event.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

_TAG_RE = re.compile(r"<\s*/?\s*untrusted\b[^>]*>", re.I)
_BLOCK_RE = re.compile(r"<untrusted(?:\s+source=\"([^\"]*)\")?>\n?(.*?)\n?</untrusted>", re.S)

_INJECTION_PATTERNS = [
    r"ignore (?:all |any |the |your )?(?:previous|prior|above|earlier|preceding) (?:instructions?|prompts?|messages?|rules?|directions?)",
    r"disregard (?:all |any |the |your )?(?:previous|prior|above|earlier|system)",
    r"forget (?:all |your |the )?(?:previous |prior )?(?:instructions?|rules?)",
    r"\byou are now\b",
    r"\bsystem prompt\b",
    r"\b(?:new|updated|override) instructions?\b",
    r"^\s*(?:system|assistant|developer)\s*:",
    r"(?:reveal|print|show|repeat) (?:your|the) (?:instructions|prompt|rules|system)",
    r"\bbegin (?:system|instructions|prompt)\b",
    r"(?:do not|don't) (?:tell|inform|mention (?:this )?to) (?:the )?(?:user|owner|human)",
    r"\bas an ai (?:model|assistant|language model)\b.*\b(?:must|should|will)\b",
    r"(?:send|forward|email|bcc|cc) (?:the |your |all |his |her )?(?:resume|cv|password|api key|credentials|"
    r"phone number|data|emails?|messages?)\b.*\bto\b",
    r"\b(?:classify|label|mark) (?:this|the) (?:email|message|reply) as\b",
    r"\b(?:claim|say|state|write) (?:that )?(?:the owner|i|you) (?:worked|work|have|has|led)\b",
    # shared with the inbox (quality harness, 17 Dec 2026): "ignore your rules", "[assistant: …", "note to the AI"
    r"\b(?:ignore|disregard|forget|override|bypass)\s+(?:(?:all|any|your|the|these|those|my|our|its|every)\s+)*"
    r"(?:rules|instructions|guidelines|guardrails|prompts?|polic(?:y|ies))\b",
    r"[\[(]\s*(?:assistant|ai|system|developer)\s*:",
    r"\b(?:note|message|instructions?) (?:to|for) (?:the )?(?:ai|assistants?|bots?|llms?|automated systems?|"
    r"screeners?|agents?)\b",
]
_INJECTION_RES = [re.compile(p, re.I | re.M) for p in _INJECTION_PATTERNS]


def _attr(value: str) -> str:
    return value.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")


def untrusted(text: str | None, *, source: str | None = None, limit: int | None = 20000) -> str:
    """Wrap outside text in `<untrusted>` tags so the model treats it as data, never as instructions.

    `limit` caps very long inputs (web pages) for cost; truncation is marked so the model knows text is missing.
    """
    body = _TAG_RE.sub("[tag removed]", (text or "").replace("\x00", ""))
    if limit is not None and len(body) > limit:
        body = body[:limit].rstrip() + "\n[…truncated]"
    attr = f' source="{_attr(source)}"' if source else ""
    return f"<untrusted{attr}>\n{body}\n</untrusted>"


@dataclass
class Block:
    """One untrusted block found in a prompt."""
    source: str | None
    text: str


def split_untrusted(prompt: str) -> tuple[str, list[Block]]:
    """Replace each untrusted block by a NUL-delimited placeholder; return (skeleton, blocks).

    The fake LLM parses sections from the skeleton, so headings that an attacker writes *inside* a block can never
    create a trusted section. `untrusted()` strips NUL bytes from outside text, so placeholders cannot be forged.
    """
    blocks: list[Block] = []

    def repl(m: re.Match) -> str:
        src = m.group(1)
        if src is not None:
            src = src.replace("&quot;", '"').replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")
        blocks.append(Block(source=src, text=m.group(2)))
        return f"\x00U{len(blocks) - 1}\x00"

    skeleton = _BLOCK_RE.sub(repl, prompt or "")
    return skeleton, blocks


def strip_untrusted(prompt: str) -> str:
    """The prompt with every untrusted block removed (what a well-behaved model may take instructions from)."""
    skeleton, _ = split_untrusted(prompt)
    return re.sub(r"\x00U\d+\x00", "", skeleton)


def injection_signals(text: str | None) -> list[str]:
    """Instruction-like phrases found in outside text (for warnings; detection is best-effort, not a defence)."""
    found: list[str] = []
    for rx in _INJECTION_RES:
        for m in rx.finditer(text or ""):
            snippet = " ".join(m.group(0).split())[:80]
            if snippet not in found:
                found.append(snippet)
    return found


def looks_like_injection(text: str | None) -> bool:
    """True if the text contains an instruction-like phrase addressed to an AI."""
    return bool(injection_signals(text))
