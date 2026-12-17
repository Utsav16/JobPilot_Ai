"""Synthetic world for the demo: fictional companies, their boards and feeds, company web pages, the people on them,
and what the internet's infrastructure (RDAP, DNS, search) says about each company.

Everything is invented: company domains use the reserved `.example` TLD and no person exists. The payloads have the
real API shapes, so the demo runs the real collector, screener and agent offline (`demo.net` serves them through an
in-process transport). Board jobs are posted on the companies' own ATS boards (listed in the demo's sources.yaml);
feed jobs come from the HN "Who is hiring?" thread, RemoteOK and Remotive. Jobs vary on purpose: India / APAC /
worldwide / US / EU / elsewhere / unclear, every family, YOE above the limit, a few non-AI titles the family filter
must drop, plus three postings that exercise the job check: an obvious scam (fees, Telegram only, pay far above the
market), a ghost job (open for months on a young domain nobody writes about) and two gray-zone roles (real
companies, weaker match) that the agent asks the owner about.
All dates are relative to `World.start`, so the world looks the same whenever the demo runs.
"""
from __future__ import annotations

import hashlib
import html
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import parse_qs

from ..collect.normalize import iso


@dataclass(frozen=True)
class Person:
    """Someone named on a company's team page. `email` is the local part when the page publishes the address."""
    name: str
    title: str
    email: str | None = None
    page: str = "/team"


@dataclass(frozen=True)
class DemoCompany:
    name: str
    kind: str                  # board type (greenhouse/lever/ashby/workable/smartrecruiters) or "feed"
    token: str
    domain: str
    stage: str
    tags: tuple[str, ...]
    hq: str
    size: str
    product: str
    team: tuple[Person, ...] = ()
    registered_days: int = 1400      # RDAP: days between registration and World.start
    in_search: bool = True           # independent mentions in (fake) web search results
    listed: bool = True              # in the companies table from the start (feed-only companies appear via collect)


_TIDE, _LEDG, _KIRA, _NORTH, _QUILL = "Tidewater Freight AI", "Ledgerloop", "Kiranaverse", "Northwind Robotics", "Quillstack"
_FERRO, _SAHA, _ORBIT = "Ferrovia Systems", "Sahayak Health AI", "Orbitline Mobility"
_BRIGHT, _MONSOON = "Brightpath Payments", "Monsoon Ops"
_LUMEN, _HELIXA, _KESTREL, _SALT = "Lumenbridge Talent", "Helixa Labs", "Kestrel Ledger", "Saltmarsh Logistics"

COMPANIES = [
    DemoCompany(_TIDE, "greenhouse", "tidewater-freight", "tidewater-freight.example", "series_a",
                ("logistics", "supply chain", "ai"), "Bengaluru, India", "45 people",
                "AI agents that plan truckloads and answer shipper questions for mid-size freight brokers",
                team=(Person("Karan Mehta", "Co-founder & CEO"), Person("Nisha Rao", "Head of Engineering", "nisha"),
                      Person("Ravi Menon", "Engineering Manager"))),
    DemoCompany(_LEDG, "lever", "ledgerloop", "ledgerloop.example", "seed", ("fintech", "payments", "ai"),
                "Singapore", "18 people", "LLM-assisted bank reconciliation for finance teams in Asia",
                team=(Person("Wei Tan", "Co-founder & CTO", "wei", "/about"),
                      Person("Mei Lin", "Co-founder & CEO", None, "/about"))),
    DemoCompany(_KIRA, "ashby", "kiranaverse", "kiranaverse.example", "series_b",
                ("e-commerce", "retail", "marketplace"), "Hyderabad, India", "220 people",
                "a marketplace and AI catalog tools for neighbourhood stores",
                team=(Person("Farah Ali", "Engineering Manager", "farah"), Person("Vikram Desai", "Founder & CEO"))),
    DemoCompany(_NORTH, "workable", "northwind-robotics", "northwind-robotics.example", "growth",
                ("robotics", "manufacturing"), "Austin, Texas", "600 people", "warehouse picking robots",
                team=(Person("Dana Ortiz", "VP Engineering", "dana"),)),
    DemoCompany(_QUILL, "ashby", "quillstack", "quillstack.example", "series_a", ("devtools", "ai"),
                "Remote", "30 people", "an open-source SDK and hosted runtime for tool-using AI agents",
                team=(Person("Sofia Reyes", "Co-founder & CEO", "sofia"),
                      Person("Arjun Kapoor", "Founding Engineer"))),
    DemoCompany(_FERRO, "greenhouse", "ferrovia", "ferrovia.example", "series_c",
                ("operations", "logistics", "rail"), "Berlin, Germany", "350 people",
                "an operations copilot for rail freight dispatchers",
                team=(Person("Jonas Weber", "Head of Engineering"), Person("Lena Vogel", "Head of Product", "lena"))),
    DemoCompany(_SAHA, "lever", "sahayak-health", "sahayak-health.example", "seed",
                ("healthcare", "ai"), "Bengaluru, India", "25 people", "AI scribes and claim agents for hospitals",
                team=(Person("Kavya Shetty", "Co-founder & CTO", "kavya"),)),
    DemoCompany(_ORBIT, "smartrecruiters", "OrbitlineMobility", "orbitline.example", "pre_seed",
                ("ride-hailing", "mobility"), "Pune, India", "9 people", "dispatch agents for electric fleets",
                team=(Person("Rohan Joshi", "Founder & CEO"),), registered_days=420),
    DemoCompany(_BRIGHT, "feed", "", "brightpath-pay.example", "series_b", ("fintech", "payments"),
                "Remote", "120 people", "cross-border payouts API for marketplaces",
                team=(Person("Maya Chen", "Head of Solutions", "maya"),)),
    DemoCompany(_MONSOON, "feed", "", "monsoon-ops.example", "unknown", ("operations", "ai"),
                "Mumbai, India", "15 people", "AI agents that run back-office operations for logistics firms",
                team=(Person("Imran Shaikh", "Founder & CEO", "imran", "/about"),)),
    # Feed-only companies: they enter the database when the collector reads the feeds.
    DemoCompany(_LUMEN, "feed", "", "lumenbridge-talent.example", "unknown", (), "Not stated", "unknown",
                "a staffing agency", registered_days=12, in_search=False, listed=False),
    DemoCompany(_HELIXA, "feed", "", "helixa-labs.example", "unknown", ("ai",), "Not stated", "unknown",
                "an AI platform", registered_days=45, in_search=False, listed=False),
    DemoCompany(_KESTREL, "feed", "", "kestrel-ledger.example", "series_a", ("fintech", "payments"),
                "Bengaluru, India", "60 people", "reconciliation software for payment processors",
                team=(Person("Tara Nambiar", "Co-founder & CEO", "tara", "/about"),), listed=False),
    DemoCompany(_SALT, "feed", "", "saltmarsh-logistics.example", "seed", ("logistics", "supply chain"),
                "Chennai, India", "35 people", "yard and dock scheduling software for warehouses",
                team=(Person("Dev Iyer", "Founder & CEO", "dev", "/about"),), listed=False),
]
BY_NAME = {c.name: c for c in COMPANIES}
BY_DOMAIN = {c.domain: c for c in COMPANIES}


