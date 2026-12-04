"""Casting to a TV: the one-file, one-device link (cast/stream.py), DLNA (a stand-in renderer speaking SOAP),
Chromecast (a stand-in receiver speaking Cast v2 over a socket pair), the remote that drives either, and the Cast
window offscreen. No real device and no multicast is touched."""
from __future__ import annotations

import http.client
import json
import os
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from vidgrab import cast
from vidgrab.cast import chromecast as cc
from vidgrab.cast import dlna, net, remote as remote_mod, stream
from vidgrab.cast.remote import Remote
from vidgrab.core.model import DONE, Item, Settings


# ---------------------------------------------------------------- small things
def test_times_and_mime():
    assert cast.fmt_time(3725.9) == "1:02:05" and cast.fmt_time(-3) == "0:00:00"
    assert cast.parse_time("1:02:05") == 3725 and cast.parse_time("0:00:07.500") == 7.5
    assert cast.parse_time("NOT_IMPLEMENTED") == 0 and cast.parse_time("") == 0 and cast.parse_time("1:2:3:4") == 0
    assert cast.mime_of("a/B.MP4") == "video/mp4" and cast.mime_of("x.mkv") == "video/x-matroska"
    assert cast.mime_of("noext") == "video/mp4"


def test_only_home_network_addresses_count_as_lan():
    assert net.is_lan("192.168.8.20") and net.is_lan("10.0.0.5") and net.is_lan("172.16.4.4")
    for bad in ("127.0.0.1", "8.8.8.8", "100.99.86.1", "169.254.1.1", "203.0.113.9", "172.32.0.1", "example.com", "", "::1"):
        assert not net.is_lan(bad), bad


# ---------------------------------------------------------------- the link: one file, one device
@pytest.fixture
def loop_lan(monkeypatch):
    """The tests have only the loopback: let it stand in for the home network."""
    monkeypatch.setattr(stream, "is_lan", lambda h: True)
    monkeypatch.setattr(stream, "route_to", lambda h: "127.0.0.1")


def _get(url: str, headers: dict | None = None, method: str = "GET"):
    from urllib.parse import urlsplit
    u = urlsplit(url)
    c = http.client.HTTPConnection(u.hostname, u.port, timeout=5)
    c.request(method, u.path, headers=headers or {})
    r = c.getresponse()
    body = r.read()
    c.close()
    return r.status, dict((k.lower(), v) for k, v in r.getheaders()), body


def test_streamer_serves_one_file_under_a_random_link(tmp_path: Path, loop_lan):
    f = tmp_path / "secret name.mp4"
    f.write_bytes(bytes(range(256)) * 40)
    s = stream.Streamer()
    try:
        url = s.offer(f, "127.0.0.1")
        assert "secret" not in url and url.endswith("/video.mp4") and url.startswith("http://127.0.0.1:")
        token = url.split("/c/")[1].split("/")[0]
        assert len(token) >= 40
        st, h, body = _get(url)
        assert st == 200 and body == f.read_bytes() and h["content-type"] == "video/mp4"
        assert h["accept-ranges"] == "bytes" and "DLNA.ORG_OP=01" in h["contentfeatures.dlna.org"]
        st, h, body = _get(url, {"Range": "bytes=10-19"})
        assert st == 206 and body == f.read_bytes()[10:20] and h["content-range"] == "bytes 10-19/10240"
        st, h, body = _get(url, {"Range": "bytes=-5"})
        assert st == 206 and body == f.read_bytes()[-5:]
        assert _get(url, {"Range": "bytes=99999-"})[0] == 416
        st, h, body = _get(url, method="HEAD")
        assert st == 200 and body == b"" and h["content-length"] == "10240"
        base = url.split("/c/")[0]
        for bad in ("/", "/c/", "/c/" + "A" * len(token) + "/video.mp4", "/c/" + token, "/c/" + token + "/a/b",
                    "/secret%20name.mp4", "/c/../" + token + "/video.mp4", "/favicon.ico"):
            st, h, body = _get(base + bad)
            assert st == 404 and body == b"", bad                 # nothing else is there, and nothing says why
        url2 = s.offer(f, "127.0.0.1")                             # a new cast: the old link is dead
        assert url2 != url
        with pytest.raises(OSError):
            _get(url)
        assert _get(url2)[0] == 200
        s.stop()
        assert not s.running
        with pytest.raises(OSError):
            _get(url2)
    finally:
        s.stop()


