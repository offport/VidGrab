"""What the browser may see: a thread-safe snapshot of the queue, every row with the same facts the desktop grid
paints (section, chip, progress, quality, length, size, date, favorite), never a file path. Only Done rows with a
file are playable; the rest are shown as cards so the phone's grid reads like the desktop's."""
from __future__ import annotations

import threading
from dataclasses import dataclass
from pathlib import Path

from ..core import quality
from ..core.model import DONE, site_of
from ..core.status import chip_for, section_of

MIME = {".mp4": "video/mp4", ".m4v": "video/x-m4v", ".webm": "video/webm", ".mkv": "video/x-matroska",
        ".mov": "video/quicktime", ".ts": "video/mp2t", ".avi": "video/x-msvideo", ".m4a": "audio/mp4"}


@dataclass(frozen=True)
class Row:
    id: int
    title: str
    site: str
    path: str          # stays on the server: the browser only ever sees the id
    size: int
    duration: float
    resolution: str
    date: str          # ISO stamp of when the file landed (sortable)
    favorite: bool
    status: str = DONE
    section: str = "Done"             # Downloading / Queued / Done / Needs attention (core/status.section_of)
    chip: tuple[str, str, str] = ("DONE", "done", "check")   # text, colour state, icon (core/status.chip_for)
    percent: float = 100.0
    speed: float | None = None
    eta: int | None = None
    reason: str = ""
    quality: str = ""                 # the quality badge on a Done card, e.g. "1080p (asked 2160p)"
    link: str = ""                    # the source link shown under the title (never a file path)
    search: str = ""                  # what the smart search matches against (same fields as the desktop)
    order: int = 0                    # position in the queue (the desktop's "Queue order")

    @property
    def playable(self) -> bool:
        return self.status == DONE and bool(self.path)

    @property
    def mime(self) -> str:
        return MIME.get(Path(self.path).suffix.lower(), "application/octet-stream")

    def to_json(self) -> dict:
        return {"id": self.id, "title": self.title, "site": self.site, "size": self.size, "duration": self.duration,
                "resolution": self.resolution, "date": self.date, "favorite": self.favorite, "mime": self.mime,
                "ext": Path(self.path).suffix.lower().lstrip("."), "status": self.status, "section": self.section,
                "chip": {"text": self.chip[0], "state": self.chip[1], "icon": self.chip[2]},
                "percent": self.percent, "speed": self.speed, "eta": self.eta, "reason": self.reason,
                "quality": self.quality, "link": self.link, "search": self.search, "order": self.order,
                "playable": self.playable}


# Kept as the old name too: the first version of the server exposed Done rows as "Video".
Video = Row


def _title_of(it) -> str:
    if getattr(it, "title", ""):
        return it.title
    if getattr(it, "file", ""):
        return Path(it.file).stem
    return getattr(it, "url", "") or ""


def _domain_of(it) -> str:
    orig = getattr(it, "original_url", "") or ""
    return site_of(orig) if orig else (getattr(it, "site", "") or "")


def _link_of(it) -> str:
    orig = getattr(it, "original_url", "") or ""
    url = getattr(it, "url", "") or ""
    return orig or ("" if url.startswith("file:") else url)


def _search_text(it) -> str:
    """The desktop's smart-search blob: title, file name, site, both URLs, status, reason, codec info."""
    f = getattr(it, "file", "") or ""
    parts = [_title_of(it), Path(f).name if f else "", getattr(it, "site", "") or "", getattr(it, "url", "") or "",
             getattr(it, "original_url", "") or "", getattr(it, "status", "") or "", getattr(it, "reason", "") or "",
             getattr(it, "resolution", "") or "", getattr(it, "method", "") or "", getattr(it, "quality", "") or ""]
    return " ".join(p for p in parts if p).lower()


def row_of(it, order: int = 0, settings=None) -> Row:
    status = getattr(it, "status", "") or ""
    f = getattr(it, "file", "") or ""
    done = status == DONE and bool(f)
    return Row(id=int(it.id), title=_title_of(it), site=_domain_of(it), path=f if done else "",
               size=int(getattr(it, "size_bytes", 0) or 0), duration=float(getattr(it, "duration_s", 0) or 0.0),
               resolution=getattr(it, "resolution", "") or "",
               date=getattr(it, "finished", "") or getattr(it, "started", "") or "",
               favorite=bool(getattr(it, "favorite", False)), status=status, section=section_of(it),
               chip=chip_for(it), percent=float(getattr(it, "percent", 0) or 0.0),
               speed=getattr(it, "speed", None), eta=getattr(it, "eta", None), reason=getattr(it, "reason", "") or "",
               quality=quality.actual_label(it, settings) if done else "", link=_link_of(it),
               search=_search_text(it), order=order)


def video_of(it) -> Row | None:
    """A Done row with a file becomes a playable Row; anything else is None (the first API's contract)."""
    r = row_of(it)
    return r if r.playable else None


def snapshot(items, settings=None, everything: bool = True) -> list[Row]:
    """Every queue row in queue order (the desktop grid shows them all); everything=False keeps only playable."""
    out = []
    for n, it in enumerate(items):
        r = row_of(it, n, settings)
        if everything or r.playable:
            out.append(r)
    return out


class Catalog:
    """The current rows, plus page-wide facts (the frame wall's progress) and in-memory thumbnails for rows that
    have no file yet.
    The GUI replaces it whenever the queue changes; handlers read it."""

    def __init__(self, rows: list[Row] | None = None, meta: dict | None = None):
        self._lock = threading.Lock()
        self._rows: list[Row] = list(rows or [])
        self._by_id: dict[int, Row] = {r.id: r for r in self._rows}
        self._meta: dict = dict(meta or {})
        self._thumbs: dict[int, bytes] = {}

    def set(self, rows: list[Row], meta: dict | None = None, thumbs: dict[int, bytes] | None = None) -> None:
        with self._lock:
            self._rows = list(rows)
            self._by_id = {r.id: r for r in self._rows}
            if meta is not None:
                self._meta = dict(meta)
            if thumbs is not None:
                self._thumbs = dict(thumbs)

    def get(self) -> list[Row]:
        with self._lock:
            return list(self._rows)

    def by_id(self, vid: int) -> Row | None:
        with self._lock:
            return self._by_id.get(vid)

    def meta(self) -> dict:
        with self._lock:
            return dict(self._meta)

    def thumb(self, vid: int) -> bytes | None:
        with self._lock:
            return self._thumbs.get(vid)

    def has_thumb(self, vid: int) -> bool:
        with self._lock:
            return vid in self._thumbs

    def __len__(self) -> int:
        with self._lock:
            return len(self._rows)
