"""Rank the surviving candidates: the page's main player first."""
from __future__ import annotations

import re
from urllib.parse import urlsplit

from .candidates import Candidate, Page

KNOWN_CDN = ("cloudfront.net", "akamaized.net", "akamaihd.net", "fastly.net", "cloudflarestream.com",
             "videodelivery.net", "jwpcdn.com", "jwplayer.com", "jwplatform.com", "vimeocdn.com", "googlevideo.com",
             "brightcovecdn.com", "brightcove.com", "wistia.com", "wistia.net", "mux.com", "cdn77.org", "b-cdn.net",
             "bunnycdn.com", "azureedge.net", "llnwd.net", "edgecastcdn.net", "hwcdn.net", "streamable.com",
             "dmcdn.net", "ttvnw.net", "fbcdn.net", "cdninstagram.com", "tiktokcdn.com", "redd.it", "vidyard.com",
             "kaltura.com", "cloudinary.com", "amazonaws.com", "storage.googleapis.com", "backblazeb2.com",
             "digitaloceanspaces.com", "cdn.videvo.net", "archive.org")
KIND_W = {"mp4": 10, "hls": 8, "dash": 7, "webm": 6, "mkv": 5, "mov": 4, "video": 3, "other": 0}
SRC_W = {"kvs": 50, "deep": 50, "mediadef": 50, "jsonld": 40, "og:video": 35, "video": 30, "source": 30, "twitter:player:stream": 25,
         "playlist": 25, "schema": 20, "script": 15, "script-b64": 12, "regex": 8}
_NEG = re.compile(r"preview|teaser|trailer|sample|bumper|thumb|sprite|intro|outro|logo|loop|placeholder|blank", re.I)
_QUAL = re.compile(r"2160|1440|1080|720|\bhd\b|high|master", re.I)
_SLD = {"co", "com", "org", "net", "ac", "gov", "edu", "or", "ne"}


def registered(host: str | None) -> str:
    labels = (host or "").lower().split(".")
    if len(labels) >= 3 and labels[-2] in _SLD and len(labels[-1]) == 2:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def is_cdn(host: str | None) -> bool:
    h = (host or "").lower()
    return any(h == c or h.endswith("." + c) for c in KNOWN_CDN)


def score(c: Candidate, page: Page | None, min_duration_s: int) -> float:
    s = float(KIND_W.get(c.kind, 0))
    s += max((SRC_W.get(x, 0) for x in c.sources), default=0) + 5 * max(0, len(c.sources) - 1)
    if page and (c.url in page.og_video or c.url in page.jsonld_video):
        s += 20
    if c.area >= 640 * 360:
        s += 15
    elif c.area >= 400 * 225:
        s += 8
    host = urlsplit(c.url).hostname
    if page and (registered(host) == registered(urlsplit(page.url).hostname) or is_cdn(host)):
        s += 10
    if c.duration_s is not None:
        s += 10 if c.duration_s >= min_duration_s else -20
    if c.controls:
        s += 5
    if c.autoplay and c.muted:
        s -= 5
    if _NEG.search(urlsplit(c.url).path):
        s -= 10
    if _QUAL.search(c.url):
        s += 3
    return s


def rank(cands: list[Candidate], page: Page | None, min_duration_s: int = 30) -> list[Candidate]:
    for c in cands:
        c.score = score(c, page, min_duration_s)
    return sorted(cands, key=lambda c: (-c.score, -c.area, -(c.height or 0), -(c.duration_s or 0), c.url))
