"""Everything one draft may use, in one object: the source of truth for what the checkers allow.

- Claims about the owner may cite any *public* fact in facts.yaml, plus the artifact as `artifact:<id>` — but only
  once the artifact is built (status built/shared), so a draft can never say "I built" about an unbuilt idea.
- Claims about the company must cite a URL from the brief's sources (or the job post).
- Links in the text must come from those sources, the artifact, the job post or the owner's own profile links;
  email addresses only the owner's and the recipient's.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..ai.textutil import iter_unique, url_key
from ..rag.profile import Fact, Profile
from .prompts import APPLICATION_LIMIT, LIMITS, LINKEDIN_LIMIT

BUILT = ("built", "shared")


@dataclass
class DraftContext:
    profile: Profile
    company: dict
    job: dict | None
    brief: dict | None
    artifact: dict | None
    contact: dict | None
    channel: str
    to_email: str | None
    kind: str = "initial"
    facts: list[Fact] = field(default_factory=list)
    template: str | None = None
    hook: str | None = None
    previous: dict | None = None
    reply: dict | None = None
    reply_label: str | None = None
    referral_name: str | None = None
    feedback: list[str] = field(default_factory=list)

    @property
    def max_words(self) -> int:
        if self.channel == "application" and self.kind == "initial":
            return APPLICATION_LIMIT
        if self.channel == "linkedin_manual" and self.kind == "initial":
            return LINKEDIN_LIMIT
        return LIMITS.get(self.kind, LIMITS["initial"])

    @property
    def sources(self) -> list[str]:
        urls = list((self.brief or {}).get("sources") or [])
        if self.job and self.job.get("url"):
            urls.append(self.job["url"])
        out, seen = [], set()
        for u in urls:
            if u and url_key(u) not in seen:
                seen.add(url_key(u))
                out.append(u)
        return out

    def artifact_built(self) -> bool:
        return bool(self.artifact) and self.artifact.get("status") in BUILT

    def artifact_url(self) -> str | None:
        if not self.artifact_built():
            return None
        return self.artifact.get("demo_url") or self.artifact.get("repo_url") or None

    def artifact_fact(self) -> Fact | None:
        """The built artifact as a citable fact ('artifact:<id>')."""
        if not self.artifact_built():
            return None
        a = self.artifact
        links = {k: a[k] for k in ("repo_url", "demo_url") if a.get(k)}
        return Fact(f"artifact:{a['id']}", "artifact", f"Built {a.get('title')} for {self.company.get('name')}. "
                    f"{a.get('idea') or ''}".strip(), title=a.get("title"), links=links)

    def offered_facts(self) -> list[Fact]:
        """Facts shown to the writer: the most relevant ones plus the built artifact."""
        art = self.artifact_fact()
        return list(self.facts) + ([art] if art else [])

    def fact_lines(self) -> list[str]:
        return [f.prompt_line() for f in self.offered_facts()]

    def corpora(self) -> dict[str, str]:
        """fact id -> text a claim citing it may draw on (every public fact, plus the built artifact)."""
        out = {f.id: f.corpus for f in self.profile.usable()}
        art = self.artifact_fact()
        if art:
            out[art.id] = art.corpus + " " + str(self.company.get("name") or "")
        return out

    def allowed_link_keys(self) -> set[str]:
        urls = list(self.sources) + list(self.profile.links.values())
        if self.artifact:
            urls += [self.artifact.get(k) or "" for k in ("repo_url", "demo_url")]
        return {url_key(u) for u in urls if u}

    def allowed_emails(self) -> set[str]:
        return {e.lower() for e in (self.profile.email, self.to_email) if e}

    def cited_fact_ids(self, claims: list[dict]) -> list[str]:
        return iter_unique(c.get("fact_id") for c in claims if c.get("about") == "me" and c.get("fact_id"))

    def describe(self) -> dict[str, Any]:
        """Small summary stored in checks (no message text)."""
        return {"kind": self.kind, "channel": self.channel, "template": self.template, "hook": self.hook,
                "max_words": self.max_words, "artifact_id": (self.artifact or {}).get("id"),
                "facts_offered": [f.id for f in self.offered_facts()]}
