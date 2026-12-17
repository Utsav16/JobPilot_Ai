"""Email guesses and email status (CONTRACTS §14): reply / published / Hunter / MX, never SMTP."""
from __future__ import annotations

import pytest

from ai_fakes import FakeClock, make_settings
from fixtures.research_v2.web import Web, load, virtual_time
from jobpilot import people
from jobpilot.config import PeopleConfig
from jobpilot.people import FakeFinder, FinderError, HunterFinder
from jobpilot.people.emails import name_key, status_from_hunter
from ops_fakes import FakeStore

UA = "JobPilot/0.1 (personal job-search assistant)"
HUNTER = "https://api.hunter.io/v2"


@pytest.fixture
def clock(monkeypatch):
    return virtual_time(monkeypatch, FakeClock())


def hunter_settings(tmp_path, **caps):
    s = make_settings(tmp_path, people=PeopleConfig(email_finder="hunter"), hunter_api_key="hunter-test-key")
    return s.model_copy(update={"caps": s.caps.model_copy(update=caps)}) if caps else s


def verifier(web: Web, email: str, fixture: str, **override) -> Web:
    body = load(fixture)
    body["data"].update(email=email, **override)
    return web.add(f"{HUNTER}/email-verifier?email={email}", body)


def test_guess_emails_follow_common_patterns_and_normalise_names():
    assert people.guess_emails("Tom", "Ade", "ledgerly.example")[:2] == ["tom@ledgerly.example",
                                                                         "tom.ade@ledgerly.example"]
    full = people.guess_emails("Zoë", "O'Neil-Park", "https://www.Acme.example/team")
    assert full[0] == "zoe@acme.example" and "zoe.oneilpark@acme.example" in full and "zoneilpark@acme.example" in full
    assert len(full) == len(set(full)) and all(e.endswith("@acme.example") for e in full)
    assert people.guess_emails("Mei", None, "quillstack.example") == ["mei@quillstack.example"]
    assert people.guess_emails("", "Ade", "ledgerly.example") == [] and people.guess_emails("Tom", "Ade", "nodot") == []


def test_names_dedupe_on_a_normalised_key():
    assert name_key("Dr. Priya S. Nair") == name_key("priya nair") == name_key("PRIYA  NAIR") == "priya nair"
    assert name_key("Zoë O'Neil") == "zoe oneil"


@pytest.mark.parametrize("data,expected", [
    ({"status": "valid", "score": 96}, ("verified", 0.96)),
    ({"status": "valid", "score": 75}, ("risky", 0.75)),          # valid below 80 is not verified
    ({"status": "accept_all", "score": 70}, ("risky", 0.7)),
    ({"status": "webmail", "score": 50}, ("risky", 0.5)),
    ({"status": "unknown", "score": None}, ("risky", 0.0)),
    ({"status": "invalid", "score": 12}, ("invalid", 0.12)),
    ({"status": "disposable", "score": 50}, ("invalid", 0.5)),
    ({"result": "deliverable", "score": 91}, ("verified", 0.91)),  # deprecated field only
    ({}, None),
])
def test_hunter_statuses_map_exactly_to_contract_statuses(data, expected):
    assert status_from_hunter(data) == expected


def test_someone_who_emailed_the_owner_is_verified_without_any_request(tmp_path, clock):
    store, web = FakeStore(), Web(clock)
    store.add("messages", direction="in", from_addr="Lena Fox <Lena@Ledgerly.example>", gmail_message_id="m1")
    assert people.verify_email(store, make_settings(tmp_path), "lena@ledgerly.example", http=web.client()) == \
        {"status": "verified", "confidence": 1.0, "source": "reply"}
    assert web.requests == []


def test_an_address_published_on_the_companys_own_site_is_verified(tmp_path, clock):
    store, web = FakeStore(), Web(clock)
    store.add("documents", kind="company_page", title="https://ledgerly.example/team",
              source_url="https://ledgerly.example/team", content="Team\nTom Ade, Head of AI: tom_ade@ledgerly.example")
    store.add("documents", kind="company_page", title="https://elsewhere.example/x",
              source_url="https://elsewhere.example/x", content="lena@ledgerly.example")      # another site
    settings = make_settings(tmp_path)
    assert people.verify_email(store, settings, "tom_ade@ledgerly.example", http=web.client())["status"] == "verified"
    web.dns("ledgerly.example")
    assert people.verify_email(store, settings, "lena@ledgerly.example", http=web.client())["source"] == "mx"


