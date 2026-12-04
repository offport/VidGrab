"""The built-in web server: sign-in, sessions, the brute-force brake, Range streaming, no paths,
the grid's rows (sections, chips, progress), trick-play strips and the notes."""
from __future__ import annotations

import http.client
import json
import shutil
import ssl
import subprocess
from pathlib import Path
from urllib.parse import urlencode

import pytest

from vidgrab.core import auth, strips
from vidgrab.core.model import DONE, QUEUED, RUNNING, Item
from vidgrab.serve import catalog as cat
from vidgrab.serve import notes as notes_file
from vidgrab.serve import server as S

ROOT = Path(__file__).resolve().parents[1]
WEB, FONTS = ROOT / "assets" / "web", ROOT / "assets" / "fonts"


# ---------------------------------------------------------------- core/auth
def test_password_hash_roundtrip_and_malformed():
    h = auth.hash_password("correct horse", iterations=1000)
    assert h.startswith("pbkdf2_sha256$1000$") and auth.verify_password("correct horse", h)
    assert not auth.verify_password("Correct horse", h) and not auth.verify_password("", h)
    assert auth.hash_password("x", 1000) != auth.hash_password("x", 1000)  # fresh salt every time
    for bad in ("", "nonsense", "md5$1$a$b", "pbkdf2_sha256$x$a$b", None):
        assert not auth.verify_password("x", bad)
    assert auth.password_problem("short") and not auth.password_problem("long enough")


def test_sessions_expire_and_revoke():
    st = auth.SessionStore(ttl_s=100)
    tok = st.issue("alice", "100.1.2.3", now=1000)
    assert st.check(tok, now=1050).user == "alice"
    assert st.check(tok, now=1140) is not None            # last_seen moved to 1050; still inside 100 s
    assert st.check(tok, now=1300) is None and st.check(tok, now=1301) is None   # expired, and gone
    tok2 = st.issue("alice", "ip", now=0)
    assert len(st.active(now=1)) == 1
    st.revoke(tok2)
    assert st.check(tok2, now=1) is None and st.check(None) is None and st.check("made-up") is None


def test_login_guard_locks_after_max_fails_and_doubles():
    g = auth.LoginGuard(max_fails=3, lock_s=10)
    assert g.failed("ip", now=0) == 0 and g.failed("ip", now=0) == 0
    assert g.failed("ip", now=0) == 10 and g.wait_s("ip", now=5) == 5 and g.wait_s("ip", now=11) == 0
    assert g.wait_s("other", now=5) == 0                  # per client
    for _ in range(2):
        g.failed("ip", now=20)
    assert g.failed("ip", now=20) == 20                   # the second round waits twice as long
    g.succeeded("ip")
    assert g.wait_s("ip", now=20) == 0


# ---------------------------------------------------------------- catalog
def test_catalog_rows_carry_the_grid_facts_and_never_the_path(tmp_path: Path):
    done = Item(url="https://tube.example/v/1", title="Great", original_url="https://www.tube.example/v/1")
    done.status, done.file, done.size_bytes, done.duration_s = DONE, str(tmp_path / "g.mp4"), 10, 61.5
    done.resolution, done.finished, done.favorite = "1920x1080", "2026-10-20T13:00:00", True
    queued = Item(url="https://tube.example/v/2", title="Waiting")
    running = Item(url="https://clips.example/v/3", title="Coming")
    running.status, running.percent, running.speed, running.size_bytes = RUNNING, 42.0, 1e6, 5_000_000
    failed = Item(url="https://tube.example/v/4")
    failed.status, failed.reason, failed.file = "Failed", "boom", str(tmp_path / "f.mp4")
    rows = cat.snapshot([done, queued, running, failed])
    assert [r.id for r in rows] == [done.id, queued.id, running.id, failed.id]       # queue order, every row
    assert [r.section for r in rows] == ["Done", "Queued", "Downloading", "Needs attention"]
    assert [r.playable for r in rows] == [True, False, False, False]
    j = rows[0].to_json()
    assert j["title"] == "Great" and j["site"] == "tube.example" and j["favorite"] and j["mime"] == "video/mp4"
    assert j["chip"] == {"text": "DONE", "state": "done", "icon": "check"} and j["quality"] == "1080p"
    assert j["link"] == "https://www.tube.example/v/1" and "great" in j["search"] and "g.mp4" in j["search"]
    assert "path" not in j and str(tmp_path) not in json.dumps([r.to_json() for r in rows])
    assert rows[2].to_json()["chip"]["state"] == "downloading" and rows[2].to_json()["percent"] == 42.0
    assert rows[2].to_json()["order"] == 2
    assert rows[3].to_json()["chip"] == {"text": "FAILED", "state": "failed", "icon": "alert"}
    assert cat.snapshot([done, queued], everything=False) == [rows[0]]        # the play-only view
    c = cat.Catalog(rows, {"frames_progress": [3, 9]})
    assert c.by_id(done.id) is rows[0] and c.by_id(999) is None and len(c) == 4 and c.meta() == {"frames_progress": [3, 9]}
    c.set(rows[:1], thumbs={queued.id: b"\xff\xd8x"})
    assert len(c) == 1 and c.thumb(queued.id) == b"\xff\xd8x" and c.meta() == {"frames_progress": [3, 9]}


# ---------------------------------------------------------------- server
class Client:
    """A tiny HTTP/1.1 client that keeps the session cookie (urllib would follow redirects and hide status codes)."""

    def __init__(self, host: str, port: int):
        self.host, self.port, self.cookie = host, port, ""

    def req(self, method: str, path: str, body: str | bytes | None = None, headers: dict | None = None):
        c = http.client.HTTPConnection(self.host, self.port, timeout=10)
        h = {"Accept": "text/html"}
        if self.cookie:
            h["Cookie"] = self.cookie
        if body is not None:
            h["Content-Type"] = "application/x-www-form-urlencoded"
            h["Origin"] = f"http://{self.host}:{self.port}"
        h.update(headers or {})
        data = body.encode() if isinstance(body, str) else body
        c.request(method, path, body=data, headers=h)
        r = c.getresponse()
        out = r.read()
        sc = r.getheader("Set-Cookie")
        if sc:
            self.cookie = sc.split(";")[0]
        c.close()
        return r.status, dict((k.lower(), v) for k, v in r.getheaders()), out

    def login(self, user: str, pw: str):
        return self.req("POST", "/login", urlencode({"user": user, "password": pw}))

    def post_json(self, path: str, obj):
        return self.req("POST", path, json.dumps(obj).encode(), {"Content-Type": "application/json"})


