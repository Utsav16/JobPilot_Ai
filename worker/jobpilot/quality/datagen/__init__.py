"""Builders for the quality datasets (`jobpilot/quality/data/*.jsonl`). Deterministic: same code, same files.

    python -I -m jobpilot.quality.datagen            # rewrite the JSONL files
    python -I -m jobpilot.quality.datagen --check    # exit 1 when the files differ from what the code builds

Everything is synthetic: fictional people and companies, `.example` domains, the fictional owner of
`profile.example/`. Job-site and ATS sender domains are the platforms' real ones (they are what the inbox rules
recognise); no real person's address appears anywhere.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import inbox, people, writing

DATASETS = {"inbox": inbox.build, "people": people.build, "writing": writing.build}


def generated() -> dict[str, list[dict[str, Any]]]:
    """{dataset name: rows} as the code builds them."""
    return {name: fn() for name, fn in DATASETS.items()}


def dumps(rows: list[dict[str, Any]]) -> str:
    return "".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows)


def build_all(out_dir: Path | None = None) -> dict[str, int]:
    """Write every dataset; returns {name: rows}."""
    from ..common import DATA_DIR

    folder = Path(out_dir or DATA_DIR)
    folder.mkdir(parents=True, exist_ok=True)
    out = {}
    for name, rows in generated().items():
        (folder / f"{name}.jsonl").write_text(dumps(rows), encoding="utf-8", newline="\n")
        out[name] = len(rows)
    return out


def stale(out_dir: Path | None = None) -> list[str]:
    """Datasets whose file differs from what the code builds (empty = in sync)."""
    from ..common import DATA_DIR

    folder = Path(out_dir or DATA_DIR)
    bad = []
    for name, rows in generated().items():
        path = folder / f"{name}.jsonl"
        if not path.exists() or path.read_text(encoding="utf-8") != dumps(rows):
            bad.append(name)
    return bad


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -I -m jobpilot.quality.datagen", description=__doc__.split("\n")[0])
    parser.add_argument("--check", action="store_true", help="only check that the files are up to date")
    args = parser.parse_args(argv)
    if args.check:
        bad = stale()
        print("datasets: up to date" if not bad else f"datasets: out of date: {', '.join(bad)} (rebuild them)")
        return 1 if bad else 0
    for name, n in build_all().items():
        print(f"datasets: {name}.jsonl {n} rows")
    return 0


if __name__ == "__main__":      # pragma: no cover
    sys.exit(main())


__all__ = ["DATASETS", "build_all", "dumps", "generated", "main", "stale"]
