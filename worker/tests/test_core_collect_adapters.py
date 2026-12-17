"""Source adapters on synthetic fixtures shaped like the real APIs, plus the title-family classifier."""
from __future__ import annotations

import pytest
from core_helpers import Router, fixture, polite

from jobpilot.collect.adapters import (fetch_smartrecruiters, parse_ashby, parse_greenhouse, parse_lever,
                                       parse_smartrecruiters_detail, parse_workable)
from jobpilot.collect.families import classify_title
from jobpilot.collect.feeds import fetch_hn, parse_hn_comment, parse_hn_thread, parse_remoteok, parse_remotive
from jobpilot.collect.models import SourceSpec
from jobpilot.collect.normalize import company_key, content_hash, guess_domain, to_iso
from jobpilot.collect.text import html_to_text


def by_title(postings):
    return {p.title: p for p in postings}


def test_greenhouse():
    posts = by_title(parse_greenhouse(fixture("greenhouse_board.json"), SourceSpec("greenhouse", "acmeai", "Acme AI")))
    fde = posts["Forward Deployed Engineer"]
    assert fde.external_id == "4001" and fde.company_name == "Acme AI"
    assert fde.url == "https://job-boards.greenhouse.io/acmeai/jobs/4001"
    assert fde.location_text == "San Francisco, CA | Bengaluru, India | United States (Hybrid)"
    assert fde.remote_flag is False and fde.posted_at == "2026-12-08T14:30:00+00:00"
    assert "• Build RAG pipelines and evals in Python." in fde.description   # double-escaped HTML decoded
    assert "&lt;" not in fde.description and "<p>" not in fde.description
    assert fde.department == "Engineering"
    remote = posts["Applied AI Engineer"]
    assert remote.location_text == "Remote | Remote: India, Singapore" and remote.remote_flag is True
    assert remote.posted_at == "2026-12-12T10:00:00+00:00"                    # falls back to updated_at
    assert remote.company_url == "https://acme-ai.example/careers/4003?gh_jid=4003"


def test_lever():
    posts = parse_lever(fixture("lever_postings.json"), SourceSpec("lever", "ledgerco", "LedgerCo"))
    ai = by_title(posts)["AI Engineer, Ledger Agents"]
    assert ai.location_text == "Bengaluru | Hyderabad | India (Hybrid)" and ai.remote_flag is False
    assert ai.comp == {"currency": "INR", "min": 2500000, "max": 4000000, "interval": "per-year-salary",
                       "source": "lever"}
    assert "• At least two years of experience with Python" in ai.description
    assert ai.posted_at == to_iso(1796140800000) and ai.department == "Applied AI"
    assert by_title(posts)["Administrative Business Partner"].location_text == "Singapore, Singapore (On-site)"


def test_ashby_skips_unlisted_and_reads_compensation():
    posts = by_title(parse_ashby(fixture("ashby_board.json"), SourceSpec("ashby", "vectorly", "Vectorly")))
    assert "Forward Deployed Engineer" not in posts                          # isListed: false
    se = posts["Solutions Engineer"]
    assert se.location_text == "London | Remote - APAC | United Kingdom | Singapore"   # already says Remote
    assert se.remote_flag is True
    assert se.comp["currency"] == "USD" and se.comp["min"] == 150000 and se.comp["summary"] == "$150K - $190K"
    assert se.department == "Go To Market / Solutions"


def test_workable():
    posts = by_title(parse_workable(fixture("workable_account.json"), SourceSpec("workable", "crewline", None)))
    ai = posts["Applied AI Engineer"]
    assert ai.company_name == "Crewline" and ai.external_id == "EA8471A776"
    assert ai.location_text == "Pune, Maharashtra, India (Remote)" and ai.remote_flag is True
    assert ai.posted_at == "2026-11-24T00:00:00+00:00"


def test_smartrecruiters_fetches_details_only_for_candidates():
    spec = SourceSpec("smartrecruiters", "Freshdesk", "Freshdesk")
    router = Router({("api.smartrecruiters.com", "/v1/companies/Freshdesk/postings"): fixture("smartrecruiters_list.json"),
                     ("api.smartrecruiters.com", "/v1/companies/Freshdesk/postings/744000163333090"):
                         fixture("smartrecruiters_detail.json")})
    posts = fetch_smartrecruiters(polite(router, min_interval=0), spec)
    assert [p.title for p in posts] == ["GTM AI Engineer"]                  # the HR posting needs no detail call
    p = posts[0]
    assert p.location_text == "Chennai, Tamil Nadu, India (Hybrid)" and p.remote_flag is False
    assert p.comp["currency"] == "INR" and "4+ years of experience" in p.description
    assert p.url.startswith("https://jobs.smartrecruiters.com/Freshdesk/")
    assert "/v1/companies/Freshdesk/postings/744000167225110" not in router.paths()
    assert parse_smartrecruiters_detail(fixture("smartrecruiters_detail.json"), spec).external_id == "744000163333090"


