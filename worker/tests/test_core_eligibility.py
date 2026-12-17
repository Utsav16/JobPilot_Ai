"""Eligibility rules (hard gate). Locations are modelled on real board strings seen in Dec 2026."""
from __future__ import annotations

import pytest

from jobpilot.screen.eligibility import classify_eligibility, tz_window

PASSING = {"india_ok", "global", "apac"}

# (location_text, description, remote_flag, expected code)
CASES = [
    # India, any form
    ("Bengaluru, Karnataka, India", "", None, "india_ok"),
    ("Bangalore", "", None, "india_ok"),
    ("Hyderabad, Telangana", "", None, "india_ok"),
    ("Remote - India", "", True, "india_ok"),
    ("India (Remote)", "", None, "india_ok"),
    ("IN-Bengaluru", "", None, "india_ok"),
    ("Pune or Bangalore, India", "", None, "india_ok"),
    ("San Francisco, CA | Bengaluru, India", "", None, "india_ok"),
    ("Remote, Canada; Remote, India; Remote, United States", "", True, "india_ok"),
    ("Delhi-NCR", "", None, "india_ok"),
    ("Gurugram, India", "", None, "india_ok"),
    ("Mumbai / Bangalore", "", None, "india_ok"),
    ("Chennai, Tamil Nadu", "", None, "india_ok"),
    ("Hybrid - Noida", "", None, "india_ok"),
    ("Remote (IST)", "", True, "india_ok"),
    ("Remote", "We're hiring engineers in India to join our Bengaluru team.", True, "india_ok"),
    ("Remote", "This role is based in our Hyderabad office.", True, "india_ok"),
    ("Remote", "Open to candidates in India and Singapore.", True, "india_ok"),
    ("Remote: India, Singapore", "", True, "india_ok"),
    ("Mumbai, India or REMOTE (IST ±3h)", "", True, "india_ok"),
    # APAC
    ("APAC", "", None, "apac"),
    ("APAC - Remote", "", True, "apac"),
    ("Remote - Asia Pacific", "", True, "apac"),
    ("Remote", "Candidates in the APAC region are welcome.", True, "apac"),
    ("Remote", "Team works across UTC+0 to UTC+8.", True, "apac"),
    ("Singapore | APAC", "", None, "apac"),
    # worldwide
    ("Remote (Worldwide)", "", True, "global"),
    ("Anywhere", "", None, "global"),
    ("Global - Remote", "", True, "global"),
    ("Remote", "We hire from anywhere in the world.", True, "global"),
    ("Remote", "Location: anywhere. We are a fully distributed team.", True, "global"),
    ("London | Remote (Worldwide)", "", True, "global"),
    # US / North America
    ("Remote (US only)", "", True, "us_only"),
    ("US-Remote", "", True, "us_only"),
    ("Remote - Anywhere in the US", "", True, "us_only"),
    ("San Francisco, CA", "", None, "us_only"),
    ("New York, NY; Seattle, WA", "", None, "us_only"),
    ("Indianapolis, IN", "", None, "us_only"),                  # IN = Indiana, not India
    ("West Lafayette, Indiana, United States", "", None, "us_only"),
    ("Georgia, USA, Remote", "", True, "us_only"),             # the US state
    ("Canada (Remote); United States (Remote)", "", True, "us_only"),
    ("CA-Toronto; CA-Remote", "", True, "us_only"),           # Canada, grouped with US ("US/Canada")
    ("Toronto, ON", "", None, "us_only"),
    ("Lehi, UT or Remote", "", True, "us_only"),
    ("Remote-Friendly, United States", "", True, "us_only"),
    ("Washington, DC", "", None, "us_only"),
    ("Remote (Americas)", "", True, "us_only"),
    ("Remote, US; Remote, UK", "", True, "us_only"),           # mixed: labelled by the first region
    ("Remote", "Candidates must be based in the US or Canada.", True, "us_only"),
    ("Remote", "You must reside in the United States.", True, "us_only"),
    ("Remote", "Candidates must be based in the U.S. to be considered.", True, "us_only"),
    ("Remote", "This position requires an active security clearance.", True, "us_only"),
    ("Remote", "You must be authorized to work in the United States.", True, "us_only"),
    ("Remote", "Must be able to work within UTC-8 to UTC-5.", True, "us_only"),
    # Europe / UK
    ("Remote - EU", "", True, "eu_only"),
    ("EMEA - Remote", "", True, "eu_only"),
    ("London, United Kingdom", "", None, "eu_only"),
    ("Berlin, Germany (Hybrid)", "", None, "eu_only"),
    ("Paris, France", "", None, "eu_only"),
    ("HYBRID (Berlin) or REMOTE (CET ±2h)", "", True, "eu_only"),
    ("Amsterdam, The Netherlands; Germany, Remote; London, United Kingdom", "", True, "eu_only"),
    ("Remote", "Applicants must be based in the EU and have the right to work in the EU.", True, "eu_only"),
    ("Berlin, DE", "", None, "eu_only"),                        # DE = Germany here, not Delaware
    # elsewhere
    ("Singapore", "", None, "onsite_other"),
    ("Tokyo, Japan", "", None, "onsite_other"),
    ("Tel Aviv, IL", "", None, "onsite_other"),                 # IL = Israel here, not Illinois
    ("BR-Brazil-Remote", "", True, "onsite_other"),
    ("Remote - LATAM", "", True, "onsite_other"),
    ("Sydney, Australia (Remote)", "", True, "onsite_other"),
    ("Dubai, UAE", "", None, "onsite_other"),
    ("Remote (Worldwide, excluding India)", "", True, "onsite_other"),
    # unclear
    ("Remote", "", True, "unclear"),
    ("", "", None, "unclear"),
    ("Multiple Locations", "", None, "unclear"),
    ("Remote", "We are a global company with customers in 40 countries.", True, "unclear"),
    ("Remote", "We hire globally. Must reside in the US.", True, "unclear"),   # conflicting statements
    ("Remote", "We are unable to sponsor visas.", True, "unclear"),
]


