"""apply.submit: approved only, live switch / dry run for real browsers, CAPTCHA and login hand-over, bookkeeping."""
from __future__ import annotations

import importlib.util
from datetime import timedelta
from pathlib import Path

import pytest

from jobpilot.apply import DRY_RUN_ERROR, BrowserError, BrowserUnavailable, FakeBrowser, prepare, screenshot_dir, submit
import jobpilot.apply.submission as submit_mod
from test_apply_common import ATS, GH_URL, NOW, greenhouse_web, iso_now, no_machine, use_llm, world
from test_apply_prepare import GOOD_WHY


class RealishBrowser(FakeBrowser):
    """A FakeBrowser that claims real side effects, so the live switches apply (still no network)."""
    real = True


def approved_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **kw) -> dict:
    """A Greenhouse application prepared from the API fixture and approved by the (simulated) owner."""
    w = world(tmp_path, **kw)
    use_llm(monkeypatch, answer=GOOD_WHY)
    out = prepare(w["store"], w["settings"], job_id=w["job"]["id"], opportunity_id=w["opportunity"]["id"],
                  http=greenhouse_web().client())
    assert out["status"] == "prepared", out
    w["store"].update("applications", {"id": out["application_id"]}, {"status": "approved"})
    w["app"] = w["store"].get("applications", out["application_id"])
    return w


def form_browser(cls=FakeBrowser, page: str = "greenhouse_form.html", **kw) -> FakeBrowser:
    return cls({GH_URL: ATS / page}, **kw)


def test_only_approved_applications_are_submitted(tmp_path, monkeypatch) -> None:
    w = approved_app(tmp_path, monkeypatch)
    w["store"].update("applications", {"id": w["app"]["id"]}, {"status": "prepared"})
    browser = form_browser()
    res = submit(w["store"], w["settings"], application_id=w["app"]["id"], browser=browser, now=NOW)
    assert res["submitted"] is False and "not approved" in res["reason"] and browser.visits == []
    assert w["store"].get("applications", w["app"]["id"])["status"] == "prepared"
    with pytest.raises(ValueError, match="application 999 not found"):
        submit(w["store"], w["settings"], application_id=999, browser=browser)


def test_an_approved_application_is_filled_submitted_and_recorded(tmp_path, monkeypatch) -> None:
    no_machine(monkeypatch)
    w = approved_app(tmp_path, monkeypatch)
    browser = form_browser()
    res = submit(w["store"], w["settings"], application_id=w["app"]["id"], browser=browser, now=NOW)
    assert res["status"] == "submitted" and res["submitted"] and res["confirmation"] == "Thank you for applying!"
    row = w["store"].get("applications", w["app"]["id"])
    assert row["submitted_at"] == iso_now() and row["confirmation"] == "Thank you for applying!"
    assert row["error"] is None and Path(row["screenshot_path"]).is_file()
    assert Path(row["screenshot_path"]).parent == screenshot_dir(w["settings"])
    assert w["store"].get("jobs", w["job"]["id"])["status"] == "applied"
    assert w["store"].get("opportunities", w["opportunity"]["id"])["stage"] == "applied"
    url, values = browser.fills[0]
    assert url == GH_URL and values["first_name"] == "Asha" and values["question_50002"] == "Yes"
    assert values["question_50004"] == "30-60 days" and values["data_compliance[gdpr_requires_consent]"] is True
    assert values["resume"] == str(w["pdf"]) and "hp_url" not in values and "cover_letter" not in values
    assert browser.submits == [GH_URL]
    kinds = [e["type"] for e in w["store"].rows("events")]
    assert "applied" in kinds and "stage_changed" in kinds
    applied = w["store"].rows("events", type="applied")[0]["payload"]
    assert applied["application_id"] == w["app"]["id"] and applied["ats"] == "greenhouse"


