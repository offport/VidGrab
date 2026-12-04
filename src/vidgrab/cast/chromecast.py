"""Chromecast / Google Cast: find the devices on the LAN and play a link on one, with the standard library only.

Finding: one mDNS question for _googlecast._tcp.local from every adapter; a device's answer carries its name (fn=)
and model (md=) in a TXT record.

Driving: the Cast v2 protocol. A TLS connection to port 8009 (the device's certificate is its own and is not checked:
there is no authority for a home device's certificate, and nothing secret is sent, only the link), carrying
length-prefixed protobuf messages whose payload is JSON on a few named channels: connect, heartbeat (the device
drops a sender that stops answering PING), receiver (start the Default Media Receiver app) and media (load, pause,
seek, status). The protobuf message has seven simple fields, so it is written and read by hand here.

The device's own player fetches the link itself; it plays MP4 / WebM (H.264, VP8/9, newer models HEVC and AV1) and
says LOAD_FAILED for what it cannot.
"""
from __future__ import annotations

import json
import re
import socket
import ssl
import struct
import threading
import time

from . import CHROMECAST, IDLE, LOADING, PAUSED, PLAYING, CastError, Device, Status
from .net import is_lan, local_ipv4s

MDNS_ADDR = ("224.0.0.251", 5353)
SERVICE = "_googlecast._tcp.local"
PORT = 8009
APP_MEDIA = "CC1AD845"                            # Google's Default Media Receiver
NS_CONNECT = "urn:x-cast:com.google.cast.tp.connection"
NS_HEART = "urn:x-cast:com.google.cast.tp.heartbeat"
NS_RECEIVER = "urn:x-cast:com.google.cast.receiver"
NS_MEDIA = "urn:x-cast:com.google.cast.media"
SENDER, PLATFORM = "sender-0", "receiver-0"
MAX_MESSAGE = 1024 * 1024
_STATES = {"PLAYING": PLAYING, "PAUSED": PAUSED, "BUFFERING": LOADING, "LOADING": LOADING, "IDLE": IDLE}


# ------------------------------------------------------------------------------------------------ protobuf
def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _field(num: int, value) -> bytes:
    if isinstance(value, int):
        return _varint(num << 3) + _varint(value)
    data = value.encode("utf-8") if isinstance(value, str) else bytes(value)
    return _varint(num << 3 | 2) + _varint(len(data)) + data


def encode(source: str, dest: str, namespace: str, payload: dict) -> bytes:
    """A CastMessage (protocol 0, the four strings, payload type 0 = text, the JSON), with its length in front."""
    body = (_field(1, 0) + _field(2, source) + _field(3, dest) + _field(4, namespace) + _field(5, 0)
            + _field(6, json.dumps(payload, separators=(",", ":"))))
    return struct.pack(">I", len(body)) + body


def decode(body: bytes) -> tuple[str, str, str, dict]:
    """(source, destination, namespace, payload) of a CastMessage; unknown fields are skipped."""
    fields: dict[int, bytes] = {}
    i, n = 0, len(body)

    def varint() -> int:
        nonlocal i
        shift = val = 0
        while True:
            if i >= n or shift > 63:
                raise ValueError("bad varint")
            b = body[i]
            i += 1
            val |= (b & 0x7F) << shift
            if not b & 0x80:
                return val
            shift += 7

    while i < n:
        key = varint()
        num, wire = key >> 3, key & 7
        if wire == 0:
            varint()
        elif wire == 2:
            ln = varint()
            if ln > n - i:
                raise ValueError("bad length")
            fields[num] = body[i:i + ln]
            i += ln
        elif wire == 1:
            i += 8
        elif wire == 5:
            i += 4
        else:
            raise ValueError("bad wire type")
    text = lambda k: fields.get(k, b"").decode("utf-8", "replace")
    try:
        payload = json.loads(text(6) or "{}")
    except ValueError:
        payload = {}
    return text(2), text(3), text(4), payload if isinstance(payload, dict) else {}


# ------------------------------------------------------------------------------------------------ discovery
def _question() -> bytes:
    name = b"".join(bytes([len(p)]) + p.encode("ascii") for p in SERVICE.split(".")) + b"\x00"
    return b"\x00\x00\x00\x00\x00\x01\x00\x00\x00\x00\x00\x00" + name + b"\x00\x0c\x00\x01"   # one PTR question


def parse_answer(data: bytes, host: str) -> Device | None:
    """The device an mDNS answer describes: its TXT record's fn= (name) and md= (model)."""
    if b"_googlecast" not in data:
        return None
    fn = re.search(rb"[\x04-\x7f]fn=([^\x00-\x1f]{1,64})", data)
    md = re.search(rb"[\x04-\x7f]md=([^\x00-\x1f]{1,64})", data)
    name = _txt_value(data, b"fn=") or (fn.group(1).decode("utf-8", "replace") if fn else "")
    model = _txt_value(data, b"md=") or (md.group(1).decode("utf-8", "replace") if md else "")
    return Device(CHROMECAST, (name or model or host)[:80], host, model[:80], port=PORT)


