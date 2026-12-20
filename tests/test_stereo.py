import os
import tempfile

os.environ.setdefault("MEDIAMAN_CONFIG", tempfile.mkdtemp())

from app import config, naming, stereo, transcode  # noqa: E402
from app.identify import identify  # noqa: E402


def test_3d_formats_are_read_from_names():
    f = stereo.format_for
    assert f("Avatar (2009) [tmdbid-19995]/Avatar (2009).3D.FSBS.mkv", {}) == "FSBS"
    assert f("Avatar.2009.1080p.3D.Half-SBS.BluRay.x264-GRP.mkv", {}) == "HSBS"
    assert f("Prometheus 2012 1080p 3D H-SBS.mkv", {}) == "HSBS"
    assert f("Gravity.2013.3D.1080p.BluRay.Half-OU.DTS.x264.mkv", {}) == "HTAB"
    assert f("Movie (2022)_3D_ftab.mp4", {}) == "FTAB"
    assert f("Avatar 2009 3D BluRay 1080p AVC MVC REMUX.mkv", {}) == "MVC"
    # the folder counts too, and plain SBS is half or full by the picture size
    assert f("Guardians of the Galaxy 3D SBS (2014)/Guardians.mkv", {"width": 1920, "height": 1080}) == "HSBS"
    assert f("Guardians of the Galaxy 3D SBS (2014)/Guardians.mkv", {"width": 3840, "height": 1080}) == "FSBS"
    # 2D films that only have "3D" (or the word "ou") in the title stay 2D
    assert f("Step Up 3D (2010)/Step Up 3D (2010).mkv", {}) is None
    assert f("Pierrot le fou (1965)/Pierrot le fou (1965).mkv", {}) is None
    assert f("Ou est le chat (2020).mkv", {}) is None
    assert f("Avatar (2009)/Avatar (2009).mkv", {}) is None


def test_3d_formats_are_read_from_the_file():
    def data(**v):
        return {"streams": [{"codec_type": "video", "codec_name": "hevc", **v}]}
    assert stereo.probe_kind(data(tags={"stereo_mode": "left_right"})) == "sbs"
    assert stereo.probe_kind(data(tags={"stereo_mode": "top_bottom"})) == "tab"
    assert stereo.probe_kind(data(tags={"stereo_mode": "block_lr"})) == "mvc"
    assert stereo.probe_kind(data(codec_name="h264", profile="Stereo High")) == "mvc"
    assert stereo.probe_kind(data(side_data_list=[{"side_data_type": "Stereo 3D", "type": "side by side"}])) == "sbs"
    assert stereo.probe_kind(data(tags={"stereo_mode": "mono"})) is None
    assert stereo.probe_kind(data()) is None
    # an unnamed file is 3D when the file says so
    assert stereo.format_for("Some Movie (2020).mkv", {"stereo": "sbs", "width": 3840, "height": 1080}) == "FSBS"
    assert stereo.format_for("Some Movie (2020).mkv", {"stereo": "mvc"}) == "MVC"


def test_3d_words_leave_the_title():
    i = identify("/m/Guardians of the Galaxy 3D SBS (2014)/Guardians of the Galaxy 3D SBS (2014).mkv", "/m", "movies")
    assert (i["title"], i["year"]) == ("Guardians of the Galaxy", 2014)
    i = identify("/m/Step Up 3D (2010)/Step Up 3D (2010).mkv", "/m", "movies")
    assert i["title"] == "Step Up 3D"


def test_3d_films_are_named_for_the_3d_library(tmp_path):
    movies, movies3d, tv = str(tmp_path / "Movies"), str(tmp_path / "3D Movies"), str(tmp_path / "Shows")
    info = {"type": "movie", "title": "Avatar", "year": 2009, "ids": {"tmdb": 19995}, "stereo": "FSBS"}
    assert naming.build_path(info, ".mkv", [movies], tv, movies_3d_root=movies3d) == \
        os.path.join(movies3d, "Avatar (2009) [tmdbid-19995]", "Avatar (2009).3D.FSBS.mkv")
    # an edition stays, the 3D tag comes last
    assert naming.build_path(dict(info, edition="Extended Cut"), ".mkv", [movies], tv, movies_3d_root=movies3d) \
        .endswith("Avatar (2009) - Extended Cut.3D.FSBS.mkv")
    # no 3D library set: it stays in Movies, still tagged
    assert naming.build_path(info, ".mkv", [movies], tv) == \
        os.path.join(movies, "Avatar (2009) [tmdbid-19995]", "Avatar (2009).3D.FSBS.mkv")
    # 2D films never go to the 3D library
    assert naming.build_path(dict(info, stereo=None), ".mkv", [movies], tv, movies_3d_root=movies3d) == \
        os.path.join(movies, "Avatar (2009) [tmdbid-19995]", "Avatar (2009).mkv")


def test_scan_moves_3d_and_2d_films_to_their_libraries(tmp_path):
    from app import db, organizer
    movies, movies3d, tv = tmp_path / "Movies", tmp_path / "3D Movies", tmp_path / "Shows"
    for d in (movies, movies3d, tv):
        d.mkdir()
    config.update({"movies_dir": str(movies), "movies_more_dirs": [], "tv_dir": str(tv),
                   "movies_3d_dir": str(movies3d), "naming_include_ids": True})
    try:
        sbs = movies / "Guardians of the Galaxy 3D SBS (2014)" / "Guardians of the Galaxy 3D SBS (2014).mkv"
        flat = movies3d / "Avatar (2009)" / "Avatar (2009).mkv"
        for f in (sbs, flat):
            f.parent.mkdir()
            f.write_bytes(b"x")
        for f in (sbs, flat):
            root, kind = organizer.root_for(str(f))
            organizer.refresh_item(str(f), "scan", root, kind, lookup=False)
        row = db.one("SELECT * FROM items WHERE path=?", (str(sbs),))
        # a file that can't be probed is 3D from its name alone, and half SBS without a picture size
        assert row["proposed_path"] == str(movies3d / "Guardians of the Galaxy (2014)" /
                                           "Guardians of the Galaxy (2014).3D.HSBS.mkv")
        assert row["transcode_hint"].startswith("3D (HSBS)") and "→" not in row["transcode_hint"]
        row = db.one("SELECT * FROM items WHERE path=?", (str(flat),))
        assert row["proposed_path"] == str(movies / "Avatar (2009)" / "Avatar (2009).mkv")
    finally:
        config.update({"movies_3d_dir": ""})


def test_3d_films_are_never_transcoded():
    s = {"vcodec": "hevc", "width": 3840, "height": 1080, "fps": 24, "bit_depth": 8, "bpp": 0.3, "hdr": False,
         "dovi": False, "hdr10plus": False, "duration": 60, "audio": [], "subs": [], "stereo": "sbs"}
    for force in (False, True):
        plan = transcode.make_plan("/x/Avatar (2009).3D.FSBS.mkv", s, force)
        assert not plan["transcode"] and plan["reason"].startswith("3D (FSBS)")
    plan = transcode.make_plan("/x/Avatar 2009 3D AVC MVC REMUX.mkv", dict(s, stereo=None, vcodec="h264"), True)
    assert not plan["transcode"] and "MVC" in plan["reason"]
