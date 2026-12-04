"""ffprobe checks: a real video stream, a real duration (default >= 30 s), not a single frame or image."""
from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path

from ..core import bins
from ..core.urls import UA

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
IMAGE_FORMATS = ("gif", "webp", "image2", "png_pipe", "jpeg_pipe", "bmp_pipe", "mjpeg")


@dataclass
class Probe:
    ok: bool
    reason: str = ""
    duration_s: float | None = None
    width: int = 0
    height: int = 0
    has_video: bool = False
    nb_frames: int | None = None
    vcodec: str = ""
    format_name: str = ""

    @property
    def resolution(self) -> str:
        return f"{self.width}x{self.height}" if self.width and self.height else ""

    @property
    def probe_failed(self) -> bool:
        """ffprobe itself could not run or read the file (as opposed to the file failing a rule)."""
        return not self.ok and self.reason.startswith("ffprobe")


def _f(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def ffprobe(src: str | Path, referer: str | None = None, timeout: int = 60) -> Probe:
    exe = bins.tool("ffprobe")
    if not exe.is_file():
        return Probe(False, "ffprobe.exe is missing from ./bin")
    cmd = [str(exe), "-v", "error", "-print_format", "json", "-show_format", "-show_streams"]
    s = str(src)
    if s.lower().startswith(("http://", "https://")):
        cmd += ["-user_agent", UA]
        if referer:
            cmd += ["-headers", f"Referer: {referer}\r\n"]
    cmd.append(s)
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return Probe(False, "ffprobe timed out")
    except OSError as e:
        return Probe(False, f"ffprobe could not start: {e}")
    if p.returncode != 0 or not p.stdout.strip():
        err = [l for l in (p.stderr or "").splitlines() if l.strip()]
        return Probe(False, f"ffprobe: {err[-1].strip() if err else 'no output'}"[:200])
    try:
        data = json.loads(p.stdout)
    except ValueError:
        return Probe(False, "ffprobe: unreadable output")
    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    vids = [st for st in streams if st.get("codec_type") == "video"
            and not int((st.get("disposition") or {}).get("attached_pic") or 0)]
    v = max(vids, key=lambda st: int(st.get("width") or 0) * int(st.get("height") or 0), default=None)
    dur = _f(fmt.get("duration"))
    if dur is None and v is not None:
        dur = _f(v.get("duration"))
    nb = v.get("nb_frames") if v else None
    return Probe(True, "", dur, int((v or {}).get("width") or 0), int((v or {}).get("height") or 0),
                 has_video=v is not None, nb_frames=int(nb) if isinstance(nb, str) and nb.isdigit() else None,
                 vcodec=str((v or {}).get("codec_name") or ""), format_name=str(fmt.get("format_name") or ""))


def verify_file(path: str | Path, min_duration_s: int = 30, allow_short: bool = False) -> Probe:
    """The downloaded file must be a real video of at least min_duration_s (unless allow_short)."""
    p = ffprobe(path)
    if not p.ok:
        return p

    def fail(reason: str) -> Probe:
        return replace(p, ok=False, reason=reason)

    if any(f in p.format_name.split(",") for f in IMAGE_FORMATS):
        return fail(f"image file ({p.format_name}), not a video")
    if not p.has_video:
        return fail("no video stream (audio-only or not a media file)")
    if p.duration_s is None or p.duration_s <= 0:
        return fail("no duration (not a playable video)")
    if (p.nb_frames is not None and p.nb_frames <= 1) or p.duration_s < 1:
        return fail("single frame / still image")
    if not allow_short and p.duration_s < min_duration_s:
        return fail(f"too short: {p.duration_s:.0f} s < {min_duration_s} s minimum (ad/GIF-like); "
                    "enable 'allow short clips' to keep such files")
    return p
