"""apply offline (demo, `agent run --offline`): synthetic forms per ATS, fact-based answers, FakeBrowser submits."""
from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from ai_fakes import make_settings
from jobpilot.apply import FakeBrowser, fetch_form, prepare, submit
from jobpilot.apply.forms import offline_form, offline_http
from jobpilot.collect.http import offline_client
from jobpilot.collect.http import offline_http as refusing_client
from test_apply_common import GH_URL, NOW, Web, no_machine, world


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(self, request, **kw):
        raise AssertionError(f"offline code tried to reach {request.url}")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)


def test_offline_clients_are_recognised(tmp_path) -> None:
    assert offline_http(refusing_client()) and offline_http(offline_client(make_settings(tmp_path)))
    assert not offline_http(None) and not offline_http(Web().client())


@pytest.mark.parametrize("url,ats,names", [
    (GH_URL, "greenhouse", {"first_name", "last_name", "email", "resume", "location"}),
    ("https://jobs.lever.co/ledgerco/6ed76ce8-4156-4b60-b120-000000000001", "lever", {"name", "email", "resume"}),
    ("https://jobs.ashbyhq.com/quillstack/6ed76ce8-4156-4b60-b120-000000000001", "ashby",
     {"_systemfield_name", "_systemfield_email", "_systemfield_resume"}),
    ("https://apply.workable.com/northwind/j/3F2A1B9C7D/", "workable", {"firstname", "lastname", "email", "resume"}),
    ("https://acmeai.example/careers/fde", "other", {"name", "email", "resume"}),
])
def test_offline_forms_have_standard_fields_and_two_open_questions(tmp_path, url, ats, names) -> None:
    job = {"url": url, "company_name": "Acme AI", "title": "Forward Deployed Engineer"}
    form = fetch_form(make_settings(tmp_path), job, http=refusing_client())
    assert form["ats"] == ats and form["source"] == "offline" and form["known"] and form["blockers"] == []
    required = {f["name"] for f in form["fields"] if f["required"]}
    assert names <= required and "why_us" in required
    labels = [f["label"] for f in form["fields"]]
    assert "Why do you want to work at Acme AI?" in labels and "Tell us about a project you are proud of." in labels


def test_no_client_with_the_fake_llm_or_a_page_less_fake_browser_is_offline_too(tmp_path) -> None:
    settings = make_settings(tmp_path)
    assert fetch_form(settings, {"url": GH_URL})["source"] == "offline"
    ashby = "https://jobs.ashbyhq.com/quillstack/6ed76ce8-4156-4b60-b120-000000000001"
    form = fetch_form(settings, {"url": ashby, "company_name": "Quillstack"}, http=Web().client(),
                      browser=FakeBrowser())
    assert form["source"] == "offline" and form["form_url"] == ashby + "/application"
    assert offline_form("greenhouse", {}, {"url": GH_URL})["fields"][-2]["label"] == \
        "Why do you want to work at the company?"


def test_an_offline_application_is_complete_and_fake_submitted(tmp_path, monkeypatch) -> None:
    no_machine(monkeypatch)
    w = world(tmp_path)
    w["pdf"].unlink()                                       # no Edge/Chrome in CI: only the HTML resume exists
    Path(w["resume"]["html_path"]).write_text("<html><body>resume</body></html>", encoding="utf-8")
    out = prepare(w["store"], w["settings"], job_id=w["job"]["id"], http=refusing_client(), browser=FakeBrowser())
    assert out["status"] == "prepared" and out["unknown_required"] == [] and out["checks_ok"]
    row = w["store"].get("applications", out["application_id"])
    fields = {f["name"]: f for f in row["fields"]}
    why = fields["why_us"]
    assert why["source"] == "offline:facts" and why["fact_ids"] and why["answer"].startswith("The Forward Deployed")
    assert why["checks"]["ok"] and fields["resume"]["answer"] == w["resume"]["html_path"]
    assert fields["project"]["answer"] is None                                     # optional: left empty
    assert row["checks"]["form"]["source"] == "offline"
    w["store"].update("applications", {"id": row["id"]}, {"status": "approved"})
    browser = FakeBrowser()
    res = submit(w["store"], w["settings"], application_id=row["id"], browser=browser, now=NOW)
    assert res["status"] == "submitted" and browser.submits == [row["form_url"]]
    assert w["store"].get("opportunities", w["opportunity"]["id"])["stage"] == "applied"


def test_offline_answers_only_cover_questions_facts_can_answer(tmp_path) -> None:
    from jobpilot.apply.answering import AnswerContext, offline_answer
    from jobpilot.apply.answers import load_answers
    from jobpilot.rag.profile import load_profile
    from test_apply_common import FakeStore

    settings = make_settings(tmp_path)
    ctx = AnswerContext(store=FakeStore(), settings=settings, job={"id": 1, "title": "FDE"},
                        company={"id": 1, "name": "Acme AI"}, answers=load_answers(settings),
                        profile=load_profile(settings), offline=True)
    project = offline_answer(ctx, {"label": "Tell us about a project you are proud of.", "type": "textarea"})
    assert project["answer"].startswith("I ") and project["checks"]["ok"] and project["fact_ids"]
    clearance = offline_answer(ctx, {"label": "What is your security clearance level?", "type": "text"})
    assert clearance["answer"] is None and "answer it yourself" in clearance["reason"]
    letter = offline_answer(ctx, {"label": "Cover letter", "type": "textarea"}, cover_letter=True)
    assert letter["answer"].startswith("Hello Acme AI team,") and letter["answer"].endswith("Asha")
    assert len(letter["fact_ids"]) == 2 and letter["checks"]["ok"]
