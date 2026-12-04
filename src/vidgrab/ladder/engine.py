"""Per-video attempt ladder. Each video is isolated: any exception ends that video only."""
from __future__ import annotations

import copy
import json
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable

from ..core import bins, jellyfin, metadata, quality, urls
from ..core.model import DONE, LAYOUT_MOVIES, LAYOUT_SHOWS, PAUSED, RUNNING, Item, Settings
from ..core.privacy import PrivateSession
from ..sites import reddit
from ..sniff import fetch as sniff_fetch
from ..sniff import probe as sniff_probe
from . import classify as C
from . import proc, sniff
from .outcome import StepOutcome
from .ytdlp import STEP_COOKIES, STEP_DIRECT, STEP_GENERIC, STEP_IMPERSONATE, build_cmd, parse_done, parse_progress

STOPPED = "Stopped"
# Step 1 outcomes after which the same request is worth one retry with browser impersonation.
IMPERSONATE_AFTER = {C.CLOUDFLARE, C.PAYWALL, C.CAPTCHA, C.FAILED}
# ffprobe verdicts that mean "could not check" rather than "bad file": such a file is kept.
_UNCHECKABLE = ("ffprobe.exe is missing", "ffprobe could not start")

__all__ = ["Context", "StepOutcome", "STOPPED", "process", "run_ytdlp"]


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class Context:
    """Shared run state handed to every step; callbacks are optional and may come from any thread."""

    def __init__(self, settings: Settings, session: PrivateSession,
                 on_status: Callable[[Item], None] | None = None,
                 on_progress: Callable[[Item], None] | None = None,
                 on_log: Callable[[Item, str], None] | None = None,
                 on_rate_limited: Callable[[str], None] | None = None,
                 stop: threading.Event | None = None):
        self.settings, self.session = settings, session
        self.on_status, self.on_progress, self.on_log = on_status, on_progress, on_log
        self.on_rate_limited = on_rate_limited
        self.stop = stop or threading.Event()

    def _call(self, fn, *a) -> None:
        if fn:
            try:
                fn(*a)
            except Exception:  # a broken UI callback must not end the download
                pass

    def log(self, item: Item, msg: str) -> None:
        line = f"{datetime.now():%H:%M:%S} {msg}"
        item.log.append(line)
        self._call(self.on_log, item, line)

    def status(self, item: Item, status: str, reason: str = "") -> None:
        item.status, item.reason = status, reason
        self._call(self.on_status, item)

    def progress(self, item: Item) -> None:
        self._call(self.on_progress, item)


def page_is_up(url: str, s: Settings) -> bool:
    """One short GET of the page itself: a 2xx HTML answer means the page exists and only a link on it is dead."""
    try:
        pg = sniff_fetch.fetch_page(url, sniff_fetch.origin_of(url), timeout=15, session=sniff_fetch.new_session(s.proxy))
    except Exception:  # a probe must never end the download with a crash
        return False
    return not pg.error and 200 <= pg.status < 300 and pg.content_type.startswith("text/html")