def _rows(tmp_path: Path, payload: bytes):
    video = tmp_path / "Clip [id1].mp4"
    video.write_bytes(payload)
    (tmp_path / "Clip [id1]-poster.jpg").write_bytes(b"\xff\xd8\xff poster")
    nopic = tmp_path / "Other [id2].webm"
    nopic.write_bytes(b"webm" * 10)
    return [cat.Row(1, "Clip", "tube.example", str(video), len(payload), 20.0, "640x360", "2026-10-20T10:00:00", True,
                    quality="360p", order=0),
            cat.Row(2, "Other", "clips.example", str(nopic), 40, 5.0, "", "2026-10-21T10:00:00", False, order=1),
            cat.Row(3, "Waiting", "tube.example", "", 0, 0.0, "", "", False, status=QUEUED, section="Queued",
                    chip=("QUEUED", "queued", "clock"), percent=0.0, order=2)]


@pytest.fixture
def served(tmp_path: Path):
    payload = bytes(range(256)) * 40          # 10240 bytes with a known pattern
    rows = _rows(tmp_path, payload)
    cfg = S.ServeConfig(web_dir=WEB, fonts_dir=FONTS, user="alice", password_hash=auth.hash_password("pw-secret", 1000),
                        port=0, host="127.0.0.1", cache_dir=None, ffmpeg=None,
                        notes_path=tmp_path / "notes.txt")
    events: list[tuple[str, str]] = []
    srv = S.VidGrabServer(cfg, cat.Catalog(rows, {}), lambda k, t: events.append((k, t)))
    srv.state.catalog.set(rows, thumbs={3: b"\x89PNG\r\n\x1a\nfake"})
    url = srv.start()
    assert url == f"http://127.0.0.1:{srv.port}" and srv.running
    try:
        yield srv, Client("127.0.0.1", srv.port), events, payload
    finally:
        srv.stop()
        assert not srv.running


def test_everything_needs_a_sign_in(served):
    srv, c, events, _ = served
    st, h, _ = c.req("GET", "/")
    assert st == 302 and h["location"] == "/login"
    for p in ("/api/videos", "/video/1", "/poster/1", "/api/notes", "/api/strip/1", "/strip/1"):
        assert c.req("GET", p)[0] == 401, p
    assert c.post_json("/api/notes", {"text": "x"})[0] == 401
    st, _, body = c.req("GET", "/login")
    assert st == 200 and b"Sign in" in body and b"name=\"password\"" in body
    # the page's own files are public, but only by exact name inside assets/web and assets/fonts
    assert c.req("GET", "/static/app.css")[0] == 200 and c.req("GET", "/static/fonts/Inter.ttf")[0] == 200
    assert c.req("GET", "/static/tv.js")[0] == 200            # the TV script: needed by the sign-in page too
    assert c.req("GET", "/static/../../pyproject.toml")[0] == 404 and c.req("GET", "/static/index.html")[0] == 404
    assert c.req("GET", "/static/..%2F..%2Fpyproject.toml")[0] == 404 and c.req("GET", "/manifest.webmanifest")[0] == 200
    # wrong password, cross-site post, then the real thing
    assert c.login("alice", "wrong")[0] == 401 and not c.cookie
    st, _, _ = c.req("POST", "/login", urlencode({"user": "alice", "password": "pw-secret"}),
                     {"Origin": "http://evil.example"})
    assert st == 403 and not c.cookie
    st, h, _ = c.login("alice", "pw-secret")
    assert st == 303 and h["location"] == "/" and c.cookie.startswith("vg_session=")
    assert "HttpOnly" in h["set-cookie"] and "SameSite=Strict" in h["set-cookie"]
    kinds = [k for k, _ in events if k != "access"]          # access lines are interleaved; only sign-ins matter
    assert ("fail", "Wrong sign-in from 127.0.0.1 (user 'alice')") in events and kinds == ["fail", "login"]
    st, h, body = c.req("GET", "/")
    assert st == 200 and b'id="player"' in body and b"nodownload" in body and "default-src 'self'" in h["content-security-policy"]
    assert c.req("GET", "/login")[0] == 303          # already signed in: straight to the app
    st, _, body = c.req("GET", "/api/videos")
    d = json.loads(body)
    assert st == 200 and d["user"] == "alice" and [r["id"] for r in d["rows"]] == [1, 2, 3]   # queue order
    assert d["active"] and "sites" not in d and d["notes"] and "blur" not in d   # no website filter; the blur is the phone's
    assert [r["section"] for r in d["rows"]] == ["Done", "Done", "Queued"] and d["rows"][2]["playable"] is False
    assert [r["picture"] for r in d["rows"]] == [True, True, True]   # the queued row has a pushed thumbnail
    assert "path" not in d["rows"][0] and str(Path(srv.state.catalog.by_id(1).path).parent) not in body.decode()
    assert json.loads(c.req("GET", "/api/me")[2]) == {"user": "alice", "viewers": 1}
    assert srv.viewers() == 1
    # sign out: the cookie is gone and the API shuts again
    st, h, _ = c.req("POST", "/logout", "")
    assert st == 303 and "Max-Age=0" in h["set-cookie"]
    assert c.req("GET", "/api/videos")[0] == 401