@pytest.mark.skipif(importlib.util.find_spec("jobpilot.agent") is None, reason="runtime package not installed")
def test_the_runtime_state_machine_moves_the_stage_when_installed(tmp_path, monkeypatch) -> None:
    w = approved_app(tmp_path, monkeypatch)
    res = submit(w["store"], w["settings"], application_id=w["app"]["id"], browser=form_browser(), now=NOW)
    assert res["status"] == "submitted" and res.get("stage_error") is None
    assert w["store"].get("opportunities", w["opportunity"]["id"])["stage"] == "applied"


def test_a_real_browser_only_fills_and_screenshots_until_submit_enabled(tmp_path, monkeypatch) -> None:
    no_machine(monkeypatch)
    monkeypatch.setattr(submit_mod, "robots_allows", lambda http, url: (True, "allowed by robots.txt"))
    w = approved_app(tmp_path, monkeypatch)
    store, settings, app_id = w["store"], w["settings"], w["app"]["id"]
    browser = form_browser(RealishBrowser)
    res = submit(store, settings, application_id=app_id, browser=browser, now=NOW, dry_run=False)
    assert res["status"] == "needs_human" and res["dry_run"] and res["reason"] == DRY_RUN_ERROR
    row = store.get("applications", app_id)
    assert row["error"] == "dry run: filled, not submitted" and Path(row["screenshot_path"]).read_bytes()[:4] == b"\x89PNG"
    assert browser.fills and browser.submits == []                 # filled, never clicked
    assert store.get("opportunities", w["opportunity"]["id"])["stage"] == "awaiting_approval"
    event = store.rows("events", type="needs_human")[-1]["payload"]
    assert event["dry_run"] is True and event["form_url"] == GH_URL and event["screenshot_path"]
    store.add("settings", caps={"submit_enabled": True})          # the owner turns the switch on
    store.update("applications", {"id": app_id}, {"status": "approved"})
    res2 = submit(store, settings, application_id=app_id, browser=browser, now=NOW)
    assert res2["status"] == "submitted" and browser.submits == [GH_URL]


def test_dry_run_can_be_forced_for_any_browser(tmp_path, monkeypatch) -> None:
    w = approved_app(tmp_path, monkeypatch)
    browser = form_browser()
    res = submit(w["store"], w["settings"], application_id=w["app"]["id"], browser=browser, now=NOW, dry_run=True)
    assert res["status"] == "needs_human" and res["reason"] == DRY_RUN_ERROR and browser.submits == []