def run_ytdlp(item: Item, step: str, ctx: Context, out_dir: Path | None = None) -> StepOutcome:
    """One yt-dlp step. out_dir overrides the download folder (embeds are filed under the page's site, not the player
    host). With the flat / shows layouts the file lands in the item's staging folder with its .info.json and
    thumbnail, and _finish files it for Jellyfin."""
    s = ctx.settings
    out_dir = out_dir or s.download_dir(item.url, item.id)
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp = ctx.session.subdir(f"item-{item.id}")
    cmd = build_cmd(step, item.url, s, out_dir, tmp, sidecars=s.filing)
    ctx.log(item, f"[{step}] $ {subprocess.list2cmdline(cmd)}")
    done: list[tuple] = []

    def on_line(line: str) -> None:
        p = parse_progress(line)
        if p:
            if p.percent is not None:
                item.percent = p.percent
            item.speed, item.eta = p.speed, int(p.eta) if p.eta is not None else None
            if p.total:
                item.size_bytes = int(p.total)
            ctx.progress(item)
            return
        d = parse_done(line)
        if d:
            done.append(d)
        elif line.startswith(("ERROR", "WARNING", "[download] Destination", "[Merger]")):
            ctx.log(item, f"[{step}] {line}")

    res = proc.run(cmd, s.step_timeout, on_line, ctx.stop)
    if res.stopped:
        return StepOutcome(False, C.Blocker(STOPPED, "Stopped by user."))
    if res.returncode == 0 and done and Path(done[-1][2]).is_file():
        dur, resol, path = done[-1]
        if not s.audio_only:
            # Integrity gate: a 1 KB HTML error saved as .mp4, a still frame or an unreadable file is not a success,
            # whatever yt-dlp's metadata (e.g. "720p") said. The ad-length rule (min duration) applies only to the
            # generic extractor, which grabs the first <video> it sees; a site's own extractor returning a 17 s
            # clip (short-clip sites, Reddit, Twitter) is the real video and is kept.
            v = sniff_probe.verify_file(path, s.min_duration_s, s.allow_short or step != STEP_GENERIC)
            if not v.ok and not v.reason.startswith(_UNCHECKABLE):
                size = Path(path).stat().st_size
                ctx.log(item, f"[{step}] discarded {Path(path).name} ({size} B): {v.reason}")
                Path(path).unlink(missing_ok=True)
                return StepOutcome(False, C.Blocker(C.NO_VIDEO, f"{step} saved a file that is {v.reason} ({size} B)"))
            if v.ok:
                dur = v.duration_s or dur
                resol = v.resolution or resol
        out = StepOutcome(True, file=path, duration_s=dur, resolution=resol, method=step)
        if s.filing:
            out.meta, out.info_json, out.thumb = _sidecars_in(out_dir)
        return out
    if res.returncode == 0:
        # yt-dlp skipped because the video is already here: the file exists, or its id is in the download archive.
        already = _already_downloaded(res.output, out_dir, s.output_root)
        if already is not None:
            return StepOutcome(False, C.Blocker(C.ALREADY, "Already in the output folder; not downloaded again."),
                               file=already, method=step)
    b = C.classify(res.output, timed_out=res.timed_out)
    if b.status == C.GONE and C.http_gone(res.output) and page_is_up(item.url, s):
        # yt-dlp got a 404 on a file the page advertises (e.g. a JSON-LD contentUrl that no longer exists) while the
        # page itself is fine: the video is not gone. Not terminal, so the ladder goes on to the page sniff, which
        # reads the player's own source list (a dead advertised .mp4 next to a vid_1080p..240p list on a CDN).
        b = C.Blocker(C.NO_VIDEO, "The page is up, but the video file it advertises is gone (HTTP 404); "
                                  "the page's own player is tried next.")
    ctx.log(item, f"[{step}] -> {b.status}: {b.reason}")
    return StepOutcome(False, b)


_ALREADY_FILE = re.compile(r"\[download\]\s+(.+?)\s+has already been downloaded")
_ALREADY_ARCH = re.compile(r"\[download\]\s+(\S+?):?\s+has already been recorded in (?:the )?archive", re.I)
_IMAGE_EXT = (".jpg", ".jpeg", ".webp", ".png")


def _sidecars_in(out_dir: Path) -> tuple[dict | None, str, str]:
    """(info dict, info.json path, thumbnail path) that yt-dlp left in a staging folder (''/None when absent)."""
    info, info_p, thumb = None, "", ""
    try:
        files = [f for f in out_dir.iterdir() if f.is_file()]
    except OSError:
        return None, "", ""
    for f in files:
        if f.name.lower().endswith(".info.json") and not info_p:
            try:
                d = json.loads(f.read_text(encoding="utf-8", errors="replace"))
                if isinstance(d, dict):
                    info, info_p = d, str(f)
            except (OSError, ValueError):
                pass
        elif f.suffix.lower() in _IMAGE_EXT and not thumb:
            thumb = str(f)
    return info, info_p, thumb


