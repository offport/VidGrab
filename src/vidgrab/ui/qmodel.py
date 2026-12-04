"""QueueModel: a QAbstractTableModel over the engine's Item list (thumbnails cached in memory only)."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QAbstractTableModel, QModelIndex, QObject, Qt
from PySide6.QtGui import QPixmap

from ..core import quality
from ..core.model import DONE, Item, Settings, site_of
from . import theme

ItemRole = Qt.ItemDataRole.UserRole + 1

# Column order left-to-right: title, status, the short value columns, then Reason (the long text) last, then actions.
COL_VIDEO, COL_STATUS, COL_SITE, COL_PROGRESS, COL_QUALITY, COL_SIZE, COL_DURATION, COL_DATE, COL_REASON, COL_ACTIONS = range(10)
HEADERS = ["QUEUE", "STATUS", "WEBSITE", "PROGRESS", "QUALITY", "SIZE", "DURATION", "DATE", "INFO", ""]
WIDTHS = {COL_STATUS: 176, COL_SITE: 150, COL_PROGRESS: 104, COL_QUALITY: 96,
          COL_SIZE: 84, COL_DURATION: 84, COL_DATE: 150, COL_REASON: 300, COL_ACTIONS: 132}
# Quality, size and duration stay visible as long as there is room; website and progress are the first to go.
EXTRA_COLS = (COL_SITE, COL_PROGRESS, COL_SIZE, COL_DURATION, COL_DATE)
# Right-aligned value columns (numbers and short codes read better flush-right under a right-aligned head).
RIGHT_COLS = (COL_PROGRESS, COL_QUALITY, COL_SIZE, COL_DURATION)
# A click on a column head sorts by this key; a second click flips the direction.
COL_SORT_KEY = {COL_VIDEO: "name", COL_STATUS: "status", COL_SITE: "site",
                COL_PROGRESS: "progress", COL_QUALITY: "quality", COL_SIZE: "size", COL_DURATION: "length",
                COL_DATE: "date"}


def fmt_size(n: int | float | None) -> str:
    if not n:
        return ""
    n = float(n)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n:.0f} {unit}" if unit in ("B", "KiB") else f"{n:.1f} {unit}".replace(".0 ", " ")
        n /= 1024
    return ""


def fmt_speed(bps: float | None) -> str:
    if not bps:
        return ""
    mb = bps / 1e6
    return f"{mb:.1f} MB/s" if mb >= 0.1 else f"{bps / 1e3:.0f} KB/s"


def fmt_eta(sec: int | float | None) -> str:
    if sec is None or sec < 0:
        return ""
    sec = int(sec)
    h, m, s = sec // 3600, (sec % 3600) // 60, sec % 60
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def fmt_duration(sec: float | None) -> str:
    return fmt_eta(sec) if sec else ""


def date_text(item: Item) -> str:
    """The Date column: a short 'date downloaded' from the item's finish/start stamp (empty when unknown)."""
    s = item.finished or item.started
    if not s:
        return ""
    try:
        return datetime.fromisoformat(s).strftime("%d %b %y %H:%M")
    except ValueError:
        return s[:16].replace("T", " ")


def title_of(item: Item) -> str:
    if item.title:
        return item.title
    if item.file:
        return Path(item.file).stem
    return item.url


def display_title(item: Item) -> str:
    """Title with a leading star when favorited (shown the same way in the list and the grid)."""
    return ("★ " if getattr(item, "favorite", False) else "") + title_of(item)


def link_of(item: Item) -> str:
    """The source link shown under the title (empty for a library file whose link was not recovered)."""
    return item.original_url or ("" if item.url.startswith("file:") else item.url)


def domain_of(item: Item) -> str:
    """The Website column: the domain of the source link, else the row's own site."""
    if item.original_url:
        return site_of(item.original_url)
    return item.site


# Sort modes offered in the toolbar. "added" keeps the queue's own order (new on top, active floats up).
SORT_MODES = ("added", "date", "length", "size", "quality", "name")
SORT_LABELS = {"added": "Queue order", "date": "Date added", "length": "Length",
               "size": "Size", "quality": "Quality", "name": "Name"}


def search_text(item: Item) -> str:
    """Everything a smart search matches against: title, file name, site, both URLs, status, reason, codec info."""
    parts = [title_of(item), Path(item.file).name if item.file else "", item.site, item.url, item.original_url,
             item.status, item.reason, item.resolution, item.method, item.quality]
    return " ".join(p for p in parts if p).lower()


