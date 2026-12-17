"""Plain-text helpers shared by the collectors and the screener.

Job boards return HTML (Greenhouse even escapes it twice). Everything downstream (family classification,
eligibility, YOE parsing, LLM prompts) works on plain text, so we convert once at collection time and store text in
`jobs.description`. Adapted from the market-analysis scripts, where this converter was checked against ~6,000 posts.
"""
from __future__ import annotations

import html
import re

_BLOCK = re.compile(r"(?i)</?(p|div|li|ul|ol|h[1-6]|tr|table|section|blockquote|header|footer)\b[^>]*>")
_SCRIPT = re.compile(r"(?is)<(script|style)[^>]*>.*?</\1>")
_BR = re.compile(r"(?i)<br\s*/?>")
_LI = re.compile(r"(?i)<li\b[^>]*>")
_TAG = re.compile(r"(?s)<[^>]+>")
_SPACES = re.compile(r"[ \t\r\f\v]+")
_QUOTES = {"\xa0": " ", "​": "", "’": "'", "‘": "'", "“": '"', "”": '"'}


def html_to_text(markup: str | None) -> str:
    """Convert job-post HTML to readable plain text: one paragraph or bullet ("• ...") per line."""
    if not markup:
        return ""
    h = _SCRIPT.sub(" ", markup)
    h = _BR.sub("\n", h)
    h = _LI.sub("\n• ", h)
    h = _BLOCK.sub("\n", h)
    h = _TAG.sub(" ", h)
    h = html.unescape(h)
    if "&#" in h or "&amp;" in h:          # double-escaped boards
        h = html.unescape(h)
    for bad, good in _QUOTES.items():
        h = h.replace(bad, good)
    return _join_lines(h.split("\n"))


def _join_lines(raw_lines: list[str]) -> str:
    """Collapse whitespace, drop empty lines, and re-attach bullets that <li><p>text</p></li> split off."""
    lines: list[str] = []
    pending_bullet = False
    for ln in raw_lines:
        ln = _SPACES.sub(" ", ln).strip()
        if not ln:
            continue
        if ln == "•":
            pending_bullet = True
            continue
        if pending_bullet and not ln.startswith("•"):
            ln = "• " + ln
        pending_bullet = False
        lines.append(ln)
    return "\n".join(lines)


# Legal / benefits boilerplate. Phrase rules (YOE, skills, AI-term density) skip these lines so that "401(k)" or
# "equal opportunity employer" text cannot trigger them. Eligibility does NOT use this filter: visa and work-permit
# lines matter there.
_BOILER = re.compile(
    r"equal (employment )?opportunit|equal-opportunit|\beeo\b|affirmative action|reasonable accommodation|"
    r"accommodations? (for|during|in) (the |your )?(application|interview|hiring|recruit)|"
    r"protected veteran|veteran status|sexual orientation|gender identity|national origin|genetic information|"
    r"marital status|without regard to|e-verify|background check|criminal (histor|record|background)|fair chance|"
    r"arrest (and|or) conviction|privacy (notice|policy|statement)|applicant privacy|candidate privacy|"
    r"personal (data|information) (we|will|is|may|that)|recruitment (fraud|scam)|fraudulent|phishing|"
    r"pay transparency|salary (range|band)s?|base (salary|pay|compensation)|compensation (range|package|philosophy)|"
    r"total (rewards|compensation)|\bote\b|on[- ]target earnings|equity (grant|package|award)s?|stock options|"
    r"401\(?k\)?|health(care)? (insurance|benefits)|medical, dental|\bdental\b|vision insurance|paid time off|"
    r"parental leave|wellness (stipend|benefit)|commuter|learning (stipend|budget)|visa sponsorship|"
    r"sponsor(ing)? visas|immigration|relocation (assistance|support|package)|unlimited (pto|vacation)|"
    r"benefits? (include|package|offered)|use of ai (tools )?(in|during) (the |our )?(hiring|application|interview)|"
    r"candidates'? (use of )?ai|ai (tools )?(usage|use) (in|during) (the |our )?(application|interview|hiring)",
    re.I)


def strip_boilerplate(text: str) -> str:
    """Drop EEO / benefits / privacy lines (see `_BOILER`)."""
    return "\n".join(ln for ln in (text or "").split("\n") if not _BOILER.search(ln))


def one_line(text: str | None, limit: int = 160) -> str:
    """Whitespace-collapsed, length-capped text for reasons, logs and digests."""
    s = re.sub(r"\s+", " ", text or "").strip()
    return s if len(s) <= limit else s[: limit - 1].rstrip() + "…"
