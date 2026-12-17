"""Shared pieces of the quality harness: metrics and targets, dataset splits, and the offline sandbox.

Everything here is synthetic and offline:

* `sandbox(settings)` yields settings for a throwaway world: the fake LLM, hash embeddings, the fake search and
  email finder, the fictional owner of `profile.example/`, a temporary `data_dir`, every secret cleared. The
  owner's own `profile/`, `data/` and `.env` are never read.
* `no_network()` refuses every real HTTP request for its duration (httpx's real transports raise); in-process
  transports (`httpx.MockTransport`, the demo's synthetic web) keep working. Attempts are counted and reported.
* Datasets are JSONL files in `quality/data/` built by `quality.datagen` (fictional people and companies,
  `.example` domains). Every row has `split` = "dev" (used while fixing) or "test" (held out) and a `group` (the
  template it came from): splits are made per template, so the test set holds phrasings never seen while fixing.
"""
from __future__ import annotations

import contextlib
import json
import math
import shutil
import tempfile
from collections import Counter
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx

from ..config import REPO_ROOT, Settings
from ..daily import offline_settings

DATA_DIR = Path(__file__).resolve().parent / "data"
EXAMPLE_PROFILE = REPO_ROOT / "profile.example"
OWNER_NAME = "Asha Rao"                       # the fictional owner of profile.example/
OWNER_EMAIL = "asha.rao@example.com"
SPLITS: tuple[str, ...] = ("dev", "test")
FRESH = "fresh"            # inbox only: templates written after every fix, measured once (see docs/QUALITY.md)
_SECRETS = ("supabase_url", "supabase_service_key", "gemini_api_key", "anthropic_api_key", "gmail_client_id",
            "gmail_client_secret", "gmail_refresh_token", "github_token", "brave_api_key", "tavily_api_key",
            "hunter_api_key", "telegram_bot_token", "telegram_chat_id")


# ------------------------------------------------------------------------------------------------- metrics
@dataclass
class Metric:
    """One measured number and its target. `op` is how value compares to target (">=", "<=" or "==")."""

    name: str
    value: float | None
    target: float | None = None
    op: str = ">="
    split: str = "all"
    n: int = 0
    gate: bool = True                      # asserted on the held-out split by tests/test_quality_gates.py
    detail: str = ""

    @property
    def passed(self) -> bool | None:
        """True/False against the target; None when there is no target (informational) or nothing was measured."""
        if self.target is None:
            return None
        if self.value is None or (isinstance(self.value, float) and math.isnan(self.value)):
            return None if self.n == 0 else False      # nothing to measure in this split: not a failure
        if self.op == ">=":
            return self.value >= self.target - 1e-9
        if self.op == "<=":
            return self.value <= self.target + 1e-9
        return abs(self.value - self.target) <= 1e-9

    def as_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out["passed"] = self.passed
        out["value"] = None if self.value is None else round(float(self.value), 4)
        return out


@dataclass
class StageResult:
    """What one stage measured: metrics (per split), failure examples and stage-specific extras."""

    stage: str
    metrics: list[Metric] = field(default_factory=list)
    failures: list[dict[str, Any]] = field(default_factory=list)
    info: dict[str, Any] = field(default_factory=dict)
    seconds: float = 0.0

    def add(self, name: str, value: float | None, target: float | None = None, *, op: str = ">=",
            split: str = "all", n: int = 0, gate: bool = True, detail: str = "") -> Metric:
        m = Metric(name, value, target, op, split, n, gate and target is not None, detail)
        self.metrics.append(m)
        return m

    def fail(self, split: str, case: str, what: str, **extra: Any) -> None:
        """Record one failure example (kept short: ids and reasons, no message bodies)."""
        self.failures.append({"split": split, "case": case, "what": what[:300],
                              **{k: v for k, v in extra.items() if v is not None}})

    def metric(self, name: str, split: str = "test") -> Metric | None:
        return next((m for m in self.metrics if m.name == name and m.split == split), None)

    @property
    def ok(self) -> bool:
        return all(m.passed is not False for m in self.metrics if m.gate)

    def as_dict(self) -> dict[str, Any]:
        return {"stage": self.stage, "ok": self.ok, "seconds": round(self.seconds, 2),
                "metrics": [m.as_dict() for m in self.metrics], "failures": self.failures[:200],
                "failures_total": len(self.failures), "info": self.info}


def ratio(good: int, total: int) -> float | None:
    """good / total, or None when nothing was measured."""
    return (good / total) if total else None


def classification(gold: list[str], pred: list[str]) -> dict[str, Any]:
    """Accuracy, macro-F1 over the gold labels, per-label precision/recall/F1 and the most common confusions."""
    if len(gold) != len(pred):
        raise ValueError("gold and predicted labels differ in length")
    labels = sorted(set(gold))
    per: dict[str, dict[str, float]] = {}
    for lab in labels:
        tp = sum(1 for g, p in zip(gold, pred) if g == lab and p == lab)
        fp = sum(1 for g, p in zip(gold, pred) if g != lab and p == lab)
        fn = sum(1 for g, p in zip(gold, pred) if g == lab and p != lab)
        precision = tp / (tp + fp) if tp + fp else (1.0 if not fn else 0.0)
        recall = tp / (tp + fn) if tp + fn else 1.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        per[lab] = {"precision": round(precision, 4), "recall": round(recall, 4), "f1": round(f1, 4),
                    "n": tp + fn}
    accuracy = sum(1 for g, p in zip(gold, pred) if g == p) / len(gold) if gold else None
    macro = sum(v["f1"] for v in per.values()) / len(per) if per else None
    confusions = Counter((g, p) for g, p in zip(gold, pred) if g != p)
    return {"accuracy": accuracy, "macro_f1": macro, "per_label": per,
            "confusions": [{"gold": g, "pred": p, "n": n} for (g, p), n in confusions.most_common(15)]}


