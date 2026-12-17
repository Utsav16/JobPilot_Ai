"""Answer each form field from the owner's data only (constitution §5.3, CONTRACTS §15).

Sources, in order:
1. `answers.yaml: custom` — the owner's own answer to that exact question;
2. a canonical key (`classify`) answered from answers.yaml or facts.yaml: contact details, links, work
   authorization, sponsorship, relocation, notice period, start date, salary (only when the form requires it),
   current company/title, education, how-did-you-hear, EEO questions (default "Decline to answer"), consent boxes
   (listed for the owner's review), the tailored resume PDF;
3. required open questions (and a cover letter, only when the form requires one): `task="answer"`, cited facts,
   checked like outreach (see `apply.checks`), one rewrite with the checker's feedback;
4. nothing: an optional unknown field stays empty; a required one is marked `needs_human` with the reason.

Offline runs (a synthetic form, see `forms.offline_form`) answer open questions without a model: the most relevant
fact's own text ("I shipped …"), checked the same way; the resume upload may then be the HTML version.

Work authorization is never inferred beyond the data: "authorized in <the owner's country>" is yes, the US/EU
answer follows `requires_sponsorship`, any other country goes to the owner. ID numbers, bank details and birth dates
are never filled in.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

from .. import ai, rag
from ..ai.textutil import iter_unique, lower_first, short
from ..rag.profile import Fact, Profile
from .answers import Answers
from .checks import check_answer, feedback
from .fields import CHOICE_TYPES, EEO_KEYS, classify, match_option, other_option
from .prompts import (ANSWER_PROMPT_VERSION, ANSWER_SCHEMA, ANSWER_SYSTEM, COVER_LETTER_SYSTEM, COVER_LETTER_WORDS,
                      MAX_WORDS, answer_prompt)

log = logging.getLogger(__name__)

_COUNTRIES: list[tuple[str, str]] = [
    (r"\bindia\b|\bindian\b", "IN"), (r"united states|\bu\.?s\.?a?\b|\bamerica\b", "US"),
    (r"european union|\beu\b|\beurope\b|\beea\b", "EU"), (r"united kingdom|\buk\b|britain|england", "UK"),
    (r"\bcanada\b", "CA"), (r"\bsingapore\b", "SG"), (r"\baustralia\b", "AU"), (r"\bgermany\b", "DE"),
    (r"\bnetherlands\b", "NL"), (r"\bfrance\b", "FR"), (r"\bireland\b", "IE"), (r"\buae\b|united arab emirates|dubai",
                                                                               "AE"),
    (r"\bjapan\b", "JP"), (r"\bspain\b", "ES"), (r"\bpoland\b", "PL"), (r"\bportugal\b", "PT"),
]
_EU_MEMBERS = {"DE", "NL", "FR", "IE", "ES", "PL", "PT"}
_SENSITIVE = {"date_of_birth": "a date of birth", "government_id": "an ID or tax number",
              "bank_details": "bank details"}


def country_code(text: str | None) -> str | None:
    """The first country named in `text` (IN, US, EU, UK, ...), or None."""
    low = (text or "").lower()
    hits = [(m.start(), code) for rx, code in _COUNTRIES for m in [re.search(rx, low)] if m]
    return min(hits)[1] if hits else None


def yes_no(value: bool) -> str:
    return "Yes" if value else "No"


def _range_pick(n: float, options: list[str]) -> str | None:
    """The option whose numeric range contains n ('30-60 days', 'Less than 30 days', '90+ days', 'Immediately')."""
    for opt in options:
        low = opt.lower().replace("–", "-").replace("—", "-")
        nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", low)]
        if not nums:
            if n == 0 and re.search(r"immediate|right away|now", low):
                return opt
            continue
        if re.search(r"less than|under|below|up to|<", low):
            if n < nums[0] or (re.search(r"up to", low) and n <= nums[0]):
                return opt
        elif re.search(r"more than|over|above|\+|or more|>", low):
            if n > nums[0] or (re.search(r"\+|or more", low) and n >= nums[0]):
                return opt
        elif len(nums) >= 2 and nums[0] <= n <= nums[1]:
            return opt
        elif len(nums) == 1 and n == nums[0]:
            return opt
    return None


@dataclass
class Answer:
    """One canonical answer: the value to type/choose and where it came from."""
    value: Any
    source: str
    fact_ids: list[str] = field(default_factory=list)
    review: str | None = None


@dataclass
class AnswerContext:
    """Everything answers may draw on for one job."""
    store: Any
    settings: Any
    job: dict[str, Any]
    company: dict[str, Any]
    answers: Answers
    profile: Profile
    brief: dict[str, Any] | None = None
    resume: dict[str, Any] | None = None
    files_dir: Path | None = None
    llm_calls: int = 0
    offline: bool = False            # the form is the offline synthetic one: no model, HTML resume allowed

    @cached_property
    def corpora(self) -> dict[str, str]:
        return {f.id: f.corpus for f in self.profile.usable()}

    @cached_property
    def owner_country(self) -> str | None:
        return country_code(self.answers.contact.country) or country_code(str(self.profile.person.get("location")))

    @cached_property
    def job_country(self) -> str | None:
        return country_code(self.job.get("location_text"))

    @cached_property
    def sources(self) -> list[str]:
        urls = [u for u in (self.brief or {}).get("sources") or [] if isinstance(u, str)]
        if self.job.get("url"):
            urls.append(self.job["url"])
        return iter_unique(u for u in urls if u)

    @cached_property
    def owner_links(self) -> list[str]:
        links = [v for v in (self.answers.links.model_dump() or {}).values() if isinstance(v, str) and v]
        return iter_unique(links + list(self.profile.links.values()))

    @cached_property
    def entities(self) -> list[str]:
        return [x for x in (self.company.get("name"), self.job.get("title"), self.profile.name) if x]

    def canonical(self) -> dict[str, Any]:
        """The owner's standard answers shown to the answer writer (no phone or email: it does not need them)."""
        a, w = self.answers, self.answers.work
        loc = ", ".join(x for x in (a.contact.city, a.contact.country) if x)
        return {"location": loc or self.profile.person.get("location"), "work_authorization": w.authorization,
                "requires_visa_sponsorship_for_us_eu": None if w.requires_sponsorship is None
                else yes_no(w.requires_sponsorship),
                "willing_to_relocate": None if w.willing_to_relocate is None else yes_no(w.willing_to_relocate),
                "open_to_remote": None if w.remote_ok is None else yes_no(w.remote_ok),
                "notice_period_days": w.notice_period_days, "earliest_start": w.earliest_start,
                "years_experience": w.years_experience, "current_title": w.current_title}

    def number_text(self, question: str) -> str:
        brief = self.brief or {}
        parts = [question, " ".join(str(v) for v in self.canonical().values() if v is not None),
                 str(brief.get("summary") or ""), str(brief.get("product") or "")]
        return " ".join(parts)

    def brief_text(self) -> str:
        brief = self.brief or {}
        lines = [str(brief.get("summary") or ""), str(brief.get("product") or "")]
        for p in brief.get("problems") or []:
            if isinstance(p, dict) and p.get("problem"):
                lines.append(f"- {p['problem']} ({p.get('evidence_url') or ''})")
        for r in brief.get("recent") or []:
            if isinstance(r, dict) and r.get("title"):
                lines.append(f"- {r['title']} ({r.get('url') or ''})")
        return "\n".join(x for x in lines if x.strip())


