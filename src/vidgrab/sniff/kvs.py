"""KVS (Kernel Video Sharing) player support.

Many tube sites run the Kernel Video Sharing PHP engine. Their player hides the real media URL behind a
reversible scramble: the page carries a `video_url` (and sometimes `video_alt_url`) of the form
`function/0/<scrambled>` together with a `license_code`, and the kt_player script restores the real path in
the browser before playback. yt-dlp recognises KVS, but only when the page exposes a `flashvars = {...}`
object; builds that assign the same values another way fall through with "Unable to extract flashvars", and
the scrambled URL 404s if fetched as-is. This module reproduces the (public, documented) descramble so the
sniffer can offer the real MP4 as a candidate. It is gated purely on the player markers in the page, so it
applies to any KVS site without hard-coding a host.
"""
from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse, urlunparse

from .candidates import Candidate

SOURCE = "kvs"

_LICENSE = re.compile(r'''license_code\s*[:=]\s*["']([^"']+)["']''', re.I)
_KT_PLAYER = re.compile(r"kt_player", re.I)
# A KVS media-delivery URL (the real MP4). Some KVS sites don't expose flashvars/license_code at all - they drop
# the already-resolved /get_file/ URLs straight into a page script - so this picks those up as a fallback.
_GET_FILE = re.compile(r'''(?:https?:)?//[^\s"'\\<>]+/get_file/[^\s"'\\<>]+''', re.I)


def detect(html: str) -> bool:
    """True when the page looks like a KVS player we can descramble."""
    return bool(html) and bool(_LICENSE.search(html)) and bool(_KT_PLAYER.search(html))


def _license_token(license: str) -> list[int]:
    license = license.replace("$", "")
    values = [int(c) for c in license]
    mod = license.replace("0", "1")
    center = len(mod) // 2
    mod = str(4 * abs(int(mod[:center + 1]) - int(mod[center:])))[:center + 1]
    return [(values[i + off] + cur) % 10
            for i, cur in enumerate(int(c) for c in mod)
            for off in range(4)]


def real_url(video_url: str, license_code: str) -> str:
    """Restore the real media URL from the scrambled `function/0/...` form (unchanged if not scrambled)."""
    if not video_url.startswith("function/0/"):
        return video_url
    parsed = urlparse(video_url[len("function/0/"):])
    token = _license_token(license_code)
    parts = parsed.path.split("/")
    length = 32
    head = parts[3][:length]
    idx = list(range(length))
    acc = 0
    for src in reversed(range(length)):
        acc += token[src]
        dst = (src + acc) % length
        idx[src], idx[dst] = idx[dst], idx[src]
    parts[3] = "".join(head[i] for i in idx) + parts[3][length:]
    return urlunparse(parsed._replace(path="/".join(parts)))


def _field(html: str, name: str) -> str:
    m = re.search(name + r'''\s*[:=]\s*["']([^"']*)["']''', html, re.I)
    return m.group(1).replace(r"\/", "/") if m else ""


def _height(html: str, name: str) -> int | None:
    m = re.search(name + r'''_text\s*[:=]\s*["']([^"']*)["']''', html, re.I)
    if m:
        d = re.search(r"(\d{3,4})", m.group(1))
        if d:
            return int(d.group(1))
    return None


def candidates(html: str, base_url: str) -> list[Candidate]:
    """Resolved MP4 candidate(s) from a KVS page, best effort; empty when markers or URLs are absent."""
    out: list[Candidate] = []
    seen: set[str] = set()
    is_kvs = detect(html)
    lic = _field(html, "license_code") if is_kvs else ""
    if lic:
        for name in ("video_url", "video_alt_url"):
            raw = _field(html, name)
            if not raw:
                continue
            try:
                resolved = urljoin(base_url, real_url(raw, lic))
            except (ValueError, IndexError):
                continue
            if not resolved or resolved in seen:
                continue
            seen.add(resolved)
            out.append(Candidate(url=resolved, kind="mp4", sources={SOURCE}, height=_height(html, name)))
    if not out and not is_kvs:
        # Fallback only for a non-flashvars page: the real /get_file/ MP4 URL(s) are already resolved in a page
        # script (the <video> element is an ad/preview). On a true KVS page the get_file path is still scrambled,
        # so we never take it raw there. The URLs live in JS strings with escaped slashes - unescape before matching.
        for m in _GET_FILE.finditer(html.replace("\\/", "/")):
            resolved = urljoin(base_url, m.group(0))
            if resolved not in seen:
                seen.add(resolved)
                out.append(Candidate(url=resolved, kind="mp4", sources={SOURCE}))
    return out