def test_streamer_answers_only_the_device_it_was_started_for(tmp_path: Path, loop_lan):
    f = tmp_path / "v.mp4"
    f.write_bytes(b"x" * 100)
    s = stream.Streamer()
    try:
        url = s.offer(f, "192.168.8.77")       # the TV; this test asks from 127.0.0.1, which is not it
        assert _get(url)[0] == 404
    finally:
        s.stop()


def test_streamer_refuses_anything_off_the_home_network(tmp_path: Path, monkeypatch):
    f = tmp_path / "v.mp4"
    f.write_bytes(b"x")
    s = stream.Streamer()
    with pytest.raises(cast.CastError, match="home network"):
        s.offer(f, "8.8.8.8")
    with pytest.raises(cast.CastError, match="no longer there"):
        s.offer(tmp_path / "gone.mp4", "192.168.8.20")
    monkeypatch.setattr(stream, "route_to", lambda h: "203.0.113.9")   # this PC would reach it from a public address
    with pytest.raises(cast.CastError, match="same Wi-Fi"):
        s.offer(f, "192.168.8.20")
    assert not s.running


# ---------------------------------------------------------------- DLNA
DESC = """<?xml version="1.0"?>
<root xmlns="urn:schemas-upnp-org:device-1-0"><specVersion><major>1</major><minor>0</minor></specVersion>
<device><deviceType>urn:schemas-upnp-org:device:MediaRenderer:1</deviceType>
<friendlyName>Living &amp; Room TV</friendlyName><manufacturer>ACME</manufacturer><modelName>TV-65</modelName>
<serviceList>
<service><serviceType>urn:schemas-upnp-org:service:AVTransport:1</serviceType><controlURL>/avt</controlURL></service>
<service><serviceType>urn:schemas-upnp-org:service:RenderingControl:1</serviceType><controlURL>rc</controlURL></service>
<service><serviceType>urn:schemas-upnp-org:service:ConnectionManager:1</serviceType><controlURL>http://192.168.8.20:5000/cm</controlURL></service>
</serviceList></device></root>"""


def test_dlna_description_is_parsed_and_kept_on_the_device():
    d = dlna.parse_description(DESC.encode(), "http://192.168.8.20:5000/dd.xml")
    assert d.kind == cast.DLNA and d.name == "Living & Room TV" and d.model == "TV-65" and d.host == "192.168.8.20"
    assert d.control == "http://192.168.8.20:5000/avt" and d.rendering == "http://192.168.8.20:5000/rc"
    assert d.connection == "http://192.168.8.20:5000/cm" and "DLNA" in d.label
    # a control URL that points at another machine is dropped (and with it the device: it cannot be driven)
    evil = DESC.replace("<controlURL>/avt</controlURL>", "<controlURL>http://192.168.8.1/router/reboot</controlURL>")
    assert dlna.parse_description(evil.encode(), "http://192.168.8.20:5000/dd.xml") is None
    base = DESC.replace("<device>", "<URLBase>http://10.9.9.9/</URLBase><device>", 1)       # so is a URLBase elsewhere
    assert dlna.parse_description(base.encode(), "http://192.168.8.20:5000/dd.xml").control == "http://192.168.8.20:5000/avt"
    # entities and DOCTYPEs are refused outright; so is anything that is not a renderer, or not XML
    bomb = DESC.replace('<?xml version="1.0"?>', '<?xml version="1.0"?><!DOCTYPE r [<!ENTITY a "aaaa">]>')
    assert dlna.parse_description(bomb.encode(), "http://192.168.8.20:5000/dd.xml") is None
    assert dlna.parse_description(DESC.replace("MediaRenderer", "MediaServer").encode(), "http://192.168.8.20/d") is None
    assert dlna.parse_description(b"not xml", "http://192.168.8.20/d") is None
    assert dlna.parse_description(b"<a>" + b"x" * (dlna.MAX_XML + 1) + b"</a>", "http://192.168.8.20/d") is None