# ------------------------------------------------------------------------------------------- canonical keys
def _current_role(profile: Profile) -> Fact | None:
    roles = [f for f in profile.usable(("fact",)) if f.org]

    def end(f: Fact) -> tuple[int, int]:
        tail = (f.period or "").split("..")[-1].strip().lower()
        if tail == "present":
            return (9999, 12)
        m = re.match(r"(\d{4})(?:-(\d{1,2}))?", tail)
        return (int(m.group(1)), int(m.group(2) or 0)) if m else (0, 0)

    return max(roles, key=end) if roles else None


def _choice(value: Any, f: dict[str, Any]) -> Any:
    """Fit a canonical value to the field type (option text, bool for a checkbox); None when it does not fit."""
    ftype = f.get("type")
    if ftype in CHOICE_TYPES:
        opt = match_option(value, f.get("options") or [])
        if opt is None:
            return None
        return [opt] if ftype in ("multiselect", "checkbox_group") else opt
    if ftype == "checkbox":
        return value if isinstance(value, bool) else str(value).strip().lower() in ("yes", "true")
    if isinstance(value, bool):
        return yes_no(value)
    return value


def _authorized(ctx: AnswerContext, label: str) -> bool | None:
    where = country_code(label) or ctx.job_country
    if where is None:
        return None
    if where == ctx.owner_country:
        return True
    if where in ("US", "EU") or where in _EU_MEMBERS:
        sponsorship = ctx.answers.work.requires_sponsorship
        return None if sponsorship is None else not sponsorship
    return None


