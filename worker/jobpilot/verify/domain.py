"""Company-domain checks over HTTPS only: DNS-over-HTTPS (A + MX), RDAP registration date, site reachability.

- DNS: `GET https://cloudflare-dns.com/dns-query?name=<d>&type=MX` with `accept: application/dns-json`. Status 3 is
  NXDOMAIN; a "null MX" (`0 .`, RFC 7505) means the domain accepts no mail. No DNS library, no port 53.
- RDAP: `GET https://rdap.org/domain/<registrable domain>`; rdap.org redirects to the registry's server, and the
  `events[eventAction=registration].eventDate` gives the domain's age.
- Reachability: the homepage through `research.fetch.Fetcher` (robots.txt, <= 1 request/second per host). Any HTTP
  answer means the site exists; when robots.txt forbids the homepage, robots.txt itself answering counts.
Lookups that fail return None ("not checked"), never a negative signal: our network trouble is not evidence.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from ..ai.support import parse_ts
from ..search.net import Api, LinkedInBlocked, NetError
from .phrases import registrable

log = logging.getLogger(__name__)

DOH_URL = "https://cloudflare-dns.com/dns-query"
RDAP_URL = "https://rdap.org/domain/{domain}"
RTYPES = {"A": 1, "AAAA": 28, "MX": 15}
_LABEL = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)$")


def normalize_domain(value: str | None) -> str | None:
    """'https://www.Acme.example/about' -> 'acme.example'; None when it is not a usable host name."""
    text = (value or "").strip().lower()
    if not text:
        return None
    if "://" in text:
        try:
            text = urlsplit(text).hostname or ""
        except ValueError:
            return None
    text = text.split("/", 1)[0].split(":", 1)[0].strip(".").removeprefix("www.")
    try:
        text = text.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    labels = text.split(".")
    if len(labels) < 2 or not all(_LABEL.match(x) for x in labels):
        return None
    return text


@dataclass
class DnsResult:
    """resolves / mx: True, False or None (lookup failed). `mx_hosts` excludes a null MX."""
    domain: str
    resolves: bool | None = None
    mx: bool | None = None
    mx_hosts: list[str] = field(default_factory=list)
    nxdomain: bool = False

    @property
    def mx_url(self) -> str:
        return f"{DOH_URL}?{urlencode({'name': self.domain, 'type': 'MX'})}"

    @property
    def a_url(self) -> str:
        return f"{DOH_URL}?{urlencode({'name': self.domain, 'type': 'A'})}"


def dns_query(api: Api, name: str, rtype: str) -> tuple[int | None, list[str]]:
    """(DNS rcode, record data of that type); rcode None when the lookup itself failed."""
    try:
        status, data = api.get_json(DOH_URL, params={"name": name, "type": rtype},
                                    headers={"Accept": "application/dns-json"})
    except (NetError, LinkedInBlocked) as exc:
        log.info("DoH %s %s failed: %s", rtype, name, exc)
        return None, []
    if status != 200 or not isinstance(data, dict) or not isinstance(data.get("Status"), int):
        return None, []
    code = RTYPES[rtype]
    records = [str(a.get("data") or "") for a in data.get("Answer") or [] if isinstance(a, dict) and
               a.get("type") == code]
    return int(data["Status"]), records


def mx_hosts(records: list[str]) -> list[str]:
    """'10 mx1.acme.example.' -> 'mx1.acme.example'; the null MX '0 .' yields nothing."""
    out = []
    for r in records:
        parts = r.split()
        host = (parts[-1] if parts else "").rstrip(".").lower()
        if host:
            out.append(host)
    return out


def lookup_mx(api: Api, domain: str, memo: dict[str, DnsResult] | None = None) -> DnsResult:
    """MX only (email checks). NXDOMAIN or no MX -> mx False; failure -> mx None."""
    if memo is not None and domain in memo and memo[domain].mx is not None:
        return memo[domain]
    res = memo.get(domain) if memo is not None and domain in memo else DnsResult(domain)
    rcode, records = dns_query(api, domain, "MX")
    if rcode is None:
        res.mx = None
    elif rcode == 3:
        res.nxdomain, res.mx, res.resolves = True, False, False
    else:
        res.mx_hosts = mx_hosts(records) if rcode == 0 else []
        res.mx = bool(res.mx_hosts)
    if memo is not None:
        memo[domain] = res
    return res


def lookup_dns(api: Api, domain: str, memo: dict[str, DnsResult] | None = None) -> DnsResult:
    """MX, then A (and AAAA when there is no A). `resolves` = the name exists and has a web or mail address."""
    res = lookup_mx(api, domain, memo)
    if res.nxdomain or res.resolves is not None:
        return res
    rcode, records = dns_query(api, domain, "A")
    if rcode is None:
        res.resolves = True if res.mx else None
    elif rcode == 3:
        res.resolves, res.nxdomain = False, True
    elif records:
        res.resolves = True
    else:
        rc6, rec6 = dns_query(api, domain, "AAAA")
        if rc6 is None:
            res.resolves = True if res.mx else None
        else:
            res.resolves = bool(rec6) or bool(res.mx)
    return res


def rdap_age(api: Api, domain: str, now: datetime) -> tuple[int | None, str | None, str]:
    """(age in days, registration date YYYY-MM-DD, RDAP URL); (None, None, url) when RDAP has no answer."""
    reg_domain = registrable(domain)
    url = RDAP_URL.format(domain=quote(reg_domain))
    try:
        status, data = api.get_json(url, headers={"Accept": "application/rdap+json, application/json"},
                                    follow_redirects=True)
    except (NetError, LinkedInBlocked) as exc:
        log.info("RDAP %s failed: %s", reg_domain, exc)
        return None, None, url
    if status != 200 or not isinstance(data, dict):
        return None, None, url
    when = None
    for event in data.get("events") or []:
        if isinstance(event, dict) and str(event.get("eventAction", "")).lower() == "registration":
            when = parse_ts(event.get("eventDate"))
            break
    if when is None:
        return None, None, url
    return max(int((now - when).total_seconds() // 86400), 0), when.date().isoformat(), url


def site_check(fetcher: Any, url: str) -> tuple[bool | None, str | None]:
    """(reachable, evidence URL). None = not checked (refused host)."""
    before = len(fetcher.skipped)
    got = fetcher.get(url)
    if got is not None:
        return True, got.final_url
    new = fetcher.skipped[before:]
    where, reason = new[-1] if new else (url, "error")
    if reason in ("host", "linkedin"):
        return None, None
    if reason == "robots":
        parts = urlsplit(where)
        state = fetcher.robots_state.get(f"{parts.scheme}://{parts.netloc}".lower())
        return (state in ("ok", "missing")), where
    if reason.startswith("http "):
        code = int(reason.split()[1]) if reason.split()[1].isdigit() else 500
        return code < 500, where
    if reason == "redirects":
        return True, where
    return False, where


__all__ = ["DOH_URL", "DnsResult", "RDAP_URL", "dns_query", "lookup_dns", "lookup_mx", "mx_hosts",
           "normalize_domain", "rdap_age", "site_check"]