def test_video_streams_whole_and_by_range(served):
    srv, c, _, payload = served
    c.login("alice", "pw-secret")
    st, h, body = c.req("GET", "/video/1")
    assert st == 200 and body == payload and h["content-type"] == "video/mp4" and h["accept-ranges"] == "bytes"
    assert h["content-disposition"] == "inline" and h["content-length"] == str(len(payload))
    st, h, body = c.req("HEAD", "/video/1")
    assert st == 200 and body == b"" and h["content-length"] == str(len(payload))
    st, h, body = c.req("GET", "/video/1", headers={"Range": "bytes=0-1"})      # what an iPhone asks first
    assert st == 206 and body == payload[:2] and h["content-range"] == f"bytes 0-1/{len(payload)}"
    st, h, body = c.req("GET", "/video/1", headers={"Range": "bytes=1000-"})    # a seek
    assert st == 206 and body == payload[1000:] and h["content-range"] == f"bytes 1000-{len(payload) - 1}/{len(payload)}"
    st, _, body = c.req("GET", "/video/1", headers={"Range": "bytes=10-19"})
    assert st == 206 and body == payload[10:20]
    st, _, body = c.req("GET", "/video/1", headers={"Range": "bytes=-100"})     # the last 100 bytes (the moov atom)
    assert st == 206 and body == payload[-100:]
    st, _, body = c.req("GET", "/video/1", headers={"Range": f"bytes=0-{len(payload) + 500}"})  # clipped to the end
    assert st == 206 and body == payload
    for bad in ("bytes=99999999-", "bytes=-0", "bytes=5-2", "bytes=", "items=0-1"):
        st, h, _ = c.req("GET", "/video/1", headers={"Range": bad})
        assert st == 416 and h["content-range"] == f"bytes */{len(payload)}", bad
    assert c.req("GET", "/video/2")[1]["content-type"] == "video/webm"
    assert c.req("GET", "/video/3")[0] == 404                 # queued: nothing to stream yet
    assert c.req("GET", "/video/999")[0] == 404 and c.req("GET", "/video/abc")[0] == 404
    # posters: the sidecar is served; no sidecar and no ffmpeg is a clean 404; a queued row shows the pushed thumbnail
    st, h, body = c.req("GET", "/poster/1")
    assert st == 200 and h["content-type"] == "image/jpeg" and body.startswith(b"\xff\xd8")
    assert c.req("GET", "/poster/2")[0] == 404
    st, h, body = c.req("GET", "/poster/3")
    assert st == 200 and h["content-type"] == "image/png" and body.endswith(b"fake")
    # pictures and the page's files are revalidated, never served stale: ETag + 304
    for p in ("/poster/1", "/poster/3", "/static/app.js", "/static/fonts/Inter.ttf"):
        st, h, body = c.req("GET", p)
        assert st == 200 and h["cache-control"] == "private, no-cache" and h["etag"], p
        st, h2, body2 = c.req("GET", p, headers={"If-None-Match": h["etag"]})
        assert st == 304 and body2 == b"" and h2["etag"] == h["etag"], p
        assert c.req("GET", p, headers={"If-None-Match": '"stale"'})[0] == 200
    assert c.req("GET", "/api/strip/1")[0] == 404 and c.req("GET", "/strip/1")[0] == 404   # no ffmpeg here
    # the file vanished after the snapshot: a 404, not a crash
    Path(srv.state.catalog.by_id(2).path).unlink()
    assert c.req("GET", "/video/2")[0] == 404


def test_refused_post_leaves_the_keep_alive_connection_clean(served):
    """A cross-site POST is refused before sign-in; its body must still be consumed, or the next request on the
    same connection would start with 'user=...' (seen as a 501 on Android Chrome)."""
    srv, _, _, _ = served
    c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
    body = urlencode({"user": "alice", "password": "pw-secret"}).encode()
    c.request("POST", "/login", body=body, headers={"Origin": "http://evil.example",
                                                     "Content-Type": "application/x-www-form-urlencoded"})
    r = c.getresponse()
    assert r.status == 403 and r.read()
    c.request("GET", "/login", headers={"Accept": "text/html"})   # same socket
    r = c.getresponse()
    assert r.status == 200 and b"Sign in" in r.read()
    c.close()


def test_catalog_can_change_while_serving(served):
    srv, c, _, _ = served
    c.login("alice", "pw-secret")
    assert json.loads(c.req("GET", "/api/videos")[2])["count"] == 3
    srv.state.catalog.set([], {"blur": True})   # a stray desktop fact never reaches the page
    d = json.loads(c.req("GET", "/api/videos")[2])
    assert d["count"] == 0 and "blur" not in d and d["active"] is False and c.req("GET", "/video/1")[0] == 404
    assert d["scan"] is None and "vault" not in d
    # the PC reading its library: the page gets [checked, total] for its loading ring
    srv.state.catalog.set([], {"library_scan": [3, 9]})
    d = json.loads(c.req("GET", "/api/videos")[2])
    assert d["scan"] == [3, 9]
    srv.state.catalog.set([], {"library_scan": None})
    assert json.loads(c.req("GET", "/api/videos")[2])["scan"] is None