def _salary(ctx: AnswerContext, f: dict[str, Any]) -> Answer | None:
    comp = ctx.answers.compensation
    label = f.get("label") or ""
    low = label.lower()
    if re.search(r"usd|\$|us dollars|dollar", low):
        currency = "usd"
    elif re.search(r"inr|₹|lpa|lakh|rupee|\bctc\b", low):
        currency = "inr"
    else:
        currency = "inr" if (ctx.job_country or ctx.owner_country) == "IN" else "usd"
    if f.get("type") == "number":
        if currency == "inr" and comp.expected_inr_lpa is not None:
            lpa = re.search(r"lpa|lakh", low)
            value = comp.expected_inr_lpa if lpa else comp.expected_inr_lpa * 100000
            return Answer(round(value, 2), "answers.yaml:compensation.expected_inr_lpa")
        if currency == "usd" and comp.expected_usd_year is not None:
            return Answer(round(comp.expected_usd_year), "answers.yaml:compensation.expected_usd_year")
        return None
    if currency == "inr" and comp.expected_inr_lpa is not None:
        return Answer(f"{comp.expected_inr_lpa:g} LPA", "answers.yaml:compensation.expected_inr_lpa")
    if currency == "usd" and comp.expected_usd_year is not None:
        return Answer(f"USD {comp.expected_usd_year:,.0f} per year", "answers.yaml:compensation.expected_usd_year")
    if comp.answer_style and f.get("type") in ("text", "textarea"):
        return Answer(comp.answer_style, "answers.yaml:compensation.answer_style")
    return None


