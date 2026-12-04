"""The built-in web server: the queue as a phone-friendly grid (the desktop's Grid view), every Done video streamed
with Range requests, the notes editable, only for a signed-in browser. There is no download route or button, and no
video's file path ever leaves the PC. A signed-in browser can star, rename and delete a video (serve/edits.py). The one place a path is shown is the "Where are the videos?"
sheet (serve/library.py): a signed-in phone can pick the output folder on the PC, when
the app hands the server a LibraryBridge (the GUI does; the terminal runner does not, and then the sheet is off).

Threads: one ThreadingHTTPServer on a background thread; handlers are short and read a thread-safe Catalog.
Disk: nothing is written except extracted poster frames and strips into the session temp folder (wiped on exit),
and notes.txt in the output folder when the phone saves the notes (the same file the desktop's Notes edits).

Routes:
  GET  /                   the app (signed in) or a redirect to /login
  GET  /login  POST /login the sign-in form; a good password sets the vg_session cookie (HttpOnly, SameSite=Strict)
  POST /logout             forget the session
  GET  /api/videos         JSON: every queue row (section, chip, progress, length, size, date...), queue order
  GET  /api/me             JSON: who is signed in, how many browsers are
  GET  /api/strip/<id>     JSON: the trick-play strip's plan (built on first ask), for the card's hover preview
  GET  /api/notes          JSON: notes.txt and its modification time
  GET  /api/frames         JSON: the Canvas's frames.json (frames tied to rows by id, no paths) + extraction progress
  GET  /frame/<name>       one Canvas frame picture from <library>/.vidgrab-frames/
  POST /api/notes          JSON {text, mtime}: save notes.txt unless it changed meanwhile (409 with the current text)
  GET  /poster/<id>        the card picture (sidecar, extracted frame, or the thumbnail the desktop fetched)
  GET  /strip/<id>         the trick-play sprite sheet
  GET  /video/<id>         the video, with Range support (206) so a phone can seek and play smoothly
  GET  /api/library        JSON: where the videos are (the folder, whether it is there)
  GET  /api/browse?path=   JSON: a folder's sub-folders on the PC; no path = the drives
  POST /api/library/folder JSON {path}: make that folder the output folder (the app does it on its own thread)
  GET  /api/cast           JSON: the televisions found on the PC's network and what is being cast (vidgrab/cast)
  POST /api/cast/search    look for televisions again
  POST /api/cast/play      JSON {id, device, start}: the PC sends that video to that television
  POST /api/cast/control   JSON {action, value}: pause / resume / toggle / seek / nudge / speed / volume / stop
  POST /api/video/favorite JSON {id, on}: star or unstar a video (kept in the videos' folder, like the desktop's)
  POST /api/video/rename   JSON {id, name}: rename the video's file and its sidecars (the extension is kept)
  POST /api/video/delete   JSON {id}: remove the row and delete its file from the disk for good
  GET  /static/...         the page's own CSS/JS/fonts/icons (no sign-in needed; nothing private in them)
"""
from __future__ import annotations

import hashlib
import html
import json
import mimetypes
import re
import socket
import ssl
import threading
import traceback
from dataclasses import dataclass, field
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlsplit

from ..core import auth
from . import edits
from . import frames as frames_file
from . import library as library_sheet
from . import notes as notes_file
from .catalog import Catalog
from .posters import IMAGE_MIME, image_mime, poster_for, strip_for
from .tls import make_context

COOKIE = "vg_session"
CHUNK = 256 * 1024
MAX_FORM = 4096
_ID = re.compile(r"^/(video|poster|strip|api/strip)/(\d{1,12})$")
_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")
_STATIC_OK = re.compile(r"^[A-Za-z0-9._-]+$")  # one path component, no dots-only names
_WEB_MIME = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
             ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml", ".ico": "image/x-icon",
             ".png": "image/png", ".ttf": "font/ttf", ".webmanifest": "application/manifest+json", ".txt": "text/plain"}


@dataclass
class ServeConfig:
    web_dir: Path                      # assets/web: index.html, login.html, app.css, app.js, icons
    fonts_dir: Path                    # assets/fonts: Inter.ttf, BebasNeue-Regular.ttf
    user: str = ""
    password_hash: str = ""
    port: int = 2676
    network: str = ""                  # "lan" / "local" (core/model.py SERVE_*): what to bind; "" = every interface
    host: str | None = None            # explicit bind address (tests); else per network
    cache_dir: Path | None = None      # where extracted poster frames go (the session temp folder)
    strips_dir: Path | None = None     # where trick-play sprite sheets go (the session temp folder)
    ffmpeg: Path | None = None
    notes_path: Path | None = None     # <output folder>/notes.txt, the file the desktop's Notes button edits
    library_root: Path | None = None   # the output folder: frames.json and .vidgrab-frames/ (the Canvas) live there
    certfile: Path | None = None       # HTTPS: VidGrab's own certificate (serve/selfsigned.py) ...
    keyfile: Path | None = None        # ... and its key; both set = TLS
    dns_name: str = ""                 # a name the https link should use instead of the address ('' = the address)
    fingerprint: str = ""              # a self-signed certificate's SHA-256, shown so a phone can compare it
    session_ttl_s: float = auth.SESSION_TTL_S
    title: str = "VidGrab"


