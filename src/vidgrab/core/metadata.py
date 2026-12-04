"""What a video page says about itself, read generically: schema.org VideoObject (ld+json), Open Graph and
plain meta tags. No site-specific code.

A site's yt-dlp extractor often returns the formats and little else (no uploader, no upload date), while the page
carries both for search engines. The Jellyfin layout (core/jellyfin.py) needs them, so the gaps in yt-dlp's info
are filled from here: title, description, uploader, upload date, thumbnail, duration. Nothing here is written to
disk; the caller decides what to keep.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, fields
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

from bs4 import BeautifulSoup

_CLEAN = re.compile(r"^<!--|-->$|^//\s*<!\[CDATA\[|//\s*\]\]>$")
_ISO = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_COMPACT = re.compile(r"^(\d{4})(\d{2})(\d{2})$")
_SLASHED = re.compile(r"(\d{4})/(\d{2})/(\d{2})")
_DMY = re.compile(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{4})\b")
_ISO_DUR = re.compile(r"^P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?$")
# info keys the page may fill, in the order Jellyfin cares about them
FILLABLE = ("uploader", "upload_date", "title", "description", "thumbnail", "duration")
_DATE_META = ("uploaddate", "article:published_time", "video:release_date", "og:video:release_date",
              "datepublished", "date", "dc.date", "dc.date.issued", "publish_date", "pubdate")
_AUTHOR_META = ("author", "video:director", "article:author", "dc.creator", "uploader", "channel")


@dataclass
class PageMeta:
    title: str = ""
    description: str = ""
    uploader: str = ""
    upload_date: str = ""   # YYYYMMDD, like yt-dlp
    thumbnail: str = ""
    duration_s: float | None = None

    def __bool__(self) -> bool:
        return any(getattr(self, f.name) for f in fields(self))


def parse_date(value) -> str:
    """'2023-12-06T10:11:12+00:00', '2023-12-06', '2023/12/06', '20231206', '06.12.2023' or a unix time -> YYYYMMDD."""
    if value is None or value == "":
        return ""
    if isinstance(value, (int, float)) and value > 10_000_000:
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc).strftime("%Y%m%d")
        except (OverflowError, OSError, ValueError):
            return ""
    s = str(value).strip()
    for rx in (_ISO, _SLASHED):
        m = rx.search(s)
        if m:
            y, mo, d = (int(x) for x in m.groups())
            break
    else:
        m = _COMPACT.match(s)
        if m:
            y, mo, d = (int(x) for x in m.groups())
        else:
            m = _DMY.search(s)
            if not m:
                return ""
            d, mo, y = (int(x) for x in m.groups())
    try:
        return datetime(y, mo, d).strftime("%Y%m%d")
    except ValueError:
        return ""


def parse_duration(value) -> float | None:
    """'PT12M34S' (schema.org) or a number of seconds -> seconds."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value) if value > 0 else None
    m = _ISO_DUR.match(str(value).strip().upper())
    if not m:
        try:
            return float(value) or None
        except (TypeError, ValueError):
            return None
    d, h, mi, s = m.groups()
    total = int(d or 0) * 86400 + int(h or 0) * 3600 + int(mi or 0) * 60 + float(s or 0)
    return total or None


def _name_of(v) -> str:
    """schema.org author/creator: a string, a Person/Organization object, or a list of them."""
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, dict):
        return str(v.get("name") or v.get("alternateName") or "").strip()
    if isinstance(v, list):
        for x in v:
            n = _name_of(x)
            if n:
                return n
    return ""


def _first_url(v) -> str:
    if isinstance(v, str):
        return v.strip()
    if isinstance(v, dict):
        return str(v.get("url") or v.get("contentUrl") or "").strip()
    if isinstance(v, list) and v:
        return _first_url(v[0])
    return ""


def _video_objects(data):
    """Every VideoObject in a ld+json document (top level, @graph, lists, nested in a WebPage's video)."""
    if isinstance(data, list):
        for x in data:
            yield from _video_objects(x)
    elif isinstance(data, dict):
        t = data.get("@type")
        types = t if isinstance(t, list) else [t]
        if any(str(x).lower() in ("videoobject", "clip", "movie", "episode") for x in types if x):
            yield data
        for key in ("@graph", "video", "mainEntity", "hasPart", "itemListElement", "subjectOf"):
            if key in data:
                yield from _video_objects(data[key])


def _from_jsonld(soup: BeautifulSoup, m: PageMeta) -> None:
    for sc in soup.find_all("script", type=re.compile(r"ld\+json", re.I)):
        raw = _CLEAN.sub("", (sc.string or sc.get_text() or "").strip()).strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        for v in _video_objects(data):
            m.title = m.title or str(v.get("name") or "").strip()
            m.description = m.description or str(v.get("description") or "").strip()
            m.uploader = m.uploader or _name_of(v.get("author")) or _name_of(v.get("creator"))
            m.upload_date = m.upload_date or parse_date(v.get("uploadDate")) or parse_date(v.get("datePublished")) \
                or parse_date(v.get("dateCreated"))
            m.thumbnail = m.thumbnail or _first_url(v.get("thumbnailUrl")) or _first_url(v.get("thumbnail"))
            m.duration_s = m.duration_s or parse_duration(v.get("duration"))