@dataclass(frozen=True)
class DemoJob:
    company: str
    title: str
    location: str
    workplace: str = ""          # Remote / Hybrid / On-site / "" (board-specific spelling applied later)
    yoe: str = "2+ years of experience building software"
    skills: str = "Python, SQL and LLM APIs"
    focus: str = "ship AI features with customers"
    extra: str = ""
    days_ago: int = 3
    country: str = ""
    comp: tuple[str, int, int] | None = None
    secondary: tuple[str, ...] = ()
    remote_countries: tuple[str, ...] = ()


BOARD_JOBS: list[DemoJob] = [
    DemoJob(_TIDE, "Forward Deployed Engineer", "Bengaluru, Karnataka, India", "Hybrid",
            yoe="2+ years of experience shipping production software",
            skills="Python, SQL, LLM APIs, RAG and evals", focus="deploy our load-planning agents with freight brokers",
            extra="Our public API and Python SDK are documented at docs.tidewater-freight.example.", days_ago=2,
            comp=("INR", 2800000, 4200000)),
    DemoJob(_TIDE, "Applied AI Engineer, Routing Agents", "Remote - India", "Remote", yoe="3+ years of experience",
            skills="Python, AI agents, tool calling, Postgres and evals", focus="build routing agents for logistics",
            days_ago=5),
    DemoJob(_TIDE, "AI Solutions Architect", "Remote - India", "Remote", yoe="2-4 years of experience",
            skills="SQL, data pipelines, LLMs and RAG", focus="design supply chain integrations for shippers",
            days_ago=9),
    DemoJob(_TIDE, "Solutions Engineer, AI Platform", "San Francisco, CA", "On-site", yoe="4+ years of experience",
            skills="Python, Kubernetes and LLMs", days_ago=4),
    DemoJob(_TIDE, "Senior ML Engineer, Demand Forecasting", "Bengaluru, India", "On-site",
            yoe="7+ years of experience in machine learning", skills="PyTorch, Spark and forecasting", days_ago=6),
    DemoJob(_TIDE, "Account Executive, Enterprise", "Bengaluru, India", "On-site", yoe="5+ years in SaaS sales",
            skills="enterprise sales"),
    DemoJob(_LEDG, "AI Engineer - LLM Reconciliation", "Remote - APAC", "remote", yoe="2-4 years of experience",
            skills="Python, SQL, LLMs and evals", focus="match bank ledgers with invoices using LLMs",
            extra="We publish an open-source reconciliation benchmark on GitHub.", days_ago=1, country="SG"),
    DemoJob(_LEDG, "Forward Deployed Engineer (Fintech)", "Singapore", "onsite", yoe="3+ years of experience",
            skills="Python, payments APIs and LLMs", days_ago=12, country="SG"),
    DemoJob(_LEDG, "Solutions Architect, Generative AI", "London, United Kingdom", "hybrid",
            yoe="5+ years of experience", skills="AWS, RAG and LLMs", days_ago=20, country="GB"),
    DemoJob(_LEDG, "Machine Learning Engineer, Risk", "Remote (US only)", "remote", yoe="3+ years of experience",
            skills="Python, ML and fraud models", days_ago=8, country="US"),
    DemoJob(_LEDG, "Recruiter", "Singapore", "onsite", yoe="2+ years of recruiting experience", skills="sourcing"),
    DemoJob(_KIRA, "Founding AI Engineer", "Hyderabad", "OnSite", yoe="1+ years of experience",
            skills="Python, TypeScript, RAG and embeddings", focus="build AI catalog tools for e-commerce sellers",
            days_ago=3, country="India", comp=("INR", 3000000, 4500000)),
    DemoJob(_KIRA, "Forward Deployed Engineer, Seller Tools", "Hyderabad, India", "Hybrid",
            yoe="2+ years of experience", skills="Python, SQL, React and LLM APIs",
            focus="roll out our marketplace copilots with large retail sellers", days_ago=10, country="India"),
    DemoJob(_KIRA, "Machine Learning Engineer, Search", "Bengaluru", "Hybrid", yoe="3+ years of experience",
            skills="Python, embeddings, vector search and ranking", days_ago=15, country="India",
            secondary=("Hyderabad",)),
    DemoJob(_KIRA, "Deployment Strategist", "Remote", "Remote", yoe="2+ years in a customer-facing technical role",
            skills="SQL, analytics and LLM tools", extra="We hire from anywhere in the world.", days_ago=7),
    DemoJob(_KIRA, "AI Solutions Engineer", "Remote", "Remote", yoe="3+ years of experience",
            skills="Python, RAG and LLMs", extra="Candidates must be based in the US or Canada.", days_ago=4),
    DemoJob(_NORTH, "Forward Deployed Engineer", "Austin, Texas, United States", "", yoe="3+ years of experience",
            skills="Python, ROS and LLM APIs", days_ago=5),
    DemoJob(_NORTH, "Applied AI Engineer", "United States", "Remote", yoe="2+ years of experience",
            skills="Python, computer vision and LLMs", days_ago=11),
    DemoJob(_NORTH, "Machine Learning Engineer", "Pune, Maharashtra, India", "", yoe="3-5 years of experience",
            skills="PyTorch, Python and MLOps", days_ago=18),
    DemoJob(_NORTH, "AI Deployment Engineer", "Remote - Americas", "Remote", yoe="2+ years of experience",
            skills="Python, Docker and LLM APIs", days_ago=3),
    DemoJob(_NORTH, "Office Manager", "Austin, Texas, United States", "", yoe="3+ years", skills="facilities"),
    DemoJob(_QUILL, "AI Engineer, Agents", "Remote (Worldwide)", "Remote", yoe="2+ years of experience",
            skills="Python, TypeScript, AI agents, MCP and tool calling",
            focus="build the open-source agent SDK and its hosted runtime",
            extra="Everything we build is open source on GitHub; our SDK and public API docs are at docs.quillstack.example.",
            days_ago=1),
    DemoJob(_QUILL, "Solutions Engineer", "Remote", "Remote", yoe="2+ years of experience",
            skills="Python, LLMs, RAG and AI agents",
            focus="help teams ship generative AI agents with our agentic runtime and LLM tooling", days_ago=6),
    DemoJob(_QUILL, "Applied AI Engineer, Evals", "Remote - APAC", "Remote", yoe="1+ years of experience",
            skills="Python, evals, LLMs and SQL", focus="own our agent evaluation harness", days_ago=2),
    DemoJob(_QUILL, "Forward Deployed Engineer", "Remote", "Remote", yoe="3+ years of experience",
            skills="TypeScript, Python and LLM APIs", extra="Must be able to work within UTC-8 to UTC-5.",
            days_ago=9),
    DemoJob(_QUILL, "Developer Advocate, AI", "Remote (Worldwide)", "Remote", skills="writing and talks"),
    DemoJob(_FERRO, "Forward Deployed AI Engineer", "Berlin, Germany", "Hybrid", yoe="3+ years of experience",
            skills="Python, SQL and LLMs", focus="deploy our operations copilot with rail dispatch teams",
            days_ago=4),
    DemoJob(_FERRO, "AI Solutions Engineer", "Bengaluru, India | Berlin, Germany", "Hybrid",
            yoe="3+ years of experience", skills="Python, SQL, data pipelines and LLM APIs",
            focus="integrate the copilot with logistics operations systems", days_ago=8),
    DemoJob(_FERRO, "LLM Engineer, Operations Copilot", "Remote", "Remote", yoe="2+ years of experience",
            skills="Python, RAG, evals and FastAPI", focus="improve answer quality for operations teams",
            days_ago=13, remote_countries=("India",)),
    DemoJob(_FERRO, "Deployment Engineer, AI", "Remote (Worldwide, excluding India)", "Remote",
            yoe="2+ years of experience", skills="Python and LLMs", days_ago=5),
    DemoJob(_FERRO, "AI Research Scientist", "Berlin, Germany", "On-site", skills="PhD in ML"),
    DemoJob(_SAHA, "Applied AI Engineer", "Bengaluru, India", "remote", yoe="2+ years of experience",
            skills="Python, LLMs, RAG, evals and FastAPI", focus="ship clinical note agents with hospitals",
            days_ago=2, country="IN"),
    DemoJob(_SAHA, "Forward Deployed Engineer, Hospitals", "Chennai, India", "onsite", yoe="3+ years of experience",
            skills="Python, SQL and integrations", days_ago=16, country="IN"),
    DemoJob(_SAHA, "ML Engineer, Clinical NLP", "Boston, MA", "onsite", yoe="4+ years of experience",
            skills="NLP, PyTorch and Python", days_ago=21, country="US"),
    DemoJob(_SAHA, "AI Engineer, Voice Agents", "Remote", "remote", yoe="2+ years of experience",
            skills="Python, AI agents and speech APIs", extra="This role is based in our Bengaluru office.",
            days_ago=7),
    DemoJob(_SAHA, "Engineering Intern, AI", "Bengaluru, India", "onsite", skills="Python"),
    DemoJob(_ORBIT, "Forward Deployed Engineer", "Pune, Maharashtra, India", "", yoe="2+ years of experience",
            skills="Python, SQL, LLM APIs and dispatch systems", focus="deploy dispatch agents with fleet operators",
            extra="Our public API is used by fleet partners.", days_ago=3, country="in"),
    DemoJob(_ORBIT, "AI Engineer, Dispatch Agents", "Remote, India", "Remote", yoe="1+ years of experience",
            skills="Python, AI agents and tool calling", focus="build ride-hailing dispatch agents", days_ago=6,
            country="in"),
    DemoJob(_ORBIT, "Solutions Engineer, AI", "Dubai, United Arab Emirates", "", yoe="3+ years of experience",
            skills="Python and LLMs", days_ago=10, country="ae"),
    DemoJob(_ORBIT, "Applied AI Engineer", "Remote", "Remote", yoe="2+ years of experience",
            skills="Python and LLMs", days_ago=12),
]

