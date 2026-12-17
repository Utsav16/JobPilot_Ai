"""apply: ATS detection, form fetching (public APIs first, browser second), the shared field shape."""
from __future__ import annotations

import pytest

from jobpilot.apply import FakeBrowser, FormUnavailable, detect_ats, fetch_form, form_url
from jobpilot.apply import dom
from jobpilot.apply.fields import classify, normalize_field
from jobpilot.apply.forms import LEVER_STANDARD, job_ats, robots_allows
from test_apply_common import ATS, GH_API, GH_URL, Web, greenhouse_web
from ai_fakes import make_settings

LEVER_ID = "6ed76ce8-4156-4b60-b120-000000000001"
LEVER_API = f"https://api.lever.co/v0/postings/ledgerco/{LEVER_ID}"
LEVER_APPLY = f"https://jobs.lever.co/ledgerco/{LEVER_ID}/apply"


@pytest.mark.parametrize("url,expected", [
    (GH_URL, ("greenhouse", {"board": "acmeai", "job_id": "4001"})),
    ("https://boards.greenhouse.io/acmeai/jobs/4001?gh_src=x", ("greenhouse", {"board": "acmeai", "job_id": "4001"})),
    ("https://job-boards.eu.greenhouse.io/acmeai/jobs/4001", ("greenhouse", {"region": "eu", "board": "acmeai",
                                                                            "job_id": "4001"})),
    ("https://boards.greenhouse.io/embed/job_app?for=acmeai&token=4001", ("greenhouse", {"board": "acmeai",
                                                                                         "job_id": "4001"})),
    ("https://acmeai.example/careers?gh_jid=4001", ("greenhouse", {"board": None, "job_id": "4001"})),
    (f"https://jobs.lever.co/ledgerco/{LEVER_ID}", ("lever", {"board": "ledgerco", "job_id": LEVER_ID})),
    (f"https://jobs.eu.lever.co/ledgerco/{LEVER_ID}/apply", ("lever", {"region": "eu", "board": "ledgerco",
                                                                       "job_id": LEVER_ID})),
    (f"https://jobs.ashbyhq.com/quillstack/{LEVER_ID}/application", ("ashby", {"board": "quillstack",
                                                                               "job_id": LEVER_ID})),
    ("https://apply.workable.com/northwind/j/3F2A1B9C7D/", ("workable", {"board": "northwind",
                                                                        "job_id": "3F2A1B9C7D"})),
    ("https://jobs.smartrecruiters.com/Contoso/744000012345678-ai-engineer", ("smartrecruiters", {
        "board": "Contoso", "job_id": "744000012345678"})),
    ("https://acmeai.example/careers/fde", ("other", {})),
    ("not a url", ("other", {})),
    ("", ("other", {})),
])
def test_detect_ats(url, expected) -> None:
    assert detect_ats(url) == expected


def test_form_urls_and_collector_metadata_fallback() -> None:
    assert form_url("lever", {"board": "ledgerco", "job_id": LEVER_ID}, "x") == LEVER_APPLY
    assert form_url("ashby", {"board": "q", "job_id": "id1"}, "x") == "https://jobs.ashbyhq.com/q/id1/application"
    assert form_url("workable", {"board": "n", "job_id": "AB12"}, "x") == "https://apply.workable.com/n/j/AB12/apply/"
    assert form_url("greenhouse", {"board": "acmeai", "job_id": "4001"}, GH_URL) == GH_URL
    job = {"url": "https://acmeai.example/careers?id=9", "source_kind": "greenhouse", "source_token": "acmeai",
           "external_id": "4001"}
    assert job_ats(job) == ("greenhouse", {"board": "acmeai", "job_id": "4001"})
    embedded = {"url": "https://acmeai.example/careers?gh_jid=4001", "source_kind": "greenhouse",
                "source_token": "acmeai"}
    assert job_ats(embedded) == ("greenhouse", {"board": "acmeai", "job_id": "4001"})


