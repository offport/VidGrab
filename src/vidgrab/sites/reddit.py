"""Reddit handler: public posts, over-18 ones included, with no account.

The only "unlock" is the age click-through: an in-memory ``over18=1`` cookie sent with each request,
exactly what the "I'm over 18" button sets. No login, no account, no challenge solving, and nothing is
written to disk. Reddit's own JSON (``/comments/<id>.json``) is read with a descriptive desktop
User-Agent, at most 1 request every 2 s and 2 in parallel.

Post media (v.redd.it or the external link the post points to) is the intended video, so the
ad/GIF heuristics and the 30 s minimum do not apply; the ffprobe real-video check still does.
"""
from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests

from ..core.model import Item
from ..core.urls import REDDIT_HOSTS, is_reddit
from ..ladder import classify as C
from ..ladder.classify import Blocker
from ..ladder.outcome import StepOutcome
from ..sniff import download, fetch, manifest, probe
from ..sniff.step import place, render_name

if TYPE_CHECKING:
    from ..ladder.engine import Context

STEP_REDDIT = "reddit api"
STOPPED = "Stopped"
UA = "VidGrab/0.1 (Windows NT 10.0; Win64; x64; desktop video downloader; +https://github.com/offport/VidGrab)"
API_HOSTS = ("https://www.reddit.com", "https://old.reddit.com")
REFERER = "https://www.reddit.com/"
MIN_INTERVAL_S = 2.0
MAX_PARALLEL = 2
BACKOFF_S = 10.0
AUDIO_NAMES = ("DASH_AUDIO_128.mp4", "DASH_AUDIO_64.mp4", "DASH_audio.mp4", "audio")
_RE_VIDEO_ID = re.compile(r"^/(?:video/)?(?P<id>[a-z0-9]{8,20})/?$", re.I)
_RE_POST_ID = re.compile(r"/comments/(?P<id>[a-z0-9]{3,10})(?:/|$)", re.I)
_RE_REPR = re.compile(r"<Representation\b([^>]*)>(.*?)</Representation>", re.S | re.I)
_RE_ATTR_H = re.compile(r'\bheight="(\d+)"')
_RE_BASEURL = re.compile(r"<BaseURL>\s*([^<\s]+)\s*</BaseURL>", re.I)
_MEDIA_EXT = (".mp4", ".webm", ".mov", ".m4v")


# --- rate limit ----------------------------------------------------------------------------------
class Throttle:
    """At most `parallel` requests in flight and `interval` seconds between request starts."""

    def __init__(self, interval: float = MIN_INTERVAL_S, parallel: int = MAX_PARALLEL):
        self.interval = interval
        self._sem, self._lock, self._last = threading.Semaphore(parallel), threading.Lock(), 0.0

    def __enter__(self) -> "Throttle":
        self._sem.acquire()
        with self._lock:
            wait = self._last + self.interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
        return self

    def __exit__(self, *exc) -> None:
        self._sem.release()


THROTTLE = Throttle()


# --- URL shapes ----------------------------------------------------------------------------------
def post_id_of(url: str) -> str | None:
    p = urlsplit(url)
    host = (p.hostname or "").lower()
    if host == "redd.it":
        m = re.match(r"^/([a-z0-9]{3,10})/?$", p.path, re.I)
        return m.group(1).lower() if m else None
    if host not in REDDIT_HOSTS:
        return None
    m = _RE_POST_ID.search(p.path)
    return m.group("id").lower() if m else None


def video_id_of(url: str) -> str | None:
    """v.redd.it/<id> or reddit.com/video/<id> (what v.redd.it redirects to)."""
    p = urlsplit(url)
    host = (p.hostname or "").lower()
    if host == "v.redd.it":
        m = re.match(r"^/([A-Za-z0-9]{8,20})(?:/|$)", p.path)
        return m.group(1) if m else None
    if host in REDDIT_HOSTS and p.path.lower().startswith("/video/"):
        m = _RE_VIDEO_ID.match(p.path)
        return m.group("id") if m else None
    return None


def applies(url: str) -> bool:
    return is_reddit(url) and (post_id_of(url) is not None or video_id_of(url) is not None)