def test_hunter_verifier_decides_and_the_key_stays_in_a_header(tmp_path, clock):
    store = FakeStore()
    web = Web(clock)
    verifier(web, "rahul@acmefreight.example", "hunter_verifier_valid.json")
    verifier(web, "low@acmefreight.example", "hunter_verifier_valid.json", score=75)
    verifier(web, "lena@ledgerly.example", "hunter_verifier_accept_all.json")
    verifier(web, "nobody@ledgerly.example", "hunter_verifier_invalid.json")
    settings = hunter_settings(tmp_path)
    check = lambda e: people.verify_email(store, settings, e, http=web.client())       # noqa: E731
    assert check("rahul@acmefreight.example") == {"status": "verified", "confidence": 0.96, "source": "hunter"}
    assert check("low@acmefreight.example")["status"] == "risky"
    assert check("lena@ledgerly.example")["status"] == "risky"
    assert check("nobody@ledgerly.example")["status"] == "invalid"
    assert all(r["headers"]["x-api-key"] == "hunter-test-key" and "hunter-test-key" not in r["url"]
               for r in web.to("api.hunter.io"))
    runs = [r for r in store.rows("ai_runs") if r["task"] == "email_finder"]
    assert len(runs) == 4 and {r["model"] for r in runs} == {"hunter"} and all(r["cost_usd"] == 0 for r in runs)


def test_pattern_checks_use_mx_over_https_only(tmp_path, clock):
    store, settings = FakeStore(), make_settings(tmp_path)
    web = Web(clock).dns("ledgerly.example").dns("nomail.example", null_mx=True)
    web.dns("nowhere.example", nxdomain=True).dns("flaky.example", fail=True)
    check = lambda e: people.verify_email(store, settings, e, http=web.client())       # noqa: E731
    assert check("tom@ledgerly.example") == {"status": "risky", "confidence": 0.3, "source": "mx"}
    assert check("a@nomail.example") == {"status": "invalid", "confidence": 0.0, "source": "mx"}
    assert check("a@nowhere.example")["status"] == "invalid"
    assert check("a@flaky.example") == {"status": "unknown", "confidence": 0.0, "source": "dns_error"}
    assert check("not an email") == {"status": "invalid", "confidence": 0.0, "source": "syntax"}
    assert set(web.hosts()) == {"cloudflare-dns.com"}                       # no SMTP, no other host
    assert all(r["url"].startswith("https://") for r in web.requests)


def test_finder_cap_falls_back_to_mx(tmp_path, clock):
    store = FakeStore()
    web = Web(clock).dns("acmefreight.example")
    verifier(web, "rahul@acmefreight.example", "hunter_verifier_valid.json")
    settings = hunter_settings(tmp_path, email_finder_per_day=1)
    assert people.verify_email(store, settings, "rahul@acmefreight.example", http=web.client())["source"] == "hunter"
    assert people.verify_email(store, settings, "rahul@acmefreight.example", http=web.client())["source"] == "mx"
    assert len(web.to("api.hunter.io")) == 1


def test_hunter_errors_are_actionable_and_fall_back(tmp_path, clock):
    store = FakeStore()
    web = Web(clock).dns("acmefreight.example")
    web.add(f"{HUNTER}/email-verifier?email=x@acmefreight.example", {"errors": [{"id": "authentication_failed"}]},
            status=401)
    with pytest.raises(FinderError, match="HUNTER_API_KEY") as err:
        HunterFinder("hunter-secret", user_agent=UA, http=web.client()).verify("x@acmefreight.example")
    assert "hunter-secret" not in str(err.value) and "hunter-secret" not in repr(HunterFinder("hunter-secret",
                                                                                              user_agent=UA))
    result = people.verify_email(store, hunter_settings(tmp_path), "x@acmefreight.example", http=web.client())
    assert result["source"] == "mx"
    run = [r for r in store.rows("ai_runs") if r["task"] == "email_finder"][0]
    assert run["ok"] is False and "hunter-test-key" not in (run["error"] or "")


def test_fake_finder_is_canned():
    f = FakeFinder(verifications={"a@b.example": {"status": "valid", "score": 99}})
    assert f.verify("A@b.example")["status"] == "valid" and f.verify("z@b.example")["status"] == "unknown"
    assert f.domain_search("b.example")["emails"] == [] and f.email_finder("A", "B", "b.example")["email"] is None
    assert [c[0] for c in f.calls] == ["email-verifier", "email-verifier", "domain-search", "email-finder"]
