import os
import tempfile
import time

os.environ.setdefault("MEDIAMAN_CONFIG", tempfile.mkdtemp())

from fastapi.testclient import TestClient  # noqa: E402

from app import db, main  # noqa: E402

GB = 1_000_000_000


def _job(status, orig=0, new=0, finished=None):
    return db.x("INSERT INTO jobs(path, status, orig_size, new_size, created, finished) VALUES(?,?,?,?,?,?)",
                (f"/m/{status}-{time.monotonic_ns()}.mkv", status, orig, new, 0, finished or time.time()))


def _fresh():
    db.x("DELETE FROM jobs")
    db.x("DELETE FROM totals")


def test_clearing_finished_jobs_keeps_the_totals():
    _fresh()
    _job("done", 10 * GB, 3 * GB)
    _job("done", 5 * GB, 4 * GB)
    _job("skipped", 8 * GB, 8 * GB)
    _job("failed")
    q = _job("queued")
    c = TestClient(main.app)
    before = c.get("/api/status").json()["totals"]
    assert (before["completed"], before["saved_bytes"]) == (2, 8 * GB)
    assert c.delete("/api/jobs").status_code == 200
    assert [r["id"] for r in db.q("SELECT id FROM jobs")] == [q]
    after = c.get("/api/status").json()["totals"]
    assert (after["completed"], after["saved_bytes"]) == (2, 8 * GB)
    _job("done", 6 * GB, 2 * GB)          # later results add to the kept ones
    assert db.totals()["saved_bytes"] == 12 * GB
    c.delete("/api/jobs")
    assert (db.totals()["completed"], db.totals()["saved_bytes"]) == (3, 12 * GB)


def test_clearing_only_unfinished_statuses_adds_nothing():
    _fresh()
    _job("done", 10 * GB, 3 * GB)
    _job("cancelled")
    TestClient(main.app).delete("/api/jobs?status=cancelled,failed")
    assert db.totals()["completed"] == 1 and db.one("SELECT COUNT(*) n FROM jobs")["n"] == 1
    db.clear_jobs(["done"])
    db.clear_jobs(["done"])               # clearing again doesn't count anything twice
    assert (db.totals()["completed"], db.totals()["saved_bytes"]) == (1, 7 * GB)


def test_reset_starts_the_totals_from_zero():
    _fresh()
    _job("done", 10 * GB, 3 * GB, finished=time.time() - 60)
    db.clear_jobs(["done"])
    _job("done", 4 * GB, 1 * GB, finished=time.time() - 60)    # still in the list, finished before the reset
    c = TestClient(main.app)
    t = c.post("/api/totals/reset").json()
    assert (t["completed"], t["saved_bytes"]) == (0, 0) and t["since"]
    _job("done", 9 * GB, 2 * GB)
    assert (db.totals()["completed"], db.totals()["saved_bytes"]) == (1, 7 * GB)
    c.delete("/api/jobs")                 # the job from before the reset isn't counted when it's cleared either
    assert (db.totals()["completed"], db.totals()["saved_bytes"]) == (1, 7 * GB)


def test_clear_ignores_unknown_statuses():
    _fresh()
    q = _job("queued")
    TestClient(main.app).delete("/api/jobs?status=queued,running")
    assert db.one("SELECT id FROM jobs")["id"] == q
