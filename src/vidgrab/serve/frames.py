"""The Canvas's frames.json (written by vidgrab.frames into the library folder) as the phone may see it: every
frame tied to a queue row by id instead of a file path, pictures addressed by file name only."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path, PurePosixPath

FRAMES_DIRNAME = ".vidgrab-frames"
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")
_NAME_OK = re.compile(r"^[A-Za-z0-9._ \-\[\]()]+$")   # one file name, as vidgrab.frames writes them

NO_FRAMES = "No frames yet. In VidGrab: gear menu → Generate Canvas frames."


def _norm(p) -> str:
    return os.path.normcase(os.path.abspath(str(p)))


def frame_path(root: Path | None, name: str) -> Path | None:
    """The picture file for a frame name from the manifest, or None for anything that is not one."""
    if root is None or not name or not _NAME_OK.match(name) or name.startswith(".") or ".." in name:
        return None
    if Path(name).suffix.lower() not in IMAGE_SUFFIXES:
        return None
    p = Path(root) / FRAMES_DIRNAME / name
    return p if p.is_file() else None


def load(root: Path | None, rows) -> dict:
    """{"frames": [...], "error": ""}: each frame = id, frame (picture name), title, ts, genre, site, duration,
    rowId (the playable queue row for that video, else None), search (what the search box matches against)."""
    if root is None or not Path(root).is_dir():
        return {"frames": [], "error": "The library folder is not available."}
    root = Path(root)
    path = root / "frames.json"
    if not path.is_file():
        return {"frames": [], "error": NO_FRAMES}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return {"frames": [], "error": f"Could not read frames.json ({type(e).__name__})."}
    if not isinstance(data, list):
        return {"frames": [], "error": "frames.json has no frames."}
    by_path = {_norm(r.path): r.id for r in rows if getattr(r, "playable", False)}
    out = []
    for n, f in enumerate(data):
        if not isinstance(f, dict) or not f.get("frameFile"):
            continue
        name = PurePosixPath(str(f["frameFile"])).name
        if not _NAME_OK.match(name) or Path(name).suffix.lower() not in IMAGE_SUFFIXES:
            continue
        vf = str(f.get("videoFile") or "")
        rid = by_path.get(_norm(root / vf)) if vf else None
        title = str(f.get("title") or "") or (PurePosixPath(vf).stem if vf else "") or "video"
        search = " ".join(str(f.get(k) or "") for k in ("title", "videoFile", "genre", "site")).lower()
        out.append({"id": n, "frame": name, "title": title, "ts": str(f.get("timestamp") or ""),
                    "genre": str(f.get("genre") or ""), "site": str(f.get("site") or ""),
                    "duration": int(f.get("duration") or 0), "rowId": rid, "search": search})
    return {"frames": out, "error": "" if out else "frames.json has no frames."}
