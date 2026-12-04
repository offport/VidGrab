"""Smoke test: a local http.server serves a page with an ad iframe, a VAST tag, a GIF, a looping muted mp4 and
the real video (generated with ffmpeg testsrc, 35 s). The real mp4 must be downloaded and the ad must not."""
import mimetypes
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from datetime import datetime

from vidgrab.core import bins, jellyfin
from vidgrab.core.model import DONE, LAYOUT_FLAT, LAYOUT_MOVIES, LAYOUT_SHOWS, LAYOUT_SITES, Item, Settings
from vidgrab.core.privacy import PrivateSession
from vidgrab.ladder import classify as C
from vidgrab.ladder import engine
from vidgrab.ladder.outcome import StepOutcome
from vidgrab.sniff import download, fetch
from vidgrab.sniff.step import STEP_SNIFF

pytestmark = pytest.mark.skipif(bool(bins.missing()), reason="ffmpeg/ffprobe/yt-dlp not installed in ./bin")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>Local Test Video - Site</title>
<meta property="og:title" content="Local Test Video">
<meta property="og:video" content="/media/real.mp4"><meta property="og:video:type" content="video/mp4">
<script type="application/ld+json">{"@type":"VideoObject","name":"Local Test Video","contentUrl":"/media/real.mp4","duration":"PT35S"}</script>
<script>var adTag = "https://pubads.g.doubleclick.net/gampad/ads?iu=/1/x&env=vp&output=vast";
var houseAdTag = "__BASE__/player/vast.xml?zone=preroll";</script>
</head><body>
<div class="ad-slot"><iframe src="https://securepubads.g.doubleclick.net/gampad/ads?iu=/1/b" width="300" height="250"></iframe></div>
<div class="ad-slot"><video src="/ads/preroll.mp4" controls width="640" height="360"></video></div>
<video autoplay muted loop playsinline src="/media/loop.mp4" width="640" height="360"></video>
<img src="/media/pixel.gif" alt="">
<div class="player"><video controls width="1280" height="720"><source src="/media/real.mp4" type="video/mp4"></video></div>
</body></html>"""

ONLY_SHORT = """<!doctype html><html><head><title>Short clip</title>
<meta property="og:video" content="/media/short.mp4"></head>
<body><video controls src="/media/short.mp4" width="1280" height="720"></video></body></html>"""

GIF_1PX = (b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff,\x00\x00\x00\x00\x01\x00\x01\x00"
           b"\x00\x02\x02D\x01\x00;")


def _gen(path: Path, seconds: int) -> None:
    subprocess.run([str(bins.tool("ffmpeg")), "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    f"testsrc=duration={seconds}:size=320x240:rate=10", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", str(path)], check=True, timeout=120, creationflags=NO_WINDOW)


class RangeHandler(BaseHTTPRequestHandler):
    """Static files with HTTP Range support (http.server's SimpleHTTPRequestHandler has none)."""
    root: Path

    def log_message(self, *a) -> None:  # keep pytest output clean
        pass

    def do_GET(self) -> None:
        rel = self.path.split("?", 1)[0].lstrip("/")
        p = (self.root / rel).resolve()
        if not p.is_file() or self.root.resolve() not in p.parents:
            self.send_error(404)
            return
        data = p.read_bytes()
        start, end, status = 0, len(data) - 1, 200
        rng = self.headers.get("Range", "")
        if rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            start = int(a) if a else 0
            end = min(int(b), len(data) - 1) if b else len(data) - 1
            status = 206
        body = data[start:end + 1]
        self.send_response(status)
        self.send_header("Content-Type", mimetypes.guess_type(p.name)[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Accept-Ranges", "bytes")
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    root = tmp_path_factory.mktemp("site")
    (root / "media").mkdir()
    (root / "ads").mkdir()
    _gen(root / "media" / "real.mp4", 35)
    _gen(root / "ads" / "preroll.mp4", 5)
    shutil.copy(root / "ads" / "preroll.mp4", root / "media" / "loop.mp4")
    shutil.copy(root / "ads" / "preroll.mp4", root / "media" / "short.mp4")
    (root / "media" / "pixel.gif").write_bytes(GIF_1PX)
    handler = type("Handler", (RangeHandler,), {"root": root})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    (root / "page.html").write_text(PAGE.replace("__BASE__", base), encoding="utf-8")
    (root / "short.html").write_text(ONLY_SHORT, encoding="utf-8")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield base, root
    finally:
        srv.shutdown()
        srv.server_close()


def _no_ytdlp(item, step, ctx):
    ctx.log(item, f"[{step}] (test) yt-dlp disabled")
    return StepOutcome(False, C.Blocker(C.NO_VIDEO, "test: yt-dlp disabled"))


def test_smoke_real_video_downloaded_and_ads_rejected(site, tmp_path, monkeypatch):
    base, root = site
    monkeypatch.setattr(engine, "run_ytdlp", _no_ytdlp)
    s = Settings(output_root=tmp_path / "out", step_timeout=60, layout=LAYOUT_SITES)
    with PrivateSession(temp_root=str(tmp_path)) as sess:
        item = Item(url=f"{base}/page.html")
        engine.process(item, engine.Context(s, sess))
        assert not (sess.dir / f"item-{item.id}").exists()  # parts and temp files cleaned
    log = "\n".join(item.log)
    assert item.status == DONE, log
    assert item.method == STEP_SNIFF
    f = Path(item.file)
    assert f.is_file() and f.parent == s.out_dir(item.url)
    assert f.stat().st_size == (root / "media" / "real.mp4").stat().st_size
    assert f.name == "Local Test Video [real].mp4"
    assert 34 <= (item.duration_s or 0) <= 36 and item.resolution == "320x240" and item.percent == 100
    assert {p.name for p in f.parent.iterdir()} == {f.name}  # no ad / loop / gif landed in the output
    for needle in ("ad/tracker domain: doubleclick.net", "ad path pattern", "VAST", "GIF", "looping muted autoplay"):
        assert needle in log, (needle, log)
    assert "saved Local Test Video [real].mp4 (35 s, 320x240)" in log


def test_smoke_only_short_video_is_rejected_unless_allowed(site, tmp_path, monkeypatch):
    base, _ = site
    monkeypatch.setattr(engine, "run_ytdlp", _no_ytdlp)
    s = Settings(output_root=tmp_path / "out", step_timeout=60)
    with PrivateSession(temp_root=str(tmp_path)) as sess:
        item = Item(url=f"{base}/short.html")
        engine.process(item, engine.Context(s, sess))
    assert item.status == C.NO_VIDEO and "too short" in item.reason, item.reason
    assert not list((tmp_path / "out").rglob("*.mp4")) if (tmp_path / "out").exists() else True
    s2 = Settings(output_root=tmp_path / "out2", step_timeout=60, allow_short=True)
    with PrivateSession(temp_root=str(tmp_path)) as sess:
        item2 = Item(url=f"{base}/short.html")
        engine.process(item2, engine.Context(s2, sess))
    assert item2.status == DONE and 4 <= (item2.duration_s or 0) <= 6


def test_http_download_resumes_with_range(site, tmp_path):
    base, root = site
    data = (root / "media" / "real.mp4").read_bytes()
    dest = tmp_path / "part.mp4"
    dest.write_bytes(data[:1000])
    seen: list[download.Progress] = []
    n = download.http_download(f"{base}/media/real.mp4", dest, fetch.headers_for(base + "/", media=True),
                               progress=seen.append)
    assert n == len(data) and dest.read_bytes() == data
    assert seen and seen[-1].done == len(data) and seen[-1].total == len(data)


def test_smoke_shows_layout_files_the_video_under_its_show(site, tmp_path, monkeypatch):
    """Shows layout: the sniffed file is staged under .vidgrab/incoming, then filed as an episode of the site's show
    (no uploader on the page) with its .nfo and tvshow.nfo; staging is cleaned."""
    base, root = site
    monkeypatch.setattr(engine, "run_ytdlp", _no_ytdlp)
    monkeypatch.setattr(jellyfin, "channel_images", lambda *a, **k: (None, None))
    s = Settings(output_root=tmp_path / "out", step_timeout=60, layout=LAYOUT_SHOWS)
    with PrivateSession(temp_root=str(tmp_path)) as sess:
        item = Item(url=f"{base}/page.html")
        engine.process(item, engine.Context(s, sess))
    log = "\n".join(item.log)
    assert item.status == DONE and item.method == STEP_SNIFF, log
    y = datetime.now().year
    f = Path(item.file)
    assert f == tmp_path / "out" / "127.0.0.1" / f"Season {y}" / f"127.0.0.1 S{y}E01 - Local Test Video.mp4", log
    assert f.is_file() and f.stat().st_size == (root / "media" / "real.mp4").stat().st_size
    nfo = f.with_suffix(".nfo").read_text(encoding="utf-8")
    assert "<title>Local Test Video</title>" in nfo and f"<season>{y}</season>" in nfo and "<episode>1</episode>" in nfo
    assert f'<uniqueid type="url" default="false">{base}/page.html</uniqueid>' in nfo
    assert (f.parent.parent / "tvshow.nfo").is_file()
    assert not (tmp_path / "out" / ".vidgrab" / "incoming" / f"item-{item.id}").exists(), log
    assert "filed as" in log


def test_smoke_flat_layout_puts_the_video_in_the_folder_with_a_movie_nfo(site, tmp_path, monkeypatch):
    """Default layout: the sniffed file lands straight in the output folder under its download name, with a Jellyfin
    movie .nfo next to it; no sub-folder; staging is cleaned."""
    base, root = site
    monkeypatch.setattr(engine, "run_ytdlp", _no_ytdlp)
    s = Settings(output_root=tmp_path / "out", step_timeout=60, layout=LAYOUT_FLAT)
    with PrivateSession(temp_root=str(tmp_path)) as sess:
        item = Item(url=f"{base}/page.html")
        engine.process(item, engine.Context(s, sess))
    log = "\n".join(item.log)
    assert item.status == DONE and item.method == STEP_SNIFF, log
    f = Path(item.file)
    assert f == tmp_path / "out" / "Local Test Video [real].mp4", log
    assert f.stat().st_size == (root / "media" / "real.mp4").stat().st_size
    nfo = f.with_suffix(".nfo").read_text(encoding="utf-8")
    assert nfo.startswith('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<movie>')
    assert "<title>Local Test Video</title>" in nfo and "<studio>127.0.0.1</studio>" in nfo
    assert f'<uniqueid type="url" default="false">{base}/page.html</uniqueid>' in nfo and "<lockdata>true</lockdata>" in nfo
    assert (tmp_path / "out" / "Local Test Video [real].info.json").is_file()
    assert not (tmp_path / "out" / ".vidgrab" / "incoming" / f"item-{item.id}").exists(), log
    assert not [d for d in (tmp_path / "out").iterdir() if d.is_dir() and not d.name.startswith(".")]  # no sub-folders


def test_smoke_movie_folder_layout_puts_the_video_in_its_own_folder(site, tmp_path, monkeypatch):
    """Default (movies) layout: the sniffed file lands in <root>/<name>/<name>.mp4 with its movie .nfo and
    .info.json in that same folder - one folder deep, the Jellyfin 'movie in its own folder' shape."""
    base, root = site
    monkeypatch.setattr(engine, "run_ytdlp", _no_ytdlp)
    s = Settings(output_root=tmp_path / "out", step_timeout=60, layout=LAYOUT_MOVIES)
    with PrivateSession(temp_root=str(tmp_path)) as sess:
        item = Item(url=f"{base}/page.html")
        engine.process(item, engine.Context(s, sess))
    log = "\n".join(item.log)
    assert item.status == DONE and item.method == STEP_SNIFF, log
    f = Path(item.file)
    assert f == tmp_path / "out" / "Local Test Video [real]" / "Local Test Video [real].mp4", log
    assert f.parent.parent == tmp_path / "out"  # exactly one folder deep
    assert f.with_suffix(".nfo").is_file() and (f.parent / "Local Test Video [real].info.json").is_file()
    assert f.with_suffix(".nfo").read_text(encoding="utf-8").lstrip().startswith(
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<movie>')
