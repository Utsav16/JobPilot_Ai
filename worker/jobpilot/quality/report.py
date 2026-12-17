"""The quality report: one markdown file for people and one JSON file for machines (and CI)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .common import StageResult

_ORDER = ("dev", "test", "fresh", "sim", "all")


def _fmt(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float):
        return f"{value:.3f}".rstrip("0").rstrip(".") if abs(value) < 1000 else f"{value:.0f}"
    return str(value)


def _status(m: dict[str, Any]) -> str:
    if m["passed"] is None:
        return "info" if m["target"] is None else "n/a"
    return "PASS" if m["passed"] else "FAIL"


def markdown(report: dict[str, Any]) -> str:
    """The report as markdown: a summary, then per stage the metrics per split, then failure examples."""
    lines = ["# JobPilot quality report", "",
             f"Generated {report['generated_at']} · {report['summary']}", "",
             "Synthetic data only (fictional people and companies, `.example` domains, the fake offline model). "
             "These numbers check the logic, not real-world reply rates; see docs/QUALITY.md.", ""]
    for stage in report["stages"].values():
        lines += [f"## {stage['stage']} ({'all gates pass' if stage['ok'] else 'GATE FAILED'}, "
                  f"{stage['seconds']:.1f} s)", "", "| metric | split | value | target | n | result |",
                  "|---|---|---|---|---|---|"]
        metrics = sorted(stage["metrics"], key=lambda m: (_ORDER.index(m["split"]) if m["split"] in _ORDER else 9))
        seen: list[str] = []
        for name in [m["name"] for m in stage["metrics"]]:
            if name not in seen:
                seen.append(name)
        for name in seen:
            for m in [x for x in metrics if x["name"] == name]:
                target = "" if m["target"] is None else f"{m['op']} {_fmt(m['target'])}"
                detail = f" ({m['detail']})" if m.get("detail") else ""
                lines.append(f"| {name}{detail} | {m['split']} | {_fmt(m['value'])} | {target} | {m['n']} | "
                             f"{_status(m)} |")
        lines.append("")
        extra = {k: v for k, v in stage["info"].items() if k in ("failing_seeds", "bandit", "ranker", "totals",
                                                                  "playbook_evals", "planted_by_kind_test")}
        for key, value in extra.items():
            lines.append(f"- {key}: `{json.dumps(value, default=str)[:900]}`")
        if extra:
            lines.append("")
        if stage["failures"]:
            lines.append(f"Failure examples ({stage['failures_total']} in all, first 25):")
            lines.append("")
            for f in stage["failures"][:25]:
                lines.append(f"- [{f['split']}] {f['case']}: {f['what']}")
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def write(report: dict[str, Any], out_dir: Path) -> dict[str, str]:
    """Write `quality-report.md` and `quality-report.json` into `out_dir`; returns their paths."""
    out_dir.mkdir(parents=True, exist_ok=True)
    md, js = out_dir / "quality-report.md", out_dir / "quality-report.json"
    md.write_text(markdown(report), encoding="utf-8")
    js.write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    return {"markdown": str(md), "json": str(js)}


def stage_dict(result: StageResult) -> dict[str, Any]:
    return result.as_dict()


__all__ = ["markdown", "stage_dict", "write"]
