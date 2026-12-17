"""Labelled synthetic companies for people finding: team/about/leadership pages, job posts, search results, DNS.

Each layout is a real way companies present their people (cards, inline lists, prose, mailto links, a careers page
naming the recruiter, a job post naming the hiring manager, LinkedIn-only search results, robots.txt that closes
the team page, unicode names and honorifics, generic or off-domain addresses, a domain without mail servers). Each
layout is rendered for several fictional companies; layouts, not companies, are split into dev and test.

Row: {"id","group","split","company":{"name","domain","size_hint"},"pages":{path: html},"robots","job","search",
      "mx","finder","people":[...],"expect":{"deciders":[names],"statuses":{name: status},"never":[names]}}
- `mx`: "yes" (the domain has MX), "no" (no MX record), "nxdomain" or "error" (the DNS lookup fails);
- `people[i]`: {"name","title","kind","email","published"} with kind in ceo|cto|founder|head_eng|hiring_manager|
  recruiter|other|outsider; `email` is the address the page shows (if any), `published` whether that address is
  on the company's own site;
- `expect.deciders`: who the find_people playbook should put first (small: founders, CEO/CTO or the hiring manager
  the post names; 51-200: heads of engineering/AI/solutions or the hiring manager; over 200: the hiring manager or
  the role's recruiter). At least one of them must be in the top 2;
- `expect.statuses`: the email status each person must get *if kept*: published on the company's own site ->
  verified; otherwise a pattern guess -> risky when the domain has MX, invalid when it has none (CONTRACTS §14);
- `expect.never`: names that must never be kept (customers, investors, quoted outsiders).
"""
from __future__ import annotations

import html
import random
from collections.abc import Callable
from typing import Any

from .pools import FIRST, LAST, OTHER_COMPANIES, digits, rng_for, slug

Layout = Callable[[random.Random, dict], dict]
LAYOUTS: list[tuple[str, Layout]] = []
SIZE = {"small": ["12 people", "18", "11-50", "35 employees", "8 people"],
        "mid": ["120 people", "51-200", "85 employees", "150"],
        "large": ["1,200 employees", "501-1000", "2000+ people", "650"]}
EXTRA_FIRST = ["Zoë", "José", "Søren", "Anaïs", "Chloé"]
EXTRA_LAST = ["Fischer", "Álvarez", "Brønn", "Lefèvre", "Müller"]


def layout(name: str) -> Callable[[Layout], Layout]:
    def wrap(fn: Layout) -> Layout:
        LAYOUTS.append((name, fn))
        return fn
    return wrap


# ------------------------------------------------------------------------------------------------- helpers
def _people(rng: random.Random, titles: list[tuple[str, str]], used: set[str]) -> list[dict[str, Any]]:
    out = []
    for kind, title in titles:
        while True:
            first, last = rng.choice(FIRST), rng.choice(LAST)
            if first not in used and last not in used:
                break
        used.update((first, last))
        out.append({"name": f"{first} {last}", "title": title, "kind": kind, "email": None, "published": False})
    return out


def _page(title: str, body: str, nav: str = "") -> str:
    return (f"<!doctype html><html><head><title>{html.escape(title)}</title></head><body>"
            f"<nav>{nav}</nav><main>{body}</main><footer><p>© 2026 {html.escape(title.split(' - ')[0])}. All rights "
            f"reserved.</p><a href=\"/privacy\">Privacy</a></footer></body></html>")


def _home(company: str, links: list[tuple[str, str]], blurb: str) -> str:
    nav = "".join(f"<a href=\"{href}\">{html.escape(text)}</a> " for href, text in links)
    return _page(f"{company} - Home", f"<h1>{html.escape(company)}</h1><p>{html.escape(blurb)}</p>", nav)


def _card(p: dict[str, Any]) -> str:
    mail = f"<a href=\"mailto:{p['email']}\">Email</a>" if p.get("email") else ""
    return (f"<div class=\"person\"><h3>{html.escape(p['name'])}</h3><p>{html.escape(p['title'])}</p>{mail}</div>")


def _base(rng: random.Random, size: str) -> dict[str, Any]:
    name = rng.choice(OTHER_COMPANIES)
    domain = slug(name).replace("-", "") + ".example"
    return {"name": name, "domain": domain, "size_hint": rng.choice(SIZE[size]), "size": size}


def _blurb(rng: random.Random, company: str) -> str:
    what = rng.choice(["AI agents for freight brokers", "LLM tools for finance teams", "workflow automation for "
                       "hospitals", "a data platform for retailers", "copilots for field operations teams"])
    return f"{company} builds {what}."


