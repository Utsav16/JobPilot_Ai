"""Retrieval over the owner's facts, briefs and company pages (CONTRACTS §4).

    rag.ingest_profile(store, settings)            # profile/facts.yaml + profile/*.md|txt|html -> documents/chunks
    rag.ingest_document(store, settings, kind=..., title=..., content=...)   # returns the document id
    rag.search(store, settings, "evals for logistics agents", k=8, kinds=["fact_sheet"])

Documents are unique on (kind, title), so re-ingesting the same title updates in place. Chunks are re-embedded
only when the content hash or the embedder changes. Search embeds the query and calls the hybrid SQL function
`match_chunks` (vector + full text, reciprocal rank fusion); LocalStore implements the same function in Python.
"""
from __future__ import annotations

import hashlib
import logging
import re
from typing import Any

from ..ai.support import first
from ..ai.textutil import content_tokens, iter_unique
from .chunking import chunk_text
from .embed import Embedder, GeminiEmbedder, HashEmbedder, get_embedder
from .html import html_to_text, parse_html
from .profile import Fact, Profile, ProfileMissing, load_profile, parse_profile

log = logging.getLogger(__name__)

FACT_KINDS = ["fact_sheet", "project", "story"]
_PROFILE_KINDS = ["fact_sheet", "project", "story", "resume", "study"]


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def ingest_document(store: Any, settings: Any, *, kind: str, title: str, content: str, company_id: int | None = None,
                    source_url: str | None = None, meta: dict | None = None) -> int:
    """Store a document and its embedded chunks; returns the document id.

    Embedding happens before stored chunks are replaced, so a failure (network, budget) leaves the previous version
    searchable and the next run retries (its hash no longer matches).
    """
    content = (content or "").strip()
    meta = dict(meta or {})
    digest = content_hash(content)
    embedder = get_embedder(settings, store)
    existing = first(store.select("documents", {"kind": kind, "title": title}, limit=1))
    if existing and existing.get("content_hash") == digest:
        chunk = first(store.select("chunks", {"document_id": existing["id"]}, limit=1))
        if not content or (chunk and chunk.get("embed_model") == embedder.name):
            changes = {k: v for k, v in (("company_id", company_id), ("source_url", source_url), ("meta", meta))
                       if existing.get(k) != v}
            if changes:
                store.update("documents", {"id": existing["id"]}, changes)
            return int(existing["id"])
    pieces = chunk_text(content)
    vectors = embedder.embed_documents(pieces, titles=[title] * len(pieces)) if pieces else []
    doc = store.upsert("documents", [{"kind": kind, "title": title, "content": content, "content_hash": digest,
                                      "company_id": company_id, "source_url": source_url, "meta": meta}])[0]
    store.delete("chunks", {"document_id": doc["id"]})
    if pieces:
        store.insert("chunks", [{"document_id": doc["id"], "ordinal": i, "content": p, "embedding": v,
                                 "embed_model": embedder.name} for i, (p, v) in enumerate(zip(pieces, vectors))])
    log.debug("ingested %s %r (%d chunks)", kind, title, len(pieces))
    return int(doc["id"])


def profile_documents(profile: Profile) -> list[dict]:
    """Documents for the profile: one per public fact/project/story, the whole sheet, and profile files."""
    usable = profile.usable()
    docs: list[dict] = []
    header = " · ".join(x for x in (profile.name, profile.headline, str(profile.person.get("location") or "")) if x)
    sheet = [header] + [f.document() for f in usable]
    docs.append({"kind": "fact_sheet", "title": "Fact sheet (all facts)", "content": "\n\n".join(sheet),
                 "meta": {"source": "profile", "fact_ids": [f.id for f in usable]}})
    kind_for = {"project": "project", "story": "story"}
    for f in usable:
        kind = kind_for.get(f.kind, "fact_sheet")
        docs.append({"kind": kind, "title": f"{f.kind} {f.id}", "content": f.document(),
                     "meta": {"source": "profile", "fact_id": f.id}})
    base = profile.path.parent if profile.path else None
    if base and base.is_dir():
        for path in sorted(base.iterdir()):
            if path.suffix.lower() not in (".md", ".txt", ".html", ".htm") or not path.is_file():
                continue
            raw = path.read_text(encoding="utf-8", errors="replace")
            text = html_to_text(raw) if path.suffix.lower() in (".html", ".htm") else raw
            kind = "resume" if re.search(r"resume|cv", path.stem, re.I) else "study"
            docs.append({"kind": kind, "title": f"file {path.name}", "content": text,
                         "meta": {"source": "profile", "file": path.name}})
    return docs


