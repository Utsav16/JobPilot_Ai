"""Job-alert emails -> postings (CONTRACTS §15: job_alert -> new `jobs` rows, `source_kind='email_alert'`).

The parser reads the text the email already contains; it never opens a link. LinkedIn links are kept as data
(`https://www.linkedin.com/jobs/view/<id>/`) for the owner to open (CONTRACTS §14: never request a linkedin.com URL).

A posting is the text block next to a known job link:
  * the link on its own line ("View job: <url>", "Apply: <url>" or the bare URL) after the posting's lines, or
  * the link attached to the title ("Title (<url>)"), with company and location on the next line.
Job sites order those lines differently (title / company / location on LinkedIn and Naukri, company first on
Wellfound, Glassdoor and Work at a Startup, "Title at Company", "Title @ Company", "Title - Company",
"Title | Company | 2-5 years | City"), so each part of the block is classified as a title (it names a role),
a location, metadata (salary, experience, stage, ratings, "Easy Apply") or the company name.
Known job URLs: LinkedIn, Indeed, Wellfound, Naukri, Glassdoor, Instahyre, Cutshort, Work at a Startup, hirist,
iimjobs, foundit, Otta, Welcome to the Jungle and the ATS boards (Greenhouse, Lever, Ashby, Workable,
SmartRecruiters). Other links (unsubscribe, settings, tracking) are ignored.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from ..ai.textutil import urls
from ..apply.ats import detect_ats

_BOILERPLATE = re.compile(
    r"^(view job|view all|see all|apply( now)?|easy apply|save|unsubscribe|manage (alerts|job alerts|settings)|"
    r"jobs? you may be interested in|your job alert|new jobs? (match|for)|\d+\+? new jobs?|promoted|actively recruiting|"
    r"be an early applicant|\d+ (connections?|applicants?|alumni)|this company is actively hiring|"
    r"(posted|reposted) \d+|\d+ (days?|hours?|weeks?) ago|new|see more jobs|search for more jobs|"
    r"top job picks|recommended for you|you are receiving|linkedin|indeed|glassdoor|naukri|wellfound|©|"
    r"get the app|learn why|privacy|help center|\W*)$", re.I)
_HEADER = re.compile(r"job alert|\bnew jobs?\b|jobs? (for you|matching|that match|match your|picked|we think|you may|"
                     r"similar)|recommended|top job picks|based on your|here are|startups you follow|opportunities "
                     r"matching|picked for you|you might like|^(hi|hello|dear)\b|unsubscribe|manage (your )?(alerts|"
                     r"settings|preferences)|^(view|see) (all|more)|this email was|you are receiving", re.I)
_ROLE = re.compile(r"\b(engineers?|engineering|developers?|scientists?|architects?|analysts?|managers?|lead|leads|"
                   r"designers?|consultants?|specialists?|researchers?|interns?|internship|directors?|head|vp|"
                   r"officers?|administrators?|strategists?|associates?|executives?|representatives?|recruiters?|"
                   r"writers?|marketers?|programmers?|sde|swe|mle|technologists?|evangelists?|advocates?)\b", re.I)
_META = re.compile(r"\d\s*(\+\s*)?(yrs?|years?|lpa|lacs?|lakhs?|employees|people|applicants?|connections?|alumni)\b|"
                   r"[₹$€£]|\bseed\b|\bseries [a-h]\b|^\(?[wsf]\d{2}\)?$|\b(full|part)[- ]time\b|\bcontract\b|"
                   r"easy apply|easily apply|actively recruiting|early applicant|promoted|★|employer est|"
                   r"\d+(\.\d+)?\s*%|\b(posted|reposted)\b|\bago\b|^experience\b|\bwork here\b", re.I)
_LOCATION = re.compile(r"\b(remote|hybrid|on-?site|india|bengaluru|bangalore|hyderabad|pune|mumbai|delhi|new delhi|"
                       r"gurugram|gurgaon|noida|chennai|kolkata|ahmedabad|kochi|jaipur|indore|coimbatore|singapore|"
                       r"dubai|london|berlin|amsterdam|new york|san francisco|united states|usa|europe|anywhere|"
                       r"worldwide|karnataka|maharashtra|telangana|tamil nadu|haryana|kerala)\b", re.I)
_PART_SEP = re.compile(r"\s+[·•|]\s+")
_DASH = re.compile(r"\s+[-–—]\s+")
_PAREN_META = re.compile(r"\s*\(([^)]*)\)")
_RATING = re.compile(r"\s*\d(\.\d)?\s*★\s*$|\s*★\s*\d(\.\d)?\s*$")
_LABEL = re.compile(r"^(location|company|role|title|job|experience|salary)\s*:\s*", re.I)
_HIRING = re.compile(r"^(?P<company>.+?)\s+is (now )?hiring (an? |for (an? )?)?(?P<title>.+)$", re.I)


@dataclass(frozen=True)
class AlertJob:
    """One posting found in an alert email."""
    title: str
    company: str
    location: str | None
    url: str
    external_id: str
    source: str


def job_link(url: str) -> tuple[str, str, str] | None:
    """(normalized url, external id, source) for a known job link; None for every other link."""
    u = url.strip().rstrip(").,;")
    try:
        host = (urlsplit(u).hostname or "").lower()
    except ValueError:
        return None
    m = re.search(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?#]*-)?(\d{6,})", u, re.I)
    if m and host.endswith("linkedin.com"):
        return f"https://www.linkedin.com/jobs/view/{m.group(1)}/", f"linkedin:{m.group(1)}", "linkedin.com"
    m = re.search(r"[?&]jk=([0-9a-f]{8,})", u, re.I)
    if m and host.endswith("indeed.com"):
        return f"https://www.indeed.com/viewjob?jk={m.group(1)}", f"indeed:{m.group(1)}", "indeed.com"
    m = re.search(r"wellfound\.com/jobs/(\d{4,})", u, re.I)
    if m:
        return f"https://wellfound.com/jobs/{m.group(1)}", f"wellfound:{m.group(1)}", "wellfound.com"
    m = re.search(r"naukri\.com/job-listings-[^?#\s]*?-(\d{9,})", u, re.I)
    if m:
        return u.split("?")[0], f"naukri:{m.group(1)}", "naukri.com"
    m = re.search(r"[?&](?:jl|jobListingId)=(\d{6,})", u, re.I)
    if m and "glassdoor." in host:
        return u.split("#")[0], f"glassdoor:{m.group(1)}", "glassdoor.com"
    for pattern, source in ((r"instahyre\.com/job-(\d{4,})-", "instahyre.com"),
                            (r"workatastartup\.com/jobs/(\d{3,})", "workatastartup.com"),
                            (r"ycombinator\.com/companies/[\w-]+/jobs/([\w-]{5,})", "ycombinator.com"),
                            (r"hirist\.(?:tech|com)/j/[\w-]*?-(\d{5,})\.html", "hirist.tech"),
                            (r"iimjobs\.com/j/[\w-]*?-(\d{5,})\.html", "iimjobs.com"),
                            (r"foundit\.in/job/[\w-]*?-(\d{5,})", "foundit.in"),
                            (r"otta\.com/jobs/([\w-]{5,})", "otta.com"),
                            (r"welcometothejungle\.com/[\w/-]*?/jobs/([\w-]{5,})", "welcometothejungle.com"),
                            (r"cutshort\.io/job/([\w-]{6,})", "cutshort.io")):
        m = re.search(pattern, u, re.I)
        if m:
            return u.split("?")[0].split("#")[0], f"{source.split('.')[0]}:{m.group(1)}", source
    ats, info = detect_ats(u)
    if ats != "other" and info.get("job_id"):
        return u.split("#")[0], f"{ats}:{info.get('board') or ''}:{info['job_id']}", ats
    return None


def _clean(line: str) -> str:
    return " ".join(re.sub(r"^\s*(view job|apply)\s*:?\s*", "", line, flags=re.I).split()).strip(" -·•|:")


def _usable(line: str) -> bool:
    text = line.strip()
    return bool(text) and not _BOILERPLATE.match(text) and not urls(text) and len(text) <= 150


def _split(line: str) -> list[str]:
    """The parts of one posting line ('Company · Seed · 12 employees' -> three parts; 'Title at Company' -> two)."""
    text = _clean(line)
    m = _HIRING.match(text)
    if m and _ROLE.search(m.group("title")):
        return [m.group("title"), m.group("company")]
    if _PART_SEP.search(text):
        return [p.strip() for p in _PART_SEP.split(text) if p.strip()]
    if " @ " in text:
        return [p.strip() for p in text.split(" @ ", 1)]
    at = text.rfind(" at ")
    if at > 0 and _ROLE.search(text[:at]) and not _ROLE.search(text[at + 4:]):
        return [text[:at].strip(), text[at + 4:].strip()]
    if _DASH.search(text):
        return [p.strip() for p in _DASH.split(text) if p.strip()]
    return [text]


def _kind(part: str) -> tuple[str, str]:
    """('title' | 'company' | 'location' | 'meta' | 'skip', the part without labels, ratings and notes)."""
    text = _RATING.sub("", _LABEL.sub("", part)).strip()
    text = _PAREN_META.sub(lambda m: "" if _META.search(m.group(1)) or re.fullmatch(r"[wsf]\d{2}", m.group(1), re.I)
                           else m.group(0), text).strip(" ,;:")
    if not text or _BOILERPLATE.match(text) or _HEADER.search(text) or urls(text) or len(text) > 150:
        return "skip", text
    if _META.search(text):
        return "meta", text
    if _ROLE.search(text):
        return "title", text
    if _LOCATION.search(text) and len(text.split()) <= 6:
        return "location", text
    return "company", text


def _fields(lines: list[str]) -> tuple[str, str, str | None]:
    """(title, company, location) from a posting's lines ('' when a part is missing)."""
    title = company = ""
    location: str | None = None
    for line in lines:
        for part in _split(line):
            kind, text = _kind(part)
            if kind == "title" and not title:
                title = text
            elif kind == "company" and not company:
                company = text
            elif kind == "location" and location is None:
                location = text
    return title, company, location