@dataclass
class ServeState:
    """What the handlers share: the catalog, the sessions, the throttle and an event sink for the GUI."""
    cfg: ServeConfig
    catalog: Catalog
    sessions: auth.SessionStore = field(default_factory=auth.SessionStore)
    guard: auth.LoginGuard = field(default_factory=auth.LoginGuard)
    on_event: Callable[[str, str], None] | None = None   # (kind, text): login / fail / locked / denied / notes / error
    tls: bool = False                                     # serving https (the cookie gets Secure, the link https://)
    library: object | None = None                         # a serve/library.LibraryBridge from the app; None = sheet off
    caster: object | None = None                          # a cast/remote.Remote: the phone casts to a TV; None = off
    editor: object | None = None                          # a serve/edits.Editor: star / rename / delete; None = read-only

    def event(self, kind: str, text: str) -> None:
        if self.on_event:
            try:
                self.on_event(kind, text)
            except Exception:  # the sink must never break a request
                pass


def bind_address(cfg: ServeConfig) -> str:
    """Where to listen: the given host; else by network: this PC's Wi-Fi/LAN address ("lan"), the loopback
    ("local"); with no network, every interface (0.0.0.0)."""
    if cfg.host:
        return cfg.host
    if cfg.network == "lan":
        ip = lan_ipv4()
        if ip == "127.0.0.1":
            raise OSError("This PC has no Wi-Fi or LAN address right now, so there is nothing to serve on for "
                          "'Local network'. Connect it to the network, or choose 'This PC only'.")
        return ip
    if cfg.network == "local":
        return "127.0.0.1"
    return "0.0.0.0"


# ports a browser refuses to connect to (Chrome's and Firefox's "unsafe port" lists), so the link would never open
BROWSER_BLOCKED_PORTS = frozenset({1, 7, 9, 11, 13, 15, 17, 19, 20, 21, 22, 23, 25, 37, 42, 43, 53, 69, 77, 79, 87, 95,
                                   101, 102, 103, 104, 109, 110, 111, 113, 115, 117, 119, 123, 135, 137, 139, 143, 161,
                                   179, 389, 427, 465, 512, 513, 514, 515, 526, 530, 531, 532, 540, 548, 554, 556, 563,
                                   587, 601, 636, 989, 990, 993, 995, 1719, 1720, 1723, 2049, 3659, 4045, 4190, 5060,
                                   5061, 6000, 6566, 6665, 6666, 6667, 6668, 6669, 6679, 6697, 10080})


def port_problem(port: int) -> str:
    """Why this port will not do ('' = fine): out of range, or one browsers refuse to open."""
    try:
        port = int(port)
    except (TypeError, ValueError):
        return "The port must be a number from 1 to 65535."
    if not 1 <= port <= 65535:
        return "The port must be a number from 1 to 65535."
    if port in BROWSER_BLOCKED_PORTS:
        return f"Browsers refuse to open port {port} (it is on their unsafe-port list). Pick another, e.g. 2676 or 8450."
    return ""


