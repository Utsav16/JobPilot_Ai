"""What the screener needs from `profile/facts.yaml`: skills, tags and the stated years of experience.

Only facts.yaml is read (CONTRACTS §6: it is the single source of claims about the owner). A missing profile is not
an error here; skills then score neutral and the reasons say so (`jobpilot doctor` reports the missing file).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class ProfileSummary:
    found: bool
    skills: tuple[str, ...] = ()        # raw strings from `skills:` ("LLM apps", "text-to-SQL", "FastAPI")
    tags: tuple[str, ...] = ()          # tags on facts, projects and stories
    texts: tuple[str, ...] = ()         # fact / project texts (what was actually built)
    years: float | None = None

    @property
    def terms(self) -> tuple[str, ...]:
        return self.skills + self.tags


def _items(data: dict[str, Any], key: str) -> list[dict[str, Any]]:
    return [x for x in data.get(key) or [] if isinstance(x, dict)]


def load_profile(profile_dir: Path) -> ProfileSummary:
    """Read `<profile_dir>/facts.yaml`; ProfileSummary(found=False) when it does not exist."""
    path = Path(profile_dir) / "facts.yaml"
    if not path.exists():
        return ProfileSummary(found=False)
    data: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    skills_block = data.get("skills") or {}
    if isinstance(skills_block, dict):
        skills = [str(s) for group in skills_block.values() for s in (group or [])]
    else:
        skills = [str(s) for s in skills_block]
    records = _items(data, "facts") + _items(data, "projects") + _items(data, "stories")
    tags = [str(t) for r in records for t in r.get("tags") or []]
    texts = [str(r.get("text") or r.get("action") or "") for r in records]
    years = (data.get("person") or {}).get("years_experience")
    return ProfileSummary(found=True, skills=tuple(dict.fromkeys(skills)), tags=tuple(dict.fromkeys(tags)),
                          texts=tuple(t for t in texts if t), years=float(years) if years is not None else None)
