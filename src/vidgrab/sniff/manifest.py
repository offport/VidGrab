"""HLS / DASH manifest helpers: DRM detection (never circumvented), variant choice, ad-segment skipping.

Plain AES-128 HLS encryption (a key URL the player fetches) is not DRM and ffmpeg handles it.
SAMPLE-AES, FairPlay / Widevine / PlayReady key formats and DASH ContentProtection are DRM:
the video is reported as "DRM: intentionally unsupported" and nothing else is attempted.
"""
from __future__ import annotations

import re
from urllib.parse import urljoin

from .candidates import iso_duration

WIDEVINE = "edef8ba9-79d6-4ace-a3c8-27dcd51d21ed"
PLAYREADY = "9a04f079-9840-4286-ab92-e65be0885f95"
FAIRPLAY_KEYFORMAT = "com.apple.streamingkeydelivery"

_DRM: list[tuple[str, re.Pattern]] = [
    ("SAMPLE-AES", re.compile(r"METHOD=SAMPLE-AES", re.I)),
    ("FairPlay KEYFORMAT", re.compile(re.escape(FAIRPLAY_KEYFORMAT), re.I)),
    ("Widevine", re.compile(WIDEVINE + r"|widevine", re.I)),
    ("PlayReady", re.compile(PLAYREADY + r"|playready", re.I)),
    ("DASH ContentProtection", re.compile(r"<(?:\w+:)?ContentProtection\b", re.I)),
    ("pssh box", re.compile(r"<(?:\w+:)?pssh\b|cenc:pssh", re.I)),
]
_ATTR = re.compile(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)')
_EXTINF = re.compile(r"^#EXTINF:\s*(-?\d+(?:\.\d+)?)", re.M)
_MPD_DUR = re.compile(r'mediaPresentationDuration="([^"]+)"')
AD_START = re.compile(r"^#EXT-X-CUE-OUT(?!-CONT)|^#EXT-OATCLS-SCTE35|^#EXT-X-SCTE35|"
                      r"^#EXT-X-DATERANGE:.*(SCTE35-OUT|SCTE35-CMD|CLASS=\"com\.apple\.hls\.interstitial\"|X-AD)", re.I)
AD_END = re.compile(r"^#EXT-X-CUE-IN|^#EXT-X-DATERANGE:.*SCTE35-IN", re.I)
_SEGMENT_TAGS = ("#EXTINF", "#EXT-X-BYTERANGE", "#EXT-X-DISCONTINUITY", "#EXT-X-PROGRAM-DATE-TIME")
_URI_TAGS = ("#EXT-X-KEY", "#EXT-X-MAP", "#EXT-X-SESSION-KEY", "#EXT-X-MEDIA", "#EXT-X-I-FRAME-STREAM-INF")


def detect_drm(text: str) -> str | None:
    """Name of the first DRM marker found in an HLS/DASH manifest, or None."""
    for label, rx in _DRM:
        if rx.search(text):
            return label
    return None


def is_hls(text: str) -> bool:
    return text.lstrip().startswith("#EXTM3U")


def is_master(text: str) -> bool:
    return "#EXT-X-STREAM-INF" in text


def is_dash(text: str) -> bool:
    return "<MPD" in text[:8192]


def _attrs(s: str) -> dict[str, str]:
    return {k: v.strip('"') for k, v in _ATTR.findall(s)}


def pick_variant(text: str, base_url: str, max_height: int | None = None) -> tuple[str, int] | None:
    """Best variant of a master playlist: highest bandwidth with height <= max_height (if set);
    when nothing fits under max_height, the best overall (quality is "up to", never a failure).
    Returns (absolute URI, height or 0)."""
    lines = text.splitlines()
    variants: list[tuple[int, int, str]] = []
    for i, line in enumerate(lines):
        if not line.startswith("#EXT-X-STREAM-INF"):
            continue
        a = _attrs(line.split(":", 1)[1] if ":" in line else "")
        uri = next((l.strip() for l in lines[i + 1:] if l.strip() and not l.startswith("#")), None)
        if not uri:
            continue
        try:
            bw = int(a.get("AVERAGE-BANDWIDTH") or a.get("BANDWIDTH") or 0)
        except ValueError:
            bw = 0
        res = a.get("RESOLUTION", "")
        height = int(res.split("x")[1]) if "x" in res and res.split("x")[1].isdigit() else 0
        variants.append((bw, height, urljoin(base_url, uri)))
    if not variants:
        return None
    allowed = [v for v in variants if not max_height or not v[1] or v[1] <= max_height]
    best = max(allowed or variants, key=lambda v: (v[0], v[1]))
    return best[2], best[1]


def hls_duration(text: str) -> float | None:
    durs = [float(m.group(1)) for m in _EXTINF.finditer(text)]
    return sum(durs) if durs else None


def dash_duration(text: str) -> float | None:
    m = _MPD_DUR.search(text)
    return iso_duration(m.group(1)) if m else None


def _abs_uri(line: str, base_url: str) -> str:
    return re.sub(r'URI="([^"]*)"', lambda m: f'URI="{urljoin(base_url, m.group(1))}"', line)


def strip_ad_segments(text: str, base_url: str) -> tuple[str, int]:
    """Rewrite a media playlist without the segments between ad cue markers
    (#EXT-X-CUE-OUT / #EXT-X-CUE-IN, SCTE-35 DATERANGE, #EXT-OATCLS-SCTE35), with absolute URIs
    so the result can be fed to ffmpeg from a local file. Returns (playlist, skipped_segments).
    DATERANGE markers are treated positionally, which is an approximation."""
    out: list[str] = []
    pending: list[str] = []  # segment-scoped tags waiting for their URI line
    in_ad = False
    just_skipped = False
    skipped = 0
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if AD_END.match(line):
            in_ad = False
            pending = []
            continue
        if AD_START.match(line):
            in_ad = True
            pending = []
            continue
        if line.startswith("#"):
            if line.startswith("#EXT-X-CUE-OUT-CONT"):
                continue
            if line.startswith(_URI_TAGS):
                line = _abs_uri(line, base_url)
            if line.startswith(_SEGMENT_TAGS):
                pending.append(line)
            else:
                out.append(line)
            continue
        if in_ad:
            skipped += 1
            just_skipped = True
            pending = []
            continue
        if just_skipped:  # the content before and after the ad is continuous
            pending = [p for p in pending if not p.startswith("#EXT-X-DISCONTINUITY")]
            just_skipped = False
        out += pending
        out.append(urljoin(base_url, line))
        pending = []
    return "\n".join(out) + "\n", skipped