def _from_meta(soup: BeautifulSoup, m: PageMeta) -> None:
    og: dict[str, str] = {}
    for tag in soup.find_all("meta"):
        key = str(tag.get("property") or tag.get("name") or tag.get("itemprop") or "").strip().lower()
        content = str(tag.get("content") or "").strip()
        if key and content and key not in og:
            og[key] = content
    m.title = m.title or og.get("og:title", "") or og.get("twitter:title", "")
    m.description = m.description or og.get("og:description", "") or og.get("description", "")
    m.thumbnail = m.thumbnail or og.get("og:image", "") or og.get("twitter:image", "")
    for k in _DATE_META:
        if not m.upload_date and og.get(k):
            m.upload_date = parse_date(og[k])
    for k in _AUTHOR_META:
        if not m.uploader and og.get(k):
            m.uploader = og[k]
    if m.duration_s is None:
        for k in ("video:duration", "og:video:duration", "duration"):
            if og.get(k):
                m.duration_s = parse_duration(og[k])
                break
    if not m.uploader:  # <span itemprop="author"><span itemprop="name">X</span></span> or <a rel="author">
        node = soup.find(attrs={"itemprop": "author"}) or soup.find("a", rel="author")
        if node is not None:
            inner = node.find(attrs={"itemprop": "name"}) if hasattr(node, "find") else None
            m.uploader = (inner or node).get_text(" ", strip=True)[:120]
    if not m.upload_date:
        node = soup.find(attrs={"itemprop": "uploadDate"}) or soup.find("time", attrs={"datetime": True})
        if node is not None:
            m.upload_date = parse_date(node.get("content") or node.get("datetime") or node.get_text(" ", strip=True))
    if not m.title:
        t = soup.find("title")
        m.title = t.get_text(" ", strip=True) if t else ""


def from_html(html: str, base_url: str = "") -> PageMeta:
    """Read the page once; ld+json VideoObject first, then Open Graph / meta tags for what is still missing."""
    m = PageMeta()
    if not html:
        return m
    try:
        soup = BeautifulSoup(html, "html.parser")
    except Exception:  # a broken page must not break the download
        return m
    _from_jsonld(soup, m)
    _from_meta(soup, m)
    if m.thumbnail and base_url:
        m.thumbnail = urljoin(base_url, m.thumbnail)
    m.uploader = " ".join(m.uploader.split())[:120]
    m.title = " ".join(m.title.split())
    return m


def gaps(info: dict | None) -> bool:
    """True when the info lacks what the Jellyfin layout needs most: who uploaded it and when."""
    info = info or {}
    has_who = any(info.get(k) for k in ("uploader", "channel", "creator", "creators", "artist"))
    has_when = any(info.get(k) for k in ("upload_date", "timestamp", "release_date", "release_timestamp"))
    return not (has_who and has_when)


def fill(info: dict, page: PageMeta) -> list[str]:
    """Copy the page's values into the info keys that are empty. Returns the names of the keys filled."""
    filled = []
    values = {"uploader": page.uploader, "upload_date": page.upload_date, "title": page.title,
              "description": page.description, "thumbnail": page.thumbnail, "duration": page.duration_s}
    for k in FILLABLE:
        v = values.get(k)
        if v and not info.get(k):
            if k == "uploader" and any(info.get(x) for x in ("channel", "creator", "artist")):
                continue  # another "who" field already says it
            info[k] = v
            filled.append(k)
    if filled:
        info["vidgrab_page_fields"] = sorted(set(info.get("vidgrab_page_fields") or []) | set(filled))
    return filled


# --- network helpers (lazy imports: core must stay importable without the sniff package) -----------------------
def enrich(info: dict, url: str, proxy: str | None = None, timeout: float = 15) -> list[str]:
    """Fetch the page once and fill the info's gaps from it. Returns the keys filled ([] on any failure)."""
    if not url or not gaps(info):
        return []
    try:
        from ..sniff import fetch as F
        pg = F.fetch_page(url, F.origin_of(url), timeout=timeout, session=F.new_session(proxy))
        if pg.error or not pg.content_type.startswith(("text/html", "application/xhtml")):
            return []
        return fill(info, from_html(pg.text, pg.url))
    except Exception:
        return []


def download_image(url: str, dest: Path | str, referer: str = "", proxy: str | None = None,
                   timeout: float = 20) -> Path | None:
    """GET an image (a page's og:image, a thumbnail URL) to dest; None when the answer is not an image."""
    if not url:
        return None
    try:
        from ..sniff import fetch as F
        got = F.get_raw(url, F.headers_for(url, referer or F.origin_of(url), media=True), timeout=timeout, proxy=proxy)
        if got.error or not got.ok or not got.body or got.content_type.startswith(("text/", "application/json")):
            return None
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(got.body)
        return dest
    except Exception:
        return None