def _already_downloaded(output: str, out_dir: Path, root: Path | str = "") -> str | None:
    """If yt-dlp skipped the video as already present, return the existing file path ('' if known-present but the path
    is not in the message), else None."""
    m = _ALREADY_FILE.search(output)
    if m:
        p = Path(m.group(1).strip())
        return str(p if p.is_file() else (out_dir / p.name))
    m = _ALREADY_ARCH.search(output)
    if m:
        vid = m.group(1).strip()
        for f in out_dir.glob(f"*[[]{vid}[]]*"):  # the filename template appends " [<id>]"
            if f.is_file():
                return str(f)
        if root:  # filed under its show: the layout index knows where
            filed = jellyfin.index_find(root, vid)
            if filed:
                return str(filed)
        return ""  # the archive says it is downloaded; we just cannot point at the file
    return None


def probe_extractor(url: str, s: Settings, ctx: Context | None = None) -> str:
    """Name of the yt-dlp extractor that claims this URL ('' when extraction fails). A few seconds, network."""
    cmd = [str(bins.tool("yt-dlp")), "--ignore-config", "--no-cache-dir", "--no-playlist", "--no-warnings",
           "--skip-download", "--encoding", "utf-8", "--print", "%(extractor)s"]
    if s.proxy:
        cmd += ["--proxy", s.proxy]
    cmd += ["--", url]
    res = proc.run(cmd, 30, None, ctx.stop if ctx else None, hard_cap=45)
    lines = [l.strip() for l in res.output.splitlines() if l.strip() and not l.startswith(("ERROR", "WARNING", "["))]
    return lines[-1] if res.returncode == 0 and lines else ""


def _file_for_jellyfin(item: Item, ctx: Context, out: StepOutcome) -> None:
    """Move the finished file from staging to its place: straight into the output folder with a movie .nfo and
    pictures (flat), or under <root>/<Show>/Season <YYYY>/ with an episode .nfo (shows). The page is read once when
    yt-dlp named no uploader or date. If filing fails the file goes to the per-site folder instead, so nothing stays
    in the hidden staging folder."""
    s = ctx.settings
    src = Path(out.file)
    info = dict(out.meta or {})
    info.setdefault("webpage_url", item.original_url or item.url)
    if info.get("title") is None and item.title:
        info["title"] = item.title
    try:
        if metadata.gaps(info):
            filled = metadata.enrich(info, item.original_url or item.url, s.proxy)
            if filled:
                ctx.log(item, f"page metadata filled in: {', '.join(filled)}")
        thumb = Path(out.thumb) if out.thumb and Path(out.thumb).is_file() else None
        if thumb is None:
            pic = str(info.get("thumbnail") or item.thumbnail or "")
            if pic:
                thumb = metadata.download_image(pic, src.parent / "thumb.img", item.url, s.proxy)
        if s.layout == LAYOUT_SHOWS:
            placed = jellyfin.place(src, info, s.output_root, url=item.original_url or item.url, thumb=thumb,
                                    info_json=out.info_json or None, duration_s=out.duration_s, proxy=s.proxy)
        else:
            placed = jellyfin.place_flat(src, info, s.output_root, url=item.original_url or item.url, thumb=thumb,
                                         info_json=out.info_json or None, duration_s=out.duration_s, proxy=s.proxy,
                                         folder=(s.layout == LAYOUT_MOVIES))  # movie-folder: each video in its own folder
        out.file = str(placed.video)
        try:
            shown = placed.video.relative_to(Path(s.output_root))
        except ValueError:
            shown = placed.video
        ctx.log(item, f"filed as {shown}" + (" (new show)" if placed.new_show else "") + " with its .nfo"
                + (" and picture" if placed.thumb else ""))
    except Exception as e:  # filing must never lose a finished download
        fallback = s.out_dir(item.url)
        try:
            fallback.mkdir(parents=True, exist_ok=True)
            dest = fallback / src.name
            n = 1
            while dest.exists():
                n += 1
                dest = fallback / f"{src.stem} ({n}){src.suffix}"
            shutil.move(str(src), str(dest))
            out.file = str(dest)
        except OSError:
            pass
        ctx.log(item, f"filing failed ({type(e).__name__}: {e}); saved as {out.file}")


