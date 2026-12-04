"""Step 4 unit tests: candidates + ad/GIF filter + ranking on two HTML fixtures, walls, manifests, embeds."""
from pathlib import Path

import pytest

from vidgrab.ladder import classify as C
from vidgrab.sniff import adfilter, embeds, manifest, rank
from vidgrab.sniff import candidates as CD
from vidgrab.sniff import classify as walls
from vidgrab.sniff.step import media_id, render_name

FIX = Path(__file__).parent / "fixtures"
REAL = "https://cdn.example.com/media/real.mp4"


def test_ad_page_keeps_only_the_real_video():
    page = CD.parse((FIX / "page_ads.html").read_text(encoding="utf-8"), "https://www.example.com/watch/123")
    assert page.title == "Big Test Video"
    assert REAL in page.og_video and REAL in page.jsonld_video
    kept, rejected = adfilter.filter_candidates(page.candidates)
    reasons = " | ".join(why for _, why in rejected)
    for needle in ("ad/tracker domain: 2mdn.net", "ad path pattern", "VAST", "GIF", "looping muted autoplay",
                   "(class/id 'sponsored')", "(class/id 'taboola')", "160x90 < 200 px"):
        assert needle in reasons, (needle, reasons)
    assert {c.url for c in kept} == {REAL, "https://cdn.example.com/media/real.m3u8"}
    ranked = rank.rank(kept, page, 30)
    top = ranked[0]
    assert top.url == REAL and top.kind == "mp4" and top.duration_s == 35
    assert {"og:video", "jsonld", "source", "script"} <= top.sources
    assert top.width == 1280 and top.controls and top.score > ranked[1].score
    # iframes: the doubleclick ad is rejected, the YouTube embed is kept and canonicalised
    kept_f, rej_f = adfilter.filter_frames(page.frames)
    assert [f.provider for f in kept_f] == ["youtube"]
    assert kept_f[0].canonical == "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
    assert any("ad/tracker domain: doubleclick.net" in why for _, why in rej_f)


def test_og_only_page():
    page = CD.parse((FIX / "page_og.html").read_text(encoding="utf-8"), "https://blog.example.org/post")
    assert page.title == "Only OG"
    assert [c.url for c in page.candidates] == ["https://cdn.example.com/v/clip.mp4"]
    c = page.candidates[0]
    assert c.kind == "mp4" and c.sources == {"og:video"}
    kept, rejected = adfilter.filter_candidates(page.candidates)
    assert kept == [c] and not rejected
    assert page.thumbnail == "https://cdn.example.com/v/clip.jpg" and not page.frames


def test_probe_rules_vast_gif_webp_html_small():
    c = CD.Candidate(url="https://cdn.example.com/x.mp4", kind="mp4")
    assert "VAST" in adfilter.probe_reject(c, 200, "application/xml", b'<?xml version="1.0"?>\n<VAST version="3.0">', None)
    assert "GIF" in adfilter.probe_reject(c, 200, "image/gif", b"GIF89a\x01\x00", None)
    webp = b"RIFF\x00\x00\x00\x00WEBPVP8X" + b"\x00" * 10 + b"ANIM"
    assert "animated webp" in adfilter.probe_reject(c, 200, "image/webp", webp, None)
    assert "HTML" in adfilter.probe_reject(c, 200, "text/html", b"<!DOCTYPE html><html>", None)
    assert "too small" in adfilter.probe_reject(c, 200, "video/mp4", b"\x00\x00\x00\x18ftypmp42", 5000)
    assert adfilter.probe_reject(c, 206, "video/mp4", b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 100, 5_000_000) is None
    assert adfilter.probe_reject(c, 403, "video/mp4", b"", None) == "HTTP 403"
    h = CD.Candidate(url="https://cdn.example.com/x.m3u8", kind="hls")
    assert adfilter.probe_reject(h, 200, "text/plain", b"#EXTM3U\n#EXT-X-VERSION:3\n", None) is None
    assert "HTML" in adfilter.probe_reject(h, 200, "text/html", b"<html><body>nope", None)


def test_bundled_ad_hosts_match_parents_but_not_video_cdns():
    hosts = adfilter.load_hosts()
    assert len(hosts) >= 200
    assert hosts.match("s0.2mdn.net") == "2mdn.net"
    assert hosts.match("pubads.g.doubleclick.net") == "doubleclick.net"
    assert hosts.match("www.youtube.com") is None and hosts.match("d1.cloudfront.net") is None
    assert adfilter.summarise(["GIF: a", "GIF: b", "ad path pattern (x)"]) == "GIF x2, ad path pattern x1"