def lan_ipv4() -> str:
    """This PC's Wi-Fi/LAN address: the one its default route leaves from (no packets are sent); 127.0.0.1 when
    the PC is not on any network."""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.0.2.1", 9))  # TEST-NET: only picks the outbound interface
            return s.getsockname()[0]
        finally:
            s.close()
    except OSError:
        return "127.0.0.1"


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False   # on Windows SO_REUSEADDR would let two servers share a port; fail clearly instead
    request_queue_size = 32
    state: ServeState

    def handle_error(self, request, client_address) -> None:
        """A failed TLS handshake (a plain-http client, a scanner) is an event, not a traceback on stderr."""
        import sys
        e = sys.exc_info()[1]
        if isinstance(e, (ssl.SSLError, ConnectionError, OSError)):
            self.state.event("tls", f"{client_address[0]}: {e}")
            return
        super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "VidGrab"
    sys_version = ""
    server: _Server

    # ---------------------------------------------------------------- plumbing
    @property
    def st(self) -> ServeState:
        return self.server.state

    @property
    def ip(self) -> str:
        return self.client_address[0]

    def setup(self) -> None:
        """The TLS handshake happens here, on the request's own thread, so a slow or bogus client never holds up
        accept(); a failed handshake ends this request only."""
        if isinstance(self.request, ssl.SSLSocket):
            self.request.do_handshake()      # raises ssl.SSLError -> _Server.handle_error, connection closed
        super().setup()

    def log_message(self, fmt: str, *args) -> None:  # quiet: the GUI shows sign-ins, not every request
        self.st.event("access", f"{self.ip} {fmt % args}")

    def _headers(self, status: int, ctype: str, length: int | None = None, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")  # not no-referrer: Chromium would then post Origin: null
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data:; media-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "script-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
        self._headers(status, ctype, len(body), extra)
        if self.command != "HEAD":
            self._write(body)

    def _write(self, data: bytes) -> bool:
        try:
            self.wfile.write(data)
            return True
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            self.close_connection = True
            return False

    def _json(self, status: int, obj) -> None:
        self._send(status, json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8",
                   {"Cache-Control": "no-store"})

    def _text(self, status: int, text: str) -> None:
        self._send(status, text.encode("utf-8"), "text/plain; charset=utf-8", {"Cache-Control": "no-store"})

    def _redirect(self, where: str, status: int = HTTPStatus.SEE_OTHER) -> None:
        self._send(status, b"", "text/plain", {"Location": where, "Cache-Control": "no-store"})

    def _cookie_token(self) -> str | None:
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        try:
            c = SimpleCookie()
            c.load(raw)
            m = c.get(COOKIE)
            return m.value if m else None
        except Exception:
            return None

    def _session(self) -> auth.Session | None:
        return self.st.sessions.check(self._cookie_token())

    def _set_cookie(self, token: str, max_age: int) -> dict:
        v = f"{COOKIE}={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age={max_age}"
        if self.st.tls:
            v += "; Secure"          # never sent over plain http, even if someone types http:// by mistake
        return {"Set-Cookie": v}

    def _same_origin(self) -> bool:
        """POSTs must come from this page: an Origin (or Referer) from another host is refused."""
        host = (self.headers.get("Host") or "").strip().lower()
        for h in ("Origin", "Referer"):
            v = self.headers.get(h)
            if v:
                return (urlsplit(v).netloc or "").lower() == host
        return True  # no Origin at all (curl-style): SameSite=Strict already keeps a browser from doing this

    def _read_body(self, limit: int) -> bytes | None:
        """The request body, consumed whole (on keep-alive an unread body would corrupt the next request).
        None when it is bigger than `limit`: it is then not read and the connection closes after the reply."""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0:
            return b""
        if n > limit:
            self.close_connection = True
            return None
        return self.rfile.read(n)

    # ---------------------------------------------------------------- dispatch
    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        try:
            self._get()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except Exception as e:  # never take the server down
            self.st.event("error", f"{self.path}: {e}\n{traceback.format_exc()}")
            try:
                self._text(HTTPStatus.INTERNAL_SERVER_ERROR, "Something went wrong on the server.")
            except Exception:
                self.close_connection = True

    def do_POST(self) -> None:
        try:
            self._post()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except Exception as e:
            self.st.event("error", f"{self.path}: {e}\n{traceback.format_exc()}")
            try:
                self._text(HTTPStatus.INTERNAL_SERVER_ERROR, "Something went wrong on the server.")
            except Exception:
                self.close_connection = True

    def _get(self) -> None:
        path = urlsplit(self.path).path
        if path.startswith("/static/"):
            return self._static(path[len("/static/"):])
        if path == "/favicon.ico":
            return self._file(self.st.cfg.web_dir / "icon-192.png", "image/png", cache=86400)
        if path == "/manifest.webmanifest":
            return self._file(self.st.cfg.web_dir / "manifest.webmanifest", _WEB_MIME[".webmanifest"], cache=3600)
        if path == "/login":
            if self._session():
                return self._redirect("/")
            return self._login_page()
        # everything below needs a signed-in browser
        s = self._session()
        if s is None:
            if path.startswith(("/api/", "/video/", "/poster/", "/strip/", "/frame/")):
                return self._json(HTTPStatus.UNAUTHORIZED, {"error": "sign in"})
            return self._redirect("/login", HTTPStatus.FOUND)
        if path == "/":
            return self._file(self.st.cfg.web_dir / "index.html", _WEB_MIME[".html"], cache=0)
        if path == "/api/videos":
            return self._api_videos(s)
        if path == "/api/me":
            return self._json(HTTPStatus.OK, {"user": s.user, "viewers": len(self.st.sessions.active())})
        if path == "/api/notes":
            return self._api_notes_get()
        if path == "/api/frames":
            d = frames_file.load(self.st.cfg.library_root, self.st.catalog.get())
            d["progress"] = self.st.catalog.meta().get("frames_progress")   # [done, total] while extracting
            return self._json(HTTPStatus.OK, d)
        if path == "/api/library":
            return self._api_library()
        if path == "/api/cast":
            return self._json(HTTPStatus.OK, self._cast_json())
        if path == "/api/browse":
            if self.st.library is None:
                return self._json(HTTPStatus.NOT_FOUND, {"error": "not available"})
            qs = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
            return self._json(HTTPStatus.OK, library_sheet.listing(qs.get("path", [""])[0]))
        if path.startswith("/frame/"):
            from urllib.parse import unquote
            pic = frames_file.frame_path(self.st.cfg.library_root, unquote(path[len("/frame/"):]))
            if pic is None:
                return self._text(HTTPStatus.NOT_FOUND, "No such frame.")
            return self._file(pic, IMAGE_MIME.get(pic.suffix.lower(), "image/jpeg"), cache=1)
        m = _ID.match(path)
        if m:
            kind, row = m.group(1), self.st.catalog.by_id(int(m.group(2)))
            if row is None:
                return self._text(HTTPStatus.NOT_FOUND, "No such video.")
            if kind == "video":
                if not row.playable:
                    return self._text(HTTPStatus.NOT_FOUND, "Not downloaded yet.")
                return self._video(Path(row.path), row.mime)
            if kind == "poster":
                return self._poster(row)
            built = strip_for(row, self.st.cfg.strips_dir, self.st.cfg.ffmpeg)
            if built is None:
                return self._json(HTTPStatus.NOT_FOUND, {"error": "no preview"})
            sheet, plan = built
            if kind == "api/strip":
                return self._json(HTTPStatus.OK, {"url": f"/strip/{row.id}", **plan.to_json()})
            return self._file(sheet, "image/jpeg", cache=3600)
        self._text(HTTPStatus.NOT_FOUND, "Not found.")

    def _post(self) -> None:
        path = urlsplit(self.path).path
        limit = notes_file.MAX_BYTES + 4096 if path == "/api/notes" else MAX_FORM
        body = self._read_body(limit)   # always first: on keep-alive an unread body would corrupt the next request
        if not self._same_origin():
            return self._text(HTTPStatus.FORBIDDEN, "Cross-site request refused.")
        if path == "/login":
            raw = (body or b"").decode("utf-8", errors="replace")
            return self._login_post({k: v[0] for k, v in parse_qs(raw, keep_blank_values=True).items()})
        if path == "/logout":
            self.st.sessions.revoke(self._cookie_token())
            return self._send(HTTPStatus.SEE_OTHER, b"", "text/plain",
                              {"Location": "/login", **self._set_cookie("", 0), "Cache-Control": "no-store"})
        if path == "/api/notes":
            if self._session() is None:
                return self._json(HTTPStatus.UNAUTHORIZED, {"error": "sign in"})
            return self._api_notes_post(body)
        if path == "/api/library/folder":
            if self._session() is None:
                return self._json(HTTPStatus.UNAUTHORIZED, {"error": "sign in"})
            return self._api_library_post(path, body)
        if path in ("/api/cast/search", "/api/cast/play", "/api/cast/control"):
            if self._session() is None:
                return self._json(HTTPStatus.UNAUTHORIZED, {"error": "sign in"})
            return self._api_cast_post(path, body)
        if path in ("/api/video/favorite", "/api/video/rename", "/api/video/delete"):
            if self._session() is None:
                return self._json(HTTPStatus.UNAUTHORIZED, {"error": "sign in"})
            return self._api_video_post(path, body)
        self._text(HTTPStatus.NOT_FOUND, "Not found.")

    # ---------------------------------------------------------------- where the videos are (serve/library.py)
    def _api_library(self) -> None:
        """The sheet's facts: the folder and whether it is there, plus how many videos the page can play.
        Without a bridge (the terminal runner) the page is told the sheet is not available and never shows it."""
        lib = self.st.library
        if lib is None:
            return self._json(HTTPStatus.OK, {"available": False})
        try:
            d = dict(lib.state())
        except Exception as e:   # the app's fault, never the request's: say so, keep serving
            self.st.event("error", f"/api/library: {e}\n{traceback.format_exc()}")
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Could not read where the videos are."})
        d["available"] = True
        d["videos"] = sum(1 for r in self.st.catalog.get() if r.playable)
        self._json(HTTPStatus.OK, d)

    def _api_library_post(self, path: str, body: bytes | None) -> None:
        """A change asked for from the phone, handed to the app ('' back = queued; else why it was refused)."""
        lib = self.st.library
        if lib is None:
            return self._json(HTTPStatus.NOT_FOUND, {"error": "Not available: the page is served from a terminal."})
        if body is None:
            return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "bad request"})
        try:
            d = json.loads((body or b"{}").decode("utf-8"))
            if not isinstance(d, dict):
                raise ValueError
        except (ValueError, AttributeError):
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "bad request"})
        try:
            why = lib.set_folder(str(d.get("path", "")))
            if not why:
                self.st.event("library", f"{self.ip} picked the output folder")
        except Exception as e:
            self.st.event("error", f"{path}: {e}\n{traceback.format_exc()}")
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Something went wrong on the PC."})
        if why:
            return self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": why})
        self._json(HTTPStatus.OK, {"ok": True})

    # ---------------------------------------------------------------- casting to a TV from the phone (vidgrab/cast)
    def _cast_json(self) -> dict:
        """What the phone's Cast sheet shows. The PC does the casting: it finds the televisions on its own network
        and sends the video; the phone only picks and is the remote. The video's link and file never go out."""
        r = self.st.caster
        if r is None:
            return {"available": False}
        r.poll()                                  # asks the device where it is (a no-op when nothing is cast)
        st, dev = r.status, r.device
        return {"available": True, "searching": bool(r.searching),
                "devices": [{"key": d.key, "name": d.name, "kind": d.kind, "model": d.model,
                             "formats": list(d.sinks)} for d in list(r.devices)],
                "active": bool(r.active), "device": dev.name if dev else "", "device_key": dev.key if dev else "",
                "title": r.title if r.active else "", "video": r.tag if r.active else None,
                "state": st.state, "position": round(float(st.position), 1), "duration": round(float(st.duration), 1),
                "volume": int(st.volume), "speed": int(r.speed) if r.active else 1,
                "busy": r.busy, "note": r.note, "error": r.error}

    def _api_cast_post(self, path: str, body: bytes | None) -> None:
        r = self.st.caster
        if r is None:
            return self._json(HTTPStatus.NOT_FOUND, {"error": "Casting is not available."})
        try:
            d = json.loads((body or b"{}").decode("utf-8") or "{}")
            if not isinstance(d, dict):
                raise ValueError
        except (ValueError, AttributeError):
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "bad request"})
        if path == "/api/cast/search":
            r.search()
            return self._json(HTTPStatus.OK, {"ok": True})
        if path == "/api/cast/play":
            try:
                row = self.st.catalog.by_id(int(d.get("id")))
                start = max(0.0, float(d.get("start") or 0))
            except (TypeError, ValueError):
                return self._json(HTTPStatus.BAD_REQUEST, {"error": "bad request"})
            if row is None or not row.playable:
                return self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "That video is not on the PC (yet)."})
            dev = next((x for x in list(r.devices) if x.key == d.get("device")), None)
            if dev is None:      # only a device the PC itself found: the phone never names an address
                return self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "That TV is no longer found. Search again."})
            if start >= max(0.0, float(row.duration or 0) - 5):
                start = 0.0
            r.cast(dev, row.path, row.title, float(row.duration or 0.0), start, tag=row.id)
            self.st.event("cast", f"{self.ip} cast a video to {dev.name}")
            return self._json(HTTPStatus.OK, {"ok": True})
        action, value = d.get("action"), d.get("value")
        try:
            if action == "pause":
                r.pause()
            elif action == "resume":
                r.resume()
            elif action == "toggle":
                r.toggle()
            elif action == "seek":
                r.seek(float(value))
            elif action == "nudge":
                r.nudge(max(-600.0, min(600.0, float(value))))
            elif action == "speed":              # fast forward: 1 (normal), 2, 4 or 8
                r.set_speed(int(float(value)))
            elif action == "volume":
                r.set_volume(max(0, min(100, int(float(value)))))
            elif action == "stop":
                r.stop()
            else:
                return self._json(HTTPStatus.BAD_REQUEST, {"error": "bad request"})
        except (TypeError, ValueError):
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "bad request"})
        self._json(HTTPStatus.OK, {"ok": True})

    # ---------------------------------------------------------------- star / rename / delete (serve/edits.py)
    def _api_video_post(self, path: str, body: bytes | None) -> None:
        """A change to one video, asked for from the page and done by the app's editor ('' back = done). The video
        is named by its row id; a name typed for a rename is cleaned into a file name here and again by the app."""
        ed = self.st.editor
        if ed is None:
            return self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "This page is read-only here."})
        try:
            d = json.loads((body or b"{}").decode("utf-8") or "{}")
            if not isinstance(d, dict):
                raise ValueError
            vid = int(d.get("id"))
        except (ValueError, TypeError, AttributeError):
            return self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": "bad request"})
        row = self.st.catalog.by_id(vid)
        if row is None:
            return self._json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "That video is no longer in the list."})
        what = path.rsplit("/", 1)[1]
        name = ""
        if what == "rename":
            name, why = edits.clean_name(d.get("name"))
            if why:
                return self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": why})
        if what in ("rename", "delete"):
            r = self.st.caster   # the PC is sending this very file to a TV: let go of it first, or Windows refuses
            if r is not None and getattr(r, "active", False) and getattr(r, "tag", None) == vid:
                r.halt()
        try:
            if what == "favorite":
                why = ed.favorite(vid, bool(d.get("on")))
            elif what == "rename":
                why = ed.rename(vid, name)
            else:
                why = ed.delete(vid)
        except Exception as e:
            self.st.event("error", f"{path}: {e}\n{traceback.format_exc()}")
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "error": "Something went wrong on the PC."})
        if why:
            return self._json(HTTPStatus.CONFLICT, {"ok": False, "error": why})
        if what != "favorite":   # no names in the event: the Serve window's list is on the PC's screen
            self.st.event("edit", f"{self.ip} {'renamed' if what == 'rename' else 'deleted'} a video")
        self._json(HTTPStatus.OK, {"ok": True})

    # ---------------------------------------------------------------- the queue + notes
    def _api_videos(self, s: auth.Session) -> None:
        rows = self.st.catalog.get()            # queue order (the desktop's default)
        active = any(r.section in ("Downloading", "Queued") for r in rows)
        out = []
        for r in rows:
            j = r.to_json()
            j["picture"] = r.playable or self.st.catalog.has_thumb(r.id)   # else the card keeps its monogram
            out.append(j)
        meta = self.st.catalog.meta()
        self._json(HTTPStatus.OK, {"rows": out, "count": len(rows), "user": s.user,
                                   "title": self.st.cfg.title, "active": active,
                                   "notes": self.st.cfg.notes_path is not None,
                                   "edit": self.st.editor is not None,   # star / rename / delete are offered
                                   # the PC reading its library: [checked, total] while it runs, else null
                                   "scan": meta.get("library_scan")})

    def _api_notes_get(self) -> None:
        p = self.st.cfg.notes_path
        if p is None:
            return self._json(HTTPStatus.NOT_FOUND, {"error": "no notes file"})
        try:
            text, mtime = notes_file.read(p)
        except OSError as e:
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Could not read the notes: {e}"})
        self._json(HTTPStatus.OK, {"text": text, "mtime": mtime, "name": p.name})

    def _api_notes_post(self, body: bytes | None) -> None:
        p = self.st.cfg.notes_path
        if p is None:
            return self._json(HTTPStatus.NOT_FOUND, {"error": "no notes file"})
        if body is None:
            return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "The notes are too large to save."})
        try:
            d = json.loads(body.decode("utf-8"))
            text = str(d.get("text", ""))
            base = d.get("mtime")
            base = float(base) if base is not None else None
        except (ValueError, AttributeError, TypeError):
            return self._json(HTTPStatus.BAD_REQUEST, {"error": "bad request"})
        if len(text.encode("utf-8")) > notes_file.MAX_BYTES:
            return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "The notes are too large to save."})
        try:
            saved, current, mtime = notes_file.write(p, text, base)
        except OSError as e:
            return self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": f"Could not save the notes: {e}"})
        if not saved:
            return self._json(HTTPStatus.CONFLICT, {"error": "The notes changed on the PC meanwhile.",
                                                    "text": current, "mtime": mtime})
        self.st.event("notes", f"Notes saved from {self.ip}")
        self._json(HTTPStatus.OK, {"ok": True, "mtime": mtime})

    # ---------------------------------------------------------------- sign-in
    def _login_page(self, error: str = "", status: int = HTTPStatus.OK, wait: float = 0.0) -> None:
        try:
            page = (self.st.cfg.web_dir / "login.html").read_text(encoding="utf-8")
        except OSError:
            return self._text(HTTPStatus.INTERNAL_SERVER_ERROR, "login page missing")
        msg = html.escape(error)
        if wait > 0:
            msg = html.escape(f"Too many wrong passwords. Try again in {int(wait + 0.999)} s.")
        page = page.replace("{{error}}", f'<p class="error" role="alert">{msg}</p>' if msg else "")
        page = page.replace("{{title}}", html.escape(self.st.cfg.title))
        self._send(status, page.encode("utf-8"), _WEB_MIME[".html"], {"Cache-Control": "no-store"})

    def _login_post(self, form: dict[str, str]) -> None:
        cfg = self.st.cfg
        user, pw = form.get("user", "").strip(), form.get("password", "")
        if not cfg.user or not cfg.password_hash:
            return self._login_page("Serving is not set up: set a user and password in VidGrab's Settings.",
                                    HTTPStatus.SERVICE_UNAVAILABLE)
        wait = self.st.guard.wait_s(self.ip)
        if wait > 0:
            self.st.event("locked", f"{self.ip} is locked out for {int(wait)} s")
            return self._login_page("", HTTPStatus.TOO_MANY_REQUESTS, wait)
        ok_user = auth.hmac.compare_digest(user.encode("utf-8"), cfg.user.encode("utf-8"))
        ok_pw = auth.verify_password(pw, cfg.password_hash)   # always runs, so timing says nothing about the name
        if not (ok_user and ok_pw):
            imposed = self.st.guard.failed(self.ip)
            self.st.event("fail", f"Wrong sign-in from {self.ip} (user '{user[:32]}')"
                          + (f"; locked out for {int(imposed)} s" if imposed else ""))
            if imposed:
                return self._login_page("", HTTPStatus.TOO_MANY_REQUESTS, imposed)
            return self._login_page("Wrong user name or password.", HTTPStatus.UNAUTHORIZED)
        self.st.guard.succeeded(self.ip)
        token = self.st.sessions.issue(cfg.user, self.ip)
        self.st.event("login", f"{cfg.user} signed in from {self.ip}")
        self._send(HTTPStatus.SEE_OTHER, b"", "text/plain",
                   {"Location": "/", **self._set_cookie(token, int(cfg.session_ttl_s)), "Cache-Control": "no-store"})

    # ---------------------------------------------------------------- files
    def _static(self, rel: str) -> None:
        if rel.startswith("fonts/"):
            name = rel[len("fonts/"):]
            base = self.st.cfg.fonts_dir
        else:
            name, base = rel, self.st.cfg.web_dir
        if not _STATIC_OK.match(name) or name in ("index.html", "login.html") or name.startswith("."):
            return self._text(HTTPStatus.NOT_FOUND, "Not found.")
        f = base / name
        if not f.is_file():
            return self._text(HTTPStatus.NOT_FOUND, "Not found.")
        ctype = _WEB_MIME.get(f.suffix.lower()) or mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        self._file(f, ctype, cache=86400)

    def _file(self, path: Path, ctype: str, cache: int) -> None:
        """A file from disk. cache > 0 means 'keep a copy but revalidate' (ETag from mtime + size, 304 when the
        phone's copy is current): a page file updated with the app, or a poster whose row id is reused by a later
        run, is never shown stale. cache == 0 means no-store (the HTML, which changes per sign-in state)."""
        try:
            st = path.stat()
            etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
            if cache and self.headers.get("If-None-Match") == etag:
                return self._send(HTTPStatus.NOT_MODIFIED, b"", ctype, {"ETag": etag, "Cache-Control": "private, no-cache"})
            data = path.read_bytes()
        except OSError:
            return self._text(HTTPStatus.NOT_FOUND, "Not found.")
        extra = {"Cache-Control": "private, no-cache", "ETag": etag} if cache else {"Cache-Control": "no-store"}
        self._send(HTTPStatus.OK, data, ctype, extra)

    def _poster(self, row) -> None:
        """The sidecar or extracted frame for a downloaded video; for a row still queued or downloading, the
        thumbnail the desktop fetched for it (pushed along with the catalog, memory only)."""
        if row.playable:
            pic = poster_for(row, self.st.cfg.cache_dir, self.st.cfg.ffmpeg)
            if pic is not None:
                return self._file(pic, IMAGE_MIME.get(pic.suffix.lower(), "image/jpeg"), cache=3600)
        data = self.st.catalog.thumb(row.id)
        if data:
            etag = f'"{hashlib.sha1(data).hexdigest()[:20]}"'
            if self.headers.get("If-None-Match") == etag:
                return self._send(HTTPStatus.NOT_MODIFIED, b"", image_mime(data), {"ETag": etag, "Cache-Control": "private, no-cache"})
            return self._send(HTTPStatus.OK, data, image_mime(data), {"Cache-Control": "private, no-cache", "ETag": etag})
        self._text(HTTPStatus.NOT_FOUND, "No picture.")

    def _video(self, path: Path, mime: str) -> None:
        """The file, whole or a byte range (206). Phones probe with 'bytes=0-1' first, then seek with open ranges."""
        try:
            size = path.stat().st_size
            f = open(path, "rb")
        except OSError:
            return self._text(HTTPStatus.NOT_FOUND, "The file is no longer there.")
        with f:
            start, end, status = 0, size - 1, HTTPStatus.OK
            rng = (self.headers.get("Range") or "").strip()
            if rng:
                m = _RANGE.match(rng)
                a, b = (m.group(1), m.group(2)) if m else ("", "")
                bad = m is None or (a == "" and b == "")
                if not bad and a == "":                    # suffix: the last N bytes
                    n = int(b)
                    bad = n == 0
                    start = max(0, size - n)
                elif not bad:
                    start = int(a)
                    end = min(int(b), size - 1) if b else size - 1
                    bad = start >= size or start > end
                if bad or size == 0:
                    self._send(416, b"", "text/plain",  # Range Not Satisfiable (no enum name in 3.12)
                               {"Content-Range": f"bytes */{size}", "Accept-Ranges": "bytes"})
                    return
                status = HTTPStatus.PARTIAL_CONTENT
            length = end - start + 1 if size else 0
            extra = {"Accept-Ranges": "bytes", "Content-Disposition": "inline", "Cache-Control": "private, max-age=0"}
            if status == HTTPStatus.PARTIAL_CONTENT:
                extra["Content-Range"] = f"bytes {start}-{end}/{size}"
            self._headers(status, mime, length, extra)
            if self.command == "HEAD":
                return
            f.seek(start)
            left = length
            while left > 0:
                chunk = f.read(min(CHUNK, left))
                if not chunk or not self._write(chunk):
                    break
                left -= len(chunk)


