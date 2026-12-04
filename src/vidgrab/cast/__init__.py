"""Casting: the PC sends one video to a television on the same network, and the PC is the remote.

Two kinds of device are found and driven, with nothing but the standard library:
- DLNA / UPnP renderers (cast/dlna.py): most smart TVs (Sony, Samsung, LG, Philips, Panasonic...);
- Chromecast / Google Cast (cast/chromecast.py): Chromecast sticks, Android TV and Google TV boxes and sets.

Neither can sign in to the Serve page, so a cast has its own way of handing over the file (cast/stream.py): a small
plain-HTTP listener on the LAN that serves exactly one file, under a random link, to exactly one device, for as long
as the cast lasts. Nothing is announced on the network, and nothing but that one file can be asked for.
"""
from __future__ import annotations

from dataclasses import dataclass, field

DLNA, CHROMECAST = "dlna", "chromecast"
KIND_LABELS = {DLNA: "DLNA", CHROMECAST: "Chromecast"}

# what the remote shows; both protocols' own state names are folded into these
PLAYING, PAUSED, LOADING, IDLE = "playing", "paused", "loading", "idle"


@dataclass
class Device:
    kind: str                 # DLNA or CHROMECAST
    name: str                 # the name the device gives itself ("KD-65X7000G", "Living room TV")
    host: str                 # its address on the LAN
    model: str = ""
    port: int = 0             # Chromecast: its control port (8009)
    control: str = ""         # DLNA: the AVTransport control URL
    rendering: str = ""       # DLNA: the RenderingControl control URL ('' = no volume)
    connection: str = ""      # DLNA: the ConnectionManager control URL ('' = it does not say what it plays)
    sinks: tuple = field(default_factory=tuple)   # DLNA: the MIME types it says it plays (empty = it did not say)

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.host}:{self.name}"

    @property
    def label(self) -> str:
        return f"{self.name}  ·  {KIND_LABELS.get(self.kind, self.kind)}"


@dataclass
class Status:
    state: str = IDLE         # PLAYING / PAUSED / LOADING / IDLE
    position: float = 0.0     # seconds
    duration: float = 0.0     # seconds (0 = the device has not said)
    volume: int = -1          # 0..100 (-1 = unknown or not adjustable)
    error: str = ""           # why it stopped, in plain English ('' = no error)


class CastError(Exception):
    """A cast that could not be started or driven; the message is for the user, in plain English."""


VIDEO_MIME = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime", ".mkv": "video/x-matroska",
              ".webm": "video/webm", ".avi": "video/x-msvideo", ".ts": "video/mp2t", ".m2ts": "video/mp2t",
              ".mpg": "video/mpeg", ".mpeg": "video/mpeg", ".wmv": "video/x-ms-wmv", ".flv": "video/x-flv",
              ".3gp": "video/3gpp", ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".opus": "audio/ogg",
              ".ogg": "audio/ogg", ".flac": "audio/flac", ".wav": "audio/wav"}


def mime_of(path) -> str:
    from pathlib import Path
    return VIDEO_MIME.get(Path(str(path)).suffix.lower(), "video/mp4")


def fmt_time(seconds: float) -> str:
    s = max(0, int(seconds or 0))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def parse_time(text: str) -> float:
    """'H:MM:SS(.fff)' as seconds; 0 for anything else ('NOT_IMPLEMENTED', '')."""
    try:
        parts = [float(p) for p in str(text).strip().split(":")]
    except ValueError:
        return 0.0
    if not parts or len(parts) > 3 or any(p < 0 for p in parts):
        return 0.0
    out = 0.0
    for p in parts:
        out = out * 60 + p
    return out


def open_session(device: Device):
    """The remote for a device: a DlnaSession or a ChromecastSession (same methods: play / pause / resume / seek /
    stop / set_volume / status / close)."""
    if device.kind == CHROMECAST:
        from .chromecast import ChromecastSession
        return ChromecastSession(device)
    from .dlna import DlnaSession
    return DlnaSession(device)


def discover(timeout: float = 3.0) -> list[Device]:
    """Every castable device that answers within `timeout` seconds, both kinds asked at once, by name."""
    import threading
    from . import chromecast, dlna
    found: list[Device] = []
    lock = threading.Lock()

    def run(fn) -> None:
        try:
            got = fn(timeout)
        except Exception:
            got = []
        with lock:
            found.extend(got)

    threads = [threading.Thread(target=run, args=(fn,), daemon=True) for fn in (dlna.discover, chromecast.discover)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout + 8)
    seen, out = set(), []
    for d in sorted(found, key=lambda d: (d.name.lower(), d.kind)):
        if d.key not in seen:
            seen.add(d.key)
            out.append(d)
    return out