# (company, header after the company part, body, days ago). The URL in the header names the company's own site.
HN_COMMENTS = [
    (_BRIGHT, "Founding Forward Deployed Engineer & Applied AI Engineer | REMOTE (Worldwide) | Full-time",
     "We run a payouts API for marketplaces. You'll ship LLM agents that resolve payment exceptions with our largest "
     "customers, using Python, SQL and our public API. 2+ years of experience building production software. "
     "Apply: careers@brightpath-pay.example", 4),
    (_BRIGHT, "Senior Backend Engineer (Go) | New York, NY | ONSITE",
     "Go, Kafka and Postgres for our payouts ledger. 6+ years of experience.", 4),
    (_MONSOON, "AI Solutions Engineer | Mumbai, India or REMOTE (IST ±3h) | Full-time",
     "Monsoon Ops builds AI agents that run back-office operations for logistics firms. You'll design RAG and "
     "agent workflows with customers. 2+ years of experience with Python and SQL.", 9),
    # the scam: pay far above the market, a training fee, contact on Telegram only
    (_LUMEN, "Remote AI Engineer (start today, $9,000/week) | REMOTE (Worldwide) | Full-time",
     "Earn $9,000 per week from home building AI agents with Python, LLM APIs and RAG. No experience needed and we "
     "train you. A one-time training fee of $300 is required to secure your place. Contact our HR manager on "
     "Telegram only: @lumenbridge_hr.", 2),
    # gray zone: a real company, but more pre-sales than building (a weaker match)
    (_KESTREL, "AI Solutions Engineer, Payments | Bengaluru, India or REMOTE (India) | Full-time",
     "Kestrel Ledger sells reconciliation software to payment processors. You will run product demos of our AI "
     "matching assistant, answer security questionnaires and support pre-sales calls, with some scripting. 2+ "
     "years in a customer-facing technical role.", 3),
    (_SALT, "Solutions Engineer (AI) | Chennai, India or REMOTE (India) | Full-time",
     "Saltmarsh Logistics schedules yards and docks for warehouses. You will run pilots with warehouse managers, "
     "configure our product and its new AI scheduling assistant, and write reports. 2+ years in a customer-facing "
     "role.", 5),
]
# (company, title, location, skills, days ago, apply url path)
REMOTEOK_JOBS = [
    (_MONSOON, "AI Engineer", "India", "Python, LLM APIs, RAG and operations tooling", 5, "/careers"),
    (_MONSOON, "LLM Engineer", "USA", "Python, LLM fine-tuning and evals", 3, "/careers"),
    # the ghost job: open for months, reposted, on a domain registered weeks ago that nobody writes about
    (_HELIXA, "Forward Deployed Engineer (AI Platform)", "Worldwide", "Python, LLM APIs and RAG", 76,
     "/careers/forward-deployed-engineer"),
]
REMOTIVE_JOBS = [
    (_MONSOON, "Applied AI Engineer", "Worldwide", "Python, AI agents, evals and SQL", 2),
    (_MONSOON, "Forward Deployed Engineer", "Europe", "Python, LLM APIs and integrations", 6),
    (_MONSOON, "Senior Data Engineer", "Worldwide", "Spark, Airflow and dbt", 6),
    (_HELIXA, "Forward Deployed Engineer (AI Platform)", "Worldwide", "Python, LLM APIs and RAG", 31),
]