def canonical_answer(ctx: AnswerContext, key: str, f: dict[str, Any]) -> Answer | None:
    """The owner's answer for a canonical key, or None when answers.yaml/facts have none."""
    a, c, w, links = ctx.answers, ctx.answers.contact, ctx.answers.work, ctx.answers.links
    label = f.get("label") or ""
    simple: dict[str, tuple[Any, str]] = {
        "first_name": (c.first_name, "contact.first_name"), "last_name": (c.last_name, "contact.last_name"),
        "full_name": (a.full_name or None, "contact.first_name+last_name"),
        "preferred_name": (c.preferred_name or c.first_name, "contact.preferred_name"),
        "email": (c.email, "contact.email"), "phone": (c.phone, "contact.phone"), "city": (c.city, "contact.city"),
        "country": (c.country, "contact.country"),
        "location": (", ".join(x for x in (c.city, c.country) if x) or None, "contact.city+country"),
        "linkedin": (links.linkedin, "links.linkedin"), "github": (links.github, "links.github"),
        "portfolio": (links.portfolio, "links.portfolio"), "twitter": (links.twitter, "links.twitter"),
        "other_link": (links.other, "links.other"), "current_title": (w.current_title, "work.current_title"),
        "school": (a.education.school, "education.school"), "degree": (a.education.degree, "education.degree"),
        "graduation_year": (a.education.graduation_year, "education.graduation_year"),
    }
    if key in simple:
        value, where = simple[key]
        if value in (None, ""):
            return None
        return Answer(value, f"answers.yaml:{where}")
    if key == "work_authorization":
        if f.get("type") in ("text", "textarea") and not re.search(r"\?\s*$", label):
            return Answer(w.authorization, "answers.yaml:work.authorization") if w.authorization else None
        ok = _authorized(ctx, label)
        return None if ok is None else Answer(ok, "answers.yaml:work.requires_sponsorship+contact.country")
    if key == "sponsorship":
        where = country_code(label) or ctx.job_country
        if where is not None and where == ctx.owner_country:
            return Answer(False, "answers.yaml:contact.country")
        if where not in (None, "US", "EU") and where not in _EU_MEMBERS:
            return None
        return None if w.requires_sponsorship is None else Answer(w.requires_sponsorship,
                                                                  "answers.yaml:work.requires_sponsorship")
    if key == "relocation":
        return None if w.willing_to_relocate is None else Answer(w.willing_to_relocate,
                                                                 "answers.yaml:work.willing_to_relocate")
    if key == "remote":
        return None if w.remote_ok is None else Answer(w.remote_ok, "answers.yaml:work.remote_ok")
    if key == "notice_period":
        n = w.notice_period_days
        if n is None:
            return None
        if f.get("type") == "number":
            return Answer(n, "answers.yaml:work.notice_period_days")
        if f.get("type") in CHOICE_TYPES:
            opt = _range_pick(n, f.get("options") or []) or match_option(f"{n} days", f.get("options") or [])
            return Answer(opt, "answers.yaml:work.notice_period_days") if opt else None
        return Answer(f"{n} days", "answers.yaml:work.notice_period_days")
    if key == "start_date":
        if w.earliest_start:
            return Answer(w.earliest_start, "answers.yaml:work.earliest_start")
        if w.notice_period_days is not None and f.get("type") in ("text", "textarea"):
            return Answer(f"After my {w.notice_period_days}-day notice period", "answers.yaml:work.notice_period_days")
        return None
    if key == "salary":
        return _salary(ctx, f)
    if key == "years_experience":
        years = w.years_experience if w.years_experience is not None else ctx.profile.person.get("years_experience")
        if years is None:
            return None
        if f.get("type") in CHOICE_TYPES:
            opt = match_option(f"{float(years):g}", f.get("options") or []) or _range_pick(float(years),
                                                                                           f.get("options") or [])
            return Answer(opt, "answers.yaml:work.years_experience") if opt else None   # exact option, else range
        return Answer(float(years) if f.get("type") == "number" else f"{float(years):g}",
                      "answers.yaml:work.years_experience")
    if key == "current_company":
        if w.current_company:
            return Answer(w.current_company, "answers.yaml:work.current_company")
        role = _current_role(ctx.profile)
        return Answer(role.org, f"facts:{role.id}", [role.id]) if role and role.org else None
    if key == "how_did_you_hear":
        if not a.how_did_you_hear:
            return None
        if f.get("type") in CHOICE_TYPES:
            opt = match_option(a.how_did_you_hear, f.get("options") or []) or other_option(f.get("options") or [])
            return Answer(opt, "answers.yaml:how_did_you_hear") if opt else None
        return Answer(a.how_did_you_hear, "answers.yaml:how_did_you_hear")
    if key in EEO_KEYS:
        specific = getattr(a.eeo, key.removeprefix("eeo_"), None)
        return Answer(specific or a.eeo.default, f"answers.yaml:eeo.{key.removeprefix('eeo_') if specific else 'default'}")
    if key == "consent":
        return Answer(True, "consent", review=f"You agree to: {short(label, 160)}")
    if key == "resume":
        if f.get("type") != "file":
            return None
        rv = ctx.resume or {}
        path = rv.get("pdf_path")
        if not (path and Path(path).is_file()) and ctx.offline:
            path = rv.get("html_path")        # offline demo without Edge/Chrome: FakeBrowser takes any file
        if path and Path(path).is_file():
            return Answer(str(path), f"resume_versions:{rv.get('id')}", list(rv.get("fact_ids") or []))
        return None
    return None