# Regressions from the Dec 2026 audit of real board data (docs/TUNING.md), rewritten with fictional wording.
REGRESSIONS = [
    # places that were missing from the vocabulary (were "unclear")
    ("Kuwait City, Kuwait", "", None, "onsite_other"),
    ("Amman, Jordan (On-site)", "", False, "onsite_other"),
    ("Belgrade | Serbia", "", None, "eu_only"),
    ("Lausanne, Switzerland", "", None, "eu_only"),
    # role-specific India statements the description rules used to miss (were false rejects)
    ("Singapore", "Serve clients from the Jakarta hub, or work remotely from New Zealand or India.", None,
     "india_ok"),
    ("Seoul, South Korea", "Open as a remote role for those based in India; otherwise from our Seoul office.",
     None, "india_ok"),
    ("Remote", "We are hiring our first sales engineer in India.", True, "india_ok"),
    ("Remote", "The position will be remote and based in India.", True, "india_ok"),
    ("Remote", "We are not hiring in India for this role.", True, "onsite_other"),
    ("Remote", "Candidates based in India will not be considered.", True, "onsite_other"),
    # ...without turning team, travel and office-perk mentions into eligibility
    ("Mountain View (Hybrid)", "You will pair with engineers across Austin, Lisbon and India.", False, "us_only"),
    ("Tokyo, Japan", "Expect regular trips to India to meet partners.", None, "onsite_other"),
    ("San Mateo, CA", "You can work from our Lisbon or India office for a few weeks a year.", None, "us_only"),
    # a time-zone overlap is a working-hours constraint, not a place of residence (were eu_only / us_only)
    ("REMOTE (3h overlap with CET)", "", True, "global"),
    ("Denver, CO (office preferred) | Remote possible with 3+ hours of overlap with US Eastern time", "", True,
     "global"),
    ("Remote (US) | 4h overlap with PT", "", True, "us_only"),
    ("REMOTE (Americas or Europe time zones)", "", True, "us_only"),
    # an APAC-only location pinned to one country by the description (was a false accept)
    ("APAC - Remote", "This role is based out of Tokyo and supports the wider region.", True, "onsite_other"),
    ("APAC - Remote", "This role is based in India and covers the whole region.", True, "india_ok"),
    ("APAC", "Our team supports customers across the region.", None, "apac"),
]


@pytest.mark.parametrize("location, description, remote, expected", CASES + REGRESSIONS)
def test_eligibility_table(location, description, remote, expected):
    result = classify_eligibility(location, description, remote)
    assert result.code == expected, f"{location!r} / {description!r} -> {result.code}: {result.reason}"
    assert result.reason                                      # always a plain-English reason


def test_case_table_is_large_and_covers_every_code():
    assert len(CASES) >= 40
    assert {c[3] for c in CASES} == {"india_ok", "apac", "global", "us_only", "eu_only", "onsite_other", "unclear"}


def test_reasons_quote_the_evidence():
    r = classify_eligibility("Remote", "Great team. Candidates must be based in the US or Canada. Apply now.", True)
    assert "must be based in the US" in r.reason and "Great team" not in r.reason
    assert "Bengaluru" in classify_eligibility("Bengaluru, India", "").reason
    assert "visa" in classify_eligibility("Remote", "We are unable to sponsor visas.", True).reason


def test_location_beats_description_boilerplate():
    # Multi-location posts often carry US work-authorisation boilerplate; a listed Indian office still counts.
    r = classify_eligibility("San Francisco, CA | Bengaluru, India", "You must be authorized to work in the US.")
    assert r.code == "india_ok"
    assert classify_eligibility("Remote (US)", "We hire globally.", True).code == "us_only"


def test_pronoun_us_is_not_the_country():
    assert classify_eligibility("Remote", "Join us! Work with us from anywhere in the world.", True).code == "global"


@pytest.mark.parametrize("text, window", [
    ("UTC-8 to UTC-5", (-8, -5)),
    ("GMT+0 - GMT+8", (0, 8)),
    ("CET ±2h", (-1, 3)),
    ("within 3 hours of EST", (-8, -2)),
    ("UTC+05:30 to UTC+09:00", (5.5, 9)),
])
def test_tz_window(text, window):
    lo, hi, _ = tz_window(text)
    assert (lo, hi) == window


def test_passing_set_matches_default_preferences():
    from jobpilot.config import Preferences
    assert set(Preferences().eligible) == PASSING
