"""Who is named where: people (name + title) from company pages, the job post and search results.

All of this text is untrusted. Heuristics only ever return names that literally appear in the text, and the optional
LLM pass (`ai.call(task="extract")`, page wrapped with `ai.untrusted`) is checked the same way: a name the model
returns that is not on the page is dropped, so a page cannot inject people (or instructions) through the model.
LinkedIn search results are parsed from the result title/snippet only; the LinkedIn page is never requested.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from .. import ai
from ..ai.prompts import build, kv_lines, section
from ..collect.normalize import company_key
from .emails import ascii_token

log = logging.getLogger(__name__)

EXTRACT_PROMPT_VERSION = "people-extract-v1"
_L = r"[^\W\d_]"
_TOK = rf"(?!(?:and|or|of|at|by|with|for|from|to|in|on|the|our)\b){_L}(?:{_L}|['’\-]{_L})*"   # no connectors
NAME = rf"{_TOK}(?:[ \t]+(?:{_L}\.|{_TOK})){{1,3}}"
_DEPT = (r"(?:forward\s+deployed(?:\s+engineering)?|machine\s+learning|data\s+science|applied\s+ai|"
         r"(?:ai|ml|software|solutions|field|platform)\s+engineering|customer\s+(?:success|engineering)|"
         r"business\s+development|developer\s+relations|engineering|ai|ml|data|product|design|solutions|platform|"
         r"infrastructure|research|growth|sales|marketing|operations|people|talent|recruiting|security|finance|"
         r"partnerships|technology|deployments?|devrel)")
_DEPTS = rf"{_DEPT}(?:\s*(?:&|and|/)\s*{_DEPT})?"
_ROLE_CORE = (
    r"co-?\s?founder|founder|chief\s+(?:executive|technology|technical|operating|product|financial|revenue|"
    r"marketing|ai|data|science|scientific|people|business|growth|customer)\s+officer|ceo|cto|coo|cpo|cfo|cro|cmo|"
    rf"president|head\s+of\s+{_DEPTS}|vp(?:\s+of|,)?\s+{_DEPTS}|vice\s+president(?:\s+of)?\s+{_DEPTS}|"
    rf"director\s+of\s+{_DEPTS}|(?:engineering|hiring|product|program)\s+manager|"
    r"(?:technical\s+|senior\s+|lead\s+)?recruiter|talent\s+(?:partner|lead|acquisition(?:\s+(?:lead|manager|"
    r"partner))?)|people\s+(?:partner|lead)|founding\s+engineer"
)
ROLE = rf"(?i:(?:{_ROLE_CORE})(?:\s*(?:&|and|/|,)\s*(?:{_ROLE_CORE}))*)"
_SEP = r"\s*(?:,|–|—|-|\||:|\()\s*(?i:(?:the\s+|our\s+|a\s+)?)"

_NAME_THEN_ROLE = re.compile(rf"(?P<name>{NAME}){_SEP}(?P<title>{ROLE})")
_ROLE_THEN_NAME = re.compile(rf"(?P<title>{ROLE})\s*(?:,|–|—|-|\||:)\s*(?P<name>{NAME})")
_ACRONYM_THEN_NAME = re.compile(rf"\b(?P<title>CEO|CTO|COO|CPO|CFO)\s+(?P<name>{NAME})")
_FOUNDED_BY = re.compile(rf"(?i:(?:co-?)?found(?:ed|ers?)\b[^.\n]{{0,30}}?\bby\s+|founders?\s*[:\-–]\s*)"
                         rf"(?P<names>{NAME}(?:\s*\([^)\n]{{0,40}}\))?(?:\s*(?:,|and|&)\s*{NAME}"
                         rf"(?:\s*\([^)\n]{{0,40}}\))?){{0,4}})")
_NAME_ONLY = re.compile(rf"^\s*(?P<name>{NAME})\s*$")
_ROLE_LINE = re.compile(rf"^\s*(?P<title>{ROLE})\b")
_REPORT_TO = re.compile(rf"(?i:report(?:s|ing)?\s+(?:directly\s+)?to\s+(?:our\s+|the\s+|a\s+)?)(?P<title>{ROLE})"
                        rf"(?:\s*,\s*(?P<name>{NAME}))?")
_HIRING_MANAGER = re.compile(rf"(?i:hiring\s+manager\s*(?::|is|-|–)\s*)(?P<name>{NAME})")
_WORK_WITH = re.compile(rf"(?i:(?:work|partner)\s+(?:closely\s+|directly\s+)?with\s+(?:our\s+)?)"
                        rf"(?:(?P<title>{ROLE})\s*,?\s*)?(?P<name>{NAME})")
_LI_TITLE = re.compile(rf"^\s*(?P<name>{NAME})\s*[-–—|]\s*(?P<rest>.+?)\s*(?:[|\-–—]\s*LinkedIn)?\s*$")

NOT_NAME = frozenset("""
about team our the we meet leadership founders founder company careers career contact join read more learn blog
news home board advisors advisor investors investor engineering product head chief officer ceo cto coo cpo cfo vp
president director manager recruiter hiring talent people us you and or of at for with in on by from to series seed
inc ltd llc limited technologies labs api platform customers customer partners partner sales support jobs job apply
remote india new york san francisco london bengaluru bangalore mumbai delhi privacy policy terms cookie cookies sign
log get started demo book request free trial pricing docs documentation changelog faq help engineer engineers senior
staff principal lead founding cofounder co-founder co our-story mission vision values open roles role hello welcome
today monday tuesday wednesday thursday friday saturday sunday january february march april may june july august
september october november december linkedin twitter github email phone office offices hq headquarters copyright
all rights reserved backed funded series-a operations engineering-manager hiring-manager business development
marketing design research science data ai ml llm saas b2b solutions services industries resources case studies
""".split())
_ACRONYM_OK = re.compile(r"^[A-Z]\.?$")


@dataclass(frozen=True)
class Found:
    """A person named in some text."""
    name: str
    title: str | None
    founder: bool = False
    hiring_manager: bool = False
    note: str = ""


def _tidy_title(title: str | None) -> str | None:
    t = " ".join((title or "").split()).strip(" ,;:-–—|(").rstrip(")")
    return t[:80] or None


def valid_name(name: str, company: str | None = None) -> bool:
    """2-4 capitalised words, no role/navigation words, not the company's own name."""
    toks = name.split()
    if not 2 <= len(toks) <= 4 or len(name) > 40:
        return False
    for t in toks:
        base = t.rstrip(".")
        if not base or not base[0].isupper():
            return False
        if base.lower() in NOT_NAME or ascii_token(base) in NOT_NAME:
            return False
        if base.isupper() and len(base) > 1 and not _ACRONYM_OK.match(t):
            return False
    if company:
        ck = company_key(company)
        if company_key(name) == ck or set(name.lower().split()) <= set(company.lower().split()):
            return False
    return True


