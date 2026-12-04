"""Reddit support: URL shapes, post JSON parsing on saved fixtures, the over18 cookie / host fallback / blockers,
DASH track picking, and the engine running the handler after step 1 for Reddit URLs."""
import json
from pathlib import Path

import pytest

from vidgrab.core.model import Item, Settings
from vidgrab.core.privacy import PrivateSession
from vidgrab.core.urls import needs_network, normalise, parse_list
from vidgrab.ladder import classify as C
from vidgrab.ladder import engine
from vidgrab.ladder.outcome import StepOutcome
from vidgrab.sites import reddit
from vidgrab.sniff.fetch import Fetched

FIX = json.loads((Path(__file__).parent / "fixtures" / "reddit_posts.json").read_text(encoding="utf-8"))
POST = "https://www.reddit.com/r/aww/comments/1g4l0bq"


@pytest.mark.parametrize("url", [
    "https://www.reddit.com/r/aww/comments/1g4l0bq/cute_dog_hears_walk/",
    "https://old.reddit.com/r/aww/comments/1g4l0bq/cute_dog/?share_id=abc&utm_source=share&rdt=12345",
    "https://new.reddit.com/r/aww/comments/1G4L0BQ",
    "https://np.reddit.com/r/aww/comments/1g4l0bq/",
    "https://m.reddit.com/r/aww/comments/1g4l0bq/x/k1ab2c/?context=3",
    "http://reddit.com/r/aww/comments/1g4l0bq",
])
def test_reddit_post_shapes_normalise_to_one_form(url):
    assert normalise(url) == POST
    assert not needs_network(url)
    assert reddit.post_id_of(normalise(url)) == "1g4l0bq"


def test_short_share_and_video_shapes():
    assert normalise("https://redd.it/1g4l0bq") == "https://www.reddit.com/comments/1g4l0bq"
    assert reddit.post_id_of("https://redd.it/1g4l0bq") == "1g4l0bq"
    share = "https://www.reddit.com/r/aww/s/AbCdEf123x"
    assert needs_network(share) and normalise(share) == share  # one hop resolves it to the post
    assert needs_network("https://v.redd.it/vid0001abcd")
    assert reddit.video_id_of("https://v.redd.it/vid0001abcd") == "vid0001abcd"
    assert reddit.video_id_of("https://www.reddit.com/video/vid0001abcd") == "vid0001abcd"  # what v.redd.it 302s to
    assert reddit.applies("https://v.redd.it/vid0001abcd") and reddit.applies(POST)
    assert not reddit.applies("https://www.reddit.com/r/aww/") and not reddit.applies("https://example.com/comments/1")
    items, dups, _ig = parse_list("https://old.reddit.com/r/aww/comments/1g4l0bq/x/\nhttps://www.reddit.com/r/aww/comments/1g4l0bq",
                             network=False)
    assert dups == 1 and items[0].url == POST
    assert normalise("https://example.com/v?id=1&ref=x") == "https://example.com/v?id=1"


def test_parse_post_fixtures():
    m = reddit.parse_post(FIX["video"])
    assert m.post_id == "abc123" and m.title == "Dog hears the word walk" and m.subreddit == "aww" and not m.over_18
    assert m.video and m.video.hls_url.startswith("https://v.redd.it/vid0001abcd/HLSPlaylist.m3u8")
    assert m.video.dash_url.startswith("https://v.redd.it/vid0001abcd/DASHPlaylist.mpd")
    assert m.video.fallback_url == "https://v.redd.it/vid0001abcd/DASH_720.mp4?source=fallback"
    assert m.video.has_audio is True and m.video.duration_s == 14 and m.video.height == 720
    assert m.video.base == "https://v.redd.it/vid0001abcd/"
    assert m.thumbnail == "https://b.thumbs.redditmedia.com/thumb.jpg" and not m.external_url and not m.removed

    x = reddit.parse_post(FIX["crosspost"])
    assert x.crosspost_of == "par002" and x.title == "Original cat video"
    assert x.video and x.video.fallback_url.startswith("https://v.redd.it/par0002wxyz/DASH_1080.mp4")
    assert x.video.has_audio is False

    r = reddit.parse_post(FIX["external"])
    assert r.over_18 and r.video is None and r.external_url == "https://clips.example/watch/examplegifname"

    g = reddit.parse_post(FIX["gallery"])
    assert g.video is None and not g.external_url and g.no_video_reason == "no video in post (image gallery)"

    v = reddit.parse_post(FIX["gifv"])
    assert v.external_url == "https://i.imgur.com/AbCdEf1.mp4"


