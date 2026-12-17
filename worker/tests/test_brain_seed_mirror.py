"""Version-0 playbooks are mirrored into the `playbooks` table so the dashboard can show what is in use."""
from __future__ import annotations

from jobpilot.brain import playbooks as pb
from jobpilot.config import load_settings
from jobpilot.store.local import LocalStore


def _store(tmp_path):
    settings = load_settings(data_dir=tmp_path, llm={"provider": "fake"})
    return settings, LocalStore(settings, path=tmp_path / "t.sqlite3")


def test_mirror_seeds_is_idempotent_and_follows_promotion(tmp_path):
    settings, store = _store(tmp_path)
    try:
        names = pb.known(settings)
        assert pb.mirror_seeds(store, settings) == len(names)
        assert pb.mirror_seeds(store, settings) == 0                       # idempotent
        rows = store.select("playbooks", {"version": 0})
        assert {r["name"] for r in rows} == set(names) and {r["status"] for r in rows} == {"active"}
        name = names[0]
        assert pb.active(store, settings, name)["source"] == "seed"        # the file, not the mirror row
        assert [v["version"] for v in pb.versions(store, settings, name)] == [0]   # no duplicate version 0
        # a promoted version 1 retires the mirror
        store.insert("playbooks", [{"name": name, "version": 1, "content": pb.seed(settings, name)["content"] +
                                    "\n- Keep it short.", "status": "active", "parent_version": 0}])
        assert pb.mirror_seeds(store, settings) == 1
        assert store.select("playbooks", {"name": name, "version": 0})[0]["status"] == "retired"
        assert pb.active(store, settings, name)["version"] == 1
    finally:
        store.close()
