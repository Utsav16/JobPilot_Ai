"""Labelled data for tuning: read-only access to a collected database, JSONL label files, sampling and splits.

Real postings and the labels on them live in `data/quality/` (git-ignored, like every file under `data/`). The repo
only holds code, synthetic fixtures (`worker/tests/fixtures/tuning/`) and aggregate numbers (`docs/TUNING.md`).

Label files (one JSON object per line, all optional; the tuners skip a stage whose file is missing):

| file | fields |
|---|---|
| `labels_eligibility.jsonl` | `job_id, location_text, remote_flag, stratum, split, label` (true code), `note` |
| `labels_yoe.jsonl` | `job_id, stratum, split, label` (true minimum years or null), `note` |
| `labels_family.jsonl` | `job_id, title, company, split, label` (fde/aie/sol/mle/ds, or `drop`), `note` |
| `labels_fit.jsonl` | `job_id, group` (`passed` / `near_miss`), `fit` (0-3), `reason` |
| `verify_signals.jsonl` | `job_id, company, signals, verdict, score, requests` (cached real `check_job` output) |
| `labels_verify.jsonl` | `job_id, label` (`real` / `ghost` / `suspicious` / `scam`), `note` |
"""
from __future__ import annotations

import json
import random
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

from ..config import REPO_ROOT

QUALITY_DIR = REPO_ROOT / "data" / "quality"
FIXTURES_DIR = REPO_ROOT / "worker" / "tests" / "fixtures" / "tuning"
_JSON_COLS = {"jobs": ("comp",), "companies": ("funding", "domain_tags"), "matches": ("components", "reasons"),
              "verifications": ("signals",)}
_BOOL_COLS = {"jobs": ("remote_flag",)}


# ------------------------------------------------------------------------------------------------ JSONL files
def load_jsonl(path: str | Path) -> list[dict[str, Any]]:
    """Rows of a JSONL file ([] when it does not exist). Blank lines and `//` comment lines are skipped."""
    p = Path(path)
    if not p.exists():
        return []
    out = []
    for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("//"):
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{p.name} line {n} is not valid JSON ({exc.msg}); fix or delete that line") from exc
    return out


def write_jsonl(path: str | Path, rows: Iterable[dict[str, Any]]) -> int:
    """Write rows as JSONL (UTF-8, one object per line); returns the number written."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    rows = list(rows)
    p.write_text("".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows), encoding="utf-8")
    return len(rows)


# ------------------------------------------------------------------------------------------------ the database
def db_path(data_dir: str | Path | None = None) -> Path:
    """`<data_dir>/jobpilot.sqlite3` (default `data/quality/`)."""
    return Path(data_dir or QUALITY_DIR) / "jobpilot.sqlite3"


def _decode(table: str, row: sqlite3.Row) -> dict[str, Any]:
    out = dict(row)
    for col in _JSON_COLS.get(table, ()):
        if isinstance(out.get(col), str):
            try:
                out[col] = json.loads(out[col])
            except json.JSONDecodeError:
                pass
    for col in _BOOL_COLS.get(table, ()):
        if out.get(col) is not None:
            out[col] = bool(out[col])
    return out


def read_table(path: str | Path, table: str) -> list[dict[str, Any]]:
    """Every row of one table, opened read-only (the tuners never write to a collected database)."""
    if table not in {"jobs", "companies", "matches", "verifications", "sources"}:
        raise ValueError(f"read_table: unsupported table {table!r}")
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"{p} not found: collect jobs first (data_dir={p.parent})")
    con = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        return [_decode(table, r) for r in con.execute(f'SELECT * FROM "{table}" ORDER BY rowid')]
    finally:
        con.close()


def jobs_by_id(path: str | Path) -> dict[int, dict[str, Any]]:
    return {int(j["id"]): j for j in read_table(path, "jobs")}


def companies_by_id(path: str | Path) -> dict[int, dict[str, Any]]:
    return {int(c["id"]): c for c in read_table(path, "companies")}


# ------------------------------------------------------------------------------------------------ sampling
def stratified_sample(items: Sequence[dict[str, Any]], key: Callable[[dict[str, Any]], str],
                      quotas: dict[str, int], *, seed: int, default_quota: int = 0) -> list[dict[str, Any]]:
    """Up to `quotas[stratum]` random items per stratum (all of them when the stratum is smaller)."""
    rng = random.Random(seed)
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for it in items:
        groups[key(it)].append(it)
    out: list[dict[str, Any]] = []
    for stratum in sorted(groups):
        pool = list(groups[stratum])
        rng.shuffle(pool)
        out += pool[: quotas.get(stratum, default_quota)]
    return out


def one_per(items: Sequence[dict[str, Any]], key: Callable[[dict[str, Any]], Any], *, seed: int
            ) -> list[dict[str, Any]]:
    """One random representative per distinct key (e.g. one job per distinct location string)."""
    rng = random.Random(seed)
    groups: dict[Any, list[dict[str, Any]]] = defaultdict(list)
    for it in items:
        groups[key(it)].append(it)
    return [rng.choice(groups[k]) for k in sorted(groups, key=lambda x: str(x))]


def assign_splits(items: list[dict[str, Any]], *, key: Callable[[dict[str, Any]], str], seed: int,
                  names: tuple[str, str] = ("dev", "test")) -> list[dict[str, Any]]:
    """Half of every stratum to `names[0]`, the rest to `names[1]` (alternating after a seeded shuffle).

    Returns new dicts with a `split` field, in a seeded random order (so labelling sheets don't reveal strata)."""
    rng = random.Random(seed)
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for it in items:
        groups[key(it)].append(it)
    out = []
    for stratum in sorted(groups):
        pool = list(groups[stratum])
        rng.shuffle(pool)
        offset = rng.randrange(2)
        out += [{**it, "split": names[(i + offset) % 2]} for i, it in enumerate(pool)]
    rng.shuffle(out)
    return out


def merge_labels(base: list[dict[str, Any]], labels: dict[int, Any], *, field: str = "label",
                 notes: dict[int, str] | None = None) -> list[dict[str, Any]]:
    """Attach labels (by `job_id`) to sampled rows; rows without a label are dropped."""
    out = []
    for r in base:
        jid = int(r["job_id"])
        if jid in labels:
            row = {**r, field: labels[jid]}
            if notes and jid in notes:
                row["note"] = notes[jid]
            out.append(row)
    return out


__all__ = ["FIXTURES_DIR", "QUALITY_DIR", "assign_splits", "companies_by_id", "db_path", "jobs_by_id", "load_jsonl",
           "merge_labels", "one_per", "read_table", "stratified_sample", "write_jsonl"]
