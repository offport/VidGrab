"""Pictures for the cards: the -poster.jpg sidecar next to a video, else one frame extracted with ffmpeg into the
session's temp folder (wiped on exit, so incognito stays true); and the trick-play strip (a sprite sheet of
frames) behind the hover preview. At most two ffmpeg runs at a time."""
from __future__ import annotations

import subprocess
import threading
from pathlib import Path

from ..core import library, strips
from .catalog import Row

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
_gate = threading.BoundedSemaphore(2)
_locks: dict[str, threading.Lock] = {}
_locks_lock = threading.Lock()
IMAGE_MIME = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}


def _lock_for(key: str) -> threading.Lock:
    with _locks_lock:
        return _locks.setdefault(key, threading.Lock())


def image_mime(data: bytes) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/jpeg"


def poster_for(video: Row, cache_dir: Path | None, ffmpeg: Path | None) -> Path | None:
    """A readable image file for the card, or None when the video has no sidecar and no frame could be extracted."""
    if not video.path:
        return None
    side = library.find_poster(Path(video.path))
    if side is not None:
        return side
    if cache_dir is None or ffmpeg is None or not Path(ffmpeg).is_file():
        return None
    out = Path(cache_dir) / f"poster-{video.id}.jpg"
    with _lock_for(f"poster:{video.id}"):   # one extraction per video, however many cards ask at once
        if out.is_file():
            return out
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            return None
        at = max(1.0, min((video.duration or 0.0) * 0.1, 60.0))
        cmd = [str(ffmpeg), "-y", "-v", "error", "-ss", f"{at:.1f}", "-i", video.path, "-frames:v", "1",
               "-vf", "scale=640:-2", "-q:v", "4", str(out)]
        with _gate:
            try:
                subprocess.run(cmd, capture_output=True, timeout=30, creationflags=_NO_WINDOW,
                               stdin=subprocess.DEVNULL)
            except (subprocess.TimeoutExpired, OSError):
                return None
        return out if out.is_file() and out.stat().st_size > 0 else None


def strip_for(video: Row, strips_dir: Path | None, ffmpeg: Path | None) -> tuple[Path, strips.StripPlan] | None:
    """The sprite sheet for a playable row (built once, then cached in strips_dir) and its plan, or None."""
    if not video.playable or not video.duration or strips_dir is None or ffmpeg is None or not Path(ffmpeg).is_file():
        return None
    p = strips.plan(video.duration)
    out = Path(strips_dir) / strips.strip_name(video.path)
    with _lock_for(f"strip:{video.id}"):
        if out.is_file():
            return out, p
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            return None
        with _gate:
            try:
                res = subprocess.run(strips.ffmpeg_cmd(Path(video.path), out, p, ffmpeg), capture_output=True,
                                     timeout=240, creationflags=_NO_WINDOW, stdin=subprocess.DEVNULL)
            except (subprocess.TimeoutExpired, OSError):
                return None
        if res.returncode != 0 or not out.is_file() or out.stat().st_size == 0:
            try:
                out.unlink(missing_ok=True)
            except OSError:
                pass
            return None
        return out, p
