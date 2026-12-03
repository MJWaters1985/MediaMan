import datetime as dt
import os
import tempfile

os.environ["MEDIAMAN_CONFIG"] = tempfile.mkdtemp()

from app import config, transcode  # noqa: E402


def S(**kw):
    base = {"vcodec": "h264", "width": 1920, "height": 1080, "fps": 24, "bit_depth": 8, "bpp": 0.16,
            "hdr": False, "dovi": False, "dv_profile": None, "hdr10plus": False, "mastering": False, "cll": [0, 0],
            "mediaman": False, "audio": [{"codec": "aac", "channels": 2}],
            "subs": [{"codec": "mov_text"}, {"codec": "eia_608"}, {"codec": "subrip"}], "duration": 60}
    base.update(kw)
    return base


UHD = dict(vcodec="hevc", width=3840, height=2160, bit_depth=10, bpp=0.44, hdr=True, mastering=True,
           color_transfer="smpte2084", color_primaries="bt2020", color_space="bt2020nc", cll=[1000, 400])


def test_defaults_match_remux_goals():
    assert config.get("target_codec") == "auto" and config.get("preferred_backend") == "software"
    assert config.get("hdr_policy") == "transcode" and config.get("max_height") == 0


def test_codec_per_title():
    assert transcode.codec_for(S()) == "av1"
    assert transcode.codec_for(S(**UHD)) == "av1"                         # HDR10 → AV1
    assert transcode.codec_for(S(**UHD, dovi=True, dv_profile=7)) == "hevc"  # DV → HEVC 8.1
    assert transcode.codec_for(S(**UHD, hdr10plus=True)) == "hevc"         # HDR10+ → HEVC


def test_assess_rules():
    assert transcode.assess(S())[0]
    assert transcode.assess(S(**UHD))[0]                                   # 88 Mb/s HDR10 remux
    assert transcode.assess(S(**UHD, dovi=True, dv_profile=7, dv_el="MEL"))[0]
    ok, why = transcode.assess(S(**UHD, dovi=True, dv_profile=7, dv_el="FEL"))   # default: FEL left alone
    assert not ok and "full enhancement layer" in why and "FEL" in why
    assert transcode.assess(S(**UHD, dovi=True, dv_profile=7, dv_el="FEL"), force=True)[0]
    assert not transcode.assess(S(**UHD, dovi=True, dv_profile=7))[0]      # layer type unknown: left alone
    assert transcode.assess(S(**UHD, dovi=True, dv_profile=8))[0]
    config.update({"dv_policy": "convert"})
    assert transcode.assess(S(**UHD, dovi=True, dv_profile=7, dv_el="FEL"))[0]
    config.update({"dv_policy": "mel_only"})
    assert not transcode.assess(S(**UHD, dovi=True, dv_profile=5))[0]      # no HDR10 base layer
    assert not transcode.assess(S(vcodec="hevc", bpp=0.08))[0]             # already efficient
    assert not transcode.assess(S(bpp=0.02))[0]
    assert not transcode.assess(S(mediaman=True))[0]
    config.update({"target_codec": "av1"})
    assert not transcode.assess(S(**UHD, hdr10plus=True))[0]               # AV1 would drop HDR10+
    config.update({"target_codec": "auto", "hdr_policy": "skip"})
    assert not transcode.assess(S(**UHD))[0]
    config.update({"hdr_policy": "transcode", "dv_policy": "skip"})
    assert not transcode.assess(S(**UHD, dovi=True, dv_profile=8))[0]
    config.update({"dv_policy": "mel_only"})


def test_software_args_keep_hdr():
    a = transcode._software_args("av1", 10, 30, S(**UHD))
    j = " ".join(a)
    assert "libsvtav1" in j and "yuv420p10le" in j and "content-light=1000,400" in j and "-dolbyvision 0" in j
    h = " ".join(transcode._software_args("hevc", 10, 20, S(**UHD, dovi=True, dv_profile=7, vbitrate=88_000_000)))
    assert "libx265" in h and "hdr10=1" in h and "vbv-maxrate=88000" in h and "-dolbyvision 0" in h and "main10" in h
    sample = " ".join(transcode._software_args("hevc", 10, 20, S(**UHD, dovi=True), full=False))
    assert "-dolbyvision 0" in sample and "vbv" not in sample


