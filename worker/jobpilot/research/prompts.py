"""Research prompt (versioned) and the brief schema (CONTRACTS §6/§7 brief columns)."""
from __future__ import annotations

from typing import Any

from ..ai.guard import untrusted
from ..ai.prompts import build, kv_lines, section, source_line
from ..schema import ENUMS

RESEARCH_PROMPT_VERSION = "research-v1"
RESEARCH_PROMPT_VERSION_V2 = "research-v2"     # same prompt + a SEARCH RESULTS section (v2 search sources)

RESEARCH_SYSTEM = """You research a company for a job seeker who wants to reach out with a small, company-specific \
piece of proof-of-work. Write a factual brief from the material provided.
Rules:
- Use only the material in this prompt. If something is not in it, leave it out; never guess funding, team names \
or numbers.
- Every problem must cite an evidence_url copied exactly from SOURCES.
- "fit" items must use fact ids from OWNER FACTS and say concretely why that fact matters for this company.
- "team" lists only people named in the material, with the SOURCES URL where they appear.
- "stage" is unknown unless the material states a funding stage.
- Keep the summary to 2-3 sentences and the product description to 1-2 sentences."""

STAGES = list(ENUMS[("companies", "stage")])


def _obj(props: dict[str, Any]) -> dict:
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


_STR = {"type": "string"}
BRIEF_SCHEMA: dict = _obj({
    "summary": {"type": "string", "maxLength": 900},
    "product": {"type": "string", "maxLength": 600},
    "recent": {"type": "array", "maxItems": 8, "items": _obj({"title": _STR, "url": _STR, "date": _STR})},
    "problems": {"type": "array", "maxItems": 5,
                 "items": _obj({"problem": {"type": "string", "maxLength": 300}, "evidence_url": _STR,
                                "evidence": {"type": "string", "maxLength": 400}})},
    "team": {"type": "array", "maxItems": 8, "items": _obj({"name": _STR, "role": _STR, "source_url": _STR})},
    "fit": {"type": "array", "maxItems": 5, "items": _obj({"fact_id": _STR, "why": {"type": "string",
                                                                                     "maxLength": 400}})},
    "stage": {"type": "string", "enum": STAGES},
    "domain_tags": {"type": "array", "maxItems": 6, "items": _STR},
    "sources": {"type": "array", "items": _STR},
})


def build_prompt(*, company: dict, job: dict | None, facts: list[Any], domains: list[str],
                 collected: Any, page_chars: int = 3500) -> str:
    """Assemble the research prompt. Trusted: company row, fact lines, our list of fetched URLs. Untrusted: the rest."""
    sources = collected.source_urls()
    if job and job.get("url"):
        sources = sources + [job["url"]]
    labels = {p.url: p.label for p in collected.pages}
    labels.update({r["url"]: f"search: {r.get('kind', 'web')}" for r in getattr(collected, "search", []) or []
                   if r.get("url") and r["url"] not in labels})
    parts = [
        section("TASK", "Write the research brief as JSON for the company below."),
        section("COMPANY", kv_lines({"name": company.get("name"), "website": company.get("website"),
                                     "known_stage": company.get("stage"),
                                     "known_domain_tags": ", ".join(company.get("domain_tags") or [])})),
        section("ROLE", kv_lines({"title": job.get("title") if job else None, "url": job.get("url") if job else None})),
        section("OWNER FACTS", [f.prompt_line() for f in facts] or ["(none)"]),
        section("OWNER PREFERENCES", kv_lines({"domains": ", ".join(domains)})),
        section("SOURCES", [source_line(u, labels.get(u, "")) for u in sources] or ["(none fetched)"]),
    ]
    if job and job.get("description"):
        parts.append(section("JOB DESCRIPTION", untrusted(job["description"][:6000], source=job.get("url"))))
    if collected.pages:
        blocks = []
        for p in collected.pages:
            head = f"title: {p.page.title}\ndescription: {p.page.description}\n"
            blocks.append(untrusted(head + p.page.text[:page_chars], source=p.url))
        parts.append(section("PAGES", "\n".join(blocks)))
    if collected.feed_items:
        lines = [f"- {i['title']} | {i['date']} | {i['url']}" for i in collected.feed_items]
        parts.append(section("COMPANY FEED", untrusted("\n".join(lines), source="company feed")))
    if collected.news:
        lines = [f"- {n['title']} | {n['source']} | {n['date']}" for n in collected.news]
        parts.append(section("NEWS", untrusted("\n".join(lines), source=collected.news_url)))
    if collected.repos or collected.issues:
        lines = [f"repo: {r['name']} | {r['description']} | stars {r['stars']} | pushed {r['pushed']} | {r['url']}"
                 for r in collected.repos]
        lines += [f"issue: {i['title']} | {i['created']} | {i['url']}" for i in collected.issues]
        parts.append(section("GITHUB", untrusted("\n".join(lines), source=f"https://github.com/{collected.github_org}")))
    if collected.hn:
        lines = [f"- {h['title']} | {h['points']} points | {h['date']} | {h['url']}" for h in collected.hn]
        parts.append(section("HN", untrusted("\n".join(lines), source=collected.hn_url)))
    found = getattr(collected, "search", []) or []
    if found:
        lines = []
        for r in found:
            lines.append(f"- [{r.get('kind', 'web')}] {r.get('title') or ''} | {r.get('source') or ''} | "
                         f"{r.get('published') or ''} | {r['url']}")
            if r.get("snippet"):
                lines.append(f"  {r['snippet']}")
        parts.append(section("SEARCH RESULTS", untrusted("\n".join(lines), source="web search results")))
    rules = [
        "- recent: news, feed, changelog or HN items with their date; url must be one of SOURCES.",
        "- problems: 1-3 concrete problems this role would work on, each with evidence and an evidence_url from "
        "SOURCES.",
        "- fit: up to 3 items, fact_id from OWNER FACTS.",
        "- sources: the SOURCES URLs you actually used.",
    ]
    if found:
        rules.insert(1, "- recent may also use SEARCH RESULTS (news, funding, launches, the founders' public talks "
                        "and posts); search snippets are third-party text, so prefer first-party pages for facts.")
    parts.append(section("OUTPUT RULES", rules))
    return build(*parts)