def test_greenhouse_questions_api_gives_every_field_in_the_shared_shape(tmp_path) -> None:
    web = greenhouse_web()
    form = fetch_form(make_settings(tmp_path), {"url": GH_URL}, http=web.client())
    assert form["ats"] == "greenhouse" and form["source"] == "api" and form["known"] is True
    assert form["form_url"] == GH_URL and form["title"] == "Forward Deployed Engineer"
    assert web.urls == ["https://boards-api.greenhouse.io/robots.txt", GH_API + "?questions=true"]
    by_label = {f["label"]: f for f in form["fields"]}
    assert set(by_label["First Name"]) >= {"label", "name", "type", "required", "options"}
    assert by_label["Resume/CV"] == {**by_label["Resume/CV"], "type": "file", "required": True, "name": "resume",
                                     "text_alternative": "resume_text"}
    assert by_label["Are you legally authorized to work in India?"]["options"] == ["Yes", "No"]
    assert by_label["Why do you want to work at Acme AI?"]["type"] == "textarea"
    assert by_label["Location (City)"]["required"] is True
    assert by_label["Gender"]["eeo"] is True and "Decline To Self Identify" in by_label["Gender"]["options"]
    consent = [f for f in form["fields"] if f["name"].startswith("data_compliance")]
    assert len(consent) == 1 and consent[0]["type"] == "checkbox" and consent[0]["required"]
    assert "Hidden tracking" not in by_label                    # input_hidden is never a field


def test_greenhouse_closed_posting_and_outages(tmp_path) -> None:
    settings = make_settings(tmp_path)
    closed = Web({GH_API: (404, {"status": 404, "error": "Job not found"})})
    with pytest.raises(FormUnavailable) as info:
        fetch_form(settings, {"url": GH_URL}, http=closed.client())
    assert info.value.permanent and info.value.status == 404 and "closed" in str(info.value)
    down = Web({GH_API: (503, "unavailable")})
    with pytest.raises(FormUnavailable) as info:
        fetch_form(settings, {"url": GH_URL}, http=down.client())
    assert not info.value.permanent
    blocked = Web({"https://boards-api.greenhouse.io/robots.txt": (200, "User-agent: *\nDisallow: /v1/\n")})
    with pytest.raises(FormUnavailable, match="robots.txt") as info:
        fetch_form(settings, {"url": GH_URL}, http=blocked.client())
    assert info.value.permanent


def test_lever_api_plus_standard_form_and_live_custom_questions(tmp_path) -> None:
    settings = make_settings(tmp_path)
    posting = (ATS / "lever_posting.json").read_text(encoding="utf-8")
    web = Web({LEVER_API: (200, __import__("json").loads(posting))})
    job = {"url": f"https://jobs.lever.co/ledgerco/{LEVER_ID}"}
    plain = fetch_form(settings, job, http=web.client())
    assert plain["ats"] == "lever" and plain["form_url"] == LEVER_APPLY and plain["source"] == "standard"
    assert [f["name"] for f in plain["fields"]] == [f["name"] for f in LEVER_STANDARD]
    assert plain["notes"] and "custom questions" in plain["notes"][0]
    browser = FakeBrowser({LEVER_APPLY: ATS / "lever_apply.html"})
    live = fetch_form(settings, job, http=web.client(), browser=browser)
    assert live["source"] == "standard+browser" and browser.visits == [LEVER_APPLY]
    names = [f["name"] for f in live["fields"]]
    assert "cards[9b1e][field2]" in names and names.count("email") == 1        # no duplicates of standard fields
    clearance = next(f for f in live["fields"] if f["name"] == "cards[9b1e][field2]")
    assert clearance["label"] == "What is your current security clearance level?" and clearance["required"]
    assert "website" not in names                                              # the hidden honeypot is skipped


