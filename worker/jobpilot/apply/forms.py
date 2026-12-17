"""`fetch_form(settings, job, *, http=None, browser=None) -> dict` (CONTRACTS §15): the questions of a job's form.

Public form APIs first, a browser second:

* Greenhouse: the job board API with `?questions=true`
  (`https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{id}?questions=true`) lists every question, the
  location question, the EEOC compliance questions, demographic questions and GDPR consent requirements.
* Lever: the postings API (`https://api.lever.co/v0/postings/{site}/{id}`) confirms the posting and gives its
  apply URL; the fields are Lever's standard apply form. Lever's custom questions are not in the public API, so when
  a browser is given the live form is read too and its extra questions are added.
* Ashby, Workable, SmartRecruiters and others: the browser reads the form page. Without a browser the field list is
  empty and `known` is False (prepare then hands the application to the owner).

Offline (the demo and `agent run --offline`): with an HTTP client that refuses the network (`collect.http.offline_http`),
or no client and the fake LLM, or a fake browser that has no page for the form, the form is a synthetic one per ATS
(`offline_form`: the ATS's standard fields plus two open questions; `source='offline'`). Nothing touches the network,
and FakeBrowser can fill and "submit" it.

Every request goes through core's `PoliteClient` (robots.txt, ≥ 1 s per host, settings.user_agent, retries). A real
browser reads a page only if robots.txt allows it. Returns
`{"ats", "form_url", "fields": [{"label","name","type","required","options"}], "source", "known", "title",
"blockers", "notes"}`. Raises FormUnavailable (permanent=True for a closed or blocked posting).
"""
from __future__ import annotations

import html
import logging
import re
from typing import Any
from urllib.parse import quote, urlsplit

from ..collect.http import FetchError, OfflineTransport, PoliteClient, RobotsBlocked, RobotsRules, ensure_client
from .ats import detect_ats, form_url
from .fields import normalize_field

log = logging.getLogger(__name__)

GREENHOUSE_API = "https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job_id}"
LEVER_API = {"": "https://api.lever.co/v0/postings/{board}/{job_id}",
             "eu": "https://api.eu.lever.co/v0/postings/{board}/{job_id}"}
ATS_KINDS = ("greenhouse", "lever", "ashby", "workable", "smartrecruiters")

LEVER_STANDARD: list[dict[str, Any]] = [
    {"label": "Resume/CV", "name": "resume", "type": "file", "required": True},
    {"label": "Full name", "name": "name", "type": "text", "required": True},
    {"label": "Email", "name": "email", "type": "email", "required": True},
    {"label": "Phone", "name": "phone", "type": "tel", "required": False},
    {"label": "Current location", "name": "location", "type": "text", "required": False},
    {"label": "Current company", "name": "org", "type": "text", "required": False},
    {"label": "LinkedIn URL", "name": "urls[LinkedIn]", "type": "url", "required": False},
    {"label": "GitHub URL", "name": "urls[GitHub]", "type": "url", "required": False},
    {"label": "Portfolio URL", "name": "urls[Portfolio]", "type": "url", "required": False},
    {"label": "Other website", "name": "urls[Other]", "type": "url", "required": False},
    {"label": "Additional information", "name": "comments", "type": "textarea", "required": False},
]


