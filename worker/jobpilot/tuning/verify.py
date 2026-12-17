"""Verify-stage tuning: re-score cached signals with candidate weights/thresholds, under safety constraints.

Every signal row (`{"signal","value","weight","evidence_url"}`) is mapped back to the entry of `verify.signals.W`
that produced it (`feature`), so cached real runs and synthetic cases can be re-scored offline with any weight
table, by the same rules as `verify.scoring.decide` (`decide_with`).

Labels: `real` (expect `verified`, or `unknown` when evidence is thin), `ghost` (`suspicious` or `unknown`, as in
brain/evals/verify_job.jsonl), `suspicious` (`suspicious`), `scam` (`scam`): see `ACCEPT`. Constraints: every scam is called scam (hard signals decide that, so it is a property of the phrase detectors, not
of the weights); real jobs called scam ≤ 1%; no ghost/suspicious/scam case may be called `verified` (the verdict
the agent trusts most). Among weight tables that meet them, the most accurate one closest to the defaults wins.

`collect_real` runs `verify.check_job` on real jobs with a real client (owner-agreed read-only stage): DNS-over-HTTPS,
RDAP and the homepage only, robots.txt and 1 request/second per host via the normal helpers, a hard request
budget, the fake LLM and no search provider. It works on a copy of the database and writes the signals to JSONL.
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import numpy as np

from ..verify import scoring
from ..verify.scoring import HARD_SIGNALS
from ..verify.signals import HARD_WEIGHT, W, sig
from . import metrics

LABELS = ("real", "ghost", "suspicious", "scam")
VERDICTS = ("verified", "suspicious", "unknown", "scam")
EXPECTED = {"real": "verified", "ghost": "suspicious", "suspicious": "suspicious", "scam": "scam"}
# Verdicts that count as correct: "unknown" means "not enough data to judge" (CONTRACTS §14), an honest answer for a
# real job with thin evidence; ghost jobs follow brain/evals/verify_job.jsonl (suspicious or unknown).
ACCEPT = {"real": {"verified", "unknown"}, "ghost": {"suspicious", "unknown"}, "suspicious": {"suspicious"},
          "scam": {"scam"}}
DEFAULT_THRESHOLDS = {"prior": scoring.PRIOR, "verified_at": scoring.VERIFIED_AT, "suspicious_at": scoring.SUSPICIOUS_AT,
                      "strong_negative": scoring.STRONG_NEGATIVE, "stale_days": scoring.STALE_DAYS,
                      "stale_reposts": scoring.STALE_REPOSTS}     # applied 17 Dec 2026 (docs/TUNING.md)
# The proposal from the Dec 2026 tuning run (docs/TUNING.md). Not applied: the integrator adds the staleness rule to
# verify.scoring.decide. Weights and thresholds stay as they are (no change the data clearly supports).
PROPOSED = {"weights": {},
            "thresholds": {"verified_at": scoring.VERIFIED_AT, "suspicious_at": scoring.SUSPICIOUS_AT,
                           "stale_days": 180, "stale_reposts": 3}}

# Weights the search may move: evidence that a posting is real (own board / apply link, domain identity) and how
# much staleness costs. Scam- and doubt-side weights (fees, personal email, too-good pay, no MX, NXDOMAIN, site down,
# young domain, news, vague) stay fixed: a few synthetic cases are no reason to weaken a safety signal.
TUNABLE = ("ats_curated", "ats_name", "ats_link_curated", "ats_link_name", "careers_domain", "careers_link", "fresh",
           "age_45", "age_90", "age_180", "resolves", "mx", "age_2y", "age_1y", "site_ok")


# ------------------------------------------------------------------------------------------------ features
def feature(s: dict[str, Any]) -> tuple[str | None, float]:
    """(W key, multiplier) for one signal row; ("hard", 1) for hard scam signals; (None, 0) when weightless."""
    name, value, weight = s.get("signal"), s.get("value"), float(s.get("weight") or 0.0)
    if name in HARD_SIGNALS:
        return ("hard", 1.0) if value else (None, 0.0)
    if name == "ats_official":
        text = str(value)
        if value is False:
            return "ats_none", 1.0
        if "listed for another company" in text:
            return "ats_other_company", 1.0
        if "does not name" in text or weight == 0:
            return None, 0.0
        if text.startswith("apply link to the careers site"):
            return "careers_link", 1.0
        if text.startswith("apply link"):
            return ("ats_link_curated" if "listed in your sources" in text else "ats_link_name"), 1.0
        if text.startswith("careers page on"):
            return "careers_domain", 1.0
        if "listed in your sources" in text or text == "the company's own job board":
            return "ats_curated", 1.0
        return "ats_name", 1.0
    if name == "posting_age_days":           # buckets of verify.signals.age_weight_days
        d = int(value)
        key = "fresh" if d <= 30 else None if d <= 45 else "age_45" if d <= 90 else "age_90" if d <= 180 else "age_180"
        return (key, 1.0) if key else (None, 0.0)
    if name == "reposts":
        n = int(value or 0)
        return (None, 0.0) if n <= 0 else ("repost_1" if n == 1 else "repost_2" if n < 4 else "repost_4", 1.0)
    if name == "salary":
        text = str(value)
        if text.startswith("too good to be true"):
            return "salary_too_good", 1.0
        return ("salary_inconsistent" if "minimum above maximum" in text else "salary_ok"), 1.0
    if name == "scam_phrases":
        return None, 0.0
    if name == "red_flag_phrases":
        return ("phrase_on_board" if weight <= W["phrase_on_board"] + 1e-9 else "soft_phrase"), 1.0
    if name == "recruiter_domain":
        text = str(value)
        if "names the company" in text:
            return None, 0.0
        if text.startswith("personal email"):
            return "recruiter_personal", 1.0
        if text.startswith("email at another domain"):
            return "recruiter_other", (0.5 if abs(weight - W["recruiter_other"] / 2) < 1e-9 else 1.0)
        return "recruiter_own", 1.0
    if name == "description_detail":
        return "vague", 1.0
    if name == "search_presence":
        n = int(value or 0)
        return ("presence_3" if n >= 3 else "presence_1" if n >= 1 else "presence_0"), 1.0
    if name == "news_red_flags":
        return "news_red_flag", 1.0
    if name == "funding_known":
        return ("funding", 1.0) if value else (None, 0.0)
    if name == "prompt_injection":
        return "injection", 1.0
    if name == "domain_resolves":
        return ("resolves" if value else "nxdomain"), 1.0
    if name == "domain_mx":
        return ("mx" if value else "no_mx"), 1.0
    if name == "domain_age_days":            # buckets of verify.signals.domain_age_weight
        d = int(value)
        key = "age_2y" if d >= 730 else "age_1y" if d >= 365 else None if d >= 180 else "age_young" if d >= 30 \
            else "age_new"
        return (key, 1.0) if key else (None, 0.0)
    if name == "site_reachable":
        return ("site_ok" if value else "site_down"), 1.0
    if name == "llm_red_flags":
        n = len(value) if isinstance(value, list) else 0
        return ("llm_flag", float(n)) if n and weight else (None, 0.0)
    return None, 0.0


def reweight(signals: Sequence[dict[str, Any]], table: dict[str, float]) -> list[dict[str, Any]]:
    """The same signals with weights from `table` (missing keys fall back to `verify.signals.W`)."""
    out = []
    for s in signals:
        key, mult = feature(s)
        if key == "hard":
            w = HARD_WEIGHT
        elif key is None:
            w = 0.0
        elif key == "llm_flag":
            w = max(table.get("llm_max", W["llm_max"]), table.get("llm_flag", W["llm_flag"]) * mult)
        else:
            w = table.get(key, W[key]) * mult
        out.append({**s, "weight": round(float(w), 4)})
    return out


def decide_with(signals: Sequence[dict[str, Any]], th: dict[str, float] | None = None) -> tuple[str, float]:
    """`verify.scoring.decide` with the thresholds as parameters."""
    th = {**DEFAULT_THRESHOLDS, **(th or {})}
    total = th["prior"] + sum(float(s.get("weight") or 0.0) for s in signals)
    score = round(min(1.0, max(0.0, total)), 3)
    if any(s["signal"] in HARD_SIGNALS and s.get("value") for s in signals):
        return "scam", score
    stale, reposts = th.get("stale_days"), th.get("stale_reposts")
    too_old = any((stale is not None and s["signal"] == "posting_age_days" and int(s.get("value") or 0) > stale)
                  or (reposts is not None and s["signal"] == "reposts" and int(s.get("value") or 0) >= reposts)
                  for s in signals)
    if score >= th["verified_at"] and not too_old:      # identity evidence cannot vouch that a stale post is live
        return "verified", score
    if score >= th["suspicious_at"]:
        return "suspicious", score
    negative = -sum(min(float(s.get("weight") or 0.0), 0.0) for s in signals)
    if not scoring.enough_data(list(signals)) and negative < th["strong_negative"]:
        return "unknown", score
    return "suspicious", score


# ------------------------------------------------------------------------------------------------ cases
@dataclass
class Case:
    """One labelled verification case: its signals, the label, where it came from and its split."""
    id: str
    label: str
    signals: list[dict[str, Any]]
    source: str            # "real" (cached check_job run) or "synthetic"
    split: str = "all"
    pattern: str = ""


def synthetic_signals(case: dict[str, Any], *, now: Any = None) -> list[dict[str, Any]]:
    """Signals for a synthetic case: `verify.assess` (the phrase, salary, ATS and recruiter rules run for real),
    plus the network answers `assess` has no input for: `domain_resolves: false` (NXDOMAIN) and `site_reachable`."""
    from ..verify import assess

    given = (case.get("input") or {}).get("signals") or {}
    signals = list(assess(case["input"], now=now)["signals"])
    if given.get("domain_resolves") is False:
        signals = [s for s in signals if s["signal"] not in ("domain_resolves", "domain_mx")]
        signals.append(sig("domain_resolves", False, W["nxdomain"]))
    if given.get("site_reachable") is not None:
        ok = bool(given["site_reachable"])
        signals.append(sig("site_reachable", ok, W["site_ok"] if ok else W["site_down"]))
    return signals


def load_synthetic(path: str | Path, *, now: Any = None) -> list[Case]:
    from .datasets import load_jsonl

    out = []
    for row in load_jsonl(path):
        if row.get("label") not in LABELS:
            raise ValueError(f"{Path(path).name}: case {row.get('id')} has label {row.get('label')!r}; use {LABELS}")
        out.append(Case(str(row["id"]), row["label"], synthetic_signals(row, now=now), "synthetic",
                        row.get("split", "all"), row.get("pattern", "")))
    return out


def refresh_local_signals(row: dict[str, Any], job: dict[str, Any]) -> list[dict[str, Any]]:
    """Cached `check_job` signals with the text rules (scam phrases, recruiter email, prompt injection) re-run by
    the current code; network answers (DNS, RDAP, site, search) and the posting signals are kept as cached.

    `row["domain"]` is the company domain the run used (None when it ran without one)."""
    from ..verify.phrases import injection_hits
    from ..verify.signals import has_company_email, injection_signal, phrase_signals, recruiter_signal

    text = f"{job.get('title') or ''}\n{job.get('description') or ''}"
    url = job.get("url") or None
    own = row.get("domain") or None
    ats = next((s for s in row["signals"] if s["signal"] == "ats_official"), None)
    matched = bool(ats) and float(ats.get("weight") or 0) > 0
    curated = bool(ats) and "listed in your sources" in str(ats.get("value"))
    rule = {"scam_phrases", "red_flag_phrases", "recruiter_domain", "prompt_injection", *HARD_SIGNALS}
    kept = [s for s in row["signals"] if s["signal"] not in rule]
    fresh = phrase_signals(text, official_channel=matched or has_company_email(text, own), curated_board=curated,
                           evidence_url=url)
    fresh += [s for s in (recruiter_signal(text, own, url, job.get("company_name")),
                          injection_signal(injection_hits(text), url)) if s]
    return kept + fresh


def load_real(signals_path: str | Path, labels_path: str | Path) -> list[Case]:
    from .datasets import load_jsonl

    labels = {int(r["job_id"]): r for r in load_jsonl(labels_path)}
    out = []
    for row in load_jsonl(signals_path):
        lab = labels.get(int(row["job_id"]))
        if lab:
            out.append(Case(f"job-{row['job_id']}", lab["label"], row["signals"], "real", lab.get("split", "all"),
                            lab.get("note", "")))
    return out


# ------------------------------------------------------------------------------------------------ evaluation
def evaluate(cases: Sequence[Case], table: dict[str, float] | None = None,
             th: dict[str, float] | None = None) -> dict[str, Any]:
    """Confusion (label × verdict), accuracy against `EXPECTED`, and the constraint counts."""
    table = table or {}
    verdicts = [decide_with(reweight(c.signals, table), th)[0] for c in cases]
    labels = [c.label for c in cases]
    full = {"labels": list(LABELS), "verdicts": list(VERDICTS),
            "matrix": [[sum(1 for lab, v in zip(labels, verdicts) if lab == L and v == V) for V in VERDICTS]
                       for L in LABELS]}
    scams = [v for lab, v in zip(labels, verdicts) if lab == "scam"]
    reals = [v for lab, v in zip(labels, verdicts) if lab == "real"]
    unsafe = sum(1 for lab, v in zip(labels, verdicts) if lab != "real" and v == "verified")
    return {
        "n": len(cases),
        "accuracy": (sum(v in ACCEPT[x] for x, v in zip(labels, verdicts)) / len(cases)) if cases else float("nan"),
        "strict_accuracy": metrics.accuracy([EXPECTED[x] for x in labels], verdicts) if cases else float("nan"),
        "scam_recall": (sum(v == "scam" for v in scams) / len(scams)) if scams else float("nan"),
        "real_called_scam": (sum(v == "scam" for v in reals) / len(reals)) if reals else 0.0,
        "not_real_called_verified": unsafe,
        "confusion": full,
        "wrong": [(c.id, c.label, v) for c, v in zip(cases, verdicts) if v not in ACCEPT[c.label]],
    }


def feasible(ev: dict[str, Any], *, max_real_scam: float = 0.01) -> bool:
    recall = ev["scam_recall"]
    return (recall != recall or recall >= 1.0) and ev["real_called_scam"] <= max_real_scam and \
        ev["not_real_called_verified"] == 0


def _distance(table: dict[str, float], th: dict[str, float]) -> float:
    d = sum(abs(table.get(k, W[k]) - W[k]) for k in TUNABLE)
    return d + sum(abs(th[k] - DEFAULT_THRESHOLDS[k]) for k in ("verified_at", "suspicious_at") if k in th)


def tune(cases: Sequence[Case], *, seed: int = 0, n_random: int = 3000, lam: float = 0.05,
         keys: Iterable[str] = TUNABLE, stale_days: int | None = None,
         stale_reposts: int | None = None) -> dict[str, Any]:
    """Random search over weights (sign kept, 0.25×–2× the default) and the two verdict thresholds, then
    coordinate refinement. Objective: accuracy − lam·distance, among tables that meet the constraints.
    `stale_days` / `stale_reposts`: also keep postings older than this, or reposted this often, below `verified`
    (None = today's rule)."""
    rng = np.random.default_rng(seed)
    keys = [k for k in keys if any(feature(s)[0] == k for c in cases for s in c.signals)]

    def value(table: dict[str, float], th: dict[str, float]) -> float:
        ev = evaluate(cases, table, th)
        return ev["accuracy"] - lam * _distance(table, th) if feasible(ev) else -1.0

    best_t: dict[str, float] = {}
    best_th = {"verified_at": DEFAULT_THRESHOLDS["verified_at"], "suspicious_at": DEFAULT_THRESHOLDS["suspicious_at"],
               "stale_days": stale_days, "stale_reposts": stale_reposts}
    best_v = value(best_t, best_th)
    for _ in range(n_random):
        t = {k: round(W[k] * float(rng.uniform(0.25, 2.0)), 3) for k in keys if rng.random() < 0.5}
        va = round(float(rng.uniform(0.55, 0.9)), 2)
        th = {"verified_at": va, "suspicious_at": round(float(rng.uniform(0.3, va - 0.05)), 2),
              "stale_days": stale_days, "stale_reposts": stale_reposts}
        v = value(t, th)
        if v > best_v + 1e-12:
            best_t, best_th, best_v = t, th, v
    improved = True
    while improved:
        improved = False
        for k in list(best_t):                       # back to the default when the change buys nothing
            t = {x: y for x, y in best_t.items() if x != k}
            v = value(t, best_th)
            if v >= best_v - 1e-12:
                best_t, best_v, improved = t, v, True
        for k in keys:
            for f in (0.5, 0.75, 1.25, 1.5, 2.0):
                t = {**best_t, k: round(W[k] * f, 3)}
                v = value(t, best_th)
                if v > best_v + 1e-12:
                    best_t, best_v, improved = t, v, True
        for name, delta in (("verified_at", -0.05), ("verified_at", 0.05), ("suspicious_at", -0.05),
                            ("suspicious_at", 0.05)):
            th = {**best_th, name: round(best_th[name] + delta, 2)}
            if th["suspicious_at"] < th["verified_at"]:
                v = value(best_t, th)
                if v > best_v + 1e-12:
                    best_th, best_v, improved = th, v, True
    return {"weights": {k: v for k, v in sorted(best_t.items()) if abs(v - W[k]) > 1e-9},
            "thresholds": best_th, "objective": best_v}


# ------------------------------------------------------------------------------------------------ real runs
class BudgetTransport(httpx.BaseTransport):
    """Counts requests and refuses once `cap` is reached (raises before anything leaves the machine)."""

    def __init__(self, inner: httpx.BaseTransport, cap: int):
        self.inner, self.cap, self.used = inner, int(cap), 0
        self.hosts: list[str] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if self.used >= self.cap:
            raise httpx.ConnectError("tuning request budget spent", request=request)
        self.used += 1
        self.hosts.append(request.url.host)
        return self.inner.handle_request(request)

    def close(self) -> None:
        self.inner.close()


def copy_database(src: str | Path, dst_dir: str | Path) -> Path:
    """Consistent copy (sqlite backup API, WAL included) of a collected database into `dst_dir`."""
    dst_dir = Path(dst_dir)
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / "jobpilot.sqlite3"
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(dst) + suffix)
        if p.exists():
            p.unlink()
    src_con = sqlite3.connect(f"file:{Path(src).as_posix()}?mode=ro", uri=True)
    dst_con = sqlite3.connect(dst)
    try:
        src_con.backup(dst_con)
    finally:
        dst_con.close()
        src_con.close()
    return dst


