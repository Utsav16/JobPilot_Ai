"""Embedders: `hash` (offline, deterministic) and `gemini` (batchEmbedContents, 768 dimensions).

Gemini details (aistudio.google.com/docs/embeddings, 16 Dec 2026):
- gemini-embedding-001 takes `taskType` (RETRIEVAL_DOCUMENT / RETRIEVAL_QUERY, plus `title` for documents) and must
  be L2-normalised by the caller for any dimension other than 3072.
- gemini-embedding-2 rejects `task_type`; it uses prompt prefixes ("task: search result | query: …",
  "title: … | text: …") and normalises truncated dimensions itself.
We always normalise (harmless when already unit length). Each request batch writes one `ai_runs` row (task "embed")
and respects the daily LLM budget, so embedding a large profile cannot silently overspend.
"""
from __future__ import annotations

import hashlib
import math
import time
from collections import Counter
from typing import Any, Protocol

import httpx

from ..ai import pricing
from ..ai.budget import check_budget, log_run
from ..ai.textutil import content_tokens
from ..ai.types import BudgetExceeded
from ..schema import EMBED_DIM

GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"
BATCH = 100
_sleep = time.sleep


class Embedder(Protocol):
    name: str      # stored in chunks.embed_model; a change triggers re-embedding
    dim: int

    def embed_documents(self, texts: list[str], titles: list[str] | None = None) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


def _normalise(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(x * x for x in vec))
    if norm == 0:
        return vec
    return [x / norm for x in vec]


def _h(feature: str) -> int:
    return int.from_bytes(hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest(), "big")


class HashEmbedder:
    """Feature hashing of stemmed words, word bigrams and character 4-grams into 768 signed buckets.

    Deterministic across processes (blake2b, not Python's salted hash), needs no network, and similar wording gives
    similar vectors — enough for tests, the offline demo and small personal corpora.
    """

    def __init__(self, dim: int = EMBED_DIM):
        self.dim = dim
        self.name = f"hash-v1-{dim}"

    def _embed(self, text: str) -> list[float]:
        toks = content_tokens(text)
        feats: Counter[str] = Counter()
        for t in toks:
            feats["w:" + t] += 1
        for a, b in zip(toks, toks[1:]):
            feats[f"b:{a}_{b}"] += 1
        for t in toks:
            if len(t) >= 5:
                for i in range(len(t) - 3):
                    feats["c:" + t[i:i + 4]] += 1
        weights = {"w": 1.0, "b": 0.5, "c": 0.25}
        vec = [0.0] * self.dim
        for feat, count in feats.items():
            h = _h(feat)
            sign = 1.0 if (h >> 63) & 1 else -1.0
            vec[h % self.dim] += sign * weights[feat[0]] * (1.0 + math.log(count))
        if not any(vec):
            vec[_h("empty") % self.dim] = 1.0
        return [round(x, 6) for x in _normalise(vec)]

    def embed_documents(self, texts: list[str], titles: list[str] | None = None) -> list[list[float]]:
        return [self._embed(f"{titles[i]}\n{t}" if titles and titles[i] else t) for i, t in enumerate(texts)]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