CONNECTIONS_CSV = '''Notes:
"When exporting your connection data, you may notice that some of the email addresses are missing. You will only see email addresses for connections who have allowed their connections to see or download their email address."

First Name,Last Name,URL,Email Address,Company,Position,Connected On
Ravi,Menon,https://www.linkedin.com/in/demo-ravi-menon,,Tidewater Freight AI,Engineering Manager,03 Feb 2025
Meera,Iyer,https://www.linkedin.com/in/demo-meera-iyer,,Kiranaverse,Staff Engineer,19 Jun 2024
Arjun,Kapoor,https://www.linkedin.com/in/demo-arjun-kapoor,,Quillstack,Founding Engineer,11 Nov 2025
Lena,Vogel,https://www.linkedin.com/in/demo-lena-vogel,,Ferrovia Systems,Head of Product,02 Mar 2023
Sam,Okafor,https://www.linkedin.com/in/demo-sam-okafor,,Some Other Company,Analyst,28 Aug 2022
'''

# Who an email finder (the fake Hunter) knows: (first, last, domain) -> address and verifier result.
FINDER = {
    ("karan", "mehta", "tidewater-freight.example"): ("karan@tidewater-freight.example", "valid", 92),
    ("rohan", "joshi", "orbitline.example"): ("rohan@orbitline.example", "valid", 88),
    ("vikram", "desai", "kiranaverse.example"): ("vikram.desai@kiranaverse.example", "invalid", 8),
    ("jonas", "weber", "ferrovia.example"): ("jonas.weber@ferrovia.example", "accept_all", 70),
}

