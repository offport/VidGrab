"""Regressions from the 2026-10-16 tube-site run: ad-script redirects, no-JS redirects, impersonation step, caps."""
from pathlib import Path

from vidgrab.core import urls
from vidgrab.core.model import MAX_CONCURRENCY, Settings
from vidgrab.ladder.ytdlp import STEP_DIRECT, STEP_IMPERSONATE, build_cmd

AD = "https://ads.example/iframe?placement=5433-f00209901b33"


def test_js_location_on_a_content_page_is_not_a_redirect():
    body = "<html><body>" + "<p>a real video page with text, comments and related videos</p>" * 60 + \
           f"<script>window.location.href='{AD}'</script></body></html>"
    assert urls._next_from_html("https://tube.example/videos/1/", body) is None


def test_js_location_on_a_stub_is_followed_unless_it_is_an_ad():
    stub = "<html><head><script>window.location.href='https://tube.example/videos/1/'</script></head><body></body></html>"
    assert urls._next_from_html("https://r.example/x", stub) == "https://tube.example/videos/1/"
    ad_stub = f"<html><head><script>window.location.href='{AD}'</script></head><body></body></html>"
    assert urls._next_from_html("https://r.example/x", ad_stub) is None


def test_meta_refresh_is_still_followed():
    body = '<html><head><meta http-equiv="refresh" content="0;url=https://tube.example/v/9"></head></html>'
    assert urls._next_from_html("https://r.example/x", body) == "https://tube.example/v/9"


class _Resp:
    def __init__(self, status, location=None):
        self.status_code, self.is_redirect = status, location is not None
        self.headers = {"location": location} if location else {"content-type": "text/html"}
        self.raw, self.text = None, ""

    def close(self):
        pass


class _Cookies:
    def clear(self):
        pass


class _Session:
    """HEAD/GET answer a fixed redirect chain."""

    def __init__(self, chain):
        self.chain, self.headers, self.cookies = chain, {}, _Cookies()

    def head(self, u, **kw):
        return _Resp(302, self.chain[u]) if u in self.chain else _Resp(200)

    get = head


def test_no_js_redirect_is_not_followed():
    start = "https://tube.example/videos/1/x/"
    url, steps = urls.follow_redirects(start, session=_Session({start: "https://check.example/noJS"}))
    assert url == start and any("no-JS" in s for s in steps)


def test_normal_redirect_still_followed():
    url, _ = urls.follow_redirects("https://short.example/a",
                                   session=_Session({"https://short.example/a": "https://tube.example/videos/2/"}))
    assert url == "https://tube.example/videos/2/"


def test_impersonate_step_adds_the_flag_and_direct_does_not(tmp_path: Path):
    s = Settings(output_root=tmp_path)
    imp = build_cmd(STEP_IMPERSONATE, "https://tube.example/v/1", s, tmp_path, tmp_path)
    assert "--impersonate" in imp and imp[imp.index("--impersonate") + 1] == "chrome"
    assert "--impersonate" not in build_cmd(STEP_DIRECT, "https://tube.example/v/1", s, tmp_path, tmp_path)


def test_youtube_adds_the_android_client_fallback_and_other_sites_do_not(tmp_path: Path):
    # YouTube rejects yt-dlp's default clients on some videos; the android client recovers them without
    # downgrading normal videos. Non-YouTube URLs must be left untouched.
    s = Settings(output_root=tmp_path)
    yt = build_cmd(STEP_DIRECT, "https://www.youtube.com/watch?v=az5wNV-q45w", s, tmp_path, tmp_path)
    assert "youtube:player_client=default,android" in yt
    other = build_cmd(STEP_DIRECT, "https://tube.example/v/1", s, tmp_path, tmp_path)
    assert not any("youtube:player_client" in a for a in other)


