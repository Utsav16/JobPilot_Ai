"""Form fields: one normalised shape for every ATS, canonical keys for labels, and option matching.

A field is a dict `{"label", "name", "type", "required", "options"}` (CONTRACTS §15). `type` is one of
text · email · tel · url · number · date · textarea · select · multiselect · radio · checkbox · checkbox_group · file.

`classify(field)` maps a label (plus its `name`) to a canonical key such as `first_name`, `sponsorship` or
`eeo_gender`, or `free_text` for open questions, or None when it does not know the question. Regexes run in order,
most specific first ("Current company" before "company", "authorized to work ... without sponsorship" counts as
work authorization, not sponsorship).

`match_option(value, options)` picks the option a canonical answer stands for: exact text, then synonyms
("Decline to answer" = "Decline To Self Identify" = "I don't wish to answer"), then word overlap.
"""
from __future__ import annotations

import re
from typing import Any

FIELD_TYPES = ("text", "email", "tel", "url", "number", "date", "textarea", "select", "multiselect", "radio",
               "checkbox", "checkbox_group", "file")
CHOICE_TYPES = ("select", "multiselect", "radio", "checkbox_group")
EEO_KEYS = ("eeo_gender", "eeo_race", "eeo_veteran", "eeo_disability", "eeo_orientation", "eeo_pronouns",
            "eeo_other")      # eeo_other: a self-identification question the form marks as EEO (default answer)

_RULES: list[tuple[str, re.Pattern[str]]] = [(k, re.compile(p, re.I)) for k, p in [
    ("eeo_gender", r"\bgender\b|\bsex\b"),
    ("eeo_race", r"\brace\b|ethnic|hispanic|latin[oax]"),
    ("eeo_veteran", r"veteran|military service"),
    ("eeo_disability", r"disabilit"),
    ("eeo_orientation", r"sexual orientation|\blgbt"),
    ("eeo_pronouns", r"pronoun"),
    ("date_of_birth", r"date of birth|\bdob\b|birth ?date|\bage\b"),
    ("government_id", r"social security|\bssn\b|aadhaa?r|\bpan (card|number)\b|passport (number|no)|national id"),
    ("bank_details", r"bank account|\biban\b|routing number|ifsc"),
    ("consent", r"\bconsent\b|privacy (policy|notice)|data (processing|protection)|\bgdpr\b|i (hereby )?(agree|"
                r"acknowledge|certify|confirm|accept)\b|terms (and|&) conditions|retain my (data|information)"),
    ("resume", r"\b(resume|résumé|cv|curriculum vitae)\b"),
    ("cover_letter", r"cover letter|motivation letter|covering letter"),
    ("linkedin", r"linked ?in"),
    ("github", r"git ?hub"),
    ("twitter", r"twitter|\bx\.com\b|\bx profile\b"),
    ("portfolio", r"portfolio|personal (web)?site|\bwebsite\b|\bblog\b"),
    ("other_link", r"other (website|link|url)|\burls?\b|\blink\b"),
    ("preferred_name", r"preferred (first )?name|nick ?name|goes by"),
    ("first_name", r"first name|given name|forename"),
    ("last_name", r"last name|surname|family name"),
    ("full_name", r"^(your |full |legal |candidate )?name$|^full legal name$|^name \(full\)$"),
    ("email", r"e-?mail"),
    ("phone", r"phone|mobile|telephone|whats ?app number|contact number"),
    ("work_authorization", r"authori[sz](ed|ation) to work|work authori[sz]ation|right to work|eligible to work|"
                           r"legally (authori[sz]ed|eligible|able|permitted)|work permit|employment eligibility"),
    ("sponsorship", r"sponsor"),
    ("relocation", r"relocat"),
    ("notice_period", r"notice period|notice time|how much notice"),
    ("start_date", r"start date|when can you (start|join)|earliest (possible )?(start|joining)|available to start|"
                   r"availability to start|date (you are|you're) available|joining date"),
    ("salary", r"salary|compensation|\bctc\b|pay expectation|expected pay|desired pay|remuneration|"
               r"(base|annual) pay|rate expectation"),
    ("remote", r"(work(ing)?|open to|comfortable|okay|ok|happy)\b.{0,30}\bremote(ly)?\b|work from home|\bwfh\b"),
    ("current_company", r"current (company|employer|organi[sz]ation)|^company( name)?$|^(current )?employer$|"
                        r"^organi[sz]ation$"),
    ("current_title", r"current (job )?(title|role|position|designation)|^(job )?title$"),
    ("years_experience", r"years of ((relevant|professional|total|work|industry|hands-on|related)\s+){0,3}"
                         r"experience|how many years"),
    ("school", r"school|university|college|institut(e|ion)|alma mater"),
    ("degree", r"\bdegree\b|qualification|discipline|field of study|major"),
    ("graduation_year", r"graduat(ion|ed)"),
    ("how_did_you_hear", r"how did you (hear|find|learn|come across)|where did you (hear|find|see)|"
                         r"referral source|^source$"),
    ("country", r"^country( of residence)?$|which country|country (do you|are you)|^country\b"),
    ("city", r"^city$|^location \(city\)$|city (of residence|you live)"),
    ("location", r"location|where are you (currently )?(based|located)|current (city|address)|^address$|"
                 r"based in|reside"),
]]
_QUESTION = re.compile(r"\?\s*$|^(why|what|how|tell|describe|share|explain|please (describe|tell|share|explain)|"
                       r"give (us )?an example|walk us through|have you ever|do you have experience)\b", re.I)
