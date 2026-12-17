"""An application waiting for the owner's answer is undecided, never "skipped by owner" (real-run regression,
17 Dec 2026: a Greenhouse form with a required question the agent could not answer closed the package)."""
from jobpilot.agent.package import Items, decision


def _items(app_status, outreach=()):
    return Items(package={}, resume={"status": "draft"}, application={"status": app_status},
                 outreach=[{"status": s, "channel": "email"} for s in outreach])


def test_needs_human_or_failed_before_approval_is_undecided():
    assert decision(_items("needs_human")) is None
    assert decision(_items("failed")) is None
    assert decision(_items("prepared")) is None


def test_only_the_owners_withdrawal_or_approval_decides():
    assert decision(_items("withdrawn")) == "skipped"
    assert decision(Items(package={}, resume={"status": "approved"}, application={"status": "approved"})) == "approved"
    assert decision(_items("withdrawn", outreach=("skipped",))) == "skipped"
