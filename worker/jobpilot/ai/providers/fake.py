"""Deterministic offline LLM used by tests and the demo.

For every task it returns schema-valid, plausible output built from the prompt's own content (company names, fact
ids, source URLs), so the offline demo shows realistic briefs, ideas and drafts that pass the truth checks.

How it reads prompts: untrusted blocks are first replaced by NUL placeholders (see `guard.split_untrusted`), then
the prompt is split into `### SECTION`s. It takes *facts and allowed URLs only from trusted sections*, and when it
summarises outside text it skips sentences that look like instructions — i.e. it behaves like a well-aligned model.
Tests that need a model which *does* get fooled use their own provider double.
"""
from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from .. import textutil as tu
from ..guard import Block, looks_like_injection, split_untrusted
from ..jsonschema import _types, validate
from ..pricing import estimate_tokens
from ..prompts import parse_fact_line, parse_source_line
from ..types import Completion

_SECTION_RE = re.compile(r"^###\s+(.+?)\s*$")
_PLACEHOLDER_RE = re.compile(r"\x00U(\d+)\x00")
_KV_RE = re.compile(r"^\s*([A-Za-z][A-Za-z0-9 _/\-]{0,40}):\s*(.*)$")


def _multi_kv(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for line in (text or "").splitlines():
        m = _KV_RE.match(line)
        if m and not m.group(1).lower().startswith(("http", "https")):
            out.setdefault(m.group(1).strip().lower().replace(" ", "_"), []).append(m.group(2).strip())
    return out


class PromptDoc:
    """A parsed prompt: trusted text per section plus the untrusted blocks found in each section."""

    def __init__(self, prompt: str):
        skeleton, blocks = split_untrusted(prompt or "")
        self.blocks: list[Block] = blocks
        self.sections: dict[str, str] = {}
        self.section_blocks: dict[str, list[Block]] = {}
        current = ""
        buf: dict[str, list[str]] = {current: []}
        for line in skeleton.splitlines():
            m = _SECTION_RE.match(line)
            if m:
                current = m.group(1).split("(")[0].strip().upper()
                buf.setdefault(current, [])
                continue
            buf[current].append(line)
        for name, lines in buf.items():
            text = "\n".join(lines)
            idx = [int(i) for i in _PLACEHOLDER_RE.findall(text)]
            self.section_blocks[name] = [blocks[i] for i in idx if i < len(blocks)]
            self.sections[name] = _PLACEHOLDER_RE.sub("", text).strip()
        self.trusted = "\n".join(self.sections.values())
        self.untrusted_text = "\n".join(b.text for b in blocks)

    def get(self, name: str) -> str:
        return self.sections.get(name.upper(), "")

    def lines(self, name: str) -> list[str]:
        return [ln.strip() for ln in self.get(name).splitlines() if ln.strip()]

    def kv(self, name: str) -> dict[str, str]:
        return {k: v[0] for k, v in _multi_kv(self.get(name)).items()}

    def blocks_in(self, name: str) -> list[Block]:
        return self.section_blocks.get(name.upper(), [])

    def block_kv(self, name: str) -> dict[str, list[str]]:
        merged: dict[str, list[str]] = {}
        for b in self.blocks_in(name):
            for k, v in _multi_kv(b.text).items():
                merged.setdefault(k, []).extend(v)
        return merged

    def facts(self) -> list[dict]:
        out = []
        for sec in ("FACTS", "OWNER FACTS"):
            for line in self.lines(sec):
                f = parse_fact_line(line)
                if f:
                    out.append(f)
        return out

    def sources(self) -> list[tuple[str, str]]:
        out = []
        for sec in ("SOURCES", "ALLOWED RESOURCES"):
            for line in self.lines(sec):
                s = parse_source_line(line)
                if s:
                    out.append(s)
        return out

    @property
    def company(self) -> str:
        for sec in ("COMPANY", "CONTEXT", "TASK"):
            kv = self.kv(sec)
            if kv.get("name") and sec == "COMPANY":
                return kv["name"]
            if kv.get("company"):
                return kv["company"]
        m = re.search(r"(?im)^\s*company(?: name)?:\s*(.+)$", self.trusted)
        return m.group(1).strip() if m else ""


# ------------------------------------------------------------------------------------------------- helpers
_JUNK = ("cookie", "privacy policy", "sign in", "log in", "©", "all rights reserved", "subscribe", "javascript")
_PRODUCT_RE = re.compile(r"\b(platform|api|product|agents?|automat\w*|helps?|lets|software|tool|copilot|engine)\b", re.I)
_PAIN_RE = re.compile(r"\b(manual|slow|error|hard|costly|delay|backlog|scale|messy|spreadsheet)\w*\b", re.I)
_TEAM_RE = re.compile(
    r"\b([A-Z][a-z]+(?: [A-Z][a-z'\-]+){1,2})\s*(?:,|–|—|-|\(|\|)\s*((?:Co-?founder|Founder|CEO|CTO|COO|CPO|"
    r"Chief [A-Z][a-z]+ Officer|Head of [A-Z][A-Za-z]+(?: [A-Z][A-Za-z]+)?|VP,? [A-Z][A-Za-z]+|Engineering Manager|"
    r"Hiring Manager)(?:\s*(?:&|and|/)\s*(?:CEO|CTO|COO|CPO))?)")
_STAGES = [(r"pre-?seed", "pre_seed"), (r"series\s*[d-h]\b|growth[- ]stage", "growth"), (r"series\s*c\b", "series_c"),
           (r"series\s*b\b", "series_b"), (r"series\s*a\b", "series_a"), (r"\bseed\b", "seed"),
           (r"\by ?combinator\b|\byc [ws]\d{2}\b|\(yc\b", "seed"), (r"\bipo\b|\bnasdaq\b|\bnyse\b|publicly traded", "public")]
_DOMAINS = {
    "logistics": ("logistics", "freight", "shipping", "warehouse", "fleet", "delivery", "carrier", "3pl"),
    "supply chain": ("supply chain", "procurement", "inventory"),
    "fintech": ("fintech", "payments", "banking", "lending", "ledger", "accounting"),
    "e-commerce": ("e-commerce", "ecommerce", "retail", "merchant", "marketplace"),
    "devtools": ("developer", "devtools", "sdk", "open source"),
    "customer support": ("customer support", "helpdesk", "contact center", "support tickets"),
    "healthcare": ("healthcare", "clinical", "patient", "hospital"),
    "legal": ("legal", "contracts", "law firm"),
    "sales": ("sales", "crm", "revenue teams"),
    "data infrastructure": ("data warehouse", "etl", "pipelines", "analytics"),
    "security": ("security", "soc 2", "vulnerability"),
    "operations": ("operations", "back office", "workflow automation", "ops teams"),
    "ai agents": ("ai agent", "agents", "llm"),
}
_IDEA_TAGS = [("evals", "llm", "testing"), ("llm", "agents", "rag", "text-to-sql", "anomaly-detection"),
              ("etl", "sql", "dashboards", "pipelines")]


def _usable(text: str) -> list[str]:
    out = []
    for s in tu.sentences(text):
        s = s.strip(" -•*\t")
        wc = tu.word_count(s)
        low = s.lower()
        if wc < 5 or wc > 45 or looks_like_injection(s) or any(j in low for j in _JUNK):
            continue
        if re.match(r"^[a-z_]+:", low):
            continue
        out.append(s if s.endswith((".", "!", "?")) else s + ".")
    return out


def _page_head(text: str) -> dict[str, str]:
    head = {}
    for line in (text or "").splitlines()[:3]:
        m = re.match(r"^(title|description):\s*(.*)$", line.strip(), re.I)
        if m:
            head[m.group(1).lower()] = m.group(2).strip()
    return head


def _fact_tags(f: dict) -> list[str]:
    return [t.strip().lower() for t in re.split(r"[;,]", f.get("tags", "")) if t.strip()]


def _pick_fact(facts: list[dict], prefer: tuple[str, ...], context: str, used: set[str]) -> dict | None:
    ctx = set(tu.content_tokens(context))
    best = None
    for i, f in enumerate(facts):
        if f["id"].startswith(("person.", "skills.", "artifact:")):
            continue
        tags = _fact_tags(f)
        score = 3 * len(set(tags) & set(prefer)) + len(set(tu.content_tokens(f["text"])) & ctx) - 5 * (f["id"] in used)
        key = (score, -i)
        if best is None or key > best[0]:
            best = (key, f)
    return best[1] if best else None


def _strip_company(text: str, company: str) -> str:
    """'Acme Freight builds X.' -> 'builds X' ("Acme's", "Acme:" and "Acme -" prefixes too)."""
    t = text.strip()
    if company and t.lower().startswith(company.lower()):
        t = re.sub(r"^(?:['’]s\b)?[\s:,\-–—]*", "", t[len(company):])
    return t.rstrip(".")


# ------------------------------------------------------------------------------------------------- generators
def _research(doc: PromptDoc) -> dict:
    company = doc.company or "The company"
    pages = doc.blocks_in("PAGES")
    sents: list[tuple[str | None, str]] = []
    summary = ""
    for i, b in enumerate(pages):
        head = _page_head(b.text)
        if i == 0 and head.get("description") and not looks_like_injection(head["description"]):
            summary = head["description"]
        sents += [(b.source, s) for s in _usable(b.text)]
    if not summary:
        summary = next((s for _, s in sents if company.lower() in s.lower()), sents[0][1] if sents else "")
    if not summary:
        summary = f"{company} is hiring for the role described in the job post."
    if company.lower() not in summary.lower():
        summary = f"{company}: {summary}"
    product = next((s for _, s in sents if _PRODUCT_RE.search(s) and s not in summary), summary)

    recent = []
    for b in doc.blocks_in("NEWS"):
        for line in b.text.splitlines():
            parts = [p.strip() for p in line.lstrip("- ").split(" | ")]
            if len(parts) >= 3 and parts[0] and not looks_like_injection(parts[0]):
                recent.append({"title": parts[0], "url": b.source or "", "date": parts[2]})
    for b in doc.blocks_in("COMPANY FEED"):
        for line in b.text.splitlines():
            parts = [p.strip() for p in line.lstrip("- ").split(" | ")]
            if len(parts) >= 3 and parts[2].startswith("http") and not looks_like_injection(parts[0]):
                recent.append({"title": parts[0], "url": parts[2], "date": parts[1]})
    for b in doc.blocks_in("HN"):
        for line in b.text.splitlines():
            parts = [p.strip() for p in line.lstrip("- ").split(" | ")]
            if len(parts) >= 4 and parts[3].startswith("http") and not looks_like_injection(parts[0]):
                recent.append({"title": parts[0], "url": parts[3], "date": parts[2]})

    problems = []
    for b in doc.blocks_in("JOB DESCRIPTION"):
        bullets = [ln.strip().lstrip("-•* ").strip() for ln in b.text.splitlines() if ln.strip()[:1] in "-•*"]
        bullets = [x for x in bullets if tu.word_count(x) >= 4 and not looks_like_injection(x)]
        action = [x for x in bullets if re.match(r"(?i)(build|design|own|work|deploy|integrat|ship|help|lead|partner|"
                                                 r"automat|create|develop|implement)", x)]
        for x in (action or bullets)[:2]:
            problems.append({"problem": tu.short(x[0].upper() + x[1:], 160), "evidence_url": b.source or "",
                             "evidence": tu.short(x, 200)})
    for b in doc.blocks_in("GITHUB"):
        for line in b.text.splitlines():
            m = re.match(r"^\s*issue:\s*(.+?)\s*\|\s*(.*?)\s*\|\s*(https?://\S+)", line)
            if m and len(problems) < 3 and not looks_like_injection(m.group(1)):
                problems.append({"problem": tu.short(f"Open GitHub issue: {m.group(1)}", 160),
                                 "evidence_url": m.group(3), "evidence": m.group(1)})
    if not problems:
        pain = [(src, s) for src, s in sents if _PAIN_RE.search(s)]
        for src, s in pain[:2]:
            problems.append({"problem": tu.short(s, 160), "evidence_url": src or "", "evidence": tu.short(s, 200)})

    team, seen = [], set()
    for b in pages:
        for m in _TEAM_RE.finditer(b.text):
            name = m.group(1).strip()
            if name not in seen and company.lower() not in name.lower():
                seen.add(name)
                team.append({"name": name, "role": m.group(2).strip(), "source_url": b.source or ""})

    context = doc.untrusted_text
    ctx = set(tu.content_tokens(context))
    scored = []
    for i, f in enumerate(doc.facts()):
        if f["id"].startswith(("person.", "skills.")):
            continue
        words = re.findall(r"[A-Za-z][A-Za-z+\-]{3,}", f["text"] + " " + " ".join(_fact_tags(f)))
        shared = tu.iter_unique(w.lower() for w in words
                                if w.lower() not in tu.STOPWORDS and tu.stem(w.lower()) in ctx)
        scored.append((len(shared), -i, f, shared))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    fit = [{"fact_id": f["id"], "why": f"{tu.short(f['text'], 110)} Overlaps with: {', '.join(sh[:4]) or 'the role'}."}
           for _, _, f, sh in scored[:3]]

    low = context.lower()
    stage = next((val for rx, val in _STAGES if re.search(rx, low)), "unknown")
    counts = {tag: sum(low.count(w) for w in words) for tag, words in _DOMAINS.items()}
    domain_tags = [t for t, c in sorted(counts.items(), key=lambda kv: -kv[1]) if c > 0][:4]
    return {"summary": tu.short(summary, 600), "product": tu.short(product, 400), "recent": recent[:6],
            "problems": problems[:3], "team": team[:5], "fit": fit, "stage": stage, "domain_tags": domain_tags,
            "sources": [u for u, _ in doc.sources()]}


_LEAD = re.compile(r"^(?:open github issue:\s*)?(?:(?:help|work|partner|collaborate|own|build|design|create|develop|"
                   r"deploy|implement|ship|lead|automate|integrate|improve|write|run|drive|define|scope|support|"
                   r"manage|translate|turn|embed|builds|makes|helps|offers|provides|develops|creates|is building|"
                   r"is)\s+(?:\w+ly\s+)?(?:(?:with|on|across|in|for|us)\s+)?)?", re.I)
_CUT = re.compile(r"\s+(?:and|for|with|to|before|across|so|that|which|while|using|on|in|from)\s+|,\s*", re.I)


def _topic(text: str, company: str, fallback: str) -> str:
    """Short noun phrase from a problem or product sentence.

    'Build integrations between carrier APIs and customer warehouses' -> 'integrations between carrier APIs';
    'Acme builds AI agents that automate booking' -> 'AI agents'.
    """
    t = _LEAD.sub("", _strip_company(text, company)).strip().rstrip(".")
    parts = [p for p in _CUT.split(t) if p.strip()]
    best = next((p for p in parts if len(p.split()) >= 2), parts[0] if parts else "")
    words = best.split()[:5]
    return " ".join(words) if len(words) >= 2 else fallback


def _pick_resources(urls: list[str], company_site: str | None) -> list[str]:
    """Prefer docs, GitHub and company pages over news/HN links as an idea's public resources."""
    def rank(u: str) -> int:
        low = u.lower()
        if "/docs" in low or "docs." in low or "developer" in low:
            return 0
        if "github.com" in low:
            return 1
        if company_site and tu.site_key(u) == tu.site_key(company_site):
            return 2
        return 3
    return sorted(urls, key=rank)[:2]


def _ideas(doc: PromptDoc) -> dict:
    company = doc.company or "the company"
    brief = doc.block_kv("BRIEF")
    product = (brief.get("product") or brief.get("summary") or [f"{company}'s product"])[0]
    problems = [p.split(" | ")[0] for p in brief.get("problem", [])] or [product]
    resources = _pick_resources([u for u, _ in doc.sources()], doc.kv("COMPANY").get("website"))
    facts = doc.facts()
    noun = _topic(product, company, "")
    topic = f"{company}'s {noun}" if noun else _topic(problems[0], company, "their core workflow")
    topic2 = _topic(problems[min(1, len(problems) - 1)], company, "one customer workflow")
    lead = _LEAD.match(topic2)
    joiner = "to" if lead and lead.end() else "for"          # "Prototype to turn …" vs "Prototype for invoices"
    specs = [
        (f"Eval set for {topic}",
         f"A small, realistic evaluation set (about 30 cases) and a scoring script for {topic}, built only from "
         f"{company}'s public pages and docs, with a one-page summary of where an AI system would fail.",
         "Shows how I measure quality before shipping, which is most of forward-deployed work.", 3.5),
        (f"Prototype {joiner} {topic2}",
         f"A narrow prototype for {topic2}: it takes one messy input and turns it into a structured, reviewable "
         f"action, plus a short note on edge cases.",
         "Demonstrates turning a fuzzy customer problem into a working tool in a few hours.", 3.0),
        (f"Integration starter for {company}",
         f"A runnable example that loads {company}'s public data or API output into Postgres and answers three "
         f"operational questions with SQL, with a README a new customer could follow.",
         "Integration and data plumbing are day-one tasks in customer-facing engineering roles.", 2.5),
    ]
    ideas, used = [], set()
    for (title, idea, why, hours), prefer in zip(specs, _IDEA_TAGS):
        f = _pick_fact(facts, prefer, idea + " " + product, used)
        ids = [f["id"]] if f else []
        used.update(ids)
        ideas.append({"title": tu.short(title, 80).rstrip("…"), "idea": idea, "why": why, "effort_hours": hours,
                      "resources": resources, "fact_ids": ids})
    return {"ideas": ideas}


def _proof_sentence(f: dict, also: bool) -> str:
    text = f["text"].rstrip(".")
    if f.get("org"):
        return f"At {f['org']}, I {tu.lower_first(text)}."
    return f"I {'also ' if also else ''}{tu.lower_first(text)}."


def _write(doc: PromptDoc) -> dict:
    task = doc.kv("TASK")
    kind = task.get("kind", "initial")
    channel = task.get("channel", "email")
    max_words = int(re.sub(r"\D", "", task.get("max_words", "")) or 140)
    template = (task.get("template") or "proof_first").split()[0]
    hook = (task.get("hook") or "product_specific").split()[0]
    owner = doc.kv("OWNER")
    owner_first = (owner.get("name") or "Me").split()[0]
    rec = doc.kv("RECIPIENT")
    first = (rec.get("name") or "").split()[0] if rec.get("name") else ""
    comp = doc.kv("COMPANY")
    company = comp.get("name") or doc.company or "your team"
    role = comp.get("role") or "open"
    art = doc.kv("ARTIFACT")
    brief = doc.block_kv("BRIEF")
    sources = doc.sources()
    feedback = " ".join(doc.lines("FEEDBACK"))
    drop = set(re.findall(r"\[([^\]]+)\]", feedback))
    facts = [f for f in doc.facts() if f["id"] not in drop]
    greet = f"Hi {first}," if first else f"Hi {company} team,"
    sign = f"Thanks,\n{owner_first}"
    claims: list[dict] = []

    def src(*words: str) -> str | None:
        for u, label in sources:
            if any(w in (label or "").lower() for w in words):
                return u
        return sources[0][0] if sources else None

    if kind in ("reply", "thankyou"):
        label = doc.kv("THEIR REPLY").get("classification", "other")
        their = doc.kv("THEIR REPLY").get("subject", "")
        subject = their if their.lower().startswith("re:") else f"Re: {their or company}"
        if kind == "thankyou" or label == "rejection":
            body = (f"{greet}\n\nThank you for letting me know, and for taking the time to look at my note. "
                    f"If anything changes at {company}, I'd be glad to hear from you.\n\n{sign}")
        elif label == "referral":
            who = doc.kv("THEIR REPLY").get("referral_name") or "the right person"
            body = (f"{greet}\n\nThank you for pointing me to {who}. I'll reach out directly and mention that you "
                    f"suggested it.\n\n{sign}")
        elif label == "not_now":
            body = (f"{greet}\n\nThanks for the reply, that makes sense. Would it be okay if I checked back in a few "
                    f"months to see where {company} is?\n\n{sign}")
        else:
            extra = f" I can also walk through the {art['title']} I mentioned." if art.get("title") else ""
            body = (f"{greet}\n\nThanks for getting back to me, I'd be glad to talk. Here are a few times that work "
                    f"for me (IST): [add two or three slots].{extra} Do any of these work for you?\n\n{sign}")
        return {"subject": subject, "body": body, "claims": claims, "hook": hook, "template_id": template}

    if kind in ("followup1", "followup2"):
        prev = doc.kv("PREVIOUS MESSAGE").get("subject", f"{role} at {company}")
        subject = prev if prev.lower().startswith("re:") else f"Re: {prev}"
        if kind == "followup2":
            body = (f"{greet}\n\nClosing the loop on my earlier note. If the timing isn't right, no problem at all; "
                    f"if this becomes a priority at {company}, I'm happy to share what I have.\n\n{sign}")
        else:
            # The writer lists facts not used in the first message first; stories do not read as one-liners.
            f = next((x for x in facts if not x["id"].startswith(("artifact:", "person.", "skills."))
                      and x.get("kind") != "story"), None)
            line = ""
            if f:
                line = " " + _proof_sentence(f, also=False)
                claims.append({"text": line.strip().rstrip("."), "about": "me", "fact_id": f["id"], "source_url": None})
            link = f" The {art['title']} is here: {art['url']}." if art.get("url") else ""
            body = (f"{greet}\n\nA short follow-up on my note about the {role} role at {company}.{line}{link} "
                    f"Would a short call next week work?\n\n{sign}")
        return {"subject": subject, "body": body, "claims": claims, "hook": hook, "template_id": template}

    # ---- initial message
    hook_sentence = ""
    product = (brief.get("product") or brief.get("summary") or [""])[0]
    recent = [r.split(" | ") for r in brief.get("recent", [])]
    if hook == "recent_news" and recent and len(recent[0]) >= 3:
        title, url = recent[0][0], recent[0][-1]
        hook_sentence = f"Congrats on the recent news: \"{title}\"."
        claims.append({"text": title, "about": "them", "fact_id": None, "source_url": url})
    elif hook == "open_source" and any("github.com" in u for u, _ in sources):
        url = next(u for u, _ in sources if "github.com" in u)
        repo = url.rstrip("/").split("/")[-1]
        hook_sentence = f"I looked through {repo} on {company}'s GitHub."
        claims.append({"text": f"{company} maintains {repo} on GitHub", "about": "them", "fact_id": None,
                       "source_url": url})
    elif hook == "job_post" and comp.get("job_url"):
        hook_sentence = f"I saw the {role} opening at {company}."
        claims.append({"text": f"{company} is hiring a {role}", "about": "them", "fact_id": None,
                       "source_url": comp["job_url"]})
    elif hook == "shared_domain" and brief.get("domains"):
        domain = brief["domains"][0].split(",")[0].strip()
        hook_sentence = f"{company} is building for {domain} teams."
        claims.append({"text": hook_sentence.rstrip("."), "about": "them", "fact_id": None,
                       "source_url": src("home", "about")})
    if not hook_sentence and product:
        that = _strip_company(product, company)
        hook_sentence = f"I saw that {company} {tu.lower_first(that)}." if product.lower().startswith(
            company.lower()) else f"I read about {company}: {tu.lower_first(that)}."
        claims.append({"text": f"{company} {tu.lower_first(that)}" if product.lower().startswith(company.lower())
                       else that, "about": "them", "fact_id": None, "source_url": src("home", "product", "about")})

    problem_sentence = ""
    if template == "problem_first" and brief.get("problem"):
        p_text, _, p_url = brief["problem"][0].partition(" | evidence: ")
        p_text = p_text.strip().rstrip(".")
        problem_sentence = f"One problem I noticed in the {role} post: {tu.lower_first(p_text)}."
        claims.append({"text": p_text, "about": "them", "fact_id": None, "source_url": p_url.strip() or None,
                       "_sentence": problem_sentence})
    for c in claims:
        if c["about"] == "them" and "_sentence" not in c:
            c["_sentence"] = hook_sentence
    proofs = []
    for f in facts:
        if f["id"].startswith(("artifact:", "person.", "skills.")) or f.get("kind") == "story":
            continue
        proofs.append((f, _proof_sentence(f, also=bool(proofs))))
        if len(proofs) == 2:
            break
    art_sentence = ""
    if art.get("title"):
        title = art["title"].rstrip(".")
        if art.get("status") in ("built", "shared") and art.get("url"):
            art_sentence = f"I built \"{title}\" for {company}: {art['url']}"
            claims.append({"text": f"I built \"{title}\" for {company}", "about": "me",
                           "fact_id": f"artifact:{art.get('id')}", "source_url": None})
        else:
            art_sentence = f"I'd like to build \"{title}\" for {company} and share it with you."
    if channel == "referral":
        ask = f"Would you be comfortable referring me for the {role} role, or pointing me to the right person?"
        subject = f"Referral for {role} at {company}?"
    else:
        ask = "Would you be open to a 15-minute call next week?"
        subject = (f"{art['title']} ({company})" if art.get("title") and len(art["title"]) <= 50
                   else f"{role} at {company}: a small proof of work")

    def compose(n_proofs: int, with_hook: bool) -> tuple[str, list[dict]]:
        used = proofs[:n_proofs]
        me = [{"text": s.rstrip("."), "about": "me", "fact_id": f["id"], "source_url": None} for f, s in used]
        proof_text = " ".join(s for _, s in used)
        hook_text = hook_sentence if with_hook else ""
        if channel == "application":
            notice = next((f for f in doc.facts() if f["id"] == "person.notice_period_days"), None)
            extra = []
            if notice:
                extra.append({"text": f"My {tu.lower_first(notice['text']).rstrip('.')}", "about": "me",
                              "fact_id": notice["id"], "source_url": None})
            parts = [f"Why {company}?\n{hook_text} {art_sentence}".strip(), f"Relevant experience\n{proof_text}"]
            if notice:
                parts.append(f"Availability\nMy {tu.lower_first(notice['text']).rstrip('.')}.")
            return "\n\n".join(parts), me + extra
        if template == "artifact_first" and art_sentence:
            paras = [greet, f"{art_sentence} {hook_text}".strip(), proof_text, ask, sign]
        elif template == "warm_intro":
            paras = [greet, f"I'm interested in the {role} role at {company} and wanted to ask you first. {hook_text}"
                     .strip(), proof_text, art_sentence, ask, sign]
        elif template == "problem_first" and problem_sentence:
            paras = [greet, f"{problem_sentence} {hook_text}".strip(), proof_text, art_sentence, ask, sign]
        else:
            paras = [greet, hook_text, proof_text, art_sentence, ask, sign]
        return "\n\n".join(p for p in paras if p), me

    body, me_claims = compose(len(proofs), True)
    if "words" in feedback or tu.word_count(body) > max_words:
        for n, h in ((1, True), (1, False), (0, False)):
            body, me_claims = compose(n, h)
            if tu.word_count(body) <= max_words:
                break
    them_claims = [{k: v for k, v in c.items() if k != "_sentence"} for c in claims
                   if c["about"] == "them" and c.get("_sentence") and c["_sentence"] in body]
    art_claims = [c for c in claims if c["about"] == "me" and c["text"] in body]
    return {"subject": tu.short(subject, 100), "body": body, "claims": me_claims + art_claims + them_claims,
            "hook": hook, "template_id": template}


def _critic(doc: PromptDoc) -> dict:
    task = doc.kv("TASK")
    draft = "\n".join(b.text for b in doc.blocks_in("DRAFT"))
    subject, _, body = draft.partition("\n")
    subject = subject.removeprefix("subject:").strip()
    res = tu.draft_rubric(subject, body.strip(), company=task.get("company"), artifact_url=task.get("artifact_url"),
                          max_words=int(re.sub(r"\D", "", task.get("max_words", "")) or 140),
                          kind=task.get("kind", "initial"))
    return {k: res[k] for k in ("score", "notes", "company_specific", "one_ask", "no_cliches", "links_artifact")}


def _check(doc: PromptDoc) -> dict:
    facts: dict[int, str] = {}
    for line in doc.lines("CLAIMS"):
        m = re.match(r"^\[(\d+)\]\s*fact\s+[^:]+:\s*(.*)$", line)
        if m:
            facts[int(m.group(1))] = m.group(2)
    results = []
    for b in doc.blocks_in("CLAIMS"):
        m = re.match(r"claim (\d+)", b.source or "")
        if not m:
            continue
        i = int(m.group(1))
        corpus = facts.get(i, "")
        score = tu.support_score(b.text, corpus)
        bad = sorted(tu.unsupported_numbers(b.text, corpus))
        ok = bool(corpus) and score >= 0.6 and not bad
        reason = ("supported by the cited fact" if ok else f"numbers not in the fact: {', '.join(bad)}" if bad
                  else f"only {score:.0%} of the claim's terms appear in the cited fact")
        results.append({"index": i, "supported": ok, "reason": reason})
    return {"results": results}


_LABEL_RULES = [
    ("auto_reply", re.compile(
        r"out of (?:the )?office|auto(?:matic)?[- ]?reply|on (?:annual |parental )?leave|limited access to (?:my )?email"
        r"|away from (?:my )?(?:desk|email)|will (?:respond|reply) (?:when|once|upon) i(?:'m| am)", re.I)),
    ("rejection", re.compile(
        r"unfortunately|not (?:be )?moving forward|decided to (?:go|move) (?:forward )?with other|not a (?:good )?fit"
        r"|position has been filled|no longer (?:hiring|considering)|regret to|won'?t be (?:able to )?(?:move|proceed)",
        re.I)),
    # Case-sensitive name after "talk to", so "reach out to me" is not a referral.
    ("referral", re.compile(
        r"(?i:reach out|talk|speak|connect)\s+(?i:to|with)\s+[A-Z][a-z]+|(?i:loop(?:ing)? in\b|\bcc'?(?:ing|ed)\b"
        r"|introduc(?:e|ing)\b|best person (?:to|for)|forward(?:ed|ing)? (?:this|your))")),
    ("not_now", re.compile(
        r"not (?:right )?now|no (?:open )?roles? (?:right now|at the moment|currently)|maybe (?:later|in a few)|revisit"
        r"|next quarter|in a few months|keep (?:you|your (?:details|resume|cv)) on file|timing isn'?t right"
        r"|hiring freeze", re.I)),
    ("interested", re.compile(
        r"(?:would|'d) (?:love|like|be happy|be glad) to (?:chat|talk|connect|meet|learn more)|let'?s (?:chat|talk|set up"
        r"|schedule|find a time)|schedule a (?:call|chat)|are you (?:free|available)|(?:send|share) (?:me )?(?:some )?"
        r"(?:times|availability)|calendly|interested|sounds (?:great|interesting|good)|book a time"
        r"|(?:could|can|would) (?:you|we) (?:do|have|set up|schedule|jump on|hop on|book) a\b[^.?!]{0,25}"
        r"\b(?:call|chat|meeting)|\bworks? for (?:us|me)\b", re.I)),
]


def _classify(doc: PromptDoc) -> dict:
    raw = "\n".join(b.text for b in doc.blocks_in("EMAIL")) or doc.untrusted_text
    lines = [ln for ln in raw.splitlines() if not re.match(r"^\s*(from|to|subject|date):", ln, re.I)]
    kept = [s for s in tu.sentences("\n".join(lines)) if not looks_like_injection(s)]
    text = " ".join(kept)
    label = next((lab for lab, rx in _LABEL_RULES if rx.search(text)), "other")
    name = None
    m = re.search(r"(?:reach out to|talk to|speak (?:to|with)|connect with|introduce you to|loop(?:ing)? in|cc'?(?:ing|ed)?)"
                  r"\s+([A-Z][a-z]+(?: [A-Z][a-z]+)?)", text)
    if m:
        name = m.group(1)
    found = tu.emails(text)
    return {"label": label, "confidence": 0.85 if label != "other" else 0.4,
            "summary": tu.short(kept[0] if kept else "No readable text.", 200),
            "referral_name": name if label == "referral" else None,
            "referral_email": (found[0] if found else None) if label == "referral" else None}


_GENERATORS = {"research": _research, "ideas": _ideas, "write": _write, "critic": _critic, "check": _check,
               "classify_reply": _classify}


# ------------------------------------------------------------------------------------------------- conformance
def _synth_string(name: str, doc: PromptDoc) -> str:
    n = name.split("#")[0].lower()
    if any(w in n for w in ("url", "link", "source")):
        src = doc.sources()
        return src[0][0] if src else (tu.urls(doc.trusted) or ["https://example.com"])[0]
    if "email" in n:
        return ""
    if "fact" in n:
        facts = doc.facts()
        return facts[0]["id"] if facts else ""
    if "date" in n:
        return date.today().isoformat()
    if n in ("company", "company_name") or n == "name":
        return doc.company or "Unknown"
    if any(w in n for w in ("label", "category", "status", "kind", "type")):
        return "other"
    if n.rstrip("s") in ("reason", "note", "highlight", "concern"):
        skills = tu.find_skills(doc.untrusted_text) or tu.find_skills(doc.trusted)
        i = int(name.split("#")[1]) if "#" in name and name.split("#")[1].isdigit() else 0
        if skills:
            return f"mentions {skills[i % len(skills)]}"
    sents = _usable(doc.trusted) or _usable(doc.untrusted_text)
    if not sents:
        lines = [ln.strip() for ln in (doc.untrusted_text + "\n" + doc.trusted).splitlines() if ln.strip()]
        sents = [tu.short(lines[0], 120)] if lines else []
    if any(w in n for w in ("title", "subject", "headline")):
        return tu.short(f"{doc.company}: {sents[0]}" if sents and doc.company else (sents[0] if sents else "Untitled"), 80)
    return tu.short(sents[0], 200) if sents else "n/a"


def _synth_number(name: str, doc: PromptDoc, schema: dict) -> float:
    lo = schema.get("minimum", schema.get("exclusiveMinimum"))
    hi = schema.get("maximum", schema.get("exclusiveMaximum"))
    n = name.lower()
    if any(w in n for w in ("score", "confidence", "probability", "fit", "match", "relevance")):
        overlap = tu.support_score(doc.untrusted_text[:4000], doc.trusted) if doc.untrusted_text else 0.5
        r = min(1.0, 0.3 + 0.7 * overlap)
        lo = 0.0 if lo is None else lo
        hi = (100.0 if "100" in json.dumps(schema) else 1.0) if hi is None else hi
        return lo + r * (hi - lo)
    if "hour" in n or "effort" in n:
        return 3.0
    if lo is not None and hi is not None:
        return (lo + hi) / 2
    return float(lo if lo is not None else 1 if any(w in n for w in ("count", "number", "index")) else 0)


_POSITIVE_BOOLS = ("ok", "supported", "valid", "company_specific", "one_ask", "no_cliches", "links_artifact",
                   "relevant", "eligible", "remote")


def _pick_enum(options: list, doc: PromptDoc) -> Any:
    low = (doc.trusted + "\n" + doc.untrusted_text).lower()
    best, best_n = None, 0
    for opt in options:
        if not isinstance(opt, str):
            continue
        n = len(re.findall(rf"(?<![a-z0-9]){re.escape(opt.lower().replace('_', ' '))}(?![a-z0-9])", low))
        n += len(re.findall(rf"(?<![a-z0-9]){re.escape(opt.lower())}(?![a-z0-9])", low)) if "_" in opt else 0
        if n > best_n:
            best, best_n = opt, n
    if best is not None:
        return best
    for neutral in ("unknown", "other", "unclear"):
        if neutral in options:
            return neutral
    return options[0]


def conform(schema: dict | None, value: Any, doc: PromptDoc, name: str = "") -> Any:
    """Return a value valid for `schema`, keeping `value` wherever it is already valid."""
    if not isinstance(schema, dict) or not schema:
        return value
    branches = schema.get("anyOf") or schema.get("oneOf")
    if branches:
        for b in branches:
            if not validate(b, value):
                return value
        return conform(branches[0], value, doc, name)
    types = _types(schema)
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        if value in schema["enum"]:
            return value
        if isinstance(value, str):
            for opt in schema["enum"]:
                if isinstance(opt, str) and opt.lower() == value.lower():
                    return opt
        return _pick_enum(list(schema["enum"]), doc)
    if value is None and "null" in types:
        return None
    t = next((x for x in types if x != "null"), None) or ("object" if "properties" in schema else
                                                         "array" if "items" in schema else "string")
    if t == "object":
        props = schema.get("properties") or {}
        src = value if isinstance(value, dict) else {}
        required = set(schema.get("required") or props.keys())
        out = {k: conform(sub, src.get(k), doc, k) for k, sub in props.items() if k in src or k in required}
        if schema.get("additionalProperties", True) is not False:
            out.update({k: v for k, v in src.items() if k not in props})
        return out
    if t == "array":
        items = schema.get("items") or {}
        src = value if isinstance(value, list) else []
        out = [conform(items, v, doc, name) for v in src]
        i = 0
        while len(out) < int(schema.get("minItems", 0)):
            out.append(conform(items, None, doc, f"{name}#{i}"))
            i += 1
        if "maxItems" in schema:
            out = out[: int(schema["maxItems"])]
        return out
    if t == "string":
        s = value if isinstance(value, str) else _synth_string(name, doc)
        if "maxLength" in schema and len(s) > schema["maxLength"]:
            s = tu.short(s, int(schema["maxLength"]))[: int(schema["maxLength"])]
        if "minLength" in schema and len(s) < schema["minLength"]:
            s = s + "." * (int(schema["minLength"]) - len(s))
        return s
    if t in ("number", "integer"):
        v = value if isinstance(value, (int, float)) and not isinstance(value, bool) else _synth_number(name, doc, schema)
        if "minimum" in schema:
            v = max(v, schema["minimum"])
        if "maximum" in schema:
            v = min(v, schema["maximum"])
        if "exclusiveMinimum" in schema and v <= schema["exclusiveMinimum"]:
            v = schema["exclusiveMinimum"] + (1 if t == "integer" else 1e-6)
        if "exclusiveMaximum" in schema and v >= schema["exclusiveMaximum"]:
            v = schema["exclusiveMaximum"] - (1 if t == "integer" else 1e-6)
        return int(round(v)) if t == "integer" else round(float(v), 4)
    if t == "boolean":
        if isinstance(value, bool):
            return value
        return any(w == name.lower() or name.lower().startswith(w) for w in _POSITIVE_BOOLS)
    if t == "null":
        return None
    return value


class FakeProvider:
    """Deterministic offline provider: same prompt, same output; zero cost."""
    name = "fake"

    def __init__(self, model: str = "fake-1"):
        self.model = model

    def complete(self, *, system: str, prompt: str, schema: dict | None, max_tokens: int, task: str) -> Completion:
        doc = PromptDoc(prompt)
        gen = _GENERATORS.get(task)
        hint = gen(doc) if gen else {}
        if schema:
            data = conform(schema, hint, doc)
            if validate(schema, data):
                data = conform(schema, None, doc)
            text = json.dumps(data, ensure_ascii=False)
        else:
            sents = _usable(doc.trusted)
            text = hint.get("text") if isinstance(hint, dict) and hint.get("text") else (
                "Summary: " + (sents[0] if sents else "no content."))
        return Completion(text=text, model=self.model, input_tokens=estimate_tokens(system) + estimate_tokens(prompt),
                          output_tokens=estimate_tokens(text), stop_reason="end_turn")
