"""Tuned rule (docs/TUNING.md): a stale or much-reposted posting is never "verified", however strong the rest is."""
from jobpilot.verify import scoring


def _strong(extra):
    base = [{"signal": "ats_official", "value": "the company's own board", "weight": 0.40},
            {"signal": "domain_mx", "value": True, "weight": 0.10},
            {"signal": "domain_age_days", "value": 3000, "weight": 0.15}]
    return base + extra


def test_fresh_strong_posting_is_verified():
    verdict, score = scoring.decide(_strong([{"signal": "posting_age_days", "value": 12, "weight": 0.05}]))
    assert verdict == "verified" and score >= scoring.VERIFIED_AT


def test_old_or_reposted_posting_is_never_verified():
    old = scoring.decide(_strong([{"signal": "posting_age_days", "value": 1640, "weight": 0.0}]))
    reposted = scoring.decide(_strong([{"signal": "reposts", "value": 3, "weight": 0.0}]))
    assert old[0] == "suspicious" and reposted[0] == "suspicious"
    assert scoring.decide(_strong([{"signal": "reposts", "value": 2, "weight": 0.0}]))[0] == "verified"
    assert scoring.decide(_strong([{"signal": "posting_age_days", "value": True, "weight": 0.0}]))[0] == "verified"
