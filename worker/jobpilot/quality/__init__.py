"""Quality harness: per-stage labelled synthetic datasets, measurable targets and CI gates (docs/QUALITY.md).

    report = jobpilot.quality.run(settings, stages=None, out_dir=None)      # markdown + JSON report
    python -I -m jobpilot quality [--stage S] [--split dev|test|fresh] [--runs N] [--out DIR]

Stages (each returns metrics per split with a target and PASS/FAIL; `gate` metrics are asserted on the held-out
split by `worker/tests/test_quality_gates.py`):
- inbox:    classification, verification codes, injection, alert extraction (`quality.inbox`);
- people:   decision-makers in the top 2, email-status rules, LinkedIn and robots.txt (`quality.people`);
- writing:  outreach, application answers and resumes, honest and lying writers (`quality.writing`);
- agent:    a seeded property simulation of the always-on agent and its safety invariants (`quality.agent_sim`);
- learning: the bandit, the ranker and lessons against a hidden ground truth (`quality.learning`).

Everything runs offline in a throwaway sandbox (the fake model, the fictional owner of `profile.example/`, synthetic
data, no real HTTP: `common.no_network`). The settings passed in only choose the default report folder
(`<data_dir>/quality-report/`); results do not depend on the owner's configuration, profile or data.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .common import StageResult, no_network, quiet_logs, sandbox

STAGES: tuple[str, ...] = ("inbox", "people", "writing", "agent", "learning")
DEFAULT_RUNS = 300            # agent simulation runs (the CI gate uses fewer)
DEFAULT_SEEDS = 20            # learning simulation seeds


def run_stage(name: str, settings: Any, *, split: str | None = None, runs: int | None = None,
              seeds: int | None = None) -> StageResult:
    """One stage in the sandbox `settings` (see `sandbox`)."""
    if name == "inbox":
        from . import inbox
        return inbox.run(settings, split=split)
    if name == "people":
        from . import people
        return people.run(settings, split=split)
    if name == "writing":
        from . import writing
        return writing.run(settings, split=split)
    if name == "agent":
        from . import agent_sim
        return agent_sim.run(settings, runs=runs or DEFAULT_RUNS)
    if name == "learning":
        from . import learning
        return learning.run(settings, seeds=seeds or DEFAULT_SEEDS)
    raise ValueError(f"unknown stage {name!r}; choose from {', '.join(STAGES)}")


def run(settings: Any, *, stages: list[str] | tuple[str, ...] | None = None, out_dir: Any = None,
        split: str | None = None, runs: int | None = None, seeds: int | None = None) -> dict[str, Any]:
    """Run the stages (all by default), write `quality-report.md` + `.json` into `out_dir`, return the report.

    `split` limits dataset stages to one split ("dev", "test", "fresh"); `runs` and `seeds` size the simulations.
    Raises ValueError for an unknown stage. Never touches the network or the owner's data."""
    from . import report as report_mod

    names = list(stages or STAGES)
    for name in names:
        if name not in STAGES:
            raise ValueError(f"unknown stage {name!r}; choose from {', '.join(STAGES)}")
    started = time.perf_counter()
    results: dict[str, Any] = {}
    with sandbox(settings) as box, no_network() as attempts, quiet_logs():
        for name in names:
            results[name] = run_stage(name, box, split=split, runs=runs, seeds=seeds).as_dict()
    gates = [m for s in results.values() for m in s["metrics"] if m["gate"]]
    failed = [f"{s['stage']}.{m['name']}[{m['split']}]" for s in results.values() for m in s["metrics"]
              if m["gate"] and m["passed"] is False]
    report = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "stages": results, "ok": not failed and not attempts, "failed": failed,
              "network_attempts": len(attempts), "seconds": round(time.perf_counter() - started, 1),
              "summary": (f"{len(gates) - len(failed)}/{len(gates)} gated metrics pass"
                          + (f"; failing: {', '.join(failed[:8])}" if failed else "")
                          + f"; {len(attempts)} network attempt(s)")}
    folder = Path(out_dir) if out_dir is not None else Path(settings.data_dir) / "quality-report"
    report["files"] = report_mod.write(report, folder)
    return report


__all__ = ["DEFAULT_RUNS", "DEFAULT_SEEDS", "STAGES", "run", "run_stage"]