def test_command_streams_and_scaling():
    transcode.hw.update(detected=True, device="/dev/dri/renderD128")
    config.update({"max_height": 720})
    cmd = transcode.build_command("/in.mp4", "/out.mkv", S(), "qsv", "hevc", "hw")
    j = " ".join(cmd)
    assert "-c:s:0 srt" in j and "0:s:1" not in j and "-map 0:s:2 -c:s:1 copy" in j
    assert "scale_vaapi=w=1280:h=720:format=nv12,hwmap=derive_device=qsv,format=qsv" in j
    assert "hevc_qsv" in j and "-fps_mode passthrough" in j
    config.update({"max_height": 0})
    cmd = transcode.build_command("/in.mkv", "/out.mkv", S(**UHD), "software", "av1", "sw", 27)
    j = " ".join(cmd)
    assert "-crf 27" in j and "-color_trc smpte2084" in j and "scale" not in j


def test_hevc_gets_light_levels_explicitly():
    """Disc remuxes often keep MaxCLL/MaxFALL only in the container; x265 must be told them."""
    args = " ".join(transcode._software_args("hevc", 10, 20, S(**UHD)))
    assert "max-cll=1000,400" in args
    assert "max-cll" not in " ".join(transcode._software_args("hevc", 10, 20, S(**dict(UHD, cll=[0, 0]))))
    assert "max-cll" not in " ".join(transcode._software_args("hevc", 10, 20, S()))          # SDR
    assert "content-light=1000,400" in " ".join(transcode._software_args("av1", 10, 30, S(**UHD)))


def test_lost_light_levels_are_refused():
    exp = {"hdr": True, "transfer": "smpte2084", "mastering": True, "cll": True}
    good = {"color_transfer": "smpte2084", "mastering": True, "cll": [1000, 400]}
    assert transcode.hdr_problem(exp, good) is None
    assert "light levels" in transcode.hdr_problem(exp, dict(good, cll=[0, 0]))
    assert transcode.hdr_problem(dict(exp, cll=False), dict(good, cll=[0, 0])) is None      # source had none


def test_hdr_verification():
    exp = {"hdr": True, "transfer": "smpte2084", "mastering": True, "dovi": True, "hdr10plus": False}
    good = {"color_transfer": "smpte2084", "mastering": True, "dovi": True}
    assert transcode.hdr_problem(exp, good) is None
    assert "transfer" in transcode.hdr_problem(exp, dict(good, color_transfer="bt709"))
    assert "Dolby" in transcode.hdr_problem(exp, dict(good, dovi=False))
    assert "mastering" in transcode.hdr_problem(exp, dict(good, mastering=False))


def test_downloads_are_protected(tmp_path):
    dl = tmp_path / "dl"
    (dl / "x").mkdir(parents=True)
    config.update({"downloads_dir": str(dl)})
    assert transcode.protected(str(dl / "x" / "a.mkv"))
    assert not transcode.protected(str(tmp_path / "media" / "a.mkv"))
    assert transcode.enqueue(str(dl / "x" / "a.mkv")) is None


def test_window():
    config.update({"transcode_window": "23:00-06:00"})
    assert transcode.in_window(dt.datetime(2026, 1, 1, 2, 0))
    assert not transcode.in_window(dt.datetime(2026, 1, 1, 12, 0))
    config.update({"transcode_window": ""})
    assert transcode.in_window(dt.datetime(2026, 1, 1, 12, 0))


def test_settings_migration(tmp_path, monkeypatch):
    import json
    f = tmp_path / "settings.json"
    f.write_text(json.dumps({"target_codec": "hevc", "preferred_backend": "auto", "hdr_policy": "skip",
                             "movies_dir": "/x"}))
    monkeypatch.setattr(config, "SETTINGS_FILE", str(f))
    monkeypatch.setattr(config, "_settings", None)
    s = config.load()
    assert s["target_codec"] == "auto" and s["preferred_backend"] == "software" and s["hdr_policy"] == "transcode"
    assert s["movies_dir"] == "/x" and json.loads(f.read_text())["settings_version"] == 4


def test_hdr_crf_ceiling():
    assert transcode.crf_range("hevc", S(**UHD)) == (14, 22)
    assert transcode.crf_range("av1", S(**UHD)) == (16, 28)
    assert transcode.crf_range("av1", S()) == (16, 34)


def test_skipped_files_are_remembered(tmp_path):
    from app import db
    config.update({"downloads_dir": str(tmp_path / "dl")})
    f = tmp_path / "movie.mkv"
    f.write_bytes(b"x" * 100)
    transcode.remember_skip(str(f), "result only 9% smaller — kept original")
    assert transcode.skipped_before(str(f))
    assert transcode.enqueue(str(f)) is None                          # auto / queue-all
    jid = transcode.enqueue(str(f), retry_skipped=True)               # picked explicitly
    assert jid
    db.x("DELETE FROM jobs WHERE id=?", (jid,))
    assert transcode.enqueue(str(f), force=True)
    db.x("DELETE FROM jobs")
    f.write_bytes(b"y" * 120)                                         # file replaced → candidate again
    assert transcode.skipped_before(str(f)) is None
    assert transcode.enqueue(str(f))
    db.x("DELETE FROM jobs")


