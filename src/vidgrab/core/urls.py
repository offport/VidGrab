"""URL list parsing, redirect unwrapping, tracking-param stripping and dedup."""
from __future__ import annotations

import base64
import binascii
import html
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit

import requests

MAX_NEST = 5
MAX_HOPS = 10
HOP_TIMEOUT = 10
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")

REDIRECT_PATHS = {"goto", "redirect", "out", "away", "exit", "redir", "url", "l.php"}
REDIRECT_KEYS = ("url", "u", "q", "to", "target", "dest", "link")
SHORTENERS = {"t.co", "bit.ly", "goo.gl", "tinyurl.com", "ow.ly", "buff.ly", "is.gd",
              "lnkd.in", "rebrand.ly", "cutt.ly", "shorturl.at", "rb.gy", "t.ly"}
TRACKING_EXACT = {"fbclid", "gclid", "dclid", "gbraid", "wbraid", "msclkid", "yclid", "igshid",
                  "si", "feature", "mc_cid", "mc_eid", "ref_src", "_hsenc", "_hsmi", "spm",
                  "share_source", "trk", "mkt_tok", "share_id", "rdt", "ref", "ref_source"}

# Reddit: every front-end host maps to www; redd.it/<id> is the post; /s/<code> share links and
# v.redd.it/<id> need one network hop to reach the post.
REDDIT_HOSTS = {"reddit.com", "www.reddit.com", "old.reddit.com", "new.reddit.com", "np.reddit.com",
                "m.reddit.com", "i.reddit.com", "amp.reddit.com", "sh.reddit.com", "reddit.app.link"}
_RE_POST = re.compile(r"^/(?:r/(?P<sub>[\w-]+)/|user/[\w-]+/|u/[\w-]+/)?comments/(?P<id>[a-z0-9]{3,10})(?:/|$)", re.I)
_RE_SHORT = re.compile(r"^/(?P<id>[a-z0-9]{3,10})/?$", re.I)
_RE_SHARE = re.compile(r"^/r/[\w-]+/s/[\w-]+/?$", re.I)


@dataclass
class ParsedUrl:
    original_url: str
    url: str = ""
    valid: bool = True
    note: str = ""
    steps: list[str] = field(default_factory=list)


def _host(u: str) -> str:
    return (urlsplit(u).hostname or "").lower()


def _is_http(s: str) -> bool:
    return bool(re.match(r"^https?://[^\s/]+", s, re.I))


def _decode_target(value: str) -> str | None:
    """Percent-decode up to 3 times, else try base64. Returns an http(s) URL or None."""
    v = value.strip()
    for _ in range(3):
        if _is_http(v):
            return v
        nv = unquote(v)
        if nv == v:
            break
        v = nv
    if _is_http(v):
        return v
    try:
        pad = "=" * (-len(v) % 4)
        dec = base64.urlsafe_b64decode(v + pad).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None
    dec = unquote(dec.strip())
    return dec if _is_http(dec) else None


def _wrapped_target(u: str) -> tuple[str, str] | None:
    """If u is a known redirect wrapper, return (target, rule). Offline only."""
    parts = urlsplit(u)
    host = (parts.hostname or "").lower()
    params = dict(parse_qsl(parts.query, keep_blank_values=True))
    segs = [s.lower() for s in parts.path.split("/") if s]
    last = segs[-1] if segs else ""

    def pick(keys: tuple[str, ...]) -> str | None:
        for k in keys:
            if k in params:
                t = _decode_target(params[k])
                if t:
                    return t
        return None

    rules: list[tuple[bool, tuple[str, ...], str]] = [
        (".google." in f".{host}" and last == "url", ("q", "url"), "google /url"),
        (host.endswith("youtube.com") and last == "redirect", ("q",), "youtube redirect"),
        (host.endswith("facebook.com") and last == "l.php", ("u",), "facebook l.php"),
        (host.endswith("safelinks.protection.outlook.com"), ("url",), "outlook safelinks"),
        (host == "out.reddit.com", ("url",), "reddit out"),
        (any(s in REDIRECT_PATHS for s in segs), REDIRECT_KEYS, f"redirect param ({last or host})"),
    ]
    for match, keys, rule in rules:
        if match:
            t = pick(keys)
            if t:
                return t, rule
    return None


def unwrap_offline(u: str) -> tuple[str, list[str]]:
    steps: list[str] = []
    for _ in range(MAX_NEST):
        hit = _wrapped_target(u)
        if not hit or hit[0] == u:
            break
        u = hit[0]
        steps.append(f"unwrapped {hit[1]} -> {u}")
    return u, steps