@pytest.mark.parametrize("html,status,expect", [
    ("<html><head><title>Just a moment...</title><script src='/cdn-cgi/challenge-platform/h/b/orchestrate/x'>"
     "</script></head><body></body></html>", 403, C.CLOUDFLARE),
    ("<html><body><div class='g-recaptcha' data-sitekey='x'></div><p>Please verify you are human to continue.</p>"
     "</body></html>", 200, C.CAPTCHA),
    ("<html><body>gone</body></html>", 404, C.GONE),
    ("<html><body>slow down</body></html>", 429, C.RATE_LIMITED),
    ("<html><body>nope</body></html>", 403, C.PAYWALL),
])
def test_hard_walls(html, status, expect):
    b = walls.detect_hard_wall(html, status)
    assert b and b.status == expect and b.reason


def test_normal_page_with_login_button_and_comment_captcha_is_not_a_wall():
    html = ("<html><head><title>Cat video</title></head><body><a href='/login'>Log in</a><p>"
            + "Lots of normal text. " * 200 + "</p><div class='g-recaptcha'></div><video src='/v.mp4'></video></body></html>")
    assert walls.detect_hard_wall(html, 200) is None
    login = "<html><head><title>Sign in - Site</title></head><body><form><input type='password'></form></body></html>"
    soft = walls.detect_soft_wall(login, "Sign in - Site", True)
    assert soft and soft.status == C.PAYWALL
    geo = walls.detect_soft_wall("<p>This video is not available in your country.</p>")
    assert geo and geo.status == C.GEO


def test_manifest_drm_variants_and_ad_segments():
    master = ("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360\n360/index.m3u8\n"
              "#EXT-X-STREAM-INF:BANDWIDTH=3000000,RESOLUTION=1920x1080\n1080/index.m3u8\n")
    base = "https://v.example.com/a/master.m3u8"
    assert manifest.is_hls(master) and manifest.is_master(master)
    assert manifest.pick_variant(master, base, None) == ("https://v.example.com/a/1080/index.m3u8", 1080)
    assert manifest.pick_variant(master, base, 720)[1] == 360
    assert manifest.detect_drm('#EXTM3U\n#EXT-X-KEY:METHOD=SAMPLE-AES,URI="skd://x",KEYFORMAT="com.apple.streamingkeydelivery"\n') == "SAMPLE-AES"
    assert manifest.detect_drm('<MPD><Period><AdaptationSet><ContentProtection schemeIdUri="urn:uuid:edef8ba9-79d6-4ace-a3c8-27dcd51d21ed"/>'
                               '</AdaptationSet></Period></MPD>') == "Widevine"
    assert manifest.detect_drm('#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="k.key"\n') is None  # plain AES-128 is not DRM
    media = ("#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:10\n#EXT-X-MEDIA-SEQUENCE:0\n"
             "#EXTINF:10.0,\nseg0.ts\n#EXTINF:10.0,\nseg1.ts\n"
             "#EXT-X-CUE-OUT:20\n#EXT-X-DISCONTINUITY\n#EXTINF:10.0,\nhttps://ads.example-ads.net/ad0.ts\n"
             "#EXTINF:10.0,\nhttps://ads.example-ads.net/ad1.ts\n"
             "#EXT-X-CUE-IN\n#EXT-X-DISCONTINUITY\n#EXTINF:10.0,\nseg2.ts\n#EXT-X-ENDLIST\n")
    fixed, skipped = manifest.strip_ad_segments(media, "https://v.example.com/a/360/index.m3u8")
    assert skipped == 2 and "ad0.ts" not in fixed and "ad1.ts" not in fixed
    assert "https://v.example.com/a/360/seg2.ts" in fixed and "#EXT-X-DISCONTINUITY" not in fixed
    assert fixed.rstrip().endswith("#EXT-X-ENDLIST") and "#EXT-X-CUE" not in fixed
    assert manifest.hls_duration(media) == 50.0 and manifest.hls_duration(fixed) == 30.0
    assert manifest.dash_duration('<MPD mediaPresentationDuration="PT1M30S">') == 90.0