def ingest_profile(store: Any, settings: Any) -> int:
    """(Re)ingest profile/facts.yaml and profile files; removes documents of facts that no longer exist.

    Returns the number of profile documents now stored. Stale fact documents are deleted because retrieval must
    never surface a fact the owner removed (the truth rule).
    """
    profile = load_profile(settings)
    docs = profile_documents(profile)
    for d in docs:
        ingest_document(store, settings, kind=d["kind"], title=d["title"], content=d["content"], meta=d["meta"])
    keep = {(d["kind"], d["title"]) for d in docs}
    for doc in store.select("documents", {"kind": ("in", _PROFILE_KINDS)}):
        if (doc.get("meta") or {}).get("source") == "profile" and (doc["kind"], doc["title"]) not in keep:
            store.delete("chunks", {"document_id": doc["id"]})
            store.delete("documents", {"id": doc["id"]})
    return len(docs)


def _text_query(query: str, limit: int = 12) -> str:
    """Full-text side of the hybrid search as an OR query (websearch syntax), so long queries still match."""
    words = iter_unique(t for t in re.findall(r"[A-Za-z0-9][A-Za-z0-9+#\-]*", query)
                        if len(t) > 2 and content_tokens(t))
    return " or ".join(words[:limit])


def search(store: Any, settings: Any, query: str, *, k: int = 8, kinds: list[str] | None = None,
           company_id: int | None = None) -> list[dict]:
    """Hybrid search; returns [{chunk_id, document_id, kind, title, content, score}] best first."""
    q = " ".join((query or "").split())[:2000]
    if not q:
        return []
    vector = get_embedder(settings, store).embed_query(q)
    return store.rpc("match_chunks", {"query_embedding": vector, "query_text": _text_query(q), "match_count": k,
                                      "filter_kinds": kinds, "filter_company": company_id})


def search_facts(store: Any, settings: Any, query: str, *, k: int = 6) -> list[str]:
    """Fact ids (best first) whose documents match the query."""
    rows = search(store, settings, query, k=max(k * 2, 8), kinds=FACT_KINDS)
    ids = iter_unique(r["document_id"] for r in rows)
    docs = {d["id"]: d for d in store.select("documents", {"id": ("in", ids)})} if ids else {}
    out: list[str] = []
    for r in rows:
        fid = (docs.get(r["document_id"], {}).get("meta") or {}).get("fact_id")
        if fid and fid not in out:
            out.append(fid)
    return out[:k]


def rank_facts_lexically(profile: Profile, query: str, kinds: tuple[str, ...]) -> list[Fact]:
    """Offline fallback ranking: token overlap between the query and each fact (ties keep facts.yaml order)."""
    q = set(content_tokens(query))
    facts = profile.usable(kinds)
    scored = sorted(enumerate(facts), key=lambda x: (-len(q & set(content_tokens(x[1].corpus))), x[0]))
    return [f for _, f in scored]


def relevant_facts(store: Any, settings: Any, profile: Profile, query: str, *, k: int = 5,
                   kinds: tuple[str, ...] = ("fact", "project", "story")) -> list[Fact]:
    """Best facts for a query: RAG first (if the profile is ingested), topped up by lexical ranking."""
    chosen: list[Fact] = []
    try:
        for fid in search_facts(store, settings, query, k=k * 2):
            f = profile.get(fid)
            if f and f.public and f.kind in kinds and f not in chosen:
                chosen.append(f)
    except Exception as exc:  # retrieval is an optimisation; never block drafting on it
        log.warning("fact search failed, using lexical ranking: %s", exc)
    for f in rank_facts_lexically(profile, query, kinds):
        if len(chosen) >= k:
            break
        if f not in chosen:
            chosen.append(f)
    return chosen[:k]


__all__ = ["Embedder", "FACT_KINDS", "Fact", "GeminiEmbedder", "HashEmbedder", "Profile", "ProfileMissing",
           "chunk_text", "content_hash", "get_embedder", "html_to_text", "ingest_document", "ingest_profile",
           "load_profile", "parse_html", "parse_profile", "profile_documents", "rank_facts_lexically",
           "relevant_facts", "search", "search_facts"]
