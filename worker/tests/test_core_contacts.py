"""LinkedIn Connections.csv import and the event log."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from core_helpers import FIXTURES, local_store

from jobpilot import events
from jobpilot.contacts import import_linkedin_csv, read_connections, relink_contacts, summary, warm_companies

CSV = FIXTURES / "linkedin_connections.csv"


@pytest.fixture()
def store(tmp_path):
    s = local_store(tmp_path)
    yield s
    s.close()


def test_reads_rows_after_the_notes_preamble():
    rows = read_connections(CSV)
    assert rows[0]["First Name"] == "Priya" and rows[0]["Company"] == "Acme AI, Inc."
    assert len(rows) == 5


def test_import_matches_companies_by_normalised_name(store):
    acme = store.insert("companies", [{"name": "Acme AI"}])[0]
    assert import_linkedin_csv(store, CSV) == 3                  # duplicate and blank lines are skipped
    people = {c["name"]: c for c in store.select("contacts")}
    assert set(people) == {"Priya Sharma", "Karan Mehta", "Li Wei"}
    assert people["Priya Sharma"]["company_id"] == acme["id"]    # "Acme AI, Inc." == "Acme AI"
    assert people["Karan Mehta"]["email"] == "karan@acme-ai.example"
    assert people["Karan Mehta"]["linkedin_url"] == "https://www.linkedin.com/in/karan-mehta-demo"   # normalised
    assert people["Li Wei"]["company_id"] is None and "company: Untracked Corp" in people["Li Wei"]["notes"]
    assert {c["warm_path"] for c in people.values()} == {"direct connection"}
    assert {c["source"] for c in people.values()} == {"connections_csv"}
    assert people["Priya Sharma"]["role"] == "Engineering Manager"
    assert warm_companies(store) == {acme["id"]: 2}


def test_reimport_is_idempotent_and_relinks_new_companies(store):
    import_linkedin_csv(store, CSV)
    assert import_linkedin_csv(store, CSV) == 0
    assert store.count("contacts") == 3
    untracked = store.insert("companies", [{"name": "Untracked Corp."}])[0]
    assert relink_contacts(store) == 1
    assert store.select("contacts", {"name": "Li Wei"})[0]["company_id"] == untracked["id"]
    assert summary(store) == {"connections": 3, "linked_to_companies": 1}


def test_merges_with_an_existing_team_page_contact(store):
    acme = store.insert("companies", [{"name": "Acme AI"}])[0]
    store.insert("contacts", [{"company_id": acme["id"], "name": "Karan M.", "email": "karan@acme-ai.example",
                               "source": "team_page", "notes": "Wrote the agents blog post"}])
    import_linkedin_csv(store, CSV)
    karan = store.select("contacts", {"email": "karan@acme-ai.example"})
    assert len(karan) == 1
    k = karan[0]
    assert k["warm_path"] == "direct connection" and k["linkedin_url"].endswith("karan-mehta-demo")
    assert k["source"] == "team_page" and k["notes"] == "Wrote the agents blog post" and k["name"] == "Karan M."


def test_rejects_files_that_are_not_the_export(tmp_path, store):
    bad = tmp_path / "other.csv"
    bad.write_text("Name,Email\nA,a@example.com\n", encoding="utf-8")
    with pytest.raises(ValueError, match="header row not found"):
        import_linkedin_csv(store, bad)


def test_handles_a_utf8_bom(tmp_path, store):
    path = tmp_path / "Connections.csv"
    path.write_text("﻿First Name,Last Name,URL,Email Address,Company,Position,Connected On\n"
                    "Zoë,Ng,https://www.linkedin.com/in/zoe-demo,,Beta,CTO,01 Jan 2026\n", encoding="utf-8")
    assert import_linkedin_csv(store, path) == 1
    assert store.select("contacts")[0]["name"] == "Zoë Ng"


# --------------------------------------------------------------------------------------------- events
def test_event_log_validates_type_and_serialises_payload(store):
    events.log(store, "note", text="hello", when=datetime(2026, 12, 16, tzinfo=timezone.utc), tags={"a"})
    e = store.select("events")[0]
    assert e["type"] == "note" and e["payload"] == {"text": "hello", "when": "2026-12-16 00:00:00+00:00",
                                                   "tags": ["a"]}
    with pytest.raises(ValueError, match="unknown event type"):
        events.log(store, "exploded")


def test_event_log_redacts_secrets(store):
    events.log(store, "error", stage="collect", api_key="AIzaSyD-very-secret-value-123456",
               error="401 from https://x.example with Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.sig12345",
               nested={"refresh_token": "1//0abcdefghijklmnopqrstuvwxyz", "ok": "fine"}, source="lever:acme")
    p = store.select("events")[0]["payload"]
    assert p["api_key"] == "[redacted]" and p["nested"] == {"refresh_token": "[redacted]", "ok": "fine"}
    assert "eyJ" not in p["error"] and "[redacted]" in p["error"] and p["source"] == "lever:acme"