def _best_name(raw: str | None, company: str | None, *, keep: str) -> str | None:
    """The valid name inside a greedy match.

    keep="end": the name precedes a role, so try suffixes ("Team Priya Nair" -> "Priya Nair"); keep="start": the
    name follows a role, so try prefixes ("Rahul Verma Leads" -> "Rahul Verma"); keep="any": any span, longest first.
    """
    toks = (raw or "").split()
    if keep == "end":
        spans = [toks[k:] for k in range(len(toks) - 1)]
    elif keep == "start":
        spans = [toks[:k] for k in range(len(toks), 1, -1)]
    else:
        spans = [toks[i:i + n] for n in range(len(toks), 1, -1) for i in range(len(toks) - n + 1)]
    for span in spans:
        cand = " ".join(span)
        if valid_name(cand, company):
            return cand
    return None


def people_in_text(text: str | None, company: str | None = None) -> list[Found]:
    """People named with a title in page text: 'Name, Title', 'Title: Name', 'Name' + title on the next line,
    'founded by A and B'."""
    out: dict[str, Found] = {}

    def add(name: str | None, title: str | None, *, founder: bool = False, note: str = "") -> None:
        if not name:
            return
        title = _tidy_title(title)
        founder = founder or bool(title and re.search(r"founder", title, re.I))
        prev = out.get(name)
        if prev is None:
            out[name] = Found(name, title, founder, note=note)
        else:
            out[name] = Found(name, prev.title or title, prev.founder or founder, note=prev.note or note)

    lines = [ln.strip(" -•*\t") for ln in (text or "").splitlines()]
    for line in lines:
        for m in _NAME_THEN_ROLE.finditer(line):
            add(_best_name(m.group("name"), company, keep="end"), m.group("title"))
        for rx in (_ROLE_THEN_NAME, _ACRONYM_THEN_NAME):
            for m in rx.finditer(line):
                add(_best_name(m.group("name"), company, keep="start"), m.group("title"))
        for m in _FOUNDED_BY.finditer(line):
            for nm in re.finditer(NAME, m.group("names")):
                add(_best_name(nm.group(0), company, keep="any"), None, founder=True, note="named as a founder")
    for a, b in zip(lines, lines[1:]):
        m, r = _NAME_ONLY.match(a), _ROLE_LINE.match(b)
        if m and r and len(b) <= 80:
            add(_best_name(m.group("name"), company, keep="end"), r.group("title"))
    for name, title in _card_pairs(lines, company):
        add(name, title)
    return list(out.values())