def reddit_canonical(u: str) -> str | None:
    """Offline Reddit canonical form, or None if u is not a Reddit post/short link.
    www/old/new/np/m.reddit.com/r/<sub>/comments/<id>/... -> https://www.reddit.com/r/<sub>/comments/<id>
    redd.it/<id> -> https://www.reddit.com/comments/<id>. Share (/s/) and v.redd.it links are left for the network hop."""
    p = urlsplit(u)
    host = (p.hostname or "").lower()
    if host == "redd.it":
        m = _RE_SHORT.match(p.path)
        return f"https://www.reddit.com/comments/{m.group('id').lower()}" if m else None
    if host not in REDDIT_HOSTS:
        return None
    m = _RE_POST.match(p.path)
    if not m:
        return None
    sub, pid = m.group("sub"), m.group("id").lower()
    return f"https://www.reddit.com/r/{sub}/comments/{pid}" if sub else f"https://www.reddit.com/comments/{pid}"


def is_reddit(u: str) -> bool:
    host = _host(u)
    return host in REDDIT_HOSTS or host in ("redd.it", "v.redd.it")


def needs_network(u: str) -> bool:
    """Still looks like a redirector/shortener after offline unwrapping."""
    host = _host(u)
    path = urlsplit(u).path
    segs = [s.lower() for s in path.split("/") if s]
    if host == "v.redd.it" or (host in REDDIT_HOSTS and _RE_SHARE.match(path)):
        return True  # v.redd.it/<id> 302s to the post; /r/<sub>/s/<code> 302s to the full post URL
    return host in SHORTENERS or (".google." in f".{host}" and segs[-1:] == ["url"]) \
        or any(s in REDIRECT_PATHS for s in segs)


# <meta http-equiv="refresh" content="0;url=..."> in either attribute order, with or without quotes round the URL
# (Google's /url stub writes content= first, inside <noscript>).
_META_TAG = re.compile(r"<meta\b[^>]*>", re.I)
_META_REFRESH = re.compile(r"""http-equiv\s*=\s*["']?\s*refresh""", re.I)
_META_URL = re.compile(r"""content\s*=\s*["'][^"'>]*?url\s*=\s*["']?([^"'>]+)""", re.I)
_JSLOC = re.compile(r'(?:window|document|top)\.location(?:\.href)?\s*=\s*["\']([^"\']+)["\']', re.I)
# Google's /url page for its token links (url=CAES...): var redirectUrl='https://...'; google.navigateTo(...)
_JSVAR = re.compile(r"""\bredirectUrl\s*=\s*["']([^"']+)["']""", re.I)
_ANCHOR = re.compile(r'<a[^>]+href=["\'](https?://[^"\']+)["\']', re.I)

_STRIP = re.compile(r"<(script|style|noscript)[^>]*>.*?</\1\s*>|<[^>]+>", re.I | re.S)
_AD_TARGET = re.compile(r"[?&](placement|zoneid|zone_id|zid|clickid|aff_?id|popunder)=|/iframe(\?|$)|popunder|/adv?/", re.I)
_NOJS = re.compile(r"nojs|no-js|noscript|enable-?javascript", re.I)
STUB_TEXT_MAX = 1500  # a redirect stub has (almost) no visible text; a content page with an ad script has plenty


def visible_text_len(body: str) -> int:
    return len(re.sub(r"\s+", " ", _STRIP.sub(" ", body)).strip())


def _meta_refresh(body: str) -> str | None:
    for tag in _META_TAG.findall(body):
        if _META_REFRESH.search(tag):
            m = _META_URL.search(tag)
            if m:
                return m.group(1).strip()
    return None


def _next_from_html(base: str, body: str) -> str | None:
    t = _meta_refresh(body)
    if t:
        return urljoin(base, html.unescape(t))
    # A JS location assignment counts only on a redirect stub. On a full page it is an ad popunder or
    # anti-adblock script, and following it would swap the video for the ad (seen with an ad-network iframe host).
    m = _JSLOC.search(body) or _JSVAR.search(body)
    if m and visible_text_len(body) <= STUB_TEXT_MAX:
        t = urljoin(base, html.unescape(m.group(1).strip()))
        if not _AD_TARGET.search(t):
            return t
    if "redirect notice" in body.lower():  # Google interstitial: first external link
        for m in _ANCHOR.finditer(body):
            t = html.unescape(m.group(1))
            if ".google." not in f".{_host(t)}":
                return t
    return None