def test_youtube_passes_a_js_runtime_when_one_is_installed(monkeypatch, tmp_path: Path):
    # A JS runtime solves YouTube's n-challenge (unlocks HD). Node/Bun are opted in by full path; Deno is
    # yt-dlp's default so it needs no flag; nothing installed means no flag (the android 360p path still works).
    import os

    from vidgrab.ladder import ytdlp
    s = Settings(output_root=tmp_path)
    url = "https://youtu.be/az5wNV-q45w"
    monkeypatch.setattr(os.path, "isfile", lambda p: False)  # ignore this machine's real install locations

    def run(which):
        ytdlp.js_runtime_args.cache_clear()
        monkeypatch.setattr(ytdlp.shutil, "which", which)
        try:
            return build_cmd(STEP_DIRECT, url, s, tmp_path, tmp_path)
        finally:
            ytdlp.js_runtime_args.cache_clear()

    node = run(lambda n: r"C:\nodejs\node.exe" if n == "node" else None)
    assert node[node.index("--js-runtimes") + 1] == r"node:C:\nodejs\node.exe"
    deno = run(lambda n: r"C:\deno.exe" if n == "deno" else None)   # Deno is preferred and passed by path
    assert deno[deno.index("--js-runtimes") + 1] == r"deno:C:\deno.exe"
    assert "--js-runtimes" not in run(lambda n: None)                                      # nothing installed
    # a non-YouTube URL never gets a runtime flag, even with node present
    monkeypatch.setattr(ytdlp.shutil, "which", lambda n: r"C:\nodejs\node.exe" if n == "node" else None)
    ytdlp.js_runtime_args.cache_clear()
    assert "--js-runtimes" not in build_cmd(STEP_DIRECT, "https://tube.example/v/1", s, tmp_path, tmp_path)
    ytdlp.js_runtime_args.cache_clear()


def test_search_matches_every_word_in_any_order_not_just_the_whole_phrase():
    from vidgrab.core.model import Item
    from vidgrab.ui.qmodel import QueueModel
    m = QueueModel(Settings())
    it = Item(url="https://example.com/x")
    it.title = "Mountain Sunrise Timelapse 4K 2026"
    m.add([it])

    def shown(q):
        m.set_query(q)
        return len(m.items)

    assert shown("sunrise mountain") == 1   # both words, reversed order, not consecutive
    assert shown("mountain 4k") == 1        # words far apart in the title
    assert shown("2026 timelapse") == 1
    assert shown("mountain  sunrise") == 1  # extra whitespace is ignored
    assert shown("mountain missing") == 0   # every word must be present
    assert shown("") == 1                   # empty query shows everything


def test_kvs_takes_pre_resolved_get_file_urls_when_there_is_no_flashvars():
    # A KVS variant with no license_code/flashvars: the real MP4 is a /get_file/ URL sitting in a JS string
    # (escaped slashes), while the <video> element points at a short ad/preview. KVS must take the get_file one.
    from vidgrab.sniff import kvs
    html = (r'<video><source src="https://cdn.example.com/ads/2935251_promo.mp4"></video>'
            r'<script>var fv={video_url:"https:\/\/cdn.example.com\/get_file\/3\/abcdef\/720.mp4\/"};</script>')
    cands = kvs.candidates(html, "https://tube.example/videos/1/title/")
    assert cands, "expected a get_file candidate"
    assert all(c.kind == "mp4" and "kvs" in c.sources for c in cands)
    assert any("/get_file/" in c.url for c in cands) and not any("/ads/" in c.url for c in cands)


def test_concurrency_cap_is_32():
    assert MAX_CONCURRENCY == 32 and Settings().concurrency <= MAX_CONCURRENCY


def test_drop_locale_prefix_is_a_pure_string_rule():
    assert urls.drop_locale_prefix("https://tube.example/fr/big/Title/video11895165") == "https://tube.example/big/Title/video11895165"
    plain = "https://tube.example/big/Title/video11895165"
    assert urls.drop_locale_prefix(plain) == plain
    assert urls.drop_locale_prefix("https://tube.example/fr/") == "https://tube.example/fr/"  # nothing after the locale
    assert urls.normalise("https://other.example/fr/videos/1") == "https://other.example/fr/videos/1"  # normalise leaves it


def test_ladder_switches_to_the_bare_url_when_yt_dlp_has_an_extractor_for_it(monkeypatch, tmp_path: Path):
    from vidgrab.core.model import Item
    from vidgrab.core.privacy import PrivateSession
    from vidgrab.ladder import engine
    from vidgrab.ladder.outcome import StepOutcome
    f = tmp_path / "v.mp4"
    f.write_bytes(b"x" * 2048)
    seen = []
    monkeypatch.setattr(engine, "probe_extractor", lambda url, s, ctx=None: "SiteX" if "/fr/" not in url else "generic")
    monkeypatch.setattr(engine, "run_ytdlp", lambda item, step, ctx, out_dir=None: (
        seen.append(item.url), StepOutcome(True, file=str(f), duration_s=600.0, resolution="1080p", method=step))[1])
    with PrivateSession(temp_root=str(tmp_path)) as sess:
        item = Item(url="https://tube.example/fr/big/Title/video11895165")
        engine.process(item, engine.Context(Settings(output_root=tmp_path), sess))
    assert item.url == "https://tube.example/big/Title/video11895165" and seen == [item.url]
    assert item.status == "Done" and any("locale prefix dropped" in l for l in item.log)