# --- post JSON -----------------------------------------------------------------------------------
@dataclass
class RedditVideo:
    hls_url: str = ""
    dash_url: str = ""
    fallback_url: str = ""
    has_audio: bool | None = None
    duration_s: float | None = None
    height: int = 0

    @classmethod
    def from_id(cls, vid: str) -> "RedditVideo":
        base = f"https://v.redd.it/{vid}/"
        return cls(hls_url=base + "HLSPlaylist.m3u8", dash_url=base + "DASHPlaylist.mpd")

    @property
    def base(self) -> str:
        """https://v.redd.it/<id>/ from whichever URL is known."""
        for u in (self.dash_url, self.hls_url, self.fallback_url):
            if u:
                p = urlsplit(u)
                segs = [s for s in p.path.split("/") if s]
                if segs:
                    return urlunsplit((p.scheme, p.netloc, f"/{segs[0]}/", "", ""))
        return ""


@dataclass
class PostMedia:
    post_id: str = ""
    title: str = ""
    subreddit: str = ""
    over_18: bool = False
    removed: bool = False
    video: RedditVideo | None = None
    external_url: str = ""
    no_video_reason: str = ""
    crosspost_of: str = ""
    thumbnail: str = ""
    author: str = ""
    created: float | None = None  # created_utc


def _first_post(data: Any) -> dict:
    """Accept the /comments/<id>.json shape ([listing, listing]) or a single listing / post dict."""
    if isinstance(data, list) and data:
        data = data[0]
    if isinstance(data, dict) and data.get("kind") == "Listing":
        children = (data.get("data") or {}).get("children") or []
        data = children[0] if children else {}
    if isinstance(data, dict) and data.get("kind") == "t3":
        data = data.get("data") or {}
    return data if isinstance(data, dict) else {}


def _video_from(rv: dict) -> RedditVideo | None:
    if not (rv.get("hls_url") or rv.get("fallback_url") or rv.get("dash_url")):
        return None
    dur = rv.get("duration")
    return RedditVideo(rv.get("hls_url") or "", rv.get("dash_url") or "", rv.get("fallback_url") or "",
                       rv.get("has_audio"), float(dur) if dur else None, int(rv.get("height") or 0))


def _reddit_video(post: dict) -> RedditVideo | None:
    for key in ("secure_media", "media"):
        v = _video_from(((post.get(key) or {}).get("reddit_video")) or {})
        if v:
            return v
    return _video_from(((post.get("preview") or {}).get("reddit_video_preview")) or {})


def external_media_url(url: str) -> str:
    """imgur .gifv is an mp4 behind a player page."""
    p = urlsplit(url)
    if p.hostname and p.hostname.lower().endswith("imgur.com") and p.path.lower().endswith(".gifv"):
        return urlunsplit(("https", "i.imgur.com", p.path[:-5] + ".mp4", "", ""))
    return url


def parse_post(data: Any) -> PostMedia:
    post = _first_post(data)
    m = PostMedia(post_id=str(post.get("id") or ""), title=str(post.get("title") or ""),
                  subreddit=str(post.get("subreddit") or ""), over_18=bool(post.get("over_18")))
    m.removed = bool(post.get("removed_by_category")) or (
        post.get("author") == "[deleted]" and post.get("selftext") in ("[removed]", "[deleted]"))
    thumb = post.get("thumbnail") or ""
    if isinstance(thumb, str) and thumb.startswith("http"):
        m.thumbnail = thumb
    if isinstance(post.get("author"), str) and post.get("author") not in ("[deleted]", ""):
        m.author = post["author"]
    if isinstance(post.get("created_utc"), (int, float)):
        m.created = float(post["created_utc"])
    m.video = _reddit_video(post)
    if not m.video:
        for parent in post.get("crosspost_parent_list") or []:
            pm = parse_post(parent)
            if pm.video or pm.external_url:
                m.video, m.external_url, m.crosspost_of = pm.video, pm.external_url, pm.post_id
                m.title = m.title or pm.title
                break
    if m.video or m.external_url:
        return m
    link = str(post.get("url_overridden_by_dest") or post.get("url") or "")
    host = (urlsplit(link).hostname or "").lower()
    if post.get("is_gallery"):
        m.no_video_reason = "no video in post (image gallery)"
    elif post.get("post_hint") == "image" or host in ("i.redd.it", "preview.redd.it"):
        m.no_video_reason = "no video in post (image)"
    elif post.get("is_self"):
        m.no_video_reason = "no video in post (text post)"
    elif host == "v.redd.it":
        vid = video_id_of(link)
        if vid:
            m.video = RedditVideo.from_id(vid)
        else:
            m.no_video_reason = "no video in post"
    elif not link or host in REDDIT_HOSTS or host == "redd.it":
        m.no_video_reason = "no video in post"
    else:
        m.external_url = external_media_url(link)
    return m