_OFFLINE_STANDARD: dict[str, list[dict[str, Any]]] = {
    "greenhouse": [
        {"label": "First Name", "name": "first_name", "type": "text", "required": True},
        {"label": "Last Name", "name": "last_name", "type": "text", "required": True},
        {"label": "Email", "name": "email", "type": "email", "required": True},
        {"label": "Phone", "name": "phone", "type": "tel", "required": False},
        {"label": "Resume/CV", "name": "resume", "type": "file", "required": True},
        {"label": "Location (City)", "name": "location", "type": "text", "required": True},
        {"label": "LinkedIn Profile", "name": "question_1", "type": "url", "required": False},
        {"label": "How did you hear about this job?", "name": "question_2", "type": "select", "required": False,
         "options": ["LinkedIn", "Company website", "Referral", "Other"]},
        {"label": "Gender", "name": "gender", "type": "select", "required": False,
         "options": ["Male", "Female", "Decline To Self Identify"]},
    ],
    "lever": LEVER_STANDARD,
    "ashby": [
        {"label": "Name", "name": "_systemfield_name", "type": "text", "required": True},
        {"label": "Email", "name": "_systemfield_email", "type": "email", "required": True},
        {"label": "Resume", "name": "_systemfield_resume", "type": "file", "required": True},
        {"label": "Phone", "name": "_systemfield_phone", "type": "tel", "required": False},
        {"label": "LinkedIn Profile", "name": "linkedin", "type": "url", "required": False},
    ],
    "workable": [
        {"label": "First name", "name": "firstname", "type": "text", "required": True},
        {"label": "Last name", "name": "lastname", "type": "text", "required": True},
        {"label": "Email", "name": "email", "type": "email", "required": True},
        {"label": "Phone", "name": "phone", "type": "tel", "required": False},
        {"label": "Resume", "name": "resume", "type": "file", "required": True},
    ],
    "other": [
        {"label": "Full name", "name": "name", "type": "text", "required": True},
        {"label": "Email", "name": "email", "type": "email", "required": True},
        {"label": "Phone", "name": "phone", "type": "tel", "required": False},
        {"label": "Resume", "name": "resume", "type": "file", "required": True},
        {"label": "LinkedIn URL", "name": "linkedin", "type": "url", "required": False},
    ],
}


def offline_form(ats: str, info: dict, job: dict[str, Any]) -> dict[str, Any]:
    """A synthetic form for offline runs: the ATS's standard fields plus a required 'why us' and an optional project
    question. No network; the form URL is the job's own (FakeBrowser fills any URL it has no page for)."""
    company = (job.get("company_name") or "").strip() or "the company"
    fields = [normalize_field(f) for f in _OFFLINE_STANDARD.get(ats, _OFFLINE_STANDARD["other"])]
    fields += [normalize_field({"label": f"Why do you want to work at {company}?", "name": "why_us",
                                "type": "textarea", "required": True}),
               normalize_field({"label": "Tell us about a project you are proud of.", "name": "project",
                                "type": "textarea", "required": False})]
    return {"ats": ats, "form_url": form_url(ats, info, job.get("url") or "") or (job.get("url") or ""),
            "fields": fields, "source": "offline", "known": True, "title": job.get("title") or "", "blockers": [],
            "notes": ["offline run: a synthetic form (no network was used)"]}


def offline_http(http: Any) -> bool:
    """True for a client that refuses every request (`collect.http.offline_http` / `offline_client`)."""
    inner = getattr(http, "_client", http)
    return isinstance(getattr(inner, "_transport", None), OfflineTransport)


class FormUnavailable(RuntimeError):
    """The form cannot be read. `permanent` = the posting is closed or reading it is not allowed (do not retry)."""

    def __init__(self, message: str, *, permanent: bool, status: int | None = None) -> None:
        super().__init__(message)
        self.permanent = permanent
        self.status = status


def job_ats(job: dict[str, Any]) -> tuple[str, dict]:
    """ATS from the URL, completed with the collector's metadata (source_kind/source_token/external_id)."""
    ats, info = detect_ats(job.get("url") or "")
    kind, token, ext = job.get("source_kind"), job.get("source_token"), job.get("external_id")
    if ats == "other" and kind in ATS_KINDS and token and ext:
        return kind, {"board": token, "job_id": str(ext)}
    if ats == kind and not info.get("board") and token:
        info = {**info, "board": token}
    return ats, info


# ----------------------------------------------------------------------------------------------- Greenhouse
_GH_TYPES = {"input_text": "text", "input_file": "file", "textarea": "textarea",
             "multi_value_single_select": "select", "multi_value_multi_select": "multiselect",
             "input_hidden": None}


