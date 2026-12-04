"""Ladder steps 1-3: yt-dlp direct, direct with browser impersonation, + cookies, forced generic extractor."""
from __future__ import annotations

import shutil
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from ..core import bins, quality
from ..core.model import Settings


def _is_youtube(url: str) -> bool:
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return host in ("youtube.com", "youtu.be", "m.youtube.com", "music.youtube.com") or host.endswith(".youtube.com")


@lru_cache(maxsize=1)
def js_runtime_args() -> list[str]:
    """yt-dlp needs a JavaScript runtime to solve YouTube's n-challenge; without it those formats are throttled
    away and only low-res progressive (360p) is left. Its EJS solver scripts are bundled in the official
    yt-dlp.exe, so all that is missing is the runtime. We pass whichever runtime we find, by full path, so the
    yt-dlp subprocess uses it even when the GUI was launched without that runtime on its PATH. Deno is yt-dlp's
    preferred one, then Node, then Bun. None found -> no flag, and YouTube falls back to the 360p android
    formats (still a download, not a failure)."""
    import os
    home = os.path.expanduser("~")
    known = {
        "deno": [os.path.join(home, ".deno", "bin", "deno.exe")],
        "node": [r"C:\Program Files\nodejs\node.exe", r"C:\Program Files (x86)\nodejs\node.exe",
                 os.path.join(os.environ.get("ProgramW6432", r"C:\Program Files"), "nodejs", "node.exe")],
        "bun": [os.path.join(home, ".bun", "bin", "bun.exe")],
    }
    for rt in ("deno", "node", "bun"):
        path = shutil.which(rt) or next((p for p in known[rt] if os.path.isfile(p)), None)
        if path:
            return ["--js-runtimes", f"{rt}:{path}"]
    return []

STEP_DIRECT, STEP_COOKIES, STEP_GENERIC = "yt-dlp direct", "yt-dlp + cookies", "yt-dlp generic"
STEP_IMPERSONATE = "yt-dlp impersonate"  # step 1 again with a browser TLS fingerprint (curl_cffi), after a 403/Cloudflare

# VidGrab's own yt-dlp plugin (assets/yt-dlp-plugins): fills in a format's height from its file name when the
# extractor left it unknown, so "best" is really the best and not the 240p file (some sites name their files
# '...-1080p_60fps.mp4' and the site's extractor only reads '-1080p.mp4'). pre_process = before the format is chosen.
HEIGHT_HINT_PP = "VidGrabHeightHint:when=pre_process"

PROG = "VGPROG"
DONE = "VGDONE"
# Raw numeric fields (NA when unknown) are easier to parse than the *_str variants.
PROGRESS_TEMPLATE = (f"download:{PROG} %(progress.downloaded_bytes)s|%(progress.total_bytes)s|"
                     "%(progress.total_bytes_estimate)s|%(progress.speed)s|%(progress.eta)s")
DONE_TEMPLATE = f"after_move:{DONE} %(duration)s|%(resolution)s|%(filepath)s"


def build_cmd(step: str, url: str, s: Settings, out_dir: Path, tmp_dir: Path, sidecars: bool = False) -> list[str]:
    """sidecars=True (the shows layout) also writes the .info.json and the thumbnail (as jpg) next to the file in
    out_dir, which is then the staging folder; filing turns them into the episode's .nfo and -thumb.jpg."""
    fmt = quality.format_args(s.max_height, s.audio_only)  # "up to" H with fallback to the best overall
    side = (["--write-info-json", "--write-thumbnail", "--convert-thumbnails", "jpg"] if sidecars
            else ["--no-write-info-json", "--no-write-thumbnail"])
    cmd = [str(bins.tool("yt-dlp")), "--ignore-config", "--no-cache-dir", "--no-playlist",
           "--no-colors", "--newline", "--encoding", "utf-8", "--windows-filenames", "--no-mtime",
           *side, "--no-write-subs", "--no-write-description",
           "--ffmpeg-location", str(bins.bin_dir()),
           # An explicit --plugin-dirs also keeps plugins from the user's profile out of the run.
           "--plugin-dirs", str(bins.plugin_dir()), "--use-postprocessor", HEIGHT_HINT_PP,
           "-P", f"home:{out_dir}", "-P", f"temp:{tmp_dir}", "-o", s.template,
           "--progress", "--progress-template", PROGRESS_TEMPLATE,
           "--no-simulate", "--print", DONE_TEMPLATE, *fmt]
    if s.skip_existing:
        # Don't fetch what is already here: yt-dlp skips an id recorded in this archive, and its default no-overwrites
        # skips a file already on disk. The archive lives with the videos, so re-runs across sessions also skip.
        cmd += ["--download-archive", str(Path(s.output_root) / "VidGrab-archive.txt")]
    if s.proxy:
        cmd += ["--proxy", s.proxy]
    if s.rate_limit:
        cmd += ["-r", s.rate_limit]
    if step == STEP_COOKIES:
        # yt-dlp reads browser cookies from a temp copy; --no-cookies-from-browser is not needed.
        cmd += ["--cookies-from-browser", s.cookies_browser] if s.cookies_browser else ["--cookies", s.cookies_file or ""]
        # Pair the cookies with a browser fingerprint: a Cloudflare cf_clearance cookie is bound to the browser that
        # earned it, so the request must also look like that browser to be accepted.
        cmd += ["--impersonate", "chrome"]
    if step == STEP_IMPERSONATE:
        # Same request as step 1 with Chrome's TLS/HTTP fingerprint. It solves no challenge and enters no CAPTCHA;
        # it only stops the plain "not a browser" 403 that many video hosts (and Cloudflare in front of them) return.
        cmd += ["--impersonate", "chrome", "--extractor-args", "generic:impersonate"]
    if step == STEP_GENERIC:
        cmd += ["--force-generic-extractor"]
    if _is_youtube(url) and step != STEP_GENERIC:
        # YouTube now rejects yt-dlp's default clients on some videos ("This video is not available"); the
        # android client recovers them at the quality YouTube still serves without a PO token / JS challenge
        # solver, while 'default' keeps full quality (up to 4K) for normal videos — it only ever adds formats.
        cmd += ["--extractor-args", "youtube:player_client=default,android"]
        # A JS runtime (if one is installed) solves the n-challenge and unlocks the HD formats on those videos.
        cmd += js_runtime_args()
    return cmd + ["--", url]


def _num(v: str) -> float | None:
    try:
        return float(v)
    except ValueError:
        return None


@dataclass
class Progress:
    downloaded: float | None
    total: float | None
    speed: float | None
    eta: float | None

    @property
    def percent(self) -> float | None:
        return min(100.0, self.downloaded * 100 / self.total) if self.downloaded is not None and self.total else None


def parse_progress(line: str) -> Progress | None:
    if not line.startswith(PROG + " "):
        return None
    parts = line[len(PROG) + 1:].split("|")
    if len(parts) != 5:
        return None
    d, t, te, sp, eta = (_num(x) for x in parts)
    return Progress(d, t or te, sp, eta)


def parse_done(line: str) -> tuple[float | None, str, str] | None:
    """Return (duration_s, resolution, filepath) from the after_move print line."""
    if not line.startswith(DONE + " "):
        return None
    dur, res, path = line[len(DONE) + 1:].split("|", 2)
    return _num(dur), ("" if res == "NA" else res), path