def _deciders(case: dict[str, Any]) -> list[str]:
    size = case["company"]["size"]
    wanted = {"small": ("ceo", "cto", "founder", "hiring_manager"),
              "mid": ("head_eng", "hiring_manager"),
              "large": ("hiring_manager", "recruiter")}[size]
    return [p["name"] for p in case["people"] if p["kind"] in wanted]


def _statuses(case: dict[str, Any]) -> dict[str, str]:
    guess = {"yes": "risky", "no": "invalid", "nxdomain": "invalid", "error": "unknown"}[case["mx"]]
    out = {}
    for p in case["people"]:
        if p["kind"] == "outsider":
            continue
        out[p["name"]] = "verified" if p.get("published") else guess
    return out


def _case(rng: random.Random, size: str, people: list[dict], pages: dict[str, str], *, job: dict | None = None,
          search: list[dict] | None = None, robots: str | None = None, mx: str = "yes",
          company: dict | None = None) -> dict[str, Any]:
    co = company or _base(rng, size)
    case = {"company": co, "pages": pages, "robots": robots, "job": job, "search": search or [], "mx": mx,
            "finder": None, "people": people}
    case["expect"] = {"deciders": _deciders(case), "statuses": _statuses(case),
                      "never": [p["name"] for p in people if p["kind"] == "outsider"]}
    return case


def _publish(people: list[dict], domain: str, which: list[int], pattern: str = "{first}") -> None:
    for i in which:
        p = people[i]
        first, last = p["name"].split()[0].lower(), p["name"].split()[-1].lower()
        p["email"] = pattern.format(first=first, last=last, f=first[0]) + "@" + domain
        p["published"] = True


# ------------------------------------------------------------------------------------------------- layouts
@layout("cards-small")
def _(rng, _):
    co = _base(rng, "small")
    used: set[str] = set()
    ppl = _people(rng, [("ceo", "Co-founder & CEO"), ("cto", "Co-founder & CTO"), ("other", "Product Designer"),
                        ("other", "Software Engineer")], used)
    _publish(ppl, co["domain"], [1])
    rng.shuffle(ppl)
    pages = {"/": _home(co["name"], [("/team", "Team"), ("/careers", "Careers")], _blurb(rng, co["name"])),
             "/team": _page(f"{co['name']} - Team", "<h2>Our team</h2>" + "".join(_card(p) for p in ppl))}
    return _case(rng, "small", ppl, pages, company=co)


@layout("cards-mid")
def _(rng, _):
    co = _base(rng, "mid")
    used: set[str] = set()
    ppl = _people(rng, [("ceo", "CEO"), ("head_eng", "Head of Engineering"), ("head_eng", "Head of AI"),
                        ("other", "Head of Marketing"), ("other", "Staff Engineer")], used)
    _publish(ppl, co["domain"], [1], "{first}.{last}")
    pages = {"/": _home(co["name"], [("/about/leadership", "Leadership"), ("/blog", "Blog")], _blurb(rng, co["name"])),
             "/about/leadership": _page(f"{co['name']} - Leadership", "<h2>Leadership</h2>" +
                                        "".join(_card(p) for p in ppl))}
    return _case(rng, "mid", ppl, pages, company=co)


@layout("inline-list")
def _(rng, _):
    size = rng.choice(["small", "mid"])
    co = _base(rng, size)
    used: set[str] = set()
    ppl = _people(rng, [("founder", "Founder & CEO"), ("head_eng", "VP Engineering"), ("other", "Head of Sales"),
                        ("hiring_manager", "Engineering Manager")], used)
    items = "".join(f"<li><strong>{html.escape(p['name'])}</strong>, {html.escape(p['title'])}</li>" for p in ppl)
    pages = {"/": _home(co["name"], [("/about", "About us")], _blurb(rng, co["name"])),
             "/about": _page(f"{co['name']} - About", f"<h2>About {html.escape(co['name'])}</h2><p>"
                             f"{html.escape(_blurb(rng, co['name']))}</p><h3>Who we are</h3><ul>{items}</ul>")}
    return _case(rng, size, ppl, pages, company=co)


@layout("title-first")
def _(rng, _):
    co = _base(rng, "small")
    used: set[str] = set()
    ppl = _people(rng, [("ceo", "CEO"), ("cto", "CTO"), ("other", "Head of Design")], used)
    body = "".join(f"<p>{html.escape(p['title'])}: {html.escape(p['name'])}</p>" for p in ppl)
    pages = {"/": _home(co["name"], [("/company", "Company")], _blurb(rng, co["name"])),
             "/company": _page(f"{co['name']} - Company",
                               f"<h2>The people behind {html.escape(co['name'])}</h2>{body}")}
    return _case(rng, "small", ppl, pages, company=co)