def test_hn_thread_picks_latest_hiring_story_and_parses_comments():
    router = Router({("hn.algolia.com", "/api/v1/search_by_date"): fixture("hn_search.json"),
                     ("hn.algolia.com", "/api/v1/items/50716606"): fixture("hn_thread.json")})
    posts = fetch_hn(polite(router, min_interval=0), SourceSpec("hn"))
    assert "/api/v1/items/50716606" in router.paths()                       # not "Who wants to be hired?"
    titles = [(p.company_name, p.title) for p in posts]
    assert ("Acme Robotics", "Senior ML Engineer") in titles and ("Acme Robotics", "Forward Deployed Engineer") in titles
    assert ("Gamma Labs", "AI Solutions Engineer") in titles                # role found in the body
    assert ("Delta AI", "Applied AI Engineer (Remote)") in titles
    assert not any(c == "Beta Payments" for c, _ in titles)                 # backend role: not an AI title here
    acme = [p for p in posts if p.company_name == "Acme Robotics"]
    assert {p.external_id for p in acme} == {"50720001:1", "50720001:2"}
    assert acme[0].location_text == "Bengaluru, India | ONSITE" and acme[0].remote_flag is False
    assert acme[0].url == "https://news.ycombinator.com/item?id=50720001"
    assert acme[0].company_url == "https://acmerobotics.example/jobs"
    gamma = next(p for p in posts if p.company_name == "Gamma Labs")
    assert gamma.location_text == "REMOTE (US only)" and gamma.remote_flag is True
    assert gamma.company_url == "https://gammalabs.example"
    delta = next(p for p in posts if p.company_name == "Delta AI")
    assert delta.location_text == "Remote" and delta.external_id == "50720005"


def test_hn_comment_edge_cases():
    assert parse_hn_comment({"id": 1, "type": "comment", "text": None}) == []
    assert parse_hn_comment({"id": 2, "type": "comment", "text": "Just a reply without a header"}) == []
    dash = parse_hn_comment({"id": 3, "type": "comment", "created_at": "2026-12-05T10:00:00Z",
                             "text": "Zeta - Founding AI Engineer - Remote (Worldwide)<p>Build agents with LLMs."})
    assert [(p.company_name, p.title, p.location_text) for p in dash] == [
        ("Zeta", "Founding AI Engineer", "Remote (Worldwide)")]
    thread = parse_hn_thread({"children": [{"id": 4, "type": "comment", "text": "X | ML Engineer | Pune, India"}]})
    assert thread[0].location_text == "Pune, India"


def test_remoteok_skips_legal_notice_and_keeps_attribution():
    posts = parse_remoteok(fixture("remoteok.json"), SourceSpec("remoteok"))
    assert len(posts) == 2 and posts[0].title == "Senior AI Engineer"
    p = posts[0]
    assert p.url == "https://remoteok.com/remote-jobs/remote-ai-engineer-orbital-880001"   # attribution URL
    assert p.location_text == "Remote (India)" and p.remote_flag is True
    assert p.comp == {"currency": "USD", "min": 60000, "max": 90000, "interval": "year", "source": "remoteok"}
    assert p.company_url == "https://orbitaldata.example/careers/ai-engineer" and posts[1].comp is None


def test_remotive_keeps_attribution_and_required_location():
    posts = by_title(parse_remotive(fixture("remotive.json"), SourceSpec("remotive")))
    p = posts["Applied AI Engineer"]
    assert p.url.startswith("https://remotive.com/remote-jobs/") and p.location_text == "Remote (Worldwide)"
    assert p.comp == {"summary": "$110k - $140k", "source": "remotive"}
    assert p.posted_at == "2026-12-13T08:15:41+00:00"
    assert posts["QA Analyst"].location_text == "Remote (USA Only)"