def test_dlna_description_is_only_fetched_from_the_lan_address_that_answered(monkeypatch):
    asked = []
    monkeypatch.setattr(dlna, "_http", lambda url, *a, **k: asked.append(url) or DESC.encode())
    monkeypatch.setattr(dlna, "_sinks", lambda dev: ())
    assert dlna.describe("http://192.168.8.20:5000/dd.xml", "192.168.8.20").name == "Living & Room TV"
    assert dlna.describe("http://192.168.8.20:5000/dd.xml", "192.168.8.99") is None      # someone else's answer
    assert dlna.describe("http://93.184.216.34/dd.xml", "93.184.216.34") is None          # not a home address
    assert dlna.describe("https://192.168.8.20/dd.xml", "192.168.8.20") is None
    assert dlna.describe("file:///C:/Windows/win.ini", "") is None
    assert asked == ["http://192.168.8.20:5000/dd.xml"]


def test_didl_escapes_the_title_and_the_link():
    x = dlna.didl("http://192.168.8.2:5/c/t/video.mp4?a=1&b=2", 'A <b> & "c"', "video/mp4", 1234, 3725)
    assert "<dc:title>A &lt;b&gt; &amp; \"c\"</dc:title>" in x and "a=1&amp;b=2" in x
    assert 'size="1234"' in x and 'duration="1:02:05.000"' in x and "object.item.videoItem" in x
    assert "http-get:*:video/mp4:DLNA.ORG_OP=01" in x
    assert dlna._parse_xml(x.encode()) is not None                                           # well-formed
    assert "audioItem" in dlna.didl("http://h/a.mp3", "", "audio/mpeg") and "<dc:title>Video</dc:title>" in dlna.didl("u", "", "video/mp4")


class _FakeRenderer(BaseHTTPRequestHandler):
    """A television's AVTransport / RenderingControl / ConnectionManager, as far as a cast uses them."""
    protocol_version = "HTTP/1.1"

    def log_message(self, *a) -> None:
        pass

    def do_POST(self) -> None:
        tv = self.server.tv
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode("utf-8")
        action = self.headers.get("SOAPACTION", "").strip('"').split("#")[-1]
        tv["calls"].append(action)

        def arg(name: str) -> str:
            import re
            from xml.sax.saxutils import unescape
            m = re.search(rf"<{name}>(.*?)</{name}>", body, re.S)
            return unescape(m.group(1)) if m else ""

        out, fault = "", ""
        if action == "SetAVTransportURI":
            tv["uri"], tv["meta"], tv["state"], tv["pos"] = arg("CurrentURI"), arg("CurrentURIMetaData"), "STOPPED", 0
            if tv.get("refuse"):
                fault = "714"
        elif action == "Play":
            if tv["busy"] > 0:
                tv["busy"] -= 1
                fault = "701"
            else:
                tv["state"] = "PLAYING"
        elif action == "Pause":
            tv["state"] = "PAUSED_PLAYBACK"
        elif action == "Stop":
            tv["state"] = "STOPPED"
        elif action == "Seek":
            tv["pos"] = cast.parse_time(arg("Target"))
            tv["unit"] = arg("Unit")
        elif action == "GetTransportInfo":
            out = f"<CurrentTransportState>{tv['state']}</CurrentTransportState><CurrentTransportStatus>OK</CurrentTransportStatus>"
        elif action == "GetPositionInfo":
            out = f"<TrackDuration>0:10:00</TrackDuration><RelTime>{cast.fmt_time(tv['pos'])}</RelTime>"
        elif action == "GetVolume":
            out = f"<CurrentVolume>{tv['vol']}</CurrentVolume>"
        elif action == "SetVolume":
            tv["vol"] = int(arg("DesiredVolume"))
        elif action == "GetProtocolInfo":
            out = "<Source></Source><Sink>http-get:*:video/mp4:*,http-get:*:video/mpeg:DLNA.ORG_PN=MPEG_PS_PAL,rtsp:*:x:*</Sink>"
        if fault:
            data = (f"<s:Envelope xmlns:s='http://schemas.xmlsoap.org/soap/envelope/'><s:Body><s:Fault><detail>"
                    f"<UPnPError xmlns='urn:schemas-upnp-org:control-1-0'><errorCode>{fault}</errorCode></UPnPError>"
                    f"</detail></s:Fault></s:Body></s:Envelope>").encode()
            self.send_response(500)
        else:
            data = (f"<s:Envelope xmlns:s='http://schemas.xmlsoap.org/soap/envelope/'><s:Body>"
                    f"<u:{action}Response xmlns:u='urn:x'>{out}</u:{action}Response></s:Body></s:Envelope>").encode()
            self.send_response(200)
        self.send_header("Content-Type", "text/xml")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture
