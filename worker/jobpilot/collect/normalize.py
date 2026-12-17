"""Normalisation shared by the collectors, the screener and the contacts importer.

* Timestamps: every source uses a different format (epoch ms, epoch s, ISO with offsets, naive ISO, bare dates).
  The store wants ISO-8601 UTC strings, so everything goes through `to_iso`.
* Company names: the same employer appears as "Acme", "Acme, Inc." or "ACME (YC W24)". `company_key` gives one
  key so collectors and the LinkedIn importer link to the same `companies` row.
* Domains: only ever *guessed from a URL* we actually saw, never invented from the name.
"""
from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlsplit

UTC = timezone.utc


# --------------------------------------------------------------------------------------------- time
def utcnow() -> datetime:
    """Timezone-aware current time in UTC (one place to get "now")."""
    return datetime.now(UTC)


def iso(dt: datetime) -> str:
    """ISO-8601 UTC string, seconds precision (naive datetimes are taken as UTC)."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).replace(microsecond=0).isoformat()


def parse_ts(value: object) -> datetime | None:
    """Parse epoch seconds/milliseconds, ISO strings (with or without offset or 'Z') and dates; None if unknown."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=UTC)
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
        n = float(value)
        if n > 1e11:          # milliseconds (Lever createdAt)
            n /= 1000.0
        return datetime.fromtimestamp(n, tz=UTC)
    if isinstance(value, str):
        s = value.strip().replace("Z", "+00:00").replace("z", "+00:00")
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    return None


def to_iso(value: object) -> str | None:
    """`parse_ts` + `iso`: the format every timestamp column stores."""
    dt = parse_ts(value)
    return iso(dt) if dt else None


def days_between(earlier: object, later: datetime) -> float | None:
    """Age in days of `earlier` (any parseable timestamp) at `later`; None if `earlier` is unknown."""
    dt = parse_ts(earlier)
    if dt is None:
        return None
    return (later - dt) / timedelta(days=1)


# --------------------------------------------------------------------------------------------- companies
# Legal-form suffixes only ("company" stays: "The Browser Company" is a brand, not a legal form).
_LEGAL_WORDS = {"inc", "incorporated", "llc", "llp", "ltd", "limited", "pvt", "private", "corp", "corporation", "co",
                "gmbh", "ag", "sa", "sas", "bv", "plc", "pte", "pty", "oy", "ab", "srl", "pbc", "lp"}


def company_key(name: str | None) -> str:
    """Matching key for company names: lower-case, no punctuation, no legal suffix, no "(YC W24)" notes."""
    s = (name or "").lower().replace("&", " and ")
    s = re.sub(r"\(.*?\)|\[.*?\]", " ", s)
    s = re.sub(r"[^\w\s]", " ", s)
    words = s.split()
    if words and words[0] == "the" and len(words) > 1:
        words = words[1:]
    while len(words) > 1 and words[-1] in _LEGAL_WORDS:
        words.pop()
    return " ".join(words)


# Hosts that belong to job boards, ATSs, aggregators or generic services: a link there says nothing about the
# employer's own domain.
_NOT_COMPANY_HOSTS = (
    "greenhouse.io", "lever.co", "ashbyhq.com", "workable.com", "smartrecruiters.com", "myworkdayjobs.com",
    "deel.com", "substack.com", "careerpuck.com",                     # job/post hosts, not employers (TUNING.md)
    "workday.com", "remoteok.com", "remoteok.io", "remotive.com", "remotive.io", "ycombinator.com",
    "workatastartup.com", "linkedin.com", "wellfound.com", "angel.co", "notion.site", "notion.so", "google.com",
    "forms.gle", "goo.gl", "typeform.com", "breezy.hr", "recruitee.com", "bamboohr.com", "jobvite.com", "icims.com",
    "rippling.com", "rippling-ats.com", "teamtailor.com", "personio.de", "personio.com", "keka.com",
    "zohorecruit.com", "freshteam.com", "applytojob.com", "jazzhr.com", "gem.com", "dover.com", "dover.io",
    "trinethire.com", "paylocity.com", "ultipro.com", "successfactors.com", "taleo.net", "github.com", "gitlab.com",
    "twitter.com", "x.com", "medium.com", "youtube.com", "youtu.be", "bit.ly", "calendly.com", "airtable.com",
    "join.com", "welcometothejungle.com", "otta.com", "builtin.com", "indeed.com", "glassdoor.com",
    "instahyre.com", "cutshort.io", "naukri.com", "hirist.com", "iimjobs.com", "hn.algolia.com", "ashby.io",
    "workablemail.com", "tally.so", "jotform.com", "hackerrank.com", "wikipedia.org",
)
_SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov", "edu", "ltd", "plc"}


def registrable_domain(host: str) -> str:
    """'careers.acme.co.in' -> 'acme.co.in'; 'www.acme.ai' -> 'acme.ai' (a small public-suffix approximation)."""
    labels = [p for p in host.lower().strip(".").split(".") if p]
    if len(labels) >= 3 and labels[-2] in _SECOND_LEVEL and len(labels[-1]) == 2:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def guess_domain(url: str | None) -> str | None:
    """The employer's domain from a URL we saw, or None when the URL is a job board / generic service."""
    if not url:
        return None
    raw = url.strip()
    if "://" not in raw:
        raw = "https://" + raw
    try:
        host = (urlsplit(raw).hostname or "").lower()
    except ValueError:
        return None
    if not host or "." not in host or re.fullmatch(r"[\d.]+", host):
        return None
    if any(host == h or host.endswith("." + h) for h in _NOT_COMPANY_HOSTS):
        return None
    return registrable_domain(host)


# --------------------------------------------------------------------------------------------- jobs
_LOC_WORDS = re.compile(
    r"\b(remote|hybrid|on-?site|onsite|india|bengaluru|bangalore|hyderabad|pune|mumbai|delhi|gurugram|gurgaon|"
    r"noida|chennai|us|usa|uk|eu|emea|apac|americas|europe|united states|united kingdom|canada|london|berlin|"
    r"paris|singapore|new york|nyc|san francisco|sf|seattle|austin|boston|toronto|sydney|tokyo|worldwide|global|"
    r"anywhere)\b", re.I)


def title_key(title: str | None) -> str:
    """Title without location words or punctuation ("FDE - London (Remote)" -> "fde")."""
    t = _LOC_WORDS.sub(" ", (title or "").lower())
    t = re.sub(r"[^a-z0-9+ ]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def location_key(text: str | None) -> str:
    """Order-insensitive token key for comparing location strings ("Bengaluru, India" == "India,Bengaluru")."""
    return " ".join(sorted(set(re.findall(r"[a-z0-9]+", (text or "").lower()))))


def content_hash(company_name: str, title: str, description: str) -> str:
    """Location-independent fingerprint of a posting, used to spot re-posts and cross-source copies."""
    body = re.sub(r"\s+", " ", (description or "").lower())[:3000]
    raw = f"{company_key(company_name)}|{title_key(title)}|{body}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
