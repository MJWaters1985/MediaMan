import os
import tempfile

os.environ.setdefault("MEDIAMAN_CONFIG", tempfile.mkdtemp())

import pytest  # noqa: E402

from app import config, db, main, organizer  # noqa: E402


def _item(tmp_path, name="Old Name.mkv"):
    src = tmp_path / "movies" / name
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_bytes(b"x" * 10)
    dst = tmp_path / "movies" / "Film (2000)" / "Film (2000).mkv"
    config.update({"movies_dir": str(tmp_path / "movies"), "downloads_dir": str(tmp_path / "dl")})
    iid = db.x("INSERT INTO items(path,source,kind,status,proposed_path,size) VALUES(?,?,?,?,?,?)",
               (str(src), "scan", "movie", "proposed", str(dst), 10))
    return iid, str(src), str(dst)


@pytest.mark.parametrize("status", ["running", "paused"])
def test_no_rename_while_transcoding(tmp_path, status):
    iid, src, _ = _item(tmp_path)
    jid = db.x("INSERT INTO jobs(path,status) VALUES(?,?)", (src, status))
    with pytest.raises(ValueError, match="being transcoded"):
        organizer.apply_item(iid)
    assert os.path.exists(src)
    db.x("DELETE FROM jobs WHERE id=?", (jid,))


def test_rename_carries_queued_job(tmp_path):
    iid, src, dst = _item(tmp_path, "Queued.mkv")
    jid = db.x("INSERT INTO jobs(path,status) VALUES(?,?)", (src, "queued"))
    organizer.apply_item(iid)
    assert db.one("SELECT path FROM jobs WHERE id=?", (jid,))["path"] == dst
    assert main._item_out(db.one("SELECT * FROM items WHERE id=?", (iid,)))["job"]["status"] == "queued"
    db.x("DELETE FROM jobs WHERE id=?", (jid,))


def test_work_files_not_scanned(tmp_path):
    d = tmp_path / "lib" / "Film (2000)"
    (d / ".Film (2000).mediaman-work").mkdir(parents=True)
    for f in ("Film (2000).mkv", ".Film (2000).mediaman.mkv", ".Film (2000).mediaman-work/ref0.mkv"):
        (d / f).write_bytes(b"x")
    assert [os.path.basename(p) for p in organizer.walk_videos(str(tmp_path / "lib"))] == ["Film (2000).mkv"]


def test_opening_db_does_not_requeue_running_jobs():
    jid = db.x("INSERT INTO jobs(path,status) VALUES(?,?)", ("/x.mkv", "running"))
    db._conn = None                     # a second process opening the database
    db.conn()
    assert db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "running"
    db.requeue_interrupted()            # what the server does at startup
    assert db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "queued"
    db.x("DELETE FROM jobs WHERE id=?", (jid,))


def test_queue_paused_at_startup_when_resume_is_off():
    from app import config, transcode
    config.update({"queue_paused": False, "resume_queue_on_startup": True})
    transcode.startup_queue_policy()
    assert transcode.worker.paused is False                       # default: carries on
    config.update({"resume_queue_on_startup": False})
    transcode.startup_queue_policy()
    assert transcode.worker.paused is True                        # off: comes back paused
    config.update({"queue_paused": False, "resume_queue_on_startup": True})



def test_leftover_work_folders_are_removed(tmp_path):
    import os
    import time
    from app import db, transcode
    lib = tmp_path / "lib"
    keepers, orphans = [], []
    for name, active, old in (("Busy", True, True), ("Gone", False, True), ("Fresh", False, False)):
        d = lib / f"{name} (2000)"
        d.mkdir(parents=True)
        src = d / f"{name} (2000).mkv"
        src.write_bytes(b"x")
        wd = transcode.workdir_for(str(src))
        os.makedirs(wd)
        open(os.path.join(wd, "c00000.obu"), "wb").write(b"y" * 1000)
        if old:
            t = time.time() - 3 * 86400
            os.utime(os.path.join(wd, "c00000.obu"), (t, t))
        if active:
            db.x("INSERT INTO jobs(path, status, created) VALUES(?, 'queued', ?)", (str(src), time.time()))
        (orphans if (old and not active) else keepers).append(wd)
    n, freed = transcode.sweep_workdirs([str(lib)])
    assert n == 1 and freed == 1000
    assert all(not os.path.exists(w) for w in orphans) and all(os.path.isdir(w) for w in keepers)
    db.x("DELETE FROM jobs WHERE path LIKE ?", (str(lib) + "%",))


