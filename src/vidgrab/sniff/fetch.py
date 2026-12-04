"""HTTP fetching for the page sniff: desktop Chrome UA, Referer, timeouts, no persisted cookies.

The cookie jar is cleared before and after every request, so nothing from one page leaks
into the next and nothing is ever written to disk (incognito).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit

import requests

from ..core.urls import UA

PAGE_TIMEOUT = 20            # seconds (connect and read)
MAX_PAGE_BYTES = 3_000_000   # larger pages are truncated
PROBE_BYTES = 65_536         # first bytes of a media URL: enough for magic / VAST / HTML sniffing

ACCEPT_PAGE = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
ACCEPT_MEDIA = "*/*"
_CHARSET = re.compile(r"charset=([\w-]+)", re.I)


@dataclass
class Fetched:
    url: str                   # final URL after redirects
    status: int = 0            # 0 = transport error, see .error
    content_type: str = ""     # lower-case media type without parameters
    headers: dict = field(default_factory=dict)  # lower-case keys
    body: bytes = b""
    encoding: str = ""         # charset declared in the Content-Type header, if any
    error: str = ""

    @property
    def ok(self) -> bool:
        return not self.error and 200 <= self.status < 300

    @property
    def text(self) -> str:
        for enc in (self.encoding, "utf-8"):
            if enc:
                try:
                    return self.body.decode(enc)
                except (UnicodeDecodeError, LookupError):
                    pass
        return self.body.decode("latin-1", "replace")


def origin_of(url: str) -> str:
    p = urlsplit(url)
    return urlunsplit((p.scheme or "https", p.netloc, "/", "", ""))


def headers_for(url: str, referer: str | None = None, media: bool = False) -> dict[str, str]:
    return {
        "User-Agent": UA,
        "Accept": ACCEPT_MEDIA if media else ACCEPT_PAGE,
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": referer or origin_of(url),
    }


def new_session(proxy: str | None = None) -> requests.Session:
    s = requests.Session()
    s.headers.clear()
    if proxy:
        s.proxies = {"http": proxy, "https": proxy}
    return s


def _read(r: requests.Response, limit: int) -> bytes:
    buf = bytearray()
    for chunk in r.iter_content(1 << 15):
        buf += chunk
        if len(buf) >= limit:
            break
    return bytes(buf[:limit])


def _get(session: requests.Session, url: str, headers: dict, timeout: float, limit: int,
         extra: dict | None = None) -> Fetched:
    session.cookies.clear()
    h = dict(headers)
    h.update(extra or {})
    try:
        with session.get(url, headers=h, timeout=timeout, stream=True, allow_redirects=True) as r:
            ct_full = r.headers.get("content-type") or ""
            ct = ct_full.split(";")[0].strip().lower()
            m = _CHARSET.search(ct_full)
            body = _read(r, limit)
            return Fetched(r.url, r.status_code, ct, {k.lower(): v for k, v in r.headers.items()}, body,
                           m.group(1) if m else "")
    except requests.RequestException as e:
        return Fetched(url, 0, error=f"{type(e).__name__}: {e}"[:200])
    finally:
        session.cookies.clear()


def fetch_page(url: str, referer: str | None = None, timeout: float = PAGE_TIMEOUT,
               session: requests.Session | None = None, proxy: str | None = None) -> Fetched:
    """GET a page (or a manifest) with browser-like headers; at most MAX_PAGE_BYTES."""
    return _get(session or new_session(proxy), url, headers_for(url, referer), timeout, MAX_PAGE_BYTES)


def get_raw(url: str, headers: dict[str, str], timeout: float = PAGE_TIMEOUT,
            session: requests.Session | None = None, proxy: str | None = None,
            limit: int = MAX_PAGE_BYTES) -> Fetched:
    """GET with caller-supplied headers (site handlers: own UA, per-request cookie). Jar still cleared."""
    return _get(session or new_session(proxy), url, headers, timeout, limit)


def probe_url(url: str, referer: str | None = None, timeout: float = PAGE_TIMEOUT,
              session: requests.Session | None = None, proxy: str | None = None) -> Fetched:
    """First PROBE_BYTES of a media URL (Range request) for magic / VAST / HTML sniffing."""
    return _get(session or new_session(proxy), url, headers_for(url, referer, media=True), timeout,
                PROBE_BYTES, extra={"Range": f"bytes=0-{PROBE_BYTES - 1}"})


def total_size(f: Fetched) -> int | None:
    """Full size from Content-Range (206) or Content-Length (200)."""
    cr = f.headers.get("content-range", "")
    if "/" in cr:
        tail = cr.rsplit("/", 1)[1].strip()
        if tail.isdigit():
            return int(tail)
    if f.status == 200:
        cl = f.headers.get("content-length", "")
        if cl.isdigit():
            return int(cl)
    return None