class GeminiEmbedder:
    """Gemini text embeddings at `settings.embed.dim` (768) dimensions."""

    def __init__(self, settings: Any, store: Any = None, *, http: httpx.Client | None = None):
        self.settings = settings
        self.store = store
        self.model = settings.embed.model
        self.dim = int(settings.embed.dim)
        self.name = f"{self.model}@{self.dim}"
        self.http = http

    def _request_item(self, text: str, task: str, title: str | None) -> dict:
        item: dict[str, Any] = {"model": f"models/{self.model}", "output_dimensionality": self.dim}
        if self.model.startswith("gemini-embedding-2"):
            if task == "RETRIEVAL_QUERY":
                text = f"task: search result | query: {text}"
            else:
                text = f"title: {title or 'none'} | text: {text}"
        else:
            item["taskType"] = task
            if title and task == "RETRIEVAL_DOCUMENT":
                item["title"] = title
        item["content"] = {"parts": [{"text": text}]}
        return item

    def request_body(self, texts: list[str], task: str, titles: list[str] | None = None) -> dict:
        return {"requests": [self._request_item(t, task, titles[i] if titles else None) for i, t in enumerate(texts)]}

    def _post(self, body: dict) -> dict:
        key = self.settings.gemini_api_key
        if not key:
            raise RuntimeError("GEMINI_API_KEY is not set (or use embed.provider: hash)")
        client = self.http or httpx.Client(timeout=60.0)
        url = f"{GEMINI_BASE}/models/{self.model}:batchEmbedContents"
        last = ""
        try:
            for attempt in range(3):
                try:
                    resp = client.post(url, json=body, headers={"x-goog-api-key": key})
                except httpx.HTTPError as exc:
                    last = f"network error: {type(exc).__name__}"
                else:
                    if resp.status_code == 200:
                        return resp.json()
                    last = f"HTTP {resp.status_code}"
                    if resp.status_code not in (408, 429, 500, 502, 503, 504):
                        break
                _sleep(1.0 + 2 * attempt)
        finally:
            if self.http is None:
                client.close()
        raise RuntimeError(f"gemini embeddings failed: {last}")

    def _embed(self, texts: list[str], task: str, titles: list[str] | None = None) -> list[list[float]]:
        out: list[list[float]] = []
        for start in range(0, len(texts), BATCH):
            batch = texts[start:start + BATCH]
            tbatch = titles[start:start + BATCH] if titles else None
            tokens = sum(pricing.estimate_tokens(t) for t in batch)
            est = pricing.cost(self.model, tokens, 0)
            if self.store is not None:
                try:
                    check_budget(self.store, self.settings, task="embed", estimate_usd=est)
                except BudgetExceeded as exc:
                    log_run(self.store, task="embed", model=self.model, prompt_version=None, ok=False,
                            error=str(exc), meta={"blocked": "budget", "texts": len(batch)})
                    raise
            t0 = time.monotonic()
            try:
                data = self._post(self.request_body(batch, task, tbatch))
                vecs = [_normalise([float(x) for x in e["values"]]) for e in data.get("embeddings", [])]
                if len(vecs) != len(batch) or any(len(v) != self.dim for v in vecs):
                    raise RuntimeError("gemini embeddings: unexpected response shape")
            except Exception as exc:
                if self.store is not None:
                    log_run(self.store, task="embed", model=self.model, prompt_version=None, ok=False,
                            error=str(exc)[:300], latency_ms=int((time.monotonic() - t0) * 1000),
                            meta={"texts": len(batch)})
                raise
            if self.store is not None:
                log_run(self.store, task="embed", model=self.model, prompt_version=None, input_tokens=tokens,
                        cost_usd=est, latency_ms=int((time.monotonic() - t0) * 1000),
                        meta={"texts": len(batch), "task_type": task, "dim": self.dim})
            out.extend(vecs)
        return out

    def embed_documents(self, texts: list[str], titles: list[str] | None = None) -> list[list[float]]:
        return self._embed(texts, "RETRIEVAL_DOCUMENT", titles)

    def embed_query(self, text: str) -> list[float]:
        return self._embed([text], "RETRIEVAL_QUERY")[0]


def get_embedder(settings: Any, store: Any = None, *, http: httpx.Client | None = None) -> Embedder:
    """Embedder for `settings.embed.provider` (hash | gemini). The stored vector size must stay 768."""
    if int(settings.embed.dim) != EMBED_DIM:
        raise ValueError(f"embed.dim must be {EMBED_DIM} to match chunks.embedding vector({EMBED_DIM})")
    if settings.embed.provider == "gemini":
        return GeminiEmbedder(settings, store, http=http)
    return HashEmbedder(EMBED_DIM)
