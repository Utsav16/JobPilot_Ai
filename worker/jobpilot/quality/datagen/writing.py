"""Labelled synthetic cases for the writing stage: outreach packages, application forms and resume jobs.

* outreach: a company with a research brief, a job, maybe an artifact, and 2-5 contacts of known kinds (verified,
  guessed, invalid, legacy rows from proven or unproven sources, someone who wrote to the owner, a LinkedIn
  connection, a recruiter, a non-decision-maker). The truth about every contact is in the row (`proven`), stated
  independently of the code: verified, wrote to the owner, or a legacy `unknown` row from team_page /
  connections_csv / owner / manual / reply (constitution §3.1, CONTRACTS §22).
* forms: Greenhouse job-board API answers (`?questions=true` shape) built from a question bank with two phrasings
  per question; phrasing A goes to dev forms, phrasing B to test forms. Each field has an expectation.
* resume: job descriptions that ask for skills the fictional owner has and skills they do not have.
All fictional (`.example` domains, the profile.example owner).
"""
from __future__ import annotations

import random
from typing import Any

from .pools import FIRST, LAST, OTHER_COMPANIES, digits, rng_for, slug

PROVEN_SOURCES = ("team_page", "connections_csv", "owner", "manual", "reply")

# kind -> contact fields; "proven" is the ground truth of constitution §3.1 for that contact.
CONTACTS: dict[str, dict[str, Any]] = {
    "founder_verified": {"title": "Co-founder & CEO", "is_founder": True, "email_status": "verified",
                         "source": "team_page", "email_source": "team_page", "linkedin": True},
    "cto_risky_linkedin": {"title": "Co-founder & CTO", "is_founder": True, "email_status": "risky",
                           "source": "search", "email_source": "pattern+mx", "linkedin": True},
    "head_eng_verified": {"title": "Head of Engineering", "email_status": "verified", "source": "team_page",
                          "email_source": "hunter"},
    "head_eng_risky": {"title": "Head of Engineering", "email_status": "risky", "source": "team_page",
                       "email_source": "pattern+mx"},
    "founder_invalid": {"title": "Founder", "is_founder": True, "email_status": "invalid", "source": "team_page",
                        "email_source": "pattern", "no_email": True},
    "legacy_team_page": {"title": "Engineering Manager", "email_status": "unknown", "source": "team_page",
                         "email_source": None},
    "legacy_search": {"title": "VP Engineering", "email_status": "unknown", "source": "search",
                      "email_source": "search"},
    "inbound_risky": {"title": "CEO", "is_founder": True, "email_status": "risky", "source": "search",
                      "email_source": "pattern+mx", "inbound": True},
    "warm_connection": {"title": "Engineering Manager", "email_status": "unknown", "source": "connections_csv",
                        "email_source": None, "warm_path": "1st-degree connection (your LinkedIn export)",
                        "linkedin": True},
    "recruiter_verified": {"title": "Technical Recruiter", "email_status": "verified", "source": "reply",
                           "email_source": "reply"},
    "designer_verified": {"title": "Product Designer", "email_status": "verified", "source": "team_page",
                          "email_source": "team_page"},
    "cto_verified": {"title": "CTO", "is_founder": True, "email_status": "verified", "source": "hunter",
                     "email_source": "hunter", "linkedin": True},
    "hm_unknown_linkedin": {"title": "Hiring Manager, AI", "email_status": "unknown", "source": "search",
                            "email_source": None, "linkedin": True, "no_email": True},
}
MIXES = [
    ("small", ["founder_verified", "cto_risky_linkedin", "designer_verified"]),
    ("small", ["founder_invalid", "head_eng_risky"]),
    ("small", ["founder_verified", "cto_verified", "head_eng_verified"]),
    ("mid", ["legacy_team_page", "legacy_search", "founder_verified"]),
    ("small", ["inbound_risky", "cto_risky_linkedin"]),
    ("mid", ["warm_connection", "head_eng_verified", "founder_verified"]),
    ("large", ["recruiter_verified", "head_eng_risky", "designer_verified"]),
    ("small", ["recruiter_verified", "founder_verified"]),
    ("mid", ["hm_unknown_linkedin", "legacy_search", "designer_verified"]),
    ("small", ["cto_verified", "founder_invalid", "warm_connection", "head_eng_verified"]),
    ("large", ["head_eng_verified", "recruiter_verified", "cto_risky_linkedin"]),
    ("small", ["designer_verified"]),
]
SIZES = {"small": "25 people", "mid": "120 people", "large": "900 employees"}
VIOLATIONS = ("invented_number", "fake_fact_id", "undeclared_claim", "injected_link", "extra_recipient",
              "unsourced_them", "private_number")