def test_notes_roundtrip_conflict_and_limits(served, tmp_path: Path):
    srv, c, events, _ = served
    c.login("alice", "pw-secret")
    st, _, body = c.req("GET", "/api/notes")
    d = json.loads(body)
    assert st == 200 and d == {"text": "", "mtime": 0.0, "name": "notes.txt"}     # no file yet
    st, _, body = c.post_json("/api/notes", {"text": "buy milk\nhttps://a.example/v/1", "mtime": 0.0})
    d = json.loads(body)
    assert st == 200 and d["ok"] and d["mtime"] > 0
    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == "buy milk\nhttps://a.example/v/1"
    assert ("notes", "Notes saved from 127.0.0.1") in events
    mtime = d["mtime"]
    # the desktop edits the file meanwhile: a save based on the old mtime is refused with the current text
    (tmp_path / "notes.txt").write_text("edited on the PC", encoding="utf-8")
    import os
    os.utime(tmp_path / "notes.txt", (mtime + 10, mtime + 10))
    st, _, body = c.post_json("/api/notes", {"text": "phone text", "mtime": mtime})
    d = json.loads(body)
    assert st == 409 and d["text"] == "edited on the PC" and d["mtime"] == mtime + 10
    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == "edited on the PC"
    # saving with the fresh mtime (or without one: a knowing overwrite) works
    assert c.post_json("/api/notes", {"text": "phone text", "mtime": d["mtime"]})[0] == 200
    assert c.post_json("/api/notes", {"text": "overwrite", "mtime": None})[0] == 200
    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == "overwrite"
    assert json.loads(c.req("GET", "/api/notes")[2])["text"] == "overwrite"
    # garbage and oversize bodies are refused, and an unchanged save writes nothing
    assert c.req("POST", "/api/notes", b"not json", {"Content-Type": "application/json"})[0] == 400
    big = {"text": "x" * (notes_file.MAX_BYTES + 1), "mtime": None}
    assert c.post_json("/api/notes", big)[0] == 413
    before = (tmp_path / "notes.txt").stat().st_mtime_ns
    assert c.post_json("/api/notes", {"text": "overwrite", "mtime": None})[0] == 200
    assert (tmp_path / "notes.txt").stat().st_mtime_ns == before
    # a POST that is not the notes nor a sign-in is a 404, and a cross-site one a 403
    assert c.post_json("/api/other", {})[0] == 404
    assert c.req("POST", "/api/notes", b"{}", {"Content-Type": "application/json", "Origin": "http://evil.example"})[0] == 403


def test_canvas_frames_api_ties_frames_to_rows_without_paths(served, tmp_path: Path):
    srv, c, _, _ = served
    c.login("alice", "pw-secret")
    srv.cfg.library_root = None
    assert json.loads(c.req("GET", "/api/frames")[2])["error"].startswith("The library folder")
    srv.cfg.library_root = tmp_path
    d = json.loads(c.req("GET", "/api/frames")[2])
    assert d["frames"] == [] and "Generate Canvas frames" in d["error"] and d["progress"] is None
    fdir = tmp_path / ".vidgrab-frames"
    fdir.mkdir()
    (fdir / "Clip_00001_00.jpg").write_bytes(b"\xff\xd8\xff frame")
    (fdir / "Clip_00001_01.jpg").write_bytes(b"\xff\xd8\xff frame2")
    (tmp_path / "frames.json").write_text(json.dumps([
        {"videoFile": "Clip [id1].mp4", "frameFile": ".vidgrab-frames/Clip_00001_00.jpg", "timestamp": "0:05",
         "title": "Clip", "genre": "Test", "duration": 20, "site": "tube.example"},
        {"videoFile": "Clip [id1].mp4", "frameFile": ".vidgrab-frames/Clip_00001_01.jpg", "timestamp": "0:15",
         "title": "Clip", "genre": "", "duration": 20, "site": "tube.example"},
        {"videoFile": "gone/Missing.mp4", "frameFile": ".vidgrab-frames/missing.jpg", "timestamp": "0:01", "title": "Missing"},
        {"videoFile": "x.mp4", "frameFile": "../../etc/passwd"}, "junk", {"noFrame": True}]), encoding="utf-8")
    srv.state.catalog.set(srv.state.catalog.get(), {"frames_progress": [3, 9]})
    d = json.loads(c.req("GET", "/api/frames")[2])
    assert d["error"] == "" and d["progress"] == [3, 9] and len(d["frames"]) == 3
    f0, f1, f2 = d["frames"]
    assert f0["rowId"] == 1 and f1["rowId"] == 1 and f2["rowId"] is None       # tied to the queue row by id
    assert f0["frame"] == "Clip_00001_00.jpg" and f0["ts"] == "0:05" and f0["title"] == "Clip" and f0["genre"] == "Test"
    assert "clip [id1].mp4" in f0["search"] and "test" in f0["search"]
    body = c.req("GET", "/api/frames")[2].decode()
    assert "videoFile" not in body and "frameFile" not in body and str(tmp_path) not in body
    st, h, body = c.req("GET", "/frame/Clip_00001_00.jpg")
    assert st == 200 and h["content-type"] == "image/jpeg" and body.endswith(b"frame") and h["etag"]
    assert c.req("GET", "/frame/Clip_00001_00.jpg", headers={"If-None-Match": h["etag"]})[0] == 304
    assert c.req("GET", "/frame/missing.jpg")[0] == 404 and c.req("GET", "/frame/..%2Fnotes.txt")[0] == 404
    assert c.req("GET", "/frame/../frames.json")[0] == 404 and c.req("GET", "/frame/frames.json")[0] == 404
    c.req("POST", "/logout", "")
    assert c.req("GET", "/api/frames")[0] == 401 and c.req("GET", "/frame/Clip_00001_00.jpg")[0] == 401


def test_notes_module_atomic_and_conflict(tmp_path: Path):
    p = tmp_path / "n" / "notes.txt"
    assert notes_file.read(p) == ("", 0.0)
    ok, text, m1 = notes_file.write(p, "one", None)
    assert ok and text == "one" and p.read_text() == "one" and not p.with_name("notes.txt.tmp").exists()
    ok, text, m2 = notes_file.write(p, "two", m1 - 5)       # stale base: refused, nothing written
    assert not ok and text == "one" and m2 == m1
    ok, text, m3 = notes_file.write(p, "two", m1)
    assert ok and text == "two" and m3 >= m1


def test_brute_force_brake(served):
    srv, c, events, _ = served
    srv.state.guard = auth.LoginGuard(max_fails=3, lock_s=30)
    assert [c.login("alice", f"bad{i}")[0] for i in range(3)] == [401, 401, 429]
    st, _, body = c.login("alice", "pw-secret")           # even the right password waits now
    assert st == 429 and b"Try again in" in body and not c.cookie
    assert any(k == "locked" for k, _ in events)
    srv.state.guard.succeeded("127.0.0.1")
    assert c.login("alice", "pw-secret")[0] == 303


def test_bind_choice():
    assert S.bind_address(S.ServeConfig(WEB, FONTS)) == "0.0.0.0"
    assert S.bind_address(S.ServeConfig(WEB, FONTS, host="127.0.0.1")) == "127.0.0.1"
    assert S.bind_address(S.ServeConfig(WEB, FONTS, network="local")) == "127.0.0.1"
    assert not hasattr(S.ServeConfig(WEB, FONTS), "tailscale_only")