# People a web search finds with a LinkedIn profile (link + snippet only; LinkedIn is never opened).
LINKEDIN_PROFILES = {
    _LEDG: ("Mei Lin", "Co-founder & CEO"), _KIRA: ("Vikram Desai", "Founder & CEO"),
    _FERRO: ("Jonas Weber", "Head of Engineering"), _TIDE: ("Karan Mehta", "Co-founder & CEO"),
}


# --------------------------------------------------------------------------------------------- descriptions
def describe(job: DemoJob) -> str:
    """A short, realistic job description in HTML."""
    co = BY_NAME[job.company]
    extra = f"<p>{html.escape(job.extra)}</p>" if job.extra else ""
    return (f"<p><strong>About {html.escape(co.name)}</strong></p><p>{html.escape(co.name)} builds "
            f"{html.escape(co.product)}.</p><h3>What you'll do</h3><ul><li>{html.escape(job.focus.capitalize())}."
            f"</li><li>Work directly with customers to turn messy workflows into working software.</li>"
            f"<li>Prototype quickly, measure results and harden what works.</li></ul>"
            f"<h3>What we're looking for</h3><ul><li>{html.escape(job.yoe)}.</li>"
            f"<li>Hands-on with {html.escape(job.skills)}.</li><li>Clear written communication.</li></ul>{extra}"
            f"<p>We are an equal opportunity employer.</p>")


def _uuid(*parts: object) -> str:
    """A stable UUID-shaped id (the ATS boards use UUIDs for postings)."""
    h = hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()
    return f"{h[:8]}-{h[8:12]}-4{h[13:16]}-8{h[17:20]}-{h[20:32]}"


