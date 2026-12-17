"""Task queue (CONTRACTS §13): enqueue + dedupe, claim order and races, leases, complete/fail/block/defer."""
from __future__ import annotations

from datetime import timedelta

import pytest
from ops_fakes import FakeStore
from test_runtime_helpers import NOW, iso, local_store, make_settings, seed_job, seed_opportunity

from jobpilot.agent import queue


@pytest.fixture(params=["local", "fake"])
def store(request, tmp_path):
    if request.param == "fake":
        yield FakeStore(owner_id="test-owner")
        return
    s = local_store(tmp_path, make_settings(tmp_path))
    yield s
    s.close()


def test_enqueue_writes_a_ready_row_and_dedupes(store):
    row = queue.enqueue(store, "collect", priority=40, run_after=NOW)
    assert row["status"] == "queued" and row["attempts"] == 0 and row["max_attempts"] == 3
    assert row["priority"] == 40 and row["payload"] == {} and row["opportunity_id"] is None
    assert queue.enqueue(store, "collect", run_after=NOW) is None                      # same type, no opportunity
    assert queue.enqueue(store, "collect", run_after=NOW, dedupe=False) is not None
    _, job = seed_job(store)
    opp = seed_opportunity(store, job)
    a = queue.enqueue(store, "verify", opportunity_id=opp["id"], payload={"by": "owner"}, run_after=NOW)
    assert a["opportunity_id"] == opp["id"] and a["payload"] == {"by": "owner"}
    assert queue.enqueue(store, "verify", opportunity_id=opp["id"], run_after=NOW) is None
    assert queue.enqueue(store, "research", opportunity_id=opp["id"], run_after=NOW) is not None
    queue.complete(store, a["id"], {"ok": True})
    assert queue.enqueue(store, "verify", opportunity_id=opp["id"], run_after=NOW) is not None   # done: no longer open


def test_enqueue_rejects_unknown_types(store):
    with pytest.raises(ValueError, match="unknown task type"):
        queue.enqueue(store, "tweet", run_after=NOW)


def test_claim_takes_priority_then_oldest_and_skips_future_tasks(store):
    low = queue.enqueue(store, "report", priority=10, run_after=NOW - timedelta(hours=2), dedupe=False)
    old = queue.enqueue(store, "collect", priority=60, run_after=NOW - timedelta(hours=1), dedupe=False)
    new = queue.enqueue(store, "inbox", priority=60, run_after=NOW - timedelta(minutes=5), dedupe=False)
    future = queue.enqueue(store, "notify", priority=99, run_after=NOW + timedelta(minutes=5), dedupe=False)
    order = []
    while (t := queue.claim(store, runner="r1", now=NOW)) is not None:
        order.append(t["id"])
        assert t["status"] == "running" and t["locked_by"] == "r1" and t["attempts"] == 1
        assert t["locked_at"].startswith("2026-12-16T06:30:00")
    assert order == [old["id"], new["id"], low["id"]]
    assert queue.get(store, future["id"])["status"] == "queued"
    assert queue.claim(store, runner="r1", now=NOW + timedelta(minutes=6))["id"] == future["id"]


def test_claim_filters_by_type(store):
    queue.enqueue(store, "collect", run_after=NOW)
    b = queue.enqueue(store, "report", run_after=NOW)
    assert queue.claim(store, runner="r", types=["report"], now=NOW)["id"] == b["id"]
    assert queue.claim(store, runner="r", types=["report"], now=NOW) is None
    assert queue.claim(store, runner="r", types=[], now=NOW) is None


def test_claim_loses_a_race_and_takes_the_next_task():
    store = FakeStore(owner_id="test-owner")
    first = queue.enqueue(store, "collect", priority=90, run_after=NOW)
    second = queue.enqueue(store, "report", priority=10, run_after=NOW)

    def other_runner(table, where, values):          # another runner claims `first` between select and update
        if table == "tasks" and where.get("id") == first["id"] and values.get("status") == "running":
            store.before_update = None
            store.update("tasks", {"id": first["id"]}, {"status": "running", "locked_by": "r2"})

    store.before_update = other_runner
    got = queue.claim(store, runner="r1", now=NOW)
    assert got["id"] == second["id"] and got["locked_by"] == "r1"
    assert queue.get(store, first["id"])["locked_by"] == "r2"


