"""The owner's profile (`profile/facts.yaml`): the only source of claims about the owner (CONTRACTS §6).

Every claim the writer makes about the owner must cite one of these ids, and the checker compares the claim with
the fact's text (`Fact.corpus`). Besides `facts`, `projects` and `stories`, a few profile fields become pseudo-facts
so ordinary statements can be cited too: `person.headline`, `person.location`, `person.years_experience`,
`person.work_authorization`, `person.notice_period_days`, `skills.<category>` and `education.<n>`.
Facts marked `public: false` are never used in generated text.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from ..ai.prompts import fact_line
from ..config import REPO_ROOT

log = logging.getLogger(__name__)
EXAMPLE_PROFILE = REPO_ROOT / "profile.example"


class ProfileMissing(FileNotFoundError):
    """profile/facts.yaml does not exist."""


@dataclass
class Fact:
    """One citable statement about the owner."""
    id: str
    kind: str                       # fact | project | story | person | skills | education
    text: str
    metrics: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    org: str | None = None
    role: str | None = None
    period: str | None = None
    title: str | None = None
    links: dict[str, str] = field(default_factory=dict)
    public: bool = True

    @property
    def corpus(self) -> str:
        """Everything a claim citing this fact may draw on (text, metrics, org, role, period years, title, tags).

        Only the years of `period` are included: month digits ("2024-07") would otherwise make small invented
        numbers ("7x faster") look supported.
        """
        period = " ".join(re.findall(r"\d{4}|present", (self.period or "").lower()))
        parts = [self.text, *self.metrics, self.org or "", self.role or "", period, self.title or "",
                 " ".join(self.tags), " ".join(self.links.values())]
        return " ".join(p for p in parts if p)

    def prompt_line(self) -> str:
        """Trusted one-line form used in prompts: '[id] text || kind: … || org: … || metrics: …'."""
        return fact_line(self.id, self.text, kind=self.kind, org=self.org, role=self.role, period=self.period,
                         metrics=self.metrics, tags=self.tags, title=self.title)

    def document(self) -> str:
        """Readable text for RAG (one document per fact)."""
        head = f"[{self.id}] " + " · ".join(x for x in (self.title, self.org, self.role, self.period) if x)
        lines = [head.strip(), self.text]
        if self.metrics:
            lines.append("Metrics: " + "; ".join(self.metrics))
        if self.tags:
            lines.append("Tags: " + ", ".join(self.tags))
        return "\n".join(lines)


@dataclass
class Profile:
    """Parsed facts.yaml."""
    person: dict[str, Any]
    skills: dict[str, list[str]]
    facts: list[Fact]
    path: Path | None
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def empty(cls) -> "Profile":
        return cls(person={}, skills={}, facts=[], path=None)

    def get(self, fact_id: str | None) -> Fact | None:
        if not fact_id:
            return None
        return next((f for f in self.facts if f.id == fact_id), None)

    def usable(self, kinds: tuple[str, ...] | None = None) -> list[Fact]:
        """Public facts (optionally of some kinds) — the only ones generated text may use."""
        return [f for f in self.facts if f.public and (kinds is None or f.kind in kinds)]

    @property
    def name(self) -> str:
        return str(self.person.get("name") or "")

    @property
    def first_name(self) -> str:
        return self.name.split()[0] if self.name else ""

    @property
    def email(self) -> str:
        return str(self.person.get("email") or "")

    @property
    def headline(self) -> str:
        return str(self.person.get("headline") or "")

    @property
    def links(self) -> dict[str, str]:
        return {str(k): str(v) for k, v in (self.person.get("links") or {}).items() if v}

    def skill_terms(self) -> list[str]:
        return [s for values in self.skills.values() for s in values]

    def evidence_text(self) -> str:
        """All public facts and skills as one text (used for gap analysis)."""
        return "\n".join([f.corpus for f in self.usable()] + [", ".join(self.skill_terms())])


def _as_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if v is not None]
    return [str(value)]


def _person_facts(person: dict[str, Any]) -> list[Fact]:
    out = []
    if person.get("headline"):
        out.append(Fact("person.headline", "person", str(person["headline"])))
    if person.get("location"):
        out.append(Fact("person.location", "person", f"Based in {person['location']}"))
    if person.get("years_experience") is not None:
        out.append(Fact("person.years_experience", "person", f"{person['years_experience']} years of experience"))
    if person.get("work_authorization"):
        out.append(Fact("person.work_authorization", "person", str(person["work_authorization"])))
    if person.get("notice_period_days") is not None:
        out.append(Fact("person.notice_period_days", "person", f"notice period is {person['notice_period_days']} days"))
    return out


def parse_profile(data: dict[str, Any], path: Path | None = None) -> Profile:
    """Build a Profile from facts.yaml content; duplicate ids are an error (the truth checks rely on them)."""
    person = dict(data.get("person") or {})
    skills = {str(k): _as_list(v) for k, v in (data.get("skills") or {}).items()}
    facts: list[Fact] = []
    for f in data.get("facts") or []:
        facts.append(Fact(str(f["id"]), "fact", str(f.get("text", "")).strip(), _as_list(f.get("metrics")),
                          _as_list(f.get("tags")), f.get("org"), f.get("role"), f.get("period"),
                          public=bool(f.get("public", True))))
    for p in data.get("projects") or []:
        links = {str(k): str(v) for k, v in (p.get("links") or {}).items()}
        facts.append(Fact(str(p["id"]), "project", str(p.get("text", "")).strip(), _as_list(p.get("metrics")),
                          _as_list(p.get("tags")), title=p.get("title"), period=p.get("period"), links=links,
                          public=bool(p.get("public", True))))
    for s in data.get("stories") or []:
        text = " ".join(str(s.get(k, "")).strip() for k in ("situation", "action", "result") if s.get(k))
        facts.append(Fact(str(s["id"]), "story", text, _as_list(s.get("metrics")), _as_list(s.get("tags")),
                          public=bool(s.get("public", True))))
    for i, e in enumerate(data.get("education") or [], 1):
        text = ", ".join(str(e.get(k)) for k in ("degree", "school", "year") if e.get(k))
        facts.append(Fact(str(e.get("id") or f"education.{i}"), "education", text, tags=_as_list(e.get("tags")),
                          public=bool(e.get("public", True))))
    facts += _person_facts(person)
    for cat, values in skills.items():
        if values:
            facts.append(Fact(f"skills.{cat}", "skills", f"{cat.replace('_', ' ').title()} skills: {', '.join(values)}",
                              tags=[v.lower() for v in values]))
    seen: set[str] = set()
    for f in facts:
        if f.id in seen:
            raise ValueError(f"duplicate fact id in facts.yaml: {f.id}")
        seen.add(f.id)
    return Profile(person=person, skills=skills, facts=facts, path=path, raw=data)


def load_profile(settings: Any, *, required: bool = True) -> Profile:
    """Load `settings.profile_dir/facts.yaml`.

    Offline (fake LLM) runs fall back to the fictional profile.example so the demo works out of the box; live runs
    never do, because claims about a fictional person must not reach real recipients.
    """
    path = Path(settings.profile_dir) / "facts.yaml"
    if not path.exists():
        example = EXAMPLE_PROFILE / "facts.yaml"
        if settings.llm.provider == "fake" and example.exists():
            log.warning("profile/facts.yaml not found; offline run uses the fictional profile.example")
            path = example
        elif not required:
            return Profile.empty()
        else:
            raise ProfileMissing(f"{path} not found: copy profile.example/ to profile/ and add your own facts")
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return parse_profile(data, path)