@dataclass
class World:
    """All payloads, built relative to `start` so freshness looks the same whenever the demo runs."""
    start: datetime
    boards: dict[tuple[str, str], Any] = field(default_factory=dict)
    sr_details: dict[str, dict[str, Any]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for co in COMPANIES:
            if co.kind != "feed":
                jobs = [(n, j) for n, j in enumerate(BOARD_JOBS, start=1) if j.company == co.name]
                self.boards[(co.kind, co.token)] = getattr(self, f"_{co.kind}")(co, jobs)

    def when(self, days: float, hours: float = 3) -> str:
        return iso(self.start - timedelta(days=days, hours=hours))

    # -- ATS payloads
    def _greenhouse(self, co: DemoCompany, jobs: list[tuple[int, DemoJob]]) -> dict[str, Any]:
        out = []
        for n, j in jobs:
            meta = [{"id": 1, "name": "Location Type", "value": j.workplace or None, "value_type": "single_select"}]
            if j.remote_countries:
                meta.append({"id": 2, "name": "Target Remote Countries", "value": list(j.remote_countries),
                             "value_type": "multi_select"})
            out.append({"id": 7_000_000 + n, "internal_job_id": 6_000_000 + n, "title": j.title,
                        "location": {"name": j.location}, "metadata": meta, "company_name": co.name,
                        "absolute_url": f"https://job-boards.greenhouse.io/{co.token}/jobs/{7_000_000 + n}",
                        "updated_at": self.when(j.days_ago), "first_published": self.when(j.days_ago),
                        "content": html.escape(describe(j)), "departments": [{"id": 1, "name": "Engineering"}],
                        "offices": [], "requisition_id": f"R-{n}"})
        return {"jobs": out, "meta": {"total": len(out)}}

    def _lever(self, co: DemoCompany, jobs: list[tuple[int, DemoJob]]) -> list[dict[str, Any]]:
        out = []
        for n, j in jobs:
            jid = _uuid("lever", co.token, n)
            comp = {"salaryRange": {"currency": j.comp[0], "interval": "per-year-salary", "min": j.comp[1],
                                    "max": j.comp[2]}} if j.comp else {}
            out.append({"id": jid, "text": j.title, "country": j.country or None,
                        "workplaceType": j.workplace.lower() or "unspecified",
                        "categories": {"location": j.location, "allLocations": [j.location], "team": "Engineering",
                                       "commitment": "Full-time"},
                        "createdAt": int((self.start - timedelta(days=j.days_ago)).timestamp() * 1000),
                        "description": describe(j), "descriptionPlain": "", "lists": [], "additional": "",
                        "hostedUrl": f"https://jobs.lever.co/{co.token}/{jid}",
                        "applyUrl": f"https://jobs.lever.co/{co.token}/{jid}/apply", **comp})
        return out

    def _ashby(self, co: DemoCompany, jobs: list[tuple[int, DemoJob]]) -> dict[str, Any]:
        out = []
        for n, j in jobs:
            jid = _uuid("ashby", co.token, n)
            comp = None
            if j.comp:
                comp = {"compensationTierSummary": f"{j.comp[0]} {j.comp[1]:,} - {j.comp[2]:,}",
                        "summaryComponents": [{"compensationType": "Salary", "interval": "1 YEAR",
                                               "currencyCode": j.comp[0], "minValue": j.comp[1],
                                               "maxValue": j.comp[2]}]}
            out.append({"id": jid, "title": j.title, "department": "Engineering", "team": "Applied AI",
                        "employmentType": "FullTime", "location": j.location,
                        "secondaryLocations": [{"location": s, "address": {"postalAddress": {
                            "addressCountry": j.country or None}}} for s in j.secondary],
                        "publishedAt": self.when(j.days_ago), "isListed": True,
                        "isRemote": j.workplace == "Remote", "workplaceType": j.workplace or None,
                        "address": {"postalAddress": {"addressCountry": j.country or None}},
                        "jobUrl": f"https://jobs.ashbyhq.com/{co.token}/{jid}",
                        "applyUrl": f"https://jobs.ashbyhq.com/{co.token}/{jid}/application",
                        "descriptionHtml": describe(j), "descriptionPlain": "", "compensation": comp})
        return {"apiVersion": "1", "jobs": out}

    def _workable(self, co: DemoCompany, jobs: list[tuple[int, DemoJob]]) -> dict[str, Any]:
        out = []
        for n, j in jobs:
            parts = [p.strip() for p in j.location.split(",")]
            city, country = (parts[0], parts[-1]) if len(parts) > 1 else ("", parts[0])
            code = f"D{n:04d}EMO"
            posted = (self.start - timedelta(days=j.days_ago)).date().isoformat()
            out.append({"title": j.title, "shortcode": code, "code": "", "employment_type": "Full-time",
                        "telecommuting": j.workplace == "Remote", "department": "Engineering",
                        "url": f"https://apply.workable.com/{co.token}/j/{code}",
                        "shortlink": f"https://apply.workable.com/{co.token}/j/{code}",
                        "application_url": f"https://apply.workable.com/{co.token}/j/{code}/apply",
                        "published_on": posted, "created_at": posted,
                        "country": country, "city": city, "state": "",
                        "locations": [{"country": country, "countryCode": "", "city": city,
                                       "region": parts[1] if len(parts) > 2 else None, "hidden": False}],
                        "description": describe(j)})
        return {"name": co.name, "description": f"<p>{co.product}</p>", "jobs": out}

    def _smartrecruiters(self, co: DemoCompany, jobs: list[tuple[int, DemoJob]]) -> dict[str, Any]:
        content = []
        for n, j in jobs:
            pid = f"74400{n:07d}"
            loc = {"city": j.location.split(",")[0], "country": j.country or "", "remote": j.workplace == "Remote",
                   "hybrid": j.workplace == "Hybrid", "fullLocation": j.location}
            content.append({"id": pid, "name": j.title, "location": loc, "releasedDate": self.when(j.days_ago),
                            "company": {"identifier": co.token, "name": co.name}})
            self.sr_details[pid] = {
                "id": pid, "name": j.title, "location": loc, "releasedDate": self.when(j.days_ago),
                "company": {"identifier": co.token, "name": co.name},
                "postingUrl": f"https://jobs.smartrecruiters.com/{co.token}/{pid}",
                "applyUrl": f"https://jobs.smartrecruiters.com/{co.token}/{pid}?oga=true",
                "jobAd": {"sections": {"jobDescription": {"title": "Job Description", "text": describe(j)}}}}
        return {"offset": 0, "limit": 100, "totalFound": len(content), "content": content}

    # -- feeds
    def hn_search(self) -> dict[str, Any]:
        month = self.start.strftime("%B %Y")
        return {"hits": [
            {"objectID": "9100001", "title": f"Ask HN: Who wants to be hired? ({month})", "author": "whoishiring",
             "created_at": self.when(10)},
            {"objectID": "9100000", "title": f"Ask HN: Who is hiring? ({month})", "author": "whoishiring",
             "created_at": self.when(10)}]}

    def hn_item(self) -> dict[str, Any]:
        children = []
        for n, (company, header, body, days) in enumerate(HN_COMMENTS, start=1):
            co = BY_NAME[company]
            text = html.escape(f"{company} (https://{co.domain}) | {header}") + "<p>" + html.escape(body)
            children.append({"id": 9100100 + n, "type": "comment", "author": f"demo_poster_{n}",
                             "created_at": self.when(days), "parent_id": 9100000, "text": text,
                             "children": [{"id": 9100200 + n, "type": "comment", "text": "Is this still open?",
                                           "children": []}]})
        children.append({"id": 9100199, "type": "comment", "text": None, "children": []})   # deleted comment
        return {"id": 9100000, "type": "story", "title": "Ask HN: Who is hiring?", "children": children}

    def remoteok(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = [{"last_updated": int(self.start.timestamp()),
                                      "legal": "API Terms of Service: link back to Remote OK (demo copy)."}]
        for n, (company, title, loc, skills, days, path) in enumerate(REMOTEOK_JOBS, start=1):
            j = DemoJob(company, title, loc, skills=skills, days_ago=days)
            out.append({"id": str(880000 + n), "slug": f"demo-{n}", "epoch": 0, "date": self.when(days),
                        "company": company, "position": title, "tags": ["ai", "python"], "location": loc,
                        "description": describe(j), "salary_min": 0, "salary_max": 0,
                        "apply_url": f"https://{BY_NAME[company].domain}{path}",
                        "url": f"https://remoteok.com/remote-jobs/{880000 + n}"})
        return out

    def remotive(self) -> dict[str, Any]:
        jobs = []
        for n, (company, title, loc, skills, days) in enumerate(REMOTIVE_JOBS, start=1):
            j = DemoJob(company, title, loc, skills=skills, days_ago=days,
                        extra="Apply through our careers page." if company == _HELIXA else "")
            jobs.append({"id": 770000 + n, "url": f"https://remotive.com/remote-jobs/software-dev/demo-{770000 + n}",
                         "title": title, "company_name": company, "category": "Software Development",
                         "job_type": "full_time", "publication_date": (self.start - timedelta(days=days))
                         .strftime("%Y-%m-%dT%H:%M:%S"), "candidate_required_location": loc, "salary": "",
                         "description": describe(j)})
        return {"0-legal-notice": "Remotive API (demo copy): link back to Remotive.", "job-count": len(jobs),
                "jobs": jobs}

    # -- company web pages (research reads them, people finding reads the team pages)
    def company_page(self, co: DemoCompany, path: str) -> str | None:
        nav = ("<p><a href='/about'>About</a> <a href='/team'>Team</a> <a href='/docs'>Docs</a> "
               "<a href='/blog'>Blog</a> <a href='/changelog'>Changelog</a> <a href='/careers'>Careers</a></p>")
        if co.name == _LUMEN:                 # a one-page site with nothing about the business
            return (f"<html><head><title>{co.name}</title></head><body><h1>{co.name}</h1><p>Remote jobs for "
                    "everyone. Start earning today.</p></body></html>") if path == "/" else None
        if co.name == _HELIXA:
            pages = {"/": f"<html><head><title>{co.name}</title></head><body><h1>{co.name}</h1><p>The AI platform "
                          "for the enterprise. Coming soon.</p><p><a href='/careers'>Careers</a></p></body></html>",
                     "/careers": "<html><body><h1>Careers</h1><p>We are always hiring.</p></body></html>"}
            return pages.get(path)
        team = [p for p in co.team if p.page == "/team"]
        about = [p for p in co.team if p.page == "/about"]
        year = (self.start - timedelta(days=co.registered_days)).year

        def people(rows: list[Person]) -> str:
            items = "".join(f"<li>{html.escape(p.name)}, {html.escape(p.title)}"
                            + (f" (<a href='mailto:{p.email}@{co.domain}'>{p.email}@{co.domain}</a>)" if p.email
                               else "") + "</li>" for p in rows)
            return f"<ul>{items}</ul>" if rows else ""

        pages = {
            "/": f"<html><head><title>{co.name}</title></head><body><h1>{co.name}</h1><p>{co.name} builds "
                 f"{co.product}. Founded in {year}, {co.size}, headquartered in {co.hq}.</p>{nav}</body></html>",
            "/about": f"<html><head><title>About {co.name}</title></head><body><h1>About us</h1><p>{co.name} was "
                      f"founded in {year} to build {co.product}. We work with {', '.join(co.tags) or 'many'} "
                      f"teams.</p>{people(about)}{nav}</body></html>",
            "/team": (f"<html><head><title>Team - {co.name}</title></head><body><h1>Our team</h1>{people(team)}"
                      f"{nav}</body></html>") if team else None,
            "/docs": f"<html><body><h1>{co.name} docs</h1><p>REST API with Python and TypeScript SDKs. "
                     f"Quickstart: create a key, then call /v1/tasks.</p></body></html>",
            "/blog": f"<html><body><h1>{co.name} blog</h1><p><a href='/blog/launch'>We just launched</a></p>"
                     f"</body></html>",
            "/blog/launch": f"<html><body><h1>We just launched</h1><p>{co.name} is now generally available for "
                            f"{', '.join(co.tags) or 'operations'} teams.</p></body></html>",
            "/changelog": f"<html><body><h1>Changelog</h1><ul><li>New audit log export.</li><li>Faster sync for "
                          f"large accounts.</li></ul></body></html>",
            "/careers": f"<html><body><h1>Careers at {co.name}</h1><p>We hire builders who like customers."
                        f"</p></body></html>",
        }
        return pages.get(path)

    # -- the internet's view of the companies
    def rdap(self, domain: str) -> dict[str, Any] | None:
        """RDAP record for a world domain (registration date from `registered_days`), None for other domains."""
        co = BY_DOMAIN.get(domain.lower())
        if co is None:
            return None
        reg = self.start - timedelta(days=co.registered_days)
        return {"objectClassName": "domain", "ldhName": domain.upper(), "status": ["active"],
                "events": [{"eventAction": "registration", "eventDate": iso(reg)},
                           {"eventAction": "expiration", "eventDate": iso(reg + timedelta(days=3 * 365))}]}

    def search(self, query: str, kind: str) -> list[dict[str, Any]] | None:
        """Search results about a world company, [] for one nobody writes about, None when the query is not about
        a world company (the caller then uses the generic synthetic results)."""
        co = next((c for c in COMPANIES if f'"{c.name}"' in query), None)
        if co is None:
            return None
        if not co.in_search:
            return []
        slug = co.domain.split(".")[0]
        low = query.lower()
        if "site:github.com" in low:
            return [{"title": f"{slug} · GitHub", "url": f"https://github.com/{slug}",
                     "snippet": f"{co.name} has 3 public repositories.", "published": None, "source": "github.com"}]
        funding = {"title": f"{co.name} raises {co.stage.replace('_', ' ')} round to build {co.product}",
                   "url": f"https://startupdaily.example/news/{slug}-funding",
                   "snippet": f"{co.name} raised money to grow its team in {co.hq}.", "published": "2026-09-15",
                   "source": "Startup Daily"}
        if kind == "news":
            return [funding, {"title": f"{co.name} launches a new release for {', '.join(co.tags[:2]) or 'teams'}",
                              "url": f"https://industrywire.example/{slug}-launch",
                              "snippet": f"{co.name} shipped a new release.", "published": "2026-11-20",
                              "source": "Industry Wire"}]
        if any(w in low for w in ("founder", "ceo", "cto", "head of", "talk", "podcast")):
            out = []
            lead = next((p for p in co.team if "founder" in p.title.lower() or "ceo" in p.title.lower()), None)
            if lead is not None:
                out.append({"title": f"{lead.name}, {lead.title.lower()} of {co.name}, on building {co.product}",
                            "url": f"https://opspodcast.example/episodes/{slug}",
                            "snippet": f"{lead.name}, {lead.title} of {co.name}, talks about customers and hiring.",
                            "published": "2026-10-20", "source": "Ops Podcast"})
            profile = LINKEDIN_PROFILES.get(co.name)
            if profile is not None:
                name, title = profile
                handle = name.lower().replace(" ", "-")
                out.append({"title": f"{name} - {title} - {co.name} | LinkedIn",
                            "url": f"https://www.linkedin.com/in/demo-{handle}",
                            "snippet": f"{title} at {co.name} · {co.hq}", "published": None,
                            "source": "linkedin.com"})
            return out
        return [funding, {"title": f"{co.name} – company profile", "url": f"https://companydirectory.example/{slug}",
                          "snippet": f"{co.name} builds {co.product}.", "published": None,
                          "source": "Company Directory"},
                {"title": f"{co.name} is hiring engineers in {co.hq}", "url": f"https://techjobsnews.example/{slug}",
                 "snippet": f"{co.name} is growing its engineering team.", "published": "2026-12-01",
                 "source": "Tech Jobs News"}]


def sources_yaml() -> str:
    """The demo's sources.yaml (boards of the fictional companies + all three feeds)."""
    lines = ["sources:"]
    lines += [f'  - {{company: "{c.name}", kind: {c.kind}, token: "{c.token}"}}' for c in COMPANIES if c.kind != "feed"]
    lines += ["feeds:", "  hn_whos_hiring: {enabled: true}", "  remoteok: {enabled: true}",
              "  remotive: {enabled: true}", "  email_alerts: {enabled: false}"]
    return "\n".join(lines) + "\n"


def api_payload(world: World, host: str, path: str, query: str = "") -> Any:
    """JSON payload for the boards and feeds the collector reads; None when the URL is not one of them."""
    parts = [p for p in path.split("/") if p]
    if host == "boards-api.greenhouse.io" and len(parts) == 4 and parts[3] == "jobs":
        return world.boards.get(("greenhouse", parts[2]))
    if host == "api.lever.co" and len(parts) == 3:
        return world.boards.get(("lever", parts[2]))
    if host == "api.ashbyhq.com" and len(parts) == 3:
        return world.boards.get(("ashby", parts[2]))
    if host == "apply.workable.com" and len(parts) == 5:
        return world.boards.get(("workable", parts[4]))
    if host == "api.smartrecruiters.com" and len(parts) == 4:
        return world.boards.get(("smartrecruiters", parts[2]))
    if host == "api.smartrecruiters.com" and len(parts) == 5:
        return world.sr_details.get(parts[4])
    if host == "hn.algolia.com" and parts[-1:] == ["search_by_date"]:
        return world.hn_search()
    if host == "hn.algolia.com" and len(parts) == 4 and parts[2] == "items":
        return world.hn_item() if parts[3] == "9100000" else None
    if host == "remoteok.com" and parts == ["api"]:
        return world.remoteok()
    if host == "remotive.com" and parts == ["api", "remote-jobs"]:
        return world.remotive()
    if host == "rdap.org" and len(parts) == 2 and parts[0] == "domain":
        return world.rdap(parts[1])
    return None


def dns_answer(query: str) -> dict[str, Any] | None:
    """DNS-over-HTTPS answer for a world domain (A + MX for every company); None for other names."""
    params = parse_qs(query)
    name = (params.get("name", [""])[0] or "").rstrip(".").lower()
    if name not in BY_DOMAIN:
        return None
    rtype = (params.get("type", ["A"])[0] or "A").upper()
    code = {"A": 1, "MX": 15, "AAAA": 28}.get(rtype, 1)
    data = {"A": "192.0.2.20", "MX": f"10 mx.{name}.", "AAAA": "2001:db8::20"}.get(rtype)
    return {"Status": 0, "TC": False, "RD": True, "RA": True, "AD": False, "CD": False,
            "Question": [{"name": f"{name}.", "type": code}],
            "Answer": [{"name": f"{name}.", "type": code, "TTL": 300, "data": data}] if data else []}


def page_for(world: World, host: str, path: str) -> str | None:
    co = BY_DOMAIN.get(host.removeprefix("www."))
    return world.company_page(co, path.rstrip("/") or "/") if co else None


__all__ = ["BOARD_JOBS", "BY_DOMAIN", "BY_NAME", "COMPANIES", "CONNECTIONS_CSV", "DemoCompany", "DemoJob", "FINDER",
           "HN_COMMENTS", "LINKEDIN_PROFILES", "Person", "REMOTEOK_JOBS", "REMOTIVE_JOBS", "World", "api_payload",
           "describe", "dns_answer", "page_for", "sources_yaml"]