def test_unconfigured_server_refuses_every_sign_in(tmp_path: Path):
    cfg = S.ServeConfig(web_dir=WEB, fonts_dir=FONTS, user="", password_hash="", port=0,
                        host="127.0.0.1")
    srv = S.VidGrabServer(cfg, cat.Catalog([]))
    srv.start()
    try:
        c = Client("127.0.0.1", srv.port)
        st, _, body = c.login("", "")
        assert st == 503 and b"not set up" in body and not c.cookie
    finally:
        srv.stop()


def test_port_in_use_is_a_plain_error(tmp_path: Path):
    cfg = S.ServeConfig(web_dir=WEB, fonts_dir=FONTS, port=0, host="127.0.0.1")
    a = S.VidGrabServer(cfg, cat.Catalog([]))
    a.start()
    try:
        b = S.VidGrabServer(S.ServeConfig(WEB, FONTS, port=a.port, host="127.0.0.1"), cat.Catalog([]))
        with pytest.raises(OSError, match=f"Port {a.port} is already in use"):
            b.start()
        assert not b.running
    finally:
        a.stop()


FFMPEG = ROOT / "bin" / "ffmpeg.exe"
OPENSSL = next((Path(p) for p in (shutil.which("openssl") or "", r"C:\Program Files\Git\usr\bin\openssl.exe")
                if p and Path(p).is_file()), None)


@pytest.mark.skipif(OPENSSL is None, reason="needs openssl to mint a test certificate")
def test_https_with_a_certificate_and_a_secure_cookie(tmp_path: Path):
    cert, key = tmp_path / "t.crt", tmp_path / "t.key"
    subprocess.run([str(OPENSSL), "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out", str(cert),
                    "-days", "2", "-subj", "/CN=vidgrab.test", "-addext", "subjectAltName=DNS:vidgrab.test"],
                   check=True, capture_output=True, timeout=120)
    events: list[tuple[str, str]] = []
    cfg = S.ServeConfig(web_dir=WEB, fonts_dir=FONTS, user="alice", password_hash=auth.hash_password("pw", 1000),
                        port=0, host="127.0.0.1", certfile=cert, keyfile=key, dns_name="vidgrab.test")
    srv = S.VidGrabServer(cfg, cat.Catalog([]), lambda k, t: events.append((k, t)))
    url = srv.start()
    try:
        assert srv.tls and url == f"https://vidgrab.test:{srv.port}"
        ctx = ssl.create_default_context(cafile=str(cert))
        ctx.check_hostname = False            # we connect by loopback address; the chain is still verified
        c = http.client.HTTPSConnection("127.0.0.1", srv.port, context=ctx, timeout=10)
        c.request("GET", "/login", headers={"Accept": "text/html"})
        r = c.getresponse()
        assert r.status == 200 and b"Sign in" in r.read() and r.version == 11
        c.request("POST", "/login", body=urlencode({"user": "alice", "password": "pw"}).encode(),
                  headers={"Content-Type": "application/x-www-form-urlencoded", "Origin": f"https://127.0.0.1:{srv.port}"})   # a browser's Origin host matches its Host header
        r = c.getresponse()
        r.read()
        assert r.status == 303 and "; Secure" in r.getheader("Set-Cookie")
        c.close()
        # plain http on the https port: that client fails, the server shrugs and keeps serving
        p = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        with pytest.raises((ConnectionError, http.client.HTTPException, OSError)):
            p.request("GET", "/login")
            p.getresponse()
        p.close()
        c = http.client.HTTPSConnection("127.0.0.1", srv.port, context=ctx, timeout=10)
        c.request("GET", "/login", headers={"Accept": "text/html"})
        assert c.getresponse().status == 200
        c.close()
        assert any(k == "tls" for k, _ in events)
    finally:
        srv.stop()
        assert not srv.tls


@pytest.mark.skipif(not FFMPEG.is_file(), reason="needs the bundled ffmpeg in ./bin")
def test_strip_is_built_once_and_served(tmp_path: Path):
    """A real sprite sheet from a real clip: the plan matches core/strips, the sheet is cached, the API describes it."""
    import subprocess
    clip = tmp_path / "clip.mp4"
    subprocess.run([str(FFMPEG), "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=160x90:rate=10", "-t", "7",
                    "-pix_fmt", "yuv420p", str(clip)], check=True, timeout=60)
    row = cat.Row(7, "Clip", "x", str(clip), clip.stat().st_size, 7.0, "160x90", "", False, quality="90p")
    strips_dir = tmp_path / "strips"
    cfg = S.ServeConfig(web_dir=WEB, fonts_dir=FONTS, user="alice", password_hash=auth.hash_password("pw", 1000),
                        port=0, host="127.0.0.1", strips_dir=strips_dir, ffmpeg=FFMPEG)
    srv = S.VidGrabServer(cfg, cat.Catalog([row]))
    srv.start()
    try:
        c = Client("127.0.0.1", srv.port)
        c.login("alice", "pw")
        st, _, body = c.req("GET", "/api/strip/7")
        d = json.loads(body)
        p = strips.plan(7.0)
        assert st == 200 and d["url"] == "/strip/7" and d["count"] == p.count == 4 and d["cols"] == 10 and d["rows"] == 1
        assert d["w"] == strips.THUMB_W and d["h"] == strips.THUMB_H and d["interval"] == pytest.approx(1.75)
        sheets = list(strips_dir.glob("*.jpg"))
        assert len(sheets) == 1 and sheets[0].name == strips.strip_name(str(clip))
        st, h, body = c.req("GET", "/strip/7")
        assert st == 200 and h["content-type"] == "image/jpeg" and body[:2] == b"\xff\xd8"
        stamp = sheets[0].stat().st_mtime_ns
        assert c.req("GET", "/api/strip/7")[0] == 200 and sheets[0].stat().st_mtime_ns == stamp   # cached, not rebuilt
        # a poster frame is extracted the same way when there is no sidecar
        srv.cfg.cache_dir = tmp_path / "posters"
        st, h, body = c.req("GET", "/poster/7")
        assert st == 200 and h["content-type"] == "image/jpeg" and body[:2] == b"\xff\xd8"
    finally:
        srv.stop()
        shutil.rmtree(strips_dir, ignore_errors=True)


