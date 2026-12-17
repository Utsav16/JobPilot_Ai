"""Collector: read every enabled board/feed, keep AI/FDE/solutions/ML roles, upsert companies and jobs.

Contract (CONTRACTS §4): `run(store, settings, *, kinds=None, limit_per_source=None, http=None) -> dict`.

Rules that matter:
* one failing source never stops the others (its error is logged as an `error` event and returned in the stats);
* dedupe on (source_kind, external_id) first, then on content_hash + same company + same location, so a re-posted
  job is not counted twice while the Bengaluru and San Francisco copies of one JD stay separate jobs;
* every sighting refreshes `last_seen_at`; jobs from collected sources unseen for 21 days become `closed`
  (only while the owner has not acted on them: pursuing/applied jobs are never auto-closed).
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from itertools import zip_longest
from typing import Any

from .. import events
from ..store.base import Row, Store
from .adapters import ATS_FETCHERS
from .families import classify_title
from .feeds import FEED_FETCHERS
from .http import PoliteClient, RobotsBlocked, ensure_client
from .models import COLLECTED_KINDS, Posting, SourceSpec
from .normalize import company_key, content_hash, guess_domain, iso, location_key, utcnow
from .sources import mark_source, sync_sources

STALE_DAYS = 21
AUTO_CLOSE_STATUSES = ["new", "filtered_out", "shortlisted", "skipped"]
FETCHERS = {**ATS_FETCHERS, **FEED_FETCHERS}
_IN_CHUNK = 100          # ids per `in` filter (PostgREST puts them in the URL)

__all__ = ["run", "close_stale", "ingest_postings", "keep_postings", "CompanyBook"]


# --------------------------------------------------------------------------------------------- companies
class CompanyBook:
    """Company name -> companies.id, creating rows on first sight. Loads the (small) table once per run."""

    def __init__(self, store: Store):
        self.store = store
        self._by_key: dict[str, Row] = {company_key(r["name"]): r for r in store.select("companies")}

    def ensure(self, name: str, *, url: str | None = None) -> int:
        """Id for `name`; fills an empty domain from `url` but never overwrites research-provided data."""
        key = company_key(name) or name.strip().lower()
        domain = guess_domain(url)
        row = self._by_key.get(key)
        if row is None:
            values: Row = {"name": name.strip()}
            if domain:
                values.update(domain=domain, website=f"https://{domain}")
            row = self.store.upsert("companies", [values])[0]
            self._by_key[key] = row
        elif domain and not row.get("domain"):
            row = self.store.update("companies", {"id": row["id"]},
                                    {"domain": domain, "website": row.get("website") or f"https://{domain}"})[0]
            self._by_key[key] = row
        return int(row["id"])


# --------------------------------------------------------------------------------------------- filtering
def keep_postings(postings: list[Posting]) -> list[tuple[Posting, str]]:
    """(posting, family code) for titles the family classifier keeps; everything else is dropped here."""
    kept = []
    for p in postings:
        cls = classify_title(p.title, company=p.company_name, text=p.description)
        if cls.keep and p.title and p.url:
            kept.append((p, cls.family or "other"))
    return kept


# --------------------------------------------------------------------------------------------- ingest
def _job_row(p: Posting, family: str, company_id: int, digest: str, now: str) -> Row:
    return {"source_kind": p.source_kind, "source_token": p.source_token, "external_id": p.external_id,
            "company_id": company_id, "company_name": p.company_name, "title": p.title, "url": p.url,
            "location_text": p.location_text, "remote_flag": p.remote_flag, "posted_at": p.posted_at,
            "first_seen_at": now, "last_seen_at": now, "description": p.description, "family": family,
            "comp": p.comp, "status": "new", "content_hash": digest}


def _chunks(items: list[Any], n: int = _IN_CHUNK) -> list[list[Any]]:
    return [items[i:i + n] for i in range(0, len(items), n)]


def _open_jobs_by_hash(store: Store, hashes: list[str]) -> dict[str, list[Row]]:
    found: dict[str, list[Row]] = defaultdict(list)
    for chunk in _chunks(sorted(set(hashes))):
        for r in store.select("jobs", {"content_hash": ("in", chunk), "status": ("neq", "closed")}):
            found[r["content_hash"]].append(r)
    return found


def _is_duplicate(p: Posting, candidates: list[Row]) -> Row | None:
    """An open job with the same fingerprint, company and location is the same job seen again."""
    for r in candidates:
        if company_key(r["company_name"]) == company_key(p.company_name) and \
                location_key(r.get("location_text")) == location_key(p.location_text):
            return r
    return None


def _update_existing(store: Store, row: Row, p: Posting, family: str, digest: str, now: str) -> bool:
    """Refresh a job seen again; returns True when its content changed (it is then re-screened)."""
    if row.get("content_hash") == digest:
        return False
    values: Row = {"title": p.title, "url": p.url, "location_text": p.location_text, "remote_flag": p.remote_flag,
                   "description": p.description, "family": family, "comp": p.comp, "content_hash": digest,
                   "last_seen_at": now}
    if p.posted_at:
        values["posted_at"] = p.posted_at
    if row.get("status") in ("new", "filtered_out", "shortlisted"):
        values["status"] = "new"
    store.update("jobs", {"id": row["id"]}, values)
    return True


def ingest_postings(store: Store, spec: SourceSpec, kept: list[tuple[Posting, str]], companies: CompanyBook,
                    now: datetime) -> dict[str, Any]:
    """Write kept postings for one source. Returns counts and the ids of new jobs."""
    stamp = iso(now)
    existing = {r["external_id"]: r for r in store.select("jobs", {"source_kind": spec.kind,
                                                                   "source_token": spec.token})}
    digests = {id(p): content_hash(p.company_name, p.title, p.description) for p, _ in kept}
    fresh = [(p, f) for p, f in kept if p.external_id not in existing]
    by_hash = _open_jobs_by_hash(store, [digests[id(p)] for p, _ in fresh]) if fresh else defaultdict(list)
    seen_ids: list[int] = []
    counts = Counter()
    new_rows: list[Row] = []
    batch_ids: set[str] = set()
    for p, family in kept:
        if p.external_id in batch_ids:        # same id twice in one fetch: Postgres rejects such a bulk upsert
            counts["duplicates"] += 1
            continue
        batch_ids.add(p.external_id)
        digest = digests[id(p)]
        row = existing.get(p.external_id)
        if row is not None:
            changed = _update_existing(store, row, p, family, digest, stamp)
            counts["updated" if changed else "unchanged"] += 1
            if not changed:
                seen_ids.append(row["id"])
            continue
        dup = _is_duplicate(p, by_hash.get(digest, []))
        if dup is not None:
            counts["duplicates"] += 1
            if dup.get("id") is not None:          # None = a copy within this batch, already new
                seen_ids.append(dup["id"])
            continue
        company_id = companies.ensure(p.company_name, url=p.company_url or p.url)
        new_rows.append(_job_row(p, family, company_id, digest, stamp))
        by_hash[digest].append({**new_rows[-1], "id": None})      # in-batch duplicates
    for chunk in _chunks(seen_ids):
        store.update("jobs", {"id": ("in", chunk)}, {"last_seen_at": stamp})
    inserted = store.upsert("jobs", new_rows) if new_rows else []
    return {"new": len(inserted), "updated": counts["updated"], "unchanged": counts["unchanged"],
            "duplicates": counts["duplicates"], "new_job_ids": [r["id"] for r in inserted]}


# --------------------------------------------------------------------------------------------- closing
def close_stale(store: Store, now: datetime, days: int = STALE_DAYS) -> list[int]:
    """Close jobs from collected sources not seen for `days` days; returns their ids."""
    cutoff = iso(now - timedelta(days=days))
    rows = store.select("jobs", {"last_seen_at": ("lt", cutoff), "status": ("in", AUTO_CLOSE_STATUSES),
                                 "source_kind": ("in", list(COLLECTED_KINDS))})
    ids = [r["id"] for r in rows]
    for chunk in _chunks(ids):
        store.update("jobs", {"id": ("in", chunk)}, {"status": "closed"})
    if ids:
        events.log(store, "closed", reason=f"not seen on its board for {days} days", count=len(ids),
                   job_ids=ids[:200])
    return ids


# --------------------------------------------------------------------------------------------- run
def _interleave(specs: list[SourceSpec]) -> list[SourceSpec]:
    """Round-robin across hosts, so the 1 request/second/host limit rarely makes us wait."""
    by_host: dict[str, list[SourceSpec]] = defaultdict(list)
    for s in specs:
        by_host[s.host].append(s)
    return [s for group in zip_longest(*by_host.values()) for s in group if s is not None]


def _collect_one(store: Store, http: PoliteClient, spec: SourceSpec, companies: CompanyBook, now: datetime,
                 limit: int | None) -> dict[str, Any]:
    """Fetch, filter and ingest one source. Exceptions are reported, never raised: other sources must still run."""
    stats: dict[str, Any] = {"status": "ok", "fetched": 0, "kept": 0, "new": 0, "updated": 0, "duplicates": 0}
    try:
        postings = FETCHERS[spec.kind](http, spec, limit)
        kept = keep_postings(postings)
        if limit is not None:
            kept = kept[:limit]
        stats.update(fetched=len(postings), kept=len(kept))
        result = ingest_postings(store, spec, kept, companies, now)
    except RobotsBlocked as exc:
        stats.update(status="blocked", error=str(exc))
        mark_source(store, spec, iso(now), f"blocked: {exc}")
        return stats
    except Exception as exc:  # noqa: BLE001 - isolation is the point; the error is logged and returned
        message = f"{type(exc).__name__}: {exc}"
        stats.update(status="error", error=message)
        events.log(store, "error", stage="collect", source=spec.key, error=message[:500])
        mark_source(store, spec, iso(now), f"error: {message}")
        return stats
    new_ids = result.pop("new_job_ids")
    stats.update(result)
    mark_source(store, spec, iso(now), f"ok: {stats['kept']} kept, {stats['new']} new")
    if new_ids:
        company_id = companies.ensure(spec.company_name) if spec.company_name else None
        events.log(store, "found", company_id=company_id, source=spec.key, new=len(new_ids), job_ids=new_ids[:50])
    return stats


def run(store: Store, settings: Any, *, kinds: list[str] | None = None, limit_per_source: int | None = None,
        http: PoliteClient | Any = None) -> dict[str, Any]:
    """Collect all enabled sources (optionally only `kinds`). Returns totals and per-source stats."""
    unknown = sorted(set(kinds or []) - set(COLLECTED_KINDS))
    if unknown:
        raise ValueError(f"unknown source kinds {unknown}; collectable kinds: {', '.join(COLLECTED_KINDS)}")
    now = utcnow()
    specs = [s for s in sync_sources(store, settings.sources_path) if not kinds or s.kind in kinds]
    client, owned = ensure_client(http, settings)
    companies = CompanyBook(store)
    per_source: dict[str, dict[str, Any]] = {}
    try:
        for spec in _interleave(specs):
            per_source[spec.key] = _collect_one(store, client, spec, companies, now, limit_per_source)
    finally:
        if owned:
            client.close()
    closed = close_stale(store, now)
    totals = Counter()
    for st in per_source.values():
        totals.update({k: st.get(k, 0) for k in ("fetched", "kept", "new", "updated", "duplicates")})
        totals[st["status"]] += 1
    return {"sources": per_source, "fetched": totals["fetched"], "kept": totals["kept"], "new": totals["new"],
            "updated": totals["updated"], "duplicates": totals["duplicates"], "closed": len(closed),
            "errors": totals["error"], "blocked": totals["blocked"], "ok": totals["error"] == 0,
            "requests": client.requests}