def auc(scores: list[float], labels: list[int]) -> float | None:
    """Area under the ROC curve (Mann-Whitney U; ties count half). None without both classes."""
    pos = [s for s, y in zip(scores, labels) if y]
    neg = [s for s, y in zip(scores, labels) if not y]
    if not pos or not neg:
        return None
    wins = 0.0
    for p in pos:
        for q in neg:
            wins += 1.0 if p > q else 0.5 if p == q else 0.0
    return wins / (len(pos) * len(neg))


# ------------------------------------------------------------------------------------------------- datasets
def load_jsonl(name: str, *, data_dir: Path | None = None) -> list[dict[str, Any]]:
    """Rows of `quality/data/<name>.jsonl` (raises FileNotFoundError with the fix when it is missing)."""
    path = (data_dir or DATA_DIR) / f"{name}.jsonl"
    if not path.exists():
        raise FileNotFoundError(f"{path} is missing: rebuild the datasets with `python -I -m jobpilot.quality.datagen`")
    rows = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.strip():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{i} is not valid JSON ({exc.msg})") from None
    return rows


def split_rows(rows: Iterable[dict[str, Any]], split: str) -> list[dict[str, Any]]:
    """Rows of one split ('dev', 'test' or 'all')."""
    return [r for r in rows if split == "all" or r.get("split") == split]


def splits_for(which: str | None, rows: Iterable[dict[str, Any]] = ()) -> tuple[str, ...]:
    """('dev', 'test') by default, plus 'fresh' when the dataset has it; one split when asked."""
    present = {r.get("split") for r in rows}
    every = SPLITS + ((FRESH,) if FRESH in present else ())
    if which in (None, "both", "all"):
        return every
    if which not in every:
        raise ValueError(f"split must be one of {', '.join(every)} or both, not {which!r}")
    return (which,)


# ------------------------------------------------------------------------------------------------- sandbox
def sandbox_settings(root: Path, base: Settings | None = None, **overrides: Any) -> Settings:
    """Offline settings for a throwaway world under `root` (see module docstring).

    `base` only lends values that do not change results (none today): caps, autonomy, preferences and the
    timezone are the documented defaults, so every machine measures the same thing.
    """
    values: dict[str, Any] = {
        "mode": "local", "owner_id": "quality-harness", "data_dir": root / "data", "profile_dir": EXAMPLE_PROFILE,
        "sources_path": root / "sources.yaml", "brain_dir": REPO_ROOT / "brain", "timezone": "Asia/Kolkata",
        "sender_email": OWNER_EMAIL, **{k: None for k in _SECRETS}}
    values.update(overrides)
    return offline_settings(Settings(**values))


@contextlib.contextmanager
def sandbox(base: Settings | None = None, **overrides: Any) -> Iterator[Settings]:
    """Sandbox settings in a fresh temporary directory, removed afterwards."""
    root = Path(tempfile.mkdtemp(prefix="jobpilot-quality-"))
    try:
        yield sandbox_settings(root, base, **overrides)
    finally:
        shutil.rmtree(root, ignore_errors=True)


class NetworkAttempt(httpx.ConnectError):
    """A real network request was attempted inside the quality harness (it was refused)."""


@contextlib.contextmanager
def no_network() -> Iterator[list[str]]:
    """Refuse real HTTP for the duration; yields the list of refused hosts (should stay empty)."""
    attempts: list[str] = []
    sync_orig = httpx.HTTPTransport.handle_request
    async_orig = httpx.AsyncHTTPTransport.handle_async_request

    def refuse(self: Any, request: httpx.Request) -> httpx.Response:
        attempts.append(str(request.url.host))
        raise NetworkAttempt(f"network disabled in the quality harness ({request.url.host})", request=request)

    async def refuse_async(self: Any, request: httpx.Request) -> httpx.Response:
        attempts.append(str(request.url.host))
        raise NetworkAttempt(f"network disabled in the quality harness ({request.url.host})", request=request)

    httpx.HTTPTransport.handle_request = refuse            # type: ignore[method-assign]
    httpx.AsyncHTTPTransport.handle_async_request = refuse_async   # type: ignore[method-assign]
    try:
        yield attempts
    finally:
        httpx.HTTPTransport.handle_request = sync_orig      # type: ignore[method-assign]
        httpx.AsyncHTTPTransport.handle_async_request = async_orig   # type: ignore[method-assign]


@contextlib.contextmanager
def quiet_logs() -> Iterator[None]:
    """Keep the modules' warnings (expected in adversarial cases) out of the harness output."""
    import logging

    root = logging.getLogger("jobpilot")
    level = root.level
    root.setLevel(logging.ERROR)
    try:
        yield
    finally:
        root.setLevel(level)


__all__ = ["DATA_DIR", "EXAMPLE_PROFILE", "FRESH", "Metric", "NetworkAttempt", "OWNER_EMAIL", "OWNER_NAME", "SPLITS",
           "StageResult", "auc", "classification", "load_jsonl", "no_network", "quiet_logs", "ratio", "sandbox",
           "sandbox_settings", "split_rows", "splits_for"]