def _paragraph_before(lines: list[str], start: int, end: int) -> list[str]:
    """The block of non-blank lines right above line `end` (back to `start`), skipping blank lines just above it."""
    out: list[str] = []
    for line in reversed(lines[start:end]):
        if not line.strip():
            if out:
                break
            continue
        if urls(line):
            break
        out.append(line)
    return list(reversed(out))


def _paragraph_after(lines: list[str], start: int) -> list[str]:
    out: list[str] = []
    for line in lines[start:start + 4]:
        if not line.strip() or urls(line):
            break
        out.append(line)
    return out


def parse_alert(body: str) -> list[AlertJob]:
    """Postings in an alert email body, in order, without duplicates."""
    lines = [ln.rstrip() for ln in (body or "").replace("\r\n", "\n").split("\n")]
    found: list[AlertJob] = []
    seen: set[str] = set()
    last_used = -1
    for i, line in enumerate(lines):
        for raw in urls(line):
            link = job_link(raw)
            if link is None:
                continue
            url, ext, source = link
            if ext in seen:
                continue
            rest = _clean(re.sub(r"\(\s*\)|\[\s*\]|<\s*>", " ", line.replace(raw, " ")))
            if rest and _usable(rest) and _kind(rest)[0] == "title":
                title, company, location = _fields([rest] + _paragraph_after(lines, i + 1))
            else:
                title, company, location = _fields(_paragraph_before(lines, last_used + 1, i))
            last_used = i
            if not title or not company:
                continue
            seen.add(ext)
            found.append(AlertJob(title=title[:150], company=company[:120],
                                  location=(location or None) and location[:120], url=url, external_id=ext,
                                  source=source))
    return found


def fallback_id(company: str, title: str, url: str) -> str:
    """A stable external id for a posting without a known job id."""
    digest = hashlib.sha1(f"{company.lower()}|{title.lower()}|{url}".encode()).hexdigest()[:16]
    return f"email:{digest}"


__all__ = ["AlertJob", "fallback_id", "job_link", "parse_alert"]
