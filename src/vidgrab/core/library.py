"""Library scan: the videos already in the output folder, shown as rows when the app starts or the folder changes.

Both layouts are read: <root>/<site>/file (and <root>/file), and the Jellyfin tree <root>/<Show>/Season <YYYY>/file.
Hidden folders (the .vidgrab work folder among them) and the system's are skipped.

Only a file that ffprobe confirms as a real video (a video stream and a duration) becomes a Done row; anything
else that looks like a video file (a stub, a truncated download) becomes a failed row with the reason, never Done.
Read-only: nothing is downloaded, moved or written.
"""
from __future__ import annotations

import json
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable

from ..core import jellyfin
from ..core.model import DONE, Item
from ..ladder import classify as C
from ..sniff import probe

VIDEO_EXT = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".ts", ".m4a"}
SKIP_SUFFIX = (".part", ".ytdl", ".tmp", ".temp")
METHOD = "library"
DEPTH = 3  # root/file, root/<site>/file, root/<Show>/Season <YYYY>/file
POSTER_SUFFIXES = ("-poster.jpg", "-fanart.jpg", "-thumb.jpg", "-poster.webp", "-fanart.webp", "-thumb.webp",
                   "-poster.png", "-fanart.png", "-thumb.png")  # picture sidecars the layouts write next to a video


def find_poster(video: Path) -> Path | None:
    """An existing picture sidecar next to a video (its own folder in the movie layout, or the output root in flat)."""
    base = Path(video).with_suffix("")
    for suf in POSTER_SUFFIXES:
        p = base.with_name(base.name + suf)
        if p.is_file():
            return p
    return None


def _subdirs(d: Path) -> list[Path]:
    try:
        return sorted(x for x in d.iterdir() if x.is_dir() and not x.name.startswith((".", "$"))
                      and x.name != "System Volume Information")
    except OSError:
        return []


def video_files(root: Path, per_site_folder: bool = True, depth: int = DEPTH) -> list[Path]:
    """Every video file up to `depth` folders below the root (both layouts); hidden/system folders skipped.
    per_site_folder is kept for callers; the walk is the same either way."""
    root = Path(root)
    if not root.is_dir():
        return []
    out: list[Path] = []

    def take(d: Path, level: int) -> None:
        try:
            for f in sorted(d.iterdir()):
                if f.is_file() and f.suffix.lower() in VIDEO_EXT and not f.name.lower().endswith(SKIP_SUFFIX):
                    out.append(f)
        except OSError:
            return
        if level < depth:
            for sub in _subdirs(d):
                take(sub, level + 1)

    take(root, 1)
    return out


def title_from(path: Path) -> str:
    """The title in a file name: the episode title of a filed video, else the name without the ' [id]' suffix."""
    return jellyfin.title_from_name(path)


_NFO_URL = re.compile(r'<uniqueid[^>]*type="url"[^>]*>([^<]+)</uniqueid>', re.IGNORECASE)


def source_url(path: Path) -> str:
    """Recover the original download URL from the sidecar the download wrote next to the file.

    Prefers yt-dlp's <stem>.info.json (webpage_url/original_url); falls back to the <stem>.nfo's url uniqueid.
    Read-only (the sidecars stay put). Returns "" when neither sidecar is present.
    """
    info = path.with_name(path.stem + ".info.json")
    if info.is_file():
        try:
            d = json.loads(info.read_text(encoding="utf-8", errors="replace"))
            u = d.get("webpage_url") or d.get("original_url")
            if u:
                return str(u).strip()
        except (OSError, ValueError):
            pass
    nfo = path.with_name(path.stem + ".nfo")
    if nfo.is_file():
        try:
            m = _NFO_URL.search(nfo.read_text(encoding="utf-8", errors="replace"))
            if m:
                return m.group(1).strip()
        except OSError:
            pass
    return ""


_BAD_NAME = re.compile(r'[\\/:*?"<>|\r\n\t]')


def safe_name(name: str) -> str:
    """A filesystem-safe base name: no path separators or reserved characters, no trailing dots or spaces."""
    return _BAD_NAME.sub("_", name).strip().rstrip(". ")


