"""The quality datasets: in sync with their builders, big enough, split by template, synthetic and fictional."""
from __future__ import annotations

import json
import re
from collections import Counter

from jobpilot.inbox import rules
from jobpilot.quality import common, datagen
from jobpilot.schema import ENUMS

PLATFORMS = (set(rules.ATS_DOMAINS) | set(rules.JOB_ALERT_DOMAINS) |
             {"linkedin.com", "google.com", "googlemail.com", "calendly.com", "goodtime.io", "zoom.us",
              "modernloop.io", "teamtailor.com", "icims.com", "lever.co", "greenhouse.com", "unsubscribe.gem.com",
              "github.com", "github.io", "glassdoor.co.in"})
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
URL_HOST = re.compile(r"https?://([^/\s\"'<>)]+)")


def _allowed(host: str) -> bool:
    host = host.lower().rstrip(".")
    return host.endswith(".example") or host in ("example.com", "example") or host.endswith(".example.com") \
        or any(host == d or host.endswith("." + d) for d in PLATFORMS) or host == "news.example"


def test_the_files_match_what_the_builders_make() -> None:
    assert datagen.stale() == [], "run `python -I -m jobpilot.quality.datagen` and commit the datasets"


def test_inbox_dataset_size_labels_and_splits() -> None:
    rows = common.load_jsonl("inbox")
    assert len([r for r in rows if r["split"] in ("dev", "test")]) >= 200
    labels = set(ENUMS[("messages", "classification")])
    seen = {r["label"] for r in rows}
    assert labels <= seen and seen - labels == {"ignored"}
    for split in ("dev", "test"):
        assert labels <= {r["label"] for r in rows if r["split"] == split}, f"a label is missing from {split}"
    by_group = {}
    for r in rows:
        assert by_group.setdefault(r["group"], r["split"]) == r["split"], f"template {r['group']} spans two splits"
    assert sum(r["injection"] for r in rows if r["split"] == "test") >= 8
    assert all(r["postings"] for r in rows if r["label"] == "job_alert")
    assert all(r["code"] for r in rows if r["label"] == "verification_code")


def test_people_and_writing_datasets() -> None:
    people = common.load_jsonl("people")
    assert len(people) >= 40 and {r["split"] for r in people} == {"dev", "test"}
    assert all(r["expect"]["deciders"] for r in people), "every company has someone to put first"
    writing = common.load_jsonl("writing")
    kinds = Counter((r["kind"], r["split"]) for r in writing)
    assert all(kinds[(k, s)] >= 5 for k in ("outreach", "form", "resume") for s in ("dev", "test"))


def test_only_fictional_domains_and_no_owner_data() -> None:
    for name in ("inbox", "people", "writing"):
        text = json.dumps(common.load_jsonl(name), ensure_ascii=False)
        bad = sorted({h for h in EMAIL.findall(text) + URL_HOST.findall(text) if not _allowed(h)})
        assert bad == [], f"{name}: addresses or links outside .example / the job platforms: {bad[:10]}"
        assert "profile/facts.yaml" not in text
