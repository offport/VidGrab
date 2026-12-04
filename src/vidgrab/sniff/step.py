"""Step 4 orchestration: fetch -> walls -> candidates -> ad filter -> rank -> download -> ffprobe -> place.

Every candidate attempt is isolated; a failure moves on to the next candidate with a logged
reason. Iframe embeds re-run the yt-dlp steps on the embed URL and, failing that, sniff the
embed page once (depth 1, no further iframes).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import requests

from ..core import metadata, quality
from ..core.model import Item, safe_name
from ..ladder import classify as C
from ..ladder.classify import Blocker
from ..ladder.outcome import StepOutcome
from . import adfilter, download, fetch, kvs, manifest, probe, rank
from . import candidates as CD
from . import classify as walls

if TYPE_CHECKING:
    from ..ladder.engine import Context

STEP_SNIFF = "page sniff"
STEP_DEEP = "deep capture"
STOPPED = "Stopped"
MAX_TRIES = 6       # ranked candidates to attempt
MAX_EMBEDS = 3      # iframe embeds to try
MAX_LOGGED = 12     # reject lines per group in the log


def _short(u: str, n: int = 100) -> str:
    return u if len(u) <= n else u[:n - 3] + "..."


def render_name(template: str, title: str, vid: str, ext: str) -> str:
    """Render the yt-dlp style template (%(title).100s [%(id).50s].%(ext)s) into a Windows-safe file name."""
    vals = {"title": title or "video", "id": vid, "ext": ext}

    def sub(m: re.Match) -> str:
        v = str(vals.get(m.group(1), "NA"))
        return v[:int(m.group(2))] if m.group(2) else v

    name = re.sub(r"%\((\w+)\)(?:\.(\d+))?s", sub, template)
    stem, dot, e = name.rpartition(".")
    if not dot or e.lower() != ext.lower():
        stem, e = name, ext
    return safe_name(stem, 150) + "." + e


def media_id(url: str) -> str:
    last = urlsplit(url).path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    return last if re.fullmatch(r"[\w-]{3,40}", last) else hashlib.sha1(url.encode()).hexdigest()[:10]


def place(src: Path, out_dir: Path, name: str) -> Path:
    """Move the verified file into the output folder without overwriting."""
    out_dir.mkdir(parents=True, exist_ok=True)
    dest = out_dir / name
    n = 1
    while dest.exists():
        n += 1
        dest = out_dir / f"{Path(name).stem} ({n}){Path(name).suffix}"
    shutil.move(str(src), str(dest))
    return dest


def _fail(why: str) -> StepOutcome:
    return StepOutcome(False, Blocker(C.NO_VIDEO, why))


def _stopped() -> StepOutcome:
    return StepOutcome(False, Blocker(STOPPED, "Stopped by user."))


class _Run:
    def __init__(self, item: Item, ctx: "Context", depth: int = 0, site_url: str | None = None):
        self.item, self.ctx, self.depth = item, ctx, depth
        self.site_url = site_url or item.url  # the page the user gave; embeds inherit it for the output folder
        self.s = ctx.settings
        self.sess = fetch.new_session(self.s.proxy)
        self.referer = fetch.origin_of(item.url)
        self.tmp = ctx.session.subdir(f"item-{item.id}")
        self.rejects: list[str] = []
        self.blockers: list[Blocker] = []
        self.html = ""
        self.n = 0

    def log(self, msg: str) -> None:
        self.ctx.log(self.item, f"[{STEP_SNIFF}] {msg}")

    def _meta(self, page: CD.Page | None, c: CD.Candidate) -> dict:
        """What the page says about the video (title, uploader, date, description, picture), for filing."""
        pm = metadata.from_html(self.html, self.item.url) if self.html else metadata.PageMeta()
        info = {"id": media_id(c.url), "extractor": "page", "extractor_key": "page", "webpage_url": self.site_url,
                "title": pm.title or c.title or (page.title if page else ""),
                "thumbnail": (page.thumbnail if page else "") or pm.thumbnail}
        metadata.fill(info, pm)
        return info

    def stopped(self) -> bool:
        return self.ctx.stop.is_set()

    # --- main flow -------------------------------------------------------------------------
    def run(self) -> StepOutcome:
        s = self.s
        self.log(f"GET {self.item.url}")
        pg = fetch.fetch_page(self.item.url, self.referer, timeout=min(s.step_timeout, fetch.PAGE_TIMEOUT),
                              session=self.sess)
        if pg.error:
            self.log(f"fetch failed: {pg.error}")
            return StepOutcome(False, Blocker(C.FAILED, f"Failed: could not fetch the page ({pg.error})"))
        page: CD.Page | None = None
        direct_kind = CD.kind_of(pg.url, pg.content_type)
        if pg.content_type.startswith("video/") or (direct_kind in CD.VIDEO_KINDS
                                                    and not pg.content_type.startswith("text/html")):
            self.log(f"the URL is a media file itself ({pg.content_type or direct_kind})")
            cands = [CD.Candidate(url=pg.url, kind=direct_kind, sources={"direct"},
                                  title=urlsplit(pg.url).hostname or "video")]
        else:
            self.html = pg.text
            wall = walls.detect_hard_wall(self.html, pg.status)
            if wall:
                self.log(f"blocked: {wall.status} - {wall.reason}")
                return StepOutcome(False, wall)
            page = CD.parse(self.html, pg.url)
            cands = page.candidates
            kv = kvs.candidates(self.html, pg.url)
            if kv:
                self.log(f"KVS player: {len(kv)} resolved source(s)")
                cands = kv + cands
            if page.thumbnail and not self.item.thumbnail:
                self.item.thumbnail = page.thumbnail  # for the GUI hero strip; never written to disk
            self.log(f"'{page.title[:70]}': {len(cands)} media candidate(s), {len(page.frames)} iframe(s)")
        hosts = adfilter.load_hosts()
        kept, rejected = adfilter.filter_candidates(cands, hosts)
        for c, why in rejected[:MAX_LOGGED]:
            self.log(f"rejected {_short(c.url)}: {why}")
        if len(rejected) > MAX_LOGGED:
            self.log(f"... {len(rejected) - MAX_LOGGED} more rejected")
        self.rejects += [why for _, why in rejected]

        ranked = rank.rank(kept, page, s.min_duration_s)
        if len(ranked) > 1:
            # Direct files carry a height (declared, or a URL hint such as _1080p.mp4); streams pick their variant
            # inside the manifest and keep their rank.
            hints = [(c.url, None if c.kind in CD.STREAM_KINDS else (c.height or quality.height_hint(c.url)))
                     for c in ranked]
            if s.max_height:
                # "Up to H": keep the rank order, only push candidates whose KNOWN height exceeds H to the back. A
                # preview clip with "360P" in its URL must not outrank an authoritative source whose URL has no height.
                over = [i for i, (_, h) in enumerate(hints) if h is not None and h > s.max_height]
                over_set = set(over)
                ranked = [ranked[i] for i in range(len(ranked)) if i not in over_set] + [ranked[i] for i in over]
            else:
                # "Best": among the main player's variants the largest known height goes first, so a page that
                # lists 360p before 1080p no longer yields the 360p file.
                ranked = quality.best_first(ranked, [h for _, h in hints])
        for c in ranked[:MAX_TRIES]:
            if self.stopped():
                return _stopped()
            self.log(f"try {_short(c.url)}  [{c.kind}, score {c.score:.0f}, via {'+'.join(sorted(c.sources))}]")
            try:
                out = self._try(c, page)
            except Exception as e:  # one bad candidate must not end the step
                out = _fail(f"internal error: {type(e).__name__}: {e}")
            if out.ok or (out.blocker and out.blocker.status == STOPPED):
                return out
            assert out.blocker is not None
            if out.blocker.status == C.DRM:
                self.blockers.append(out.blocker)
                self.log(f"rejected {_short(c.url)}: {out.blocker.reason}")
                continue
            self.rejects.append(out.blocker.reason)
            self.log(f"rejected {_short(c.url)}: {out.blocker.reason}")
        if len(ranked) > MAX_TRIES:
            self.log(f"{len(ranked) - MAX_TRIES} lower-ranked candidate(s) not tried")

        if page and self.depth == 0 and page.frames:
            out = self._embeds(page, hosts)
            if out is not None:
                return out

        for b in self.blockers:
            if b.status in C.TERMINAL:
                return StepOutcome(False, b)
        if page and not kept and not page.embeds:
            soft = walls.detect_soft_wall(self.html, page.title, page.has_login_form)
            if soft:
                self.log(f"{soft.status}: {soft.reason}")
                return StepOutcome(False, soft)
        reason = "No downloadable video was found on this page."
        if self.rejects:
            reason += f" Rejected: {adfilter.summarise(self.rejects)}."
        if page and page.captcha_widget:
            reason += " A CAPTCHA widget is present on the page."
        return StepOutcome(False, Blocker(C.NO_VIDEO, reason))

    # --- one candidate ----------------------------------------------------------------------
    def _progress(self, p: download.Progress) -> None:
        it = self.item
        if p.total:
            it.size_bytes = p.total
            it.percent = min(100.0, p.done * 100 / p.total)
        else:
            it.size_bytes = p.done
        it.speed, it.eta = p.speed, p.eta
        self.ctx.progress(it)

    def _resolve_source_list(self, c: CD.Candidate, page: CD.Page | None) -> StepOutcome | None:
        """Some players give a mediaDefinitions videoUrl that is a token endpoint returning a JSON array of real
        variants [{quality,format,videoUrl}]. Fetch it, pick the best variant for the asked quality (a signed mp4 when
        present, else the HLS master), and download that. None = not such an endpoint, try the candidate normally."""
        pr = fetch.probe_url(c.url, self.referer, session=self.sess)
        if pr.error or not pr.body:
            return None
        if pr.body.lstrip()[:1] not in (b"[", b"{") or b"videoUrl" not in pr.body:
            return None
        try:
            data = json.loads(pr.body.decode("utf-8", "replace"))
        except ValueError:
            return None
        entries = data if isinstance(data, list) else (data.get("mediaDefinitions") or [])
        variants = []
        for d in entries:
            if not isinstance(d, dict) or not d.get("videoUrl"):
                continue
            try:
                h = int(d.get("quality") or d.get("height") or 0)
            except (TypeError, ValueError):
                h = 0
            variants.append((h, str(d.get("format") or "").lower(), d["videoUrl"]))
        if not variants:
            return None
        maxh = self.s.max_height
        allowed = [v for v in variants if not maxh or v[0] <= maxh] or variants
        allowed.sort(key=lambda v: (v[1] != "mp4", -v[0]))  # a direct signed mp4 first, then the highest quality
        h, fmt, vu = allowed[0]
        self.log(f"media endpoint listed {len(variants)} variant(s); picking {h or '?'}p {fmt or 'mp4'}")
        nxt = CD.Candidate(url=vu, kind="hls" if fmt == "hls" else "mp4", sources={"mediadef-resolved"},
                           title=c.title or (page.title if page else ""), height=h or None)
        return self._try(nxt, page)

    def _try(self, c: CD.Candidate, page: CD.Page | None) -> StepOutcome:
        s = self.s
        self.n += 1
        title = c.title or (page.title if page else "") or urlsplit(c.url).hostname or "video"
        if "mediadef" in c.sources:  # a token endpoint that lists the real variants as JSON
            picked = self._resolve_source_list(c, page)
            if picked is not None:
                return picked
        if c.kind in CD.STREAM_KINDS:
            dest = self.tmp / f"dl-{self.n}.mp4"
            err = self._stream(c, dest)
            if err is not None:
                return err
        else:
            pr = fetch.probe_url(c.url, self.referer, session=self.sess)
            if pr.error:
                return _fail(f"probe failed: {pr.error}")
            why = adfilter.probe_reject(c, pr.status, pr.content_type, pr.body, fetch.total_size(pr))
            if why:
                return _fail(why)
            body = pr.body.lstrip()
            if body.startswith(b"#EXTM3U") or b"<MPD" in pr.body[:4096]:
                c.kind = "hls" if body.startswith(b"#EXTM3U") else "dash"
                self.log("the URL serves a manifest; switching to ffmpeg")
                dest = self.tmp / f"dl-{self.n}.mp4"
                err = self._stream(c, dest)
                if err is not None:
                    return err
            else:
                ext = c.kind if c.kind in ("webm", "mov", "mkv") else "mp4"
                dest = self.tmp / f"dl-{self.n}.{ext}"
                try:
                    download.http_download(pr.url, dest, fetch.headers_for(c.url, self.referer, media=True),
                                           self._progress, self.ctx.stop, timeout=min(s.step_timeout, 60),
                                           proxy=s.proxy)
                except download.Stopped:
                    return _stopped()
                except download.NotMedia as e:
                    dest.unlink(missing_ok=True)
                    return _fail(f"HTML/text response during download ({e})")
                except requests.RequestException as e:
                    dest.unlink(missing_ok=True)
                    return _fail(f"download error: {type(e).__name__}: {str(e)[:120]}")
        v = probe.verify_file(dest, s.min_duration_s, s.allow_short)
        if not v.ok:
            dest.unlink(missing_ok=True)
            return _fail(v.reason)
        name = render_name(s.template, title, media_id(c.url), dest.suffix.lstrip("."))
        final = place(dest, s.download_dir(self.site_url, self.item.id), name)
        self.log(f"saved {final.name} ({v.duration_s:.0f} s, {v.resolution or '?'})")
        self.item.percent = 100.0
        return StepOutcome(True, file=str(final), duration_s=v.duration_s, resolution=v.resolution, method=STEP_SNIFF,
                           meta=self._meta(page, c) if s.filing else None)

    def _stream(self, c: CD.Candidate, dest: Path) -> StepOutcome | None:
        """HLS/DASH via ffmpeg. None = dest is ready for verification."""
        s = self.s
        man = fetch.fetch_page(c.url, self.referer, timeout=min(s.step_timeout, fetch.PAGE_TIMEOUT), session=self.sess)
        if man.error:
            return _fail(f"manifest fetch failed: {man.error}")
        why = adfilter.probe_reject(c, man.status, man.content_type, man.body, None)
        if why:
            return _fail(why)
        text, src, local, duration = man.text, man.url, False, None
        drm = manifest.detect_drm(text)
        if drm:
            return StepOutcome(False, Blocker(C.DRM, f"{walls.reason_for(C.DRM)} ({drm} marker in the manifest)"))
        if manifest.is_hls(text):
            if manifest.is_master(text):
                pick = manifest.pick_variant(text, man.url, s.max_height)
                if not pick:
                    return _fail("master playlist without variants")
                src, height = pick
                self.log(f"variant {height or '?'}p: {_short(src)}")
                med = fetch.fetch_page(src, self.referer, session=self.sess)
                if med.error or not med.ok:
                    return _fail(f"variant playlist: {med.error or 'HTTP ' + str(med.status)}")
                text, src = med.text, med.url
                drm = manifest.detect_drm(text)
                if drm:
                    return StepOutcome(False, Blocker(C.DRM, f"{walls.reason_for(C.DRM)} ({drm} marker in the manifest)"))
            duration = manifest.hls_duration(text)
            fixed, skipped = manifest.strip_ad_segments(text, src)
            if skipped:
                pl = self.tmp / f"pl-{self.n}.m3u8"
                pl.write_text(fixed, encoding="utf-8")
                self.log(f"skipping {skipped} ad-marked segment(s) (CUE-OUT/SCTE-35)")
                remote = src
                src, local = str(pl), True
            else:
                remote = src
        elif manifest.is_dash(text):
            duration, remote = manifest.dash_duration(text), src
        else:
            return _fail("not an HLS/DASH manifest")
        self.log(f"ffmpeg remux -> {dest.name}" + (f" (~{duration:.0f} s)" if duration else ""))
        res = download.ffmpeg_remux(src, dest, self.referer, s.step_timeout, self.ctx.stop, self._progress,
                                    s.proxy, duration, local)
        if local and res.returncode != 0 and not res.stopped and not res.timed_out:
            self.log("local playlist failed; falling back to the original playlist (ads not skipped)")
            dest.unlink(missing_ok=True)
            res = download.ffmpeg_remux(remote, dest, self.referer, s.step_timeout, self.ctx.stop, self._progress,
                                        s.proxy, duration, False)
        if res.stopped:
            return _stopped()
        if res.timed_out:
            dest.unlink(missing_ok=True)
            return _fail("ffmpeg stalled past the step timeout")
        if res.returncode != 0 or not dest.is_file():
            dest.unlink(missing_ok=True)
            last = C.last_error_line(res.output)
            return _fail(f"ffmpeg failed: {last[:160] if last else 'exit ' + str(res.returncode)}")
        return None

    # --- iframe embeds -----------------------------------------------------------------------
    def _embeds(self, page: CD.Page, hosts: adfilter.AdHosts) -> StepOutcome | None:
        from ..ladder.engine import run_ytdlp
        from ..ladder.ytdlp import STEP_DIRECT, STEP_GENERIC

        kept, rejected = adfilter.filter_frames(page.frames, hosts)
        for f, why in rejected[:MAX_LOGGED]:
            self.log(f"iframe skipped {_short(f.url)}: {why}")
        self.rejects += [why for _, why in rejected if not why.startswith("iframe is not")]
        for f in kept[:MAX_EMBEDS]:
            if self.stopped():
                return _stopped()
            url = f.canonical or f.url
            self.log(f"embed ({f.provider}): {url}")
            child = Item(url=url, original_url=self.item.url, id=self.item.id, log=self.item.log)
            child.status = self.item.status
            terminal = False
            for step in (STEP_DIRECT, STEP_GENERIC):
                out = run_ytdlp(child, step, self.ctx, out_dir=self.s.download_dir(self.site_url, self.item.id))
                self._adopt(child)
                if out.ok:
                    out.method = f"{STEP_SNIFF} > embed {step}"
                    return out
                assert out.blocker is not None
                if out.blocker.status == STOPPED:
                    return out
                if out.blocker.status in C.TERMINAL:
                    self.blockers.append(out.blocker)
                    terminal = True
                    break
            if terminal:
                continue
            res = _Run(child, self.ctx, depth=1, site_url=self.site_url).run()
            self._adopt(child)
            if res.ok:
                res.method = f"{STEP_SNIFF} > embed {res.method or STEP_SNIFF}"
                return res
            assert res.blocker is not None
            if res.blocker.status == STOPPED:
                return res
            if res.blocker.status in C.TERMINAL:
                self.blockers.append(res.blocker)
            else:
                self.rejects.append(f"embed {f.provider}: {res.blocker.reason}")
        return None

    def _adopt(self, child: Item) -> None:
        it = self.item
        it.percent, it.speed, it.eta = child.percent, child.speed, child.eta
        if child.size_bytes:
            it.size_bytes = child.size_bytes


def sniff(item: Item, ctx: "Context", depth: int = 0) -> StepOutcome:
    """Ladder step 4. Never raises; returns ok=True with the file, or ok=False with a Blocker."""
    try:
        return _Run(item, ctx, depth).run()
    except Exception as e:  # isolation: the engine turns this into a reason, not a crash
        ctx.log(item, f"[{STEP_SNIFF}] internal error: {type(e).__name__}: {e}")
        return StepOutcome(False, Blocker(C.FAILED, f"Failed: page sniff internal error ({type(e).__name__}: {e})"))


_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _deep_cmd(url: str, timeout_s: int, proxy: str | None = None) -> list[str]:
    """How to invoke the headless capture: re-exec the frozen app, or `python -m vidgrab` in a dev checkout. The
    proxy (the Proxy setting) is handed over so the browser goes out the same way."""
    base = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "vidgrab"]
    return base + ["--deep-capture", url, "--timeout", str(timeout_s)] + (["--proxy", proxy] if proxy else [])


def deep(item: Item, ctx: "Context") -> StepOutcome:
    """Ladder step 5 (opt-in). A headless browser loads the page, its JavaScript builds the player, and we
    capture the media request the browser makes, then download it through the normal probe/verify/place path.
    Runs in a child process so the GUI never loads QtWebEngine unless Deep mode is used. Never raises."""
    s = ctx.settings
    r = _Run(item, ctx)
    timeout = max(15, int(getattr(s, "deep_timeout_s", 45)))
    try:
        r.log(f"headless browser capture (up to {timeout}s)")
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen",
                   QTWEBENGINE_CHROMIUM_FLAGS="--disable-gpu --no-sandbox "
                                              "--autoplay-policy=no-user-gesture-required")
        proc = subprocess.run(_deep_cmd(item.url, timeout, ctx.settings.proxy), capture_output=True, text=True,
                              timeout=timeout + 30, env=env, creationflags=_NO_WINDOW)
        urls: list[str] = []
        try:
            urls = list(json.loads(proc.stdout or "{}").get("urls", []))
        except (json.JSONDecodeError, AttributeError):
            pass
        if not urls:
            r.log("no media request was captured")
            return StepOutcome(False, Blocker(C.NO_VIDEO, "Deep mode: the player loaded no video we could capture."))
        cands = [CD.Candidate(url=u, kind=CD.kind_of(u), sources={"deep"}) for u in urls]
        kept, rejected = adfilter.filter_candidates(cands, adfilter.load_hosts())
        ranked = rank.rank(kept, None, s.min_duration_s)
        r.log(f"captured {len(urls)} media URL(s); {len(ranked)} to try after ad-filtering")
        for c in ranked[:MAX_TRIES]:
            if r.stopped():
                return _stopped()
            out = r._try(c, None)
            if out.ok:
                out.method = STEP_DEEP
                return out
            if out.blocker and out.blocker.status == STOPPED:
                return out
            r.log(f"rejected {_short(c.url)}: {out.blocker.reason if out.blocker else '?'}")
        return StepOutcome(False, Blocker(C.NO_VIDEO, "Deep mode captured media, but none was downloadable."))
    except subprocess.TimeoutExpired:
        return StepOutcome(False, Blocker(C.FAILED, "Deep mode timed out."))
    except Exception as e:  # isolation: never crash the ladder
        ctx.log(item, f"[{STEP_DEEP}] internal error: {type(e).__name__}: {e}")
        return StepOutcome(False, Blocker(C.FAILED, f"Deep mode internal error ({type(e).__name__})"))
