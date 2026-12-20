"""Library scanning, proposals and applying renames/moves/copies."""
from __future__ import annotations

import errno
import os
import shutil
import threading
import time

from . import config, db, integrations, naming, probe, stereo, transcode
from .identify import ARTWORK, identify, in_extras, is_sample, is_video

scan_state = {"running": False, "total": 0, "done": 0, "current": "", "started": None, "finished": None}
_scan_lock = threading.Lock()
_apply_lock = threading.Lock()


# ------------------------------------------------------------------ helpers
def library_dirs(kind: str) -> list[str]:
    """All library folders of one kind ("movies" / "tv"), the main one first."""
    main = config.get("movies_dir" if kind == "movies" else "tv_dir")
    more = config.get("movies_more_dirs" if kind == "movies" else "tv_more_dirs") or []
    out = []
    for d in [main, *more]:
        if d and d not in out:
            out.append(d)
    return out


def movies_3d_dir() -> str | None:
    return config.get("movies_3d_dir") or None


def roots() -> list[tuple[str, str | None]]:
    out = [(d, "movies") for d in library_dirs("movies")] + [(d, "tv") for d in library_dirs("tv")]
    if movies_3d_dir() and movies_3d_dir() not in [d for d, _ in out]:
        out.append((movies_3d_dir(), "movies"))
    for d in config.get("extra_scan_dirs") or []:
        out.append((d, None))
    return out


def root_for(path: str) -> tuple[str | None, str | None]:
    best = (None, None)
    for r, k in roots():
        if path.startswith(r.rstrip("/") + "/") and len(r) > len(best[0] or ""):
            best = (r, k)
    return best


def walk_videos(root: str):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith((".", "@")) and d != "#recycle")
        for f in sorted(filenames):
            p = os.path.join(dirpath, f)
            if f.startswith(".") or not is_video(p):
                continue
            rel = os.path.relpath(p, root)
            if in_extras(rel) or is_sample(rel):
                continue
            yield p


def same_file(a: str, b: str) -> bool:
    """Two spellings of one file: on a case-insensitive dataset (usual for SMB shares) "GoodFellas.mkv" exists
    because "Goodfellas.mkv" does. That's a case-only rename, not a conflict. Only names that differ in case
    count: a hardlinked import is also the same file as its library copy, and that stays "already in library"."""
    if os.path.normpath(a).casefold() != os.path.normpath(b).casefold():
        return False
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def _status_for(path: str, proposed: str | None) -> str:
    if not proposed:
        return "unknown"
    if os.path.normpath(proposed) == os.path.normpath(path):
        return "ok"
    if os.path.exists(proposed) and not same_file(path, proposed):
        return "conflict"
    return "proposed"


def propose(info: dict, path: str) -> str | None:
    root, kind = root_for(path)
    want = "movies" if info.get("type") == "movie" else "tv"
    return naming.build_path(
        info, os.path.splitext(path)[1], library_dirs("movies"), library_dirs("tv"),
        include_ids=config.get("naming_include_ids"),
        include_episode_title=config.get("naming_include_episode_title"),
        prefer_root=root if kind == want and root != movies_3d_dir() else None,
        movies_3d_root=movies_3d_dir())