def test_chunked_plan_rules():
    transcode.TOOLS["mkvmerge"] = "/usr/bin/mkvmerge"
    base = S(**UHD, cfr=True, vduration=7200, fps=23.976, fps_rational="24000/1001")
    assert transcode.chunkable(base, "software", "av1")
    assert transcode.chunkable(dict(base, dovi=True), "software", "hevc")
    assert not transcode.chunkable(dict(base, dovi=True), "software", "av1")   # AV1 DV stays one encode
    assert not transcode.chunkable(dict(base, cfr=False), "software", "av1")   # VFR
    assert not transcode.chunkable(base, "vaapi", "hevc")                      # GPU
    cmd = transcode.chunk_command("/in.mkv", "/w/c1.obu", base, "av1", 24, 119.974021, 2877)
    j = " ".join(cmd)
    assert "-ss 119.974021" in j and "-frames:v 2877" in j and "-f obu" in j and "-an" in j
    assert "-ss" not in " ".join(transcode.chunk_command("/in.mkv", "/w/c0.obu", base, "av1", 24, None, 2877))


def test_single_pass_keeps_the_source_time_base():
    s = S(**UHD, cfr=True, vduration=7200, fps=23.976, fps_rational="24000/1001")
    j = " ".join(transcode.build_command("/in.mkv", "/out.mkv", s, "software", "av1", "sw", 24))
    assert "-fps_mode passthrough -enc_time_base:v demux" in j


def test_queue_pause_is_saved():
    transcode.worker.paused = True
    assert config.get("queue_paused") is True
    transcode.worker.paused = False
    assert config.get("queue_paused") is False


def test_dolby_vision_becomes_profile_8():
    exp = {"hdr": True, "transfer": "smpte2084", "dovi": True, "dv_profile": 8}
    good = {"color_transfer": "smpte2084", "dovi": True, "dv_profile": 8}
    assert transcode.hdr_problem(exp, good) is None
    assert "profile is 7" in transcode.hdr_problem(exp, dict(good, dv_profile=7))
    saved = transcode.TOOLS["dovi_tool"]
    transcode.TOOLS["dovi_tool"] = None
    try:
        ok, why = transcode.assess(S(**UHD, dovi=True, dv_profile=7, dv_el="MEL"))
        assert not ok and "dovi_tool" in why
    finally:
        transcode.TOOLS["dovi_tool"] = saved


def test_stalled_encoder_is_stopped(tmp_path, monkeypatch):
    """An encoder that keeps printing progress with a frozen frame count (an ffmpeg/SVT-AV1 deadlock) is killed."""
    import asyncio
    import time
    fake = tmp_path / "fake-ffmpeg"
    fake.write_text("#!/bin/sh\nwhile true; do printf 'frame=42\\nout_time_us=1000000\\nprogress=continue\\n'; "
                    "sleep 0.2; done\n")
    fake.chmod(0o755)
    monkeypatch.setattr(transcode, "STALL_SECONDS", 2)
    w = transcode.Worker()
    t0 = time.monotonic()
    ok, err = asyncio.run(w._ffmpeg(999, [str(fake)], 100))
    assert not ok and err.startswith(transcode.STALLED)
    assert time.monotonic() - t0 < 10
    assert w.procs[999].returncode is not None


def test_progressing_encoder_is_left_alone(tmp_path, monkeypatch):
    import asyncio
    fake = tmp_path / "fake-ffmpeg"
    fake.write_text("#!/bin/sh\ni=0\nwhile [ $i -lt 20 ]; do i=$((i+1)); printf 'frame=%s\\nprogress=continue\\n' $i; "
                    "sleep 0.2; done\nexit 0\n")
    fake.chmod(0o755)
    monkeypatch.setattr(transcode, "STALL_SECONDS", 2)
    ok, err = asyncio.run(transcode.Worker()._ffmpeg(998, [str(fake)], 100))
    assert ok, err