def rename_fileset(video: Path, new_stem: str) -> Path:
    """Rename a downloaded video and every sidecar sharing its stem (.nfo, .info.json, -thumb/-poster/-fanart, ...)
    to `new_stem`, keeping each file's own extension/suffix. Returns the new video path.

    All destinations are checked before anything moves, so a name clash leaves the whole set untouched (OSError).
    """
    video = Path(video)
    parent, old = video.parent, video.stem
    pairs: list[tuple[Path, Path]] = []
    moved = parent / (new_stem + video.suffix)
    for f in sorted(parent.iterdir()):
        if not f.is_file() or not f.name.startswith(old):
            continue
        tail = f.name[len(old):]
        if not tail or tail[0] not in ".-":   # the video (".mp4") and its sidecars (".nfo", "-thumb.jpg", ...)
            continue
        dest = parent / (new_stem + tail)
        pairs.append((f, dest))
        if tail == video.suffix:
            moved = dest
    for src, dest in pairs:
        if dest != src and dest.exists():
            raise OSError(f"{dest.name} already exists")
    for src, dest in pairs:
        if dest != src:
            src.rename(dest)
    return moved


def rename_item(it, new_name: str, favorites=None) -> str:
    """Rename a Done row's video (and its sidecars) to the name given, keeping the extension; the row follows (its
    file, link and title) and so does its star. '' when done (or when the name is the one it has), else why not."""
    if getattr(it, "status", "") != DONE or not getattr(it, "file", ""):
        return "Only a downloaded video can be renamed."
    src = Path(it.file)
    if not src.is_file():
        return "That file is no longer there."
    new = safe_name(new_name if isinstance(new_name, str) else "")
    if not new:
        return "Type a name first."
    if len(new) > 180:
        return "That name is too long (at most 180 characters)."
    if new == src.stem:
        return ""
    try:
        moved = rename_fileset(src, new)
    except OSError as e:
        return f"Could not rename it: {e.strerror or e}"
    it.file = str(moved)
    it.url = moved.resolve().as_uri()
    it.title = title_from(moved)
    if favorites is not None:
        favorites.rename(src.name, moved.name)
    return ""


def item_for(path: Path, root: Path) -> Item:
    """One row for one file: Done when ffprobe confirms a video, otherwise Failed with the reason."""
    it = Item(url=path.resolve().as_uri(), original_url=source_url(path))
    it.file = str(path)
    it.title = title_from(path)
    it.method = METHOD
    try:  # the first folder below the root: the site, or the show in the Jellyfin layout
        rel = path.resolve().relative_to(Path(root).resolve())
        it.site_name = rel.parts[0] if len(rel.parts) > 1 else (Path(root).name or str(root))
    except ValueError:
        it.site_name = path.parent.name
    try:
        st = path.stat()
        it.size_bytes = st.st_size
        it.finished = datetime.fromtimestamp(st.st_ctime).isoformat(timespec="seconds")  # when the file landed here
    except OSError:
        it.size_bytes = 0
    pr = probe.verify_file(path, min_duration_s=1, allow_short=True)
    if pr.ok:
        it.status, it.reason = DONE, ""
        it.duration_s, it.resolution, it.percent = pr.duration_s, pr.resolution, 100.0
    else:
        it.status = C.FAILED
        it.reason = f"Not a playable video ({pr.reason}); it is in the folder but it is not a download that worked."
    it.log.append(f"[library] found in {path.parent}")
    return it


def scan(root: Path | str, per_site_folder: bool, known_files: set[str] | None = None,
         progress: Callable[[int, int, Item | None], None] | None = None,
         stop: threading.Event | None = None) -> list[Item]:
    """Rows for every video file under the output folder that the queue does not already show.
    progress(done, total, row) is called once as (0, total, None) when the files are listed and once per file after
    its ffprobe with the new row, so a GUI can show a bar and add rows while the scan runs (one ffprobe per file
    adds up on a big or slow folder). stop (an Event) ends the scan early; the rows so far are returned."""
    root = Path(root)
    known = {str(Path(k).resolve()).lower() for k in (known_files or set()) if k}
    files = [f for f in video_files(root, per_site_folder) if str(f.resolve()).lower() not in known]
    total = len(files)
    if progress:
        progress(0, total, None)
    rows: list[Item] = []
    for n, f in enumerate(files, 1):
        if stop is not None and stop.is_set():
            break
        it = item_for(f, root)
        rows.append(it)
        if progress:
            progress(n, total, it)
    return rows