def tv():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _FakeRenderer)
    srv.daemon_threads = True
    srv.tv = {"calls": [], "state": "NO_MEDIA_PRESENT", "pos": 0, "vol": 12, "busy": 0, "uri": "", "meta": ""}
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    dev = cast.Device(cast.DLNA, "Test TV", "127.0.0.1", "TV-65", control=base + "/avt", rendering=base + "/rc",
                      connection=base + "/cm")
    yield dev, srv.tv
    srv.shutdown()
    srv.server_close()


def test_dlna_session_plays_seeks_pauses_and_reports(tv, monkeypatch):
    dev, state = tv
    monkeypatch.setattr(dlna.time, "sleep", lambda s: None)
    assert dlna._sinks(dev) == ("video/mp4", "video/mpeg")
    s = dlna.DlnaSession(dev)
    state["calls"].clear()
    state["busy"] = 2                                             # "transitioning" twice before it takes Play
    s.play("http://192.168.8.2:5555/c/tok/video.mp4", "My <video>", "video/mp4", 999, 600, start=120)
    assert state["calls"][:2] == ["Stop", "SetAVTransportURI"] and state["calls"].count("Play") == 3
    assert state["uri"] == "http://192.168.8.2:5555/c/tok/video.mp4" and "My &lt;video&gt;" in state["meta"]
    assert state["pos"] == 120 and state["unit"] == "REL_TIME"   # the start moment, once it was playing
    st = s.status()
    assert st.state == cast.PLAYING and st.position == 120 and st.duration == 600 and st.volume == 12 and not st.error
    s.pause()
    assert s.status().state == cast.PAUSED
    s.resume()
    s.seek(65)
    s.set_volume(140)
    st = s.status()
    assert st.state == cast.PLAYING and st.position == 65 and st.volume == 100
    s.stop()
    assert s.status().state == cast.IDLE


def test_dlna_errors_are_plain_english(tv, monkeypatch):
    dev, state = tv
    state["refuse"] = True
    with pytest.raises(cast.CastError, match="format is not supported"):
        dlna.DlnaSession(dev).play("http://192.168.8.2/c/t/video.mkv", "t", "video/x-matroska")
    gone = cast.Device(cast.DLNA, "Off TV", "127.0.0.1", control="http://127.0.0.1:9/avt")
    with pytest.raises(cast.CastError, match="did not answer"):
        dlna.DlnaSession(gone).status()


# ---------------------------------------------------------------- Chromecast
def test_cast_message_round_trip():
    raw = cc.encode("sender-0", "receiver-0", cc.NS_RECEIVER, {"type": "LAUNCH", "appId": "CC1AD845", "t": "é" * 300})
    (ln,) = struct.unpack(">I", raw[:4])
    assert ln == len(raw) - 4
    src, dst, ns, msg = cc.decode(raw[4:])
    assert (src, dst, ns) == ("sender-0", "receiver-0", cc.NS_RECEIVER) and msg["appId"] == "CC1AD845" and len(msg["t"]) == 300
    assert raw[4:6] == b"\x08\x00"                                # field 1 (protocol version) = 0
    for bad in (b"\x32\xff\xff\xff\x7f", b"\x0b", b"\x80" * 12):
        with pytest.raises(ValueError):
            cc.decode(bad)
    assert cc.decode(b"\x32\x03abc")[3] == {}                     # a payload that is not JSON: empty, never a crash