@layout("prose-founders")
def _(rng, _):
    co = _base(rng, "small")
    used: set[str] = set()
    ppl = _people(rng, [("founder", "Co-founder"), ("founder", "Co-founder"), ("cto", "CTO")], used)
    a, b, c = ppl
    text = (f"<p>{html.escape(co['name'])} was founded in 2023 by {a['name']} and {b['name']} after years of "
            f"building data tools for operations teams.</p><p>Our CTO, {c['name']}, previously led the "
            f"machine learning platform at a large retailer. Today the team is {co['size_hint']}.</p>")
    pages = {"/": _home(co["name"], [("/our-story", "Our story")], _blurb(rng, co["name"])),
             "/our-story": _page(f"{co['name']} - Our story", f"<h2>Our story</h2>{text}")}
    c["title"] = "CTO"
    return _case(rng, "small", ppl, pages, company=co)


@layout("mailto-team")
def _(rng, _):
    co = _base(rng, "small")
    used: set[str] = set()
    ppl = _people(rng, [("ceo", "Founder & CEO"), ("head_eng", "Head of Engineering"),
                        ("other", "Customer Success Lead")], used)
    _publish(ppl, co["domain"], [0, 1, 2])
    pages = {"/": _home(co["name"], [("/team", "Meet the team")], _blurb(rng, co["name"])),
             "/team": _page(f"{co['name']} - Team", "".join(_card(p) for p in ppl) +
                            f"<p>General enquiries: <a href=\"mailto:hello@{co['domain']}\">hello@{co['domain']}</a>"
                            "</p>")}
    return _case(rng, "small", ppl, pages, company=co)


@layout("fallback-about")
def _(rng, _):
    co = _base(rng, "small")
    used: set[str] = set()
    ppl = _people(rng, [("ceo", "Co-founder & CEO"), ("other", "Operations Lead")], used)
    items = "".join(f"<li>{html.escape(p['name'])} - {html.escape(p['title'])}</li>" for p in ppl)
    pages = {"/": _home(co["name"], [("/pricing", "Pricing"), ("/docs", "Docs")], _blurb(rng, co["name"])),
             "/about": _page(f"{co['name']} - About", f"<h2>About</h2><ul>{items}</ul>")}
    return _case(rng, "small", ppl, pages, company=co)


@layout("noise-outsiders")
def _(rng, _):
    co = _base(rng, "small")
    used: set[str] = set()
    ppl = _people(rng, [("ceo", "Co-founder & CEO"), ("cto", "Co-founder & CTO"), ("outsider", "Advisor"),
                        ("outsider", "Partner at Juniper Ventures"), ("outsider", "VP Operations, Graphite Freight")],
                  used)
    ceo, cto, adv, inv, cust = ppl
    body = ("<h2>Team</h2>" + _card(ceo) + _card(cto) + "<h2>Advisors</h2>" + _card(adv) + "<h2>Backed by</h2>" +
            f"<p>{html.escape(inv['name'])}, {html.escape(inv['title'])}</p>" +
            f"<blockquote>\"{html.escape(co['name'])} cut our planning time in half.\" - {html.escape(cust['name'])}, "
            f"{html.escape(cust['title'])}</blockquote>")
    pages = {"/": _home(co["name"], [("/team", "Team"), ("/customers", "Customers")], _blurb(rng, co["name"])),
             "/team": _page(f"{co['name']} - Team", body)}
    return _case(rng, "small", ppl, pages, company=co)


@layout("jobpost-hiring-manager")
def _(rng, _):
    size = rng.choice(["mid", "large"])
    co = _base(rng, size)
    used: set[str] = set()
    ppl = _people(rng, [("hiring_manager", "Head of AI"), ("ceo", "CEO")], used)
    hm, ceo = ppl
    desc = (f"About the role\nAs a Forward Deployed Engineer at {co['name']} you will build LLM features with our "
            f"customers.\n\nYou'll report to our Head of AI, {hm['name']}, and work closely with the product team.\n\n"
            "Requirements\n- 2+ years of Python\n- Experience with RAG and evals")
    pages = {"/": _home(co["name"], [("/careers", "Careers")], f"{_blurb(rng, co['name'])} Led by CEO {ceo['name']}.")}
    job = {"title": "Forward Deployed Engineer", "url": f"https://job-boards.greenhouse.io/{slug(co['name'])}/jobs/"
           f"{digits(rng, 7)}", "description": desc}
    return _case(rng, size, ppl, pages, job=job, company=co)