def follow_redirects(u: str, session: requests.Session | None = None) -> tuple[str, list[str]]:
    """Follow the HTTP/meta/JS redirect chain (max 10 hops, no cookies kept)."""
    s = session or requests.Session()
    s.headers["User-Agent"] = UA
    steps: list[str] = []
    for _ in range(MAX_HOPS):
        s.cookies.clear()
        try:
            r = s.head(u, allow_redirects=False, timeout=HOP_TIMEOUT)
            if r.status_code in (405, 403, 400) or not r.is_redirect:
                r = s.get(u, allow_redirects=False, timeout=HOP_TIMEOUT, stream=True)
        except requests.RequestException as e:
            steps.append(f"redirect follow stopped: {type(e).__name__}")
            break
        nxt = None
        if r.is_redirect and r.headers.get("location"):
            nxt = urljoin(u, r.headers["location"])
        elif "html" in r.headers.get("content-type", ""):
            body = r.raw.read(200_000, decode_content=True).decode("utf-8", "replace") if r.raw else r.text
            nxt = _next_from_html(u, body)
        r.close()
        if not nxt or nxt == u:
            break
        if _NOJS.search(nxt):
            steps.append(f"redirect to {nxt} not followed: the site sends clients without JavaScript to a no-JS page; "
                         "keeping the original URL")
            break
        steps.append(f"hop {r.status_code} -> {nxt}")
        u, more = unwrap_offline(nxt)
        steps += more
    return u, steps


# Some sites prefix video paths with a locale (/fr/, /de/, ...) that their yt-dlp extractor does not match, so
# yt-dlp falls back to the generic extractor and picks an unknown-quality file. The ladder asks yt-dlp whether the
# bare URL has a real extractor (engine.py) and switches to it; this helper only strips the segment.
_LANGS = {"en", "es", "fr", "de", "it", "pt", "ru", "nl", "pl", "tr", "ja", "ko", "zh", "ar", "sv", "cs", "da", "fi",
          "hu", "ro", "el", "no", "id", "th", "vi", "uk", "he", "hi", "ms", "bg", "sk", "hr", "sr", "lt", "lv", "et"}


def drop_locale_prefix(u: str) -> str:
    """Strip a leading language-code path segment (fr, de, ...) when more path follows; otherwise unchanged."""
    sp = urlsplit(u)
    segs = sp.path.split("/")
    if len(segs) > 2 and segs[1].lower() in _LANGS and any(segs[2:]):
        return urlunsplit((sp.scheme, sp.netloc, "/" + "/".join(segs[2:]), sp.query, sp.fragment))
    return u


def normalise(u: str) -> str:
    """Lower-case scheme/host, drop tracking params and the fragment. Reddit posts get one canonical form."""
    r = reddit_canonical(u)
    if r:
        return r
    p = urlsplit(u)
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
         if not (k.lower().startswith("utm_") or k.lower() in TRACKING_EXACT)]
    netloc = p.netloc.lower()
    if (p.scheme == "https" and netloc.endswith(":443")) or (p.scheme == "http" and netloc.endswith(":80")):
        netloc = netloc.rsplit(":", 1)[0]
    return urlunsplit((p.scheme.lower(), netloc, p.path or "/", urlencode(q, doseq=True), ""))


def resolve(line: str, network: bool = True) -> ParsedUrl:
    item = ParsedUrl(original_url=line)
    cand = line
    if not re.match(r"^[a-z][a-z0-9+.-]*://", cand, re.I) and re.match(r"^(www\.)?[\w-]+(\.[\w-]+)+(/|$)", cand):
        cand = "https://" + cand
    if not _is_http(cand) or " " in cand:
        item.valid, item.note = False, "Not a URL"
        return item
    u, item.steps = unwrap_offline(cand)
    if network and needs_network(u):
        u, more = follow_redirects(u)
        item.steps += more
    item.url = normalise(u)
    return item


def parse_list(text: str, network: bool = True, keep_invalid: bool = True) -> tuple[list[ParsedUrl], int, int]:
    """Parse a pasted list. Returns (items, duplicates_dropped, non_url_lines_ignored).
    With keep_invalid=False (the GUI) a line that is not a URL is silently ignored, not added as a row; the count
    of such lines is returned so the caller can say how many were accepted vs ignored."""
    out: list[ParsedUrl] = []
    seen: set[str] = set()
    dups = ignored = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        item = resolve(line, network=network)
        if item.valid:
            if item.url in seen:
                dups += 1
                continue
            seen.add(item.url)
        elif not keep_invalid:
            ignored += 1
            continue
        out.append(item)
    return out, dups, ignored