# ------------------------------------------------------------------------------------------- the answer writer
def _max_words(label: str, cover_letter: bool) -> int:
    m = re.search(r"(\d{2,4})\s*words", label or "", re.I)
    if m:
        return max(20, min(int(m.group(1)), 600))
    return COVER_LETTER_WORDS if cover_letter else MAX_WORDS


def ai_answer(ctx: AnswerContext, f: dict[str, Any], *, cover_letter: bool = False) -> dict[str, Any]:
    """`task="answer"` for one question, checked; {"answer"|None, "fact_ids", "claims", "checks", "reason"}."""
    question = f.get("label") or f.get("name") or ""
    job = ctx.job
    query = f"{question}\n{job.get('title') or ''}\n{(job.get('description') or '')[:1000]}"
    facts = rag.relevant_facts(ctx.store, ctx.settings, ctx.profile, query, k=5)
    extra = [x for x in ctx.profile.usable(("person", "skills", "education")) if x not in facts]
    lines = [x.prompt_line() for x in facts + extra]
    max_words = _max_words(question, cover_letter)
    notes: list[str] = []
    data: dict[str, Any] = {}
    checks: dict[str, Any] = {}
    for _attempt in range(2):
        prompt = answer_prompt(question=question, field_type=f.get("type") or "text", options=f.get("options") or [],
                               required=bool(f.get("required")), company=ctx.company, job=job, fact_lines=lines,
                               canonical=ctx.canonical(), sources=ctx.sources, brief_text=ctx.brief_text(),
                               max_words=max_words, feedback=notes)
        try:
            ctx.llm_calls += 1
            res = ai.call(ctx.store, ctx.settings, task="answer",
                          system=COVER_LETTER_SYSTEM if cover_letter else ANSWER_SYSTEM, prompt=prompt,
                          schema=ANSWER_SCHEMA, max_tokens=1000, prompt_version=ANSWER_PROMPT_VERSION)
        except ai.LLMError as exc:
            return {"answer": None, "fact_ids": [], "claims": [], "checks": {"ok": False, "error": short(str(exc), 200)},
                    "reason": "the answer writer failed; answer this yourself"}
        data = res.data or {}
        checks = check_answer(ctx.store, ctx.settings, data=data, question=question, field=f, corpora=ctx.corpora,
                              allowed_urls=ctx.sources + ctx.owner_links,
                              allowed_emails=[ctx.answers.contact.email or "", ctx.profile.email],
                              number_text=ctx.number_text(question), entities=ctx.entities, max_words=max_words)
        if checks.get("ok") or checks.get("needs_human"):
            break
        notes = feedback(checks)
    claims = [c for c in data.get("claims") or [] if isinstance(c, dict)]
    fact_ids = iter_unique(str(c["fact_id"]) for c in claims if c.get("about") == "me" and c.get("fact_id"))
    if not checks.get("ok"):
        reason = checks.get("reason") or "the drafted answer failed the truth checks"
        return {"answer": None, "fact_ids": fact_ids, "claims": claims, "checks": checks, "reason": reason}
    answer: Any = str(data.get("answer") or "").strip()
    if f.get("type") in CHOICE_TYPES:
        answer = _choice(answer, f)
    return {"answer": answer, "fact_ids": fact_ids, "claims": claims, "checks": checks, "reason": None}


