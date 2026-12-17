"""Which ATS hosts a job posting, from its URL (CONTRACTS §15 `detect_ats`).

    detect_ats("https://job-boards.greenhouse.io/acmeai/jobs/4001") -> ("greenhouse", {"board": "acmeai", "job_id": "4001"})
    detect_ats("https://jobs.lever.co/ledgerco/6ed7...0001/apply")  -> ("lever", {"board": "ledgerco", "job_id": "6ed7...0001"})
    detect_ats("https://example.com/careers")                       -> ("other", {})

Every ATS uses the same two keys: `board` (Greenhouse board token, Lever site, Ashby organisation, Workable account,
SmartRecruiters company) and `job_id`. Lever and Greenhouse EU hosts add `"region": "eu"`. Embedded boards on a
company's own site (`?gh_jid=`, `?ashby_jid=`) give the job id without the board; `fetch_form` then
falls back to the job row's collector metadata (`source_token`).
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlsplit

_GH_HOSTS = ("boards.greenhouse.io", "job-boards.greenhouse.io", "boards.eu.greenhouse.io",
             "job-boards.eu.greenhouse.io")
_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"


def _parts(url: str) -> tuple[str, list[str], dict[str, list[str]]]:
    raw = (url or "").strip()
    if raw and "://" not in raw:
        raw = "https://" + raw
    try:
        p = urlsplit(raw)
        host = (p.hostname or "").lower()
    except ValueError:
        return "", [], {}
    return host, [s for s in p.path.split("/") if s], parse_qs(p.query)


def detect_ats(url: str) -> tuple[str, dict]:
    """("greenhouse" | "lever" | "ashby" | "workable" | "smartrecruiters", {"board", "job_id", ...}) or ("other", {})."""
    host, path, query = _parts(url)
    if not host:
        return "other", {}
    if host in _GH_HOSTS:
        info: dict = {"region": "eu"} if ".eu." in host else {}
        if path[:1] == ["embed"] and query.get("for") and query.get("token"):
            return "greenhouse", {**info, "board": query["for"][0], "job_id": query["token"][0]}
        if len(path) >= 3 and path[1] == "jobs" and path[2].isdigit():
            return "greenhouse", {**info, "board": path[0], "job_id": path[2]}
    if query.get("gh_jid") and query["gh_jid"][0].isdigit():
        return "greenhouse", {"board": None, "job_id": query["gh_jid"][0]}
    if host in ("jobs.lever.co", "jobs.eu.lever.co"):
        info = {"region": "eu"} if host.startswith("jobs.eu.") else {}
        if len(path) >= 2 and re.fullmatch(_UUID, path[1]):
            return "lever", {**info, "board": path[0], "job_id": path[1]}
    if host == "jobs.ashbyhq.com" and len(path) >= 2 and re.fullmatch(_UUID, path[1]):
        return "ashby", {"board": path[0], "job_id": path[1]}
    if query.get("ashby_jid") and re.fullmatch(_UUID, query["ashby_jid"][0]):
        return "ashby", {"board": None, "job_id": query["ashby_jid"][0]}
    if host == "apply.workable.com" and len(path) >= 3 and path[1] == "j":
        return "workable", {"board": path[0], "job_id": path[2]}
    if host.endswith(".workable.com") and host.count(".") == 2 and len(path) >= 2 and path[0] == "j":
        return "workable", {"board": host.split(".")[0], "job_id": path[1]}
    if host in ("jobs.smartrecruiters.com", "careers.smartrecruiters.com") and len(path) >= 2:
        job = re.match(r"^(\d{6,})", path[1])
        if job:
            return "smartrecruiters", {"board": path[0], "job_id": job.group(1)}
    return "other", {}


def form_url(ats: str, info: dict, job_url: str) -> str:
    """The page that holds the application form (the posting page for Greenhouse, `/apply` for Lever, ...)."""
    url = (job_url or "").strip()
    board, job_id = info.get("board"), info.get("job_id")
    if ats == "lever" and board and job_id:
        host = "jobs.eu.lever.co" if info.get("region") == "eu" else "jobs.lever.co"
        return f"https://{host}/{board}/{job_id}/apply"
    if ats == "ashby" and board and job_id:
        return f"https://jobs.ashbyhq.com/{board}/{job_id}/application"
    if ats == "workable" and board and job_id:
        return f"https://apply.workable.com/{board}/j/{job_id}/apply/"
    return url


__all__ = ["detect_ats", "form_url"]
