"""Minimum years-of-experience parser."""
from __future__ import annotations

import pytest

from jobpilot.screen.yoe import parse_yoe_min, yoe_mentions

CASES = [
    ("3+ years of experience building ML systems", 3.0),
    ("2-4 years of experience in software engineering", 2.0),
    ("At least five years of professional experience", 5.0),
    ("• 5+ years in backend engineering\n• 2+ years with LLMs", 5.0),
    ("Minimum of 3 years experience with Python", 3.0),
    ("3 or more years of relevant experience", 3.0),
    ("three (3) years of experience in a customer-facing role", 3.0),
    ("You have 1+ yrs of hands-on experience with Python.", 1.0),
    ("4–6 years of experience shipping products", 4.0),
    ("2 to 4 years of experience", 2.0),
    ("Requirements:\n• 3+ years of experience\nNice to have:\n• 7+ years of experience", 3.0),
    ("Experience: 6+ years", 6.0),
    ("Ideally 4+ years of experience with distributed systems.", 4.0),     # only a preferred number: still the bar
    ("We need someone with 2.5 years of experience in data engineering.", 2.5),
    ("Founded 10 years ago, we serve 500 customers.", None),
    ("A 4-year degree in computer science or equivalent.", None),
    ("We have been building for 15 years.", None),
    ("Our 401(k) plan matches 4% and vests over 3 years.", None),
    ("We are an equal opportunity employer.\n• 6+ years of experience with Python", 6.0),
    ("We are an equal opportunity employer with 25 years of history.", None),
    ("No experience requirement is mentioned here.", None),
    ("", None),
    # Regressions from the Dec 2026 audit of real postings (docs/TUNING.md), rewritten with fictional wording.
    # alternatives: the easiest path is the bar (was the largest number)
    ("• Ideal background: 2+ years as a deployment lead OR 2+ years at an early-stage startup. "
     "(Alternatively: 6+ years in a senior delivery role.)", 2.0),
    ("• 1-2 years shipping LLM features or 3-4 years of classic ML work", 1.0),
    ("• Ideally 6+ years in a customer-facing role with 3+ years in pre-sales or 9+ years of software development "
     "experience.", 6.0),
    ("• 8+ years of engineering experience, including 2+ years with LLMs", 8.0),   # "including" is no alternative
    ("• 2+ years in a customer-facing role (support, solutions, or sales engineering). We'll consider 1 year for "
     "a strong builder.", 2.0),                                                # an "or" in the previous sentence
    # "in lieu of a degree" is an alternative to the degree, not a bar
    ("• Bachelor's degree in a technical field; OR 5+ years of professional experience in lieu of a degree.\n"
     "• 1+ years of Python experience.", 1.0),
    ("• Bachelor's degree in a technical field; OR 5+ years of professional experience in lieu of a degree.", None),
    # requirements the filters used to drop
    ("4+ years in insurtech, available within 30 days.", 4.0),               # "within" belongs to the next clause
    ("We need 2+ years shipping with language models in production.", 2.0),
    ("6+ years in recommender systems, owning models end to end.", 6.0),
    ("25 years of innovation in payments.", None),                            # company history, no "+"
]


@pytest.mark.parametrize("text, expected", CASES)
def test_parse_yoe_min(text, expected):
    assert parse_yoe_min(text) == expected


def test_mentions_mark_preferred_sections():
    mentions = yoe_mentions("What you need:\n• 3+ years of experience\nBonus points:\n• 8+ years of experience")
    assert [(m.low, m.preferred) for m in mentions] == [(3.0, False), (8.0, True)]
    assert all(m.snippet for m in mentions)


def test_none_input():
    assert parse_yoe_min(None) is None