# --- fetching with clear blockers ----------------------------------------------------------------
def _headers() -> dict[str, str]:
    return {"User-Agent": UA, "Accept": "application/json, text/html;q=0.5, */*;q=0.1",
            "Accept-Language": "en-US,en;q=0.9", "Cookie": "over18=1"}  # the age click-through, in memory only


def _get(url: str, headers: dict[str, str], timeout: float, proxy: str | None) -> fetch.Fetched:
    return fetch.get_raw(url, headers, timeout=timeout, proxy=proxy)


def _verdict(f: fetch.Fetched) -> Blocker | dict | list | None:
    """Parsed JSON on success, a Blocker on a clear verdict, None = try the next host."""
    if f.error:
        return None
    body = f.text
    low = body[:200_000].lower()
    if f.status in (401, 403) and ("blocked by network security" in low or "<title>blocked</title>" in low):
        return Blocker(C.BLOCKED_REDDIT, "Reddit answered 'blocked by network security' for this network/client "
                                         "(HTTP 403). VidGrab does not bypass this; try another network, a proxy "
                                         "(Settings) or browser cookies.")
    if "/login" in urlsplit(f.url).path.lower():
        return Blocker(C.LOGIN_REDDIT, "Reddit redirected to its login page: the post is private, quarantined or "
                                       "Reddit restricts anonymous access from this network. VidGrab never logs in; "
                                       "set a cookies source (Settings) and retry.")
    if f.status == 429:
        return Blocker(C.RATE_LIMITED, "Reddit is rate-limiting requests (HTTP 429). Try again later or lower concurrency.")
    data: Any = None
    if body.lstrip()[:1] in ("[", "{"):
        try:
            data = json.loads(body)
        except ValueError:
            data = None
    reason = str(data.get("reason") or "").lower() if isinstance(data, dict) else ""
    if f.status in (401, 403):
        return Blocker(C.LOGIN_REDDIT, f"Login required (Reddit): the subreddit or post is {reason or 'restricted'}. "
                                       "VidGrab never logs in; set a cookies source (Settings) if you have access.")
    if f.status in (404, 410):
        what = "the subreddit is banned" if reason == "banned" else "the post does not exist"
        return Blocker(C.GONE, f"The post is gone ({what}, HTTP {f.status}).")
    if 200 <= f.status < 300 and data is not None:
        return data
    return None  # 5xx, or HTML where JSON was expected: try the next host


def fetch_post(post_id: str, timeout: float, proxy: str | None, log, stop: threading.Event | None = None
               ) -> tuple[Any, Blocker | None]:
    """GET /comments/<id>.json from www, then old.reddit.com. Returns (json, None) or (None, Blocker)."""
    verdicts: list[Blocker] = []
    errors: list[str] = []
    for host in API_HOSTS:
        url = f"{host}/comments/{post_id}.json?raw_json=1"
        for attempt in (1, 2):
            if stop is not None and stop.is_set():
                return None, Blocker(STOPPED, "Stopped by user.")
            log(f"GET {url}  (UA '{UA.split(' (')[0]}', cookie over18=1 in memory)")
            with THROTTLE:
                f = _get(url, _headers(), timeout, proxy)
            if f.error:
                errors.append(f.error)
                log(f"{host}: {f.error}")
                break
            if f.status == 429 and attempt == 1:
                ra = f.headers.get("retry-after", "")
                wait = min(float(ra), 30.0) if ra.replace(".", "", 1).isdigit() else BACKOFF_S
                log(f"{host}: HTTP 429, backing off {wait:.0f}s then one retry")
                if stop is not None:
                    if stop.wait(wait):
                        return None, Blocker(STOPPED, "Stopped by user.")
                else:
                    time.sleep(wait)
                continue
            v = _verdict(f)
            if isinstance(v, Blocker):
                log(f"{host}: HTTP {f.status} -> {v.status}")
                verdicts.append(v)
                # A verdict from Reddit's JSON (private/quarantined/404/429) is final; the HTML ones (blocked
                # page, login redirect) depend on the host, so the other host gets its turn first.
                if v.status not in (C.BLOCKED_REDDIT, C.LOGIN_REDDIT) or f.content_type.startswith("application/json"):
                    return None, v
            elif v is not None:
                return v, None
            else:
                log(f"{host}: HTTP {f.status} {f.content_type or ''} was not post JSON; trying the next host")
            break
    for pref in (C.BLOCKED_REDDIT, C.LOGIN_REDDIT, C.GONE, C.RATE_LIMITED):
        for v in verdicts:
            if v.status == pref:
                return None, v
    err = errors[-1] if errors else "no usable response from www or old.reddit.com"
    return None, Blocker(C.FAILED, f"Failed: could not fetch the Reddit post JSON ({err[:120]})")