_NAME_HINTS: dict[str, str] = {
    "first_name": "first_name", "firstname": "first_name", "fname": "first_name", "last_name": "last_name",
    "lastname": "last_name", "lname": "last_name", "email": "email", "phone": "phone", "resume": "resume",
    "cv": "resume", "cover_letter": "cover_letter", "name": "full_name", "org": "current_company",
    "location": "location", "urls[linkedin]": "linkedin", "urls[github]": "github", "urls[portfolio]": "portfolio",
    "urls[twitter]": "twitter", "urls[other]": "other_link", "comments": "additional_info",
    "_systemfield_name": "full_name", "_systemfield_email": "email", "_systemfield_resume": "resume",
    "_systemfield_location": "location", "_systemfield_phone": "phone",
}


def clean_label(label: str | None) -> str:
    """Label text without required markers and extra whitespace ('First Name *' -> 'First Name')."""
    text = re.sub(r"[*✱]+", " ", str(label or ""))
    text = re.sub(r"\(\s*(required|optional)\s*\)", " ", text, flags=re.I)
    return " ".join(text.split()).strip(" :")


def normalize_field(raw: dict[str, Any]) -> dict[str, Any]:
    """Coerce a field dict from any source into the shared shape."""
    ftype = str(raw.get("type") or "text").lower()
    if ftype not in FIELD_TYPES:
        ftype = {"input_text": "text", "input_file": "file", "multi_value_single_select": "select",
                 "multi_value_multi_select": "multiselect", "boolean": "checkbox", "string": "text",
                 "longtext": "textarea", "long_text": "textarea", "phone": "tel", "location": "text"}.get(ftype, "text")
    options = [" ".join(str(o).split()) for o in (raw.get("options") or []) if str(o).strip()]
    return {"label": clean_label(raw.get("label")) or str(raw.get("name") or ""), "name": str(raw.get("name") or ""),
            "type": ftype, "required": bool(raw.get("required")), "options": options}


def classify(field: dict[str, Any]) -> str | None:
    """Canonical key for a field (see module docstring), 'free_text' for open questions, or None."""
    label = clean_label(field.get("label"))
    name = str(field.get("name") or "").strip().lower()
    ftype = field.get("type") or "text"
    if ftype == "file":
        low = f"{label} {name}".lower()
        if re.search(r"cover|motivation", low):
            return "cover_letter"
        if re.search(r"resume|résumé|\bcv\b|curriculum", low) or not low.strip():
            return "resume"
        return None
    for key, rx in _RULES:
        if rx.search(label):
            if key in ("location", "city", "country") and ftype == "textarea":
                break
            if field.get("eeo") and key not in EEO_KEYS:
                return "eeo_other"
            return key
    if field.get("eeo"):
        return "eeo_other"            # the form says it is a voluntary self-identification question
    if name in _NAME_HINTS:
        return _NAME_HINTS[name]
    if re.search(r"additional information|anything else|^comments?$|^notes?$", label, re.I):
        return "additional_info"
    if ftype == "textarea" or (ftype == "text" and _QUESTION.search(label)):
        return "free_text"
    if ftype in CHOICE_TYPES and _QUESTION.search(label):
        return "free_choice"
    return None


# ------------------------------------------------------------------------------------------------- options
_DECLINE = re.compile(r"decline|prefer not|rather not|do(n'?t| not) (wish|want)|not (wish|want) to|choose not|"
                      r"not to (say|answer|disclose|self.?identify)|wish not|no answer|undisclosed|not specified", re.I)
_YES = re.compile(r"^(yes|y|true|i do|i am|i will|i agree|agree|i accept|accept|i consent|checked)\b", re.I)
_NO = re.compile(r"^(no|n|false|i do not|i don'?t|i am not|i will not|i won'?t)\b", re.I)


def _norm(text: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", (text or "").lower()))


def match_option(value: Any, options: list[str]) -> str | None:
    """The option that `value` stands for, or None when no option fits (never a guess)."""
    if not options or value is None:
        return None
    if isinstance(value, bool):
        value = "Yes" if value else "No"
    want = str(value).strip()
    if not want:
        return None
    nw = _norm(want)
    for opt in options:
        if _norm(opt) == nw:
            return opt
    if _DECLINE.search(want):
        for opt in options:
            if _DECLINE.search(opt):
                return opt
        return None
    if _YES.match(want) or _NO.match(want):
        rx = _YES if _YES.match(want) else _NO
        hits = [opt for opt in options if rx.match(opt.strip())]
        return hits[0] if len(hits) == 1 else None
    if re.fullmatch(r"[\d.,\s]+", want):
        return None                   # a number is only its exact option ("2.5" is not "5+"); ranges: answering
    words = set(nw.split())
    best, best_score = None, 0.0
    for opt in options:
        ow = set(_norm(opt).split())
        if not ow:
            continue
        score = len(words & ow) / len(words | ow)
        if score > best_score:
            best, best_score = opt, score
    if best is not None and best_score >= 0.5:
        return best
    for opt in options:
        if _norm(opt) and (_norm(opt) in nw or nw in _norm(opt)) and len(_norm(opt)) >= 4:
            return opt
    return None


def other_option(options: list[str]) -> str | None:
    """An 'Other' option, used for how-did-you-hear when nothing else fits."""
    return next((o for o in options if _norm(o) in ("other", "others", "other please specify", "something else")),
                None)


__all__ = ["CHOICE_TYPES", "EEO_KEYS", "FIELD_TYPES", "classify", "clean_label", "match_option", "normalize_field",
           "other_option"]