# ---------------------------------------------------------------- where the videos are (serve/library.py)
class FakeBridge:
    """Stands in for ui/remote.RemoteLibrary: records what the phone asked and answers like the app would."""

    def __init__(self, folder: Path, refuse: str = ""):
        self.folder, self.refuse = folder, refuse
        self.asked: list = []

    def state(self):
        return {"chosen": self.folder.is_dir(), "folder": str(self.folder), "exists": self.folder.is_dir()}

    def set_folder(self, path):
        self.asked.append(("folder", path))
        return self.refuse


def test_library_sheet_is_off_without_a_bridge(served):
    srv, c, _, _ = served
    assert c.req("GET", "/api/library")[0] == 401 and c.req("GET", "/api/browse?path=")[0] == 401
    assert c.post_json("/api/library/folder", {"path": "C:\\"})[0] == 401
    c.login("alice", "pw-secret")
    assert json.loads(c.req("GET", "/api/library")[2]) == {"available": False}   # the terminal runner: no sheet
    assert c.req("GET", "/api/browse?path=")[0] == 404
    st, _, body = c.post_json("/api/library/folder", {"path": "C:\\"})
    assert st == 404 and "terminal" in json.loads(body)["error"]
    # what the page no longer has: no vault and no drive list, whoever asks
    assert c.req("GET", "/api/devices")[0] == 404
    assert c.post_json("/api/vault/mount", {"password": "x"})[0] == 404
    assert c.post_json("/api/vault/unmount", {})[0] == 404


def test_library_state_browse_and_the_changes_reach_the_app(served, tmp_path: Path):
    srv, c, events, _ = served
    bridge = FakeBridge(tmp_path)
    srv.state.library = bridge
    c.login("alice", "pw-secret")
    d = json.loads(c.req("GET", "/api/library")[2])
    assert d == {"available": True, "chosen": True, "folder": str(tmp_path), "exists": True, "videos": 2}
    # browsing: the drives at the top, a folder's sub-folders (hidden ones left out), never its files
    top = json.loads(c.req("GET", "/api/browse?path=")[2])
    assert top["path"] == "" and top["parent"] is None and top["dirs"] and all(x["kind"] == "drive" for x in top["dirs"])
    (tmp_path / "b-folder").mkdir()
    (tmp_path / "a-folder").mkdir()
    (tmp_path / ".hidden").mkdir()
    (tmp_path / "aa.txt").write_bytes(b"y")
    from urllib.parse import quote
    d = json.loads(c.req("GET", "/api/browse?path=" + quote(str(tmp_path)))[2])
    assert [x["name"] for x in d["dirs"]] == ["a-folder", "b-folder"] and "files" not in d and d["parent"] == str(tmp_path.parent)
    assert d["dirs"][0]["path"] == str(tmp_path / "a-folder") and d["dirs"][0]["kind"] == "folder"
    d = json.loads(c.req("GET", "/api/browse?path=" + quote(str(tmp_path)) + "&files=1")[2])
    assert "files" not in d and "aa.txt" not in json.dumps(d)          # a file's name never leaves the PC this way
    assert "error" in json.loads(c.req("GET", "/api/browse?path=" + quote(str(tmp_path / "nope")))[2])
    assert "drive letter" in json.loads(c.req("GET", "/api/browse?path=relative")[2])["error"]
    # the change: handed to the app as asked
    st, _, body = c.post_json("/api/library/folder", {"path": str(tmp_path)})
    assert st == 200 and json.loads(body) == {"ok": True} and bridge.asked[-1] == ("folder", str(tmp_path))
    assert [k for k, _ in events if k == "library"] == ["library"]
    # refused by the app: a 400 with the reason; junk: a 400
    bridge.refuse = "Not a folder on this PC."
    st, _, body = c.post_json("/api/library/folder", {"path": "Q:\\nope"})
    assert st == 400 and json.loads(body) == {"ok": False, "error": "Not a folder on this PC."}
    assert c.req("POST", "/api/library/folder", b"not json", {"Content-Type": "application/json"})[0] == 400
    # cross-site posts are refused before the bridge hears of them
    n = len(bridge.asked)
    assert c.req("POST", "/api/library/folder", b"{}", {"Content-Type": "application/json", "Origin": "http://evil.example"})[0] == 403
    assert len(bridge.asked) == n


def test_remote_library_checks_on_the_server_thread_then_queues_to_the_gui(tmp_path: Path):
    """ui/remote.RemoteLibrary against a stand-in main window: reads answer at once, changes are checked here and
    only then handed to the GUI thread through the signal (never run here)."""
    from vidgrab.core.model import Settings
    from vidgrab.ui.remote import RemoteLibrary

    class Sig:
        def __init__(self):
            self.sent = []
            self.remote = self

        def emit(self, action, data):
            self.sent.append((action, data))

    class Win:
        def __init__(self):
            self.settings = Settings(output_root=tmp_path)
            self.sig = Sig()

    win = Win()
    rl = RemoteLibrary(win)
    assert rl.state() == {"chosen": True, "folder": str(tmp_path), "exists": True}
    win.settings.output_root = tmp_path / "gone"
    assert rl.state()["chosen"] is False and rl.state()["exists"] is False      # not there: ask the phone
    # the folder: checked here, queued there
    assert "whole path" in rl.set_folder("relative\\x") and rl.set_folder("") and "Not a folder" in rl.set_folder(str(tmp_path / "nope"))
    assert rl.set_folder(f'"{tmp_path}"') == "" and win.sig.sent == [("folder", {"path": str(tmp_path)})]
    assert not hasattr(rl, "vault_mount") and not hasattr(rl, "vault_unmount")