def test_skipped_job_removes_its_chunks(tmp_path, monkeypatch):
    import asyncio
    import os
    from app import db, probe, transcode
    src = tmp_path / "Film (2001).mkv"
    src.write_bytes(b"x")
    wd = transcode.workdir_for(str(src))
    os.makedirs(wd)
    open(os.path.join(wd, "c00000.hevc"), "wb").write(b"z" * 5000)
    monkeypatch.setattr(probe, "ffprobe", lambda *a, **k: {})
    monkeypatch.setattr(probe, "summarize", lambda d: {})
    monkeypatch.setattr(transcode, "make_plan", lambda p, s, f: {"transcode": False, "reason": "kept as is",
                                                                 "workdir": wd})
    jid = db.x("INSERT INTO jobs(path, status, created) VALUES(?, 'running', 0)", (str(src),))
    asyncio.run(transcode.worker._run(jid, str(src), False))
    assert db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "skipped"
    assert not os.path.exists(wd)


def test_retried_job_is_not_still_cancelled(tmp_path, monkeypatch):
    """Cancel a queued job, then Retry it: it must run, not stop itself at its first step ("cancelled")."""
    import asyncio
    from fastapi.testclient import TestClient
    from app import transcode
    w = transcode.worker
    monkeypatch.setattr(w, "paused", False)
    monkeypatch.setattr(transcode, "in_window", lambda: True)
    started = []

    async def fake_run(job):
        started.append((job["id"], job["id"] in w.cancelled))
    monkeypatch.setattr(w, "run", fake_run)
    db.x("UPDATE jobs SET status='done' WHERE status IN ('queued','running','paused')")
    jid = db.x("INSERT INTO jobs(path, status, created) VALUES(?, 'queued', 0)", (str(tmp_path / "F (2001).mkv"),))
    c = TestClient(main.app)
    assert c.post(f"/api/jobs/{jid}/cancel").status_code == 200
    assert c.post(f"/api/jobs/{jid}/retry").status_code == 200

    async def go():
        await w.tick()
        await asyncio.sleep(0)
    asyncio.run(go())
    assert started == [(jid, False)]
    w.tasks.pop(jid, None)


def test_retry_waits_for_the_cancelled_run_to_stop(tmp_path, monkeypatch):
    import asyncio
    from app import transcode
    w = transcode.worker
    monkeypatch.setattr(w, "paused", False)
    monkeypatch.setattr(transcode, "in_window", lambda: True)
    db.x("UPDATE jobs SET status='done' WHERE status IN ('queued','running','paused')")
    jid = db.x("INSERT INTO jobs(path, status, created) VALUES(?, 'queued', 0)", (str(tmp_path / "G (2002).mkv"),))
    before = config.get("concurrent_jobs")
    config.update({"concurrent_jobs": 2})                       # a free slot, so only the guard can hold it back

    async def go():
        old = asyncio.get_running_loop().create_future()      # the cancelled run, still stopping
        w.tasks[jid] = old
        w.cancelled.add(jid)
        await w.tick()
        assert w.tasks[jid] is old and jid in w.cancelled     # not started twice, old run still told to stop
        assert db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "queued"
        old.cancel()
        w.tasks.pop(jid, None)
        w.cancelled.discard(jid)
    try:
        asyncio.run(go())
    finally:
        config.update({"concurrent_jobs": before})


def _v1_work(tmp_path, **extra):
    import json
    from app import transcode
    src = tmp_path / "H (2012).mkv"
    src.write_bytes(b"x" * 100)
    s = {"fps": 23.976, "fps_rational": "24000/1001"}
    plan = {"workdir": transcode.workdir_for(str(src)), "codec": "hevc"}
    os.makedirs(plan["workdir"])
    st = os.stat(src)
    state = {"v": 1, "src": [st.st_size, int(st.st_mtime)], "codec": "hevc", "chunk": transcode.chunk_frames(s),
             "sig": transcode.worker._settings_sig(s, "hevc"), "src_frames": 9000, "crf": 20,
             "vmaf": {"crf": 20}, "chunks": [2877, 2877], **extra}
    json.dump(state, open(os.path.join(plan["workdir"], "state.json"), "w"))
    for i in range(2):
        open(os.path.join(plan["workdir"], f"c{i:05d}.hevc"), "wb").write(b"z")
    return str(src), s, plan


def test_old_version_chunks_are_offered_for_reuse(tmp_path):
    from app import transcode
    src, s, plan = _v1_work(tmp_path)
    st = transcode.worker._load_state(src, s, plan)
    assert st["v"] == 2 and st["old_chunks"] == [2877, 2877] and st["old_frames"] == 9000
    assert "src_frames" not in st and "chunks" not in st and st["vmaf"] == {"crf": 20}   # frames are read again
    assert os.path.exists(os.path.join(plan["workdir"], "c00001.hevc"))


@pytest.mark.parametrize("extra", [{"joined": True}, {"codec": "av1"}, {"sig": "other settings"}])
def test_old_version_work_that_cant_be_checked_is_removed(tmp_path, extra):
    from app import transcode
    src, s, plan = _v1_work(tmp_path, **extra)
    st = transcode.worker._load_state(src, s, plan)
    assert "old_chunks" not in st and not os.path.exists(os.path.join(plan["workdir"], "c00000.hevc"))
