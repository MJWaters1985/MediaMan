"""End-to-end check of resumable chunked encodes, pausing and Dolby Vision, on synthetic media.

Needs the image's ffmpeg, mkvmerge and dovi_tool, so it runs inside the container (about 3 minutes):

    docker run --rm -v "$PWD":/src:ro --entrypoint python mediaman:dev /src/tests/integration_chunked.py

Not collected by pytest (no test_ prefix); everything it writes stays in the container's /tmp."""
import asyncio, json, os, signal, subprocess, sys, time

os.environ["MEDIAMAN_CONFIG"] = "/tmp/mmcfg"
os.makedirs("/tmp/mmcfg", exist_ok=True)
json.dump({"movies_dir": "/tmp/lib", "tv_dir": "/tmp/tv", "downloads_dir": "/tmp/nodl", "watcher_enabled": False,
           "min_savings_pct": 0, "settings_version": 2, "vmaf_target": 0, "av1_preset": 10, "x265_preset": "ultrafast"},
          open("/tmp/mmcfg/settings.json", "w"))
sys.path.insert(0, "/src")
from app import db, probe, transcode  # noqa: E402

transcode.CHUNK_SECONDS = 3
FF = probe.FFMPEG
os.makedirs("/tmp/lib", exist_ok=True)
fails = []


def check(name, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + name + (f" — {detail}" if detail else ""), flush=True)
    if not cond:
        fails.append(name)


def make_source(path, secs=10):
    # moving test pattern (any frame shift at a chunk boundary shows up as a PSNR drop), HDR10 signalling,
    # 5.1 + stereo audio, a subtitle track and chapters
    srt = "/tmp/s.srt"
    open(srt, "w").write("1\n00:00:01,000 --> 00:00:03,000\nhello\n\n2\n00:00:05,000 --> 00:00:07,000\nworld\n")
    meta = "/tmp/ch.txt"
    open(meta, "w").write(";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1000\nSTART=0\nEND=5000\ntitle=One\n"
                          "[CHAPTER]\nTIMEBASE=1/1000\nSTART=5000\nEND=10000\ntitle=Two\n")
    subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s=640x360:r=24000/1001:d={secs}",
                    "-f", "lavfi", "-i", f"sine=f=440:d={secs}", "-i", srt, "-i", meta,
                    "-map", "0:v", "-map", "1:a", "-map", "1:a", "-map", "2:s", "-map_chapters", "3",
                    "-c:v", "libx265", "-preset", "ultrafast", "-pix_fmt", "yuv420p10le",
                    "-x265-params", "log-level=error:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:"
                    "master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1):max-cll=1000,400:"
                    "keyint=48",
                    "-c:a:0", "ac3", "-ac:a:0", "6", "-c:a:1", "aac", "-ac:a:1", "2", "-c:s", "srt",
                    "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=fra", path], check=True)


def frames(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames", "-show_entries",
                        "stream=nb_read_frames", "-of", "csv=p=0", path], capture_output=True, text=True)
    return int(r.stdout.strip().strip(",") or 0)


def min_psnr(a, b):
    r = subprocess.run([FF, "-v", "error", "-i", a, "-i", b, "-lavfi",
                        "[0:v]format=yuv420p10le[x];[1:v]format=yuv420p10le[y];[x][y]psnr=stats_file=/tmp/psnr.txt",
                        "-f", "null", "-"], capture_output=True, text=True)
    vals = [float(l.split("psnr_avg:")[1].split()[0]) for l in open("/tmp/psnr.txt") if "psnr_avg:" in l]
    return (min(vals), len(vals)) if vals else (0, 0)


async def run_job(path, cancel_after_chunks=None):
    jid = db.x("INSERT INTO jobs(path,status,created) VALUES(?,?,?)", (path, "running", time.time()))
    task = asyncio.create_task(transcode.worker.run({"id": jid, "path": path, "plan": db.jdump({"force": True})}))
    if cancel_after_chunks:
        wd = None
        while not task.done():
            await asyncio.sleep(0.05)
            plan = db.jload(db.one("SELECT plan FROM jobs WHERE id=?", (jid,))["plan"]) or {}
            wd = plan.get("workdir")
            try:        # the job may finish (and remove its work folder) between two looks
                st = json.load(open(os.path.join(wd, "state.json"))) if wd else {}
            except (OSError, ValueError):
                st = {}
            if len(st.get("chunks", [])) >= cancel_after_chunks:
                task.cancel()      # what a server shutdown does
                break
        try:
            await task
        except asyncio.CancelledError:
            pass
        return jid, wd
    await task
    return jid, None