def _txt_value(data: bytes, key: bytes) -> str:
    """A TXT entry is one length byte, then key=value: read exactly that many bytes (a name may hold any character)."""
    i = data.find(key)
    while i > 0:
        ln = data[i - 1]
        if len(key) <= ln and i - 1 + 1 + ln <= len(data):
            return data[i + len(key):i + ln].decode("utf-8", "replace")
        i = data.find(key, i + 1)
    return ""


def _ask(bind_ip: str, timeout: float) -> list[Device]:
    out: dict[str, Device] = {}
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    except OSError:
        return []
    try:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        s.bind((bind_ip, 0))
        s.settimeout(0.4)
        for _ in range(2):
            s.sendto(_question(), MDNS_ADDR)
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            try:
                data, addr = s.recvfrom(9000)
            except socket.timeout:
                continue
            except OSError:
                break
            if not is_lan(addr[0]):
                continue
            dev = parse_answer(data, addr[0])
            if dev is not None:
                out[addr[0]] = dev
    except OSError:
        pass
    finally:
        s.close()
    return list(out.values())


def discover(timeout: float = 3.0) -> list[Device]:
    found: dict[str, Device] = {}
    lock = threading.Lock()

    def one(ip: str) -> None:
        got = _ask(ip, timeout)
        with lock:
            for d in got:
                found[d.host] = d

    threads = [threading.Thread(target=one, args=(ip,), daemon=True) for ip in local_ipv4s()]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout + 2)
    return list(found.values())


# ------------------------------------------------------------------------------------------------ the remote
def _connect(device: Device) -> socket.socket:
    raw = socket.create_connection((device.host, device.port or PORT), timeout=6.0)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False                    # a Chromecast's certificate is its own (see the module's note)
    ctx.verify_mode = ssl.CERT_NONE
    try:
        return ctx.wrap_socket(raw)
    except (OSError, ssl.SSLError):
        raw.close()
        raise


