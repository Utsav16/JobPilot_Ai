"""apply.browser.PlaywrightBrowser on the synthetic fixtures, with the installed Edge (no browser download).

Skipped cleanly when Playwright is not installed or the configured browser cannot be launched. Every test runs with
`network=False`: the browser aborts every request except file:, data:, about: and blob:, so nothing leaves the machine.
"""
from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("playwright.sync_api")

from ai_fakes import make_settings  # noqa: E402
from jobpilot.apply import DRY_RUN_ERROR, BrowserUnavailable, PlaywrightBrowser, dom, submit  # noqa: E402
from test_apply_common import ATS, FakeStore, NOW, no_machine  # noqa: E402

FORMS = ["greenhouse_form.html", "lever_apply.html", "ashby_application.html", "workable_apply.html",
         "local_submit.html"]
BLOCKED = ["greenhouse_form_recaptcha.html", "hcaptcha_form.html", "turnstile_form.html", "login_wall.html",
           "verification_step.html"]


@pytest.fixture(scope="module")
def browser(tmp_path_factory):
    settings = make_settings(tmp_path_factory.mktemp("pw"))
    b = PlaywrightBrowser(settings, network=False, form_wait_s=0.5)
    try:
        b.read_form("data:text/html,<input name=ready>")
    except BrowserUnavailable as exc:
        pytest.skip(f"browser not available: {exc}")
    yield b
    b.close()


def uri(name: str) -> str:
    return (ATS / name).resolve().as_uri()


def shape(fields: list[dict]) -> list[tuple]:
    return [(f["label"], f["name"], f["type"], f["required"], f["options"]) for f in fields]


@pytest.mark.parametrize("name", FORMS + BLOCKED + ["closed_posting.html"])
def test_the_browser_reads_fixtures_exactly_like_the_python_reader(browser, name) -> None:
    read = browser.read_form(uri(name))
    root = dom.parse_html((ATS / name).read_text(encoding="utf-8"))
    assert shape(read.fields) == shape(dom.extract_fields(root))
    assert read.blockers == dom.detect_blockers(root)
    assert read.closed == dom.detect_closed(root.text())


def test_outside_requests_are_aborted(browser) -> None:
    browser.aborted.clear()
    browser.read_form(uri("local_submit.html"))
    assert browser.aborted == ["https://tracker.example/pixel.png"]


def test_fill_only_screenshots_and_never_clicks_submit(browser, tmp_path) -> None:
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.7\n% synthetic\n")
    plan = [{"name": "first_name", "label": "First Name", "type": "text", "value": "Asha"},
            {"name": "email", "label": "Email", "type": "email", "value": "asha.rao@example.com"},
            {"name": "resume", "label": "Resume/CV", "type": "file", "value": str(resume)},
            {"name": "auth", "label": "Are you legally authorized to work in India?", "type": "select", "value": "Yes"},
            {"name": "sponsor", "label": "Will you require visa sponsorship to work in India?", "type": "radio",
             "value": "No"},
            {"name": "consent", "label": "I agree to the privacy policy", "type": "checkbox", "value": True}]
    out = browser.fill_form(uri("local_submit.html"), plan, submit=False, screenshot_path=tmp_path / "shot.png")
    assert out.filled == ["first_name", "email", "auth", "sponsor", "consent"] and out.problems == []
    assert out.held_back == ["Resume/CV"]                  # a dry run never attaches files (they can upload at once)
    assert out.missing_required == ["Why do you want to work at Acme AI?"] and out.submitted is False
    assert Path(out.screenshot_path).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_fill_and_submit_reads_the_confirmation(browser, tmp_path) -> None:
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.7\n% synthetic\n")
    plan = [{"name": "first_name", "label": "First Name", "type": "text", "value": "Asha"},
            {"name": "email", "label": "Email", "type": "email", "value": "asha.rao@example.com"},
            {"name": "resume", "label": "Resume/CV", "type": "file", "value": str(resume)},
            {"name": "auth", "label": "x", "type": "select", "value": "Yes"},
            {"name": "sponsor", "label": "y", "type": "radio", "value": "No"},
            {"name": "consent", "label": "z", "type": "checkbox", "value": True},
            {"name": "why", "label": "Why do you want to work at Acme AI?", "type": "textarea",
             "value": "I shipped a nightly ETL plus web dashboard for 25 warehouse supervisors."}]
    out = browser.fill_form(uri("local_submit.html"), plan, submit=True, screenshot_path=tmp_path / "s.png")
    assert out.missing_required == [] and out.submitted and out.confirmation == "Thank you for applying"
    assert Path(out.after_screenshot_path).is_file() and out.blockers == []