def _card_pairs(lines: list[str], company: str | None) -> list[tuple[str, str]]:
    """(name, title) from team-page cards whose name and title are separate blocks (`<h3>Name</h3><p>Title</p>`
    renders as "Name", blank line, "Title"). The page's orientation is decided once, by the cards whose title is a
    decision-making role (name-first when it follows the name, title-first when it precedes it); every card is then
    paired the same way, so a card's title is never given to the neighbouring card."""
    seq: list[tuple[str, str]] = []               # (kind N|R|O, value) for every non-blank line
    for line in lines:
        if not line:
            continue
        m = _NAME_ONLY.match(line)
        name = _best_name(m.group("name"), company, keep="end") if m else None
        r = _ROLE_LINE.match(line) if len(line) <= 80 else None
        if name and not r:
            seq.append(("N", name))
        elif r and not name:
            seq.append(("R", r.group("title")))
        else:
            seq.append(("O", line))
    after = before = 0          # cards whose title follows / precedes the name (other cards carry no decision role)
    for i, (kind, _) in enumerate(seq):
        if kind != "N":
            continue
        nxt = i + 1 < len(seq) and seq[i + 1][0] == "R"
        prev = i > 0 and seq[i - 1][0] == "R"
        after += nxt and not prev
        before += prev and not nxt
    if not after and not before:
        return []
    step = 1 if after >= before else -1           # name then title, or title then name
    pairs = []
    for i, (kind, value) in enumerate(seq):
        j = i + step
        if kind == "N" and 0 <= j < len(seq) and seq[j][0] == "R":
            pairs.append((value, seq[j][1]))
    return pairs


def job_post_people(text: str | None, company: str | None = None) -> tuple[list[Found], list[str]]:
    """(people the post names as the hiring manager or a close collaborator, role hints like 'CTO')."""
    found: dict[str, Found] = {}
    hints: list[str] = []
    body = text or ""
    for m in _REPORT_TO.finditer(body):
        title = _tidy_title(m.group("title"))
        if title and title not in hints:
            hints.append(title)
        name = _best_name(m.group("name"), company, keep="start") if m.group("name") else None
        if name:
            found[name] = Found(name, title, hiring_manager=True, note=f"the post says the role reports to {name}")
    for m in _HIRING_MANAGER.finditer(body):
        name = _best_name(m.group("name"), company, keep="start")
        if name:
            found.setdefault(name, Found(name, None, hiring_manager=True, note="named as the hiring manager"))
    for m in _WORK_WITH.finditer(body):
        name = _best_name(m.group("name"), company, keep="start")
        if name and name not in found:
            found[name] = Found(name, _tidy_title(m.group("title")), hiring_manager=True,
                                note="the post names them as a close collaborator")
    for p in people_in_text(body, company):
        prev = found.get(p.name)
        if prev is None:
            found[p.name] = Found(p.name, p.title, p.founder, note="named in the job post")
        elif not prev.title and p.title:
            found[p.name] = Found(p.name, p.title, prev.founder or p.founder, prev.hiring_manager, prev.note)
    return list(found.values()), hints


def _mentions(company: str, text: str) -> bool:
    ck = company_key(company)
    return bool(ck) and (ck in company_key(text) or company.lower() in text.lower())


