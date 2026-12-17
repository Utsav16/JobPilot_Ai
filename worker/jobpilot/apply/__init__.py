"""Applications (CONTRACTS §15): detect the ATS, read its form, prepare true answers, submit only when approved.

    jobpilot.apply.detect_ats(url) -> ("greenhouse", {"board": "...", "job_id": "..."}) | ("other", {})
    jobpilot.apply.fetch_form(settings, job, *, http=None, browser=None) -> {"ats", "form_url", "fields": [...], ...}
    jobpilot.apply.prepare(store, settings, *, job_id, opportunity_id=None, resume_version_id=None, http=None,
                           browser=None) -> dict          # upserts `applications` (prepared | needs_human | failed)
    jobpilot.apply.submit(store, settings, *, application_id, browser=None, now=None, dry_run=None) -> dict
    jobpilot.apply.browser.PlaywrightBrowser(settings) / jobpilot.apply.browser.FakeBrowser(...)

Answers come only from `profile/answers.yaml` (`load_answers`) and facts.yaml; open questions use `task="answer"`
with cited facts and are checked like outreach. Unknown required fields, CAPTCHAs, login walls and email
verification steps hand the application to the owner (`needs_human`). Nothing is submitted unless the row is
`approved`, and a real browser submits only when the owner turned on `submit_enabled` (CONTRACTS §12).
"""
from __future__ import annotations

from . import browser
from .answers import Answers, AnswersInvalid, AnswersMissing, load_answers
from .ats import detect_ats, form_url
from .browser import BrowserError, BrowserUnavailable, FakeBrowser, PlaywrightBrowser
from .fields import classify, match_option
from .forms import FormUnavailable, fetch_form
from .preparation import prepare
from .submission import DRY_RUN_ERROR, screenshot_dir, submit

__all__ = ["Answers", "AnswersInvalid", "AnswersMissing", "BrowserError", "BrowserUnavailable", "DRY_RUN_ERROR",
           "FakeBrowser", "FormUnavailable", "PlaywrightBrowser", "browser", "classify", "detect_ats", "fetch_form",
           "form_url", "load_answers", "match_option", "prepare", "screenshot_dir", "submit"]