def test_mdns_answer_gives_the_name_and_model():
    txt = b"".join(bytes([len(e)]) + e for e in (b"id=abc", b"md=Chromecast Ultra", "fn=Sala de estar é".encode(), b"rs="))
    data = b"\x00\x00\x84\x00" + b"\x0b_googlecast\x04_tcp\x05local\x00" + txt
    d = cc.parse_answer(data, "192.168.8.30")
    assert d.kind == cast.CHROMECAST and d.name == "Sala de estar é" and d.model == "Chromecast Ultra" and d.port == 8009
    assert cc.parse_answer(b"\x00\x00\x84\x00\x05_http\x04_tcp", "192.168.8.30") is None
    assert cc._question().endswith(b"\x05local\x00\x00\x0c\x00\x01") and b"\x0b_googlecast" in cc._question()


class _FakeChromecast:
    """The receiver's side of the Cast v2 conversation, on the other end of a socket pair."""

    def __init__(self, fail_load: bool = False):
        self.ours, self.theirs = socket.socketpair()
        self.seen: list[tuple[str, str, dict]] = []
        self.fail_load = fail_load
        self.app = False
        self.media = {"mediaSessionId": 7, "playerState": "IDLE", "currentTime": 0.0}
        threading.Thread(target=self._run, daemon=True).start()

    def _send(self, ns: str, payload: dict, src: str = "receiver-0") -> None:
        self.theirs.sendall(cc.encode(src, "sender-0", ns, payload))

    def _receiver_status(self, rid: int) -> None:
        apps = [{"appId": cc.APP_MEDIA, "transportId": "web-5", "sessionId": "sess-1"}] if self.app else []
        self._send(cc.NS_RECEIVER, {"type": "RECEIVER_STATUS", "requestId": rid,
                                    "status": {"volume": {"level": 0.3}, "applications": apps}})

    def _media_status(self, rid: int, with_media: bool = False) -> None:
        entry = dict(self.media)
        if with_media:
            entry["media"] = {"contentId": self.url, "duration": 600.0}
        self._send(cc.NS_MEDIA, {"type": "MEDIA_STATUS", "requestId": rid, "status": [entry]}, "web-5")

    def _run(self) -> None:
        buf = b""
        try:
            while True:
                chunk = self.theirs.recv(65536)
                if not chunk:
                    return
                buf += chunk
                while len(buf) >= 4 and len(buf) >= 4 + struct.unpack(">I", buf[:4])[0]:
                    ln = struct.unpack(">I", buf[:4])[0]
                    _src, dst, ns, msg = cc.decode(buf[4:4 + ln])
                    buf = buf[4 + ln:]
                    self.seen.append((dst, ns, msg))
                    kind, rid = msg.get("type"), msg.get("requestId", 0)
                    if ns == cc.NS_RECEIVER and kind == "GET_STATUS":
                        self._receiver_status(rid)
                    elif ns == cc.NS_RECEIVER and kind == "LAUNCH":
                        self.app = True
                        self._receiver_status(rid)
                    elif ns == cc.NS_RECEIVER and kind == "STOP":
                        self.app = False
                        self._receiver_status(rid)
                    elif ns == cc.NS_RECEIVER and kind == "SET_VOLUME":
                        self.volume = msg["volume"]["level"]
                        self._receiver_status(rid)
                    elif ns == cc.NS_MEDIA and kind == "LOAD":
                        if self.fail_load:
                            self._send(cc.NS_MEDIA, {"type": "LOAD_FAILED", "requestId": rid}, "web-5")
                            continue
                        self.url = msg["media"]["contentId"]
                        self.media.update(playerState="PLAYING", currentTime=float(msg.get("currentTime", 0)))
                        self._media_status(rid, with_media=True)
                    elif ns == cc.NS_MEDIA and kind in ("PAUSE", "PLAY", "SEEK", "GET_STATUS"):
                        if kind == "PAUSE":
                            self.media["playerState"] = "PAUSED"
                        elif kind == "PLAY":
                            self.media["playerState"] = "PLAYING"
                        elif kind == "SEEK":
                            self.media["currentTime"] = msg["currentTime"]
                        self._media_status(rid)
        except OSError:
            pass


