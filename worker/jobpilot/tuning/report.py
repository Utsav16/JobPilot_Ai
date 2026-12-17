"""Markdown for tuning results. Aggregates only: counts and metrics, never posting text, titles or job ids, so the
output can be pasted into docs/TUNING.md without carrying real postings out of `data/quality/`."""
from __future__ import annotations

from collections.abc import Sequence
from typing import Any


def pct(x: float | None, digits: int = 1) -> str:
    return "n/a" if x is None or x != x else f"{100 * x:.{digits}f}%"


def num(x: float | None, digits: int = 3) -> str:
    return "n/a" if x is None or x != x else f"{x:.{digits}f}"


def table(header: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    """A GitHub-style markdown table."""
    lines = ["| " + " | ".join(str(h) for h in header) + " |", "|" + "---|" * len(header)]
    lines += ["| " + " | ".join(str(c) for c in r) + " |" for r in rows]
    return "\n".join(lines)


def confusion_table(conf: dict[str, Any], *, row_name: str = "truth \\ predicted") -> str:
    """Rows = truth, columns = prediction (`metrics.confusion` or `tuning.verify.evaluate` shapes)."""
    cols = conf.get("verdicts") or conf["labels"]
    return table([row_name, *cols], [[lab, *row] for lab, row in zip(conf["labels"], conf["matrix"])])


def audit_section(title: str, audit: dict[str, Any], keys: Sequence[tuple[str, str]]) -> str:
    """One table: a row per split, a column per (metric key, label); list values are shown as their length."""
    rows = []
    for split, res in audit.items():
        cells = []
        for key, _ in keys:
            v = res.get(key)
            cells.append(len(v) if isinstance(v, list) else pct(v) if isinstance(v, float) else v)
        rows.append([split, *cells])
    return f"### {title}\n\n" + table(["split", *(label for _, label in keys)], rows)


def fit_section(summary: dict[str, Any]) -> str:
    """Held-out fit metrics (defaults vs tuned) with bootstrap CIs."""
    p, ci = summary["point"], summary["ci95"]

    def cell(k: str) -> str:
        lo, hi = ci[k]
        return f"{num(p[k])} [{num(lo)}, {num(hi)}]"

    rows = [["NDCG@10", cell("ndcg_default"), cell("ndcg_tuned"), cell("ndcg_diff")],
            ["AUC (fit ≥ 2)", cell("auc_default"), cell("auc_tuned"), cell("auc_diff")],
            ["F1 (fit ≥ 2)", cell("f1_default"), cell("f1_tuned"), cell("f1_diff")],
            ["F1, current weights + tuned min_score", cell("f1_default"),
             cell("f1_default_weights_tuned_threshold"), cell("f1_threshold_only_diff")]]
    return (f"### Fit ranking (held-out, {summary['repeats']}× repeated 5-fold nested CV, n = {summary['n']})\n\n"
            + table(["metric", "current", "tuned", "difference"], rows))


def verify_section(name: str, ev: dict[str, Any]) -> str:
    head = (f"**{name}** — n = {ev['n']}, accuracy {pct(ev['accuracy'])} (strict {pct(ev['strict_accuracy'])}), "
            f"scam recall {pct(ev['scam_recall'])}, real called scam {pct(ev['real_called_scam'])}, "
            f"non-real called verified: {ev['not_real_called_verified']}")
    return head + "\n\n" + confusion_table(ev["confusion"], row_name="label \\ verdict")


__all__ = ["audit_section", "confusion_table", "fit_section", "num", "pct", "table", "verify_section"]
