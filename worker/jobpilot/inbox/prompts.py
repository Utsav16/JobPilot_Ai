"""Reply classification prompt (versioned) and schema."""
from __future__ import annotations

from ..ai.guard import untrusted
from ..ai.prompts import build, kv_lines, section
from ..schema import ENUMS

CLASSIFY_PROMPT_VERSION = "classify-v1"
LABELS = list(ENUMS[("messages", "classification")])

CLASSIFY_SYSTEM = """You classify a reply to a job seeker's outreach email. Labels:
- interested: wants to talk, asks for times, a call, more information or next steps;
- not_now: positive or neutral but no opening now (timing, freeze, check back later);
- referral: points the sender to another person or team;
- rejection: declines (not moving forward, role filled, not a fit);
- auto_reply: automatic message (out of office, ticket receipt, delivery notice);
- other: anything else.
Return the label, your confidence (0-1), a one-sentence neutral summary, and for referrals the referred person's \
name and email if the email states them (else null)."""

CLASSIFY_SCHEMA: dict = {
    "type": "object", "additionalProperties": False,
    "required": ["label", "confidence", "summary", "referral_name", "referral_email"],
    "properties": {
        "label": {"type": "string", "enum": LABELS},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "summary": {"type": "string", "maxLength": 300},
        "referral_name": {"type": ["string", "null"]},
        "referral_email": {"type": ["string", "null"]},
    },
}


def build_prompt(*, company: dict, outreach: dict, message: dict) -> str:
    email = (f"from: {message.get('from') or ''}\nsubject: {message.get('subject') or ''}\n\n"
             f"{(message.get('body') or message.get('snippet') or '')[:6000]}")
    return build(
        section("TASK", "Classify the reply below."),
        section("CONTEXT", kv_lines({"company": company.get("name"), "our_subject": outreach.get("subject"),
                                     "our_channel": outreach.get("channel")})),
        section("EMAIL", untrusted(email, source="email")),
    )


# ------------------------------------------------------------------------------------------------- v2: any job mail
CLASSIFY_EMAIL_PROMPT_VERSION = "classify-email-v1"

CLASSIFY_EMAIL_SYSTEM = """You classify one email received by a job seeker and pull out a few facts. Labels:
- interview_invite: invites the owner to an interview or asks them to book one;
- assessment: a coding test, take-home or online assessment to complete;
- offer: a job offer;
- rejection: the application or candidacy is declined;
- application_ack: confirms an application was received;
- scheduling: calendar logistics (an invitation, a time change, a confirmation);
- recruiter: a recruiter or hiring person reaching out about a specific role the owner did not apply to;
- job_alert: a list of job postings from a job site;
- interested / not_now / referral: a person answering the owner (wants to talk / not now / points to someone else);
- verification_code: a login or verification code;
- newsletter: marketing, digests, webinars;
- auto_reply: an automatic reply; other: anything else.
Extract only what the email states: company, job title, a job URL that appears in the email, the interview time
in ISO 8601 if a time is stated, the next step in a few words, links that appear in the email, postings listed in
the email (title, company, url, location), and for referrals the referred person's name and email. Use null when
the email does not say. Never invent a URL."""


def _nullable(kind: str, **extra: object) -> dict:
    return {"type": [kind, "null"], **extra}


CLASSIFY_EMAIL_SCHEMA: dict = {
    "type": "object", "additionalProperties": False,
    "required": ["label", "confidence", "summary", "company", "job_title", "job_url", "location", "interview_at",
                 "next_step", "links", "jobs", "referral_name", "referral_email"],
    "properties": {
        "label": {"type": "string", "enum": LABELS},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "summary": {"type": "string", "maxLength": 300},
        "company": _nullable("string", maxLength=120),
        "job_title": _nullable("string", maxLength=150),
        "job_url": _nullable("string", maxLength=500),
        "location": _nullable("string", maxLength=120),
        "interview_at": _nullable("string", maxLength=40),
        "next_step": _nullable("string", maxLength=200),
        "links": {"type": "array", "maxItems": 10, "items": {"type": "string", "maxLength": 500}},
        "jobs": {"type": "array", "maxItems": 25, "items": {
            "type": "object", "additionalProperties": False, "required": ["title", "company", "url", "location"],
            "properties": {"title": {"type": "string", "maxLength": 150}, "company": {"type": "string", "maxLength": 120},
                           "url": {"type": "string", "maxLength": 500}, "location": _nullable("string", maxLength=120)}}},
        "referral_name": _nullable("string", maxLength=120),
        "referral_email": _nullable("string", maxLength=200),
    },
}


def build_email_prompt(*, message: dict, known_companies: list[str]) -> str:
    """Prompt for `task="classify_email"`; the whole email (headers and body) is untrusted."""
    email = (f"from: {message.get('from') or ''}\nsubject: {message.get('subject') or ''}\n"
             f"date: {message.get('date') or ''}\n\n{(message.get('body') or message.get('snippet') or '')[:6000]}")
    context = kv_lines({"companies_in_the_owner_pipeline": ", ".join(known_companies[:30])})
    return build(
        section("TASK", "Classify the email below and extract what it states."),
        section("CONTEXT", context or "(none)"),
        section("EMAIL", untrusted(email, source="email")),
    )