def test_expired_leases_are_queued_again_or_failed(store):
    a = queue.enqueue(store, "collect", run_after=NOW)
    b = queue.enqueue(store, "report", run_after=NOW)
    queue.claim(store, runner="crashed", now=NOW, types=["collect"])
    queue.claim(store, runner="crashed", now=NOW, types=["report"])
    store.update("tasks", {"id": b["id"]}, {"attempts": 3})                 # last attempt
    assert queue.expire_leases(store, now=NOW + timedelta(minutes=19), lease_minutes=20) == 0
    assert queue.expire_leases(store, now=NOW + timedelta(minutes=21), lease_minutes=20) == 2
    ta, tb = queue.get(store, a["id"]), queue.get(store, b["id"])
    assert ta["status"] == "queued" and ta["locked_by"] is None and "lease expired" in ta["error"]
    assert tb["status"] == "failed" and "lease expired after 3 attempt(s)" in tb["error"]
    again = queue.claim(store, runner="r2", now=NOW + timedelta(minutes=22))     # claim expires leases itself
    assert again["id"] == a["id"] and again["attempts"] == 2


def test_fail_backs_off_exponentially_then_fails(store):
    t = queue.enqueue(store, "verify", run_after=NOW)
    t = queue.claim(store, runner="r", now=NOW)
    queue.fail(store, t["id"], "boom", now=NOW)
    row = queue.get(store, t["id"])
    assert row["status"] == "queued" and row["error"] == "boom" and row["locked_by"] is None
    assert row["run_after"].startswith(iso(NOW + timedelta(minutes=2))[:19])          # 2^1 minutes
    assert queue.claim(store, runner="r", now=NOW + timedelta(minutes=1)) is None
    t = queue.claim(store, runner="r", now=NOW + timedelta(minutes=2))
    queue.fail(store, t["id"], "boom again", now=NOW + timedelta(minutes=2))
    assert queue.get(store, t["id"])["run_after"].startswith(iso(NOW + timedelta(minutes=6))[:19])   # + 2^2
    t = queue.claim(store, runner="r", now=NOW + timedelta(minutes=6))
    assert t["attempts"] == 3
    queue.fail(store, t["id"], "still broken", now=NOW + timedelta(minutes=6))
    assert queue.get(store, t["id"])["status"] == "failed"


def test_fail_without_retry_and_secret_scrubbing(store):
    t = queue.enqueue(store, "send", run_after=NOW)
    queue.claim(store, runner="r", now=NOW)
    queue.fail(store, t["id"], "HTTP 401 Bearer abcdefghijklmnop0123456789 rejected", retry=False, now=NOW)
    row = queue.get(store, t["id"])
    assert row["status"] == "failed" and "abcdefghijklmnop" not in row["error"] and "[redacted]" in row["error"]


def test_complete_block_defer_cancel(store):
    a = queue.enqueue(store, "collect", run_after=NOW)
    queue.claim(store, runner="r", now=NOW)
    queue.complete(store, a["id"], {"new": 3, "ids": list(range(100))})
    done = queue.get(store, a["id"])
    assert done["status"] == "done" and done["result"]["new"] == 3 and len(done["result"]["ids"]) == 20
    b = queue.enqueue(store, "verify", run_after=NOW)
    queue.claim(store, runner="r", now=NOW)
    queue.block(store, b["id"], "module jobpilot.verify not available yet")
    assert queue.get(store, b["id"])["status"] == "blocked"
    queue.complete(store, b["id"], {"late": True})                       # a blocked task is not resurrected
    assert queue.get(store, b["id"])["status"] == "blocked"
    c = queue.enqueue(store, "send", run_after=NOW)
    claimed = queue.claim(store, runner="r", now=NOW)
    assert claimed["attempts"] == 1
    queue.defer(store, c["id"], until=NOW + timedelta(hours=10), reason="quiet hours (21:00-08:00 Asia/Kolkata)")
    row = queue.get(store, c["id"])
    assert row["status"] == "queued" and row["attempts"] == 0 and row["locked_by"] is None
    assert row["result"]["deferred"].startswith("quiet hours") and row["result"]["until"].startswith("2026-12-16T16:30")
    queue.cancel(store, c["id"], "opportunity closed")
    assert queue.get(store, c["id"])["status"] == "cancelled"
    assert queue.counts(store)["done"] == 1


def test_get_unknown_task():
    with pytest.raises(LookupError):
        queue.get(FakeStore(), 404)