class _Fake:
    """Canned responses per host; records every request's URL and headers."""

    def __init__(self, by_host: dict):
        self.by_host, self.calls = by_host, []

    def __call__(self, url, headers, timeout, proxy):
        self.calls.append((url, dict(headers)))
        host = url.split("/")[2]
        resp = self.by_host[host]
        if isinstance(resp, list):
            resp = resp.pop(0)
        return resp


def _json(status=200, data=None, url="https://www.reddit.com/comments/abc123.json?raw_json=1"):
    return Fetched(url, status, "application/json", {}, json.dumps(data if data is not None else FIX["video"]).encode())


BLOCKED = Fetched("https://www.reddit.com/comments/abc123.json", 403, "text/html", {},
                  b"<html><head><title>Blocked</title></head><body>You've been blocked by network security.</body></html>")


def test_over18_cookie_sent_and_host_fallback(monkeypatch):
    monkeypatch.setattr(reddit, "THROTTLE", reddit.Throttle(0, 2))
    monkeypatch.setattr(reddit, "BACKOFF_S", 0)
    log: list[str] = []

    fake = _Fake({"www.reddit.com": _json()})
    monkeypatch.setattr(reddit, "_get", fake)
    data, b = reddit.fetch_post("abc123", 10, None, log.append)
    assert b is None and reddit.parse_post(data).post_id == "abc123"
    url, h = fake.calls[0]
    assert url == "https://www.reddit.com/comments/abc123.json?raw_json=1"
    assert h["Cookie"] == "over18=1"                       # the age click-through, per request, in memory
    assert h["User-Agent"].startswith("VidGrab/") and "Windows" in h["User-Agent"]
    assert len(fake.calls) == 1

    # www blocked by network security -> old.reddit.com answers
    fake = _Fake({"www.reddit.com": BLOCKED, "old.reddit.com": _json(url="https://old.reddit.com/comments/abc123.json")})
    monkeypatch.setattr(reddit, "_get", fake)
    data, b = reddit.fetch_post("abc123", 10, None, log.append)
    assert b is None and data and [c[0].split("/")[2] for c in fake.calls] == ["www.reddit.com", "old.reddit.com"]
    assert all(c[1]["Cookie"] == "over18=1" for c in fake.calls)


def test_reddit_blockers(monkeypatch):
    monkeypatch.setattr(reddit, "THROTTLE", reddit.Throttle(0, 2))
    monkeypatch.setattr(reddit, "BACKOFF_S", 0)
    log: list[str] = []

    def run(by_host):
        fake = _Fake(by_host)
        monkeypatch.setattr(reddit, "_get", fake)
        return reddit.fetch_post("abc123", 10, None, log.append), fake

    login_page = Fetched("https://old.reddit.com/login/?reason=lor2&dest=x", 200, "text/html", {}, b"<html>login</html>")
    (data, b), _ = run({"www.reddit.com": BLOCKED, "old.reddit.com": login_page})
    assert data is None and b.status == C.BLOCKED_REDDIT and "network security" in b.reason

    (data, b), fake = run({"www.reddit.com": _json(403, {"reason": "private", "message": "Forbidden", "error": 403})})
    assert b.status == C.LOGIN_REDDIT and "private" in b.reason and len(fake.calls) == 1

    (data, b), _ = run({"www.reddit.com": _json(403, {"reason": "quarantined", "error": 403})})
    assert b.status == C.LOGIN_REDDIT and "quarantined" in b.reason

    (data, b), _ = run({"www.reddit.com": _json(404, {"message": "Not Found", "error": 404})})
    assert b.status == C.GONE

    r429 = Fetched("https://www.reddit.com/comments/abc123.json", 429, "application/json", {"retry-after": "0"}, b"{}")
    (data, b), fake = run({"www.reddit.com": [r429, r429]})
    assert b.status == C.RATE_LIMITED and len(fake.calls) == 2  # one back-off + retry, then the verdict
    assert any("backing off" in l for l in log)

    (data, b), _ = run({"www.reddit.com": Fetched("x", 0, error="ConnectionError: boom"),
                        "old.reddit.com": Fetched("x", 0, error="ConnectionError: boom")})
    assert b.status == C.FAILED and "could not fetch" in b.reason

    m = reddit.parse_post([{"kind": "Listing", "data": {"children": [{"kind": "t3", "data": {
        "id": "d1", "author": "[deleted]", "selftext": "[removed]", "removed_by_category": "moderator", "is_self": True}}]}}])
    assert m.removed and m.video is None


