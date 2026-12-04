"""Collect media candidates and iframe embeds from a page's HTML (no network)."""
from __future__ import annotations

import base64
import binascii
import html as htmlmod
import json
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from bs4.element import Tag

from . import embeds as E

MEDIA_EXT = {"mp4": "mp4", "m4v": "mp4", "m3u8": "hls", "mpd": "dash", "webm": "webm", "mov": "mov",
             "mkv": "mkv", "gif": "gif", "gifv": "gif", "webp": "webp"}
MIME_KINDS = {"video/mp4": "mp4", "application/x-mpegurl": "hls", "application/vnd.apple.mpegurl": "hls",
              "audio/mpegurl": "hls", "application/dash+xml": "dash", "video/webm": "webm",
              "video/quicktime": "mov", "video/x-matroska": "mkv", "image/gif": "gif", "image/webp": "webp"}
VIDEO_KINDS = {"mp4", "hls", "dash", "webm", "mov", "mkv", "video"}
STREAM_KINDS = {"hls", "dash"}

MEDIA_RE = re.compile(
    r"""(?:https?:)?//[^\s"'<>\\(){}\[\]]+?\.(?:mp4|m4v|m3u8|mpd|webm|mov|gif|gifv|webp)/?(?:\?[^\s"'<>\\(){}\[\]]*)?""",
    re.I)  # the optional "/" before "?" keeps KVS-style ".mp4/?token=..." player URLs whole
# VAST/VMAP/VPAID ad-tag URLs are collected too, so the filter can reject them with a visible reason.
AD_TAG_RE = re.compile(
    r"""(?:https?:)?//[^\s"'<>\\(){}\[\]]*?(?:[/_.=?&-](?:vast|vmap|vpaid)(?:[/_.=&-]|$)|output=vast)[^\s"'<>\\(){}\[\]]*""",
    re.I)
_B64_RE = re.compile(r"[A-Za-z0-9+/_-]{64,}={0,2}")
_JS_UNI = re.compile(r"\\u([0-9a-fA-F]{4})")
_PX = re.compile(r"(width|height)\s*:\s*(\d+(?:\.\d+)?)\s*px", re.I)
_ISO_DUR = re.compile(r"^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?)?$", re.I)
_TOKEN_SPLIT = re.compile(r"[^a-z0-9]+")
_PLAYLIST_RE = re.compile(r'"file"\s*:\s*"((?:https?:)?//[^"\s]+)"\s*,\s*"label"\s*:\s*"(\d{3,4})[pP]?"')
MAX_SCRIPT = 400_000
MAX_B64 = 40


@dataclass
class Candidate:
    url: str
    kind: str                                   # mp4 | hls | dash | webm | mov | mkv | gif | webp | video | other
    sources: set[str] = field(default_factory=set)  # video, source, og:video, twitter:player:stream, jsonld, script, script-b64, regex
    tag: str = ""
    mime: str = ""
    width: int | None = None
    height: int | None = None
    duration_s: float | None = None
    autoplay: bool = False
    muted: bool = False
    loop: bool = False
    controls: bool = False
    ancestors: str = ""                          # class/id tokens of the element and its ancestors
    title: str = ""
    score: float = 0.0

    @property
    def area(self) -> int:
        return (self.width or 0) * (self.height or 0)

    def merge(self, o: "Candidate") -> None:
        self.sources |= o.sources
        if self.kind in ("other", "video") and o.kind not in ("other", "video"):
            self.kind = o.kind
        for attr in ("tag", "mime", "width", "height", "duration_s", "ancestors", "title"):
            if not getattr(self, attr) and getattr(o, attr):
                setattr(self, attr, getattr(o, attr))
        self.autoplay |= o.autoplay
        self.muted |= o.muted
        self.loop |= o.loop
        self.controls |= o.controls


@dataclass
class Frame:
    url: str
    width: int | None = None
    height: int | None = None
    ancestors: str = ""
    provider: str = ""        # "" = not a known video embed
    canonical: str = ""       # page URL to hand to yt-dlp