# --- DASH manifest (regex; Reddit's MPDs are small and regular) ----------------------------------
def dash_tracks(mpd_text: str, mpd_url: str) -> tuple[list[tuple[int, str]], list[str]]:
    """([(height, video_url), ...] best first, [audio_url, ...]) from a v.redd.it DASHPlaylist.mpd."""
    videos: list[tuple[int, str]] = []
    audios: list[str] = []
    for attrs, inner in _RE_REPR.findall(mpd_text):
        b = _RE_BASEURL.search(inner)
        if not b:
            continue
        url = urljoin(mpd_url, b.group(1))
        h = _RE_ATTR_H.search(attrs)
        if 'mimetype="audio' in attrs.lower() or "audio" in b.group(1).lower():
            audios.append(url)
        elif h:
            videos.append((int(h.group(1)), url))
    videos.sort(key=lambda t: -t[0])
    return videos, audios


# --- the handler ---------------------------------------------------------------------------------
def _stopped() -> StepOutcome:
    return StepOutcome(False, Blocker(STOPPED, "Stopped by user."))


class _Run:
    def __init__(self, item: Item, ctx: "Context"):
        self.item, self.ctx, self.s = item, ctx, ctx.settings
        self.tmp = ctx.session.subdir(f"item-{item.id}")
        self.post: PostMedia | None = None

    def _meta(self, pid: str, title: str) -> dict | None:
        """The post as yt-dlp-style info for filing: the poster is the uploader, the subreddit the channel."""
        if not self.s.filing:
            return None
        m = self.post
        info = {"id": pid, "extractor": "reddit", "extractor_key": "Reddit", "title": title,
                "webpage_url": self.item.url}
        if m is not None:
            info.update({"uploader": m.author, "channel": f"r/{m.subreddit}" if m.subreddit else "",
                         "timestamp": m.created, "thumbnail": m.thumbnail})
        return info

    def log(self, msg: str) -> None:
        self.ctx.log(self.item, f"[{STEP_REDDIT}] {msg}")

    def _progress(self, p: download.Progress) -> None:
        it = self.item
        if p.total:
            it.size_bytes, it.percent = p.total, min(100.0, p.done * 100 / p.total)
        else:
            it.size_bytes = p.done
        it.speed, it.eta = p.speed, p.eta
        self.ctx.progress(it)

    def run(self) -> StepOutcome:
        s = self.s
        pid, vid = post_id_of(self.item.url), video_id_of(self.item.url)
        if pid:
            data, b = fetch_post(pid, min(s.step_timeout, fetch.PAGE_TIMEOUT), s.proxy, self.log, self.ctx.stop)
            if b:
                return StepOutcome(False, b)
            m = parse_post(data)
            self.post = m
            if m.thumbnail and not self.item.thumbnail:
                self.item.thumbnail = m.thumbnail
            self.log(f"r/{m.subreddit} '{m.title[:70]}'" + (" [over 18]" if m.over_18 else "")
                     + (f" (crosspost of {m.crosspost_of})" if m.crosspost_of else ""))
            if m.video:
                return self._video(m.video, m.title or pid, pid)
            if m.external_url:
                return self._external(m.external_url, m.title or pid)
            if m.removed:
                return StepOutcome(False, Blocker(C.GONE, "The post was removed or deleted and has no media left."))
            return StepOutcome(False, Blocker(C.NO_VIDEO, m.no_video_reason or "no video in post"))
        if vid:
            self.log(f"v.redd.it/{vid}: using the CDN playlists directly (no post JSON for a bare video id)")
            return self._video(RedditVideo.from_id(vid), vid, vid)
        return StepOutcome(False, Blocker(C.NO_VIDEO, "not a Reddit post or video URL"))

    # v.redd.it -----------------------------------------------------------------------------------
    def _video(self, rv: RedditVideo, title: str, pid: str) -> StepOutcome:
        s = self.s
        dest = self.tmp / "reddit.mp4"
        method = ""
        if rv.hls_url and not s.max_height and not s.audio_only:
            self.log(f"ffmpeg HLS (video+audio) <- {rv.hls_url}")
            res = download.ffmpeg_remux(rv.hls_url, dest, REFERER, s.step_timeout, self.ctx.stop, self._progress,
                                        s.proxy, rv.duration_s)
            if res.stopped:
                return _stopped()
            if res.returncode == 0 and dest.is_file():
                method = "hls"
            else:
                dest.unlink(missing_ok=True)
                self.log(f"HLS failed ({C.last_error_line(res.output)[:120] or 'exit ' + str(res.returncode)}); "
                         "falling back to DASH video + audio")
        if not method:
            out = self._dash(rv, dest)
            if out is not None:
                return out
            method = "dash"
        v = probe.verify_file(dest, s.min_duration_s, allow_short=True)  # post media: no 30 s minimum
        if not v.ok:
            dest.unlink(missing_ok=True)
            return StepOutcome(False, Blocker(C.NO_VIDEO, f"the post's video failed the check: {v.reason}"))
        name = render_name(s.template, title, pid, "mp4")
        final = place(dest, s.download_dir(self.item.url, self.item.id), name)
        self.log(f"saved {final.name} ({v.duration_s:.0f} s, {v.resolution or '?'}, via {method})")
        self.item.percent = 100.0
        return StepOutcome(True, file=str(final), duration_s=v.duration_s, resolution=v.resolution,
                           method=f"{STEP_REDDIT} > {method}", meta=self._meta(pid, title))

    def _dash(self, rv: RedditVideo, dest: Path) -> StepOutcome | None:
        """fallback_url (or the best MPD video <= max_height) + the DASH audio track, merged with -c copy."""
        s = self.s
        videos: list[tuple[int, str]] = []
        audios: list[str] = []
        if rv.dash_url:
            mpd = fetch.get_raw(rv.dash_url, fetch.headers_for(rv.dash_url, REFERER), proxy=s.proxy)
            if mpd.ok and "<MPD" in mpd.text[:2000]:
                videos, audios = dash_tracks(mpd.text, mpd.url)
                if rv.duration_s is None:
                    rv.duration_s = manifest.dash_duration(mpd.text)
            else:
                self.log(f"DASH manifest unavailable ({mpd.error or 'HTTP ' + str(mpd.status)}); using fallback_url")
        pick: tuple[int, str] | None = None
        if videos:
            fit = [v for v in videos if s.max_height and v[0] <= s.max_height]
            pick = fit[0] if fit else (videos[-1] if s.max_height else videos[0])
        video_url = pick[1] if pick else rv.fallback_url.split("?")[0]
        if not video_url:
            return StepOutcome(False, Blocker(C.NO_VIDEO, "the post's video has no HLS, DASH or fallback URL"))
        if not audios and rv.has_audio is not False and rv.base:
            audios = [rv.base + n for n in AUDIO_NAMES]
        vfile, afile = self.tmp / "v.mp4", self.tmp / "a.mp4"
        self.log(f"video <- {video_url}" + (f" ({pick[0]}p)" if pick else ""))
        err = self._http(video_url, vfile)
        if err is not None:
            return err
        got_audio = False
        if rv.has_audio is False:
            self.log("the post says has_audio=false: keeping the video only")
            audios = []
        for a in audios:
            if self.ctx.stop.is_set():
                return _stopped()
            try:
                download.http_download(a, afile, fetch.headers_for(a, REFERER, media=True), None, self.ctx.stop,
                                       timeout=min(s.step_timeout, 60), proxy=s.proxy, retries=1)
                got_audio = afile.is_file() and afile.stat().st_size > 1024
                if got_audio:
                    self.log(f"audio <- {a}")
                    break
            except download.Stopped:
                return _stopped()
            except (requests.RequestException, download.NotMedia):
                afile.unlink(missing_ok=True)
        if got_audio:
            res = download.ffmpeg_merge(vfile, afile, dest, s.step_timeout, self.ctx.stop)
            if res.stopped:
                return _stopped()
            if res.returncode == 0 and dest.is_file():
                self.log("merged video + audio with ffmpeg -c copy")
                vfile.unlink(missing_ok=True)
                afile.unlink(missing_ok=True)
                return None
            self.log(f"audio merge failed ({C.last_error_line(res.output)[:100]}); keeping the video only")
            dest.unlink(missing_ok=True)
        else:
            self.log("no audio track found: keeping the video only")
        vfile.replace(dest)
        afile.unlink(missing_ok=True)
        return None

    def _http(self, url: str, dest: Path) -> StepOutcome | None:
        try:
            download.http_download(url, dest, fetch.headers_for(url, REFERER, media=True), self._progress,
                                   self.ctx.stop, timeout=min(self.s.step_timeout, 60), proxy=self.s.proxy)
            return None
        except download.Stopped:
            return _stopped()
        except download.NotMedia as e:
            dest.unlink(missing_ok=True)
            return StepOutcome(False, Blocker(C.NO_VIDEO, f"HTML/text response instead of the video ({e})"))
        except requests.HTTPError as e:
            dest.unlink(missing_ok=True)
            code = e.response.status_code if e.response is not None else 0
            if code in (403, 404, 410):
                return StepOutcome(False, Blocker(C.GONE, f"The video file is gone from Reddit's CDN (HTTP {code})."))
            return StepOutcome(False, Blocker(C.FAILED, f"Failed: download error HTTP {code}"))
        except requests.RequestException as e:
            dest.unlink(missing_ok=True)
            return StepOutcome(False, Blocker(C.FAILED, f"Failed: download error {type(e).__name__}: {str(e)[:120]}"))

    # external links ------------------------------------------------------------------------------
    def _external(self, url: str, title: str) -> StepOutcome:
        from ..ladder.engine import run_ytdlp
        from ..ladder.ytdlp import STEP_COOKIES, STEP_DIRECT, STEP_GENERIC

        s = self.s
        pid = post_id_of(self.item.url) or "post"
        self.log(f"the post links to {url}; running steps 1-3 on it")
        if urlsplit(url).path.lower().endswith(_MEDIA_EXT):
            ext = Path(urlsplit(url).path).suffix.lower()
            dest = self.tmp / f"ext{ext}"
            self.log(f"direct media file <- {url}")
            err = self._http(url, dest)
            if err is None:
                v = probe.verify_file(dest, s.min_duration_s, allow_short=True)
                if v.ok:
                    final = place(dest, s.download_dir(self.item.url, self.item.id),
                                  render_name(s.template, title, pid, ext.lstrip(".")))
                    self.log(f"saved {final.name} ({v.duration_s:.0f} s, {v.resolution or '?'})")
                    self.item.percent = 100.0
                    return StepOutcome(True, file=str(final), duration_s=v.duration_s, resolution=v.resolution,
                                       method=f"{STEP_REDDIT} > direct", meta=self._meta(pid, title))
                dest.unlink(missing_ok=True)
                self.log(f"direct file rejected: {v.reason}; trying yt-dlp")
        child = Item(url=url, original_url=self.item.url, id=self.item.id, log=self.item.log)
        child.status = self.item.status
        has_cookies = bool(s.cookies_browser or s.cookies_file)
        last: Blocker | None = None
        for step in (STEP_DIRECT, STEP_COOKIES, STEP_GENERIC):
            if step == STEP_COOKIES and not (has_cookies and last and last.status == C.PAYWALL):
                continue
            if self.ctx.stop.is_set():
                return _stopped()
            out = run_ytdlp(child, step, self.ctx)
            self.item.percent, self.item.speed, self.item.eta = child.percent, child.speed, child.eta
            if child.size_bytes:
                self.item.size_bytes = child.size_bytes
            if out.ok:
                out.method = f"{STEP_REDDIT} > {step}"
                return out
            assert out.blocker is not None
            last = out.blocker
            if last.status == STOPPED or last.status in C.TERMINAL:
                return out
        assert last is not None
        return StepOutcome(False, Blocker(last.status, f"{last.reason} (external link {url})"))


def handle(item: Item, ctx: "Context") -> StepOutcome:
    """Run the Reddit handler. Never raises."""
    try:
        return _Run(item, ctx).run()
    except Exception as e:  # isolation: the engine turns this into a reason, not a crash
        ctx.log(item, f"[{STEP_REDDIT}] internal error: {type(e).__name__}: {e}")
        return StepOutcome(False, Blocker(C.FAILED, f"Failed: Reddit handler internal error ({type(e).__name__}: {e})"))
