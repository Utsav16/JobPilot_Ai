"""Resume studio (resume.tailor): fact selection, rewrites only from fact text, keywords, one page, versions."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from ai_fakes import JD, MemoryStore, make_settings, seed_company, seed_job
from jobpilot import rag, resume
from jobpilot.ai.types import ProviderError
from jobpilot.rag.profile import load_profile
from jobpilot.resume import pdf as pdf_mod
from jobpilot.resume.tailor import check_rewrite
from test_apply_common import NOW, use_llm

TEXT2SQL_REWRITE = ("Built an LLM assistant turning plain-English insurance-claims questions into SQL over 12 tables, "
                    "cutting answer time 55%")


@pytest.fixture(autouse=True)
def no_browser(monkeypatch):
    monkeypatch.setattr(pdf_mod, "find_browser", lambda: None)


def _world(tmp_path, description: str = JD):
    settings = make_settings(tmp_path)
    store = MemoryStore()
    rag.ingest_profile(store, settings)
    job = seed_job(store, seed_company(store), description=description)
    return settings, store, job


def test_tailor_builds_a_true_one_page_draft_version(tmp_path) -> None:
    settings, store, job = _world(tmp_path)
    out = resume.tailor(store, settings, job_id=job["id"], now=NOW)
    assert re.fullmatch(r"2026-12-17-acme-freight-\d+", out["version"]) and out["status"] == "draft"
    assert out["reused"] is False and out["pdf"] is None and out["family"] == "fde"
    row = store.select("resume_versions", {"id": out["resume_version_id"]})[0]
    assert row["status"] == "draft" and row["job_id"] == job["id"] and row["fact_ids"] == out["fact_ids"]
    html_path = Path(out["html"])
    assert html_path.parent == Path(settings.data_dir) / "resumes" and html_path.is_file()
    html = html_path.read_text(encoding="utf-8")
    assert re.findall(r'data-fact="([^"]+)"', html) == out["fact_ids"]
    usable = {f.id for f in load_profile(settings).usable()}
    assert set(out["fact_ids"]) <= usable and "<table" not in html and "<img" not in html
    checks = out["checks"]
    assert set(checks) >= {"facts", "numbers_ok", "keywords", "pages", "ok"}
    assert checks["facts"] == {"ok": True, "unsupported": []} and checks["numbers_ok"] and checks["ok"]
    assert checks["pages"] <= 1 and checks["pages_source"] == "estimate" and checks["single_column"]
    assert {"python", "sql", "llm", "logistics"} <= set(checks["keywords"]["present"])
    assert {"kubernetes", "terraform"} <= set(checks["keywords"]["missing"])
    assert any("kubernetes" in s and "not claimed" in s for s in out["suggestions"])
    assert "Kubernetes" not in html and "Terraform" not in html
    assert checks["pdf"] == {"ok": False, "skipped": True, "reason": "no Edge/Chrome found"}
    note = [e for e in store.tables["events"] if e["type"] == "note"][-1]
    assert note["payload"]["kind"] == "resume_tailored" and note["payload"]["resume_version_id"] == row["id"]


def test_reruns_reuse_an_unchanged_version_and_changes_get_a_new_unique_name(tmp_path) -> None:
    settings, store, job = _world(tmp_path)
    first = resume.tailor(store, settings, job_id=job["id"], now=NOW)
    again = resume.tailor(store, settings, job_id=job["id"], now=NOW)
    assert again["reused"] and again["resume_version_id"] == first["resume_version_id"]
    assert len(store.tables["resume_versions"]) == 1
    store.update("jobs", {"id": job["id"]}, {"title": "AI Solutions Engineer"})
    changed = resume.tailor(store, settings, job_id=job["id"], now=NOW)
    assert changed["version"] == first["version"] + "-2" and not changed["reused"]


def test_rewrites_are_kept_only_when_they_add_nothing(tmp_path, monkeypatch) -> None:
    settings, store, job = _world(tmp_path)
    bullets = {"bullets": [
        {"fact_id": "acme-text2sql", "text": TEXT2SQL_REWRITE},
        {"fact_id": "shipco-dashboard", "text": "Built a Kubernetes-based nightly ETL plus web dashboard for 25 warehouse supervisors"},
        {"fact_id": "acme-anomaly", "text": "Detected posting anomalies across 5M+ ledger transactions before month-end close"},
        {"fact_id": "ghost-fact", "text": "Led a team of 12 engineers at Google"},
    ]}
    llm = use_llm(monkeypatch, tailor=bullets)
    out = resume.tailor(store, settings, job_id=job["id"], now=NOW)
    html = Path(out["html"]).read_text(encoding="utf-8")
    assert TEXT2SQL_REWRITE in html and "Kubernetes" not in html and "5M+" not in html and "Google" not in html
    assert "Built a nightly pipeline and web dashboard" in html                  # rejected rewrite: fact's own text
    checks = out["checks"]
    assert checks["rewrites"]["accepted"] == 1 and checks["facts"]["ok"] and checks["numbers_ok"] and checks["ok"]
    reasons = {r["fact_id"]: r["reason"] for r in checks["rewrites"]["rejected"]}
    assert reasons["shipco-dashboard"] == "skills not in the fact: kubernetes"
    assert reasons["acme-anomaly"].startswith("numbers not in the fact: 5")
    assert "ghost-fact" not in reasons
    assert any(c.startswith("Reworded \"Built an LLM assistant") for c in out["changes"])
    assert [t for t, _ in llm.calls] == ["tailor", "check"]
    tailor_prompt = llm.calls[0][1]
    assert "<untrusted source=\"job post\">" in tailor_prompt and "[acme-text2sql]" in tailor_prompt


def test_rewrites_fall_back_when_the_fact_checker_says_no_or_cannot_run(tmp_path, monkeypatch) -> None:
    settings, store, job = _world(tmp_path)
    use_llm(monkeypatch, tailor={"bullets": [{"fact_id": "acme-text2sql", "text": TEXT2SQL_REWRITE}]},
            check={"results": [{"index": 1, "supported": False, "reason": "adds 'cutting'"}]})
    out = resume.tailor(store, settings, job_id=job["id"], now=NOW)
    assert out["checks"]["rewrites"]["accepted"] == 0
    assert out["checks"]["rewrites"]["rejected"][0]["reason"] == "llm: adds 'cutting'"
    assert TEXT2SQL_REWRITE not in Path(out["html"]).read_text(encoding="utf-8")
    settings2, store2, job2 = _world(tmp_path / "b")
    use_llm(monkeypatch, tailor={"bullets": [{"fact_id": "acme-text2sql", "text": TEXT2SQL_REWRITE}]},
            check=ProviderError("checker down", retryable=False))
    out2 = resume.tailor(store2, settings2, job_id=job2["id"], now=NOW)
    assert out2["checks"]["rewrites"]["accepted"] == 0 and out2["checks"]["ok"]
    assert out2["checks"]["rewrites"]["rejected"][0]["reason"] == "fact check unavailable"


def test_one_page_is_enforced_with_the_printed_pdf(tmp_path, monkeypatch) -> None:
    settings, store, job = _world(tmp_path)
    pages = iter([2, 1])

    def fake_run(cmd, **kw):
        target = next(c for c in cmd if c.startswith("--print-to-pdf=")).split("=", 1)[1]
        Path(target).write_bytes(b"%PDF-1.7\n1 0 obj << /Type /Pages /Count " + str(next(pages)).encode()
                                 + b" >> endobj\n")
    monkeypatch.setattr(pdf_mod, "find_browser", lambda: "C:/fake/msedge.exe")
    monkeypatch.setattr(pdf_mod, "_run", fake_run)
    out = resume.tailor(store, settings, job_id=job["id"], now=NOW)
    assert out["checks"]["pages"] == 1 and out["checks"]["pages_source"] == "pdf" and out["checks"]["ok"]
    assert out["pdf"] and Path(out["pdf"]).name == f"resume-{out['version']}.pdf" and Path(out["pdf"]).is_file()
    assert any(c.startswith("Left out") and "one page" in c for c in out["changes"])
    assert not list((Path(settings.data_dir) / "resumes").glob("*.draft.*"))


def test_unmet_requirements_become_suggestions_and_private_facts_stay_out(tmp_path) -> None:
    settings, store, job = _world(tmp_path, description="AI Engineer.\nRequirements\n- Must have 5+ years of Rust and "
                                                         "published NeurIPS papers.\n- Python and evals.")
    data = yaml.safe_load((settings.profile_dir / "facts.yaml").read_text(encoding="utf-8"))
    data["facts"].append({"id": "secret-metric", "org": "Acme Finance", "role": "Data Analyst",
                          "period": "2024-07..2025-09", "text": "Internal confidential project codename Falcon.",
                          "public": False})
    (settings.profile_dir / "facts.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    out = resume.tailor(store, settings, job_id=job["id"], now=NOW)
    html = Path(out["html"]).read_text(encoding="utf-8")
    assert "Rust" not in html and "NeurIPS" not in html and "5+ years" not in html and "Falcon" not in html
    assert "rust" in out["checks"]["keywords"]["missing"] and "secret-metric" not in out["fact_ids"]
    assert any("rust" in s for s in out["suggestions"])


def test_the_rewrite_rules() -> None:
    fact = next(f for f in load_profile(make_settings_tmp()).facts if f.id == "acme-text2sql")
    assert check_rewrite(fact, TEXT2SQL_REWRITE) is None
    assert check_rewrite(fact, "Built an LLM assistant over 25 tables") == "numbers not in the fact: 25"
    assert check_rewrite(fact, "Built an LLM assistant on Kubernetes") == "skills not in the fact: kubernetes"
    assert check_rewrite(fact, "Led strategy for the whole company roadmap globally") == \
        "too many words that are not in the fact"


def make_settings_tmp():
    import tempfile

    return make_settings(Path(tempfile.mkdtemp()))


def test_tailor_errors(tmp_path) -> None:
    settings, store, _ = _world(tmp_path)
    with pytest.raises(ValueError, match="job 999 not found"):
        resume.tailor(store, settings, job_id=999)


def test_v1_build_still_works(tmp_path) -> None:
    settings, store, job = _world(tmp_path)
    out = resume.build(store, settings, job_id=job["id"], out_dir=tmp_path / "v1")
    assert out["checks"]["truth"]["ok"] and re.fullmatch(r"fde-\d+-[0-9a-f]{8}", out["version"])
