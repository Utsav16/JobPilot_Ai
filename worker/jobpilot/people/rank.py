"""Who to keep, per the find_people playbook (brain/playbooks/find_people.md, version 0).

- up to 50 people (or unknown size): a founder (CEO or CTO) first, then the person the post names;
- 50-200: head of engineering / AI / solutions, or the hiring manager named in the post;
- over 200: the hiring manager plus the recruiter for the role.
Then: the role the post says it reports to ("report to our CTO"), a verified email, stronger evidence (the company's
own pages and the post beat search results), a title close to the role (AI, ML, solutions, forward deployed).
"""
from __future__ import annotations

import re
from typing import Any, Iterable

PRIORITY: dict[str, dict[str, int]] = {
    "small": {"ceo": 100, "cto": 97, "founder": 95, "hiring_manager": 90, "head_eng": 80, "exec": 60, "recruiter": 40,
              "other": 20},
    "mid": {"head_eng": 100, "hiring_manager": 97, "cto": 88, "founder": 75, "ceo": 72, "recruiter": 55, "exec": 50,
            "other": 20},
    "large": {"hiring_manager": 100, "recruiter": 92, "head_eng": 85, "cto": 55, "founder": 45, "ceo": 40, "exec": 40,
              "other": 15},
}
SOURCE_BONUS = {"team_page": 6, "job_post": 6, "hunter": 3, "search": 2, "existing": 2}
_RELEVANT = re.compile(r"\b(?:ai|ml|machine learning|solutions?|forward[- ]deployed|customer engineering|applied|"
                       r"deploy\w*|llm|data)\b", re.I)


def size_bucket(size_hint: Any) -> str:
    """'small' (<= 50 or unknown), 'mid' (51-200) or 'large' (> 200) from companies.size_hint ('35', '11-50', …)."""
    text = str(size_hint or "").lower()
    nums = [int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", text)]
    if nums:
        top = max(nums)
        return "small" if top <= 50 else "mid" if top <= 200 else "large"
    if re.search(r"enterprise|large|public|thousands", text):
        return "large"
    if re.search(r"mid|growth|scale-?up", text):
        return "mid"
    return "small"


def categories(title: str | None, *, founder: bool = False, hiring_manager: bool = False) -> set[str]:
    t = (title or "").lower()
    out: set[str] = set()
    if re.search(r"\bceo\b|chief executive", t):
        out.add("ceo")
    if re.search(r"\bcto\b|chief technolog|chief technical", t):
        out.add("cto")
    if founder or "founder" in t:
        out.add("founder")
    if re.search(r"head of|\bvp\b|vice president|director|engineering manager", t) and re.search(
            r"engineer|\bai\b|\bml\b|machine learning|data|solutions?|forward|deploy|platform|product|technolog|"
            r"applied|research|customer", t):
        out.add("head_eng")
    if hiring_manager or "hiring manager" in t:
        out.add("hiring_manager")
    if re.search(r"recruit|talent|people partner|\bhr\b|human resources", t):
        out.add("recruiter")
    if not out and re.search(r"\bcoo\b|\bcpo\b|\bcfo\b|\bcro\b|\bcmo\b|chief|president", t):
        out.add("exec")
    return out or {"other"}


def score(person: Any, bucket: str, hints: Iterable[str] = ()) -> float:
    """Playbook score for a candidate (attributes: title, is_founder, hiring_manager, sources, email_status,
    warm_path)."""
    table = PRIORITY.get(bucket, PRIORITY["small"])
    cats = categories(person.title, founder=person.is_founder, hiring_manager=person.hiring_manager)
    total = float(max(table[c] for c in cats))
    hint_cats = set().union(*(categories(h) for h in hints)) - {"other"} if hints else set()
    if cats & hint_cats:
        total += 12
    total += {"verified": 8, "risky": 2}.get(person.email_status or "", 0)
    total += min(sum(SOURCE_BONUS.get(s, 0) for s in person.sources), 12)
    if person.title and _RELEVANT.search(person.title):
        total += 4
    if getattr(person, "warm_path", None):
        total += 5
    return total


def rank(people: Iterable[Any], bucket: str, hints: Iterable[str] = ()) -> list[Any]:
    """Best first; ties by name so the order is deterministic."""
    hints = list(hints)
    return sorted(people, key=lambda p: (-score(p, bucket, hints), p.name.lower()))


__all__ = ["PRIORITY", "categories", "rank", "score", "size_bucket"]
