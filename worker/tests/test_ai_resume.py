"""Resume: fact selection, truth (no invented text), ATS HTML, 2-page fit, PDF via headless browser, gap report."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from ai_fakes import MemoryStore, make_settings, seed_company, seed_job
from jobpilot import rag, resume
from jobpilot import resume as resume_mod
from jobpilot.rag.html import html_to_text
from jobpilot.rag.profile import load_profile
from jobpilot.resume import pdf as pdf_mod
from jobpilot.resume.checks import check_bullets, check_truth
from jobpilot.resume.select import Bullet, format_period, make_bullet


@pytest.fixture(autouse=True)
def no_browser(monkeypatch):
    monkeypatch.setattr(resume_mod, "find_browser", lambda: None)


def _world(tmp_path):
    settings = make_settings(tmp_path)
    store = MemoryStore()
    rag.ingest_profile(store, settings)
    job = seed_job(store, seed_company(store))
    return settings, store, job


def test_build_for_a_job_maps_every_bullet_to_a_fact(tmp_path):
    settings, store, job = _world(tmp_path)
    out = resume.build(store, settings, job_id=job["id"], family="fde", out_dir=tmp_path / "out")
    html = Path(out["html"]).read_text(encoding="utf-8")
    assert re.fullmatch(r"fde-\d+-[0-9a-f]{8}", out["version"]) and out["pdf"] is None
    usable = {f.id for f in load_profile(settings).usable()}
    mapped = re.findall(r'data-fact="([^"]+)"', html)
    assert mapped and set(mapped) <= usable and mapped == out["fact_ids"]
    checks = out["checks"]
    assert checks["ok"] and checks["truth"]["ok"] and checks["extraction"]["ok"] and checks["length"]["ok"]
    assert checks["pdf"] == {"ok": False, "skipped": True, "reason": "no Edge/Chrome found"}
    assert {"kubernetes", "terraform"} <= set(checks["gaps"]["missing"]) and "sql" in checks["gaps"]["covered"]
    text = html_to_text(html)
    assert "Asha Rao" in text and "asha.rao@example.com" in text and "Jul 2024 – Sep 2025" in text
    assert "<table" not in html and "<img" not in html and "default-src 'none'" in html
    assert any(e["type"] == "note" and e["payload"]["kind"] == "resume_built" for e in store.tables["events"])


def test_bullets_are_only_trimmed_fact_text():
    profile_fact = next(f for f in load_profile(make_settings_tmp()).facts if f.id == "acme-text2sql")
    bullet = make_bullet(profile_fact)
    assert bullet.startswith("Built an LLM assistant") and "answer time down 55%" in bullet and bullet.endswith(".")
    long = make_bullet(profile_fact, limit=60)
    assert len(long) <= 61 and profile_fact.text.startswith(long.rstrip(".").split(" (")[0][:40])


def make_settings_tmp():
    import tempfile
    return make_settings(Path(tempfile.mkdtemp()))


def test_truth_check_rejects_invented_text_and_unknown_facts(tmp_path):
    profile = load_profile(make_settings(tmp_path))
    ok = [Bullet("acme-text2sql", "Built an LLM assistant that answers plain-English insurance-claims questions in SQL.")]
    assert check_truth(ok, profile)["ok"]
    bad = [Bullet("acme-text2sql", "Built an LLM assistant at Google used by 500 analysts."),
           Bullet("not-a-fact", "Anything.")]
    res = check_truth(bad, profile)
    assert not res["ok"] and len(res["issues"]) == 2
    assert "500" in res["issues"][0]["reason"] and "google" in res["issues"][0]["reason"]


def test_private_facts_never_appear(tmp_path):
    settings, store, job = _world(tmp_path)
    data = yaml.safe_load((settings.profile_dir / "facts.yaml").read_text(encoding="utf-8"))
    data["facts"].append({"id": "secret-metric", "org": "Acme Finance", "role": "Data Analyst",
                          "period": "2024-07..2025-09", "text": "Internal confidential project codename Falcon.",
                          "public": False})
    (settings.profile_dir / "facts.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    out = resume.build(store, settings, job_id=job["id"], out_dir=tmp_path / "o")
    assert "Falcon" not in Path(out["html"]).read_text(encoding="utf-8") and "secret-metric" not in out["fact_ids"]


def test_long_profiles_are_trimmed_to_two_pages(tmp_path):
    settings, store, job = _world(tmp_path)
    data = yaml.safe_load((settings.profile_dir / "facts.yaml").read_text(encoding="utf-8"))
    for i in range(60):
        data["facts"].append({"id": f"extra-{i}", "org": f"Org {i % 6}", "role": "Engineer",
                              "period": f"20{10 + i % 6}-01..20{11 + i % 6}-01",
                              "text": f"Delivered integration project number {i} using Python and SQL across "
                                      f"several warehouse sites with careful testing and documentation.",
                              "metrics": [f"{i + 5} sites"], "tags": ["python", "sql"]})
    (settings.profile_dir / "facts.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    out = resume.build(store, settings, job_id=job["id"], out_dir=tmp_path / "o")
    assert out["checks"]["length"]["ok"] and out["checks"]["length"]["pages_estimate"] <= 2.0
    assert len(out["fact_ids"]) < 64 and out["checks"]["truth"]["ok"]


def test_pdf_is_printed_with_headless_browser_when_available(tmp_path, monkeypatch):
    settings, store, job = _world(tmp_path)
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        target = next(c for c in cmd if c.startswith("--print-to-pdf=")).split("=", 1)[1]
        Path(target).write_bytes(b"%PDF-1.7\n% fake\n")
    monkeypatch.setattr(resume_mod, "find_browser", lambda: "C:/fake/msedge.exe")
    monkeypatch.setattr(pdf_mod, "_run", fake_run)
    out = resume.build(store, settings, job_id=job["id"], out_dir=tmp_path / "o")
    cmd = calls[0]
    assert cmd[0] == "C:/fake/msedge.exe" and "--headless=new" in cmd and "--no-pdf-header-footer" in cmd
    assert any(c.startswith("--user-data-dir=") for c in cmd) and cmd[-1].startswith("file:")
    assert out["pdf"] and Path(out["pdf"]).read_bytes().startswith(b"%PDF-") and out["checks"]["pdf"]["ok"]


def test_bullet_quality_flags_weak_bullets(tmp_path):
    profile = load_profile(make_settings(tmp_path))
    res = check_bullets([Bullet("x", "Responsible for various reports."),
                         Bullet("acme-anomaly", "Flagged unusual claim payments across 250k claims a quarter before "
                                                "month-end close (manual review time down 35%).")], profile)
    assert res["weak"][0] == {"fact_id": "x", "missing": ["action", "number", "how"]} and len(res["weak"]) == 1


def test_base_resume_and_errors(tmp_path):
    settings, store, _ = _world(tmp_path)
    base = resume.build(store, settings, family="aie", out_dir=tmp_path / "o")
    assert base["version"].startswith("aie-base-") and base["checks"]["gaps"]["requirements"] == []
    with pytest.raises(ValueError):
        resume.build(store, settings, job_id=999, out_dir=tmp_path / "o")
    with pytest.raises(ValueError):
        resume.build(store, settings, family="astronaut", out_dir=tmp_path / "o")


def test_period_formatting():
    assert format_period("2024-07..2025-09") == "Jul 2024 – Sep 2025"
    assert format_period("2025-10..present") == "Oct 2025 – Present" and format_period(None) == ""
