"""Hero reel: a few high-quality frames pulled from the library's own videos for the hero's animated backdrop.

ffmpeg decodes each frame straight to stdout and it is kept only as an in-memory pixmap - nothing is written to
disk, so it holds to the "nothing but the videos, and only on Z:" rule even though the session temp is on C:.
A handful of fast key-frame seeks run once off the GUI thread; the hero then just cross-fades the cached frames.
"""
from __future__ import annotations

import random
import subprocess
import threading

from PySide6.QtCore import QObject, QRunnable, Signal

from ..core import bins

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
REEL_H = 540  # extract this tall; the hero (210 px) downscales it, so it stays crisp


class ReelSignals(QObject):
    frame = Signal(bytes)  # one JPEG frame, held in memory only


def _grab(ffmpeg: str, path: str, at: float) -> bytes:
    """One frame at `at` seconds, as JPEG bytes on stdout (never a temp file)."""
    cmd = [ffmpeg, "-v", "error", "-ss", f"{at:.1f}", "-i", path, "-frames:v", "1",
           "-vf", f"scale=-2:{REEL_H}", "-f", "image2", "-c:v", "mjpeg", "-q:v", "3", "pipe:1"]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=30, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
        return r.stdout if r.returncode == 0 else b""
    except (subprocess.TimeoutExpired, OSError):
        return b""


class ReelJob(QRunnable):
    """Grab one frame from each of up to `count` library videos (shuffled), emitting JPEG bytes as they are ready."""

    def __init__(self, sources: list[tuple[str, float]], sig: ReelSignals, stop: threading.Event, count: int = 10):
        super().__init__()
        self.sources = list(sources)
        self.sig, self.stop, self.count = sig, stop, count
        self.setAutoDelete(True)

    def run(self) -> None:
        ff = bins.tool("ffmpeg")
        if not ff.is_file():
            return
        picks = self.sources[:]
        random.shuffle(picks)
        got = 0
        for path, dur in picks:
            if self.stop.is_set() or got >= self.count:
                return
            at = max(1.0, (dur or 30.0) * random.uniform(0.2, 0.75))
            data = _grab(str(ff), path, at)
            if data and not self.stop.is_set():
                self.sig.frame.emit(bytes(data))
                got += 1
