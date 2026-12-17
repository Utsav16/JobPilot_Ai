"""Deterministic text helpers shared by the checkers, the fake LLM, resume and report.

Why lexical helpers at all when an LLM is available: the truth checks must not depend only on a model (a model can
be fooled by a prompt injection or simply be wrong). Token overlap plus "every number in a claim must appear in the
cited fact" catches the most common failure, an inflated or invented metric, without any model.
"""
from __future__ import annotations

import re
from typing import Iterable
from urllib.parse import urlsplit

STOPWORDS = frozenset("""
a an the and or but if then else of to in on at by for with from into onto over under about as is are was were be
been being am do does did doing have has had having i me my mine we us our ours you your yours he him his she her
they them their it its this that these those there here which who whom whose what when where why how all any both
each few more most other some such no nor not only own same so than too very can will just should would could
may might must shall also via per up down out off again further once s t d ll m o re ve y let lets get got make
made want like really happy glad love please thanks thank hi hello dear regards best cheers team
""".split())

_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9+#]*(?:[.\-][a-z0-9+#]+)*", re.I)
_SUFFIXES = ("ations", "ation", "ments", "ment", "ings", "ing", "edly", "ies", "ied", "ed", "es", "s", "ly")

NUMBER_WORDS = {
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5", "six": "6", "seven": "7", "eight": "8",
    "nine": "9", "ten": "10", "eleven": "11", "twelve": "12", "fifteen": "15", "twenty": "20", "thirty": "30",
    "forty": "40", "fifty": "50", "hundred": "100", "thousand": "1000", "million": "1000000", "dozen": "12",
}
_NUM_RE = re.compile(r"(?<![\w.])(\d+(?:,\d{3})*(?:\.\d+)?)")
_URL_RE = re.compile(r"https?://[^\s<>()\"'\]\[]+", re.I)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SENT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])|\n+")
_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['’\-][A-Za-z0-9]+)*")


def stem(word: str) -> str:
    """Crude suffix stripping; consistency on both sides of a comparison matters more than linguistics."""
    w = word.lower()
    if w.isdigit() or len(w) <= 4:
        return w
    for suf in _SUFFIXES:
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            base = w[: -len(suf)]
            if suf in ("ies", "ied"):
                base += "y"
            return base
    return w


def tokens(text: str | None) -> list[str]:
    """Lowercase word tokens (keeps things like 'text-to-sql', 'c++', 'node.js' together)."""
    return [t.lower().strip(".-") for t in _TOKEN_RE.findall(text or "") if t.strip(".-")]


def content_tokens(text: str | None) -> list[str]:
    """Stemmed tokens without stopwords; hyphenated compounds also contribute their parts."""
    out: list[str] = []
    for tok in tokens(text):
        parts = [tok] + ([p for p in tok.split("-") if p] if "-" in tok else [])
        for p in parts:
            if p in STOPWORDS or (len(p) < 2 and not p.isdigit()):
                continue
            out.append(stem(p))
    return out


def numbers(text: str | None) -> set[str]:
    """Numbers mentioned in text, normalised ('1,000' -> '1000', '07' -> '7', '2.50' -> '2.5', 'three' -> '3')."""
    found: set[str] = set()
    for raw in _NUM_RE.findall(text or ""):
        n = raw.replace(",", "")
        if "." in n:
            whole, frac = n.split(".", 1)
            whole = whole.lstrip("0") or "0"
            frac = frac.rstrip("0")
            n = f"{whole}.{frac}" if frac else whole
        else:
            n = n.lstrip("0") or "0"
        found.add(n)
    for tok in tokens(text):
        if tok in NUMBER_WORDS:
            found.add(NUMBER_WORDS[tok])
    return found


def support_score(claim: str, corpus: str) -> float:
    """Share of the claim's content tokens that also appear in the corpus (0..1)."""
    c = set(content_tokens(claim))
    if not c:
        return 1.0
    have = set(content_tokens(corpus))
    return len(c & have) / len(c)


def unsupported_numbers(claim: str, corpus: str) -> set[str]:
    """Numbers in the claim that the corpus does not contain: the classic invented-metric failure."""
    return numbers(claim) - numbers(corpus)


def overlap_terms(a: str, b: str, limit: int = 5) -> list[str]:
    """Shared content tokens (in order of appearance in `a`)."""
    bset = set(content_tokens(b))
    seen: list[str] = []
    for t in content_tokens(a):
        if t in bset and t not in seen and not t.isdigit():
            seen.append(t)
        if len(seen) >= limit:
            break
    return seen


def word_count(text: str | None) -> int:
    """Words as a reader counts them ('15-minute' and "I'd" are one word each)."""
    return len(_WORD_RE.findall(text or ""))


def sentences(text: str | None) -> list[str]:
    """Split prose into sentences/lines; good enough for checking claims in short emails."""
    parts = _SENT_RE.split((text or "").strip())
    return [p.strip() for p in parts if p and p.strip()]


def urls(text: str | None) -> list[str]:
    """http(s) URLs in text, without trailing punctuation."""
    out = []
    for u in _URL_RE.findall(text or ""):
        u = u.rstrip(".,;:!?)'\"")
        if u not in out:
            out.append(u)
    return out


def emails(text: str | None) -> list[str]:
    """Email addresses in text (lowercased, unique)."""
    out: list[str] = []
    for e in _EMAIL_RE.findall(text or ""):
        e = e.lower()
        if e not in out:
            out.append(e)
    return out


def url_key(url: str | None) -> str:
    """Comparison key for URLs: no scheme, no www., no fragment, no trailing slash."""
    if not url:
        return ""
    p = urlsplit(url.strip())
    host = (p.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    port = f":{p.port}" if p.port and p.port not in (80, 443) else ""
    path = p.path or "/"
    if len(path) > 1:
        path = path.rstrip("/")
    query = f"?{p.query}" if p.query else ""
    return f"{host}{port}{path}{query}"


def site_key(host_or_url: str | None) -> str:
    """Registrable-domain approximation ('docs.acme.co.in' -> 'acme.co.in', 'blog.acme.com' -> 'acme.com')."""
    if not host_or_url:
        return ""
    host = urlsplit(host_or_url).hostname if "://" in host_or_url else host_or_url
    labels = [x for x in (host or "").lower().split(".") if x]
    if labels and labels[0] == "www":
        labels = labels[1:]
    if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in {"co", "com", "org", "net", "ac", "gov", "edu"}:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def short(text: str | None, n: int) -> str:
    """Trim at a word boundary to at most n characters (adds an ellipsis when trimmed)."""
    t = " ".join((text or "").split())
    if len(t) <= n:
        return t
    cut = t[: n - 1].rsplit(" ", 1)[0].rstrip(",;:-")
    return cut + "…"


def lower_first(text: str) -> str:
    """'Built an LLM' -> 'built an LLM' (keeps acronyms like 'LLM' or 'ETL' intact)."""
    if not text:
        return text
    first_word = text.split(" ", 1)[0]
    if first_word.isupper() and len(first_word) > 1:
        return text
    return text[0].lower() + text[1:]


# ----------------------------------------------------------------------------------------------- outreach heuristics
CLICHES = (
    "hope this email finds you well", "hope this finds you well", "hope you're doing well", "hope you are doing well",
    "i am writing to", "i'm writing to", "passionate about", "synergy", "rockstar", "ninja", "guru",
    "thought leader", "game-changer", "game changer", "cutting-edge", "cutting edge", "touch base", "circle back",
    "to whom it may concern", "dear sir", "dear hiring manager", "i came across your", "leverage my skills",
    "results-driven", "go-getter", "hit the ground running", "think outside the box", "best-in-class",
    "world-class", "pick your brain", "quick question", "i would be a great fit", "perfect fit",
)
ASK_PHRASES = (
    "would you be open", "would you be up for", "could we", "can we", "open to a", "happy to chat",
    "would you be comfortable", "would it be okay", "would a short call", "do any of these work", "worth a chat",
    "could you point me", "would you mind",
)


def find_cliches(text: str | None) -> list[str]:
    """Clichés present in the text (case-insensitive)."""
    low = (text or "").lower().replace("’", "'")
    return [c for c in CLICHES if c in low]


def count_asks(text: str | None) -> int:
    """Number of distinct asks: question sentences, or ask phrases when there are no questions."""
    sents = sentences(text)
    questions = [s for s in sents if s.rstrip().endswith("?")]
    if questions:
        return len(questions)
    low = (text or "").lower()
    return sum(1 for p in ASK_PHRASES if p in low)


# Kinds whose message must contain exactly one ask; the others (close-outs, thank-yous) may have none.
ASK_REQUIRED_KINDS = ("initial", "followup1")


def draft_rubric(subject: str, body: str, *, company: str | None, artifact_url: str | None, max_words: int,
                 kind: str = "initial") -> dict:
    """Deterministic rubric (0-5): company-specific, one clear ask, no clichés, links the artifact, length.

    Used as a floor under the LLM critic (final score = min of both) so a lenient or manipulated critic cannot
    pass a generic, cliché-filled or overlong draft.
    """
    text = f"{subject}\n{body}"
    notes: list[str] = []
    company_specific = bool(company) and company.lower() in text.lower()
    if not company_specific:
        notes.append("does not mention the company by name")
    asks = count_asks(body)
    one_ask = asks == 1 if kind in ASK_REQUIRED_KINDS else asks <= 1
    if not one_ask:
        notes.append(f"needs exactly one clear ask (found {asks})" if kind in ASK_REQUIRED_KINDS
                     else f"too many asks ({asks})")
    cliches = find_cliches(text)
    if cliches:
        notes.append("clichés: " + ", ".join(cliches))
    links_artifact = True
    if artifact_url and kind in ("initial", "followup1"):
        links_artifact = url_key(artifact_url) in {url_key(u) for u in urls(body)}
        if not links_artifact:
            notes.append("does not link the artifact")
    words = word_count(body)
    within = words <= max_words
    if not within:
        notes.append(f"too long: {words} words (limit {max_words})")
    score = 5.0 - sum(not ok for ok in (company_specific, one_ask, not cliches, links_artifact, within))
    return {"score": max(score, 0.0), "notes": notes, "company_specific": company_specific, "one_ask": one_ask,
            "no_cliches": not cliches, "links_artifact": links_artifact, "within_length": within, "words": words}


# ------------------------------------------------------------------------------------------------- skill vocabulary
# canonical skill -> regex alternatives (matched on lowercased text with word boundaries).
SKILLS: dict[str, str] = {
    "python": r"python", "typescript": r"typescript", "javascript": r"javascript", "java": r"java(?!script)",
    "go": r"golang|go \(golang\)", "rust": r"rust", "c++": r"c\+\+", "sql": r"sql", "postgres": r"postgres(?:ql)?",
    "mysql": r"mysql", "snowflake": r"snowflake", "bigquery": r"bigquery", "dbt": r"dbt", "airflow": r"airflow",
    "spark": r"spark|pyspark", "kafka": r"kafka", "pandas": r"pandas", "numpy": r"numpy", "pytorch": r"pytorch",
    "tensorflow": r"tensorflow", "jax": r"jax", "hugging face": r"hugging ?face|transformers library",
    "langchain": r"langchain", "llamaindex": r"llama ?index", "llm": r"llms?|large language models?",
    "rag": r"rag|retrieval[- ]augmented", "evals": r"evals?|evaluations?|evaluation harness",
    "prompt engineering": r"prompt engineering|prompting", "fine-tuning": r"fine[- ]?tun(?:e|ing)",
    "lora": r"lora|qlora", "rlhf": r"rlhf|rlaif|reinforcement learning", "grpo": r"grpo",
    "agents": r"agents?|agentic", "tool use": r"tool use|function calling|tool calling",
    "vector database": r"vector (?:db|database|store)s?|pinecone|weaviate|pgvector|qdrant|milvus",
    "embeddings": r"embeddings?", "text-to-sql": r"text[- ]to[- ]sql|nl2sql", "nlp": r"nlp|natural language processing",
    "computer vision": r"computer vision", "mlops": r"mlops|model deployment|model serving",
    "docker": r"docker|containers?", "kubernetes": r"kubernetes|k8s", "terraform": r"terraform",
    "aws": r"aws|amazon web services", "gcp": r"gcp|google cloud", "azure": r"azure", "ci/cd": r"ci/cd|ci cd",
    "github actions": r"github actions", "fastapi": r"fastapi", "django": r"django", "flask": r"flask",
    "react": r"react", "next.js": r"next\.?js", "node.js": r"node\.?js", "apis": r"(?:rest(?:ful)? )?apis?",
    "graphql": r"graphql", "etl": r"etl|elt|data pipelines?", "data modeling": r"data model(?:l)?ing",
    "dashboards": r"dashboards?|bi tools?", "tableau": r"tableau", "power bi": r"power ?bi", "looker": r"looker",
    "statistics": r"statistics|statistical", "a/b testing": r"a/b test(?:ing|s)?|experimentation",
    "forecasting": r"forecast(?:ing|s)?", "optimization": r"optimi[sz]ation|operations research",
    "supply chain": r"supply chain", "logistics": r"logistics|freight|shipping", "fintech": r"fintech|payments",
    "customer-facing": r"customer[- ]facing|client[- ]facing|work(?:ing)? (?:directly )?with customers",
    "pre-sales": r"pre[- ]?sales|solutions? engineer(?:ing)?", "stakeholder management": r"stakeholders?",
    "technical writing": r"technical writing|documentation", "linux": r"linux", "git": r"git(?!hub)",
    "security": r"security|soc ?2", "observability": r"observability|opentelemetry|monitoring",
    "redis": r"redis", "mongodb": r"mongo(?:db)?", "elasticsearch": r"elasticsearch|opensearch",
    "distributed systems": r"distributed systems", "mcp": r"mcp|model context protocol",
}
_SKILL_RES = {k: re.compile(rf"(?<![a-z0-9])(?:{v})(?![a-z0-9])", re.I) for k, v in SKILLS.items()}


def find_skills(text: str | None) -> list[str]:
    """Canonical skills mentioned in text, in order of first mention."""
    low = (text or "").lower()
    hits = []
    for name, rx in _SKILL_RES.items():
        m = rx.search(low)
        if m:
            hits.append((m.start(), name))
    return [name for _, name in sorted(hits)]


def has_skill(text: str | None, skill: str) -> bool:
    """True if the canonical skill (or one of its aliases) appears in text."""
    rx = _SKILL_RES.get(skill)
    if rx is None:
        return skill.lower() in (text or "").lower()
    return bool(rx.search((text or "").lower()))


_REQ_HEAD = re.compile(r"(requirements?|qualifications?|what you('ll)? (bring|need)|you (have|bring|are)|"
                       r"must[- ]haves?|nice[- ]to[- ]haves?|about you|skills)", re.I)


def requirement_lines(description: str | None, limit: int = 20) -> list[str]:
    """Bullet lines under requirement-like headings of a job description."""
    out: list[str] = []
    active = False
    for raw in (description or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        bare = re.sub(r"^(?:[-*•·]|\d{1,2}[.)])\s*", "", line).strip()
        if len(bare) < 60 and _REQ_HEAD.search(bare) and not raw.lstrip().startswith(("-", "*", "•")):
            active = True
            continue
        if active and raw.lstrip()[:1] in "-*•·" and len(bare) > 3:
            out.append(bare)
        elif active and len(bare) < 60 and bare.endswith(":"):
            active = bool(_REQ_HEAD.search(bare))
        if len(out) >= limit:
            break
    return out


def iter_unique(items: Iterable[str]) -> list[str]:
    """Order-preserving de-duplication."""
    seen: list[str] = []
    for i in items:
        if i not in seen:
            seen.append(i)
    return seen