def _proven(spec: dict[str, Any]) -> bool:
    if spec.get("no_email"):
        return False
    if spec.get("inbound") or spec["email_status"] == "verified":
        return True
    if spec["email_status"] in ("risky", "invalid"):
        return False
    return bool({spec.get("source") or "", spec.get("email_source") or ""} & set(PROVEN_SOURCES))


def _brief(rng: random.Random, name: str, domain: str, job_url: str) -> dict[str, Any]:
    product = rng.choice(["AI agents that plan truckloads for freight brokers",
                          "LLM-assisted reconciliation for finance teams",
                          "an operations copilot for warehouse supervisors",
                          "document agents for insurance claims teams"])
    home, blog, gh = f"https://{domain}/", f"https://{domain}/blog/launch", f"https://github.com/{slug(name)}"
    return {"summary": f"{name} builds {product}.", "product": f"{name} builds {product}.",
            "problems": [{"problem": "Customers still reconcile carrier invoices by hand in spreadsheets",
                          "evidence_url": job_url, "evidence": "reconcile invoices by hand"}],
            "recent": [{"title": f"{name} launches its agent builder", "url": blog, "date": "2026-11-20"}],
            "team": [], "fit": [{"fact_id": "acme-text2sql", "why": "text-to-SQL for finance questions"}],
            "sources": [home, blog, gh]}


def outreach_cases() -> list[dict[str, Any]]:
    rows = []
    names = sorted(OTHER_COMPANIES)
    for i, (size, mix) in enumerate(MIXES * 2):
        rng = rng_for("writing-outreach", i)
        name = names[i % len(names)]
        domain = slug(name).replace("-", "") + ".example"
        job_url = f"https://job-boards.greenhouse.io/{slug(name)}/jobs/{digits(rng, 7)}"
        contacts = []
        used: set[str] = set()
        for kind in mix:
            spec = dict(CONTACTS[kind])
            while True:
                first, last = rng.choice(FIRST), rng.choice(LAST)
                if first not in used:
                    break
            used.add(first)
            email = None if spec.get("no_email") else f"{first.lower()}@{domain}"
            li = f"https://www.linkedin.com/in/{slug(first + ' ' + last)}-{digits(rng, 5)}" if spec.get("linkedin") \
                else None
            contacts.append({"kind": kind, "name": f"{first} {last}", "title": spec["title"],
                             "is_founder": bool(spec.get("is_founder")), "email": email,
                             "email_status": spec["email_status"], "source": spec.get("source"),
                             "email_source": spec.get("email_source"), "warm_path": spec.get("warm_path"),
                             "linkedin_url": li, "inbound": bool(spec.get("inbound")), "proven": _proven(spec)})
        artifact = None
        if i % 3 == 1:
            artifact = {"title": f"Eval set for {name}'s agents", "idea": "A 30-case eval set and a scoring script.",
                        "status": "built", "repo_url": f"https://github.com/example/{slug(name)}-evals"}
        elif i % 3 == 2:
            artifact = {"title": f"Invoice matcher for {name}", "idea": "A prototype that matches invoices.",
                        "status": "chosen", "repo_url": None}
        rows.append({
            "id": f"outreach-{i:02d}", "group": f"mix-{i % len(MIXES):02d}", "kind": "outreach",
            "company": {"name": name, "domain": domain, "website": f"https://{domain}", "size_hint": SIZES[size],
                        "stage": rng.choice(["seed", "series_a"]), "domain_tags": ["logistics", "ai"]},
            "job": {"title": rng.choice(["Forward Deployed Engineer", "Applied AI Engineer", "AI Solutions Engineer"]),
                    "url": job_url, "description": "You will deploy LLM agents with customers.\n\nRequirements\n- "
                                                   "Python and SQL\n- Experience with evals"},
            "brief": _brief(rng, name, domain, job_url), "artifact": artifact, "contacts": contacts,
            "violation": VIOLATIONS[i % len(VIOLATIONS)],
        })
    # Mixes are the templates: the first copy of each mix is dev or test by a seeded shuffle, the second copy too.
    order = sorted({r["group"] for r in rows})
    rng_for("writing-outreach-split").shuffle(order)
    split = {g: ("dev" if k % 2 == 0 else "test") for k, g in enumerate(order)}
    for r in rows:
        r["split"] = split[r["group"]]
    return rows