def test_iframe_with_javascript_location_src_keeps_the_embedded_url():
    from vidgrab.sniff import candidates as CD
    html = ("<html><body><h1>Homemade</h1><div class='player'>"
            "<iframe id='extvidx' src=\"javascript:window.location.replace('https://player.example/embed/438944')\""
            " width='100%' height='100%'></iframe></div></body></html>")
    page = CD.parse(html, "https://tube.example/en/look/32502790/homemade.php")
    assert [f.url for f in page.frames] == ["https://player.example/embed/438944"]


def test_short_clip_from_a_dedicated_extractor_is_kept_but_generic_stub_is_not(monkeypatch, tmp_path: Path):
    """A 17 s clip from a site's own extractor passes; the same file from the generic extractor is an ad-length reject."""
    from vidgrab.ladder import engine
    from vidgrab.ladder.ytdlp import STEP_DIRECT, STEP_GENERIC
    from vidgrab.sniff.probe import Probe
    seen = []

    def fake_verify(path, min_s, allow_short=False):
        seen.append(allow_short)
        return Probe(True, "", 17.0, 1080, 1920, has_video=True) if allow_short else Probe(False, "too short: 17 s")
    monkeypatch.setattr(engine.sniff_probe, "verify_file", fake_verify)
    f = tmp_path / "clip.mp4"
    f.write_bytes(b"x" * 1000)

    class R:  # fake proc result
        stopped = timed_out = False
        returncode = 0
        output = ""
    monkeypatch.setattr(engine.proc, "run", lambda cmd, t, on_line, stop: (on_line(f"VGDONE 17|1080p|{f}"), R)[1])
    s = Settings(output_root=tmp_path)

    class Sess:
        def subdir(self, n):
            d = tmp_path / n
            d.mkdir(exist_ok=True)
            return d
    from vidgrab.core.model import Item
    ctx = engine.Context(s, Sess())
    assert engine.run_ytdlp(Item(url="https://clips.example/watch/x"), STEP_DIRECT, ctx).ok
    assert seen == [True]
    out = engine.run_ytdlp(Item(url="https://tube.example/v/1"), STEP_GENERIC, ctx)
    assert not out.ok and "too short" in out.blocker.reason and seen == [True, False]


def test_best_first_prefers_the_largest_known_height_within_the_main_player_band():
    from types import SimpleNamespace as NS
    from vidgrab.core import quality
    ranked = [NS(score=50, url="a_360p.mp4"), NS(score=48, url="a_1080p.mp4"), NS(score=47, url="a_720p.mp4"),
              NS(score=46, url="a.mp4"), NS(score=20, url="related_1080p.mp4")]
    heights = [quality.height_hint(c.url) for c in ranked]
    out = quality.best_first(ranked, heights)
    assert [c.url for c in out] == ["a_1080p.mp4", "a_720p.mp4", "a_360p.mp4", "a.mp4", "related_1080p.mp4"]


def test_hero_batch_progress_counts_finished_rows_and_running_percent():
    from vidgrab.core.model import DONE, QUEUED, RUNNING, Item
    from vidgrab.ui.hero import batch_progress
    a, b, c, d = (Item(url=f"https://x.example/{n}") for n in range(4))
    a.status = DONE
    b.status, b.percent, b.speed, b.size_bytes = RUNNING, 50.0, 1_000_000.0, 100_000_000
    c.status = "No video found"
    d.status = QUEUED
    frac, finished, done, queued, speed, eta = batch_progress([a, b, c, d], [b])
    assert finished == 2 and done == 1 and queued == 1
    assert abs(frac - 2.5 / 4) < 1e-9 and speed == 1_000_000.0 and abs(eta - 50.0) < 1e-9


def test_model_moves_a_starting_row_to_the_top():
    from vidgrab.core.model import Item
    from vidgrab.ui.qmodel import QueueModel
    m = QueueModel(Settings())
    a, b, c = (Item(url=f"https://x.example/{n}") for n in range(3))
    m.add([a, b, c])
    assert m.move_to_top(c.id) and [i.id for i in m.items] == [c.id, a.id, b.id]
    assert not m.move_to_top(c.id)  # already first
    assert m.row_of(b.id) == 2