@pytest.mark.parametrize("fixture,url,count", [
    ("ashby_application.html", f"https://jobs.ashbyhq.com/quillstack/{LEVER_ID}/application", 8),
    ("workable_apply.html", "https://apply.workable.com/northwind/j/3F2A1B9C7D/apply/", 9),
])
def test_ashby_and_workable_forms_are_read_with_a_browser(tmp_path, fixture, url, count) -> None:
    settings = make_settings(tmp_path)
    job = {"url": url.replace("/application", "").replace("apply/", "")}
    none = fetch_form(settings, job, http=Web().client())
    assert none["fields"] == [] and none["known"] is False and none["source"] == "none"
    form = fetch_form(settings, job, http=Web().client(), browser=FakeBrowser({url: ATS / fixture}))
    assert form["source"] == "browser" and form["known"] and len(form["fields"]) == count
    assert all(set(f) == {"label", "name", "type", "required", "options"} for f in form["fields"])


def test_a_closed_posting_page_or_captcha_is_reported_by_the_browser_read(tmp_path) -> None:
    settings = make_settings(tmp_path)
    url = "https://apply.workable.com/northwind/j/3F2A1B9C7D/apply/"
    with pytest.raises(FormUnavailable, match="closed") as info:
        fetch_form(settings, {"url": url}, http=Web().client(), browser=FakeBrowser({url: ATS / "closed_posting.html"}))
    assert info.value.permanent
    form = fetch_form(settings, {"url": url}, http=Web().client(),
                      browser=FakeBrowser({url: ATS / "hcaptcha_form.html"}))
    assert any("hCaptcha" in b for b in form["blockers"])


def test_robots_rules_for_real_browsers() -> None:
    allow = Web()
    assert robots_allows(allow.client(), "https://apply.workable.com/n/j/A/apply/") == (True, "no robots.txt")
    deny = Web({"https://apply.workable.com/robots.txt": (200, "User-agent: *\nDisallow: /*/apply/\n")})
    ok, why = robots_allows(deny.client(), "https://apply.workable.com/n/j/A/apply/")
    assert not ok and "disallows" in why
    broken = Web({"https://apply.workable.com/robots.txt": (503, "down")})
    assert robots_allows(broken.client(), "https://apply.workable.com/n/j/A/apply/")[0] is False
    assert robots_allows(allow.client(), (ATS / "lever_apply.html").as_uri()) == (True, "local page")


def test_fixture_forms_extract_like_the_real_ats_pages() -> None:
    fields = {f["name"]: f for f in dom.extract_fields(dom.parse_html((ATS / "greenhouse_form.html").read_text(
        encoding="utf-8")))}
    assert fields["question_50004"]["options"] == ["Immediately", "Less than 30 days", "30-60 days",
                                                   "More than 60 days"]           # the "Please select" placeholder is gone
    assert fields["question_50002"]["options"] == ["Yes", "No"]
    assert fields["resume"]["type"] == "file" and fields["resume"]["required"]  # visually hidden file inputs count
    assert "hp_url" not in fields and "fingerprint" not in fields                 # hidden honeypot / hidden input
    keys = {f["name"]: classify(normalize_field(f)) for f in fields.values()}
    assert keys["first_name"] == "first_name" and keys["question_50006"] == "free_text"
    assert keys["question_50003"] == "sponsorship" and keys["question_50002"] == "work_authorization"
    assert keys["gender"] == "eeo_gender" and keys["data_compliance[gdpr_requires_consent]"] == "consent"


@pytest.mark.parametrize("fixture,expected", [
    ("greenhouse_form_recaptcha.html", "reCAPTCHA"),
    ("hcaptcha_form.html", "hCaptcha"),
    ("turnstile_form.html", "Cloudflare Turnstile"),
    ("login_wall.html", "login wall"),
    ("verification_step.html", "email verification code step"),
])
def test_blockers_are_detected(fixture, expected) -> None:
    root = dom.parse_html((ATS / fixture).read_text(encoding="utf-8"))
    assert any(expected in b for b in dom.detect_blockers(root))


def test_clean_forms_have_no_blockers() -> None:
    for fixture in ("greenhouse_form.html", "lever_apply.html", "ashby_application.html", "workable_apply.html"):
        assert dom.detect_blockers(dom.parse_html((ATS / fixture).read_text(encoding="utf-8"))) == [], fixture
