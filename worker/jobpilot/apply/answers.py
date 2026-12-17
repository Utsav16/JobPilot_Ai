"""The owner's application-form answers: `profile/answers.yaml` (git-ignored; example in `profile.example/`).

The apply bot answers form fields only from this file and from facts.yaml (constitution §5.3). Missing values are
not guessed: the field stays unanswered and, when the form requires it, the application goes to the owner.

Besides the sections of the example file, an optional `custom:` mapping answers specific questions by their text
(case- and punctuation-insensitive), for example::

    custom:
      "Are you open to working from our Bengaluru office two days a week?": "Yes"

Offline runs (fake LLM) fall back to `profile.example/answers.yaml` so the demo and tests work; live runs never do,
because a fictional person's details must never reach a real form.
"""
from __future__ import annotations

import logging
import re
from datetime import date
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ..config import REPO_ROOT

log = logging.getLogger(__name__)
EXAMPLE_ANSWERS = REPO_ROOT / "profile.example" / "answers.yaml"


class AnswersMissing(FileNotFoundError):
    """profile/answers.yaml does not exist (live run)."""


class AnswersInvalid(ValueError):
    """profile/answers.yaml exists but does not match the expected shape."""


class _Section(BaseModel):
    model_config = ConfigDict(extra="allow")


class Contact(_Section):
    first_name: str | None = None
    last_name: str | None = None
    preferred_name: str | None = None
    email: str | None = None
    phone: str | None = None
    city: str | None = None
    country: str | None = None
    timezone: str | None = None


class Links(_Section):
    linkedin: str | None = None
    github: str | None = None
    portfolio: str | None = None
    twitter: str | None = None
    other: str | None = None


class Work(_Section):
    authorization: str | None = None
    requires_sponsorship: bool | None = None
    willing_to_relocate: bool | None = None
    remote_ok: bool | None = None
    notice_period_days: int | None = None
    earliest_start: str | None = None
    current_title: str | None = None
    current_company: str | None = None
    years_experience: float | None = None

    @field_validator("earliest_start", mode="before")
    @classmethod
    def _date_text(cls, value: Any) -> Any:
        return value.isoformat() if isinstance(value, date) else value


class Compensation(_Section):
    expected_inr_lpa: float | None = None
    expected_usd_year: float | None = None
    answer_style: str | None = None


class Education(_Section):
    degree: str | None = None
    school: str | None = None
    graduation_year: int | None = None


class EEO(_Section):
    default: str = "Decline to answer"
    gender: str | None = None
    race: str | None = None
    veteran: str | None = None
    disability: str | None = None
    orientation: str | None = None
    pronouns: str | None = None


def question_key(text: str | None) -> str:
    """Comparison key for question texts: lower case, words only ('Why us?' == 'why us')."""
    return " ".join(re.findall(r"[a-z0-9]+", (text or "").lower()))


class Answers(BaseModel):
    """Parsed answers.yaml. Unknown keys are kept (and reported once) so a newer example file still loads."""
    model_config = ConfigDict(extra="allow")

    contact: Contact = Field(default_factory=Contact)
    links: Links = Field(default_factory=Links)
    work: Work = Field(default_factory=Work)
    compensation: Compensation = Field(default_factory=Compensation)
    education: Education = Field(default_factory=Education)
    eeo: EEO = Field(default_factory=EEO)
    how_did_you_hear: str | None = None
    custom: dict[str, str] = Field(default_factory=dict)

    @field_validator("custom", mode="before")
    @classmethod
    def _custom_text(cls, value: Any) -> Any:
        if value is None:
            return {}
        if isinstance(value, dict):
            return {str(k): ("Yes" if v is True else "No" if v is False else str(v)) for k, v in value.items()
                    if v is not None}
        return value

    @property
    def full_name(self) -> str:
        return " ".join(x for x in (self.contact.first_name, self.contact.last_name) if x)

    def custom_answer(self, question: str | None) -> str | None:
        """The owner's answer to this exact question from `custom:`, if any."""
        key = question_key(question)
        for q, a in self.custom.items():
            if question_key(q) == key and key:
                return a
        return None


def _problems(exc: ValidationError) -> str:
    """Field paths and messages only: pydantic's `input` would echo the owner's personal data."""
    parts = [f"{'.'.join(str(p) for p in e.get('loc', ()))}: {e.get('msg')}" for e in exc.errors()[:5]]
    return "; ".join(parts)


def parse_answers(data: dict[str, Any] | None, path: Path | None = None) -> Answers:
    """Validate answers.yaml content; raises AnswersInvalid with field paths (never values)."""
    try:
        answers = Answers.model_validate(data or {})
    except ValidationError as exc:
        where = str(path) if path else "answers.yaml"
        raise AnswersInvalid(f"{where} has invalid values ({_problems(exc)}); see profile.example/answers.yaml") \
            from None
    extra = sorted((answers.model_extra or {}).keys())
    if extra:
        log.warning("answers.yaml: unknown top-level keys ignored: %s", ", ".join(extra))
    return answers


def load_answers(settings: Any, *, required: bool = True) -> Answers:
    """Load `settings.profile_dir/answers.yaml` (offline runs fall back to the fictional example)."""
    path = Path(settings.profile_dir) / "answers.yaml"
    if not path.exists():
        if settings.llm.provider == "fake" and EXAMPLE_ANSWERS.exists():
            log.warning("profile/answers.yaml not found; offline run uses the fictional profile.example")
            path = EXAMPLE_ANSWERS
        elif not required:
            return Answers()
        else:
            raise AnswersMissing(f"{path} not found: copy profile.example/answers.yaml to profile/answers.yaml and "
                                 "fill in your own answers (the apply bot uses nothing else)")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise AnswersInvalid(f"{path} is not valid YAML ({type(exc).__name__})") from None
    if not isinstance(data, dict):
        raise AnswersInvalid(f"{path} must be a mapping of sections (contact, links, work, ...)")
    return parse_answers(data, path)


__all__ = ["Answers", "AnswersInvalid", "AnswersMissing", "Compensation", "Contact", "EEO", "EXAMPLE_ANSWERS",
           "Education", "Links", "Work", "load_answers", "parse_answers", "question_key"]