def test_marked_embed_anchor_to_another_host_becomes_a_followable_embed():
    from vidgrab.sniff import candidates as CD
    html = ('<html><body><h1>A clip</h1><div class="player-section">'
            '<a href="https://share.example/x/abc123" data-embed-id="0" rel="nofollow">Watch this video</a>'
            '</div><a href="/videos/99-related.html">A related clip</a></body></html>')
    page = CD.parse(html, "https://host.example/videos/1-a-clip.html")
    # the marked cross-site anchor is an embed; the same-site related link is not
    assert [(f.url, f.provider) for f in page.frames] == [("https://share.example/x/abc123", "embed")]


def test_delete_files_permanently_removes_real_files_and_reports_errors(tmp_path: Path):
    from vidgrab.core.model import delete_files
    a = tmp_path / "a.mp4"
    a.write_bytes(b"x")
    b = tmp_path / "b.mp4"
    b.write_bytes(b"y")
    gone = tmp_path / "missing.mp4"
    deleted, errors = delete_files([str(a), str(b), str(gone), ""])
    assert deleted == 2 and errors == []
    assert not a.exists() and not b.exists()  # permanently gone, not moved to a trash


def test_cookies_step_triggers_on_cloudflare_and_uses_impersonation(tmp_path: Path):
    from vidgrab.ladder.ytdlp import STEP_COOKIES, build_cmd
    s = Settings(output_root=tmp_path, cookies_browser="chrome")
    cmd = build_cmd(STEP_COOKIES, "https://tube.example/v/1", s, tmp_path, tmp_path)
    assert "--cookies-from-browser" in cmd and cmd[cmd.index("--cookies-from-browser") + 1] == "chrome"
    assert "--impersonate" in cmd  # cf_clearance is bound to the browser, so send its fingerprint too


def test_ladder_tries_cookies_after_a_cloudflare_wall_when_a_cookies_source_is_set(monkeypatch, tmp_path: Path):
    from vidgrab.ladder import classify as C
    from vidgrab.ladder import engine
    from vidgrab.ladder.ytdlp import STEP_COOKIES, STEP_DIRECT, STEP_IMPERSONATE
    from vidgrab.core.model import DONE, Item
    from vidgrab.core.privacy import PrivateSession
    from vidgrab.ladder.outcome import StepOutcome
    calls = []

    def fake(item, step, ctx, out_dir=None):
        calls.append(step)
        if step == STEP_COOKIES:  # the browser's cf_clearance gets through
            f = tmp_path / "v.mp4"
            f.write_bytes(b"x" * 2048)
            return StepOutcome(True, file=str(f), duration_s=600.0, resolution="1080p", method=step)
        return StepOutcome(False, C.Blocker(C.CLOUDFLARE, "Cloudflare bot check blocked the page."))

    from vidgrab.sniff.probe import Probe
    monkeypatch.setattr(engine.sniff_probe, "verify_file",
                        lambda p, m, a=False: Probe(True, "", 600.0, 1920, 1080, has_video=True))
    monkeypatch.setattr(engine, "run_ytdlp", fake)
    s = Settings(output_root=tmp_path, cookies_browser="chrome")
    with PrivateSession(temp_root=str(tmp_path)) as sess:
        it = Item(url="https://walled.example/v/1")
        engine.process(it, engine.Context(s, sess))
    assert it.status == DONE and calls[:3] == [STEP_DIRECT, STEP_IMPERSONATE, STEP_COOKIES]

    # without a cookies source, a Cloudflare wall stops after impersonation: no cookies step, not reported as Done
    calls.clear()

    def fake2(item, step, ctx, out_dir=None):
        calls.append(step)
        return StepOutcome(False, C.Blocker(C.CLOUDFLARE, "blocked"))

    monkeypatch.setattr(engine, "run_ytdlp", fake2)
    monkeypatch.setattr(engine.sniff, "sniff", lambda item, ctx: StepOutcome(False, C.Blocker(C.CLOUDFLARE, "blocked")))
    with PrivateSession(temp_root=str(tmp_path)) as sess:
        it2 = Item(url="https://walled.example/v/2")
        engine.process(it2, engine.Context(Settings(output_root=tmp_path), sess))
    assert STEP_COOKIES not in calls and it2.status == C.CLOUDFLARE


