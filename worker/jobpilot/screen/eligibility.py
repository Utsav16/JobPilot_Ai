"""Can the owner (based in India) take this job? The hard gate of the screener.

Codes (schema `jobs.eligibility`): india_ok · global · apac pass by default (`preferences.eligible`);
us_only · eu_only · onsite_other fail; unclear fails too unless the owner adds it to `eligible`.

Order of evidence, strongest first:
 1. an explicit exclusion ("excluding India");
 2. India in the location field (any of several listed locations is enough: "San Francisco | Bengaluru");
 3. a clear India statement in the description ("open to candidates in India", "based in our Hyderabad office");
 4. worldwide / APAC wording in the location field ("Remote (Worldwide)", "APAC - Remote"), unless an APAC-only
    location is pinned down by the description ("this role is based out of Singapore");
 5. a remote part whose only constraint is a working-hours overlap ("REMOTE (3h overlap with CET)", "remote possible
    with 3+ hours of overlap with US Eastern time"): an overlap names hours, not a place of residence, so it is worldwide;
 6. any other named region in the location field ("Remote - US", "London", "Tokyo", "Lehi, UT or Remote");
 7. only when the location names no region: time-zone windows and residency phrases in the description
    ("must be based in the US", "anywhere in the world", "UTC-8 to UTC-5");
 8. otherwise unclear (a bare "Remote" is NOT treated as worldwide: most such posts mean remote-in-one-country).
The location field wins over description wording because descriptions carry company-wide boilerplate.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..collect.geo import REGION_LABELS, LocationScan, scan_location
from ..collect.text import one_line

IST_OFFSET = 5.5


@dataclass(frozen=True)
class Eligibility:
    code: str
    reason: str


# ---------------------------------------------------------------------------------------- description phrases
_INDIA_CITY = (r"india|bengaluru|bangalore|hyderabad|pune|mumbai|delhi|new delhi|gurugram|gurgaon|noida|chennai|"
               r"kolkata|ahmedabad|kochi|jaipur")
RE_INDIA_EXCLUDED = re.compile(r"(?i:\b(excluding|except|exclude|not\s+(open|available)\s+(to|for|in)|"
                               r"cannot\s+hire\s+in|unable\s+to\s+hire\s+in|not\s+(currently\s+)?(hiring|recruiting)"
                               r"\s+(in|from))\s+(candidates\s+(in|from)\s+)?india\b"
                               r"|\b(candidates|applicants)\s+(based\s+|located\s+)?(in|from)\s+india\s+(are|will)\s+not\s+"
                               r"(be\s+)?(eligible|considered)\b)")
# "India", or a short list of capitalised places that includes it ("Australia or India", "Singapore, Australia and India").
_INDIA_IN_LIST = (r"(?:(?-i:[A-Z][a-z]+)(?:\s+(?-i:[A-Z][a-z]+))?(?:,\s*|\s+or\s+|\s+and\s+|\s*/\s*)){0,3}"
                  r"(?:" + _INDIA_CITY + r")")
RE_DESC_INDIA = re.compile(
    r"(?i:\b(candidates|applicants|engineers|people|talent|team\s+members|you|those|anyone|someone|individuals|"
    r"professionals)\s+(who\s+are\s+)?(currently\s+)?(based|located|living|residing)\s+in\s+" + _INDIA_IN_LIST + r"\b"
    r"|\b(open\s+to|welcome)\s+(candidates\s+|applicants\s+|engineers\s+|talent\s+|people\s+)?"
    r"(from|in|across)\s+india\b"
    r"|\b(hiring|hire|recruiting|recruit)\s+(an?\s+|our\s+(first\s+)?)?([\w/&-]+\s+){0,3}?(from|in|across)\s+india\b"
    r"|\b(remote|remotely|work)\s+(from|within|in|anywhere\s+in)\s+" + _INDIA_IN_LIST + r"\b"
    r"|\bremote\s+(opportunity|role|position|job)\s+(in|from|within)\s+india\b"
    r"|\bindia[\s-]based\s+(role|position|candidates|team|engineers|hire)"
    r"|\b(this|the)\s+(role|position|job)\s+(is|can\s+(also\s+)?be|will\s+be)\s+(fully\s+remote\s+|remote,?\s+(and\s+)?)?"
    r"(based\s+)?(in|out\s+of|from)\s+(our\s+)?(" + _INDIA_CITY + r")\b"
    r"|\b(" + _INDIA_CITY + r")[\s-]based\s+(role|position|hire|team)\b)")
# "this role is based out of Singapore", "requires candidates to be based in the Singapore area": pins an APAC-only
# location field to one place.
RE_ROLE_BASED = re.compile(
    r"(?i:\b(?:this\s+|the\s+)?(?:role|position|job)\s+(?:is|will\s+be)\s+(?:primarily\s+|currently\s+)?based\s+"
    r"(?:in|out\s+of|at)\s+(?:our\s+)?(?:office\s+in\s+)?"
    r"|\brequires?\s+(?:the\s+)?candidates?\s+to\s+be\s+based\s+in\s+(?:the\s+)?)"
    r"(?P<place>(?-i:[A-Z][\w'-]*(?:[ -][A-Z][\w'-]*){0,3}))")
RE_DESC_GLOBAL = re.compile(
    r"(?i:\banywhere\s+in\s+the\s+world\b|\bfrom\s+anywhere\b(?!\s+in\s+(the\s+)?(us|u\.s\.|usa|united\s+states|"
    r"eu|europe|uk|canada|north\s+america))|\bwork\s+from\s+anywhere\b"
    r"|\b(we\s+)?(hire|hiring|recruit)\s+(globally|worldwide|internationally|from\s+anywhere|anywhere)\b"
    r"|\bopen\s+to\s+(candidates|applicants|people|talent|engineers)\s+(worldwide|globally|anywhere|from\s+(any|all)"
    r"\s+countr(y|ies)|across\s+the\s+(globe|world))\b"
    r"|\b(fully\s+)?remote[\s,-]+(global|worldwide|anywhere)\b|\blocation\s*:\s*(anywhere|worldwide|global)\b"
    r"|\b(any|every)\s+time\s*zone\b|\b(team|employees|people)\s+(members\s+)?(in|across)\s+\d{2,3}\+?\s+countries\b)")
RE_DESC_APAC = re.compile(r"(?i:\b(within|in|across|from)\s+(the\s+)?(apac|asia[\s-]pacific|asia)\b"
                          r"|\b(apac|asia[\s-]pacific)\s+(region|time\s*zones?|candidates)\b)")
# "US" is case-sensitive (the pronoun "us" is everywhere); "U.S." needs a look-ahead because \b fails after a dot.
_US = r"(?:USA|US|U\.S\.(?:A\.)?|(?i:united\s+states(?:\s+of\s+america)?))(?![A-Za-z])"
RE_DESC_US = re.compile(
    r"(?i:\b(must|need\s+to|required\s+to|should|will\s+need\s+to)\s+(currently\s+)?(be\s+)?(located|based|reside|"
    r"residing|living|live)\s+(in|within)\s+(the\s+)?(continental\s+)?)(?:" + _US + r"|(?i:north\s+america|canada)\b)"
    r"|\b" + _US + r"[\s-]+(?i:(based\s+)?(residents?|citizens?|candidates?|applicants?)\s+only)\b"
    r"|(?i:\bonly\s+(considering|accepting|hiring|open\s+to)\s+[^.\n]{0,40}\b(in|from)\s+the\s+)" + _US +
    r"|\b(?:US|U\.S\.)\s+(?i:citizenship\s+(is\s+)?required)|(?i:\bmust\s+be\s+an?\s+)(?:US|U\.S\.)\s+(?i:citizen)"
    r"|(?i:\b(active\s+)?(security\s+clearance|ts/sci|top\s+secret\s+clearance)\b)")
RE_DESC_US_WORK_AUTH = re.compile(
    r"(?i:\b(authori[sz]ed|authori[sz]ation|eligible|legally\s+(able|permitted))\s+to\s+work\s+in\s+the\s+)" + _US)
RE_DESC_EU = re.compile(
    r"(?i:\b(must|need\s+to|required\s+to|should)\s+(currently\s+)?(be\s+)?(located|based|reside|residing|living|"
    r"live)\s+(in|within)\s+(the\s+)?(eu|european\s+union|europe|eea|uk|united\s+kingdom|emea)\b"
    r"|\bright\s+to\s+work\s+in\s+the\s+(uk|eu|european\s+union|eea)\b|\b(eu|uk|eea)\s+work\s+(permit|authori[sz]ation)\b"
    r"|\b(eu|uk|europe)[\s-]based\s+(candidates\s+)?only\b|\beuropean\s+time\s*zones?\b)")
RE_NO_SPONSOR = re.compile(r"(?i:\b(unable|not\s+able|cannot|can't|do\s+not|don't|will\s+not|won't|not)\s+(to\s+)?"
                           r"(provide\s+|offer\s+|currently\s+)?(visa\s+|work\s+permit\s+)?sponsor)")

# ---------------------------------------------------------------------------------------- time zones
_TZ_OFFSETS = {"utc": 0, "gmt": 0, "wet": 0, "bst": 1, "cet": 1, "cest": 2, "eet": 2, "ist": 5.5, "sgt": 8,
               "jst": 9, "aest": 10, "est": -5, "edt": -4, "et": -5, "cst": -6, "cdt": -5, "ct": -6, "mst": -7,
               "mdt": -6, "mt": -7, "pst": -8, "pdt": -7, "pt": -8}
_OFFSET = r"([+\-−–]\s*\d{1,2}(?::?\d{2})?)"
RE_TZ_RANGE = re.compile(r"\b(?:utc|gmt)\s*" + _OFFSET + r"\s*(?:to|-|–|—|through|and)\s*(?:utc|gmt)?\s*" + _OFFSET,
                         re.I)
RE_TZ_PLUSMINUS = re.compile(r"\b(" + "|".join(sorted(_TZ_OFFSETS, key=len, reverse=True)) + r")\s*"
                             r"(?:±|\+/-|\+-|\+/−)\s*(\d{1,2})\s*(?:h\b|hrs?\b|hours?\b)?", re.I)
RE_TZ_WITHIN = re.compile(r"\bwithin\s+(\d{1,2})\s*(?:h|hrs?|hours?)\s+(?:of|from)\s+(?:the\s+)?(" +
                          "|".join(sorted(_TZ_OFFSETS, key=len, reverse=True)) + r")\b", re.I)


def _offset(text: str) -> float:
    s = text.replace("−", "-").replace("–", "-").replace(" ", "")
    sign = -1 if s.startswith("-") else 1
    s = s.lstrip("+-")
    hours, _, minutes = s.partition(":")
    if not minutes and len(hours) > 2:          # "+0530"
        hours, minutes = hours[:-2], hours[-2:]
    return sign * (int(hours) + (int(minutes) / 60 if minutes else 0))


def tz_window(text: str) -> tuple[float, float, str] | None:
    """(lowest, highest UTC offset, matched text) for 'UTC-8 to UTC-5', 'CET ±2h', 'within 3 hours of EST'."""
    m = RE_TZ_RANGE.search(text)
    if m:
        a, b = _offset(m.group(1)), _offset(m.group(2))
        return min(a, b), max(a, b), m.group(0)
    m = RE_TZ_PLUSMINUS.search(text)
    if m:
        center, spread = _TZ_OFFSETS[m.group(1).lower()], float(m.group(2))
        return center - spread, center + spread, m.group(0)
    m = RE_TZ_WITHIN.search(text)
    if m:
        spread, center = float(m.group(1)), _TZ_OFFSETS[m.group(2).lower()]
        return center - spread, center + spread, m.group(0)
    return None


def _tz_verdict(lo: float, hi: float, matched: str) -> Eligibility:
    if lo <= IST_OFFSET <= hi:
        return Eligibility("apac", f'Time-zone window includes India (UTC+5:30): "{matched}"')
    if hi <= -2:
        return Eligibility("us_only", f'Time-zone window is in the Americas: "{matched}"')
    if lo >= -2 and hi <= 4:
        return Eligibility("eu_only", f'Time-zone window is Europe/Africa: "{matched}"')
    return Eligibility("onsite_other", f'Time-zone window excludes India: "{matched}"')


# ---------------------------------------------------------------------------------------- verdicts
def _quote(m: re.Match[str], text: str) -> str:
    """The sentence (or line) that contains the match: the evidence the owner will want to see."""
    starts = [text.rfind(sep, 0, m.start()) for sep in (". ", "\n", "; ", "! ", "? ")]
    start = max(starts) + 1 if max(starts) >= 0 else 0
    ends = [i for i in (text.find(sep, m.end()) for sep in (". ", "\n", "; ", "! ", "? ")) if i != -1]
    end = min(ends) + 1 if ends else len(text)
    return one_line(text[start:end].strip(" .;"), 120)


def _restricted_verdict(scan: LocationScan, remote: bool) -> Eligibility:
    """The location names regions, none of them India/APAC/worldwide."""
    regions = list(scan.restricted)
    names = [n for r in regions for n in scan.restricted[r]][:4]
    first = scan.first_restricted() or regions[0]
    if set(regions) <= {"us", "canada", "americas"}:
        code = "us_only"
    elif set(regions) <= {"europe"}:
        code = "eu_only"
    else:
        code = {"us": "us_only", "canada": "us_only", "americas": "us_only", "europe": "eu_only"}.get(first,
                                                                                                     "onsite_other")
    where = ", ".join(dict.fromkeys(REGION_LABELS[r] for r in regions))
    mode = "Remote" if remote else "On-site/hybrid"
    if remote and scan.bare_remote and not any(scan.restricted.get(r) for r in ("other", "latam")):
        mode = "Remote (region not stated) or on-site"
    return Eligibility(code, f"{mode} in {where}: {', '.join(names)}")


def _role_base(desc: str, remote: bool) -> Eligibility | None:
    """An APAC-only location pinned to one non-Indian place by the description ("based out of Singapore")."""
    m = RE_ROLE_BASED.search(desc)
    if not m:
        return None
    place = scan_location(m.group("place"))
    if place.india or place.apac or place.global_ or not place.restricted:
        return None
    code = _restricted_verdict(place, remote).code
    return Eligibility(code, f'APAC location, but the description pins it: "{_quote(m, desc)}"')


def _description_verdict(desc: str, remote: bool, location: str) -> Eligibility:
    """The location names no region: use description phrases."""
    us, eu = RE_DESC_US.search(desc), RE_DESC_EU.search(desc)
    glob, apac = RE_DESC_GLOBAL.search(desc), RE_DESC_APAC.search(desc)
    if us and glob:
        return Eligibility("unclear", f'Conflicting: "{_quote(glob, desc)}" vs "{_quote(us, desc)}"')
    if us:
        return Eligibility("us_only", f'Description: "{_quote(us, desc)}"')
    if eu:
        return Eligibility("eu_only", f'Description: "{_quote(eu, desc)}"')
    if glob:
        return Eligibility("global", f'Description: "{_quote(glob, desc)}"')
    if apac:
        return Eligibility("apac", f'Description: "{_quote(apac, desc)}"')
    auth = RE_DESC_US_WORK_AUTH.search(desc)
    if auth:
        return Eligibility("us_only", f'Description requires US work authorisation: "{_quote(auth, desc)}"')
    note = "; says no visa sponsorship" if RE_NO_SPONSOR.search(desc) else ""
    if remote:
        return Eligibility("unclear", f"Remote, but the region is not stated{note}")
    if not location:
        return Eligibility("unclear", f"No location given{note}")
    return Eligibility("unclear", f"Location not recognised: {one_line(location, 60)}{note}")


def classify_eligibility(location_text: str | None, description: str | None = "",
                         remote_flag: bool | None = None) -> Eligibility:
    """Eligibility code + plain-English reason for one job (see module docstring for the rules)."""
    location = re.sub(r"\s+", " ", (location_text or "").replace("–", "-").replace("—", "-")).strip()
    desc = description or ""
    scan = scan_location(location)
    remote = remote_flag is True or scan.remote
    excluded = RE_INDIA_EXCLUDED.search(location) or RE_INDIA_EXCLUDED.search(desc)
    if excluded:
        base = _restricted_verdict(scan, remote) if scan.restricted else None
        code = base.code if base else "onsite_other"
        return Eligibility(code, f'India is excluded: "{one_line(excluded.group(0), 60)}"')
    if scan.india:
        mode = " (remote)" if remote else ""
        return Eligibility("india_ok", f"Location includes India: {', '.join(scan.india[:3])}{mode}")
    m = RE_DESC_INDIA.search(desc)
    if m:
        return Eligibility("india_ok", f'Description: "{_quote(m, desc)}"')
    if scan.global_:
        return Eligibility("global", f"Worldwide: {location}")
    if scan.apac:
        pinned = _role_base(desc, remote) if not scan.restricted else None
        return pinned or Eligibility("apac", f"APAC: {location}")
    if scan.overlap and scan.remote and scan.bare_remote:
        where = f"; or on-site/hybrid in {_restricted_verdict(scan, False).reason.split(' in ', 1)[-1]}" \
            if scan.restricted else ""
        return Eligibility("global", f'Remote with a working-hours overlap, not a location: "{scan.overlap[0]}"'
                                     f"{where}")
    if scan.restricted:
        return _restricted_verdict(scan, remote)
    window = tz_window(location) or tz_window(desc)
    if window:
        return _tz_verdict(*window)
    return _description_verdict(desc, remote, location)