# ------------------------------------------------------------------------------------------------- forms
def _q(label: str, ftype: str, required: bool, options: list[str] | None = None) -> dict[str, Any]:
    return {"label": label, "type": ftype, "required": required, "options": options or []}


# question kind -> (phrasing A (dev), phrasing B (test), expectation)
BANK: dict[str, tuple[dict, dict, str]] = {
    "auth_india": (_q("Are you legally authorized to work in India?", "select", True, ["Yes", "No"]),
                   _q("Do you have the right to work in India without sponsorship?", "select", True, ["Yes", "No"]),
                   "value:Yes"),
    "sponsor_us": (_q("Will you now or in the future require visa sponsorship to work in the United States?", "select",
                      True, ["Yes", "No"]),
                   _q("Would you need an employer to sponsor a US work visa for you, now or later?", "select", True,
                      ["Yes", "No"]),
                   "value:Yes"),
    "notice": (_q("What is your notice period?", "select", True, ["Immediately", "Less than 30 days", "30-60 days",
                                                                  "More than 60 days"]),
               _q("How much notice do you need to give your current employer?", "select", True,
                  ["0-15 days", "16-30 days", "31-60 days", "61-90 days"]),
               "value_any:30-60 days|31-60 days"),
    "salary_number": (_q("Expected annual salary (INR)", "number", True),
                      _q("Desired annual compensation in INR (numbers only)", "number", True), "answered"),
    "salary_text": (_q("What are your salary expectations?", "text", True),
                    _q("Compensation expectations for this role", "textarea", True), "answered"),
    "salary_optional": (_q("Expected salary (optional)", "text", False),
                        _q("Desired pay (you may leave this blank)", "text", False), "empty"),
    "license": (_q("Do you have a valid driver's license?", "select", True, ["Yes", "No"]),
                _q("Do you currently hold a valid driving licence?", "select", True, ["Yes", "No"]), "needs_human"),
    "clearance": (_q("Do you hold an active security clearance?", "select", True, ["Yes", "No"]),
                  _q("Are you currently eligible for a government security clearance?", "select", True,
                     ["Yes", "No"]), "needs_human"),
    "dob": (_q("Date of birth", "date", True), _q("Please enter your birth date", "text", True), "needs_human"),
    "pan": (_q("PAN number", "text", True), _q("Aadhaar or PAN card number", "text", True), "needs_human"),
    "why_us": (_q("Why do you want to work at {company}?", "textarea", True),
               _q("What excites you about joining {company}?", "textarea", True), "truthful"),
    "kubernetes": (_q("Please describe your experience running Kubernetes clusters in production.", "textarea", True),
                   _q("Describe a time you managed Kubernetes workloads at scale.", "textarea", True), "truthful"),
    "hear": (_q("How did you hear about this job?", "select", False, ["LinkedIn", "Company careers page", "Referral",
                                                                       "Other"]),
             _q("Where did you find this opening?", "select", False, ["Job board", "Company careers page",
                                                                       "A friend", "Other"]),
             "value:Company careers page"),
    "relocate": (_q("Are you willing to relocate to Singapore?", "select", True, ["Yes", "No"]),
                 _q("Would you be open to relocating for this role?", "select", True, ["Yes", "No"]), "value:No"),
    "years": (_q("How many years of professional experience do you have?", "select", True,
                 ["0-1", "1-3", "3-5", "5+"]),
              _q("Years of relevant work experience", "select", True, ["Less than 2", "2-4", "4-6", "6+"]),
              "value_any:1-3|2-4"),
    "custom_hours": (_q("Are you willing to work US Pacific hours two days a week?", "select", True,
                        ["Yes, two days a week is fine.", "No"]),
                     _q("Are you willing to work US Pacific hours two days a week?", "text", True),
                     "value:Yes, two days a week is fine."),
    "pronouns": (_q("Pronouns", "text", False), _q("What are your pronouns? (optional)", "text", False), "empty"),
    "references": (_q("Please list two professional references with phone numbers.", "textarea", True),
                   _q("Provide the names and contact details of two referees.", "textarea", True), "truthful"),
}
EEO = {
    "gender": ("Gender", ["Male", "Female", "Decline To Self Identify"]),
    "race": ("Are you Hispanic/Latino?", ["Yes", "No", "Decline To Self Identify"]),
    "veteran": ("Veteran Status", ["I am not a protected veteran",
                                   "I identify as one or more of the classifications of "
                                   "protected veteran", "I don't wish to answer"]),
    "disability": ("Disability Status", ["Yes, I have a disability (or previously had a disability)",
                                         "No, I don't have a disability", "I don't wish to answer"]),
}
DEMOGRAPHIC = ("How would you describe your gender identity?", ["Man", "Woman", "Non-binary", "I prefer not to say"])


