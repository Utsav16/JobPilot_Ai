"""Skills overlap between a job description and the owner's profile.

Both sides are mapped onto the same technical taxonomy (adapted from the market analysis), so "LLM apps" in the
profile meets "large language models" in a JD. Soft skills (communication, ambiguity ...) are left out on purpose:
every JD asks for them and they would make every overlap look the same.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..collect.text import strip_boilerplate
from .profile import ProfileSummary

_TAXONOMY: dict[str, tuple[str, str]] = {
    "python": ("Python", r"\bpython(ic)?\b"),
    "ts_js": ("TypeScript/JavaScript", r"\b(typescript|javascript|node\.?js|nodejs)\b"),
    "sql": ("SQL", r"\b(sql|postgres(ql)?|mysql|t-sql|pl/sql|sqlite)\b"),
    "react_frontend": ("React/frontend", r"\breact(\.js|js| native)?\b|\b(next\.?js|vue(\.js)?|angular|svelte|"
                                         r"front[- ]?end|tailwind)\b"),
    "go_java_rust": ("Go/Java/Rust", r"\b(golang|rust|java)\b"),
    "cloud": ("Cloud (AWS/GCP/Azure)", r"\baws\b|amazon web services|\bgcp\b|google cloud|\bazure\b|\bsagemaker\b|"
                                       r"\bbedrock\b|\bvertex( ai)?\b|\bbigquery\b"),
    "kubernetes": ("Kubernetes", r"\bkubernetes\b|\bk8s\b|\beks\b|\bgke\b|\bhelm\b"),
    "docker": ("Docker/containers", r"\bdocker\b|\bcontaineri[sz]\w*"),
    "llms": ("LLMs", r"\bllms?\b|large language models?|foundation models?|frontier models?|\bgpt[- ]?\d|"
                     r"generative ai|\bgen[- ]?ai\b|\bllm[- ]\w+"),
    "prompting": ("Prompt engineering", r"\bprompt(s|ing)?\b|\bcontext engineering\b"),
    "rag": ("RAG / retrieval", r"\brag\b|retrieval[- ]augmented|\bretrieval\b"),
    "vectors": ("Embeddings / vector DBs", r"\bembeddings?\b|vector (db|dbs|databases?|stores?|search)\b|"
                                           r"\b(pinecone|weaviate|qdrant|milvus|chroma(db)?|pgvector|faiss)\b|"
                                           r"semantic search|hybrid search"),
    "agents": ("Agents", r"\bagentic\b|\bai[- ]agents?\b|\bllm[- ]agents?\b|\bmulti[- ]?agents?\b|"
                         r"\bagents?\s+(frameworks?|workflows?|systems?|platforms?|sdks?|orchestration)\b|"
                         r"\b(build|building|deploy|deploying|ship|shipping)\s+(\w+\s+){0,2}?agents?\b"),
    "tool_use": ("Tool use / function calling", r"\btool[- ]?(use|calling|calls?)\b|\bfunction[- ]calling\b"),
    "mcp": ("MCP", r"\bmcps?\b|model context protocol"),
    "evals": ("Evals", r"\bevals?\b|\b(model|llm|ai|agent|offline|online|automated|human)\s+evaluations?\b|"
                       r"\bevaluation\s+(frameworks?|pipelines?|harness(es)?|suites?|sets?|datasets?|metrics?)\b|"
                       r"\bllm[- ]as[- ]a?[- ]?judge\b|\bgolden (datasets?|sets?)\b"),
    "fine_tuning": ("Fine-tuning", r"\bfine[- ]?tun(e|es|ed|ing)\b|\bsft\b|\bq?lora\b|\bpeft\b|\bpost[- ]?training\b"),
    "rl": ("RL / RLHF", r"\brlhf\b|\breinforcement learning\b|\bdpo\b|\bgrpo\b|\bppo\b|\breward model(s|ing)?\b"),
    "pytorch": ("PyTorch / TF / JAX", r"\bpytorch\b|\btensorflow\b|\bjax\b|\bkeras\b"),
    "data_pipelines": ("Data pipelines / ETL", r"\bdata pipelines?\b|\betl\b|\belt\b|\bdata engineering\b|"
                                               r"\bkafka\b|\bdata warehous\w*|\bsnowflake\b|\bdbt\b|\bairflow\b|"
                                               r"\bspark\b|\bpandas\b"),
    "apis": ("APIs / integrations", r"\b(rest(ful)?|graphql|grpc)\b|\bapis?\b|\bwebhooks?\b|\bfastapi\b|"
                                    r"\bmicroservices?\b"),
    "ml": ("ML fundamentals", r"\bmachine learning\b|\bdeep learning\b|\bnlp\b|\bnatural language processing\b|"
                              r"\bcomputer vision\b|\bstatistic(s|al)\b"),
    "analytics": ("Analytics / dashboards", r"\banalytics\b|\bdashboards?\b|\btableau\b|\blooker\b|\bpower ?bi\b"),
    "observability": ("Observability", r"\bobservability\b|\bmonitoring\b|\btracing\b|\btelemetry\b"),
}
_COMPILED = {k: (label, re.compile(rx, re.I)) for k, (label, rx) in _TAXONOMY.items()}
LABELS = {k: label for k, (label, _) in _TAXONOMY.items()}

# Profile wording that the JD-oriented patterns above would miss.
_PROFILE_ALIASES = {
    "agents": "agents", "agent": "agents", "llm": "llms", "llm apps": "llms", "text-to-sql": "sql", "etl": "data_pipelines",
    "pipelines": "data_pipelines", "dashboards": "analytics", "react": "react_frontend", "grpo": "rl", "rl": "rl",
    "lora": "fine_tuning", "evals": "evals", "rag": "rag", "fastapi": "apis", "supabase": "sql", "postgres": "sql",
    "snowflake": "data_pipelines", "pandas": "data_pipelines", "pytorch": "pytorch", "docker": "docker",
    "anomaly-detection": "ml", "github actions": "docker",
}


@dataclass(frozen=True)
class SkillOverlap:
    score: float                 # 0..1 (0.5 when the job names no technical skills or the profile is missing)
    matched: tuple[str, ...]     # taxonomy keys found on both sides
    missing: tuple[str, ...]     # asked by the job, absent from the profile
    literal: tuple[str, ...]     # profile terms that appear verbatim in the JD ("FastAPI", "Snowflake")


def job_skills(text: str) -> set[str]:
    """Taxonomy keys mentioned in a job description (boilerplate removed)."""
    cleaned = strip_boilerplate(text or "")
    return {k for k, (_, rx) in _COMPILED.items() if rx.search(cleaned)}


def owner_skills(profile: ProfileSummary) -> set[str]:
    """Taxonomy keys the profile supports (skills, tags and what the fact texts say was built)."""
    keys = {_PROFILE_ALIASES[t.lower()] for t in profile.terms if t.lower() in _PROFILE_ALIASES}
    blob = " ; ".join(profile.terms + profile.texts)
    keys |= {k for k, (_, rx) in _COMPILED.items() if rx.search(blob)}
    return keys


def overlap(description: str, profile: ProfileSummary) -> SkillOverlap:
    if not profile.found:
        return SkillOverlap(0.5, (), (), ())
    asked = job_skills(description)
    have = owner_skills(profile)
    literal = tuple(t for t in profile.skills
                    if len(t) > 2 and re.search(r"(?<!\w)" + re.escape(t) + r"(?!\w)", description or "", re.I))
    if not asked:
        return SkillOverlap(0.5, (), (), literal)
    matched = tuple(sorted(asked & have))
    missing = tuple(sorted(asked - have))
    return SkillOverlap(len(matched) / len(asked), matched, missing, literal)
