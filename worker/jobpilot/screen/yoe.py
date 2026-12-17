"""Minimum years of experience a posting asks for ("3+ years", "2-4 years", "at least five years").

Adapted from the market analysis. Most of the code rejects numbers that are not experience requirements:
company history ("founded 10 years ago", "for more than 25 years"), degrees ("4-year degree"), benefits and vesting.
When a post states several numbers ("8+ years overall, including 2+ with LLMs") the largest *required* one is the
real bar; "preferred" / "nice to have" numbers only count when nothing is required. Numbers joined by "or" /
"Alternatively" are alternative paths ("1-2 years with LLMs or 2-4 years of classic ML"): the easiest path is the bar.
A number "in lieu of a degree" is an alternative to the degree, not a bar for candidates who have one.
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

from ..collect.text import strip_boilerplate

_NUM_WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
              "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15}
_NUM = r"(\d{1,2}(?:\.\d)?|zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen)"
RE_YOE = re.compile(
    _NUM + r"(?:\s*\(\s*\d{1,2}\s*\))?\s*(?:\+|plus|\s*-\s*plus)?\s*"
           r"(?:(?:-|–|—|to)\s*" + _NUM + r"(?:\s*\(\s*\d{1,2}\s*\))?\s*\+?\s*)?"
           r"(?:\s*or\s*(?:more|greater|above))?\s*(?:years?|yrs?|yoe)\b", re.I)
_AFTER_OK = re.compile(
    r"^[^.\n;]{0,90}?\b(experience|experienced|exp\b|background|track record|professional|industry|hands[- ]on|"
    r"working|worked|work\b|building|built|shipping|shipped|developing|writing|coding|programming|engineering|"
    r"designing|deploying|leading|managing|selling|consulting|in (a |an |the )?(software|engineering|technical|"
    r"customer|ml|ai|data|product|consulting|startup|production|professional|relevant|similar|related|backend|"
    r"full|front|sales|solutions|devops|infrastructure|cloud|security|machine|deep|applied|forward|pre-?sales|"
    r"enterprise|saas|b2b|python|tech|high|fast|roles?|positions?)|of (software|engineering|coding|programming|"
    r"relevant|related|professional|industry|technical|hands|full|post|work|experience|applied|production|ml|"
    r"machine|ai|deep|customer|backend|data|building|python|enterprise|saas))", re.I)
_AFTER_PREP = re.compile(r"^\s*(of|in|as|with|at|building|working|leading|doing|on|across|spent)\b", re.I)
_BEFORE_OK = re.compile(r"(experience|at least|minimum( of)?|min\.?|over|more than|requires?|with|having|have|"
                        r"possess|bring|plus)\s*[:(]?\s*$", re.I)
_BAD = re.compile(r"\b(ago|founded|old|history|runway|anniversary|vest\w*|cliff|horizon|next|past|last|within|every|"
                  r"consecutive|in a row|of age|warranty|olds?|since|journey|decades?|lifetime|tenure|"
                  r"multi-?year|per year|a year|each year|annually|years later|for years)\b", re.I)
_BAD_AFTER = re.compile(r"^\W{0,3}(of\s+)?(college|university|undergrad\w*|school|degree|study|studies|coursework|"
                        r"post-?secondary|education)\b", re.I)
_HISTORY = re.compile(r"\b(spent|for (more than|over|nearly|almost)|over the|has been|have been|nearly|almost|"
                      r"brings together|founded|since)\b", re.I)
_EXP_WORD = re.compile(r"\bexperience[ds]?\b|\bexp\b|\bbackground\b|\btrack record\b|\byoe\b|\byou have\b|"
                       r"\byou've\b|\byou bring\b|\bsomeone with\b|\bcandidates? (with|who)\b|\brequired\b|"
                       r"\brequires?\b|\bminimum\b|\bat least\b|\blooking for\b|\bqualifications?\b|\bideally\b|"
                       r"\bpreferred\b|\b(we|you)\s+(will\s+|'ll\s+)?need\b|\bmust\s+(have|bring)\b", re.I)
_PREF_HEAD = re.compile(r"prefer|nice[- ]to[- ]have|bonus|\bplus\b|ideal(ly)?\b|desired|desirable|good to have|"
                        r"extra credit|stand out|would be great|even better|you might also|may also have|"
                        r"great to have|added advantage|strong candidates may|also be great", re.I)
_REQ_HEAD = re.compile(r"require|minimum|basic qualif|must[- ]have|qualifications|what you('ll)? (need|bring)|"
                       r"what we('re)? look(ing)? for|who you are|about you|you have|you may be a good fit|"
                       r"you might thrive|you are|what you bring|skills|experience", re.I)
_IN_LIEU = re.compile(r"\bin\s+lieu\s+of\b|\binstead\s+of\s+(a\s+)?degree\b|\bwithout\s+a\s+degree\b|"
                      r"\bin\s+place\s+of\s+(a\s+)?degree\b", re.I)
_CONNECTOR = re.compile(r"\b(or|alternatively|and|with|including|plus)\b", re.I)
_PREF_INLINE = re.compile(r"\bpreferred\b|\ba plus\b|\bis a plus\b|\bplus\b|nice[- ]to[- ]have|\bbonus\b|\bideally\b|"
                          r"\bdesired\b|\bdesirable\b|\badvantage(ous)?\b|good to have|would be great", re.I)


@dataclass(frozen=True)
class YoeMention:
    low: float
    high: float | None
    preferred: bool
    snippet: str
    in_lieu: bool = False      # "OR 4+ years ... in lieu of a degree": an alternative to the degree, not a bar
    group: int = 0             # mentions joined by "or" / "Alternatively" share a group: any one of them is enough


def _number(s: str | None) -> float | None:
    if s is None:
        return None
    s = s.lower()
    return float(_NUM_WORDS[s]) if s in _NUM_WORDS else float(s)


def _line_contexts(text: str) -> Iterator[tuple[str, bool]]:
    """(line, inside a 'preferred / nice to have' section)."""
    preferred = False
    for ln in text.split("\n"):
        is_heading = (len(ln) <= 90 and not ln.startswith("•") and not re.search(r"[.;]$", ln)
                      and (ln.endswith(":") or len(ln.split()) <= 8))
        if is_heading:
            if _PREF_HEAD.search(ln):
                preferred = True
            elif _REQ_HEAD.search(ln) or len(ln.split()) <= 6:
                preferred = False
        yield ln, preferred


def _clause(ln: str, start: int, end: int) -> str:
    cut = max(ln.rfind(",", 0, start), ln.rfind(";", 0, start), ln.rfind(". ", 0, start))
    ends = [x for x in (ln.find(",", end), ln.find(";", end), ln.find(". ", end)) if x != -1]
    return ln[cut + 1: min(ends) if ends else len(ln)]


def _sentence(ln: str, start: int, end: int) -> str:
    s = ln.rfind(". ", 0, start)
    e = ln.find(". ", end)
    return ln[s + 1: e if e != -1 else len(ln)]


def _near(ln: str, m: re.Match[str]) -> str:
    """Up to 30 characters before and 25 after the match, cut at the clause ("4+ years in insurtech, available within
    30 days": the "within" belongs to another statement)."""
    lo, hi = max(0, m.start() - 30), m.end() + 25
    cuts = [ln.rfind(sep, lo, m.start()) for sep in (",", ";", ". ")]
    if max(cuts) >= 0:
        lo = max(cuts) + 1
    ends = [x for x in (ln.find(sep, m.end(), hi) for sep in (",", ";", ". ")) if x != -1]
    return ln[lo: min(ends) if ends else hi]


def _alternative_of_previous(between: str) -> bool:
    """Is a mention an alternative to the previous one on its line? The last connector between them decides:
    "2+ years as X or 3+ years as Y" (or) vs "8+ years, including 2+ with LLMs" (including)."""
    if ". " in between:      # a new sentence continues the alternatives only when it opens with "Or" / "Alternatively"
        between = between.rsplit(". ", 1)[-1]
        if not re.match(r"\W*(or|alternatively)\b", between, re.I):
            return False
    words = [w.lower() for w in _CONNECTOR.findall(between)]
    return bool(words) and words[-1] in ("or", "alternatively")


def _is_requirement(ln: str, m: re.Match[str]) -> bool:
    after = ln[m.end(): m.end() + 100]
    before = ln[max(0, m.start() - 40): m.start()]
    near = _near(ln, m)
    if _BAD.search(near) or _BAD_AFTER.search(ln[m.end(): m.end() + 40]):
        return False
    if not (_AFTER_OK.search(after) or _BEFORE_OK.search(before) or _AFTER_PREP.search(after)):
        return False
    clause = _clause(ln, m.start(), m.end())
    if _HISTORY.search(ln[max(0, m.start() - 35): m.start()]) and not _EXP_WORD.search(clause):
        return False          # company-history prose ("spent 18 years at Google")
    # a line or sentence that opens with "3+ years ..." lists a requirement even without a bullet (HN posts)
    opens = ln[: m.start()].strip() == "" or ln[: m.start()].rstrip().endswith((".", ":", "|"))
    listed = opens and bool(re.search(r"\+|plus|\d\s*(-|–|to)\s*\d", m.group(0), re.I))
    return ln.startswith("•") or listed or bool(_EXP_WORD.search(_sentence(ln, m.start(), m.end())))


def yoe_mentions(text: str) -> list[YoeMention]:
    """Every experience requirement found in the text."""
    out: list[YoeMention] = []
    group = 0
    for ln, pref_section in _line_contexts(strip_boilerplate(text or "")):
        prev_end: int | None = None
        for m in RE_YOE.finditer(ln):
            low, high = _number(m.group(1)), _number(m.group(2))
            if low is None or low > 25 or (high is not None and high > 30):
                continue
            if not _is_requirement(ln, m):
                continue
            if prev_end is None or not _alternative_of_previous(ln[prev_end: m.start()]):
                group += 1
            prev_end = m.end()
            clause = _clause(ln, m.start(), m.end())
            preferred = pref_section or bool(_PREF_INLINE.search(clause))
            in_lieu = bool(_IN_LIEU.search(ln[m.start(): m.end() + 120].split(". ")[0]))   # rest of its sentence
            out.append(YoeMention(low, high, preferred, ln[max(0, m.start() - 60): m.end() + 80], in_lieu, group))
    return out


def parse_yoe_min(text: str | None) -> float | None:
    """The binding minimum: largest required number, else largest preferred one, else None.

    Alternatives ("... or ...") count once, with their easiest path; "in lieu of a degree" numbers are ignored."""
    mentions = [x for x in yoe_mentions(text or "") if not x.in_lieu]
    if not mentions:
        return None
    pool = [x for x in mentions if not x.preferred] or mentions
    paths: dict[int, float] = {}
    for x in pool:
        paths[x.group] = min(paths.get(x.group, x.low), x.low)
    return max(paths.values())