@dataclass
class Page:
    url: str
    title: str = ""
    thumbnail: str = ""
    candidates: list[Candidate] = field(default_factory=list)
    frames: list[Frame] = field(default_factory=list)
    og_video: set[str] = field(default_factory=set)
    jsonld_video: set[str] = field(default_factory=set)
    captcha_widget: bool = False
    has_login_form: bool = False

    @property
    def embeds(self) -> list[Frame]:
        return [f for f in self.frames if f.provider]


def kind_of(url: str, mime: str | None = "") -> str:
    m = (mime or "").split(";")[0].strip().lower()
    if m in MIME_KINDS:
        return MIME_KINDS[m]
    path = urlsplit(url).path.lower()
    last = path.rsplit("/", 1)[-1]
    ext = last.rsplit(".", 1)[-1] if "." in last else ""
    if ext in MEDIA_EXT:
        return MEDIA_EXT[ext]
    low = url.lower()
    if "m3u8" in low:
        return "hls"
    if ".mpd" in low or "format=mpd" in low:
        return "dash"
    if m.startswith("video/"):
        return "video"
    return "other"


def _abs(base: str, u: str | None) -> str | None:
    if not u or not isinstance(u, str):
        return None
    u = htmlmod.unescape(u.strip()).strip("​")
    if u.lower().startswith("javascript:"):
        # e.g. <iframe src="javascript:window.location.replace('https://host/embed/1')"> (seen on some tube pages):
        # the player URL is inside the script; keep it instead of dropping the frame.
        m = re.search(r"https?://[^'\"\s()]+", u)
        if not m:
            return None
        u = m.group(0)
    if not u or u.lower().startswith(("data:", "blob:", "about:", "#")):
        return None
    u = urljoin(base, u)
    return u if u.lower().startswith(("http://", "https://")) else None


def _tokens(el: Tag) -> str:
    toks: list[str] = []
    node: Tag | None = el
    while isinstance(node, Tag):
        cls = node.get("class") or []
        vals = (list(cls) if isinstance(cls, list) else [str(cls)]) + [str(node.get("id") or "")]
        for v in vals:
            toks += _TOKEN_SPLIT.split(v.lower())
        node = node.parent
    return " ".join(t for t in toks if t)


def _dim(el: Tag, attr: str) -> int | None:
    v = el.get(attr)
    if v is not None and "%" not in str(v):
        m = re.match(r"\s*(\d+(?:\.\d+)?)", str(v))
        if m:
            return int(float(m.group(1)))
    for k, n in _PX.findall(str(el.get("style") or "")):
        if k.lower() == attr:
            return int(float(n))
    return None


def _num(v) -> int | None:
    if isinstance(v, dict):
        v = v.get("value")
    try:
        return int(float(v)) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def iso_duration(v) -> float | None:
    """ISO 8601 duration (PT1H2M3S) -> seconds; also accepts a plain number of seconds."""
    if isinstance(v, (int, float)):
        return float(v)
    if not isinstance(v, str):
        return None
    m = _ISO_DUR.match(v.strip())
    if not m:
        return None
    d, h, mi, s = (float(x) if x else 0.0 for x in m.groups())
    total = d * 86400 + h * 3600 + mi * 60 + s
    return total if total > 0 else None


def _walk(data):
    if isinstance(data, dict):
        yield data
        for v in data.values():
            yield from _walk(v)
    elif isinstance(data, list):
        for v in data:
            yield from _walk(v)


def _clean_json(s: str) -> str:
    s = s.strip()
    s = re.sub(r"^<!--|-->$|^//\s*<!\[CDATA\[|//\s*\]\]>$", "", s).strip()
    return s


def _unescape_js(s: str) -> str:
    s = s.replace("\\/", "/")
    return _JS_UNI.sub(lambda m: chr(int(m.group(1), 16)), s)


def _b64(s: str) -> str | None:
    pad = "=" * (-len(s) % 4)
    for fn in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            dec = fn(s + pad).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            continue
        if "//" in dec:
            return dec
    return None


