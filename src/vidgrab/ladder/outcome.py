"""Result of one ladder step (shared by the yt-dlp steps and the page sniff)."""
from __future__ import annotations

from dataclasses import dataclass

from .classify import Blocker


@dataclass
class StepOutcome:
    ok: bool
    blocker: Blocker | None = None
    file: str = ""
    duration_s: float | None = None
    resolution: str = ""
    method: str = ""  # label of the step that produced the file, e.g. "page sniff > embed yt-dlp direct"
    meta: dict | None = None  # what the step learned about the video (yt-dlp info / page metadata), for filing
    thumb: str = ""  # a thumbnail file the step saved next to the video (staging), if any
    info_json: str = ""  # yt-dlp's .info.json in staging, if any