def test_dash_tracks_pick_and_audio():
    mpd = """<?xml version="1.0"?><MPD xmlns="urn:mpeg:dash:schema:mpd:2011" mediaPresentationDuration="PT14S">
    <Period><AdaptationSet contentType="video" mimeType="video/mp4">
      <Representation id="0" bandwidth="400000" width="640" height="360"><BaseURL>DASH_360.mp4</BaseURL></Representation>
      <Representation id="1" bandwidth="2400000" width="1280" height="720"><BaseURL>DASH_720.mp4</BaseURL></Representation>
      <Representation id="2" bandwidth="1200000" width="854" height="480"><BaseURL>DASH_480.mp4</BaseURL></Representation>
    </AdaptationSet><AdaptationSet contentType="audio" mimeType="audio/mp4">
      <Representation id="3" bandwidth="128000"><BaseURL>DASH_AUDIO_128.mp4</BaseURL></Representation>
    </AdaptationSet></Period></MPD>"""
    videos, audios = reddit.dash_tracks(mpd, "https://v.redd.it/vid0001abcd/DASHPlaylist.mpd?a=1")
    assert [h for h, _ in videos] == [720, 480, 360]
    assert videos[0][1] == "https://v.redd.it/vid0001abcd/DASH_720.mp4"
    assert audios == ["https://v.redd.it/vid0001abcd/DASH_AUDIO_128.mp4"]


def test_engine_runs_handler_after_step1_and_its_verdict_is_final(monkeypatch, tmp_path):
    calls: list[str] = []

    def fake_ytdlp(item, step, ctx):
        calls.append(step)
        return StepOutcome(False, C.Blocker(C.PAYWALL, "confirm your age"))  # yt-dlp on the age gate

    monkeypatch.setattr(engine, "run_ytdlp", fake_ytdlp)
    monkeypatch.setattr(engine.reddit, "handle",
                        lambda item, ctx: StepOutcome(False, C.Blocker(C.NO_VIDEO, "no video in post (image gallery)")))
    s = Settings(output_root=tmp_path / "out")
    with PrivateSession(temp_root=str(tmp_path)) as sess:
        item = Item(url=POST)
        engine.process(item, engine.Context(s, sess))
    assert item.status == C.NO_VIDEO and item.reason == "no video in post (image gallery)"
    assert calls == ["yt-dlp direct"]  # the handler's verdict is final: steps 2-4 did not run

    # a non-Reddit URL never touches the handler; a handler success finishes the item
    calls.clear()
    monkeypatch.setattr(engine.reddit, "handle", lambda item, ctx: (_ for _ in ()).throw(AssertionError("handler called")))
    monkeypatch.setattr(engine.sniff, "sniff", lambda item, ctx: StepOutcome(False, C.Blocker(C.NO_VIDEO, "nothing")))
    with PrivateSession(temp_root=str(tmp_path)) as sess:
        item = Item(url="https://example.com/watch/1")
        engine.process(item, engine.Context(s, sess))
    # a 403/paywall on step 1 now earns one impersonation retry before the generic step; pick_final prefers the paywall
    assert item.status == C.PAYWALL and calls == ["yt-dlp direct", "yt-dlp impersonate", "yt-dlp generic"]
