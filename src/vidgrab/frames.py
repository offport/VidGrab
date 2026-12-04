"""Frame extraction for the Canvas view.

Samples a handful of frames from each library video with the bundled ffmpeg and writes a frames.json manifest
the Canvas reads. The JPGs go under <library>/.vidgrab-frames/ (hidden, so the library scan and Jellyfin skip
them); frames.json sits in the library root next to the videos. No third-party dependencies - just ffmpeg /
ffprobe from ./bin.

    python -m vidgrab.frames <library> [--per-video N] [--width W] [--force]

Re-running is cheap: a frame whose JPG already exists is not re-extracted unless --force is given.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable

from .core import bins, library
from .core.model import safe_name, site_of

FRAMES_DIRNAME = ".vidgrab-frames"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_NFO_TITLE = re.compile(r"<title>(.*?)</title>", re.S | re.I)
_NFO_GENRE = re.compile(r"<genre>(.*?)</genre>", re.S | re.I)


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          creationflags=_NO_WINDOW)


def probe_duration(ffprobe: str, path: Path) -> float:
    try:
        r = _run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of",
                  "default=noprint_wrappers=1:nokey=1", str(path)])
        return float((r.stdout or "").strip())
    except (ValueError, OSError):
        return 0.0


def read_meta(video: Path) -> tuple[str, str]:
    """(title, genre) from a sibling .nfo or .info.json; falls back to the file stem and ''."""
    nfo = video.with_suffix(".nfo")
    if nfo.exists():
        try:
            text = nfo.read_text(encoding="utf-8", errors="replace")
            tm, gm = _NFO_TITLE.search(text), _NFO_GENRE.search(text)
            if tm:
                return tm.group(1).strip(), (gm.group(1).strip() if gm else "")
        except OSError:
            pass
    info = video.with_suffix(".info.json")
    if info.exists():
        try:
            data = json.loads(info.read_text(encoding="utf-8", errors="replace"))
            return (data.get("title") or video.stem), (", ".join(data.get("categories") or []) or "")
        except (OSError, ValueError):
            pass
    return video.stem, ""


def _fmt_ts(seconds: float) -> str:
    s = max(0, int(seconds))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def extract(root: str | Path, per_video: int = 6, width: int = 360, force: bool = False,
            log: Callable[[str], None] = print, is_cancelled: Callable[[], bool] = lambda: False,
            on_progress: Callable[[int, int], None] = lambda done, total: None) -> int:
    """Build <root>/frames.json and the frame JPGs. Returns the number of videos processed.

    on_progress(done, total) is called as each video is processed, for a count-only progress indicator."""
    root = Path(root)
    if not root.is_dir():
        log(f"ERROR: library folder not available: {root}")
        return 0
    ffmpeg, ffprobe = str(bins.tool("ffmpeg")), str(bins.tool("ffprobe"))
    frames_dir = root / FRAMES_DIRNAME
    frames_dir.mkdir(exist_ok=True)
    videos = library.video_files(root)
    log(f"scan: {len(videos)} video(s)")
    on_progress(0, len(videos))
    manifest: list[dict] = []
    done = 0
    for n, video in enumerate(videos, 1):
        if is_cancelled():
            log("cancelled")
            break
        on_progress(n, len(videos))
        rel = video.resolve().relative_to(root.resolve()).as_posix()
        dur = probe_duration(ffprobe, video)
        title, genre = read_meta(video)
        key = f"{safe_name(video.stem, 60)}_{abs(hash(rel)) % 100000:05d}"
        times = [dur * (i + 1) / (per_video + 1) for i in range(per_video)] if dur > 0 \
            else [i * 5.0 for i in range(per_video)]
        log(f"[{n}/{len(videos)}] {rel}")
        for i, t in enumerate(times):
            jpg = frames_dir / f"{key}_{i:02d}.jpg"
            if force or not jpg.exists():
                _run([ffmpeg, "-y", "-loglevel", "error", "-ss", f"{t:.3f}", "-i", str(video),
                      "-frames:v", "1", "-vf", f"scale={width}:-2", "-q:v", "3", str(jpg)])
            if jpg.exists() and jpg.stat().st_size > 0:
                manifest.append({"videoFile": rel, "frameFile": f"{FRAMES_DIRNAME}/{jpg.name}",
                                 "timestamp": _fmt_ts(t), "title": title, "genre": genre,
                                 "duration": int(dur), "site": site_of(rel)})
        done += 1
    tmp = root / "frames.json.tmp"
    tmp.write_text(json.dumps(manifest, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(root / "frames.json")
    log(f"done: {len(manifest)} frames from {done} video(s) -> frames.json")
    return done


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(prog="vidgrab.frames", description="Extract frames + frames.json for the Canvas view.")
    ap.add_argument("library", help="the library root (the videos' output folder)")
    ap.add_argument("--per-video", type=int, default=6)
    ap.add_argument("--width", type=int, default=360)
    ap.add_argument("--force", action="store_true", help="re-extract frames even if the JPG already exists")
    a = ap.parse_args(argv)
    extract(a.library, per_video=a.per_video, width=a.width, force=a.force)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