# --------------------------------------------------------------------------------------------- classifier
@pytest.mark.parametrize("title, company, family, excluded", [
    ("Forward Deployed Engineer", "", "fde", None),
    ("Forward Deployed Software Engineer, Public Sector", "", "fde", None),
    ("FDE - Bengaluru", "", "fde", None),
    ("Forward Deployed Product Manager", "", "ds", None),
    ("Deployment Strategist", "", "ds", None),
    ("Applied AI Engineer", "", "aie", None),
    ("Founding AI Engineer", "", "aie", None),
    ("Software Engineer, AI", "", "aie", None),
    ("LLM Engineer", "", "aie", None),
    ("Machine Learning Engineer", "", "mle", None),
    ("Senior ML Engineer, Ranking", "", "mle", None),
    ("Solutions Engineer, AI", "", "sol", None),
    ("Solutions Architect, Generative AI", "", "sol", None),
    ("Solutions Engineer", "Anthropic", "sol", None),                # AI-native company
    ("Solutions Engineer", "Acme Plumbing", None, None),             # generic title, no AI signal
    ("AI Deployment Engineer", "", "fde", None),
    ("Machine Learning Engineer Intern", "", "mle", "intern/fellow"),
    ("Engineering Manager, Applied AI", "", "aie", "people manager / exec"),
    ("Research Engineer, ML", "", "mle", "research role"),
    ("AI Recruiter", "", None, None),
    ("Software Engineer, AI Infrastructure", "", "aie", "AI-adjacent speciality (hardware/infra/security/support)"),
    ("Account Executive", "", None, None),
    ("Senior Backend Engineer (Go)", "", None, None),
    # Dec 2026 audit (docs/TUNING.md): "<role> Lead" / "Team Lead" titles run a team; levels and delivery roles stay
    ("Solutions Engineer Lead, India", "Anthropic", "sol", "people manager / exec"),
    ("FDE Lead, Bengaluru", "", "fde", "people manager / exec"),
    ("Forward Deployed Engineering Lead, Europe", "", "fde", "people manager / exec"),
    ("Team Lead, Applied AI Engineering", "", "aie", "people manager / exec"),
    ("Lead Engineer, Voice Agents", "", "aie", None),
    ("Applied AI Engineer, Lead", "", "aie", None),
    ("Deployment Lead (FDE), Tokyo", "", "ds", None),
])
def test_classify_title(title, company, family, excluded):
    c = classify_title(title, company=company)
    assert (c.family, c.excluded) == (family, excluded)


def test_generic_titles_use_description_density():
    text = "We build LLM agents. You will deploy generative AI and RAG systems with AI agents for clients."
    assert classify_title("Solutions Engineer", company="Acme", text=text).keep
    assert classify_title("Solutions Engineer", company="Acme", text="We sell plumbing parts.").family is None


# --------------------------------------------------------------------------------------------- normalisation
@pytest.mark.parametrize("name, key", [
    ("Acme AI, Inc.", "acme ai"), ("ACME AI", "acme ai"), ("Acme Robotics (YC W24)", "acme robotics"),
    ("The Browser Company", "browser company"), ("Razorpay Software Private Limited", "razorpay software"),
    ("Intercom (Fin)", "intercom"), ("Ltd", "ltd"), ("Zürich Labs GmbH", "zürich labs"),
])
def test_company_key(name, key):
    assert company_key(name) == key


@pytest.mark.parametrize("url, domain", [
    ("https://careers.acme-ai.example/jobs/1", "acme-ai.example"), ("https://www.acme.co.in/about", "acme.co.in"),
    ("acme.ai", "acme.ai"), ("https://job-boards.greenhouse.io/acme/jobs/1", None),
    ("https://jobs.lever.co/acme/1", None), ("https://remoteok.com/remote-jobs/1", None),
    ("https://docs.google.com/forms/x", None), ("https://192.168.0.1/x", None), (None, None), ("", None),
])
def test_guess_domain(url, domain):
    assert guess_domain(url) == domain


def test_content_hash_ignores_location_words_and_whitespace():
    a = content_hash("Acme, Inc.", "Forward Deployed Engineer - London", "Build   agents.\nShip.")
    b = content_hash("Acme", "Forward Deployed Engineer (Remote)", "build agents. ship.")
    assert a == b and len(a) == 24
    assert a != content_hash("Acme", "ML Engineer", "build agents. ship.")


def test_html_to_text_bullets_entities_and_scripts():
    html = "<script>x=1</script><ul><li><p>One &amp; two</p></li><li>Three</li></ul><p>Caf&eacute;<br>Next</p>"
    assert html_to_text(html) == "• One & two\n• Three\nCafé\nNext"
    assert html_to_text(None) == ""
