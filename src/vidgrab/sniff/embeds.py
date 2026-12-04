"""Known video-embed providers: iframe URL -> (provider, canonical page URL to hand to yt-dlp)."""
from __future__ import annotations

import re
from typing import Callable
from urllib.parse import SplitResult, parse_qs, unquote, urlsplit


def _yt(p: SplitResult) -> str | None:
    if p.hostname and p.hostname.lower().endswith("youtu.be"):
        vid = p.path.strip("/").split("/")[0]
        return f"https://www.youtube.com/watch?v={vid}" if re.fullmatch(r"[\w-]{11}", vid) else None
    m = re.search(r"/(?:embed|v|shorts|live)/([\w-]{11})", p.path)
    if m:
        return f"https://www.youtube.com/watch?v={m.group(1)}"
    v = parse_qs(p.query).get("v")
    return f"https://www.youtube.com/watch?v={v[0]}" if v else None


def _vimeo(p: SplitResult) -> str | None:
    m = re.search(r"/video/(\d+)", p.path)
    if not m:
        return None
    h = parse_qs(p.query).get("h")
    return f"https://vimeo.com/{m.group(1)}" + (f"/{h[0]}" if h else "")


def _dailymotion(p: SplitResult) -> str | None:
    m = re.search(r"/embed/video/([a-z0-9]+)", p.path, re.I)
    if m:
        return f"https://www.dailymotion.com/video/{m.group(1)}"
    v = parse_qs(p.query).get("video")
    return f"https://www.dailymotion.com/video/{v[0]}" if v else None


def _streamable(p: SplitResult) -> str | None:
    m = re.search(r"/(?:e|o|s)/([a-z0-9]+)", p.path, re.I)
    return f"https://streamable.com/{m.group(1)}" if m else None


def _twitch(p: SplitResult) -> str | None:
    q = parse_qs(p.query)
    if "video" in q:
        return f"https://www.twitch.tv/videos/{q['video'][0].lstrip('v')}"
    if "clip" in q:
        return f"https://clips.twitch.tv/{q['clip'][0]}"
    return None


def _facebook(p: SplitResult) -> str | None:
    h = parse_qs(p.query).get("href")
    return unquote(h[0]) if h else None


def _bitchute(p: SplitResult) -> str | None:
    m = re.search(r"/embed/([\w-]+)", p.path)
    return f"https://www.bitchute.com/video/{m.group(1)}/" if m else None


def _okru(p: SplitResult) -> str | None:
    m = re.search(r"/videoembed/(\d+)", p.path)
    return f"https://ok.ru/video/{m.group(1)}" if m else None


def _loom(p: SplitResult) -> str | None:
    m = re.search(r"/(?:embed|share)/([a-f0-9]+)", p.path)
    return f"https://www.loom.com/share/{m.group(1)}" if m else None


def _same(p: SplitResult) -> str | None:
    return p.geturl()


PROVIDERS: list[tuple[str, re.Pattern, Callable[[SplitResult], str | None]]] = [
    ("youtube", re.compile(r"(^|\.)youtube(-nocookie)?\.com$|(^|\.)youtu\.be$"), _yt),
    ("vimeo", re.compile(r"(^|\.)vimeo\.com$"), _vimeo),
    ("dailymotion", re.compile(r"(^|\.)dailymotion\.com$"), _dailymotion),
    ("rumble", re.compile(r"(^|\.)rumble\.com$"), _same),
    ("streamable", re.compile(r"(^|\.)streamable\.com$"), _streamable),
    ("wistia", re.compile(r"(^|\.)wistia\.(net|com)$"), _same),
    ("jwplayer", re.compile(r"(^|\.)(jwplayer\.com|jwplatform\.com)$"), _same),
    ("twitch", re.compile(r"(^|\.)twitch\.tv$"), _twitch),
    ("facebook", re.compile(r"(^|\.)facebook\.com$"), _facebook),
    ("tiktok", re.compile(r"(^|\.)tiktok\.com$"), _same),
    ("bitchute", re.compile(r"(^|\.)bitchute\.com$"), _bitchute),
    ("odysee", re.compile(r"(^|\.)odysee\.com$"), _same),
    ("vk", re.compile(r"(^|\.)vk(video)?\.(com|ru)$"), _same),
    ("ok.ru", re.compile(r"(^|\.)ok\.ru$"), _okru),
    ("brightcove", re.compile(r"(^|\.)brightcove\.(net|com)$"), _same),
    ("kaltura", re.compile(r"(^|\.)kaltura\.com$"), _same),
    ("vidyard", re.compile(r"(^|\.)vidyard\.com$"), _same),
    ("loom", re.compile(r"(^|\.)loom\.com$"), _loom),
    ("cloudflare-stream", re.compile(r"(^|\.)(cloudflarestream\.com|videodelivery\.net)$"), _same),
    ("mux", re.compile(r"(^|\.)mux\.com$"), _same),
    ("ted", re.compile(r"(^|\.)ted\.com$"), _same),
    ("archive.org", re.compile(r"(^|\.)archive\.org$"), _same),
]
_GENERIC_PATH = re.compile(r"/(embed|player|iframe)(\.\w{1,5})?(/|\?|$)", re.I)  # also a site's own embed.php?id=


def resolve(url: str) -> tuple[str, str]:
    """(provider, canonical URL) for a known embed, ("embed", url) for a generic player, ("", "") otherwise."""
    p = urlsplit(url)
    host = (p.hostname or "").lower()
    for name, rx, fn in PROVIDERS:
        if rx.search(host):
            try:
                canon = fn(p)
            except Exception:
                canon = None
            return name, (canon or url)
    if _GENERIC_PATH.search(p.path) or host.startswith("player."):
        return "embed", url
    return "", ""