def _finish(item: Item, ctx: Context, out: StepOutcome, method: str) -> None:
    if ctx.settings.filing and out.file and Path(out.file).is_file():
        _file_for_jellyfin(item, ctx, out)
    item.method, item.file = method, out.file
    item.duration_s, item.resolution = out.duration_s, out.resolution
    item.size_bytes = Path(out.file).stat().st_size
    item.percent = 100.0
    ctx.status(item, DONE, "")


def _ladder(item: Item, ctx: Context) -> None:
    s = ctx.settings
    has_cookies = bool(s.cookies_browser or s.cookies_file)
    # A locale segment (/fr/videos/...) can hide the page from the site's own yt-dlp extractor, which then falls
    # back to the generic one and takes an unknown-quality file. If the bare URL has a real extractor, use it.
    alt = urls.drop_locale_prefix(item.url)
    if alt != item.url and not reddit.applies(item.url):
        ex = probe_extractor(alt, s, ctx)
        if ex and ex.lower() not in ("generic", "html5"):
            ctx.log(item, f"locale prefix dropped: {alt} is handled by yt-dlp's {ex} extractor")
            item.url = alt
    blockers: list[C.Blocker] = []
    backed_off = False
    steps = [STEP_DIRECT, STEP_IMPERSONATE, STEP_COOKIES, STEP_GENERIC]
    i = 0
    while i < len(steps):
        step = steps[i]
        if ctx.stop.is_set():
            ctx.status(item, STOPPED, "Stopped by user.")
            return
        if step == STEP_IMPERSONATE and not (blockers and blockers[-1].status in IMPERSONATE_AFTER
                                             and not reddit.applies(item.url)):  # Reddit has its own handler
            i += 1
            continue
        if step == STEP_COOKIES and not (has_cookies and blockers
                                         and blockers[-1].status in (C.PAYWALL, C.LOGIN_REDDIT, C.CLOUDFLARE, C.CAPTCHA)):
            i += 1
            continue
        out = run_ytdlp(item, step, ctx)
        if not out.ok and step == STEP_DIRECT and out.blocker.status != STOPPED and reddit.applies(item.url):
            # Site handler: Reddit's own JSON with the age click-through (no account). Its verdict is final
            # for a Reddit post, except that cookies (step 2) may unlock a login-only post, and a plain
            # network failure to read the JSON lets the generic steps try.
            r = reddit.handle(item, ctx)
            if r.ok:
                _finish(item, ctx, r, r.method or reddit.STEP_REDDIT)
                return
            rb = r.blocker
            assert rb is not None
            if rb.status == STOPPED:
                ctx.status(item, STOPPED, rb.reason)
                return
            blockers.append(out.blocker)
            if (rb.status == C.FAILED and "could not fetch" in rb.reason) or (rb.status == C.LOGIN_REDDIT and has_cookies):
                blockers.append(rb)
                i += 1
                continue
            ctx.status(item, rb.status, rb.reason)
            return
        if out.ok:  # every yt-dlp file has already passed the ffprobe gate inside run_ytdlp
            _finish(item, ctx, out, step)
            return
        b = out.blocker
        if b.status == STOPPED:
            ctx.status(item, STOPPED, b.reason)
            return
        if b.status == C.ALREADY:  # the video is already in the output folder: skip it, point at the existing file
            if out.file:
                item.file = out.file
                p = Path(out.file)
                if p.is_file():
                    item.size_bytes = p.stat().st_size
            item.percent = 100.0
            ctx.status(item, C.ALREADY, b.reason)
            return
        if b.status == C.RATE_LIMITED:
            ctx._call(ctx.on_rate_limited, item.site)
            if not backed_off:
                backed_off = True
                ctx.log(item, f"[{step}] rate-limited: backing off {s.rate_limit_backoff}s, then one retry")
                ctx.stop.wait(s.rate_limit_backoff)
                continue  # retry the same step once (the loop top honours Stop)
        blockers.append(b)
        cookies_ahead = has_cookies and STEP_COOKIES in steps[i + 1:]
        if b.status in C.TERMINAL:
            # A Cloudflare answer to step 1 still gets the one impersonation retry. A Cloudflare/CAPTCHA wall can also
            # be passed with the user's own browser cf_clearance cookie, so don't stop before the cookies step when a
            # cookies source is set (VidGrab never solves the challenge; it only reuses the clearance the browser earned).
            retry_cf = step == STEP_DIRECT and b.status == C.CLOUDFLARE
            can_try_cookies = b.status in (C.CLOUDFLARE, C.CAPTCHA) and cookies_ahead
            if not retry_cf and not can_try_cookies:
                break
        i += 1
    else:
        found = sniff.sniff(item, ctx)
        if found and found.ok:
            _finish(item, ctx, found, found.method or sniff.STEP_SNIFF)
            return
        if found and found.blocker:
            if found.blocker.status == STOPPED:
                ctx.status(item, STOPPED, found.blocker.reason)
                return
            blockers.append(found.blocker)
    if (s.deep_mode or getattr(item, "deep", False)) and not ctx.stop.is_set():
        # Opt-in last resort: a real headless browser runs the page's JavaScript and we capture the media it loads.
        d = sniff.deep(item, ctx)
        if d.ok:
            _finish(item, ctx, d, d.method or sniff.STEP_DEEP)
            return
        if d.blocker and d.blocker.status == STOPPED:
            ctx.status(item, STOPPED, d.blocker.reason)
            return
        if d.blocker:
            blockers.append(d.blocker)
    final = C.pick_final(blockers)
    ctx.status(item, final.status, final.reason)