class ChromecastSession:
    """One connection to one device. A reader thread keeps the latest status and answers the device's PINGs."""

    def __init__(self, device: Device, connect=_connect):
        self.device = device
        self._connect = connect
        self._sock: socket.socket | None = None
        self._wlock = threading.Lock()
        self._cond = threading.Condition()
        self._req = 0
        self._replies: dict[int, dict] = {}
        self._transport = ""                       # the running app's channel
        self._session = ""                         # the running app's session (to stop it)
        self._media: dict = {}                     # the latest MEDIA_STATUS entry
        self._volume = -1
        self._error = ""
        self._closed = threading.Event()
        self._reader: threading.Thread | None = None
        self._pinger: threading.Thread | None = None

    # -- the wire
    def _send(self, namespace: str, payload: dict, dest: str = PLATFORM) -> None:
        sock = self._sock
        if sock is None:
            raise CastError("Not connected to the device.")
        try:
            with self._wlock:
                sock.sendall(encode(SENDER, dest, namespace, payload))
        except (OSError, ssl.SSLError) as e:
            raise CastError("The connection to the device was lost.") from e

    def _request(self, namespace: str, payload: dict, dest: str = PLATFORM, wait: float = 10.0) -> dict:
        with self._cond:
            self._req += 1
            rid = self._req
        self._send(namespace, {**payload, "requestId": rid}, dest)
        end = time.monotonic() + wait
        with self._cond:
            while rid not in self._replies:
                left = end - time.monotonic()
                if left <= 0 or self._closed.is_set():
                    raise CastError("The device did not answer.")
                self._cond.wait(left)
            return self._replies.pop(rid)

    def _recv_exact(self, n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = self._sock.recv(n - len(buf))          # type: ignore[union-attr]
            if not chunk:
                raise OSError("closed")
            buf += chunk
        return bytes(buf)

    def _read_loop(self) -> None:
        try:
            while not self._closed.is_set():
                (ln,) = struct.unpack(">I", self._recv_exact(4))
                if ln > MAX_MESSAGE:
                    raise OSError("oversized message")
                try:
                    _src, _dst, ns, msg = decode(self._recv_exact(ln))
                except ValueError:
                    continue
                self._handle(ns, msg)
        except (OSError, ssl.SSLError, struct.error):
            pass
        finally:
            self._closed.set()
            with self._cond:
                self._cond.notify_all()

    def _handle(self, ns: str, msg: dict) -> None:
        kind = msg.get("type", "")
        if ns == NS_HEART and kind == "PING":
            try:
                self._send(NS_HEART, {"type": "PONG"})
            except CastError:
                pass
            return
        with self._cond:
            if ns == NS_RECEIVER and kind == "RECEIVER_STATUS":
                st = msg.get("status") or {}
                level = (st.get("volume") or {}).get("level")
                if isinstance(level, (int, float)):
                    self._volume = max(0, min(100, round(level * 100)))
                apps = st.get("applications") or []
                app = next((a for a in apps if isinstance(a, dict) and a.get("appId") == APP_MEDIA), None)
                self._transport = str(app.get("transportId", "")) if app else ""
                self._session = str(app.get("sessionId", "")) if app else ""
                if not app:
                    self._media = {}
            elif ns == NS_MEDIA and kind == "MEDIA_STATUS":
                entries = msg.get("status") or []
                if entries and isinstance(entries[0], dict):
                    new = entries[0]
                    if "media" not in new and "media" in self._media:      # later updates leave the media block out
                        new = {**new, "media": self._media["media"]}
                    self._media = new
                    if new.get("playerState") == "IDLE" and new.get("idleReason") == "ERROR":
                        self._error = "The device could not play this video (its format, most likely)."
            elif kind in ("LOAD_FAILED", "LOAD_CANCELLED", "INVALID_REQUEST", "LAUNCH_ERROR"):
                self._error = {"LOAD_FAILED": "The device could not play this video (its format, most likely, or it "
                                              "could not fetch it from this PC: a firewall?).",
                               "LAUNCH_ERROR": "The device could not start its player."}.get(kind, "The device refused the request.")
            rid = msg.get("requestId")
            if isinstance(rid, int) and rid:
                self._replies[rid] = msg
            self._cond.notify_all()

    def _ping_loop(self) -> None:
        while not self._closed.wait(5.0):
            try:
                self._send(NS_HEART, {"type": "PING"})
            except CastError:
                return

    # -- the session
    def open(self) -> None:
        if self._sock is not None and not self._closed.is_set():
            return
        try:
            self._sock = self._connect(self.device)
            self._sock.settimeout(None)
        except (OSError, ssl.SSLError) as e:
            raise CastError("Could not connect to the device. Is it on, and on the same network?") from e
        self._closed.clear()
        self._reader = threading.Thread(target=self._read_loop, name="cast-read", daemon=True)
        self._reader.start()
        self._pinger = threading.Thread(target=self._ping_loop, name="cast-ping", daemon=True)
        self._pinger.start()
        self._send(NS_CONNECT, {"type": "CONNECT"})

    def _launch(self) -> None:
        """The Default Media Receiver running, and this sender connected to it."""
        self._request(NS_RECEIVER, {"type": "GET_STATUS"})
        if not self._transport:
            self._request(NS_RECEIVER, {"type": "LAUNCH", "appId": APP_MEDIA}, wait=20.0)
            end = time.monotonic() + 15
            with self._cond:
                while not self._transport and not self._error and time.monotonic() < end and not self._closed.is_set():
                    self._cond.wait(0.5)
        if not self._transport:
            raise CastError(self._error or "The device did not start its player.")
        self._send(NS_CONNECT, {"type": "CONNECT"}, self._transport)

    def play(self, url: str, title: str, mime: str, size: int = 0, duration: float = 0.0, start: float = 0.0) -> None:
        self.open()
        self._error = ""
        self._launch()
        media = {"contentId": url, "streamType": "BUFFERED", "contentType": mime,
                 "metadata": {"metadataType": 0, "title": title or "Video"}}
        if duration > 0:
            media["duration"] = float(duration)
        reply = self._request(NS_MEDIA, {"type": "LOAD", "media": media, "autoplay": True,
                                         "currentTime": max(0.0, float(start))}, self._transport, wait=30.0)
        if reply.get("type") != "MEDIA_STATUS":
            raise CastError(self._error or "The device refused the video.")

    def _media_cmd(self, kind: str, **extra) -> None:
        sid = self._media.get("mediaSessionId")
        if not self._transport or sid is None:
            raise CastError("Nothing is playing on the device.")
        self._request(NS_MEDIA, {"type": kind, "mediaSessionId": sid, **extra}, self._transport)

    def pause(self) -> None:
        self._media_cmd("PAUSE")

    def resume(self) -> None:
        self._media_cmd("PLAY")

    def seek(self, seconds: float) -> None:
        self._media_cmd("SEEK", currentTime=max(0.0, float(seconds)))

    def stop(self) -> None:
        """Stop the video and close the player app on the device (its screen goes back to what it showed before)."""
        try:
            if self._session and not self._closed.is_set():
                self._request(NS_RECEIVER, {"type": "STOP", "sessionId": self._session}, wait=5.0)
        except CastError:
            pass

    def set_volume(self, percent: int) -> None:
        self.open()
        self._request(NS_RECEIVER, {"type": "SET_VOLUME", "volume": {"level": max(0, min(100, int(percent))) / 100}})

    def status(self) -> Status:
        if self._closed.is_set() or self._sock is None:
            return Status(error=self._error or "The connection to the device was lost.")
        if self._transport and self._media.get("mediaSessionId") is not None:
            try:
                self._request(NS_MEDIA, {"type": "GET_STATUS"}, self._transport, wait=5.0)
            except CastError:
                pass
        m = self._media
        st = Status(state=_STATES.get(str(m.get("playerState", "IDLE")), IDLE), volume=self._volume, error=self._error)
        try:
            st.position = float(m.get("currentTime") or 0.0)
            st.duration = float((m.get("media") or {}).get("duration") or 0.0)
        except (TypeError, ValueError):
            pass
        return st

    def close(self) -> None:
        self._closed.set()
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        with self._cond:
            self._cond.notify_all()