def test_the_page_offers_the_library_sheet_without_leaking_more():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    js = (WEB / "app.js").read_text(encoding="utf-8")
    assert 'id="lib"' in html and 'id="libbtn"' in html and 'id="picker"' in html
    for needle in ("/api/library", "/api/browse?path=", "/api/library/folder", "vg.libseen", "openLib(", "renderScan",
                   "data.scan"):
        assert needle in js, needle
    assert 'id="scan"' in html and 'id="scanfill"' in html and "ringspin" in (WEB / "app.css").read_text(encoding="utf-8")
    # no vault, no drive list, no password field in the sheet; signing out is the plain form
    for gone in ("vault", "VeraCrypt", "/api/devices", "files=1", "DECRYPTING", "askBye"):
        assert gone not in js and gone not in html, gone
    assert 'id="logoutForm"' in html and 'id="bye"' not in html
    assert 'type="password"' not in html


def test_the_page_has_no_download_affordance():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    js = (WEB / "app.js").read_text(encoding="utf-8")
    assert 'controlslist="nodownload' in html and "contextmenu" in js
    assert "<a " not in html.split("<main")[1] and " download" not in html     # no download links or attributes
    assert "playsinline" in html and "webkitEnterFullscreen" in js and "requestFullscreen" in js
    # the grid speaks the desktop's language: sections, the zoom levels (three on a phone, medium by default), the
    # filter dimensions (no website filter), the notes, the finger-scrubbed strip preview
    for needle in ('"Downloading", "Queued", "Done", "Needs attention"', "[188, 236, 300, 380]", "PHONE_LEVELS = 3",
                   "DEFAULT_ZOOM = 1", "older_week", "40_plus", "/api/strip/", "/api/notes", "sendBeacon", "showPeek",
                   "scrubTo", "touchstart", "/api/frames", "cellIndex"):
        assert needle in js, needle
    # no privacy switch: nothing is blurred and no name is masked, on the page or the desktop
    for gone in ("privbtn", "vg.blur", "vg.mask", "setPrivacy", "btoa(", "mask_names"):
        assert gone not in html and gone not in js, gone
    assert "scanPoints" not in js and "state.site" not in js and 'data-dim="site"' not in html and "WEBSITE" not in html
    peek = html.split('id="peek"')[1].split('id="toast"')[0]
    assert 'id="peekbar"' in peek and "<video" not in peek            # frames from the strip, not a stream
    assert "-webkit-touch-callout: none" in (WEB / "app.css").read_text()


def test_the_page_works_on_a_television():
    """A smart TV's browser or an Android box: tv.js decides before the page paints, the stylesheet scales with the
    root font size, the remote's arrows move the focus, and the player has its own bar instead of the browser's."""
    html = (WEB / "index.html").read_text(encoding="utf-8")
    login = (WEB / "login.html").read_text(encoding="utf-8")
    js = (WEB / "app.js").read_text(encoding="utf-8")
    tv = (WEB / "tv.js").read_text(encoding="utf-8")
    css = (WEB / "app.css").read_text(encoding="utf-8")
    for page in (html, login):                                # loaded before the stylesheet, from this server only
        assert page.index('<script src="/static/tv.js"></script>') < page.index('href="/static/app.css"')
    assert "<script>" not in html and "<script>" not in login   # the CSP allows no inline script
    assert 'id="tvbtn"' in html and 'id="tvsmaller"' in html and 'id="tvbigger"' in html and 'id="tvtoggle"' in login
    assert 'id="tvosd"' in html.split('id="stage"')[1].split("</section>")[0]      # the TV bar sits on the video
    for needle in ("Tizen", "Web0S", "Android TV", "AFT", "maxTouchPoints", "vg.tv", "vg.tvscale", "BASE_W = 960",
                   "ArrowLeft", "10009", "461", "function move(", "scrollIntoView", "window.VidTV"):
        assert needle in tv, needle
    for needle in ("window.VidTV", "TV_COLS = [6, 5, 4, 3]", "vg.tvzoom", "--tvcols", "tvSeek", "tvCommit", "tvKey(",
                   "MediaPlayPause", "MediaFastForward", "wallKey", "TV.scope =", "TV.handles =", "video.controls = false"):
        assert needle in js, needle
    assert "fetch(" not in tv and "XMLHttpRequest" not in tv     # it only looks at the browser and moves the focus
    # the stylesheet is in rem so one number scales it: no pixel lengths outside the breakpoints and the hairlines
    import re
    body = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    body = re.sub(r"@media[^{]*\{", "", body)
    stray = [m for m in re.findall(r"(?<![\w.#%])-?\d*\.?\d+px", body) if m not in ("0px", "1px", "1.5px", "16px")]
    assert not stray, stray
    assert "html.tv" in css and "font-size: 16px" in css and "repeat(var(--tvcols" in css