def test_new_defaults_dont_change_existing_installs(tmp_path, monkeypatch):
    """settings_version 3 changed four defaults; an older settings file that never stored them keeps the old ones."""
    import json
    f = tmp_path / "settings.json"
    f.write_text(json.dumps({"settings_version": 2, "movies_dir": "/x", "keep_originals": True}))
    monkeypatch.setattr(config, "SETTINGS_FILE", str(f))
    monkeypatch.setattr(config, "_settings", None)
    s = config.load()
    assert s["keep_originals"] is True                      # stored: untouched
    assert s["auto_transcode_imports"] is True and s["dv_policy"] == "convert"   # not stored: old behaviour
    assert s["device_path"] == "/dev/dri/renderD128"
    monkeypatch.setattr(config, "SETTINGS_FILE", str(tmp_path / "new.json"))      # a new install
    monkeypatch.setattr(config, "_settings", None)
    s = config.load()
    assert s["keep_originals"] is True and s["auto_transcode_imports"] is False
    assert s["dv_policy"] == "mel_only" and s["device_path"] == "" and s["encoder_priority"] == "low"
    assert s["setup_done"] is False and s["movies_dir"] == "/media/Movies"
    monkeypatch.setattr(config, "_settings", None)


def test_container_limits_and_av1_level(monkeypatch):
    lim = {"cpus": 24, "memory": 30 * 1024 ** 3}
    monkeypatch.setattr(transcode, "limits", lambda: lim)
    k4 = S(**UHD)
    assert transcode.svt_level(k4) == 5                     # 24 threads, 15 GB budget: level 5 (~8 GB at 4K)
    lim.update(cpus=4)
    assert transcode.svt_level(k4) == 2                     # few CPUs: low level whatever the memory
    lim.update(cpus=24, memory=8 * 1024 ** 3)
    assert transcode.svt_level(k4) == 2                     # 4 GB budget at 4K
    assert transcode.svt_level(S()) >= 4                    # 1080p needs far less
    config.update({"concurrent_jobs": 2})
    try:
        assert transcode.svt_level(k4) == 1                 # two jobs share the budget
    finally:
        config.update({"concurrent_jobs": 1})
    assert "lp=" in " ".join(transcode._software_args("av1", 10, 30, k4))


def test_limits_read_the_cgroup(monkeypatch, tmp_path):
    import builtins
    files = {"/sys/fs/cgroup/cpu.max": "400000 100000\n", "/sys/fs/cgroup/memory.max": str(6 * 1024 ** 3) + "\n"}
    real_open = builtins.open
    monkeypatch.setattr(builtins, "open", lambda p, *a, **k: __import__("io").StringIO(files[p]) if p in files
                        else real_open(p, *a, **k))
    lim = transcode.limits()
    assert lim["cpus"] <= 4 and lim["memory"] == 6 * 1024 ** 3


def test_encoders_run_at_low_priority():
    assert transcode._priority_prefix()[:3] == ["nice", "-n", "10"]
    config.update({"encoder_priority": "normal"})
    try:
        assert transcode._priority_prefix() == []
    finally:
        config.update({"encoder_priority": "low"})


def test_gpu_is_picked_by_working_encoders(monkeypatch):
    monkeypatch.setattr(transcode, "_render_nodes", lambda: ["/dev/dri/renderD128", "/dev/dri/renderD129"])
    works = {("hevc", "/dev/dri/renderD129"), ("h264", "/dev/dri/renderD129"), ("h264", "/dev/dri/renderD128")}
    monkeypatch.setattr(transcode, "_probe_encoder", lambda b, c, d, dev: (c, dev) in works)
    config.update({"device_path": ""})
    assert transcode.pick_device() == "/dev/dri/renderD129"     # the one that can encode HEVC
    config.update({"device_path": "/dev/dri/renderD128"})
    try:
        assert transcode.pick_device() == "/dev/dri/renderD128"  # an explicit choice wins
    finally:
        config.update({"device_path": ""})



def test_existing_installs_skip_the_setup_wizard(tmp_path, monkeypatch):
    import json
    f = tmp_path / "settings.json"
    f.write_text(json.dumps({"settings_version": 3, "movies_dir": "/data/Media/Movies"}))
    monkeypatch.setattr(config, "SETTINGS_FILE", str(f))
    monkeypatch.setattr(config, "_settings", None)
    s = config.load()
    assert s["setup_done"] is True and s["movies_dir"] == "/data/Media/Movies"
    assert s["tv_dir"] == "/media/tv" and s["downloads_dir"] == "/downloads"     # old defaults kept
    monkeypatch.setattr(config, "_settings", None)


def test_error_summary_keeps_the_reason():
    """The real error line comes first and whole, instead of a tail cut mid-word."""
    err = ("x265 [warning]: something harmless\n" + "noise line\n" * 30 +
           "[libx265] Error encoding a frame: Invalid data found when processing input\n"
           "[vost#0:0/libx265] Terminating thread with return code -1094995529\n")
    s = transcode.err_summary(err)
    assert s.startswith("[libx265] Error encoding a frame: Invalid data found when processing input")
    assert s.count("noise line") <= 1 and len(s) <= 700     # at most one line of trailing context
    assert transcode.err_summary("just a tail") == "just a tail"


