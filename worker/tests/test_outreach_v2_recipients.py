"""Outreach v2 recipients: at most 2 people, decision-makers first by company size, email only to allowed
addresses (recipients.email_ok), LinkedIn links as a manual fallback (never fetched)."""
from __future__ import annotations

import pytest

from ai_fakes import MemoryStore, make_settings, seed_company
from jobpilot.outreach import pick_contact, pick_people
from jobpilot.outreach.contacts import linkedin_link, size_bucket


@pytest.fixture()
def env(tmp_path):
    return make_settings(tmp_path), MemoryStore()


def person(store, company, name, title, email=None, status=None, source=None, **kw):
    row = {"company_id": company["id"], "name": name, "title": title, "email": email, "email_status": status,
           "source": source, **kw}
    return store.insert("contacts", [row])[0]


def names(chosen):
    return [r.contact["name"] for r in chosen]


@pytest.mark.parametrize("hint,bucket", [("35", "small"), ("11-50", "small"), ("51-200", "mid"), ("120", "mid"),
                                         ("1,000+", "large"), (None, "small"), ("unknown", "small")])
def test_size_buckets(hint, bucket):
    assert size_bucket({"size_hint": hint}) == bucket


def test_small_company_founder_first_then_hiring_manager_and_at_most_two(env):
    settings, store = env
    co = seed_company(store, size_hint="35")
    person(store, co, "Lena Fox", "Engineering Manager", "lena@acme.example", "verified")
    person(store, co, "Dan Cole", "CEO", "dan@acme.example", "verified")
    person(store, co, "Priya Menon", "Co-founder & CTO", "priya@acme.example", "verified")
    person(store, co, "Sam Lee", "Staff Engineer", "sam@acme.example", "verified")
    chosen, skipped = pick_people(store, settings, co["id"])
    assert names(chosen) == ["Dan Cole", "Priya Menon"] and {r.channel for r in chosen} == {"email"}
    reasons = {s["reason"] for s in skipped}
    assert "at most 2 people per company" in reasons and "not a decision-maker for this role" in reasons


def test_mid_and_large_companies_follow_the_find_people_playbook(env):
    settings, store = env
    mid = seed_company(store, name="Mid Co", size_hint="51-200")
    person(store, mid, "Ana Ruiz", "CEO", "ana@mid.example", "verified")
    person(store, mid, "Tom Ade", "Head of AI", "tom@mid.example", "verified")
    assert names(pick_people(store, settings, mid["id"])[0]) == ["Tom Ade", "Ana Ruiz"]
    big = seed_company(store, name="Big Co", size_hint="5000+")
    person(store, big, "Kim Ng", "Founder", "kim@big.example", "verified")
    person(store, big, "Raj Iyer", "Technical Recruiter", "raj@big.example", "verified")
    person(store, big, "Mei Lin", "Hiring Manager, Applied AI", "mei@big.example", "verified")
    assert names(pick_people(store, settings, big["id"])[0]) == ["Mei Lin", "Raj Iyer"]
    small = seed_company(store, name="Small Co", size_hint="20")
    person(store, small, "Rita Roy", "Talent Partner", "rita@small.example", "verified")
    assert pick_people(store, settings, small["id"])[0] == []          # recruiters only for large companies


@pytest.mark.parametrize("status,source,ok", [
    ("verified", "hunter", True),
    ("risky", "pattern+mx", False),
    ("invalid", "hunter", False),
    ("unknown", "team_page", True),         # legacy row from a proven source (CONTRACTS §22)
    (None, "manual", True),                 # v1 rows: no status, entered by the owner
    ("unknown", "hunter", False),
    ("unknown", None, False),
])
def test_only_allowed_addresses_get_the_email_channel(env, status, source, ok):
    settings, store = env
    co = seed_company(store)
    person(store, co, "Priya Menon", "CTO", "priya@acme.example", status, source)
    chosen, skipped = pick_people(store, settings, co["id"])
    if ok:
        assert [r.channel for r in chosen] == ["email"] and chosen[0].to_email == "priya@acme.example"
    else:
        assert chosen == [] and skipped and skipped[0]["contact_id"]


def test_someone_who_wrote_to_the_owner_may_be_emailed(env):
    settings, store = env
    co = seed_company(store)
    person(store, co, "Priya Menon", "CTO", "priya@acme.example", "unknown", "hunter")
    store.insert("messages", [{"direction": "in", "gmail_message_id": "in-1", "from_addr": "Priya <Priya@Acme.example>"}])
    chosen, _ = pick_people(store, settings, co["id"])
    assert chosen[0].channel == "email" and chosen[0].reason == "this person emailed the owner"


def test_no_usable_email_but_a_linkedin_link_means_a_manual_linkedin_draft(env):
    settings, store = env
    co = seed_company(store)
    person(store, co, "Priya Menon", "CEO", "priya@acme.example", "risky", "pattern+mx",
           profile_urls=[{"url": "https://www.linkedin.com/in/priya-menon-example", "snippet": "CEO at Acme"}])
    person(store, co, "Dan Cole", "CTO", None, None, "search",
           profile_urls=["https://github.com/dancole-example", "https://in.linkedin.com/in/dan-cole-example"])
    person(store, co, "Eve Doe", "Head of Engineering", None, None, "search",
           profile_urls=["https://linkedin.com.evil.example/in/eve"])
    chosen, skipped = pick_people(store, settings, co["id"])
    assert [(r.contact["name"], r.channel, r.to_email) for r in chosen] == [
        ("Priya Menon", "linkedin_manual", None), ("Dan Cole", "linkedin_manual", None)]
    assert chosen[0].linkedin_url == "https://www.linkedin.com/in/priya-menon-example"
    assert "risky" in chosen[0].reason
    assert linkedin_link({"profile_urls": ["https://linkedin.com.evil.example/in/eve"]}) is None
    assert linkedin_link({"linkedin_url": "https://www.linkedin.com/in/x"}) == "https://www.linkedin.com/in/x"


def test_warm_paths_come_first_and_keep_the_referral_channel(env):
    settings, store = env
    co = seed_company(store)
    person(store, co, "Dan Cole", "CEO", "dan@acme.example", "verified")
    person(store, co, "Ravi Menon", "Engineering Manager", None, None, "connections_csv", warm_path="direct connection",
           linkedin_url="https://www.linkedin.com/in/demo-ravi-menon")
    person(store, co, "Kim Ng", "Product Lead", "kim@acme.example", None, "connections_csv", warm_path="ex-colleague")
    chosen, _ = pick_people(store, settings, co["id"])
    assert [(r.contact["name"], r.channel) for r in chosen] == [("Kim Ng", "referral"), ("Ravi Menon", "linkedin_manual")]


def test_v1_pick_contact_never_returns_a_guessed_address(env):
    settings, store = env
    co = seed_company(store)
    person(store, co, "Priya Menon", "CTO", "priya@acme.example", "risky", "pattern+mx")
    assert pick_contact(store, co["id"]) == ("application", None, None)
    warm = person(store, co, "Kim Ng", "Product Lead", "kim@acme.example", "risky", "pattern+mx", warm_path="friend")
    channel, contact, to = pick_contact(store, co["id"], settings)
    assert (channel, contact["id"], to) == ("referral", warm["id"], None)     # warm path kept, address dropped