_WHY = re.compile(r"\bwhy\b|interest|motivat|excite|\bjoin", re.I)
_PROJECT = re.compile(r"project|proud|example|experience|tell us about|describe|walk us through", re.I)


def offline_answer(ctx: AnswerContext, f: dict[str, Any], *, cover_letter: bool = False) -> dict[str, Any]:
    """Offline (synthetic form, no model): the most relevant facts' own text as the answer, checked like any answer.
    Only 'why us', project/experience questions and cover letters are answered this way; others go to the owner."""
    question = f.get("label") or f.get("name") or ""
    if f.get("type") in CHOICE_TYPES or not (cover_letter or _WHY.search(question) or _PROJECT.search(question)):
        return {"answer": None, "fact_ids": [], "claims": [], "checks": {"ok": False},
                "reason": "offline run: no fact-based answer for this question; answer it yourself"}
    job = ctx.job
    query = f"{question}\n{job.get('title') or ''}\n{(job.get('description') or '')[:1000]}"
    facts = rag.relevant_facts(ctx.store, ctx.settings, ctx.profile, query, k=2 if cover_letter else 1,
                               kinds=("fact", "project"))
    if not facts:
        return {"answer": None, "fact_ids": [], "claims": [], "checks": {"ok": False},
                "reason": "no fact in facts.yaml fits this question"}

    def sentence(fact: Fact) -> str:
        return "I " + lower_first(" ".join(fact.text.split()).rstrip("."))

    company = ctx.company.get("name") or "your team"
    role = job.get("title") or "this role"
    if cover_letter:
        name = ctx.answers.contact.preferred_name or ctx.answers.contact.first_name or ctx.profile.first_name
        answer = "\n\n".join([f"Hello {company} team,", " ".join(sentence(x) + "." for x in facts),
                               f"I would welcome a conversation about the {role} role.", f"Best,\n{name}".rstrip()])
    elif _WHY.search(question):
        answer = f"The {role} role at {company} is close to what I do best. {sentence(facts[0])}."
    else:
        answer = f"{sentence(facts[0])}."
    used = facts if cover_letter else facts[:1]
    data = {"answer": answer, "needs_human": False, "reason": None,
            "claims": [{"text": sentence(x), "about": "me", "fact_id": x.id, "source_url": None} for x in used]}
    checks = check_answer(ctx.store, ctx.settings, data=data, question=question, field=f, corpora=ctx.corpora,
                          allowed_urls=ctx.sources + ctx.owner_links,
                          allowed_emails=[ctx.answers.contact.email or "", ctx.profile.email],
                          number_text=ctx.number_text(question), entities=ctx.entities,
                          max_words=_max_words(question, cover_letter))
    fact_ids = [x.id for x in used]
    if not checks.get("ok"):
        return {"answer": None, "fact_ids": fact_ids, "claims": data["claims"], "checks": checks,
                "reason": checks.get("reason") or "the offline answer failed the truth checks"}
    return {"answer": answer, "fact_ids": fact_ids, "claims": data["claims"], "checks": checks, "reason": None}


# ------------------------------------------------------------------------------------------- one field
def _cover_letter_file(ctx: AnswerContext, text: str) -> str | None:
    """The cover letter as a PDF (Edge/Chrome headless) or, without a browser, a .txt file to upload."""
    from ..resume.pdf import find_browser, print_pdf

    folder = ctx.files_dir or (Path(ctx.settings.data_dir) / "applications")
    folder.mkdir(parents=True, exist_ok=True)
    stem = f"cover-letter-job-{ctx.job.get('id')}"
    browser = find_browser()
    if browser:
        from html import escape

        page = folder / f"{stem}.html"
        body = "".join(f"<p>{escape(p.strip())}</p>" for p in text.split("\n\n") if p.strip())
        page.write_text("<!doctype html><html><head><meta charset=\"utf-8\"><meta http-equiv=\"Content-Security-Policy\" "
                        "content=\"default-src 'none'; style-src 'unsafe-inline'\"><style>body{font-family:Arial,"
                        "sans-serif;font-size:11pt;line-height:1.45;max-width:170mm;margin:20mm auto}</style></head>"
                        f"<body>{body}</body></html>", encoding="utf-8")
        pdf = print_pdf(page, folder / f"{stem}.pdf", browser=browser)
        if pdf:
            return str(pdf)
    txt = folder / f"{stem}.txt"
    txt.write_text(text.strip() + "\n", encoding="utf-8")
    return str(txt)


