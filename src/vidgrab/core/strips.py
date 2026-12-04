"""Trick-play thumbnail strips (sprite sheets built by ffmpeg): the plan and the command, Qt-free so both the
desktop player/hover preview (ui/trickplay) and the web server's card preview (serve/) build identical sheets."""
from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from . import bins

THUMB_W, THUMB_H = 384, 216   # 16:9 cell (2x), so the hover/scrub preview is big and stays crisp
COLS = 10
MAX_THUMBS = 120              # 10 x 12 sheet at most (3840 x 2592 px)
MIN_INTERVAL_S = 2.0


@dataclass(frozen=True)
class StripPlan:
    duration_s: float
    interval_s: float
    count: int
    cols: int = COLS

    @property
    def rows(self) -> int:
        return max(1, math.ceil(self.count / self.cols))

    def index_for(self, t_s: float) -> int:
        return max(0, min(self.count - 1, int(t_s / self.interval_s)))

    def to_json(self) -> dict:
        return {"duration": self.duration_s, "interval": self.interval_s, "count": self.count, "cols": self.cols,
                "rows": self.rows, "w": THUMB_W, "h": THUMB_H}


def plan(duration_s: float) -> StripPlan:
    """One thumbnail every >= 2 s, at most MAX_THUMBS over the whole file."""
    d = max(1.0, float(duration_s))
    count = int(min(MAX_THUMBS, max(1, math.ceil(d / MIN_INTERVAL_S))))
    return StripPlan(d, d / count, count)


def ffmpeg_cmd(src: Path, out: Path, p: StripPlan, ffmpeg: Path | str | None = None) -> list[str]:
    """Decode key frames only (fast on long files), sample one per interval, letterbox to the cell, tile."""
    vf = (f"fps=1/{p.interval_s:.4f},scale={THUMB_W}:{THUMB_H}:force_original_aspect_ratio=decrease,"
          f"pad={THUMB_W}:{THUMB_H}:(ow-iw)/2:(oh-ih)/2,tile={p.cols}x{p.rows}")
    return [str(ffmpeg or bins.tool("ffmpeg")), "-y", "-v", "error", "-skip_frame", "nokey", "-i", str(src),
            "-vf", vf, "-frames:v", "1", "-q:v", "5", str(out)]


def strip_name(src: str) -> str:
    """The cached sheet's file name for a video path (one per file, however many views ask)."""
    import hashlib
    return hashlib.sha1(str(src).encode("utf-8", "replace")).hexdigest()[:12] + ".jpg"