def test_download_archive_flag_only_when_skip_existing(tmp_path: Path):
    from vidgrab.ladder.ytdlp import STEP_DIRECT, build_cmd
    on = build_cmd(STEP_DIRECT, "https://t.example/v/1", Settings(output_root=tmp_path, skip_existing=True), tmp_path, tmp_path)
    assert "--download-archive" in on and on[on.index("--download-archive") + 1].endswith("VidGrab-archive.txt")
    off = build_cmd(STEP_DIRECT, "https://t.example/v/1", Settings(output_root=tmp_path, skip_existing=False), tmp_path, tmp_path)
    assert "--download-archive" not in off


def test_already_downloaded_detected_from_file_and_archive_messages(tmp_path: Path):
    from vidgrab.ladder.engine import _already_downloaded
    f = tmp_path / "A clip [abc123].mp4"
    f.write_bytes(b"x")
    # file-exists message: returns the existing path
    out1 = f"[download] {f} has already been downloaded"
    assert _already_downloaded(out1, tmp_path) == str(f)
    # archive message: finds the file by its id token
    out2 = "[download] abc123: has already been recorded in the archive"
    assert _already_downloaded(out2, tmp_path) == str(f)
    # a normal error is not an 'already' case
    assert _already_downloaded("ERROR: something broke", tmp_path) is None


def test_ladder_marks_already_downloaded_and_does_not_redownload(monkeypatch, tmp_path: Path):
    from vidgrab.ladder import classify as C
    from vidgrab.ladder import engine
    from vidgrab.ladder.ytdlp import STEP_DIRECT
    from vidgrab.core.model import Item
    from vidgrab.core.privacy import PrivateSession
    out = tmp_path / "t.example"
    out.mkdir()
    existing = out / "Old clip [xyz9].mp4"
    existing.write_bytes(b"y" * 4096)
    calls = []

    def fake(item, step, ctx, out_dir=None):
        calls.append(step)
        return engine.run_ytdlp.__wrapped__ if False else _AlreadyOutcome(str(existing), step)

    class _AlreadyOutcome:
        def __init__(self, file, step):
            from vidgrab.ladder.outcome import StepOutcome
            self._o = StepOutcome(False, C.Blocker(C.ALREADY, "Already in the output folder."), file=file, method=step)
        def __getattr__(self, n):
            return getattr(self._o, n)

    monkeypatch.setattr(engine, "run_ytdlp", fake)
    with PrivateSession(temp_root=str(tmp_path)) as sess:
        it = Item(url="https://t.example/v/9")
        engine.process(it, engine.Context(Settings(output_root=tmp_path), sess))
    assert it.status == C.ALREADY and it.file == str(existing) and calls == [STEP_DIRECT]
    assert existing.read_bytes() == b"y" * 4096  # untouched: not re-downloaded


def test_dead_advertised_file_on_a_live_page_is_not_gone(tmp_path, monkeypatch):
    """A page whose JSON-LD contentUrl 404s although the page is up and its player lists the real files: yt-dlp's
    generic extractor follows that link and reports the 404. Step 1 must end non-terminal so the page sniff gets its
    turn; a 404 on the page itself (page_is_up False) stays Gone."""
    from vidgrab.core.model import Item, Settings
    from vidgrab.core.privacy import PrivateSession
    from vidgrab.ladder import classify as C
    from vidgrab.ladder import engine, proc
    from vidgrab.ladder.ytdlp import STEP_DIRECT
    out = ("WARNING: [generic] Falling back on generic information extractor\n"
           "ERROR: [generic] 12345: Unable to download webpage: HTTP Error 404: Not Found")
    monkeypatch.setattr(engine.proc, "run", lambda cmd, t, on_line, stop: proc.ProcResult(1, out))
    s = Settings(output_root=tmp_path)
    with PrivateSession(temp_root=str(tmp_path)) as sess:
        ctx = engine.Context(s, sess)
        it = Item(url="https://site.example/watch/12345")
        monkeypatch.setattr(engine, "page_is_up", lambda url, s: True)
        res = engine.run_ytdlp(it, STEP_DIRECT, ctx)
        assert not res.ok and res.blocker.status == C.NO_VIDEO and "page is up" in res.blocker.reason
        monkeypatch.setattr(engine, "page_is_up", lambda url, s: False)
        assert engine.run_ytdlp(it, STEP_DIRECT, ctx).blocker.status == C.GONE
    assert C.http_gone("ERROR: HTTP Error 404: Not Found") and not C.http_gone("ERROR: Video unavailable")