def test_chromecast_session_launches_loads_and_drives():
    fake = _FakeChromecast()
    dev = cast.Device(cast.CHROMECAST, "Box", "192.168.8.30", port=8009)
    s = cc.ChromecastSession(dev, connect=lambda d: fake.ours)
    try:
        s.play("http://192.168.8.2:5555/c/tok/video.mp4", "A title", "video/mp4", 999, 600, start=42)
        kinds = [(dst, m.get("type")) for dst, _ns, m in fake.seen]
        assert kinds[0] == ("receiver-0", "CONNECT") and ("receiver-0", "LAUNCH") in kinds
        assert kinds.index(("web-5", "CONNECT")) < kinds.index(("web-5", "LOAD"))    # joined the app before loading
        load = next(m for _d, _n, m in fake.seen if m.get("type") == "LOAD")
        assert load["media"] == {"contentId": "http://192.168.8.2:5555/c/tok/video.mp4", "streamType": "BUFFERED",
                                 "contentType": "video/mp4", "metadata": {"metadataType": 0, "title": "A title"},
                                 "duration": 600.0} and load["currentTime"] == 42 and load["autoplay"] is True
        st = s.status()
        assert st.state == cast.PLAYING and st.position == 42 and st.duration == 600 and st.volume == 30
        s.pause()
        assert s.status().state == cast.PAUSED
        s.resume()
        s.seek(90.5)
        st = s.status()
        assert st.state == cast.PLAYING and st.position == 90.5 and st.duration == 600   # the length is remembered
        assert all(m.get("mediaSessionId") == 7 for _d, _n, m in fake.seen if m.get("type") in ("PAUSE", "PLAY", "SEEK"))
        s.set_volume(55)
        assert fake.volume == 0.55
        fake._send(cc.NS_HEART, {"type": "PING"})                 # the device checks the sender is alive
        deadline = time.time() + 3
        while time.time() < deadline and not any(m.get("type") == "PONG" for _d, _n, m in fake.seen):
            time.sleep(0.02)
        assert any(m.get("type") == "PONG" for _d, _n, m in fake.seen)
        s.stop()
        assert not fake.app and any(m.get("type") == "STOP" and m.get("sessionId") == "sess-1" for _d, _n, m in fake.seen)
    finally:
        s.close()
        fake.theirs.close()


def test_chromecast_load_failure_and_lost_connection_are_plain_english():
    fake = _FakeChromecast(fail_load=True)
    s = cc.ChromecastSession(cast.Device(cast.CHROMECAST, "Box", "192.168.8.30"), connect=lambda d: fake.ours)
    with pytest.raises(cast.CastError, match="could not play this video"):
        s.play("http://192.168.8.2/c/t/video.mkv", "t", "video/x-matroska")
    fake.theirs.close()                                           # the device goes away
    deadline = time.time() + 3
    while time.time() < deadline and not s._closed.is_set():
        time.sleep(0.02)
    assert s.status().error and s.status().state == cast.IDLE
    with pytest.raises(cast.CastError):
        s.pause()
    s.close()

    def refuse(d):
        raise OSError("no route")
    with pytest.raises(cast.CastError, match="Could not connect"):
        cc.ChromecastSession(cast.Device(cast.CHROMECAST, "Box", "192.168.8.30"), connect=refuse).open()


# ---------------------------------------------------------------- the remote
class _FakeSession:
    def __init__(self, fail: str = ""):
        self.calls: list = []
        self.state, self.pos, self.fail = cast.LOADING, 0.0, fail

    def play(self, url, title, mime, size=0, duration=0.0, start=0.0):
        self.calls.append(("play", url, title, mime, size, duration, start))
        if self.fail:
            raise cast.CastError(self.fail)
        self.state, self.pos = cast.PLAYING, start

    def pause(self): self.calls.append("pause"); self.state = cast.PAUSED
    def resume(self): self.calls.append("resume"); self.state = cast.PLAYING
    def seek(self, s): self.calls.append(("seek", s)); self.pos = s
    def stop(self): self.calls.append("stop"); self.state = cast.IDLE
    def set_volume(self, v): self.calls.append(("vol", v))
    def status(self): return cast.Status(state=self.state, position=self.pos, duration=600, volume=20)
    def close(self): self.calls.append("close")