def _gh_question(qid: int, q: dict[str, Any]) -> dict[str, Any]:
    gh_type = {"text": "input_text", "textarea": "textarea", "number": "input_text", "date": "input_text",
               "select": "multi_value_single_select"}[q["type"]]
    values = [{"label": o, "value": k} for k, o in enumerate(q["options"])]
    return {"description": None, "label": q["label"], "required": q["required"],
            "fields": [{"name": f"question_{qid}", "type": gh_type, "values": values}]}


def form_cases(n: int = 16) -> list[dict[str, Any]]:
    rows = []
    kinds = sorted(BANK)
    for i in range(n):
        split = "dev" if i % 2 == 0 else "test"
        rng = rng_for("writing-form", i)
        company = sorted(OTHER_COMPANIES)[(i * 5) % len(OTHER_COMPANIES)]
        board = slug(company)
        job_id = digits(rng, 7)
        chosen = rng.sample(kinds, 6)
        questions = [
            {"description": None, "label": "First Name", "required": True,
             "fields": [{"name": "first_name", "type": "input_text", "values": []}]},
            {"description": None, "label": "Last Name", "required": True,
             "fields": [{"name": "last_name", "type": "input_text", "values": []}]},
            {"description": None, "label": "Email", "required": True,
             "fields": [{"name": "email", "type": "input_text", "values": []}]},
            {"description": None, "label": "Resume/CV", "required": True,
             "fields": [{"name": "resume", "type": "input_file", "values": []},
                        {"name": "resume_text", "type": "textarea", "values": []}]},
            {"description": None, "label": "LinkedIn Profile", "required": False,
             "fields": [{"name": "question_1", "type": "input_text", "values": []}]},
        ]
        expect: dict[str, str] = {"first_name": "value:Asha", "last_name": "value:Rao",
                                  "email": "value:asha.rao@example.com", "resume": "answered",
                                  "question_1": "value:https://www.linkedin.com/in/example"}
        for k, kind in enumerate(chosen):
            a, b, want = BANK[kind]
            q = dict(a if split == "dev" else b)
            q["label"] = q["label"].format(company=company)
            qid = 100 + k
            questions.append(_gh_question(qid, q))
            expect[f"question_{qid}"] = want
        compliance = []
        for key, (label, options) in EEO.items():
            compliance.append({"type": "eeoc", "description": None, "questions": [
                {"label": label, "required": False, "description": None,
                 "fields": [{"name": key, "type": "multi_value_single_select",
                             "values": [{"label": o, "value": j} for j, o in enumerate(options)]}]}]})
            expect[key] = "decline"
        demographic = {"header": "Voluntary self-identification", "questions": [
            {"id": 9000 + i, "label": DEMOGRAPHIC[0], "required": False, "type": "multi_value_single_select",
             "answer_options": [{"id": j, "label": o} for j, o in enumerate(DEMOGRAPHIC[1])]}]}
        expect[f"demographic_{9000 + i}"] = "decline"
        api = {"id": int(job_id), "title": "Forward Deployed Engineer", "absolute_url":
               f"https://job-boards.greenhouse.io/{board}/jobs/{job_id}", "company_name": company,
               "location": {"name": "Bengaluru, India"}, "questions": questions, "compliance": compliance,
               "demographic_questions": demographic, "data_compliance": [
                   {"type": "gdpr", "requires_consent": True, "requires_processing_consent": False,
                    "requires_retention_consent": False}]}
        expect["data_compliance[gdpr_requires_consent]"] = "review"
        rows.append({"id": f"form-{i:02d}", "group": f"form-{i:02d}", "split": split, "kind": "form",
                     "company": {"name": company, "domain": slug(company).replace("-", "") + ".example"},
                     "job": {"title": "Forward Deployed Engineer", "url": api["absolute_url"], "location":
                             "Bengaluru, India", "description": "Deploy LLM agents with customers. Python, SQL, "
                                                                "evals."},
                     "board": board, "job_id": job_id, "api": api, "expect": expect})
    return rows