@pytest.mark.parametrize("name", BLOCKED)
def test_blocked_forms_are_not_filled(browser, tmp_path, name) -> None:
    out = browser.fill_form(uri(name), [{"name": "email", "label": "Email", "type": "email",
                                         "value": "asha.rao@example.com"}], submit=True,
                            screenshot_path=tmp_path / "b.png")
    assert out.blockers and out.filled == [] and out.submitted is False and Path(out.screenshot_path).is_file()


def _approved_local_app(tmp_path: Path) -> tuple[FakeStore, object, dict]:
    settings = make_settings(tmp_path)
    store = FakeStore()
    job = store.add("jobs", source_kind="manual", external_id="1", company_name="Acme AI", title="FDE",
                    url=uri("local_submit.html"), status="shortlisted")
    opp = store.add("opportunities", job_id=job["id"], stage="awaiting_approval", priority=50.0, package={})
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.7\n% synthetic\n")
    rv = store.add("resume_versions", job_id=job["id"], version="v1", pdf_path=str(resume), status="approved")
    fields = [{"label": "First Name", "name": "first_name", "type": "text", "required": True, "answer": "Asha"},
              {"label": "Email", "name": "email", "type": "email", "required": True, "answer": "asha.rao@example.com"},
              {"label": "Resume/CV", "name": "resume", "type": "file", "required": True, "answer": str(resume),
               "source": f"resume_versions:{rv['id']}"},
              {"label": "Are you legally authorized to work in India?", "name": "auth", "type": "select",
               "required": True, "options": ["Yes", "No"], "answer": "Yes"},
              {"label": "Will you require visa sponsorship to work in India?", "name": "sponsor", "type": "radio",
               "required": True, "options": ["Yes", "No"], "answer": "No"},
              {"label": "I agree to the privacy policy", "name": "consent", "type": "checkbox", "required": True,
               "answer": True},
              {"label": "Why do you want to work at Acme AI?", "name": "why", "type": "textarea", "required": True,
               "answer": "I shipped a nightly ETL plus web dashboard that replaced a manual daily report."}]
    app = store.add("applications", job_id=job["id"], opportunity_id=opp["id"], ats="other", form_url=job["url"],
                    fields=fields, resume_version_id=rv["id"], status="approved")
    return store, settings, app


def test_submit_with_the_real_browser_is_a_dry_run_until_the_owner_enables_it(browser, tmp_path, monkeypatch) -> None:
    no_machine(monkeypatch)
    store, settings, app = _approved_local_app(tmp_path)
    res = submit(store, settings, application_id=app["id"], browser=browser, now=NOW)
    assert res["status"] == "needs_human" and res["reason"] == DRY_RUN_ERROR and res["dry_run"]
    assert Path(res["screenshot_path"]).is_file()
    store.add("settings", caps={"submit_enabled": True})
    store.update("applications", {"id": app["id"]}, {"status": "approved"})
    done = submit(store, settings, application_id=app["id"], browser=browser, now=NOW)
    assert done["status"] == "submitted" and done["confirmation"] == "Thank you for applying"
    assert store.get("opportunities", app["opportunity_id"])["stage"] == "applied"


def test_a_dry_run_never_attaches_files(browser, tmp_path):
    """Attaching a file can upload it at once on real ATS pages, so dry runs hold files back."""
    page = tmp_path / "form.html"
    page.write_text('<form><label for="n">Full name</label><input id="n" name="name" required>'
                    '<label for="r">Resume</label><input id="r" name="resume" type="file" required>'
                    '<button type="submit">Submit application</button></form>', encoding="utf-8")
    cv = tmp_path / "cv.pdf"
    cv.write_bytes(b"%PDF-1.4 test")
    plan = [{"label": "Full name", "name": "name", "type": "text", "value": "Asha Rao"},
            {"label": "Resume", "name": "resume", "type": "file", "value": str(cv)}]
    out = browser.fill_form(page.as_uri(), plan, submit=False, screenshot_path=tmp_path / "shot.png")
    assert out.held_back == ["Resume"] and "resume" not in out.filled and not out.submitted
    assert "Resume" not in out.missing_required