def refresh_item(path: str, source: str, root: str | None, root_kind: str | None,
                 import_id: int | None = None, lookup: bool = True) -> dict:
    """(Re)identify one file and store/refresh its proposal row."""
    existing = db.one("SELECT * FROM items WHERE path=?", (path,))
    data = probe.ffprobe(path)
    summ = probe.summarize(data)
    old_info = db.jload(existing["info"]) if existing else None
    if old_info and old_info.get("manual"):
        info = old_info
    else:
        info = identify(path, root, root_kind, summ.get("tags"))
        if lookup:
            integrations.enrich(info)
    # 3D or not is decided again on every scan: from the names, else from the file itself
    rel = os.path.relpath(path, root) if root else os.path.basename(path)
    info["stereo"] = stereo.format_for(rel, summ) if info.get("type") == "movie" else None
    proposed = propose(info, path)
    from .identify import score
    info["confidence"] = score(info, root_kind)
    status = _status_for(path, proposed)
    if existing and existing["status"] in ("ignored",):
        status = existing["status"]
    if source == "import" and status == "ok":
        status = "applied"
    hint = (f"3D ({info['stereo']}) — not transcoded" if info.get("stereo") else
            transcode.assess(summ)[1] if summ else "unreadable")
    st_size = os.path.getsize(path) if os.path.exists(path) else 0
    row = (path, source, import_id, info["type"], db.jdump(info), info["confidence"], proposed, status,
           None, st_size, summ.get("vcodec"), summ.get("height"), int(bool(summ.get("hdr"))), hint, time.time())
    if existing:
        db.x("""UPDATE items SET source=?, import_id=COALESCE(?, import_id), kind=?, info=?, confidence=?,
                proposed_path=?, status=?, message=?, size=?, codec=?, height=?, hdr=?, transcode_hint=?, updated=?
                WHERE path=?""", row[1:] + (path,))
    else:
        db.x("""INSERT INTO items(path, source, import_id, kind, info, confidence, proposed_path, status, message,
                size, codec, height, hdr, transcode_hint, updated) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", row)
    return db.one("SELECT * FROM items WHERE path=?", (path,))


def override_item(item_id: int, fields: dict) -> dict | None:
    """User correction from the UI: replace identification fields and recompute the proposal."""
    item = db.one("SELECT * FROM items WHERE id=?", (item_id,))
    if not item:
        return None
    info = db.jload(item["info"]) or {}
    for k in ("type", "title", "year", "season", "edition", "episode_title"):
        if k in fields:
            v = fields[k]
            if k in ("year", "season"):
                v = int(v) if str(v).strip().lstrip("-").isdigit() else None
            info[k] = v or (0 if k == "season" and v == 0 else v)
    if "episodes" in fields:
        eps = [int(e) for e in str(fields["episodes"]).replace("-", ",").split(",") if e.strip().isdigit()]
        info["episodes"] = eps
    if "tmdb" in fields:
        info.setdefault("ids", {})
        if fields["tmdb"]:
            info["ids"]["tmdb"] = str(fields["tmdb"]).strip()
        else:
            info["ids"].pop("tmdb", None)
    info.pop("library_match", None)
    if fields.get("lookup"):
        info["ids"].pop("tmdb", None) if info.get("ids") and "tmdb" not in fields else None
        integrations.enrich(info)
    info["manual"] = True
    info["confidence"] = 1.0
    proposed = propose(info, item["path"])
    status = _status_for(item["path"], proposed)
    if item["source"] == "import" and status == "ok":
        status = "applied"
    db.x("UPDATE items SET kind=?, info=?, confidence=1.0, proposed_path=?, status=?, message=NULL, updated=? WHERE id=?",
         (info["type"], db.jdump(info), proposed, status, time.time(), item_id))
    return db.one("SELECT * FROM items WHERE id=?", (item_id,))


# ------------------------------------------------------------------ file operations
# copies in progress (imports, and moves between datasets), keyed by destination; read by /api/status
_copies: dict[str, dict] = {}
_copies_lock = threading.Lock()
COPY_CHUNK = 16 * 1024 * 1024


SPEED_WINDOW = 10.0     # seconds of recent copying the speed (and time left) is measured over


def copy_progress() -> list[dict]:
    """Running copies with their progress, recent speed (bytes/s) and estimated seconds left. The speed is
    measured over the last few seconds, not since the start: a copy often begins fast (into the page cache)
    and settles to the disks' real speed, and an average would keep promising too little time left."""
    with _copies_lock:
        out = [dict(c, dst=d) for d, c in _copies.items()]
    for c in out:
        samples = c.pop("samples", [])
        speed = None
        if samples and time.time() - samples[-1][0] > 5:
            pass                # nothing written for a while (the disk is busy): no speed, no promise
        elif len(samples) >= 2 and samples[-1][0] - samples[0][0] >= 1:
            (t0, d0), (t1, d1) = samples[0], samples[-1]
            speed = (d1 - d0) / (t1 - t0)
        c["speed"] = speed
        c["eta"] = int((c["total"] - c["done"]) / speed) if speed else None
    return out


def _copy_with_progress(src: str, tmp: str, dst: str, mode: str) -> None:
    total = os.path.getsize(src)
    now = time.time()
    entry = {"src": src, "name": os.path.basename(dst), "total": total, "done": 0, "started": now,
             "mode": mode, "samples": [(now, 0)]}
    with _copies_lock:
        _copies[dst] = entry
    try:
        with open(src, "rb") as fi, open(tmp, "wb") as fo:
            while True:
                buf = fi.read(COPY_CHUNK)
                if not buf:
                    break
                fo.write(buf)
                entry["done"] += len(buf)
                now = time.time()
                # (time, bytes) samples over the last SPEED_WINDOW seconds, replaced as a whole so a reader
                # never sees a list being changed
                entry["samples"] = [s for s in entry["samples"] if now - s[0] <= SPEED_WINDOW] + [(now, entry["done"])]
    finally:
        with _copies_lock:
            _copies.pop(dst, None)


SPACE_MARGIN = 2 * 1024 ** 3      # keep this much free on a dataset after copying into it


def free_bytes(path: str) -> int | None:
    """Free space where `path` would be written (ZFS reports a dataset's quota here)."""
    p = path
    while p and not os.path.exists(p):
        p = os.path.dirname(p)
    try:
        return shutil.disk_usage(p or "/").free
    except OSError:
        return None


def gb(n: int) -> str:
    return f"{n / 1024 ** 3:.1f} GB"


def _link_problem(e: OSError) -> str:
    if e.errno == errno.EXDEV:
        return "downloads and library are on different datasets or mounts"
    if e.errno in (errno.EPERM, errno.EACCES):
        return "the filesystem refused it (permissions)"
    return e.strerror or str(e)


def transfer(src: str, dst: str, mode: str) -> str:
    """copy | hardlink | move. Never touches permissions (ACL datasets refuse chmod)."""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    if mode == "hardlink":
        try:
            os.link(src, dst)
            return "hardlinked"
        except OSError as e:
            db.log("warn", "organize", f"hardlink not possible ({_link_problem(e)}) — copying instead: "
                                       f"{os.path.basename(dst)}")
            mode = "copy"
    if mode == "move":
        try:
            os.rename(src, dst)
            return "moved"
        except OSError as e:
            if e.errno != errno.EXDEV:
                raise
    # a real copy (also a move between datasets): make sure it fits before writing anything
    need, free = os.path.getsize(src) + SPACE_MARGIN, free_bytes(dst)
    if free is not None and free < need:
        raise OSError(errno.ENOSPC, f"not enough free space in {os.path.dirname(dst)}: needs {gb(need)} "
                                    f"(file + 2 GB margin), {gb(free)} free")
    tmp = os.path.join(os.path.dirname(dst), "." + os.path.basename(dst) + ".mediaman-part")
    try:
        _copy_with_progress(src, tmp, dst, mode)
        os.replace(tmp, dst)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    if mode == "move":
        os.unlink(src)
        return "moved"
    return "copied"


def _prune_empty(d: str, stop: str) -> None:
    stop = os.path.normpath(stop)
    while d and os.path.normpath(d) != stop and d.startswith(stop):
        try:
            os.rmdir(d)          # only succeeds when empty
        except OSError:
            return
        d = os.path.dirname(d)


def apply_item(item_id: int) -> dict:
    with _apply_lock:
        item = db.one("SELECT * FROM items WHERE id=?", (item_id,))
        if not item:
            raise ValueError("no such item")
        src, dst = item["path"], item["proposed_path"]
        if not dst:
            raise ValueError("no proposed destination — identify it first")
        if os.path.normpath(src) == os.path.normpath(dst):
            db.x("UPDATE items SET status=? WHERE id=?", ("applied" if item["source"] == "import" else "ok", item_id))
            return {"result": "already in place", "path": dst}
        # an encode in progress writes next to the source and replaces it at the end; moving it now would
        # leave the transcoded copy in the old folder and the original in the new one
        if db.one("SELECT 1 FROM jobs WHERE path=? AND status IN ('running','paused')", (src,)):
            raise ValueError("being transcoded — try again when it finishes")
        if not os.path.exists(src):
            db.x("UPDATE items SET status='error', message='source file missing' WHERE id=?", (item_id,))
            raise ValueError("source file missing")
        if os.path.exists(dst) and not same_file(src, dst):
            if os.path.getsize(dst) == os.path.getsize(src) and item["source"] == "import":
                db.x("UPDATE items SET status='applied', message='already in library' WHERE id=?", (item_id,))
                return {"result": "already in library", "path": dst}
            db.x("UPDATE items SET status='conflict', message='destination exists' WHERE id=?", (item_id,))
            raise ValueError("destination already exists")

        mode = config.get("import_mode") if item["source"] == "import" else "move"
        side = naming.sidecars(src)
        src_dir = os.path.dirname(src)
        # folder artwork travels with a movie when it is the only video in its folder
        art = []
        if item["kind"] == "movie" and item["source"] == "scan":
            vids = [n for n in os.listdir(src_dir) if is_video(n)]
            if len(vids) == 1:
                art = [n for n in os.listdir(src_dir) if ARTWORK.match(n)]
        try:
            how = transfer(src, dst, mode)
        except OSError as e:
            db.x("UPDATE items SET status='error', message=? WHERE id=?", (str(e), item_id))
            db.log("error", "organize", f"{src} -> {dst}: {e}")
            raise
        dst_stem = os.path.splitext(dst)[0]
        for s, suffix in side:
            target = dst_stem + suffix
            if not os.path.exists(target) or same_file(s, target):
                try:
                    transfer(s, target, mode)
                except OSError as e:
                    db.log("warn", "organize", f"sidecar {s}: {e}")
        for n in art:
            target = os.path.join(os.path.dirname(dst), n)
            if not os.path.exists(target):
                try:
                    transfer(os.path.join(src_dir, n), target, "move")
                except OSError:
                    pass
        if item["source"] == "scan":
            root, _ = root_for(src)
            if root:
                _prune_empty(src_dir, root)
            # the row now describes the new location
            db.x("DELETE FROM items WHERE path=? AND id<>?", (dst, item_id))
            db.x("UPDATE items SET path=?, status='ok', message=?, updated=? WHERE id=?",
                 (dst, f"{how} from {src}", time.time(), item_id))
            db.x("UPDATE jobs SET path=? WHERE path=? AND status='queued'", (dst, src))
        else:
            db.x("UPDATE items SET status='applied', message=?, updated=? WHERE id=?",
                 (f"{how} to library", time.time(), item_id))
        db.log("info", "organize", f"{how}: {src} -> {dst}")
        integrations.jellyfin_changed(dst, "Created")
        if item["source"] == "scan":
            integrations.jellyfin_changed(src, "Deleted")
        return {"result": how, "path": dst}


# ------------------------------------------------------------------ scanning
def scan(lookup: bool = True) -> None:
    if not _scan_lock.acquire(blocking=False):
        return
    try:
        scan_state.update(running=True, total=0, done=0, current="collecting files", started=time.time(),
                          finished=None)
        files: list[tuple[str, str, str | None]] = []
        for root, kind in roots():
            if not os.path.isdir(root):
                db.log("warn", "scan", f"library folder not found: {root}")
                continue
            files += [(p, root, kind) for p in walk_videos(root)]
        scan_state["total"] = len(files)
        seen = set()
        for p, root, kind in files:
            scan_state["current"] = os.path.relpath(p, root)
            try:
                refresh_item(p, "scan", root, kind, lookup=lookup)
            except Exception as e:
                db.log("error", "scan", f"{p}: {e}")
            seen.add(p)
            scan_state["done"] += 1
        # forget scan rows for files that vanished
        for row in db.q("SELECT id, path FROM items WHERE source='scan'"):
            if row["path"] not in seen and not os.path.exists(row["path"]):
                db.x("DELETE FROM items WHERE id=?", (row["id"],))
        counts = db.q("SELECT status, COUNT(*) n FROM items WHERE source='scan' GROUP BY status")
        db.log("info", "scan", f"scanned {len(files)} files: " +
               ", ".join(f"{c['n']} {c['status']}" for c in counts))
        thr = float(config.get("auto_apply_scan_min_confidence") or 0)
        if thr > 0:
            for row in db.q("SELECT id FROM items WHERE source='scan' AND status='proposed' AND confidence>=?", (thr,)):
                try:
                    apply_item(row["id"])
                except Exception:
                    pass
    finally:
        scan_state.update(running=False, current="", finished=time.time())
        _scan_lock.release()