def answer_field(ctx: AnswerContext, raw: dict[str, Any]) -> dict[str, Any]:
    """The stored field record: {label, name, type, required, options, key, answer, fact_ids, source,
    needs_human, reason} (+ review / text_alternative / eeo when relevant)."""
    f = dict(raw)
    key = classify(f)
    out: dict[str, Any] = {**f, "key": key, "answer": None, "fact_ids": [], "source": None, "needs_human": False,
                           "reason": None}
    required = bool(f.get("required"))
    custom = ctx.answers.custom_answer(f.get("label")) if f.get("type") != "file" else None
    if custom is not None:
        value = _choice(custom, f)
        if value is not None:
            out.update(answer=value, source="answers.yaml:custom")
            return out
    if key in _SENSITIVE:
        if required:
            out.update(needs_human=True, reason=f"the form asks for {_SENSITIVE[key]}; JobPilot never sends that")
        return out
    if key == "salary" and not required:
        return out                       # salary only when the form requires it (answers.yaml)
    if key in EEO_KEYS and not required and f.get("type") in ("text", "textarea"):
        return out                       # optional free-text self-identification stays empty
    ans: Answer | None = None
    if key and key not in ("free_text", "free_choice", "additional_info", "cover_letter"):
        ans = canonical_answer(ctx, key, f)
        if ans is not None:
            value = _choice(ans.value, f) if f.get("type") != "file" else ans.value
            if value is not None and value != "":
                out.update(answer=value, source=ans.source, fact_ids=list(ans.fact_ids))
                if ans.review:
                    out["review"] = ans.review
                return out
    writer = offline_answer if ctx.offline else ai_answer
    written = "offline:facts" if ctx.offline else "ai:answer"
    if key == "cover_letter" and required:
        res = writer(ctx, {**f, "type": "textarea"}, cover_letter=True)
        if res["answer"]:
            value = res["answer"] if f.get("type") != "file" else _cover_letter_file(ctx, res["answer"])
            out.update(answer=value, source=written, fact_ids=res["fact_ids"], claims=res["claims"],
                       checks=res["checks"], cover_letter_text=res["answer"])
            return out
        out.update(needs_human=True, reason=res["reason"], checks=res["checks"])
        return out
    if required and key in ("free_text", "free_choice", "additional_info") and f.get("type") != "file":
        res = writer(ctx, f)
        if key == "free_choice" and res["answer"] not in (None, "", []) and not res["fact_ids"]:
            res = {**res, "answer": None, "reason": "a yes/no or choice answer needs a fact behind it; answer this "
                                                    "yourself (or add it to answers.yaml custom:)"}
        if res["answer"] not in (None, "", []):
            out.update(answer=res["answer"], source=written, fact_ids=res["fact_ids"], claims=res["claims"],
                       checks=res["checks"])
            return out
        out.update(needs_human=True, reason=res["reason"], checks=res["checks"])
        return out
    if required:
        why = {"resume": "no tailored resume PDF to upload (run the resume studio first)"}.get(
            key or "", "no answer in answers.yaml or facts.yaml")
        out.update(needs_human=True, reason=why)
    return out


__all__ = ["Answer", "AnswerContext", "ai_answer", "answer_field", "canonical_answer", "country_code",
           "offline_answer", "yes_no"]