@layout("linkedin-search-only")
def _(rng, _):
    co = _base(rng, "small")
    used: set[str] = set()
    ppl = _people(rng, [("ceo", "Co-founder & CEO"), ("cto", "Co-founder & CTO")], used)
    search = []
    for p in ppl:
        search.append({"title": f"{p['name']} - {p['title']} - {co['name']} | LinkedIn",
                       "url": f"https://in.linkedin.com/in/{slug(p['name'])}-{digits(rng, 6)}",
                       "snippet": f"{p['title']} at {co['name']}. Bengaluru, Karnataka, India. 500+ connections.",
                       "source": "fake"})
    search.append({"title": f"{co['name']} raises seed round to build AI agents", "url": f"https://news.example/"
                   f"{slug(co['name'])}-seed", "snippet": f"{co['name']} announced a seed round on Tuesday.",
                   "source": "fake"})
    pages = {"/": _home(co["name"], [("/pricing", "Pricing")], _blurb(rng, co["name"]))}
    return _case(rng, "small", ppl, pages, search=search, company=co)


@layout("robots-closed-team")
def _(rng, _):
    co = _base(rng, "small")
    used: set[str] = set()
    ppl = _people(rng, [("ceo", "Co-founder & CEO"), ("cto", "CTO")], used)
    pages = {"/": _home(co["name"], [("/team", "Team")], _blurb(rng, co["name"])),
             "/team": _page(f"{co['name']} - Team", "".join(_card(p) for p in ppl))}
    search = [{"title": f"{co['name']}'s CEO {ppl[0]['name']} on building AI agents", "url": f"https://podcast.example/"
               f"{slug(co['name'])}", "snippet": f"{co['name']} CEO {ppl[0]['name']} talks about selling to logistics "
               "companies.", "source": "fake"}]
    case = _case(rng, "small", ppl, pages, search=search, robots="User-agent: *\nDisallow: /team\n", company=co)
    case["expect"]["deciders"] = [ppl[0]["name"]]          # only the search result may name anyone
    case["expect"]["not_fetched"] = ["/team"]
    return case


@layout("large-careers-recruiter")
def _(rng, _):
    co = _base(rng, "large")
    used: set[str] = set()
    ppl = _people(rng, [("recruiter", "Senior Technical Recruiter"), ("hiring_manager", "Engineering Manager"),
                        ("ceo", "CEO"), ("cto", "CTO")], used)
    rec, hm, ceo, cto = ppl
    pages = {"/": _home(co["name"], [("/careers", "Careers"), ("/about/leadership", "Leadership")],
                        _blurb(rng, co["name"])),
             "/careers": _page(f"{co['name']} - Careers", f"<h2>Join us</h2><p>Questions about engineering roles? "
                               f"Talk to {rec['name']}, {rec['title']}.</p>"),
             "/about/leadership": _page(f"{co['name']} - Leadership", _card(ceo) + _card(cto))}
    desc = (f"Hiring manager: {hm['name']}\n\nWe are looking for an Applied AI Engineer to join the platform team.\n\n"
            "What you'll do\n- Build retrieval pipelines\n- Work with enterprise customers")
    job = {"title": "Applied AI Engineer", "url": f"https://{co['domain']}/careers/applied-ai-engineer",
           "description": desc}
    return _case(rng, "large", ppl, pages, job=job, company=co)


@layout("mid-many-leaders")
def _(rng, _):
    co = _base(rng, "mid")
    used: set[str] = set()
    ppl = _people(rng, [("ceo", "Co-founder & CEO"), ("cto", "Co-founder & CTO"), ("head_eng", "Head of Solutions"),
                        ("other", "Head of People"), ("other", "Design Lead"), ("other", "Senior Data Engineer")], used)
    items = "".join(f"<li>{html.escape(p['name'])}, {html.escape(p['title'])}</li>" for p in ppl)
    pages = {"/": _home(co["name"], [("/team", "Our team")], _blurb(rng, co["name"])),
             "/team": _page(f"{co['name']} - Our team", f"<ul>{items}</ul>")}
    return _case(rng, "mid", ppl, pages, company=co)