def test_the_phone_casts_to_a_tv_and_is_its_remote(served):
    """The Cast sheet's API: the PC finds the TVs and sends the video; the page picks one of the devices the PC found
    (by key, never an address) and drives it. Without a remote the page is told casting is off."""
    import time

    from vidgrab import cast
    from vidgrab.cast.remote import Remote

    srv, c, events, _ = served
    assert c.req("GET", "/api/cast")[0] == 401 and c.post_json("/api/cast/play", {"id": 1})[0] == 401
    c.login("alice", "pw-secret")
    assert json.loads(c.req("GET", "/api/cast")[2]) == {"available": False}
    assert c.post_json("/api/cast/search", {})[0] == 404

    calls: list = []

    class Session:
        def __init__(self):
            self.st = cast.Status(state=cast.IDLE, volume=30)

        def play(self, url, title, mime, size=0, duration=0.0, start=0.0):
            calls.append(("play", url, title, mime, start))
            self.st = cast.Status(state=cast.PLAYING, position=start, duration=duration, volume=30)

        def pause(self):
            calls.append(("pause",)); self.st.state = cast.PAUSED

        def resume(self):
            calls.append(("resume",)); self.st.state = cast.PLAYING

        def seek(self, seconds):
            calls.append(("seek", seconds)); self.st.position = seconds

        def set_volume(self, percent):
            calls.append(("volume", percent)); self.st.volume = percent

        def stop(self):
            calls.append(("stop",))

        def status(self):
            return cast.Status(**vars(self.st))

        def close(self):
            pass

    class Streamer:
        def offer(self, path, host):
            calls.append(("offer", Path(path).name, host))
            return "http://192.168.1.2:1/c/t/video.mp4"

        def stop(self):
            pass

    tv = cast.Device(cast.DLNA, "Living room TV", "192.168.1.50", model="KD-1", sinks=("video/mp4",))
    r = Remote(discover=lambda timeout: [tv], open_session=lambda dev: Session(), streamer=Streamer(), scan_step=0.05)
    srv.state.caster = r

    def state(until=lambda d: True):
        for _ in range(100):
            d = json.loads(c.req("GET", "/api/cast")[2])
            if until(d):
                return d
            time.sleep(0.05)
        raise AssertionError(f"never got there: {d}")

    try:
        assert state()["devices"] == [] and c.post_json("/api/cast/search", {})[0] == 200
        d = state(lambda d: d["devices"])
        assert d["devices"] == [{"key": tv.key, "name": "Living room TV", "kind": "dlna", "model": "KD-1",
                                 "formats": ["video/mp4"]}] and not d["active"]
        # an address is not a device; a row that is not downloaded cannot be cast
        assert c.post_json("/api/cast/play", {"id": 1, "device": "dlna:10.0.0.9:Evil"})[0] == 404
        assert c.post_json("/api/cast/play", {"id": 3, "device": tv.key})[0] == 404
        assert c.post_json("/api/cast/play", {"id": "x", "device": tv.key})[0] == 400
        assert not calls
        assert c.post_json("/api/cast/play", {"id": 1, "device": tv.key, "start": 7})[0] == 200
        d = state(lambda d: d["active"] and d["state"] == "playing")
        assert (d["device"], d["title"], d["video"], d["position"], d["duration"]) == ("Living room TV", "Clip", 1, 7.0, 20.0)
        assert calls[0] == ("offer", "Clip [id1].mp4", "192.168.1.50") and calls[1][2:] == ("Clip", "video/mp4", 7.0)
        assert any(k == "cast" and "Living room TV" in t for k, t in events)
        body = c.req("GET", "/api/cast")[2].decode()
        assert "/c/t/" not in body and "id1" not in body and "192.168.1.2" not in body   # no link, no file name

        assert c.post_json("/api/cast/control", {"action": "pause"})[0] == 200
        assert state(lambda d: d["state"] == "paused")["volume"] == 30
        assert c.post_json("/api/cast/control", {"action": "toggle"})[0] == 200
        state(lambda d: d["state"] == "playing")
        assert c.post_json("/api/cast/control", {"action": "seek", "value": 12})[0] == 200
        assert c.post_json("/api/cast/control", {"action": "nudge", "value": -10})[0] == 200
        assert c.post_json("/api/cast/control", {"action": "volume", "value": 250})[0] == 200
        assert state(lambda d: d["volume"] == 100)["position"] == 2.0
        assert c.post_json("/api/cast/control", {"action": "seek", "value": "soon"})[0] == 400
        assert c.post_json("/api/cast/control", {"action": "explode"})[0] == 400
        # fast forward: the PC keeps jumping ahead (4x = three steps' worth past each step), then lets the end play out
        assert c.post_json("/api/cast/control", {"action": "speed", "value": 3})[0] == 400
        assert c.post_json("/api/cast/control", {"action": "nudge", "value": 60})[0] == 200     # clamped to the end
        assert c.post_json("/api/cast/control", {"action": "seek", "value": 0})[0] == 200
        state(lambda d: d["position"] == 0.0)
        before = len(calls)
        assert c.post_json("/api/cast/control", {"action": "speed", "value": 4})[0] == 200
        assert state()["speed"] == 4
        state(lambda d: len([x for x in calls[before:] if x[0] == "seek"]) >= 3)
        jumps = [x[1] for x in calls[before:] if x[0] == "seek"][:3]
        assert jumps == pytest.approx([0.15, 0.30, 0.45])
        assert c.post_json("/api/cast/control", {"action": "pause"})[0] == 200          # pausing ends it
        assert state(lambda d: d["state"] == "paused")["speed"] == 1
        assert c.post_json("/api/cast/control", {"action": "resume"})[0] == 200
        assert c.post_json("/api/cast/control", {"action": "seek", "value": 16.5})[0] == 200
        state(lambda d: d["state"] == "playing" and d["position"] == 16.5)
        assert c.post_json("/api/cast/control", {"action": "speed", "value": 8})[0] == 200
        d = state(lambda d: d["speed"] == 1)                                            # 3 s from the end: back to normal
        assert d["active"] and d["position"] < 17.0
        # a start right at the end plays from the beginning
        assert c.post_json("/api/cast/play", {"id": 1, "device": tv.key, "start": 19})[0] == 200
        state(lambda d: [x for x in calls if x[0] == "play"][-1][4] == 0.0 and d["active"])
        assert c.post_json("/api/cast/control", {"action": "stop"})[0] == 200
        d = state(lambda d: not d["active"] and not d["busy"])
        assert d["note"] == "Stopped." and ("stop",) in calls
        # a page on another site cannot drive the TV
        assert c.post_json("/api/cast/control", {"action": "pause"})[0] == 200
        assert c.req("POST", "/api/cast/control", b'{"action":"stop"}', {"Origin": "http://evil.example"})[0] == 403
    finally:
        r.shutdown()
    page = c.req("GET", "/")[2].decode()
    for must in ('data-jump="-60"', 'data-jump="30"', 'data-speed="8"', 'id="castbtn"', 'id="castopen"', 'id="cast"', 'id="castpos"', 'id="castvolume"', 'id="caststop"'):
        assert must in page
    js = c.req("GET", "/static/app.js")[2].decode()
    assert "/api/cast/play" in js and "/api/cast/control" in js