def _settle(r: Remote, what, seconds: float = 5.0) -> None:
    end = time.time() + seconds
    while time.time() < end:
        if what():
            return
        time.sleep(0.01)
    raise AssertionError("the remote did not get there")


def test_remote_casts_drives_and_lets_go_of_the_file(tmp_path: Path, loop_lan):
    f = tmp_path / "v.mp4"
    f.write_bytes(b"0123456789" * 10)
    fake = _FakeSession()
    changes = []
    dev = cast.Device(cast.DLNA, "Test TV", "127.0.0.1", control="http://127.0.0.1:1/avt")
    r = Remote(on_change=lambda: changes.append(1), discover=lambda t: [dev], open_session=lambda d: fake)
    try:
        r.search(0.1)
        _settle(r, lambda: r.devices == [dev] and not r.searching)
        r.cast(dev, str(f), "Title", 600.0, start=30)
        _settle(r, lambda: r.active and not r.busy)
        _name, url, title, mime, size, dur, start = fake.calls[0]
        assert (title, mime, size, dur, start) == ("Title", "video/mp4", 100, 600.0, 30) and _get(url)[0] == 200
        r.poll()
        _settle(r, lambda: r.status.state == cast.PLAYING and r.status.position == 30)
        r.toggle()
        _settle(r, lambda: "pause" in fake.calls)
        r.poll()
        _settle(r, lambda: r.status.state == cast.PAUSED)
        r.toggle()
        r.nudge(10)
        r.set_volume(40)
        _settle(r, lambda: ("vol", 40) in fake.calls)
        assert "resume" in fake.calls and ("seek", 40.0) in fake.calls
        r.seek(9999)
        r.nudge(10)                                               # never past the end of the video
        _settle(r, lambda: ("seek", 598.0) in fake.calls)
        # the TV reaches the end: idle twice in a row ends the cast and withdraws the link
        fake.state = cast.IDLE
        r.poll()
        _settle(r, lambda: r._idle_polls == 1)
        assert r.active
        r.poll()
        _settle(r, lambda: not r.active)
        assert r.note == "Finished." and not r.error and not r.streamer.running and "close" in fake.calls
        with pytest.raises(OSError):
            _get(url)
        assert changes
    finally:
        r.shutdown()


def test_remote_reports_failures_and_stops_on_halt(tmp_path: Path, loop_lan, monkeypatch):
    f = tmp_path / "v.mkv"
    f.write_bytes(b"x" * 10)
    dev = cast.Device(cast.DLNA, "Test TV", "127.0.0.1", control="http://127.0.0.1:1/avt")
    bad = _FakeSession(fail="The TV says the format is not supported.")
    r = Remote(open_session=lambda d: bad)
    r.cast(dev, str(f), "T")
    _settle(r, lambda: r.error)
    assert "format" in r.error and not r.active and not r.streamer.running and not r.busy
    r.cast(dev, str(tmp_path / "gone.mp4"), "T")
    _settle(r, lambda: "no longer there" in r.error)
    # a device that never starts playing: after the grace time the cast is given up, in plain English
    slow = _FakeSession()
    slow.play = lambda *a, **k: None
    slow.state = cast.IDLE
    r2 = Remote(open_session=lambda d: slow)
    monkeypatch.setattr(remote_mod, "START_GRACE_S", 0.0)
    r2.cast(dev, str(f), "T")
    _settle(r2, lambda: r2.active and not r2.busy)
    for _ in range(3):
        r2.poll()
        time.sleep(0.05)
    _settle(r2, lambda: not r2.active)
    assert "did not start playing" in r2.error and "stop" in slow.calls
    # halt: the file is let go of at once (the app is quitting), the TV told to stop
    ok = _FakeSession()
    r3 = Remote(open_session=lambda d: ok)
    r3.cast(dev, str(f), "T")
    _settle(r3, lambda: r3.active and not r3.busy)
    assert r3.streamer.running
    r3.halt()
    assert not r3.streamer.running
    _settle(r3, lambda: not r3.active and "stop" in ok.calls)
    for x in (r, r2, r3):
        x.shutdown()


