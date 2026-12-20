"""3D (stereoscopic) films: recognise them and name them the way Jellyfin expects.

Jellyfin reads the 3D format from the file name only: "3D" followed by one of HSBS, FSBS, HTAB, FTAB or MVC,
each separated by a space, dot, hyphen or underscore (e.g. "Avatar (2009).3D.FSBS.mkv"). MediaMan files 3D films
in their own library folder with that tag, and never transcodes them: an MVC (Blu-ray 3D) stream would come out
as the left eye only, and a side-by-side file would lose its 3D flag.
"""
from __future__ import annotations

import os
import re

FORMATS = ("FSBS", "HSBS", "FTAB", "HTAB", "MVC")

_SPLIT = re.compile(r"[ ._\-\[\]\(\)]+")
# words that mark a release as 3D, as they appear in release and library names
_SBS = {"sbs", "hsbs", "fsbs"}
_TAB_SIZED = {"htab", "ftab"}
_TAB_PLAIN = {"tab", "ou"}       # also ordinary words ("ou" in French titles): count only next to 3D or half/full
_HALF, _FULL = {"h", "half"}, {"f", "full"}
# in a title: the format words, an optional half/full before them, and a "3D" next to them
_TITLE_WORDS = re.compile(r"(?i)(?:\b3d[ ._-]*)?\b(?:(?:half|full|h|f)[ ._-]?)?(?:h?f?sbs|h?f?tab|h?f?ou)\b(?:[ ._-]*3d\b)?"
                          r"|\b(?:3d[ ._-]*)?(?:mvc|bd3d)\b")


def name_format(name: str) -> tuple[str | None, str | None]:
    """(kind, size) read from a file or folder name: kind "sbs", "tab" or "mvc"; size "h", "f" or None.
    A "3D" alone doesn't count: titles such as "Step Up 3D" use it for 2D films."""
    words = [w for w in _SPLIT.split(name.lower()) if w]
    has3d = "3d" in words or "bd3d" in words
    if "mvc" in words or "bd3d" in words:
        return "mvc", None
    for i, w in enumerate(words):
        prev = words[i - 1] if i else ""
        if w in _SBS:
            size = w[0] if w in ("hsbs", "fsbs") else ("h" if prev in _HALF else "f" if prev in _FULL else None)
            return "sbs", size
        if w in _TAB_SIZED:
            return "tab", w[0]
        if w in _TAB_PLAIN and (has3d or prev in _HALF | _FULL):
            return "tab", "h" if prev in _HALF else "f" if prev in _FULL else None
    return None, None


def probe_kind(data: dict | None) -> str | None:
    """The 3D layout ffprobe reports: the Matroska StereoMode flag or stereo side data, or an MVC stream."""
    for st in (data or {}).get("streams", []):
        if st.get("codec_type") != "video":
            continue
        prof = (st.get("profile") or "").lower()
        if "mvc" in (st.get("codec_name") or "").lower() or "stereo" in prof or "multiview" in prof:
            return "mvc"
        mode = str((st.get("tags") or {}).get("stereo_mode") or (st.get("tags") or {}).get("STEREO_MODE") or "").lower()
        if mode.startswith("block"):
            return "mvc"
        if mode in ("left_right", "right_left") or "side" in mode:
            return "sbs"
        if mode in ("top_bottom", "bottom_top") or "top" in mode:
            return "tab"
        for sd in st.get("side_data_list") or []:
            if str(sd.get("side_data_type", "")).lower().startswith("stereo 3d"):
                t = str(sd.get("type", "")).lower()
                if "side" in t:
                    return "sbs"
                if "top" in t:
                    return "tab"
        break           # only the main video stream counts
    return None


def format_for(rel_path: str, summ: dict | None) -> str | None:
    """The Jellyfin 3D format (FSBS, HSBS, FTAB, HTAB or MVC) of a film, or None for a 2D one. The name decides
    first (folder or file), then what the file itself says; half or full comes from the name, else the size."""
    kind, size = None, None
    parts = rel_path.split(os.sep)
    for part in [os.path.splitext(parts[-1])[0]] + parts[-2::-1]:     # the file name, then its folders
        kind, size = name_format(part)
        if kind:
            break
    s = summ or {}
    kind = kind or s.get("stereo")
    if not kind:
        return None
    if kind == "mvc":
        return "MVC"
    w, h = int(s.get("width") or 0), int(s.get("height") or 0)
    if not size:
        # full side by side doubles the width (3840x1080), full top-and-bottom doubles the height (1920x2160)
        if kind == "sbs":
            size = "f" if w and h and w / h >= 3 else "h"
        else:
            size = "f" if w and h and h / w >= 0.9 else "h"
    return ("F" if size == "f" else "H") + ("SBS" if kind == "sbs" else "TAB")


def tag(fmt: str) -> str:
    """The file name suffix Jellyfin reads, e.g. ".3D.FSBS"."""
    return f".3D.{fmt}"


def clean_title(title: str | None) -> str | None:
    """Take the 3D words out of a parsed title ("Guardians of the Galaxy 3D SBS" → "Guardians of the Galaxy")."""
    if not title:
        return title
    out = re.sub(r"\s{2,}", " ", _TITLE_WORDS.sub(" ", title)).strip(" -._")
    return out or title
