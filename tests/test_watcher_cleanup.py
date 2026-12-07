import os
import tempfile
import time

os.environ.setdefault("MEDIAMAN_CONFIG", tempfile.mkdtemp())

from app import db, watcher  # noqa: E402

DAY = watcher.FINISHED_KEEP


def _imp(name, status, age):
    t = time.time() - age
    iid = db.x("INSERT INTO imports(entry, signature, status, created, updated) VALUES(?,?,?,?,?)",
               (name, "sig", status, t, t))
    db.x("INSERT INTO items(path, source, import_id, status) VALUES(?,?,?,?)", (f"/lib/{name}.mkv", "import", iid, "applied"))
    db.x("INSERT INTO items(path, source, import_id, status) VALUES(?,?,?,?)", (f"/dl/{name}/extra.mkv", "import", iid, "ignored"))
    return iid


def _left():
    return {r["entry"] for r in db.q("SELECT entry FROM imports")}


def test_removed_downloads_are_forgotten(tmp_path):
    db.x("DELETE FROM imports")
    db.x("DELETE FROM items")
    (tmp_path / "Still Seeding").mkdir()
    _imp("Still Seeding", "imported", 10 * DAY)       # torrent still there: must stay, or it's imported again
    gone = _imp("Gone Old", "imported", 2 * DAY)
    _imp("Gone Recent", "imported", 60)                # stays visible for a day
    _imp("Gone Ignored", "ignored", 2 * DAY)
    _imp("Gone Empty", "empty", 2 * DAY)
    _imp("Gone Waiting", "waiting", 60)
    _imp("Gone Review", "review", 10 * DAY)            # needs the user: stays
    _imp("Gone Failed", "failed", 10 * DAY)
    watcher.forget_removed(str(tmp_path), time.time())
    assert _left() == {"Still Seeding", "Gone Recent", "Gone Review", "Gone Failed"}
    # the library file it imported is still known; leftovers that weren't imported go with the entry
    assert db.one("SELECT status FROM items WHERE path='/lib/Gone Old.mkv'")["status"] == "applied"
    assert not db.q("SELECT 1 FROM items WHERE import_id=? AND status!='applied'", (gone,))


def test_empty_downloads_folder_forgets_nothing(tmp_path):
    db.x("DELETE FROM imports")
    _imp("A", "imported", 10 * DAY)
    _imp("B", "waiting", 10 * DAY)
    (tmp_path / ".hidden").mkdir()                     # an unmounted share often looks like this
    watcher.forget_removed(str(tmp_path), time.time())
    watcher.forget_removed(str(tmp_path / "missing"), time.time())
    assert _left() == {"A", "B"}