def test_job_steps_are_reported():
    import asyncio
    w = transcode.Worker()
    w._steps(7, ["Quality search", "Encoding", "Checking the result"])
    w._enter(7, "Encoding", "chunk 1 of 3")
    v = w.stage_view(7)
    assert (v["name"], v["step"], v["of"], v["detail"]) == ("Encoding", 2, 3, "chunk 1 of 3")
    w._detail(7, "chunk 2 of 3", 0.5)
    assert w.stage_view(7)["progress"] == 0.5

    async def watched():                  # a step that reads a file reports how much it has read
        import tempfile
        f = tempfile.NamedTemporaryFile(delete=False)
        f.write(os.urandom(8 * 1024 * 1024))
        f.close()
        w._enter(7, "Final file")
        ok, _ = await w._sh(7, f"cat {f.name} > /dev/null; sleep 5", read_total=8 * 1024 * 1024)
        return ok, w.stage_view(7)
    ok, v = asyncio.run(watched())
    assert ok and v["progress"] and v["progress"] > 0.9
    b = v["bytes"]                        # with how much was read, out of how much, and the speed
    assert b["done"] == b["total"] == 8 * 1024 * 1024 and b["rate"] is not None and b["eta"] == 0
    w._detail(7, "next part")             # a new detail starts the read figures over
    assert w.stage_view(7)["bytes"] is None


def test_resource_advice_explains_low_limits(monkeypatch):
    from app import transcode
    gb = 1024 ** 3
    monkeypatch.setattr(transcode.config, "get", lambda k, d=None: 1 if k == "concurrent_jobs" else d)
    monkeypatch.setattr(transcode, "limits", lambda: {"cpus": 2, "memory": 4 * gb})
    r = transcode.resource_advice()
    assert any("Only 2 CPUs" in w for w in r["warnings"]) and any("Only 4 GB memory" in w for w in r["warnings"])
    assert "Resources Configuration" in r["hint"]
    monkeypatch.setattr(transcode, "limits", lambda: {"cpus": 16, "memory": 8 * gb})
    r = transcode.resource_advice()
    assert r["av1_4k_level"] < r["av1_4k_level_max"] == 4
    assert any("About 13 GB" in w for w in r["warnings"])
    monkeypatch.setattr(transcode, "limits", lambda: {"cpus": 16, "memory": 64 * gb})
    r = transcode.resource_advice()
    assert r["warnings"] == [] and r["hint"] == ""


def test_next_file_starts_while_one_finishes(monkeypatch):
    """A job past encoding (joining, metadata, the final mux) stops holding its slot, so the next file starts; at
    most one job finishes per slot, and with the setting off the queue waits as before."""
    import asyncio
    from app import db
    ids = [db.x("INSERT INTO jobs(path,status,created) VALUES(?,?,?)", (f"/x/overlap{i}.mkv", "queued", i))
           for i in range(3)]
    db.x("UPDATE jobs SET status='done' WHERE status='queued' AND id NOT IN (?,?,?)", tuple(ids))

    async def scenario(overlap):
        gates = {i: asyncio.Event() for i in ids}
        config.update({"concurrent_jobs": 1, "overlap_finishing": overlap, "queue_paused": False,
                       "transcode_window": ""})
        db.x("UPDATE jobs SET status='queued' WHERE id IN (?,?,?)", tuple(ids))
        w = transcode.Worker()
        moved = {i: asyncio.Event() for i in ids}

        async def fake_run(job):
            jid = job["id"]
            w._steps(jid, ["Encoding", "Final file"])
            w._enter(jid, "Encoding", "chunk 1 of 1")
            await moved[jid].wait()
            w._enter(jid, "Final file")
            await gates[jid].wait()
            db.x("UPDATE jobs SET status='done' WHERE id=?", (jid,))
        w.run = fake_run

        async def settle():
            for _ in range(5):
                await asyncio.sleep(0)
            await w.tick()
            for _ in range(5):
                await asyncio.sleep(0)

        await settle()
        assert set(w.tasks) == {ids[0]}
        moved[ids[0]].set()                       # the first file is past encoding
        await settle()
        started = set(w.tasks)
        moved[ids[1]].set()                       # the second is past encoding too: no third yet
        await settle()
        third = ids[2] in w.tasks
        for g in gates.values():
            g.set()
        for m in moved.values():
            m.set()
        await asyncio.gather(*w.tasks.values())
        return started, third

    started, third = asyncio.run(scenario(True))
    assert started == {ids[0], ids[1]} and not third
    started, third = asyncio.run(scenario(False))
    assert started == {ids[0]}
    config.update({"overlap_finishing": True})


