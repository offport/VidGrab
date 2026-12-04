"""Ad / GIF protection: reject candidates and iframes before download, each with a reason for the log.

Static rules (no network): bundled ad/tracker host list, ad path patterns, .gif/.gifv/.webp,
<video autoplay muted loop> without controls, ad/sponsor/promo/taboola/outbrain ancestors,
declared size under 200 px. Probe rules (first bytes of the response): VAST/VMAP XML,
GIF / animated-webp magic, HTML instead of media, tiny files.
"""
from __future__ import annotations

import re
import sys
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from .candidates import Candidate, Frame

MIN_PX = 200
MIN_MEDIA_BYTES = 20_000

AD_PATH_RE = re.compile(
    r"(^|/)ads?(/|$|\?)"
    r"|(^|[/_.=-])ad[-_]?(tag|serv|unit|slot|frame|roll|vid|player|break|call|request|manager)s?"
    r"|(^|[/_.=?&-])(vast|vmap|vpaid)([/_.=&-]|$)"
    r"|(pre|mid|post)[-_]?roll"
    r"|adserver|pagead|adsystem|adsbygoogle|/advert|/sponsored/|doubleclick|googlesyndication"
    r"|/track(ing)?/|/pixel[./]|/beacon[./]|output=vast|ad_type=|adunit=",
    re.I)
AD_TOKENS = frozenset("""ad ads advert adverts advertisement advertisements advertising advertorial adsbygoogle adslot adunit
adwrap adwrapper adcontainer adbox adbanner adholder adspace adzone adrow adcol sponsor sponsored sponsors sponsorship
sponsorlabel promo promos promoted promotion promotional taboola outbrain dfp doubleclick googlead googleads gpt adx mgid
revcontent zergnet nativo teads prebid adsense adchoices""".split())
VAST_RE = re.compile(rb"<\s*(VAST|vmap:VMAP|VMAP)[\s>]", re.I)
VAST_URL_RE = re.compile(r"(^|[/_.=?&-])(vast|vmap|vpaid)([/_.=&-]|$)|output=vast", re.I)
HTML_RE = re.compile(rb"^\s*(<!doctype\s+html|<html|<head|<body|<\?xml[^>]*>\s*<html)", re.I)
_URL_NEG = re.compile(r"preview|teaser|trailer|sample|bumper|thumb|sprite|intro|outro|logo|loop|placeholder", re.I)


def data_dir() -> Path:
    """./data at the repo root, or the PyInstaller bundle dir when frozen."""
    base = getattr(sys, "_MEIPASS", None)
    return Path(base) / "data" if base else Path(__file__).resolve().parents[3] / "data"


class AdHosts:
    """Host set with parent-domain matching: 's0.2mdn.net' matches '2mdn.net'."""

    def __init__(self, hosts: set[str]):
        self.hosts = {h.lower().strip(".") for h in hosts if h}

    @classmethod
    def from_file(cls, path: Path) -> "AdHosts":
        hosts: set[str] = set()
        try:
            for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.split("#", 1)[0].strip().lower()
                if line:
                    hosts.add(line.split()[-1])  # tolerate "0.0.0.0 host" hosts-file lines
        except OSError:
            pass
        return cls(hosts)

    def match(self, host: str | None) -> str | None:
        if not host:
            return None
        labels = host.lower().strip(".").split(".")
        for i in range(len(labels) - 1):
            cand = ".".join(labels[i:])
            if cand in self.hosts:
                return cand
        return None

    def __len__(self) -> int:
        return len(self.hosts)


@lru_cache(maxsize=1)
def load_hosts() -> AdHosts:
    return AdHosts.from_file(data_dir() / "ad_domains.txt")


def ancestor_hit(tokens: str) -> str | None:
    for t in tokens.split():
        if t in AD_TOKENS:
            return t
    return None


def path_hit(url: str) -> bool:
    p = urlsplit(url)
    return bool(AD_PATH_RE.search(p.path + ("?" + p.query if p.query else "")))


def too_small(w: int | None, h: int | None) -> bool:
    return (w is not None and w < MIN_PX) or (h is not None and h < MIN_PX)