# ---------------------------------------------------------------- the window, offscreen
@pytest.fixture
def gui(tmp_path: Path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication
    from vidgrab.core.privacy import PrivateSession
    from vidgrab.ui import theme
    from vidgrab.ui.mainwindow import MainWindow
    app = QApplication.instance() or QApplication(["vidgrab-tests"])
    theme.apply(app)
    session = PrivateSession(temp_root=str(tmp_path))
    win = MainWindow(Settings(), session)
    win.resize(theme.MIN_W, theme.MIN_H)
    win.show()
    app.processEvents()
    yield app, win
    win.close()
    win.shutdown()
    session.close()


def _pump(app, what, seconds: float = 5.0) -> None:
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        if what():
            return
        time.sleep(0.02)
    raise AssertionError("the window did not get there")


def test_cast_window_offscreen(gui, tmp_path: Path, loop_lan, monkeypatch):
    app, win = gui
    from vidgrab.ui import castdialog
    f = tmp_path / "A video.mp4"
    f.write_bytes(b"x" * 64)
    tvdev = cast.Device(cast.DLNA, "Test TV", "127.0.0.1", "TV-65", control="http://127.0.0.1:1/avt", sinks=("video/mp4",))
    box = cast.Device(cast.CHROMECAST, "Box", "127.0.0.1", "Box", port=8009)
    fake = _FakeSession()
    win.caster.shutdown()      # the app's one remote (the phone's Cast sheet shares it), swapped for a stand-in
    win.caster = Remote(discover=lambda t: [box, tvdev], open_session=lambda d: fake)
    it = Item(url="https://example.com/v")
    it.file, it.title, it.status, it.duration_s = str(f), "A video", DONE, 600.0
    win.open_cast(it)
    dlg = win.cast_dlg
    _pump(app, lambda: dlg.list.count() == 2)
    assert dlg.isVisible() and "A video" in dlg.video_label.text() and dlg.state_label.text() == "NOT CASTING"
    assert "Chromecast" in dlg.list.item(0).text() and "DLNA" in dlg.list.item(1).text()
    assert not dlg.b_cast.isEnabled() and not dlg.b_stop.isEnabled()        # two devices: none picked yet
    dlg.list.setCurrentRow(1)
    app.processEvents()
    assert dlg.b_cast.isEnabled() and dlg.b_cast.text() == "CAST TO TEST TV"
    dlg.cast()
    _pump(app, lambda: dlg.state_label.text() == "PLAYING ON TEST TV")
    assert dlg.casting and fake.calls[0][2] == "A video" and fake.calls[0][5] == 600.0
    assert dlg.b_play.text() == "Pause" and dlg.b_stop.isEnabled() and dlg.seek.maximum() == 600
    dlg.b_play.click()
    _pump(app, lambda: dlg.b_play.text() == "Play" and "PAUSED ON" in dlg.state_label.text())
    dlg.b_fwd.click()
    _pump(app, lambda: ("seek", 10.0) in fake.calls)
    win.stop_casting()                                            # what quitting does first
    assert not dlg.remote.streamer.running
    _pump(app, lambda: dlg.state_label.text() == "NOT CASTING" and "stop" in fake.calls)
    # a format the TV does not list is said before casting, not after
    mkv = tmp_path / "B.mkv"
    mkv.write_bytes(b"x")
    dlg.offer(str(mkv), "B", 0)
    assert "MKV" in dlg.list_note.text() and "does not list" in dlg.list_note.text()
    # the row menu and the gear menu both lead here; a row that is not finished cannot be cast
    win.open_cast()
    assert win.cast_dlg is dlg
