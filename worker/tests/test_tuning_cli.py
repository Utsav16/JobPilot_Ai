"""`python -I -m jobpilot.tuning <screen|verify>` on the synthetic fixtures (offline)."""
from __future__ import annotations

import io

from jobpilot.tuning.__main__ import EXIT_NO_DATA, main


def run(*argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return main(list(argv), out=out), out.getvalue()


def test_screen_on_fixtures_reports_every_stage():
    code, text = run("screen", "--fixtures", "--report", "--repeats", "1", "--bootstrap", "50")
    assert code == 0
    for heading in ("### Eligibility gate", "### Years of experience", "### Job family", "### Fit ranking"):
        assert heading in text
    assert "min_score` 50 -> 50" in text and "job_id" not in text          # 55 -> 50 applied 17 Dec 2026


def test_verify_on_fixtures_compares_current_and_proposed():
    code, text = run("verify", "--fixtures", "--report", "--no-search")
    assert code == 0 and "**current**" in text and "**proposed**" in text and "0 cached real jobs" in text
    assert "| label \\ verdict |" in text and "syn-" not in text                 # aggregates only, no case ids


def test_screen_without_data_says_what_to_do(tmp_path):
    code, text = run("screen", "--data", str(tmp_path))
    assert code == EXIT_NO_DATA and "--fixtures" in text