def test_step_times_are_kept_across_a_restart(monkeypatch):
    from app import db
    clock = [1000.0]
    monkeypatch.setattr(transcode.time, "time", lambda: clock[0])
    jid = db.x("INSERT INTO jobs(path,status) VALUES(?,?)", ("/x/timed.mkv", "running"))
    w = transcode.Worker()
    w._steps(jid, ["Quality search", "Encoding", "Final file"])
    w._enter(jid, "Quality search")
    clock[0] += 600
    w._enter(jid, "Encoding")
    clock[0] += 3600
    w._close_step(jid)                            # a restart mid-encode saves the time so far
    assert db.jload(db.one("SELECT steps FROM jobs WHERE id=?", (jid,))["steps"]) == \
        {"Quality search": 600.0, "Encoding": 3600.0}
    w2 = transcode.Worker()                       # the resumed run adds to it
    w2._steps(jid, ["Encoding", "Final file"])
    w2._enter(jid, "Encoding")
    clock[0] += 1800
    w2._enter(jid, "Final file")
    clock[0] += 120
    w2._close_step(jid)
    assert db.jload(db.one("SELECT steps FROM jobs WHERE id=?", (jid,))["steps"]) == \
        {"Quality search": 600.0, "Encoding": 5400.0, "Final file": 120.0}
    assert jid in w2.finishing and jid not in w.finishing


def test_a_resumed_encode_is_timed(monkeypatch):
    from app import db
    clock = [1000.0]
    monkeypatch.setattr(transcode.time, "time", lambda: clock[0])
    jid = db.x("INSERT INTO jobs(path,status) VALUES(?,?)", ("/x/resumed.mkv", "running"))
    w = transcode.Worker()
    w._steps(jid, ["Encoding", "Joining chunks"])  # resumed: Encoding is the first step, not yet entered
    for _ in range(3):                             # one call per chunk
        w._enter_once(jid, "Encoding", "chunk")
        clock[0] += 100
    w._enter(jid, "Joining chunks")
    assert db.jload(db.one("SELECT steps FROM jobs WHERE id=?", (jid,))["steps"]) == {"Encoding": 300.0}


def test_shutdown_saves_the_current_step_time(monkeypatch):
    from app import db
    clock = [1000.0]
    monkeypatch.setattr(transcode.time, "time", lambda: clock[0])
    jid = db.x("INSERT INTO jobs(path,status) VALUES(?,?)", ("/x/stopped.mkv", "running"))
    w = transcode.Worker()
    w._steps(jid, ["Encoding", "Final file"])
    w._enter(jid, "Encoding")
    clock[0] += 7200
    w.save_step_times()                           # the app's shutdown event
    assert db.jload(db.one("SELECT steps FROM jobs WHERE id=?", (jid,))["steps"]) == {"Encoding": 7200.0}


def test_space_for_a_finishing_file_is_kept_free(tmp_path, monkeypatch):
    from app import organizer
    w = transcode.Worker()
    wd = tmp_path / ".Film.mediaman-work"
    wd.mkdir()
    (wd / "video.hevc").write_bytes(b"x" * 300)
    w.peak[1] = (str(wd), str(tmp_path / ".Film.mediaman.mkv"), 1000)
    w.finishing.add(1)
    assert w.finishing_need(2) == 700             # its peak, minus what's already on disk
    assert w.finishing_need(1) == 0               # a job doesn't count itself
    monkeypatch.setattr(organizer, "free_bytes", lambda p: organizer.SPACE_MARGIN + 10 ** 6)
    path = str(tmp_path / "Next.mkv")
    plan = {"workdir": str(tmp_path / ".Next.mediaman-work"), "codec": "hevc"}
    s = dict(S(), bpp=0.06)
    assert transcode.space_problem(path, s, plan, 10 ** 5) is None
    msg = transcode.space_problem(path, s, plan, 10 ** 5, reserved=10 ** 6)
    assert msg and "finishing" in msg