def collect_real(db_copy_dir: str | Path, picks: Sequence[dict[str, Any]], out_path: str | Path, *,
                 max_requests: int = 300, reserve: int = 14, now: datetime | None = None,
                 sources_path: str | Path | None = None,
                 transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    """Run `verify.check_job` on `picks` against the database copy in `db_copy_dir`, with a real polite client
    capped at `max_requests` requests.

    A pick is `{"job_id", "domain", "keep"}`: `domain` sets the company's domain in the copy (network checks run),
    `domain: None` clears it (no network), `keep: true` leaves the row as collected. Once fewer than `reserve`
    requests are left, picks with a domain run without one, so a company is never checked half-way.
    `transport` replaces the real network (tests pass an httpx.MockTransport)."""
    from ..config import REPO_ROOT, LLMConfig, SearchConfig, Settings
    from ..store.local import LocalStore
    from ..verify import check_job

    settings = Settings(owner_id="local-user", data_dir=Path(db_copy_dir), llm=LLMConfig(provider="fake"),
                        search=SearchConfig(provider="none"),
                        sources_path=Path(sources_path or REPO_ROOT / "config" / "sources.yaml"))
    transport = BudgetTransport(transport or httpx.HTTPTransport(retries=0), max_requests)
    rows = []
    with LocalStore(settings) as store, httpx.Client(transport=transport,
                                                    timeout=httpx.Timeout(20.0, connect=10.0)) as client:
        for pick in picks:
            job = store.select("jobs", {"id": int(pick["job_id"])}, limit=1)[0]
            networked = bool(pick.get("domain")) and max_requests - transport.used >= reserve
            if job.get("company_id") and not pick.get("keep"):
                values = ({"domain": pick["domain"], "website": f"https://{pick['domain']}"} if networked
                          else {"domain": None, "website": None})
                store.update("companies", {"id": job["company_id"]}, values)
            before = transport.used
            row = check_job(store, settings, int(pick["job_id"]), http=client, now=now)
            rows.append({"job_id": int(pick["job_id"]), "company": job.get("company_name"),
                         "verdict": row["verdict"], "score": row["score"], "signals": row["signals"],
                         "requests": transport.used - before, "networked": networked,
                         "domain": pick["domain"] if networked else None,
                         "budget_hit": transport.used >= max_requests})
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    hosts: dict[str, int] = {}
    for h in transport.hosts:
        hosts[h] = hosts.get(h, 0) + 1
    return {"jobs": len(rows), "requests": transport.used, "hosts": len(hosts),
            "busiest_hosts": sorted(hosts.items(), key=lambda kv: -kv[1])[:5]}


def assign_case_splits(cases: list[Case], *, seed: int) -> None:
    """Half of every (source, label) group to dev, the rest to test (in place, seeded)."""
    rng = np.random.default_rng(seed)
    groups: dict[tuple[str, str], list[Case]] = {}
    for c in cases:
        groups.setdefault((c.source, c.label), []).append(c)
    for key in sorted(groups):
        group = sorted(groups[key], key=lambda c: c.id)
        order = rng.permutation(len(group))
        offset = int(rng.integers(2))
        for rank, i in enumerate(order):
            group[i].split = ("dev", "test")[(rank + offset) % 2]


__all__ = ["ACCEPT", "PROPOSED", "BudgetTransport", "Case", "DEFAULT_THRESHOLDS", "EXPECTED", "LABELS", "TUNABLE", "VERDICTS",
           "assign_case_splits", "collect_real", "copy_database", "decide_with", "evaluate", "feasible", "feature",
           "load_real", "load_synthetic", "refresh_local_signals", "reweight", "synthetic_signals", "tune"]
