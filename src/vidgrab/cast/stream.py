"""The one file a cast hands to a television.

A TV cannot sign in to the Serve page, and most refuse a certificate that is not from a public authority, so a cast
gets a listener of its own: plain HTTP on the PC's LAN address, a port the system picks, up only while something is
being cast. It answers exactly one kind of request: GET or HEAD for /c/<token>/<name>, where the token is 32 random
bytes made for this cast, and only when the request comes from the device the cast was started on. Anything else is
a 404 with no body: no listing, no index, no other file, no hint that a video is there. Starting another cast, or
stopping, forgets the token.

What that does not give: encryption. The video travels the home network in the clear, as with any DLNA or Chromecast
cast of a local file; the listener therefore only ever binds to a private (home network) address.
"""
from __future__ import annotations

import re
import secrets
import threading
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, urlsplit

from . import CastError, mime_of
from .net import is_lan, route_to

CHUNK = 256 * 1024
_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")
_TOKEN = re.compile(r"^/c/([A-Za-z0-9_-]{20,})/[^/]+$")
# DLNA: the file can be seeked by byte range, is not transcoded, is streamed in the background
DLNA_FEATURES = "DLNA.ORG_OP=01;DLNA.ORG_CI=0;DLNA.ORG_FLAGS=01700000000000000000000000000000"


@dataclass
class _Offer:
    token: str
    path: Path
    mime: str
    client: str               # the only address that may fetch it


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "VidGrab"
    sys_version = ""

    def log_message(self, fmt: str, *args) -> None:   # nothing is logged: not the link, not who asked
        pass

    def _none(self) -> None:
        self.send_response(HTTPStatus.NOT_FOUND)
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        try:
            self._get()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            self.close_connection = True

    def _get(self) -> None:
        offer: _Offer | None = self.server.offer            # type: ignore[attr-defined]
        m = _TOKEN.match(urlsplit(self.path).path)
        if (offer is None or m is None or not secrets.compare_digest(m.group(1), offer.token)
                or self.client_address[0] != offer.client):
            return self._none()
        try:
            size = offer.path.stat().st_size
            f = open(offer.path, "rb")
        except OSError:
            return self._none()
        with f:
            start, end, status = 0, size - 1, HTTPStatus.OK
            rng = (self.headers.get("Range") or "").strip()
            if rng:
                r = _RANGE.match(rng)
                a, b = (r.group(1), r.group(2)) if r else ("", "")
                bad = r is None or (a == "" and b == "")
                if not bad and a == "":                      # suffix: the last N bytes
                    n = int(b)
                    bad = n == 0
                    start = max(0, size - n)
                elif not bad:
                    start = int(a)
                    end = min(int(b), size - 1) if b else size - 1
                    bad = start >= size or start > end
                if bad or size == 0:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = HTTPStatus.PARTIAL_CONTENT
            length = end - start + 1 if size else 0
            self.send_response(status)
            self.send_header("Content-Type", offer.mime)
            self.send_header("Content-Length", str(length))
            self.send_header("Accept-Ranges", "bytes")
            if status == HTTPStatus.PARTIAL_CONTENT:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("transferMode.dlna.org", "Streaming")
            self.send_header("contentFeatures.dlna.org", DLNA_FEATURES)
            self.send_header("Access-Control-Allow-Origin", "*")   # a Chromecast's player fetches as a web page does
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command == "HEAD":
                return
            f.seek(start)
            left = length
            while left > 0:
                if self.server.offer is not offer:           # the cast was stopped: let go of the file at once
                    self.close_connection = True
                    break
                chunk = f.read(min(CHUNK, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    offer: _Offer | None = None

    def handle_error(self, request, client_address) -> None:   # a TV that hangs up mid-file is not an error
        pass


class Streamer:
    """Hands one file to one device. offer() returns the link to give the device; stop() takes it away."""

    def __init__(self) -> None:
        self._srv: _Server | None = None
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self._srv is not None

    def offer(self, path: str | Path, device_host: str) -> str:
        """Start (or re-point) the listener for `path`, for the device at `device_host` only; the link to cast."""
        p = Path(path)
        if not p.is_file():
            raise CastError("The file is no longer there.")
        if not is_lan(device_host):
            raise CastError("That device is not on this home network, so the video is not sent to it.")
        bind = route_to(device_host)
        if not bind or not is_lan(bind):
            raise CastError("This PC has no address on the device's network right now. Is it on the same Wi-Fi or LAN?")
        with self._lock:
            self._close()
            try:
                srv = _Server((bind, 0), _Handler)
            except OSError as e:
                raise CastError(f"Could not open a port for the TV to fetch the video from ({e}).") from e
            token = secrets.token_urlsafe(32)
            srv.offer = _Offer(token, p, mime_of(p), device_host)
            self._srv = srv
            self._thread = threading.Thread(target=srv.serve_forever, name="cast-stream", daemon=True)
            self._thread.start()
            # the name in the link is only for the device's benefit (some pick the player by the extension)
            return f"http://{bind}:{srv.server_address[1]}/c/{token}/{quote('video' + p.suffix.lower())}"

    def _close(self) -> None:
        srv, self._srv = self._srv, None
        if srv is not None:
            srv.offer = None
            try:
                srv.shutdown()
                srv.server_close()
            except OSError:
                pass
        self._thread = None

    def stop(self) -> None:
        with self._lock:
            self._close()