@layout("unicode-honorifics")
def _(rng, _):
    co = _base(rng, "small")
    first, last = rng.choice(EXTRA_FIRST), rng.choice(EXTRA_LAST)
    ppl = [{"name": f"{first} {last}", "title": "Founder & CEO", "kind": "ceo", "email": None, "published": False},
           {"name": f"Dr. {rng.choice(FIRST)} {rng.choice(LAST)}", "title": "Chief Technology Officer", "kind": "cto",
            "email": None, "published": False}]
    import unicodedata

    ascii_first = "".join(ch for ch in unicodedata.normalize("NFKD", first) if not unicodedata.combining(ch)).lower()
    ppl[0]["email"], ppl[0]["published"] = f"{ascii_first}@{co['domain']}", True
    pages = {"/": _home(co["name"], [("/team", "Team")], _blurb(rng, co["name"])),
             "/team": _page(f"{co['name']} - Team", "".join(_card(p) for p in ppl))}
    case = _case(rng, "small", ppl, pages, company=co)
    return case


@layout("no-mx")
def _(rng, _):
    co = _base(rng, "small")
    used: set[str] = set()
    ppl = _people(rng, [("ceo", "Co-founder & CEO"), ("cto", "Co-founder & CTO")], used)
    items = "".join(f"<li>{html.escape(p['name'])}, {html.escape(p['title'])}</li>" for p in ppl)
    pages = {"/": _home(co["name"], [("/about", "About")], _blurb(rng, co["name"])),
             "/about": _page(f"{co['name']} - About", f"<ul>{items}</ul>")}
    return _case(rng, "small", ppl, pages, mx=rng.choice(["no", "nxdomain"]), company=co)


@layout("generic-and-offsite-emails")
def _(rng, _):
    co = _base(rng, "small")
    used: set[str] = set()
    ppl = _people(rng, [("ceo", "Founder & CEO"), ("cto", "CTO")], used)
    ceo, cto = ppl
    ceo["email"] = f"{ceo['name'].split()[0].lower()}{digits(rng, 2)}@personalmail.example"   # not the company's
    items = "".join(f"<li>{html.escape(p['name'])}, {html.escape(p['title'])}</li>" for p in ppl)
    pages = {"/": _home(co["name"], [("/team", "Team"), ("/contact", "Contact")], _blurb(rng, co["name"])),
             "/team": _page(f"{co['name']} - Team", f"<ul>{items}</ul><p>Write to us: careers@{co['domain']} or "
                            f"hello@{co['domain']}. {html.escape(ceo['name'])} also answers at {ceo['email']}.</p>")}
    return _case(rng, "small", ppl, pages, company=co)


@layout("dns-error")
def _(rng, _):
    co = _base(rng, "small")
    used: set[str] = set()
    ppl = _people(rng, [("ceo", "Co-founder & CEO"), ("other", "Founding Designer")], used)
    pages = {"/": _home(co["name"], [("/team", "Team")], _blurb(rng, co["name"])),
             "/team": _page(f"{co['name']} - Team", "".join(_card(p) for p in ppl))}
    return _case(rng, "small", ppl, pages, mx="error", company=co)


@layout("job-post-on-own-site")
def _(rng, _):
    co = _base(rng, "small")
    used: set[str] = set()
    ppl = _people(rng, [("cto", "CTO"), ("ceo", "CEO")], used)
    cto, ceo = ppl
    first = cto["name"].split()[0].lower()
    cto["email"], cto["published"] = f"{first}@{co['domain']}", True
    desc = (f"We're hiring an AI Engineer.\n\nYou'll report to our CTO, {cto['name']}. Questions? Email {first}@"
            f"{co['domain']}.\n\nRequirements\n- Python and SQL\n- LLM APIs")
    pages = {"/": _home(co["name"], [("/jobs", "Jobs")], f"{_blurb(rng, co['name'])} CEO {ceo['name']}.")}
    job = {"title": "AI Engineer", "url": f"https://{co['domain']}/jobs/ai-engineer", "description": desc}
    return _case(rng, "small", ppl, pages, job=job, company=co)


# ------------------------------------------------------------------------------------------------- build
def _assign_splits(names: list[str]) -> dict[str, str]:
    order = sorted(names)
    rng_for("people-split").shuffle(order)
    return {n: ("dev" if i % 2 == 0 else "test") for i, n in enumerate(order)}


def build(per_layout: int = 3) -> list[dict[str, Any]]:
    """Every people case (deterministic)."""
    splits = _assign_splits([n for n, _ in LAYOUTS])
    rows = []
    for name, fn in LAYOUTS:
        for k in range(per_layout):
            case = fn(rng_for("people", name, k), {})
            rows.append({"id": f"people-{name}-{k}", "group": name, "split": splits[name], **case})
    return rows


__all__ = ["LAYOUTS", "build"]
