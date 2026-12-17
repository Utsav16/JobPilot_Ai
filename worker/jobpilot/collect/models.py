"""Data shapes passed between the source adapters and the collector."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Where each source kind lives (used for robots.txt, rate limits and interleaving requests across hosts).
HOSTS: dict[str, str] = {
    "greenhouse": "boards-api.greenhouse.io",
    "lever": "api.lever.co",
    "ashby": "api.ashbyhq.com",
    "workable": "apply.workable.com",
    "smartrecruiters": "api.smartrecruiters.com",
    "hn": "hn.algolia.com",
    "remoteok": "remoteok.com",
    "remotive": "remotive.com",
}
ATS_KINDS = ("greenhouse", "lever", "ashby", "workable", "smartrecruiters")
FEED_KINDS = ("hn", "remoteok", "remotive")
COLLECTED_KINDS = ATS_KINDS + FEED_KINDS


@dataclass(frozen=True)
class SourceSpec:
    """One board or feed to read. `token` is the board slug for ATS sources and '' for feeds."""
    kind: str
    token: str = ""
    company_name: str | None = None

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.token}" if self.token else self.kind

    @property
    def host(self) -> str:
        return HOSTS[self.kind]


@dataclass
class Posting:
    """A job posting normalised from any source, before it becomes a `jobs` row."""
    source_kind: str
    source_token: str
    external_id: str
    company_name: str
    title: str
    url: str
    location_text: str | None = None
    remote_flag: bool | None = None
    posted_at: str | None = None              # ISO-8601 UTC
    description: str = ""                     # plain text
    comp: dict[str, Any] | None = None
    department: str | None = None
    company_url: str | None = None            # a URL that may reveal the employer's own domain
    extra: dict[str, Any] = field(default_factory=dict)
