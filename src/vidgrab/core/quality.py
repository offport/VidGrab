"""Quality picker: "up to" a height with graceful fallback, never failing because of quality.

Labels (UI) <-> (max_height, audio_only). Best = (None, False). Per-item quality overrides the Settings default.
"""
from __future__ import annotations

import re
from dataclasses import replace

from .model import Item, Settings

BEST, AUDIO = "Best", "Audio only"
HEIGHTS = (2160, 1440, 1080, 720, 480, 360)
LABELS = (BEST, *(f"{h}p" for h in HEIGHTS), AUDIO)

_HINT = re.compile(r"(?<![0-9])(2160|1440|1080|720|480|360|240)(?:p|P)?(?![0-9])")


def parse(label: str) -> tuple[int | None, bool]:
    """'Best' -> (None, False); '1080p' -> (1080, False); 'Audio only' -> (None, True)."""
    lab = (label or "").strip().lower()
    if lab in ("", "best"):
        return None, False
    if lab.startswith("audio"):
        return None, True
    m = re.match(r"(\d{3,4})p?$", lab)
    return (int(m.group(1)), False) if m else (None, False)


def label(max_height: int | None, audio_only: bool) -> str:
    if audio_only:
        return AUDIO
    return f"{max_height}p" if max_height else BEST


def effective(settings: Settings, item: Item) -> Settings:
    """Settings for this item: its own quality when set, else the global default."""
    if not item.quality:
        return settings
    h, audio = parse(item.quality)
    return replace(settings, max_height=h, audio_only=audio)


def format_args(max_height: int | None, audio_only: bool) -> list[str]:
    """yt-dlp -f selector. With a height: best <= H (video+audio), else best <= H (single file),
    else the best overall, so an unavailable height never fails the download."""
    if audio_only:
        return ["-f", "ba/b", "-x", "--audio-format", "m4a"]
    if max_height:
        h = f"[height<={max_height}]"
        return ["-f", f"bv*{h}+ba/b{h}/bv*+ba/b", "--merge-output-format", "mp4"]
    return ["-f", "bv*+ba/b", "--merge-output-format", "mp4"]


def height_of(resolution: str) -> int | None:
    """'1920x1080' -> 1080; '1080p' -> 1080; '' -> None."""
    if not resolution:
        return None
    if "x" in resolution:
        tail = resolution.split("x")[-1]
        return int(tail) if tail.isdigit() else None
    m = re.match(r"(\d{3,4})p?$", resolution.strip())
    return int(m.group(1)) if m else None


def height_hint(url: str) -> int | None:
    """Resolution hint in a media URL ('..._1080p.mp4', '/720/..'); None when there is none."""
    path = url.split("?", 1)[0]
    hits = [int(m.group(1)) for m in _HINT.finditer(path)]
    return max(hits) if hits else None


def order_for(urls_heights: list[tuple[str, int | None]], max_height: int | None) -> list[int]:
    """Stable order of candidate indexes for 'up to H': those at or below H first (largest first),
    then the rest (smallest first). Unknown heights keep their rank position among the first group."""
    if not max_height:
        return list(range(len(urls_heights)))
    fit = [i for i, (_, h) in enumerate(urls_heights) if h is None or h <= max_height]
    over = [i for i, (_, h) in enumerate(urls_heights) if h is not None and h > max_height]
    fit.sort(key=lambda i: -(urls_heights[i][1] or 0))
    over.sort(key=lambda i: urls_heights[i][1] or 0)
    return fit + over


def best_first(ranked: list, heights: list[int | None], band: float = 15.0) -> list:
    """'Best' with no height cap: within the top score band (the main player's own quality variants) the largest
    known height goes first, then the variants with no known height in rank order; everything else keeps its rank.
    Without this a page that lists 360p before 1080p hands over the 360p file."""
    if len(ranked) < 2:
        return ranked
    top = ranked[0].score
    grp = [i for i, c in enumerate(ranked) if c.score >= top - band]
    in_grp = set(grp)
    known = sorted((i for i in grp if heights[i]), key=lambda i: -heights[i])
    unknown = [i for i in grp if not heights[i]]
    rest = [i for i in range(len(ranked)) if i not in in_grp]
    return [ranked[i] for i in known + unknown + rest]


def actual_label(item: Item, settings: Settings | None = None) -> str:
    """What the row shows: the real height, plus '(asked 2160p)' when it fell back."""
    if item.quality:
        h, audio = parse(item.quality)
    elif settings is not None:
        h, audio = settings.max_height, settings.audio_only
    else:
        h, audio = None, False
    if audio:
        return "audio"
    got = height_of(item.resolution)
    if got is None:
        return item.resolution or ""
    text = f"{got}p"
    if h and got < h - 16:  # fell back below the asked height (16 px of rounding, e.g. 1088, still counts as asked)
        text += f" (asked {h}p)"
    return text