def test_a_file_waits_for_space_a_finishing_file_holds(tmp_path, monkeypatch):
    """Short of space only because of a file that's finishing: the next file waits for it instead of failing."""
    import asyncio
    from app import db, organizer, probe
    src = tmp_path / "Wait.mkv"
    src.write_bytes(b"x" * 1000)
    jid = db.x("INSERT INTO jobs(path,status) VALUES(?,?)", (str(src), "running"))
    monkeypatch.setattr(probe, "ffprobe", lambda p, cached=True: {})
    monkeypatch.setattr(probe, "summarize", lambda d: S())
    monkeypatch.setattr(transcode, "make_plan", lambda p, s, force=False, crf=None: {
        "transcode": True, "workdir": str(tmp_path / ".Wait.mediaman-work"), "tmp": str(tmp_path / ".Wait.tmp.mkv"),
        "codec": "hevc", "reason": "test"})
    monkeypatch.setattr(organizer, "free_bytes", lambda p: organizer.SPACE_MARGIN + 10 ** 6)
    w = transcode.Worker()
    w.finishing.add(99)
    w.peak[99] = (str(tmp_path / "none"), str(tmp_path / "none.mkv"), 10 ** 7)
    ran = []

    async def fake_encode(*a):
        ran.append(True)
    w._encode_and_replace = fake_encode

    async def go():
        task = asyncio.create_task(w._run(jid, str(src), False))
        await asyncio.sleep(0.05)
        assert not ran and "waiting" in db.one("SELECT message FROM jobs WHERE id=?", (jid,))["message"]
        w.finishing.discard(99)                    # the other file is done
        await asyncio.wait_for(task, 10)
    asyncio.run(go())
    assert ran


def test_predicted_saving_counts_only_the_video():
    # an 80 GB file with 60 GB of video: video at 25% of its size → 45 GB saved
    assert round(transcode.predicted_saving(80, 60, 0.25), 4) == round(45 / 80, 4)
    assert transcode.predicted_saving(80, 60, 1.0) == 0.0
    assert transcode.predicted_saving(80, 100, 0.5) == 0.5           # never more video than file
    s = S(vbitrate=8_000_000, duration=1000)
    assert transcode.source_video_bytes(s, 10 ** 10) == 10 ** 9
    assert transcode.source_video_bytes(S(), 12345) == 12345         # bitrate unknown: assume all video


def test_early_skip_only_when_clearly_short():
    config.update({"min_savings_pct": 15})
    assert transcode.early_skip_reason(0.20, 0.03, "x") is None
    assert transcode.early_skip_reason(0.13, 0.03, "x") is None      # within the margin: encode and see
    why = transcode.early_skip_reason(0.07, 0.03, "from the quality search")
    assert why == "predicted only 7% smaller (from the quality search) — kept original"
    assert "not to get smaller" in transcode.early_skip_reason(-0.02, 0.03, "x")
    config.update({"min_savings_pct": 0})
    assert transcode.early_skip_reason(-0.5, 0.03, "x") is None      # no minimum, no early skips
    config.update({"min_savings_pct": 15})
    assert transcode.chunk_margin(0.05) > transcode.chunk_margin(0.5) > transcode.chunk_margin(1.0) > 0


def test_packet_sizes_are_read_from_ffprobe_output(tmp_path):
    f = tmp_path / "packets.txt"
    f.write_text("100,\n200\n\n300\n")
    assert transcode.read_packet_sizes(str(f)) == [100, 200, 300]
    assert transcode.read_packet_sizes(str(tmp_path / "missing.txt")) == []


def test_chunks_project_the_final_size(tmp_path):
    from app import db
    config.update({"min_savings_pct": 15})
    src = tmp_path / "Film.mkv"
    src.write_bytes(b"x" * 1000)                       # 1000 bytes, 800 of them video
    wd = tmp_path / ".Film.mediaman-work"
    wd.mkdir()
    prefix = [0]
    for _ in range(100):                               # 100 frames of 8 bytes
        prefix.append(prefix[-1] + 8)
    w = transcode.Worker()
    jid = db.x("INSERT INTO jobs(path,status) VALUES(?,?)", (str(src), "running"))
    plan = {}
    (wd / "c00000.hevc").write_bytes(b"y" * 76)        # 10 frames: 80 source bytes → 76 (95%)
    assert w._chunk_check(jid, str(src), str(wd), ".hevc", [10], 10, 100, prefix, plan) is None  # one chunk
    (wd / "c00001.hevc").write_bytes(b"y" * 76)
    (wd / "c00002.hevc.part").write_bytes(b"y" * 500)  # the chunk being written doesn't count
    why = w._chunk_check(jid, str(src), str(wd), ".hevc", [10, 10], 20, 100, prefix, plan)
    assert why and why.startswith("predicted only 4% smaller (after encoding 20% of the film)")
    for name in ("c00000.hevc", "c00001.hevc"):
        (wd / name).write_bytes(b"y" * 30)             # 37.5%: ~50% smaller
    assert w._chunk_check(jid, str(src), str(wd), ".hevc", [10, 10], 20, 100, prefix, plan) is None
    assert w._chunk_check(jid, str(src), str(wd), ".hevc", [2, 2], 4, 100, prefix, plan) is None  # under 5%