def test_robots_txt_can_stop_a_real_browser(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(submit_mod, "robots_allows",
                        lambda http, url: (False, "robots.txt disallows automated access to this page"))
    w = approved_app(tmp_path, monkeypatch)
    w["store"].add("settings", caps={"submit_enabled": True})
    browser = form_browser(RealishBrowser)
    res = submit(w["store"], w["settings"], application_id=w["app"]["id"], browser=browser, now=NOW)
    assert res["status"] == "needs_human" and "robots.txt disallows" in res["reason"] and browser.visits == []


@pytest.mark.parametrize("page,expected", [
    ("greenhouse_form_recaptcha.html", "CAPTCHA (reCAPTCHA"),
    ("hcaptcha_form.html", "CAPTCHA (hCaptcha"),
    ("turnstile_form.html", "CAPTCHA (Cloudflare Turnstile"),
    ("login_wall.html", "login wall"),
    ("verification_step.html", "email verification code step"),
])
def test_captchas_logins_and_email_codes_go_to_the_owner_untouched(tmp_path, monkeypatch, page, expected) -> None:
    w = approved_app(tmp_path, monkeypatch)
    browser = form_browser(page=page)
    res = submit(w["store"], w["settings"], application_id=w["app"]["id"], browser=browser, now=NOW)
    assert res["status"] == "needs_human" and expected in res["reason"] and GH_URL in res["reason"]
    assert browser.fills == [] and browser.submits == [] and browser.screenshots     # nothing typed, nothing solved
    payload = w["store"].rows("events", type="needs_human")[-1]["payload"]
    assert payload["form_url"] == GH_URL and payload["screenshot_path"] and payload["stage"] == "submit"


def test_required_fields_without_an_approved_answer_are_never_guessed(tmp_path, monkeypatch) -> None:
    w = approved_app(tmp_path, monkeypatch)
    lever = "https://jobs.lever.co/ledgerco/6ed76ce8-4156-4b60-b120-000000000001/apply"
    fields = [{"label": "Resume/CV", "name": "resume", "type": "file", "required": True, "answer": str(w["pdf"]),
               "source": f"resume_versions:{w['resume']['id']}", "key": "resume"},
              {"label": "Full name", "name": "name", "type": "text", "required": True, "answer": "Asha Rao"},
              {"label": "Email", "name": "email", "type": "email", "required": True, "answer": "asha.rao@example.com"}]
    w["store"].update("applications", {"id": w["app"]["id"]}, {"form_url": lever, "fields": fields})
    browser = FakeBrowser({lever: ATS / "lever_apply.html"})
    res = submit(w["store"], w["settings"], application_id=w["app"]["id"], browser=browser, now=NOW)
    assert res["status"] == "needs_human" and browser.submits == []
    assert set(res["missing"]) == {"Are you authorized to work in India?",
                                   "What is your current security clearance level?"}
    assert "no approved answer" in res["reason"] and "Run prepare again" in res["reason"]
    w["store"].update("applications", {"id": w["app"]["id"]},
                      {"status": "approved", "fields": fields + [{"label": "Phone", "name": "phone", "type": "tel",
                                                                  "required": True, "answer": None}]})
    early = submit(w["store"], w["settings"], application_id=w["app"]["id"], browser=browser, now=NOW)
    assert early["status"] == "needs_human" and "no approved answer for required field 'Phone'" in early["reason"]


def test_a_click_without_a_confirmation_is_not_counted_as_applied(tmp_path, monkeypatch) -> None:
    w = approved_app(tmp_path, monkeypatch)
    browser = form_browser(after_submit={GH_URL: ATS / "validation_errors.html"})
    res = submit(w["store"], w["settings"], application_id=w["app"]["id"], browser=browser, now=NOW)
    assert res["status"] == "needs_human" and "no confirmation" in res["reason"]
    assert "This field is required." in res["reason"] and "before retrying" in res["reason"]
    w2 = approved_app(tmp_path / "b", monkeypatch)
    captcha_after = form_browser(after_submit={GH_URL: ATS / "hcaptcha_form.html"})
    res2 = submit(w2["store"], w2["settings"], application_id=w2["app"]["id"], browser=captcha_after, now=NOW)
    assert res2["status"] == "needs_human" and "hCaptcha" in res2["reason"]
    assert w2["store"].get("jobs", w2["job"]["id"])["status"] != "applied"


def test_closed_postings_and_broken_pages_fail(tmp_path, monkeypatch) -> None:
    w = approved_app(tmp_path, monkeypatch)
    res = submit(w["store"], w["settings"], application_id=w["app"]["id"], now=NOW,
                 browser=form_browser(page="closed_posting.html"))
    assert res["status"] == "failed" and "no longer accepting applications" in res["reason"]
    failed = w["store"].rows("events", type="application_failed")[0]["payload"]
    assert failed["application_id"] == w["app"]["id"] and failed["stage"] == "submit"
    w2 = approved_app(tmp_path / "b", monkeypatch)
    broken = FakeBrowser(errors={GH_URL: BrowserError("could not open the form (TimeoutError)")})
    res2 = submit(w2["store"], w2["settings"], application_id=w2["app"]["id"], browser=broken, now=NOW)
    assert res2["status"] == "failed" and "TimeoutError" in res2["reason"]


def test_a_missing_browser_install_releases_the_application(tmp_path, monkeypatch) -> None:
    w = approved_app(tmp_path, monkeypatch)
    gone = FakeBrowser(errors={GH_URL: BrowserUnavailable("Playwright is not installed")})
    with pytest.raises(BrowserUnavailable):
        submit(w["store"], w["settings"], application_id=w["app"]["id"], browser=gone, now=NOW)
    assert w["store"].get("applications", w["app"]["id"])["status"] == "approved"


def test_an_unexpected_error_never_leaves_the_row_submitting(tmp_path, monkeypatch) -> None:
    w = approved_app(tmp_path, monkeypatch)
    oops = FakeBrowser(errors={GH_URL: KeyError("bug")})
    with pytest.raises(KeyError):
        submit(w["store"], w["settings"], application_id=w["app"]["id"], browser=oops, now=NOW)
    row = w["store"].get("applications", w["app"]["id"])
    assert row["status"] == "needs_human" and "unexpected error" in row["error"]


def test_an_unapproved_resume_is_never_uploaded(tmp_path, monkeypatch) -> None:
    w = approved_app(tmp_path, monkeypatch, resume_status="draft")
    browser = form_browser()
    res = submit(w["store"], w["settings"], application_id=w["app"]["id"], browser=browser, now=NOW)
    assert res["status"] == "needs_human" and "resume" in res["reason"] and "not approved" in res["reason"]
    assert browser.visits == []


def test_the_daily_application_cap_is_a_hard_limit(tmp_path, monkeypatch) -> None:
    w = approved_app(tmp_path, monkeypatch)
    store = w["store"]
    store.add("settings", caps={"applications_per_day": 1})
    other = store.add("jobs", source_kind="greenhouse", external_id="9", company_name="Acme AI", title="AIE",
                      url="https://job-boards.greenhouse.io/acmeai/jobs/9", status="applied")
    store.add("applications", job_id=other["id"], ats="greenhouse", form_url=other["url"], fields=[],
              status="submitted", submitted_at=iso_now())
    browser = form_browser()
    res = submit(store, w["settings"], application_id=w["app"]["id"], browser=browser, now=NOW)
    assert "daily application cap reached (1/1" in res["reason"] and browser.visits == []
    assert store.get("applications", w["app"]["id"])["status"] == "approved"


def test_two_runners_can_never_submit_the_same_application(tmp_path, monkeypatch) -> None:
    w = approved_app(tmp_path, monkeypatch)
    store, app_id = w["store"], w["app"]["id"]
    store.update("applications", {"id": app_id}, {"status": "submitting", "updated_at": iso_now(NOW - timedelta(minutes=5))})
    res = submit(store, w["settings"], application_id=app_id, browser=form_browser(), now=NOW)
    assert "right now" in res["reason"] and store.get("applications", app_id)["status"] == "submitting"
    store.update("applications", {"id": app_id}, {"updated_at": iso_now(NOW - timedelta(hours=2))})
    stale = submit(store, w["settings"], application_id=app_id, browser=form_browser(), now=NOW)
    assert stale["status"] == "needs_human" and "interrupted" in stale["reason"]
    store.update("applications", {"id": app_id}, {"status": "approved"})

    def owner_withdraws(table, where, values):
        if table == "applications" and values.get("status") == "submitting":
            store.tables["applications"][0]["status"] = "withdrawn"

    store.before_update = owner_withdraws
    browser = form_browser()
    raced = submit(store, w["settings"], application_id=app_id, browser=browser, now=NOW)
    assert "changed while submitting started" in raced["reason"] and browser.visits == []


def test_screenshots_live_inside_the_data_dir(tmp_path) -> None:
    from ai_fakes import make_settings

    settings = make_settings(tmp_path)
    assert screenshot_dir(settings) == settings.data_dir / "screenshots"
    absolute = settings.model_copy(update={"apply": settings.apply.model_copy(update={"screenshot_dir": str(tmp_path / "s")})})
    assert screenshot_dir(absolute) == tmp_path / "s"