def _gh_question(q: dict[str, Any]) -> dict[str, Any] | None:
    """One Greenhouse question (it may offer several inputs, e.g. resume file or resume text) -> one field."""
    inputs = [f for f in q.get("fields") or [] if _GH_TYPES.get(str(f.get("type"))) is not None]
    if not inputs:
        return None
    main = next((f for f in inputs if f.get("type") == "input_file"), inputs[0])
    ftype = _GH_TYPES[str(main.get("type"))] or "text"
    options = [str(v.get("label")) for v in main.get("values") or [] if v.get("label") is not None]
    field = normalize_field({"label": q.get("label"), "name": main.get("name"), "type": ftype,
                             "required": q.get("required"), "options": options})
    alternatives = [f.get("name") for f in inputs if f is not main and f.get("type") == "textarea"]
    if alternatives:
        field["text_alternative"] = alternatives[0]
    return field


def greenhouse_fields(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Fields from a Greenhouse `jobs/{id}?questions=true` response, in form order."""
    out: list[dict[str, Any]] = []
    for group in ("questions", "location_questions"):
        for q in data.get(group) or []:
            f = _gh_question(q)
            if f:
                out.append(f)
    for block in data.get("compliance") or []:
        for q in block.get("questions") or []:
            f = _gh_question(q)
            if f:
                f["eeo"] = True
                out.append(f)
    demo = data.get("demographic_questions")
    for q in (demo.get("questions") or []) if isinstance(demo, dict) else []:
        options = [str(o.get("label")) for o in q.get("answer_options") or [] if o.get("label")]
        qtype = {"multi_value_single_select": "select", "multi_value_multi_select": "multiselect"}.get(
            str(q.get("type")), "select")
        f = normalize_field({"label": q.get("label"), "name": f"demographic_{q.get('id')}", "type": qtype,
                             "required": q.get("required"), "options": options})
        f["eeo"] = True
        out.append(f)
    for item in data.get("data_compliance") or []:
        for flag, what in (("requires_consent", "storing my application data"),
                           ("requires_processing_consent", "processing my application data"),
                           ("requires_retention_consent", "keeping my data for future openings")):
            if item.get(flag):
                out.append(normalize_field({"label": f"I consent to {what} ({str(item.get('type') or 'gdpr').upper()})",
                                            "name": f"data_compliance[{item.get('type') or 'gdpr'}_{flag}]",
                                            "type": "checkbox", "required": flag != "requires_retention_consent"}))
    return out


def _greenhouse(http: PoliteClient, info: dict, job: dict) -> dict[str, Any]:
    board, job_id = info.get("board"), info.get("job_id")
    if not board or not job_id:
        raise FormUnavailable("Greenhouse posting without a board token or job id", permanent=True)
    url = GREENHOUSE_API.format(board=quote(str(board), safe=""), job_id=quote(str(job_id), safe=""))
    data = _get_json(http, url, params={"questions": "true"})
    return {"ats": "greenhouse", "form_url": data.get("absolute_url") or job.get("url") or "",
            "fields": greenhouse_fields(data), "source": "api", "known": True,
            "title": html.unescape(str(data.get("title") or job.get("title") or ""))}


# ----------------------------------------------------------------------------------------------- Lever
def _lever(http: PoliteClient, info: dict, job: dict) -> dict[str, Any]:
    board, job_id = info.get("board"), info.get("job_id")
    if not board or not job_id:
        raise FormUnavailable("Lever posting without a site or posting id", permanent=True)
    api = LEVER_API["eu" if info.get("region") == "eu" else ""]
    data = _get_json(http, api.format(board=quote(str(board), safe=""), job_id=quote(str(job_id), safe="")))
    apply_url = data.get("applyUrl") or form_url("lever", info, job.get("url") or "")
    return {"ats": "lever", "form_url": apply_url, "fields": [normalize_field(f) for f in LEVER_STANDARD],
            "source": "standard", "known": True, "title": str(data.get("text") or job.get("title") or "")}


def _get_json(http: PoliteClient, url: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        data = http.get_json(url, params=params)
    except RobotsBlocked as exc:
        raise FormUnavailable(f"robots.txt does not allow reading this form ({exc})", permanent=True) from exc
    except FetchError as exc:
        permanent = exc.status in (404, 410)
        what = "the posting is closed or gone" if permanent else "the form API did not answer"
        raise FormUnavailable(f"{what} ({exc})", permanent=permanent, status=exc.status) from exc
    if not isinstance(data, dict):
        raise FormUnavailable("the form API answered with an unexpected shape", permanent=False)
    return data


# ----------------------------------------------------------------------------------------------- browser
def robots_allows(http: PoliteClient, url: str) -> tuple[bool, str]:
    """Whether robots.txt lets JobPilot open `url` (RFC 9309: 4xx = allowed, 5xx/unreachable = not allowed)."""
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        return True, "local page"
    robots_url = f"{parts.scheme}://{parts.netloc}/robots.txt"
    try:
        resp = http.get(robots_url)
    except FetchError as exc:
        if exc.status is not None and 400 <= exc.status < 500:
            return True, "no robots.txt"
        return False, "robots.txt could not be read, so the page is treated as disallowed"
    agent = http.user_agent.split("/", 1)[0].split()[0]
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    if RobotsRules.parse(resp.text, agent).allowed(path):
        return True, "allowed by robots.txt"
    return False, "robots.txt disallows automated access to this page"


def browser_read(browser: Any, url: str, *, http: PoliteClient | None) -> dict[str, Any]:
    """Read a form with a browser (robots.txt first for real browsers)."""
    if getattr(browser, "real", True) and http is not None:
        ok, why = robots_allows(http, url)
        if not ok:
            raise FormUnavailable(f"{why}; apply by hand", permanent=True)
    read = browser.read_form(url)
    if read.closed:
        raise FormUnavailable(f"the posting looks closed: {read.closed!r}", permanent=True)
    fields = [normalize_field(f) for f in read.fields]
    return {"fields": fields, "blockers": list(read.blockers), "known": bool(read.known),
            "title": read.title, "final_url": read.final_url or url}


def _merge(base: list[dict[str, Any]], extra: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Standard fields plus live-form fields that the standard list does not cover (matched by name or label)."""
    names = {f["name"] for f in base}
    labels = {re.sub(r"\W+", " ", f["label"].lower()).strip() for f in base}
    out = list(base)
    for f in extra:
        if f["name"] in names or re.sub(r"\W+", " ", f["label"].lower()).strip() in labels:
            continue
        out.append(f)
    return out


def fetch_form(settings: Any, job: dict[str, Any], *, http: Any = None, browser: Any = None) -> dict[str, Any]:
    """The form for `job` (see module docstring). `http`: PoliteClient or httpx.Client; `browser`: optional."""
    ats, info = job_ats(job)
    if offline_http(http) or (http is None and settings.llm.provider == "fake"):
        return offline_form(ats, info, job)
    client, owned = ensure_client(http, settings)
    notes: list[str] = []
    try:
        if ats == "greenhouse":
            return {**_greenhouse(client, info, job), "blockers": [], "notes": notes}
        if ats == "lever":
            form = _lever(client, info, job)
            blockers: list[str] = []
            if browser is not None:
                live = browser_read(browser, form["form_url"], http=client)
                blockers = live["blockers"]
                if live["known"]:
                    form["fields"] = _merge(form["fields"], live["fields"])
                    form["source"] = "standard+browser"
            else:
                notes.append("Lever's custom questions are only visible in the live form (no browser given)")
            return {**form, "blockers": blockers, "notes": notes}
        url = form_url(ats, info, job.get("url") or "")
        if not url:
            raise FormUnavailable("the job has no URL", permanent=True)
        if browser is None:
            notes.append(f"{ats} forms are read with a browser; none was given")
            return {"ats": ats, "form_url": url, "fields": [], "source": "none", "known": False,
                    "title": job.get("title") or "", "blockers": [], "notes": notes}
        live = browser_read(browser, url, http=client)
        if not live["known"] and not getattr(browser, "real", True):
            return offline_form(ats, info, job)          # a fake browser without this page: the offline form
        return {"ats": ats, "form_url": live["final_url"] if live["known"] else url,
                "fields": live["fields"],
                "source": "browser", "known": live["known"], "title": live["title"] or job.get("title") or "",
                "blockers": live["blockers"], "notes": notes}
    finally:
        if owned:
            client.close()


__all__ = ["FormUnavailable", "LEVER_STANDARD", "browser_read", "fetch_form", "greenhouse_fields", "job_ats",
           "offline_form", "offline_http", "robots_allows"]