async def main():
    transcode.detect_hardware()
    for codec in ("av1", "hevc"):
        from app import config
        config.update({"target_codec": codec})
        src = f"/tmp/lib/src-{codec}.mkv"
        # like a real excerpt: an mkvmerge file (statistics tags) cut with ffmpeg stream copy → stale tags
        make_source("/tmp/long.mkv", 30)
        subprocess.run(["mkvmerge", "-q", "-o", "/tmp/long-mkvmerge.mkv", "/tmp/long.mkv"])
        subprocess.run([FF, "-v", "error", "-y", "-ss", "5", "-i", "/tmp/long-mkvmerge.mkv", "-t", "10", "-map", "0",
                        "-c", "copy", src], check=True)
        ref = f"/tmp/ref-{codec}.mkv"
        subprocess.run(["cp", src, ref], check=True)
        s = probe.summarize(probe.ffprobe(src, False))
        check(f"{codec}: source is cfr", s["cfr"], f"frames tag={s['frames']} (stale) vduration={s['vduration']:.2f}")
        plan = transcode.make_plan(src, s, force=True)
        check(f"{codec}: plan is chunked", plan.get("chunked"), plan.get("note", ""))

        # 1) interrupted after 2 chunks, like a restart
        jid, wd = await run_job(src, cancel_after_chunks=2)
        if not wd or not os.path.exists(os.path.join(wd, "state.json")):
            print("finished before it could be interrupted:", db.one("SELECT status, message FROM jobs WHERE id=?", (jid,))); fails.append("job"); continue
        st = json.load(open(os.path.join(wd, "state.json")))
        check(f"{codec}: work kept after shutdown", len(st["chunks"]) >= 2 and os.path.exists(src), f"chunks={st['chunks']}")
        db.x("UPDATE jobs SET status='queued' WHERE id=?", (jid,))
        # 2) resumed
        jid2 = db.x("INSERT INTO jobs(path,status,created) VALUES(?,?,?)", (src, "running", time.time()))
        t = time.time()
        await transcode.worker.run({"id": jid2, "path": src, "plan": db.jdump({"force": True})})
        job = db.one("SELECT * FROM jobs WHERE id=?", (jid2,))
        check(f"{codec}: resumed job done", job["status"] == "done", job["message"])
        resumed = any("resuming at chunk" in r["msg"] for r in db.q("SELECT msg FROM log WHERE ts>=?", (t - 1,)))
        check(f"{codec}: log says it resumed", resumed)
        out = job["path"]
        if job["status"] != "done":
            continue
        n_src, n_out = frames(ref), frames(out)
        check(f"{codec}: frame count identical", n_src == n_out, f"{n_src} vs {n_out}")
        mp, n = min_psnr(ref, out)
        check(f"{codec}: no frame shift at chunk joins (min PSNR {mp:.1f} dB over {n} frames)", mp > 30)
        o = probe.summarize(probe.ffprobe(out, False))
        check(f"{codec}: HDR10 kept", o["color_transfer"] == "smpte2084" and o["mastering"], f"cll={o['cll']}")
        check(f"{codec}: audio kept", [a["channels"] for a in o["audio"]] == [6, 2] and
              [{"fre": "fra"}.get(a.get("lang"), a.get("lang")) for a in o["audio"]] == ["eng", "fra"], json.dumps(o["audio"]))
        check(f"{codec}: subtitles kept", len(o["subs"]) == len(s["subs"]))
        chap = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_chapters", "-of", "json", out],
                                         capture_output=True, text=True).stdout)["chapters"]
        check(f"{codec}: chapters kept", len(chap) >= 1)
        check(f"{codec}: tagged as transcoded", o.get("mediaman"))
        check(f"{codec}: work folder removed", not os.path.exists(wd))

    # 2b) Dolby Vision (synthetic profile 8.1 RPUs made with dovi_tool) through the chunked HEVC path
    from app import config
    config.update({"target_codec": "auto"})
    make_source("/tmp/dvbase.mkv", 10)
    sh = lambda c: subprocess.run(["sh", "-c", c], check=True)
    sh(f"{FF} -v error -y -i /tmp/dvbase.mkv -map 0:v -c copy -bsf:v hevc_mp4toannexb -f hevc /tmp/dv.hevc")
    n = frames("/tmp/dvbase.mkv")
    json.dump({"cm_version": "V40", "length": n, "level6": {"max_display_mastering_luminance": 1000,
               "min_display_mastering_luminance": 1, "max_content_light_level": 1000,
               "max_frame_average_light_level": 400}}, open("/tmp/gen.json", "w"))
    sh("dovi_tool generate -j /tmp/gen.json -o /tmp/rpu.bin && "
       "dovi_tool inject-rpu -i /tmp/dv.hevc --rpu-in /tmp/rpu.bin -o /tmp/dv-inj.hevc")
    src = "/tmp/lib/src-dv.mkv"
    sh(f"mkvmerge -q -o {src} --default-duration 0:24000/1001fps /tmp/dv-inj.hevc -D /tmp/dvbase.mkv; [ $? -le 1 ]")
    sd = probe.summarize(probe.ffprobe(src, False))
    check("dv: synthetic source is Dolby Vision 8", sd["dovi"] and sd["dv_profile"] == 8, f"profile={sd['dv_profile']}")
    jid, wd = await run_job(src, cancel_after_chunks=1)
    jid2 = db.x("INSERT INTO jobs(path,status,created) VALUES(?,?,?)", (src, "running", time.time()))
    await transcode.worker.run({"id": jid2, "path": src, "plan": db.jdump({"force": True})})
    job = db.one("SELECT * FROM jobs WHERE id=?", (jid2,))
    check("dv: chunked + resumed job done", job["status"] == "done", job["message"])
    if job["status"] == "done":
        o = probe.summarize(probe.ffprobe(job["path"], False))
        check("dv: output is HEVC Dolby Vision 8 with HDR10 base", o["vcodec"] == "hevc" and o["dovi"] and
              o["dv_profile"] == 8 and o["mastering"], f"profile={o['dv_profile']} transfer={o['color_transfer']}")
        check("dv: frame count identical", frames(job["path"]) == n, f"{n}")
        check("dv: HDR10 light levels kept", o["cll"] == sd["cll"] and sd["cll"] != [0, 0],
              f"source cll={sd['cll']} output cll={o['cll']}")

    # 2b') Dolby Vision metadata for more frames than were encoded (a source cut mid-GOP has RPUs for leading
    # packets that can't be decoded): the extra entries at the start are dropped, so every frame gets its own RPU.
    wd = "/tmp/dvtrim"
    os.makedirs(wd, exist_ok=True)
    sh(f"{FF} -v error -y -i {src} -map 0:v -c copy -bsf:v hevc_mp4toannexb -f hevc {wd}/plain.hevc")
    sh(f"dovi_tool remove -i {wd}/plain.hevc -o {wd}/video.hevc")          # no RPUs, like a fresh x265 encode
    json.dump({"cm_version": "V40", "length": n + 3}, open(f"{wd}/g.json", "w"))
    sh(f"dovi_tool generate -j {wd}/g.json -o {wd}/rpu.bin")                # stands in for the source's RPUs
    ok = await transcode.worker._dv_from_source(99, src, f"{wd}/video.hevc", wd, n)
    rp = subprocess.run(["sh", "-c", f"dovi_tool extract-rpu -i {wd}/video.hevc -o {wd}/out.bin >/dev/null 2>&1; "
                         f"dovi_tool info -i {wd}/out.bin -s"], capture_output=True, text=True).stdout
    check("dv: 3 extra leading RPUs trimmed, one RPU per frame", ok and f"Frames: {n}" in rp,
          (rp.strip().splitlines() or ["no RPU"])[min(2, len(rp.strip().splitlines()) - 1)] if rp.strip() else "no RPU")
    try:
        sh(f"rm -f {wd}/rpu*.bin {wd}/rpu-edit.json; dovi_tool generate -j {wd}/g.json -o {wd}/rpu.bin")
        await transcode.worker._dv_from_source(99, src, f"{wd}/video.hevc", wd, n + 10)
        check("dv: too little metadata is refused", False, "no error")
    except RuntimeError as e:
        check("dv: too little metadata is refused", "covers" in str(e), str(e))

    # 2c) light levels only in the Matroska container (zeros in the stream), as on many disc remuxes
    config.update({"target_codec": "hevc"})
    sh(f"{FF} -v error -y -f lavfi -i testsrc2=s=640x360:r=24000/1001:d=6 -c:v libx265 -preset ultrafast "
       "-pix_fmt yuv420p10le -x265-params log-level=error:hdr10=1:colorprim=bt2020:transfer=smpte2084:"
       "colormatrix=bt2020nc:master-display='G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1)' "
       "/tmp/nocll.mkv")
    src = "/tmp/lib/src-container-cll.mkv"
    sh(f"mkvmerge -q -o {src} --max-content-light 0:1000 --max-frame-light 0:400 /tmp/nocll.mkv; [ $? -le 1 ]")
    sc = probe.summarize(probe.ffprobe(src, False))
    jid3, _ = await run_job(src)
    job = db.one("SELECT * FROM jobs WHERE id=?", (jid3,))
    oc = probe.summarize(probe.ffprobe(job["path"], False)) if job["status"] == "done" else {}
    check("container-only light levels kept (HEVC)", job["status"] == "done" and oc.get("cll") == sc["cll"] == [1000, 400],
          f"source cll={sc['cll']} output cll={oc.get('cll')} — {job['message']}")
    config.update({"target_codec": "auto"})

    # 2d) Sources whose frame times have gaps (as on many disc remuxes), whose audio starts before the video, and
    # that were cut mid-GOP (undecodable frames at the start). Every frame must keep its original time relative
    # to the audio — through chunked AV1, chunked HEVC + Dolby Vision, and the single-pass Dolby Vision route.
    def gap_source(path, secs=24, dv=False):
        g = "/tmp/gap"
        os.makedirs(g, exist_ok=True)
        # 3 frames missing before frame 100, 2 before 250, 40 (1.7 s) before 400
        sh(f"{FF} -v error -y -f lavfi -i testsrc2=s=640x360:r=24000/1001:d={secs} "
           "-vf \"setpts=PTS+(gte(N\\,100)*3+gte(N\\,250)*2+gte(N\\,400)*40)/(24000/1001)/TB\" -fps_mode passthrough "
           "-c:v libx265 -preset ultrafast -pix_fmt yuv420p10le -x265-params 'log-level=error:keyint=48:open-gop=1:"
           "colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:"
           "master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,1):max-cll=1000,400' "
           f"{g}/v.mkv")
        if dv:      # Dolby Vision 8.1 RPUs, put back on the original frame times
            sh(f"{FF} -v error -y -i {g}/v.mkv -map 0:v -c copy -bsf:v hevc_mp4toannexb -f hevc {g}/v.hevc")
            n = frames(f"{g}/v.mkv")
            json.dump({"cm_version": "V40", "length": n}, open(f"{g}/gen.json", "w"))
            sh(f"dovi_tool generate -j {g}/gen.json -o {g}/rpu.bin && "
               f"dovi_tool inject-rpu -i {g}/v.hevc --rpu-in {g}/rpu.bin -o {g}/vdv.hevc")
            ts = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time",
                                 "-of", "csv=p=0", f"{g}/v.mkv"], capture_output=True, text=True).stdout.split()
            open(f"{g}/ts.txt", "w").write(timing.timestamps_v2(sorted(float(t) for t in ts)))
            sh(f"mkvmerge -q -o {g}/v.mkv --timestamps 0:{g}/ts.txt {g}/vdv.hevc; [ $? -le 1 ]")
        # audio starts 21 ms before the picture; then cut mid-GOP with stream copy, as excerpts and some remuxes are
        sh(f"{FF} -v error -y -itsoffset 0.021 -i {g}/v.mkv -f lavfi -i sine=f=440:d={secs + 3} -map 0:v -map 1:a "
           f"-c:v copy -c:a ac3 -shortest {g}/full.mkv")
        sh(f"{FF} -v error -y -ss 2.3 -i {g}/full.mkv -map 0 -c copy {path}")

    def rel_times(path):
        """(video frame times, audio start) of a file, both measured from the first audio packet."""
        v = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "packet=pts_time",
                            "-of", "csv=p=0", path], capture_output=True, text=True).stdout.split()
        a = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "packet=pts_time",
                            "-of", "csv=p=0", path], capture_output=True, text=True).stdout.split()
        a0 = min(float(x.strip(",")) for x in a)
        return sorted(round(float(t.strip(",")) - a0, 3) for t in v)

    def decodable(path):
        """Frame times (from the first audio packet) of the frames a decoder actually outputs."""
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "frame=pts_time",
                            "-of", "csv=p=0", path], capture_output=True, text=True).stdout.split()
        a = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "packet=pts_time",
                            "-of", "csv=p=0", path], capture_output=True, text=True).stdout.split()
        a0 = min(float(x.strip(",")) for x in a)
        return sorted(round(float(t.strip(",")) - a0, 3) for t in r if t.strip(",") not in ("", "N/A"))

    from app import timing
    for name, codec, dv, chunked in (("gaps av1 chunked", "av1", False, True),
                                     ("gaps hevc+dv chunked", "hevc", True, True),
                                     ("gaps hevc+dv single pass", "hevc", True, False),
                                     ("gaps av1 single pass (the GPU/VFR route)", "av1", False, False)):
        config.update({"target_codec": codec})
        src = "/tmp/lib/src-" + "".join(c if c.isalnum() else "-" for c in name) + ".mkv"
        gap_source(src, dv=dv)
        ref = src + ".ref.mkv"
        sh(f"cp {src} {ref}")
        want = decodable(ref)
        s = probe.summarize(probe.ffprobe(src, False))
        lead = len(rel_times(ref)) - len(want)
        check(f"{name}: source has gaps, an audio lead and undecodable leading frames",
              s["cfr"] and len(want) > 400 and lead > 0 and want[0] > 0,
              f"{len(want)} frames, {lead} undecodable at the start, first frame {want[0]:.3f}s after the audio")
        real_chunkable = transcode.chunkable
        if not chunked:
            transcode.chunkable = lambda *a: False
        try:
            jid, _ = await run_job(src)
        finally:
            transcode.chunkable = real_chunkable
        job = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
        plan = db.jload(job["plan"]) or {}
        check(f"{name}: job done", job["status"] == "done" and bool(plan.get("chunked")) == chunked,
              f"{job['message']} (chunked={plan.get('chunked')})")
        if job["status"] != "done":
            continue
        got = rel_times(job["path"])
        worst = max((abs(a - b) for a, b in zip(want, got)), default=99) if len(got) == len(want) else 99
        check(f"{name}: every frame at its original time against the audio", worst <= 0.0015,
              f"{len(want)} → {len(got)} frames, worst {worst * 1000:.1f} ms")
        mp, n = min_psnr(ref, job["path"])
        check(f"{name}: the right picture at each time (min PSNR {mp:.1f} dB over {n} frames)", mp > 30)
        if dv:
            o = probe.summarize(probe.ffprobe(job["path"], False))
            check(f"{name}: Dolby Vision 8 kept", o["dovi"] and o["dv_profile"] == 8, f"profile={o['dv_profile']}")

    # 2e) the check itself: a file whose gaps were evened out (what releases before 1.11 could make) is refused
    config.update({"target_codec": "av1"})
    src = "/tmp/lib/src-collapse.mkv"
    gap_source(src)
    real = transcode.timing.timestamps_v2
    transcode.timing.timestamps_v2 = lambda times, shift=0.0: real(
        [times[0] + i * 1001 / 24000 for i in range(len(times))], shift)
    try:
        jid, _ = await run_job(src)
    finally:
        transcode.timing.timestamps_v2 = real
    job = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
    check("evened-out frame times are refused, original kept",
          job["status"] == "failed" and "video timing changed" in (job["message"] or "") and os.path.exists(src),
          job["message"])

    # 2f) an encode interrupted under 1.10: its chunks (cut at evenly spaced times from the video's first packet)
    # are kept when the original's real frame times show they start on the right frames, else encoded again
    def old_work(src, codec, n_chunks):
        s = probe.summarize(probe.ffprobe(src, False))
        plan = transcode.make_plan(src, s, force=True)
        wd, n_per = plan["workdir"], transcode.chunk_frames(s)
        fps, ext = float(transcode.exact_fps(s)), transcode.RAW_FORMAT[codec][1]
        os.makedirs(wd, exist_ok=True)
        for k in range(n_chunks):          # 1.10's cut points
            ss = (s.get("vstart") or 0) + (k * n_per - 0.5) / fps if k else None
            subprocess.run(transcode.chunk_command(src, f"{wd}/c{k:05d}{ext}", s, codec, plan["crf"], ss, n_per),
                           check=True, capture_output=True)
        st = os.stat(src)
        json.dump({"v": 1, "src": [st.st_size, int(st.st_mtime)], "codec": codec, "chunk": n_per,
                   "sig": transcode.worker._settings_sig(s, codec), "src_frames": frames(src), "crf": plan["crf"],
                   "vmaf": plan.get("vmaf"), "chunks": [n_per] * n_chunks}, open(f"{wd}/state.json", "w"))

    for name, codec, gaps in (("1.10 chunks, even frame times", "hevc", False),
                              ("1.10 chunks, gaps and undecodable frames", "av1", True)):
        config.update({"target_codec": codec})
        src = "/tmp/lib/src-old-" + ("gaps" if gaps else "even") + ".mkv"
        if gaps:
            gap_source(src)
        else:
            make_source(src, 12)
        ref = src + ".ref.mkv"
        sh(f"cp {src} {ref}")
        old_work(src, codec, 2)
        t = time.time()
        jid, _ = await run_job(src)
        job = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
        logs = " | ".join(r["msg"] for r in db.q("SELECT msg FROM log WHERE ts>=?", (t - 1,)))
        if gaps:
            check(f"{name}: chunks refused and encoded again", "encoding again from the start" in logs and
                  "evenly spaced" in logs and "resuming at chunk" not in logs, logs[:300])
        else:
            check(f"{name}: chunks kept and the encode resumed after them", "keeping the 2 chunks" in logs and
                  "resuming at chunk 3" in logs, logs[:300])
        check(f"{name}: job done", job["status"] == "done", job["message"])
        if job["status"] != "done":
            continue
        want, got = decodable(ref), rel_times(job["path"])
        worst = max((abs(a - b) for a, b in zip(want, got)), default=99) if len(got) == len(want) else 99
        check(f"{name}: every frame at its original time against the audio", worst <= 0.0015,
              f"{len(want)} → {len(got)} frames, worst {worst * 1000:.1f} ms")
        mp, n = min_psnr(ref, job["path"])
        check(f"{name}: the right picture at each time (min PSNR {mp:.1f} dB over {n} frames)", mp > 30)

    # 3) Pause queue freezes the running job; resume continues it
    from app import config
    config.update({"target_codec": "hevc"})
    src = "/tmp/lib/src-freeze.mkv"
    make_source(src, 20)
    w = transcode.worker
    db.x("DELETE FROM jobs")
    jid = db.x("INSERT INTO jobs(path,status,created,plan) VALUES(?,?,?,?)", (src, "queued", time.time(), db.jdump({"force": True})))
    await w.tick()
    for _ in range(150):      # pause once the encoder itself runs (not a short step just about to exit)
        await asyncio.sleep(0.2)
        p = w.procs.get(jid)
        if p and p.returncode is None and (w.stage.get(jid) or {}).get("name") == "Encoding":
            break
    w.paused = True
    await w.tick()
    st = db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"]
    p = w.procs.get(jid)
    state = open(f"/proc/{p.pid}/stat").read().split()[2] if p and p.returncode is None else "?"
    check("pause queue freezes running job", st == "paused" and state == "T", f"db={st} proc={state}")
    prog = db.one("SELECT progress FROM jobs WHERE id=?", (jid,))["progress"]
    await asyncio.sleep(3)
    check("frozen job makes no progress", db.one("SELECT progress FROM jobs WHERE id=?", (jid,))["progress"] == prog)
    check("pause survives restart (saved setting)", json.load(open("/tmp/mmcfg/settings.json")).get("queue_paused") is True)
    w.paused = False
    await w.tick()
    check("resume continues it", db.one("SELECT status FROM jobs WHERE id=?", (jid,))["status"] == "running")
    for _ in range(600):
        await w.tick()
        if jid not in w.tasks or w.tasks[jid].done():
            break
        await asyncio.sleep(0.5)
    job = db.one("SELECT * FROM jobs WHERE id=?", (jid,))
    check("frozen-then-resumed job finishes", job["status"] == "done", job["message"])
    print("\n== RESULT:", "ALL PASSED" if not fails else f"{len(fails)} FAILED: {fails}")
    sys.exit(1 if fails else 0)


asyncio.run(main())
