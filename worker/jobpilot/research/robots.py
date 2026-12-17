"""robots.txt per RFC 9309.

Why not `urllib.robotparser`: it applies the first matching rule in file order and ignores `*`/`$` wildcards, so a
common file such as "Disallow: /" followed by "Allow: /$" is misread. RFC 9309 says: use the group(s) matching our
product token (else `*`), the longest matching rule wins, and Allow wins a tie. Unavailable files (4xx) mean
"allow all"; unreachable ones (5xx, network errors) mean "disallow all" — handled by the fetcher.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit


def _pattern_regex(pattern: str) -> re.Pattern:
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    rx = "".join(".*" if ch == "*" else re.escape(ch) for ch in body)
    return re.compile("^" + rx + ("$" if anchored else ""))


@dataclass
class Robots:
    """Parsed robots.txt; `mode` short-circuits the allow-all / disallow-all cases."""
    groups: list[tuple[list[str], list[tuple[bool, str]]]] = field(default_factory=list)
    mode: str = "rules"

    @classmethod
    def allow_all(cls) -> "Robots":
        return cls(mode="allow")

    @classmethod
    def disallow_all(cls) -> "Robots":
        return cls(mode="disallow")

    @classmethod
    def parse(cls, text: str) -> "Robots":
        groups: list[tuple[list[str], list[tuple[bool, str]]]] = []
        agents: list[str] = []
        rules: list[tuple[bool, str]] = []
        last_was_agent = False
        for raw in (text or "").splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, value = (p.strip() for p in line.split(":", 1))
            key = key.lower()
            if key == "user-agent":
                if not last_was_agent and (agents or rules):
                    groups.append((agents, rules))
                    agents, rules = [], []
                agents.append(value.lower())
                last_was_agent = True
            elif key in ("allow", "disallow"):
                last_was_agent = False
                if not agents:
                    continue
                if value:
                    rules.append((key == "allow", value))
        if agents or rules:
            groups.append((agents, rules))
        return cls(groups=groups)

    def _rules_for(self, user_agent: str) -> list[tuple[bool, str]] | None:
        token = re.split(r"[/\s]", (user_agent or "").strip(), maxsplit=1)[0].lower()
        specific = [r for agents, rules in self.groups for r in rules if token and token in agents]
        if any(token in agents for agents, _ in self.groups):
            return specific
        generic = [r for agents, rules in self.groups if "*" in agents for r in rules]
        if any("*" in agents for agents, _ in self.groups):
            return generic
        return None

    def allowed(self, url: str, user_agent: str) -> bool:
        if self.mode == "allow":
            return True
        if self.mode == "disallow":
            return False
        parts = urlsplit(url)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        if path == "/robots.txt":
            return True
        rules = self._rules_for(user_agent)
        if not rules:
            return True
        best: tuple[int, bool] | None = None
        for allow, pattern in rules:
            if _pattern_regex(pattern).match(path):
                key = (len(pattern), allow)
                if best is None or key > best:
                    best = key
        return True if best is None else best[1]