def for_item(ctx: Context, item: Item) -> Context:
    """A shallow copy of ctx whose settings carry the item's own quality (shared stop event, session, callbacks)."""
    if not item.quality:
        return ctx
    c = copy.copy(ctx)
    c.settings = quality.effective(ctx.settings, item)
    return c


_PAUSE: dict[int, threading.Event] = {}  # item id -> "pause this one" event, present while its ladder runs
_PAUSE_LOCK = threading.Lock()


def request_pause(item_id: int) -> bool:
    """Pause one running row: its tools are killed, its partial files are kept, the rest of the queue goes on."""
    with _PAUSE_LOCK:
        ev = _PAUSE.get(item_id)
    if ev is None:
        return False
    ev.set()
    return True


class _EitherStop:
    """Stop signal for one item: the run's Stop OR this item's Pause (duck-types threading.Event)."""

    def __init__(self, run_stop: threading.Event, item_pause: threading.Event):
        self.run_stop, self.item_pause = run_stop, item_pause

    def is_set(self) -> bool:
        return self.run_stop.is_set() or self.item_pause.is_set()

    def wait(self, timeout: float | None = None) -> bool:
        end = None if timeout is None else time.monotonic() + timeout
        while not self.is_set():
            if end is not None and time.monotonic() >= end:
                return False
            self.run_stop.wait(0.2)
        return True


def process(item: Item, ctx: Context) -> Item:
    """Run the whole ladder for one item. Never raises."""
    item.started = _now()
    ctx.status(item, RUNNING)
    pause_ev = threading.Event()
    with _PAUSE_LOCK:
        _PAUSE[item.id] = pause_ev
    paused = False
    try:
        c = copy.copy(for_item(ctx, item))
        c.stop = _EitherStop(ctx.stop, pause_ev)
        _ladder(item, c)
        paused = pause_ev.is_set() and not ctx.stop.is_set()
        if paused:
            ctx.status(item, PAUSED, "Paused by you. Resume continues the download; the partial file is kept.")
    except Exception as e:  # isolation: this video fails, the queue continues
        ctx.log(item, f"internal error: {type(e).__name__}: {e}")
        ctx.status(item, C.FAILED, f"Failed: internal error ({type(e).__name__}: {e})")
    finally:
        with _PAUSE_LOCK:
            _PAUSE.pop(item.id, None)
        item.finished = _now()
        if not paused:  # a paused row keeps its temp dir so yt-dlp can continue the .part file
            shutil.rmtree(ctx.session.dir / f"item-{item.id}", ignore_errors=True)  # leftover parts
            if ctx.settings.filing and item.file and not Path(item.file).resolve().is_relative_to(
                    ctx.settings.staging_dir(item.id).resolve()):
                shutil.rmtree(ctx.settings.staging_dir(item.id), ignore_errors=True)  # sidecars already filed
    return item