@pytest.mark.parametrize("src,provider,canon", [
    ("https://www.youtube.com/embed/aqz-KE-bpKQ?autoplay=1", "youtube", "https://www.youtube.com/watch?v=aqz-KE-bpKQ"),
    ("https://player.vimeo.com/video/76979871?h=8272103f6e", "vimeo", "https://vimeo.com/76979871/8272103f6e"),
    ("https://www.dailymotion.com/embed/video/x8abcd", "dailymotion", "https://www.dailymotion.com/video/x8abcd"),
    ("https://streamable.com/e/abc123", "streamable", "https://streamable.com/abc123"),
    ("https://rumble.com/embed/v4abcd/?pub=4", "rumble", "https://rumble.com/embed/v4abcd/?pub=4"),
    ("https://cdn.jwplayer.com/players/AbCdEf12-XyZ.html", "jwplayer", "https://cdn.jwplayer.com/players/AbCdEf12-XyZ.html"),
    ("https://player.example-video.net/x?id=1", "embed", "https://player.example-video.net/x?id=1"),
    ("https://www.example.com/widgets/weather", "", ""),
])
def test_embed_resolution(src, provider, canon):
    assert embeds.resolve(src) == (provider, canon)


def test_render_name_and_media_id():
    assert render_name("%(title).120s [%(id)s].%(ext)s", "A: B?", "abc123", "mp4") == "A_ B_ [abc123].mp4"
    assert render_name("%(title).3s.%(ext)s", "abcdef", "x", "webm") == "abc.webm"


def test_default_template_caps_long_id_and_title():
    # Some sites return a long title-slug as %(id)s; the default template must cap both the
    # title and the id so the staging path stays within Windows' 260-char MAX_PATH limit.
    from vidgrab.core.model import Settings

    tmpl = Settings().template
    long_id = render_name(tmpl, "A normal title", "x" * 200, "mp4")
    assert len(long_id.rsplit(".", 1)[0]) <= 150
    assert long_id.endswith(".mp4")

    long_title = render_name(tmpl, "T" * 300, "abc12345", "mp4")
    assert len(long_title.rsplit(".", 1)[0]) <= 150
    assert "[abc12345]" in long_title
    assert media_id("https://cdn.example.com/media/real.mp4?x=1") == "real"
    assert len(media_id("https://cdn.example.com/")) == 10


PLAYER_LIST = """<html><head><title>Bus girl</title>
<script type="application/ld+json">{"@type":"VideoObject","name":"Bus girl","contentUrl":"https://site.example/videofile/-1_2.mp4","duration":"PT12M"}</script>
</head><body>
<div class="i_img" data-trailer_url="https://cdn.example/videos/-9/8/tr_240p.mp4?secure=a"></div>
<div class="i_img" data-trailer_url="https://cdn.example/videos/-7/6/tr_240p.mp4?secure=b"></div>
<script>w.playlist = {"image":"https://cdn.example/videos/-1/2/preview_800.jpg","sources":[{"file":"https://cdn.example/videos/-1/2/vid_1080p.mp4?secure=x","label":"1080","type":"mp4"},{"file":"https://cdn.example/videos/-1/2/vid_240p.mp4?secure=z","label":"240","type":"mp4"},{"file":"https://cdn.example/videos/-1/2/vid_480p.mp4?secure=y","label":"480","type":"mp4","default":true}]};</script>
</body></html>"""


def test_player_source_list_labels_give_heights_and_outrank_trailers():
    """A page whose JSON-LD contentUrl is a dead file, whose player's w.playlist lists the real variants with a label
    per height, and which is full of related-video trailers."""
    page = CD.parse(PLAYER_LIST, "https://site.example/watch/-1_2")
    by = {c.url: c for c in page.candidates}
    v1080 = by["https://cdn.example/videos/-1/2/vid_1080p.mp4?secure=x"]
    assert v1080.height == 1080 and "playlist" in v1080.sources and v1080.kind == "mp4"
    assert by["https://cdn.example/videos/-1/2/vid_480p.mp4?secure=y"].height == 480
    kept, _ = adfilter.filter_candidates(page.candidates)
    urls = [c.url for c in rank.rank(kept, page, 30)]
    # the advertised file first (it is probed and rejected with HTTP 404 at download time), then the player's own
    # variants largest first (not in page or URL order), and the trailers of other videos last
    assert urls[0] == "https://site.example/videofile/-1_2.mp4"
    assert [u.rsplit("/", 1)[-1][:9] for u in urls[1:4]] == ["vid_1080p", "vid_480p.", "vid_240p."]
    assert all("tr_240p" in u for u in urls[4:]) and len(urls) == 6
