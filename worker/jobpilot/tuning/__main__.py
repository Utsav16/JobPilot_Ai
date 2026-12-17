"""`python -I -m jobpilot.tuning <screen|verify> [--report] [--data DIR] [--fixtures] [--repeats N] [--out FILE]`

Offline only: reads hand labels and cached signals from `--data` (default `data/quality/`, git-ignored) and the
synthetic fixtures in `worker/tests/fixtures/tuning/`; it never makes a request and never reads `.env`.
`--fixtures` runs on the synthetic fixtures alone (CI, or a machine without collected data). `--report` prints
markdown with aggregates only (no posting text, titles or ids), the form used in docs/TUNING.md.
The real verification run (network, owner-agreed and capped) is `jobpilot.tuning.verify.collect_real`; see
docs/TUNING.md for how to call it.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np

from . import datasets, report
from . import screen as ts
from . import verify as tv

EXIT_NO_DATA = 2


def _print(text: str, out: Any) -> None:
    out.write(text.rstrip() + "\n")


def _collection_time(jobs: dict[int, dict[str, Any]]) -> datetime:
    """Freshness is measured at the time the data was collected, so reruns give the same numbers."""
    from ..ai.support import parse_ts

    stamps = [parse_ts(j.get("first_seen_at")) for j in jobs.values()]
    stamps = [s for s in stamps if s is not None]
    if not stamps:
        raise ValueError("no first_seen_at in the jobs table; cannot pin the evaluation time")
    return max(stamps) + timedelta(hours=1)


def _fixture_screen() -> tuple[dict[str, list[dict[str, Any]]], dict[int, dict[str, Any]], np.ndarray, np.ndarray]:
    rows = datasets.load_jsonl(datasets.FIXTURES_DIR / "screen_cases.jsonl")
    jobs = {int(r["job"]["id"]): r["job"] for r in rows if r.get("job")}
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        if r["kind"] != "fit":
            groups.setdefault(r["kind"], []).append({"job_id": r["job"]["id"], "label": r["label"],
                                                     "split": r.get("split", "dev")})
    fit = [r for r in rows if r["kind"] == "fit"]
    X = np.array([[r["components"][k] for k in ts.COMPONENTS] for r in fit], dtype=float)
    y = np.array([float(r["fit"]) for r in fit])
    return groups, jobs, X, y


def run_screen(args: argparse.Namespace, out: Any) -> int:
    data = Path(args.data)
    if args.fixtures:
        groups, jobs, X, y = _fixture_screen()
        where = "synthetic fixtures"
    else:
        if not datasets.db_path(data).exists():
            _print(f"No collected database in {data}; run with --fixtures, or collect first (docs/TUNING.md).", out)
            return EXIT_NO_DATA
        jobs = datasets.jobs_by_id(datasets.db_path(data))
        groups = {k: datasets.load_jsonl(data / f"labels_{k}.jsonl") for k in ("eligibility", "yoe", "family")}
        fit_rows = datasets.load_jsonl(data / "labels_fit.jsonl")
        X, y = np.zeros((0, len(ts.COMPONENTS))), np.zeros(0)
        if fit_rows:
            from ..config import Preferences, Settings
            from ..screen.profile import load_profile

            X, y, _ = ts.fit_matrix(fit_rows, jobs, datasets.companies_by_id(datasets.db_path(data)),
                                    profile=load_profile(Settings().profile_dir), prefs=Preferences(),
                                    now=_collection_time(jobs))
        where = str(data)
    parts = [f"## Screen tuning ({where})"]
    if groups.get("eligibility"):
        audit = ts.eligibility_audit(groups["eligibility"], jobs, splits=["dev", "test"])
        parts.append(report.audit_section("Eligibility gate", audit, [
            ("n", "n"), ("accuracy", "7-code accuracy"), ("gate_accuracy", "gate accuracy"),
            ("pass_recall", "eligible kept"), ("false_rejects", "false rejects"), ("false_accepts", "false accepts")]))
        parts.append("Test confusion (rows truth, columns prediction):\n\n"
                     + report.confusion_table(audit["test"]["confusion"]))
    if groups.get("yoe"):
        audit = ts.yoe_audit(groups["yoe"], jobs, splits=["dev", "test"])
        parts.append(report.audit_section("Years of experience", audit, [
            ("n", "n"), ("exact", "exact"), ("gate_accuracy", "gate accuracy"), ("missed", "missed"),
            ("wrong_value", "wrong value"), ("gate_false_rejects", "gate false rejects")]))
    if groups.get("family"):
        audit = ts.family_audit(groups["family"], jobs, splits=["dev", "test"])
        parts.append(report.audit_section("Job family", audit, [
            ("n", "n"), ("accuracy", "accuracy"), ("keep_accuracy", "keep/drop accuracy"), ("errors", "errors")]))
    if len(y) >= 10:
        res = ts.fit_cross_validation(X, y, k=5, repeats=args.repeats, seed=args.seed)
        summ = ts.summarize_fit_cv(res, reps=args.bootstrap)
        parts.append(report.fit_section(summ))
        thr = ts.tune_threshold(100 * X @ ts.DEFAULT_WEIGHTS, y)
        parts.append(
            f"Learnable components here: {', '.join(res['free'])} (the others are constant in the data).\n"
            f"F1-optimal `min_score` on all labels with the current weights: {thr:g}. "
            f"Proposed: weights {'unchanged' if ts.PROPOSED_WEIGHTS is None else ts.PROPOSED_WEIGHTS}, "
            f"`min_score` {ts.DEFAULT_MIN_SCORE:g} -> {ts.PROPOSED_MIN_SCORE:g}.")
    if len(parts) == 1:
        _print(f"No labels found in {where}; see docs/TUNING.md for the label files.", out)
        return EXIT_NO_DATA
    _print("\n\n".join(parts) if args.report else "\n\n".join(p.replace("### ", "") for p in parts), out)
    return 0


def run_verify(args: argparse.Namespace, out: Any) -> int:
    data = Path(args.data)
    syn = tv.load_synthetic(datasets.FIXTURES_DIR / "verify_cases.jsonl", now=args.now)
    real: list[tv.Case] = []
    if not args.fixtures and (data / "verify_signals.jsonl").exists() and (data / "labels_verify.jsonl").exists():
        real = tv.load_real(data / "verify_signals.jsonl", data / "labels_verify.jsonl")
    cases = real + syn
    parts = [f"## Verify tuning ({len(real)} cached real jobs, {len(syn)} synthetic cases)"]
    for split in ("dev", "test", "all"):
        part = [c for c in cases if split == "all" or c.split == split]
        if not part:
            continue
        parts.append(f"### {split}\n\n" + report.verify_section("current", tv.evaluate(part)) + "\n\n"
                     + report.verify_section("proposed", tv.evaluate(part, tv.PROPOSED["weights"],
                                                                     tv.PROPOSED["thresholds"])))
    dev = [c for c in cases if c.split == "dev"]
    if dev and not args.no_search:
        best = tv.tune(dev, seed=args.seed, n_random=1500, stale_days=180, stale_reposts=3)
        parts.append("Dev-tuned table for reference (not the proposal; see docs/TUNING.md for why): "
                     f"weights {best['weights']}, thresholds {best['thresholds']}.")
    parts.append(f"Proposed: weights {tv.PROPOSED['weights']}, thresholds {tv.PROPOSED['thresholds']}.")
    _print("\n\n".join(parts) if args.report else "\n\n".join(p.replace("### ", "") for p in parts), out)
    return 0


def main(argv: list[str] | None = None, out: Any = None) -> int:
    parser = argparse.ArgumentParser(prog="python -I -m jobpilot.tuning", description=__doc__.split("\n\n")[0])
    parser.add_argument("stage", choices=["screen", "verify"])
    parser.add_argument("--report", action="store_true", help="markdown, aggregates only")
    parser.add_argument("--data", default=str(datasets.QUALITY_DIR), help="folder with labels and the database")
    parser.add_argument("--fixtures", action="store_true", help="use the synthetic fixtures only")
    parser.add_argument("--repeats", type=int, default=10, help="repeats of the 5-fold nested CV (screen)")
    parser.add_argument("--bootstrap", type=int, default=1000, help="bootstrap resamples for the CIs (screen)")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--no-search", action="store_true", help="verify: skip the reference search")
    args = parser.parse_args(argv)
    args.now = datetime(2026, 12, 17, 6, 0, tzinfo=timezone.utc)     # synthetic cases give ages in days anyway
    out = out or sys.stdout
    if hasattr(out, "reconfigure"):
        out.reconfigure(encoding="utf-8", errors="replace")
    return run_screen(args, out) if args.stage == "screen" else run_verify(args, out)


if __name__ == "__main__":
    raise SystemExit(main())