def test_an_early_skip_is_remembered(tmp_path):
    from app import db
    src = tmp_path / "Grainy.mkv"
    src.write_bytes(b"x" * 10)
    jid = db.x("INSERT INTO jobs(path,status) VALUES(?,?)", (str(src), "running"))
    assert transcode.Worker()._skip_early(jid, str(src), "predicted only 5% smaller (x) — kept original") is False
    row = db.one("SELECT status, message, progress FROM jobs WHERE id=?", (jid,))
    assert row["status"] == "skipped" and row["progress"] == 1 and row["message"].startswith("predicted only 5%")
    assert transcode.skipped_before(str(src)).startswith("predicted only 5%")


def test_queue_order_puts_the_biggest_savings_per_hour_first():
    from app import db
    db.x("DELETE FROM jobs WHERE status='queued'")
    def item(path, hint, size):
        db.x("INSERT OR REPLACE INTO items(path, transcode_hint, size, status) VALUES(?,?,?,'ok')", (path, hint, size))
    def job(path, priority=0):
        return db.x("INSERT INTO jobs(path,status,priority,created) VALUES(?,'queued',?,0)", (path, priority))
    item("/q/dv-big.mkv", "hevc 2160p DV7 MEL+HDR10 → hevc (~90% smaller)", 90)
    item("/q/hdr10-small.mkv", "hevc 2160p HDR10 → av1 (~91% smaller)", 40)
    item("/q/hdr10-big.mkv", "hevc 2160p HDR10 → av1 (~91% smaller)", 80)
    # an import: its item row is the download, and proposed_path is where it went in the library
    db.x("INSERT INTO items(path, proposed_path, source, transcode_hint, size, status) VALUES(?,?,?,?,?,?)",
         ("/dl/Import.mkv", "/q/imported.mkv", "import", "hevc 2160p HDR10 → av1", 60, "applied"))
    a, b, c, d = job("/q/dv-big.mkv"), job("/q/hdr10-small.mkv"), job("/q/unknown.mkv"), job("/q/hdr10-big.mkv")
    f = job("/q/imported.mkv")
    e = job("/q/dv-big.mkv", priority=5)                 # a job's own priority still wins
    order = lambda: [r["id"] for r in db.q("SELECT id FROM jobs WHERE status='queued' ORDER BY "
                                           + transcode.queue_order_sql())]
    config.update({"queue_order": "added"})
    assert order() == [e, a, b, c, d, f]
    config.update({"queue_order": "savings"})
    assert order() == [e, d, f, b, c, a]                 # AV1 biggest first, unassessed, then HEVC
    config.update({"queue_order": "added"})
    db.x("DELETE FROM jobs WHERE status='queued'")


def test_size_projections_are_logged_only_when_they_move(tmp_path):
    from app import db
    config.update({"min_savings_pct": 15})
    src = tmp_path / "Steady.mkv"
    src.write_bytes(b"x" * 1000)
    wd = tmp_path / ".Steady.mediaman-work"
    wd.mkdir()
    prefix = list(range(0, 801, 8))                    # 100 frames of 8 bytes: 800 bytes of video
    w = transcode.Worker()
    jid = db.x("INSERT INTO jobs(path,status) VALUES(?,?)", (str(src), "running"))
    count = lambda: db.one("SELECT COUNT(*) n FROM log WHERE msg LIKE 'Steady.mkv: after%'")["n"]
    before = count()
    for k, size in enumerate((10, 10, 10, 11, 40)):     # chunk sizes (bytes) for 10 frames (80 source bytes)
        (wd / f"c{k:05d}.hevc").write_bytes(b"y" * size)
        w._chunk_check(jid, str(src), str(wd), ".hevc", [10] * (k + 1), 10 * (k + 1), 100, prefix, {})
    assert count() - before == 2                       # the first projection, then the one that moved


def test_repeated_warnings_are_held_back(monkeypatch):
    from app import db
    clock = [5000.0]
    monkeypatch.setattr(db.time, "time", lambda: clock[0])
    rows = lambda: [r["msg"] for r in db.q("SELECT msg FROM log WHERE area='flaky' ORDER BY id")]
    for _ in range(30):                                # every minute for half an hour
        db.log("warn", "flaky", "service unreachable")
        clock[0] += 60
    db.log("warn", "flaky", "a different problem")
    db.log("info", "flaky", "info is never held back")
    db.log("info", "flaky", "info is never held back")
    assert rows() == ["service unreachable", "a different problem", "info is never held back",
                      "info is never held back"]
    clock[0] += 3600
    db.log("warn", "flaky", "service unreachable")
    assert rows()[-1].startswith("service unreachable (also 29 more times in the last")