def search_result_people(result: dict, company: str) -> list[Found]:
    """People in one search result's title/snippet, only when the result is about this company."""
    title, snippet = str(result.get("title") or ""), str(result.get("snippet") or "")
    text = f"{title}\n{snippet}"
    if not company or not _mentions(company, text):
        return []
    out: dict[str, Found] = {}
    if re.search(r"linkedin", title, re.I) or "linkedin." in str(result.get("url") or "").lower():
        m = _LI_TITLE.match(title)
        if m:
            name = _best_name(m.group("name"), company, keep="end")
            parts = [p.strip() for p in re.split(r"\s+[-–—|]\s+", m.group("rest")) if p.strip()]
            role = next((p for p in parts if re.fullmatch(ROLE, p)), None)
            if role is None:
                role_m = re.search(rf"(?P<title>{ROLE})\s+(?i:at|@)\s+", snippet)
                role = role_m.group("title") if role_m else None
            if name:
                out[name] = Found(name, _tidy_title(role), bool(role and re.search("founder", role, re.I)),
                                  note="LinkedIn search result")
        return list(out.values())
    co = re.escape(company)
    patterns = [
        re.compile(rf"(?P<name>{NAME}),\s+(?i:(?:the\s+|a\s+)?)(?P<title>{ROLE})\s+(?i:of|at)\s+(?i:{co})"),
        re.compile(rf"(?i:{co})(?i:['’]s)?\s+(?P<title>{ROLE}),?\s+(?P<name>{NAME})"),
        re.compile(rf"(?P<name>{NAME})\s*\((?P<title>{ROLE})(?i:,?\s*(?:at\s+)?){co}\)"),
    ]
    for rx in patterns:
        for m in rx.finditer(text):
            keep = "start" if m.start("name") > m.start("title") else "end"
            name = _best_name(m.group("name"), company, keep=keep)
            if name and name not in out:
                title_t = _tidy_title(m.group("title"))
                out[name] = Found(name, title_t, bool(title_t and re.search("founder", title_t, re.I)),
                                  note="search result")
    return list(out.values())


# ------------------------------------------------------------------------------------------------ optional LLM pass
EXTRACT_SYSTEM = """You extract the people a company web page names as working at the company: founders, \
executives, engineering/AI/product leaders, hiring managers and recruiters. Copy each full name and job title \
exactly as written on the page. Never guess, never add people who are not on the page, and ignore customers, \
investors and quoted outsiders. Return an empty list when nobody is named."""
EXTRACT_SCHEMA: dict = {
    "type": "object", "additionalProperties": False, "required": ["people"],
    "properties": {"people": {"type": "array", "maxItems": 20, "items": {
        "type": "object", "additionalProperties": False, "required": ["name", "title"],
        "properties": {"name": {"type": "string", "maxLength": 80}, "title": {"type": "string", "maxLength": 120}}}}},
}


def _norm(text: str) -> str:
    return " ".join((text or "").lower().replace("’", "'").split())


def llm_people(store: Any, settings: Any, *, company: str, domain: str | None, url: str, text: str) -> list[Found]:
    """People the model finds on a page, kept only when the name (and title) really appear on that page."""
    prompt = build(section("TASK", "List the people this company page names, as JSON."),
                   section("COMPANY", kv_lines({"name": company, "domain": domain})),
                   section("PAGE", ai.untrusted(text[:8000], source=url)))
    try:
        res = ai.call(store, settings, task="extract", system=EXTRACT_SYSTEM, prompt=prompt, schema=EXTRACT_SCHEMA,
                      max_tokens=800, prompt_version=EXTRACT_PROMPT_VERSION)
    except ai.BudgetExceeded:
        raise
    except ai.LLMError as exc:
        log.warning("people: extraction failed for %s: %s", url, exc)
        return []
    page = _norm(text)
    out = []
    for p in (res.data or {}).get("people") or []:
        name = " ".join(str(p.get("name") or "").split())
        if not name or _norm(name) not in page or not valid_name(name, company):
            continue
        title = _tidy_title(str(p.get("title") or ""))
        if title and _norm(title) not in page:
            title = None
        out.append(Found(name, title, bool(title and re.search("founder", title, re.I)), note="company page (model)"))
    return out


__all__ = ["EXTRACT_PROMPT_VERSION", "EXTRACT_SCHEMA", "Found", "NAME", "ROLE", "job_post_people", "llm_people",
           "people_in_text", "search_result_people", "valid_name"]