class VidGrabServer:
    """Start/stop wrapper the GUI (and the CLI) use. `url` is what to type on the phone."""

    def __init__(self, cfg: ServeConfig, catalog: Catalog, on_event: Callable[[str, str], None] | None = None,
                 library=None, caster=None, editor=None):
        self.cfg = cfg
        self.state = ServeState(cfg, catalog, auth.SessionStore(cfg.session_ttl_s), auth.LoginGuard(), on_event,
                                library=library,   # library: a serve/library.LibraryBridge (the GUI's ui/remote.py)
                                caster=caster,     # caster: the app's cast/remote.Remote (the phone casts to a TV)
                                editor=editor)     # editor: a serve/edits.Editor (star / rename / delete a video)
        self._srv: _Server | None = None
        self._thread: threading.Thread | None = None
        self._ctx: ssl.SSLContext | None = None
        self.host = ""
        self.port = 0

    @property
    def running(self) -> bool:
        return self._srv is not None

    @property
    def tls(self) -> bool:
        return self.state.tls

    @property
    def url(self) -> str:
        if not self.running:
            return ""
        scheme = "https" if self.state.tls else "http"
        if self.state.tls and self.cfg.dns_name:
            return f"{scheme}://{self.cfg.dns_name}:{self.port}"
        shown = self.host
        if shown == "0.0.0.0":
            shown = lan_ipv4()
        return f"{scheme}://{shown}:{self.port}"

    def viewers(self) -> int:
        return len(self.state.sessions.active())

    def start(self) -> str:
        if self.running:
            return self.url
        host = bind_address(self.cfg)
        try:
            srv = _Server((host, int(self.cfg.port)), Handler)
        except OSError as e:
            if getattr(e, "winerror", None) in (10048, 10013) or getattr(e, "errno", None) in (98, 48):
                raise OSError(f"Port {self.cfg.port} is already in use on {host}. Pick another port in the Serve "
                              "window.") from e
            raise OSError(f"Could not listen on {host}:{self.cfg.port}: {e}") from e
        if self.cfg.certfile and self.cfg.keyfile:
            try:
                ctx = make_context(self.cfg.certfile, self.cfg.keyfile)
                # the handshake is deferred to Handler.setup(), on the request thread
                srv.socket = ctx.wrap_socket(srv.socket, server_side=True, do_handshake_on_connect=False)
            except (ssl.SSLError, OSError) as e:
                srv.server_close()
                raise OSError(f"Could not use the HTTPS certificate: {e}") from e
            self._ctx, self.state.tls = ctx, True
        srv.state = self.state
        self._srv = srv
        self.host, self.port = srv.server_address[0], srv.server_address[1]
        self._thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.25},
                                        name="vidgrab-serve", daemon=True)
        self._thread.start()
        return self.url

    def stop(self, timeout: float = 5.0) -> None:
        srv, th = self._srv, self._thread
        self._srv, self._thread = None, None
        if srv is None:
            return
        srv.shutdown()          # returns once serve_forever() has exited
        srv.server_close()
        if th is not None:
            th.join(timeout)
        self.state.sessions.clear()   # a stopped server forgets every signed-in browser
        self._ctx, self.state.tls = None, False

    def sign_out_all(self) -> None:
        self.state.sessions.clear()