def reason_text(item: Item, settings: Settings) -> str:
    """The Reason column: progress while running, the saved summary when done, the plain-English cause otherwise."""
    st = item.status
    if st == DONE:
        bits = ["Saved"]
        if item.size_bytes:
            bits.append(fmt_size(item.size_bytes))
        q = quality.actual_label(item, settings)
        if q:
            bits.append(q)
        return ", ".join(bits)
    if st == "Downloading":
        if (item.percent or 0) > 0 or item.speed:
            parts = [f"{item.percent:.0f}%"]
            if item.speed:
                parts.append(fmt_speed(item.speed))
            if item.eta is not None:
                parts.append(f"ETA {fmt_eta(item.eta)}")
            return " · ".join(parts)
        return "Probing the page and formats"
    if st == "Queued":
        return "Waiting for a free slot"
    return item.reason or st


class QueueModel(QAbstractTableModel):
    def __init__(self, settings: Settings, parent: QObject | None = None):
        super().__init__(parent)
        self._all: list[Item] = []        # every row, in queue order
        self.items: list[Item] = []       # the rows actually shown: _all filtered by the search, then sorted
        self.settings = settings
        self.query = ""                   # smart-search text (lower-case); "" shows everything
        self._terms: list[str] = []       # the query split into words: every one must appear (any order)
        self.sort = "added"               # a key from _SORT_KEYS, or "added" for queue order
        self.sort_desc = True             # sort direction
        self.fav_only = False             # show only starred rows
        self.category = "all"             # all / downloading / queued / done / attention (the status filter)
        self.date_window = "all"          # all / today / week / month / year (filter by date downloaded)
        self.statuses: set[str] = set()   # advanced multi-status filter (keys from category_of); empty = all
        self.quality_min = 0              # advanced: minimum resolution height, 0 = any
        self.duration_bucket = ""         # "" = any; 0_10 / 10_20 / 20_40 / 40_plus (minutes)
        self.thumbs: dict[int, QPixmap] = {}  # item id -> pixmap, memory only (never written to disk)

    # --- filtering + sorting (both the list and the grid read self.items) --------------------------
    _SORT_KEYS = {
        "name": lambda it: title_of(it).lower(),
        "status": lambda it: it.status.lower(),
        "progress": lambda it: it.percent or 0.0,
        "quality": lambda it: quality.height_of(it.resolution) or 0,
        "size": lambda it: it.size_bytes or 0,
        "length": lambda it: it.duration_s or 0.0,
        "date": lambda it: it.finished or it.started or "",
        "site": lambda it: domain_of(it).lower(),
    }
    _TEXT_SORTS = {"name", "status"}

    @staticmethod
    def category_of(it: Item) -> str:
        from .grid import section_of  # the grid's grouping is the single source of truth
        return {"Downloading": "downloading", "Queued": "queued", "Done": "done",
                "Needs attention": "attention"}[section_of(it)]

    def _passthrough(self) -> bool:
        return (self.sort == "added" and not self.query and not self.fav_only
                and self.category == "all" and not self.statuses and not self.quality_min
                and not self.duration_bucket
                and self.date_window == "all")

    def _match(self, it: Item) -> bool:
        if self.fav_only and not it.favorite:
            return False
        if self.category != "all" and self.category_of(it) != self.category:
            return False
        if self.statuses and self.category_of(it) not in self.statuses:
            return False
        if self.quality_min and (quality.height_of(it.resolution) or 0) < self.quality_min:
            return False
        if self.duration_bucket and not self._in_duration_bucket(it):
            return False
        if not self._in_date_window(it):
            return False
        if self._terms:  # every word must appear somewhere, not necessarily together or in order
            text = search_text(it)
            return all(term in text for term in self._terms)
        return True

    def _in_date_window(self, it: Item) -> bool:
        if self.date_window == "all":
            return True
        s = it.finished or it.started
        if not s:
            return False
        try:
            dt = datetime.fromisoformat(s)
        except ValueError:
            return False
        now = datetime.now()
        if self.date_window == "today":
            return dt.date() == now.date()
        if self.date_window.startswith("older_"):   # older than a week/month/year
            days = {"older_week": 7, "older_month": 31, "older_year": 366}.get(self.date_window)
            return days is not None and (now - dt).days >= days
        days = {"week": 7, "month": 31, "year": 366}.get(self.date_window)   # newer than
        return days is not None and (now - dt).days < days

    def set_date_window(self, w: str) -> None:
        if w != self.date_window:
            self.date_window = w
            self._apply()

    def _ordered(self, lst: list[Item]) -> list[Item]:
        fn = self._SORT_KEYS.get(self.sort)
        return sorted(lst, key=fn, reverse=self.sort_desc) if fn else lst

    def _apply(self) -> None:
        self._terms = self.query.split()  # recomputed on every query/filter change (set_query, set_filters, clear)
        self.beginResetModel()
        self.items = self._ordered([i for i in self._all if self._match(i)])
        self.endResetModel()

    def set_sort(self, mode: str, desc: bool | None = None) -> None:
        if mode != "added" and mode not in self._SORT_KEYS:
            return
        if desc is None:  # first click: numbers biggest-first, text A-Z; re-click on the same key flips it
            desc = (not self.sort_desc) if mode == self.sort else (mode not in self._TEXT_SORTS)
        if mode == self.sort and desc == self.sort_desc:
            return
        self.sort, self.sort_desc = mode, desc
        self._apply()

    def set_query(self, text: str) -> None:
        q = (text or "").strip().lower()
        if q != self.query:
            self.query = q
            self._apply()

    def set_fav_only(self, on: bool) -> None:
        if bool(on) != self.fav_only:
            self.fav_only = bool(on)
            self._apply()

    def set_category(self, cat: str) -> None:
        if cat != self.category:
            self.category = cat
            self._apply()

    def set_quality_min(self, height: int) -> None:
        height = int(height or 0)
        if height != self.quality_min:
            self.quality_min = height
            self._apply()

    def _in_duration_bucket(self, it: Item) -> bool:
        if not it.duration_s:          # unknown length is excluded while a duration filter is set
            return False
        m = it.duration_s / 60.0
        return {"0_10": m < 10, "10_20": 10 <= m < 20, "20_40": 20 <= m < 40,
                "40_plus": m >= 40}.get(self.duration_bucket, True)

    def set_duration_bucket(self, bucket: str) -> None:
        bucket = bucket or ""
        if bucket != self.duration_bucket:
            self.duration_bucket = bucket
            self._apply()

    def set_filters(self, *, fav_only: bool, statuses: set[str],
                    date_window: str, quality_min: int, query: str) -> None:
        """Apply the advanced filters in one pass (both views read the same model)."""
        self.fav_only = bool(fav_only)
        self.statuses = set(statuses)
        self.date_window = date_window or "all"
        self.quality_min = int(quality_min or 0)
        self.query = (query or "").strip().lower()
        self.category = "all"  # the advanced status set supersedes the quick funnel category
        self._apply()

    def clear_filters(self) -> None:
        self.fav_only = False
        self.statuses = set()
        self.date_window = "all"
        self.quality_min = 0
        self.duration_bucket = ""
        self.query = ""
        self.category = "all"
        self._apply()

    def has_active_filters(self) -> bool:
        return bool(self.fav_only or self.statuses or self.quality_min
                    or self.duration_bucket or self.date_window != "all" or self.query
                    or self.category != "all")

    # Human labels for the filter chips (the search term stays in its own box, so it is not a chip).
    _CAT_LABELS = {"downloading": "Downloading", "queued": "Queued", "done": "Done", "attention": "Needs attention"}
    _DUR_LABELS = {"0_10": "0–10 min", "10_20": "10–20 min", "20_40": "20–40 min", "40_plus": "40+ min"}
    _DATE_LABELS = {"today": "Today", "week": "Newer than a week", "month": "Newer than a month",
                    "year": "Newer than a year", "older_week": "Older than a week",
                    "older_month": "Older than a month", "older_year": "Older than a year"}

    def active_filters(self) -> list[tuple[str, str]]:
        """The filters currently narrowing the view, as (key, label) pairs for removable chips."""
        out: list[tuple[str, str]] = []
        if self.category != "all":
            out.append(("category", self._CAT_LABELS.get(self.category, self.category)))
        if self.statuses:
            out.append(("statuses", "Status: " + ", ".join(sorted(self.statuses))))
        if self.fav_only:
            out.append(("fav", "Favorites"))
        if self.quality_min:
            out.append(("quality", f"≥ {self.quality_min}p"))
        if self.duration_bucket:
            out.append(("duration", self._DUR_LABELS.get(self.duration_bucket, self.duration_bucket)))
        if self.date_window != "all":
            out.append(("date", self._DATE_LABELS.get(self.date_window, self.date_window)))
        return out

    def clear_filter(self, key: str) -> None:
        """Remove one filter (from its chip's ✕) and re-apply."""
        resets = {"category": ("category", "all"), "statuses": ("statuses", set()), "fav": ("fav_only", False),
                  "quality": ("quality_min", 0),
                  "duration": ("duration_bucket", ""), "date": ("date_window", "all")}
        if key in resets:
            attr, value = resets[key]
            setattr(self, attr, value)
            self._apply()

    @property
    def all_items(self) -> list[Item]:
        return self._all

    # --- Qt model API -------------------------------------------------------------------------
    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self.items)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(HEADERS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return HEADERS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self.items)):
            return None
        it = self.items[index.row()]
        if role == ItemRole:
            return it
        c = index.column()
        if role == Qt.ItemDataRole.ToolTipRole:
            if c == COL_VIDEO:
                tip = f"<b>{title_of(it)}</b>"
                if it.original_url:
                    tip += f"<br>Source: {it.original_url}"
                if it.url and not it.url.startswith("file:") and it.url != it.original_url:
                    tip += f"<br>URL: {it.url}"
                if it.url.startswith("file:") and not it.original_url:
                    tip += "<br><i>Source link not saved in this file's sidecar</i>"
                if it.file:
                    tip += f"<br>File: {it.file}"
                return tip
            if c in (COL_REASON, COL_STATUS):
                return f"<b>{it.status}</b><br>{reason_text(it, self.settings)}"
            if c == COL_QUALITY:
                asked = it.quality or quality.label(self.settings.max_height, self.settings.audio_only)
                return f"Asked: {asked}" + (f"<br>Got: {it.resolution}" if it.resolution else "")
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            if c == COL_VIDEO:
                return display_title(it)
            if c == COL_STATUS:
                return theme.chip_for(it)[0]
            if c == COL_REASON:
                return reason_text(it, self.settings)
            if c == COL_SITE:
                return domain_of(it)
            if c == COL_PROGRESS:
                return f"{it.percent:.0f}%" if it.status in ("Downloading", DONE) and it.percent else ""
            if c == COL_QUALITY:
                return quality.actual_label(it, self.settings) if it.status == DONE else (it.quality or "")
            if c == COL_SIZE:
                return fmt_size(it.size_bytes)
            if c == COL_DURATION:
                return fmt_duration(it.duration_s)
            if c == COL_DATE:
                return date_text(it)
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        return Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable

    # --- mutation helpers (GUI thread) -------------------------------------------------------------
    def row_of(self, item_id: int) -> int:
        for i, it in enumerate(self.items):
            if it.id == item_id:
                return i
        return -1

    def item(self, item_id: int) -> Item | None:
        # search every row, not just the visible ones: engine callbacks must reach a row hidden by the search filter
        return next((it for it in self._all if it.id == item_id), None)

    def add(self, items: list[Item], at_top: bool = False) -> None:
        """Append, or (at_top) prepend so freshly added URLs show at the top of the list."""
        if not items:
            return
        self._all[0:0] = items if at_top else []
        if not at_top:
            self._all.extend(items)
        if self._passthrough():
            if at_top:
                self.beginInsertRows(QModelIndex(), 0, len(items) - 1)
                self.items[0:0] = items
            else:
                n = len(self.items)
                self.beginInsertRows(QModelIndex(), n, n + len(items) - 1)
                self.items.extend(items)
            self.endInsertRows()
        else:
            self._apply()

    def move_to_top(self, item_id: int) -> bool:
        """A row that starts downloading floats to the top, so the active ones are always in view (queue order only;
        under an explicit sort the sort governs the order)."""
        ra = next((i for i, it in enumerate(self._all) if it.id == item_id), -1)
        if ra > 0:
            self._all.insert(0, self._all.pop(ra))
        if self.sort != "added":
            return False
        r = self.row_of(item_id)
        if r <= 0:
            return False
        if not self.beginMoveRows(QModelIndex(), r, r, QModelIndex(), 0):
            return False
        self.items.insert(0, self.items.pop(r))
        self.endMoveRows()
        return True

    def remove_ids(self, ids: set[int]) -> list[Item]:
        removed = [it for it in self._all if it.id in ids]
        if not removed:
            return []
        self._all = [it for it in self._all if it.id not in ids]
        self._apply()
        for it in removed:
            self.thumbs.pop(it.id, None)
        return removed

    def refresh(self, item_id: int) -> None:
        r = self.row_of(item_id)
        if r >= 0:
            self.dataChanged.emit(self.index(r, 0), self.index(r, self.columnCount() - 1))

    def refresh_all(self) -> None:
        if self.items:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.items) - 1, self.columnCount() - 1))

    def thumb(self, item_id: int) -> QPixmap | None:
        """The thumbnail every view should draw."""
        return self.thumbs.get(item_id)

    def set_thumb(self, item_id: int, pm: QPixmap) -> None:
        self.thumbs[item_id] = pm
        self.refresh(item_id)

    def clear_thumbs(self) -> None:
        self.thumbs.clear()