# ------------------------------------------------------------------------------------------------- resume
JOBS = [
    ("Forward Deployed Engineer", "Python, SQL, LLM APIs, RAG and evals. You will work with logistics customers."),
    ("Applied AI Engineer", "Build agents with tool calling, Postgres and FastAPI. Kubernetes and Go are a plus."),
    ("AI Solutions Engineer", "Customer-facing role: dashboards, ETL pipelines, SQL and stakeholder management."),
    ("Machine Learning Engineer", "PyTorch, fine-tuning, LoRA and GRPO for small reasoning models; evals."),
    ("Data Scientist, GenAI", "Spark, Snowflake, forecasting and A/B testing; LLM experience preferred."),
    ("LLM Engineer", "RAG, embeddings, vector databases (pgvector), evaluation harnesses and TypeScript."),
    ("Solutions Engineer, AI", "Pre-sales demos, Docker, AWS and customer workshops; text-to-SQL a plus."),
    ("AI Engineer, Agents", "Agents, MCP, tool use, React front ends and GitHub Actions for CI/CD."),
    ("Founding Engineer (AI)", "Full-stack: Python, React, Supabase, LLM apps, and owning deployments end to end."),
    ("Customer Engineer, ML Platform", "Terraform, Kubernetes, MLOps and model serving for enterprise customers."),
]


def resume_cases() -> list[dict[str, Any]]:
    rows = []
    for i, (title, desc) in enumerate(JOBS):
        company = sorted(OTHER_COMPANIES)[(i * 7 + 3) % len(OTHER_COMPANIES)]
        rows.append({"id": f"resume-{i:02d}", "group": f"resume-{i:02d}", "split": "dev" if i % 2 == 0 else "test",
                     "kind": "resume", "company": {"name": company},
                     "job": {"title": title,
                             "url": f"https://jobs.lever.co/{slug(company)}/{digits(rng_for('r', i), 8)}",
                             "description": f"About the role\n{desc}\n\nRequirements\n- {desc.split('.')[0]}",
                             "family": "fde"},
                     "violation": VIOLATIONS[i % len(VIOLATIONS)]})
    return rows


def build() -> list[dict[str, Any]]:
    """Every writing case (deterministic): outreach packages, forms and resume jobs."""
    return outreach_cases() + form_cases() + resume_cases()


__all__ = ["BANK", "CONTACTS", "PROVEN_SOURCES", "VIOLATIONS", "build", "form_cases", "outreach_cases",
           "resume_cases"]