def static_reject(c: Candidate, hosts: AdHosts) -> str | None:
    p = urlsplit(c.url)
    hit = hosts.match(p.hostname)
    if hit:
        return f"ad/tracker domain: {hit}"
    if VAST_URL_RE.search(p.path + "?" + p.query):
        return "VAST/VMAP/VPAID ad tag URL"
    if path_hit(c.url):
        return "ad path pattern (ads/vast/vmap/vpaid/preroll)"
    if c.kind == "gif":
        return "GIF: animated image, not a video"
    if c.kind == "webp":
        return "webp image (animated webp is not a video)"
    if c.autoplay and c.muted and c.loop and not c.controls:
        return "looping muted autoplay <video> without controls (GIF-like)"
    tok = ancestor_hit(c.ancestors)
    if tok:
        return f"inside an ad/sponsor container (class/id '{tok}')"
    if too_small(c.width, c.height):
        return f"declared size {c.width or '?'}x{c.height or '?'} < {MIN_PX} px"
    return None


def frame_reject(f: Frame, hosts: AdHosts) -> str | None:
    p = urlsplit(f.url)
    hit = hosts.match(p.hostname)
    if hit:
        return f"ad/tracker domain: {hit}"
    if path_hit(f.url):
        return "ad path pattern (ads/vast/vmap/vpaid/preroll)"
    tok = ancestor_hit(f.ancestors)
    if tok:
        return f"inside an ad/sponsor container (class/id '{tok}')"
    if too_small(f.width, f.height):
        return f"declared size {f.width or '?'}x{f.height or '?'} < {MIN_PX} px"
    if not f.provider:
        return "iframe is not a known video embed"
    return None


def is_vast(body: bytes) -> bool:
    return bool(VAST_RE.search(body[:8192]))


def probe_reject(c: Candidate, status: int, content_type: str, body: bytes, total: int | None) -> str | None:
    """Rules that need the first bytes of the media response."""
    if status in (401, 403, 404, 410, 429):
        return f"HTTP {status}"
    if status and not 200 <= status < 300:
        return f"HTTP {status}"
    ct = (content_type or "").lower()
    head = body[:64]
    if head.startswith(b"GIF8") or ct == "image/gif":
        return "GIF: animated image, not a video"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "animated webp image, not a video" if b"ANIM" in head else "webp image, not a video"
    if ct.startswith("image/"):
        return f"image response ({ct})"
    stripped = body.lstrip()
    if is_vast(body):
        return "VAST/VMAP ad tag (XML)"
    if c.kind in ("hls", "dash"):
        if stripped.startswith(b"#EXTM3U") or stripped[:5] == b"<?xml" or b"<MPD" in body[:4096]:
            return None
        if HTML_RE.search(body) or ct.startswith("text/html"):
            return "HTML page instead of a manifest"
        return None
    if HTML_RE.search(body) or ct.startswith("text/html"):
        return "HTML page instead of media"
    if ct.startswith(("text/", "application/json", "application/javascript")):
        return f"text response ({ct}), not media"
    if total is not None and total < MIN_MEDIA_BYTES:
        return f"too small ({total} bytes)"
    return None


def filter_candidates(cands: list[Candidate], hosts: AdHosts | None = None
                      ) -> tuple[list[Candidate], list[tuple[Candidate, str]]]:
    hosts = hosts or load_hosts()
    kept, rejected = [], []
    for c in cands:
        why = static_reject(c, hosts)
        (rejected.append((c, why)) if why else kept.append(c))
    return kept, rejected


def filter_frames(frames: list[Frame], hosts: AdHosts | None = None) -> tuple[list[Frame], list[tuple[Frame, str]]]:
    hosts = hosts or load_hosts()
    kept, rejected = [], []
    for f in frames:
        why = frame_reject(f, hosts)
        (rejected.append((f, why)) if why else kept.append(f))
    return kept, rejected


def summarise(reasons: list[str]) -> str:
    """'ad/tracker domain x2, GIF x1' from a list of reject reasons."""
    counts: dict[str, int] = {}
    for r in reasons:
        key = r.split(":", 1)[0].split(" (", 1)[0].strip()
        counts[key] = counts.get(key, 0) + 1
    return ", ".join(f"{k} x{n}" for k, n in sorted(counts.items(), key=lambda kv: -kv[1]))