def parse(html: str, base_url: str) -> Page:
    soup = BeautifulSoup(html, "html.parser")
    page = Page(url=base_url)
    cands: dict[str, Candidate] = {}

    def add(url: str, kind: str, src: str, **kw) -> Candidate:
        c = cands.get(url)
        if c is None:
            cands[url] = c = Candidate(url=url, kind=kind, sources={src}, **kw)
        else:
            c.merge(Candidate(url=url, kind=kind, sources={src}, **kw))
        return c

    t = soup.find("title")
    page.title = t.get_text(" ", strip=True) if t else ""
    og_w = og_h = None
    og_type = ""
    for m in soup.find_all("meta"):
        key = str(m.get("property") or m.get("name") or "").lower()
        content = m.get("content")
        if not content or not isinstance(content, str):
            continue
        if key == "og:title":
            page.title = content.strip() or page.title
        elif key == "og:image" and not page.thumbnail:
            page.thumbnail = _abs(base_url, content) or ""
        elif key in ("og:video", "og:video:url", "og:video:secure_url"):
            u = _abs(base_url, content)
            if u:
                page.og_video.add(u)
                add(u, kind_of(u), "og:video", tag="meta")
        elif key == "og:video:type":
            og_type = content
        elif key == "og:video:width":
            og_w = _num(content)
        elif key == "og:video:height":
            og_h = _num(content)
        elif key == "twitter:player:stream":
            u = _abs(base_url, content)
            if u:
                add(u, kind_of(u), "twitter:player:stream", tag="meta")
    for u in page.og_video:
        c = cands[u]
        c.width, c.height = c.width or og_w, c.height or og_h
        if og_type and c.kind in ("other", "video"):
            c.kind = kind_of(u, og_type)
            c.mime = og_type

    for v in soup.find_all("video"):
        flags = dict(autoplay="autoplay" in v.attrs, muted="muted" in v.attrs,
                     loop="loop" in v.attrs, controls="controls" in v.attrs)
        w, h, anc = _dim(v, "width"), _dim(v, "height"), _tokens(v)
        for u in (v.get("src"), v.get("data-src"), v.get("data-lazy-src")):
            au = _abs(base_url, u)
            if au:
                add(au, kind_of(au, v.get("type")), "video", tag="video", width=w, height=h, ancestors=anc, **flags)
        for s in v.find_all("source"):
            for u in (s.get("src"), s.get("data-src")):
                au = _abs(base_url, u)
                if au:
                    add(au, kind_of(au, s.get("type")), "source", tag="source", mime=str(s.get("type") or ""),
                        width=w, height=h, ancestors=anc, **flags)

    for sc in soup.find_all("script", type=re.compile(r"ld\+json", re.I)):
        try:
            data = json.loads(_clean_json(sc.string or sc.get_text() or ""))
        except ValueError:
            continue
        for obj in _walk(data):
            urls = obj.get("contentUrl") or []
            for u in [urls] if isinstance(urls, str) else urls:
                au = _abs(base_url, u if isinstance(u, str) else None)
                if au:
                    page.jsonld_video.add(au)
                    add(au, kind_of(au, str(obj.get("encodingFormat") or "")), "jsonld", tag="jsonld",
                        width=_num(obj.get("width")), height=_num(obj.get("height")),
                        duration_s=iso_duration(obj.get("duration")), title=str(obj.get("name") or ""))
            emb = _abs(base_url, obj.get("embedUrl") if isinstance(obj.get("embedUrl"), str) else None)
            if emb:
                page.frames.append(Frame(url=emb, ancestors="jsonld"))
    # schema.org data some sites write from JS (var schemaJson = {...}) instead of a ld+json tag: the player
    # URLs are still plain strings, so pick them up by regex (seen as "embedUrl": ".../embed.php?id=").
    for key, is_frame in (("embedUrl", True), ("contentUrl", False)):
        for m in re.finditer(r'"%s"\s*:\s*"(https?://[^"\s]+)"' % key, html):
            au = _abs(base_url, m.group(1))
            if not au:
                continue
            if is_frame:
                if all(f.url != au for f in page.frames):
                    page.frames.append(Frame(url=au, ancestors="schema"))
            elif au not in cands:
                add(au, kind_of(au), "schema", tag="script")

    # Some players keep the real sources in a mediaDefinitions array whose videoUrl entries are token endpoints with no
    # file extension; the og:video/contentUrl on the page is only a preview/poster.
    for m in re.finditer(r'"mediaDefinitions"\s*:\s*(\[[^\[\]]*\])', html):
        try:
            defs = json.loads(m.group(1))
        except ValueError:
            continue
        for dfn in defs if isinstance(defs, list) else []:
            vu = dfn.get("videoUrl") if isinstance(dfn, dict) else None
            if not isinstance(vu, str) or not vu:
                continue
            au = _abs(base_url, vu)
            if not au or au in cands:
                continue
            fmt = str(dfn.get("format") or "").lower()
            add(au, "hls" if fmt == "hls" else (kind_of(au) if kind_of(au) in MEDIA_EXT.values() else "mp4"),
                "mediadef", tag="script")

    # Player configs that list the quality variants as {"file": url, "label": "1080"} (JW Player / Playerjs style,
    # e.g. a w.playlist = {"sources": [...]} block): the label is the height, which the URL does not always carry.
    for m in _PLAYLIST_RE.finditer(_unescape_js(html)):
        au = _abs(base_url, m.group(1))
        if au:
            add(au, kind_of(au), "playlist", tag="script", height=int(m.group(2)))

    for sc in soup.find_all("script"):
        if "ld+json" in str(sc.get("type") or ""):
            continue
        txt = (sc.string or sc.get_text() or "")[:MAX_SCRIPT]
        if not txt:
            continue
        un = _unescape_js(txt)
        for m in MEDIA_RE.finditer(un):
            au = _abs(base_url, m.group(0))
            if au:
                add(au, kind_of(au), "script", tag="script")
        for m in AD_TAG_RE.finditer(un):
            au = _abs(base_url, m.group(0))
            if au and au not in cands:
                add(au, kind_of(au), "ad-tag", tag="script")
        for n, m in enumerate(_B64_RE.finditer(txt)):
            if n >= MAX_B64:
                break
            dec = _b64(m.group(0))
            if dec:
                for mm in MEDIA_RE.finditer(dec):
                    au = _abs(base_url, mm.group(0))
                    if au:
                        add(au, kind_of(au), "script-b64", tag="script")

    raw = htmlmod.unescape(html)
    for m in MEDIA_RE.finditer(raw):
        au = _abs(base_url, m.group(0))
        if au and au not in cands:
            add(au, kind_of(au), "regex", tag="text")
    for m in AD_TAG_RE.finditer(raw):
        au = _abs(base_url, m.group(0))
        if au and au not in cands:
            add(au, kind_of(au), "ad-tag", tag="text")

    for f in soup.find_all("iframe"):
        u = _abs(base_url, f.get("src") or f.get("data-src") or f.get("data-lazy-src"))
        if u:
            page.frames.append(Frame(url=u, width=_dim(f, "width"), height=_dim(f, "height"), ancestors=_tokens(f)))
    # Some pages do not iframe the player; they mark the real video with a "watch on <host>" link carrying a
    # data-embed* attribute that points to another host (often a redirector that 302s to the true page). Treat such a
    # marked, cross-site anchor as an embed so the ladder can follow it; a bare related-video link is NOT collected.
    base_host = (urlsplit(base_url).hostname or "").lower()
    for a in soup.find_all("a", href=True):
        if not any(k.startswith("data-embed") for k in a.attrs):
            continue
        au = _abs(base_url, a["href"])
        if au and (urlsplit(au).hostname or "").lower() != base_host and all(fr.url != au for fr in page.frames):
            page.frames.append(Frame(url=au, ancestors="anchor-embed"))
    for fr in page.frames:
        fr.provider, fr.canonical = E.resolve(fr.url)
        if not fr.provider and fr.ancestors == "anchor-embed":
            fr.provider, fr.canonical = "embed", fr.url  # a marked embed anchor: hand it to the ladder (it may 302)

    page.captcha_widget = bool(re.search(r"g-recaptcha|h-captcha|cf-turnstile", html, re.I))
    page.has_login_form = soup.find("input", attrs={"type": re.compile(r"^password$", re.I)}) is not None
    for c in cands.values():
        c.title = c.title or page.title
    page.candidates = list(cands.values())
    return page
