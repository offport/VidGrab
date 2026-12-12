"""Main window to design/mockup-main.html: top bar over the hero, queue list + collapsible log, status bar."""
from __future__ import annotations

import os
import subprocess
import threading
import time
from dataclasses import fields
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, QRect, Qt, QTimer, QUrl
from PySide6.QtGui import QAction, QDesktopServices, QFontMetrics, QGuiApplication, QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (QApplication, QComboBox, QDialog, QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QMainWindow, QMenu, QMessageBox, QPushButton, QStackedWidget,
                               QStatusBar, QVBoxLayout, QWidget)

from ..core import bins, library, quality
from ..core.faillog import FailureLog
from ..core.favorites import Favorites
from ..core.model import DONE, PAUSED, QUEUED, RUNNING, Item, Settings, delete_files
from ..core.privacy import PrivateSession, default_state_dir
from ..core.urls import ParsedUrl
from ..ladder import classify as C
from ..ladder.queue import summary
from ..serve.catalog import Catalog, snapshot as catalog_snapshot
from ..serve.server import ServeConfig, VidGrabServer
from . import icons, paths, theme
from .delegate import FilterBar, QueueHeader, QueueView
from .grid import QueueGrid
from .canvas import CanvasView
from .dialogs import (AdvancedFiltersDialog, FailureLogDialog, AboutDialog, AddUrlsDialog,
                      SettingsDialog, Toast, pick_files, pick_folder)
from .hero import HeroStrip
from .logpanel import LogPanel
from .castdialog import CastDialog
from .lockscreen import LockWindow
from ..cast.remote import Remote as CastRemote
from .servedialog import ServeDialog, describe as describe_serve
from .remote import RemoteLibrary
from .player import PlayerDialog
from .trickplay import HoverPreview, StripJob, StripSignals, ThumbStrip
from .qmodel import (COL_DATE, COL_DURATION, COL_QUALITY, COL_STATUS, COL_SORT_KEY, ItemRole,
                     QueueModel, fmt_eta, fmt_speed, title_of)
from .workers import (EngineBridge, ExportJob, FramesJob, LibraryJob, MetaJob, ParseJob,
                      ServeStartJob, Signals, ThumbJob, UpdateJob, pool)
from .reel import ReelJob, ReelSignals

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ITEM_FIELDS = {f.name for f in fields(Item)} - {"id", "log"}
COMPACT_BELOW = 1200  # top bar: under this width the secondary buttons lose their words (icon + tooltip only) and
#                       the lockup its wordmark; the full-label bar needs about 1190 px with icon-only pills
PILLS_COMPACT_BELOW = 1440  # the LOCK pill keeps only its padlock under this width


class QualityCombo(QComboBox):
    """QComboBox with a painted chevron (QSS cannot draw one without an image file, and VidGrab writes none)."""

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        from PySide6.QtGui import QPainter
        p = QPainter(self)
        icons.paint(p, "chevd", self.width() - 22, (self.height() - 14) // 2, 14, theme.TEXT2, 2.0)
        p.end()


def _ts_to_ms(ts) -> int:
    """Parse a frame timestamp ('M:SS', 'H:MM:SS', or seconds) into milliseconds; 0 when unknown."""
    if not ts:
        return 0
    s = str(ts).strip()
    try:
        if ":" in s:
            sec = 0.0
            for part in s.split(":"):
                sec = sec * 60 + float(part)
            return int(sec * 1000)
        return int(float(s) * 1000)
    except ValueError:
        return 0


class MainWindow(QMainWindow):
    def __init__(self, settings: Settings, session: PrivateSession):
        super().__init__()
        self.settings, self.session = settings, session
        self.faillog = FailureLog(settings.output_root)  # links that failed and why, in the output folder
        self.favorites = Favorites(settings.output_root)  # starred videos, kept with the videos (not in the app)
        self.sig = Signals()
        self.bridge = EngineBridge(settings, session, self.sig)
        self.closing = threading.Event()
        self.reel_sig = ReelSignals()
        self.reel_sig.frame.connect(self._on_reel_frame)
        self._reel_started = False
        self.tools_ready = False
        self._lib_scan: tuple[int, int] | None = None  # (files checked, files total) while the library scan runs
        self.stop_requested = False
        self.pending_autostart = False
        self.thumb_requested: set[int] = set()
        self.players: list[PlayerDialog] = []
        self._hover_strips: dict[int, ThumbStrip] = {}   # item id -> built scrub strip (cache)
        self._hover_building: set[int] = set()
        self._hover_key: int | None = None
        self._hover_pending: tuple[Item, object] | None = None
        self.screens_dir: Path | None = None
        self.screens_taken: set[str] = set()
        self.quit_when_done = False
        self.export_dir: Path | None = None  # --export DIR: write report.csv + failed.txt when the run finishes
        self._dirty = True
        self.server: VidGrabServer | None = None   # the web server behind the SERVE pill (vidgrab/serve)
        self._serve_starting = False               # the certificate is being fetched / the port bound (worker)
        self._serve_cancel = False                 # Stop was pressed while starting: discard the server when ready
        self._serve_show_when_ready = False        # the user started it: show the link + QR window once it is up
        self.serve_dlg: ServeDialog | None = None  # the Serve window (ui/servedialog.py), made on first use
        self.cast_dlg: CastDialog | None = None    # the Cast window (ui/castdialog.py), made on first use
        self.lock_win: LockWindow | None = None    # the lock (ui/lockscreen.py), made on first use
        self.caster = CastRemote(autopoll=1.0)     # one cast at a time, for the Cast window and the phone's Cast sheet
        self._thumb_bytes: dict[int, bytes] = {}   # thumbnails of rows that have no file yet (for the phone's cards)
        self._frames_progress: tuple[int, int] | None = None   # Canvas frame extraction (done, total), for the phone
        self._serve_timer = QTimer(self)           # while serving: refresh the browser's catalog from the queue
        self._serve_timer.setInterval(1000)
        self._serve_timer.timeout.connect(self._push_catalog)
        self.remote = RemoteLibrary(self)          # the phone's "Where are the videos?" sheet (ui/remote.py)

        self.setWindowTitle("VidGrab")
        self.setMinimumSize(theme.MIN_W, theme.MIN_H)
        self.resize(theme.DESIGN_W, theme.DESIGN_H)
        self.setAcceptDrops(True)
        self._build()
        self._wire()
        self.tick = QTimer(self)
        self.tick.setInterval(200)
        self.tick.timeout.connect(self._on_tick)
        self.tick.start()
        self._center()
        if settings.serve_autostart and settings.serve_user and settings.serve_password_hash:
            QTimer.singleShot(0, self.start_serving)

    # ------------------------------------------------------------------ build
    def _build(self) -> None:
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        v = QVBoxLayout(root)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        self.hero = HeroStrip(root)
        v.addWidget(self.hero)
        self.topbar = self._build_topbar(self.hero)  # overlays the hero's top TOPBAR_H px

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(theme.PAD, 0, theme.PAD, 0)
        lv.setSpacing(0)
        self.model = QueueModel(self.settings, self)
        self.view = QueueView(self.model)
        self.grid = QueueGrid(self.model)
        self.header = QueueHeader(self.view)
        lv.addWidget(self.header)
        self.filterbar = FilterBar()  # removable chips for the active filters; width-independent, hidden when none
        lv.addWidget(self.filterbar)
        self.stack = QStackedWidget()
        self.canvas = CanvasView(self.settings)
        self.canvas.set_library(self.settings.output_root)
        self.canvas.activated.connect(self._play_frame)
        self.stack.addWidget(self.view)
        self.stack.addWidget(self.grid)
        self.stack.addWidget(self.canvas)
        lv.addWidget(self.stack, 1)
        self.hover_preview = HoverPreview(self)  # animated scrub preview shown while hovering a list row / grid card
        self._hover_sig = StripSignals()
        self._hover_sig.ready.connect(self._on_hover_strip)
        self._hover_sig.failed.connect(self._on_hover_strip_failed)
        self._hover_timer = QTimer(self)      # a short rest on a row before the preview builds/shows
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(260)
        self._hover_timer.timeout.connect(self._hover_fire)
        body.addWidget(left, 1)
        v.addLayout(body, 1)
        # The live log is not docked; it opens as its own window from the gear menu, so the list uses the full width.
        self.log = LogPanel()
        self.log_window = QDialog(self)
        self.log_window.setObjectName("logWindow")
        self.log_window.setWindowTitle("VidGrab · Live log")
        self.log_window.resize(820, 520)
        _lw = QVBoxLayout(self.log_window)
        _lw.setContentsMargins(0, 0, 0, 0)
        _lw.addWidget(self.log)

        sb = QStatusBar()
        sb.setSizeGripEnabled(False)
        self.setStatusBar(sb)
        self.sb_counts = QLabel()
        self.sb_counts.setObjectName("sbCounts")
        self.sb_counts.setTextFormat(Qt.TextFormat.RichText)
        sb.addWidget(self.sb_counts, 1)
        self.sb_serve = QPushButton()
        self.sb_serve.setObjectName("folderLink")
        self.sb_serve.setIcon(icons.icon("globe", theme.RED, 14))
        self.sb_serve.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sb_serve.setToolTip("Serving to phones: click to open the page in this PC's browser")
        self.sb_serve.clicked.connect(self.open_serve_url)
        self.sb_serve.hide()
        sb.addPermanentWidget(self.sb_serve)
        self.sb_folder = QPushButton()
        self.sb_folder.setObjectName("folderLink")
        self.sb_folder.setIcon(icons.icon("folder", theme.TEXT2, 14))
        self.sb_folder.setCursor(Qt.CursorShape.PointingHandCursor)
        self.sb_folder.setToolTip("Open the output folder")
        self.sb_folder.clicked.connect(lambda: self.open_path(self.settings.output_root))
        sb.addPermanentWidget(self.sb_folder)
        self.toast = Toast(root)
        self._update_folder_labels()
        self._update_counts()

    def _build_topbar(self, parent: QWidget) -> QWidget:
        bar = QWidget(parent)
        bar.setObjectName("topbar")
        bar.setFixedHeight(theme.TOPBAR_H)
        h = QHBoxLayout(bar)
        h.setContentsMargins(theme.PAD, 0, theme.PAD, 0)
        h.setSpacing(theme.GAP)
        # the lockup, one picture: the mark with the wordmark beside it (icons.lockup_pixmap). Compact: the mark alone.
        dpr = self.screen().devicePixelRatio() if self.screen() else 1.0
        self._brand_full = icons.lockup_pixmap(theme.LOGO_PX, theme.WORD_PX, theme.WORDMARK,
                                               theme.display_font(theme.WORD_PX, 2.0), theme.LOGO_BODY_Y, theme.WORD_GAP, dpr)
        self._brand_mark = icons.logo_pixmap(theme.LOGO_PX, dpr)
        brand = self.brand = QLabel()
        brand.setObjectName("wordmark")
        self._set_brand(self._brand_full)
        h.addWidget(brand)
        h.addSpacing(12)

        def btn(text: str, icon: str, slot, primary: bool = False, tip: str = "") -> QPushButton:
            b = QPushButton(text)
            b.setIcon(icons.icon(icon, theme.TEXT))
            b.setIconSize(icons.icon_size(16))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            if primary:
                b.setProperty("primary", True)
            if tip:
                b.setToolTip(tip)
            b.clicked.connect(slot)
            h.addWidget(b)
            return b

        self.b_add = btn("Add URLs", "plus", self.add_dialog, primary=True, tip="Add URLs (Ctrl+N)")
        self.b_import = btn("Import .txt", "file", self.import_txt, tip="Import a text file, one URL per line (Ctrl+O)")
        self.b_paste = btn("Paste", "paste", self.paste, tip="Add the URLs on the clipboard (Ctrl+V)")
        sep = QFrame()
        sep.setObjectName("sep")
        h.addWidget(sep)
        self.b_start = btn("Start", "play", self.start, tip="Run the ladder on every queued URL")
        self.b_pause = btn("Pause", "pause", self.pause_toggle,
                           tip="Pause: no new downloads start; the running ones finish")
        self.b_stop = btn("Stop", "stop", self.stop, tip="Stop: kills the running tools and leaves the rest queued")
        self.quality = QualityCombo()
        self.quality.setObjectName("quality")
        self.quality.addItems(list(quality.LABELS))
        self.quality.setCurrentText(quality.label(self.settings.max_height, self.settings.audio_only))
        self.quality.setToolTip("Quality for newly added URLs ('up to', with graceful fallback). "
                                "Right-click a row to change one video.")
        self.quality.setCursor(Qt.CursorShape.PointingHandCursor)
        self.quality.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        h.addWidget(self.quality)
        # Search, sorting and the status/favorites filter all live in the queue header (search after QUEUE · N and the
        # LIST/GRID toggle; click a column to sort; the funnel to filter), so the top bar stays uncrowded.
        h.addStretch(1)
        self.b_filter = QPushButton()
        self.b_filter.setObjectName("filterbtn")
        self.b_filter.setIcon(icons.icon("filter", theme.TEXT2))
        self.b_filter.setIconSize(icons.icon_size(18))
        self.b_filter.setCursor(Qt.CursorShape.PointingHandCursor)
        self.b_filter.setToolTip("Filter the queue — status, quality, duration, date (any window width)")
        self.b_filter.clicked.connect(self._open_filter_menu)
        h.addWidget(self.b_filter)
        sep2 = QFrame()
        sep2.setObjectName("sep")
        h.addWidget(sep2)
        self.b_folder = QPushButton()
        self.b_folder.setObjectName("folder")
        self.b_folder.setIcon(icons.icon("folder", theme.TEXT2))
        self.b_folder.setIconSize(icons.icon_size(16))
        self.b_folder.setCursor(Qt.CursorShape.PointingHandCursor)
        self.b_folder.clicked.connect(self.pick_output_folder)
        self.b_folder.setMinimumWidth(84)   # shows just the folder's leaf name now, so it needs less room
        self.b_folder.setMaximumWidth(220)
        h.addWidget(self.b_folder)
        self._labelled = [(self.b_import, "Import .txt"), (self.b_paste, "Paste"), (self.b_start, "Start"),
                          (self.b_pause, "Pause"), (self.b_stop, "Stop")]
        self._compact = False
        self._pills_compact = False
        self.b_lock = QPushButton()   # the lock (ui/lockscreen.py): the windows off the screen, everything keeps running
        self.b_lock.setObjectName("serve")
        self.b_lock.setFont(theme.font(theme.BODY, 11, 700, spacing=1.0))
        self.b_lock.setCursor(Qt.CursorShape.PointingHandCursor)
        self.b_lock.setIcon(icons.icon("lock", theme.TEXT3, 14))
        self.b_lock.setIconSize(icons.icon_size(14))
        self.b_lock.clicked.connect(self.lock)
        self._update_lock()
        h.addWidget(self.b_lock)
        self.b_serve = QPushButton()
        self.b_serve.setObjectName("serve")
        self.b_serve.setFont(theme.font(theme.BODY, 11, 700, spacing=1.0))
        self.b_serve.setCursor(Qt.CursorShape.PointingHandCursor)
        self.b_serve.setIconSize(icons.icon_size(14))
        self.b_serve.clicked.connect(lambda: self.open_serve())
        self.b_serve.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.b_serve.customContextMenuRequested.connect(lambda pos: self._serve_menu(self.b_serve.mapToGlobal(pos)))
        self._update_serve()
        h.addWidget(self.b_serve)
        self.b_gear = QPushButton()
        self.b_gear.setObjectName("gear")
        self.b_gear.setIcon(icons.icon("gear", theme.TEXT2, 20))
        self.b_gear.setIconSize(icons.icon_size(20))
        self.b_gear.setToolTip("Settings and tools")
        self.b_gear.setCursor(Qt.CursorShape.PointingHandCursor)
        menu = QMenu(self.b_gear)
        menu.addAction(icons.icon("gear", theme.TEXT), "Settings…", self.open_settings)
        menu.addAction(icons.icon("update", theme.TEXT), "Update yt-dlp", self.update_ytdlp)
        menu.addAction(icons.icon("export", theme.TEXT), "Export report (report.csv + failed.txt)…", self.export_report)
        menu.addAction(icons.icon("list", theme.TEXT), "Live log…", self._show_log)
        menu.addAction(icons.icon("alert", theme.TEXT), "Failure log (VidGrab-failed.txt)…", self.show_failure_log)
        menu.addAction(icons.icon("folder", theme.TEXT), "Rescan the output folder", self.scan_library)
        menu.addAction(icons.icon("chart", theme.TEXT), "Generate Canvas frames…", self._generate_frames)
        menu.addSeparator()
        menu.addAction(icons.icon("globe", theme.TEXT), "Serve to a phone…", lambda: self.open_serve())
        menu.addAction(icons.icon("full", theme.TEXT), "Cast to a TV…", lambda: self.open_cast())
        menu.addAction(icons.icon("lock", theme.TEXT), "Lock VidGrab\tCtrl+L", self.lock)
        menu.addSeparator()
        menu.addAction(icons.icon("info", theme.TEXT), "About VidGrab", lambda: AboutDialog(self).exec())
        menu.addSeparator()
        menu.addAction(icons.icon("x", theme.TEXT), "Quit", self.close)
        self.b_gear.setMenu(menu)
        h.addWidget(self.b_gear)
        return bar

    def _wire(self) -> None:
        s = self.sig
        s.status.connect(self._on_status)
        s.progress.connect(self._on_progress)
        s.log.connect(self._on_log)
        s.run_finished.connect(self._on_run_finished)
        s.parsed.connect(self._on_parsed)
        s.meta.connect(self._on_meta)
        s.thumb.connect(self._on_thumb)
        s.library.connect(self._on_library)
        s.library_progress.connect(self._on_library_progress)
        s.library_done.connect(self._on_library_done)
        s.frames_progress.connect(self.canvas.set_progress)   # a red ring with done/total, no file name
        s.frames_progress.connect(lambda d, t: setattr(self, "_frames_progress", (int(d), int(t))))
        s.frames_done.connect(self._on_frames_done)
        s.toast.connect(self.toast.show_text)
        s.error.connect(self._on_error)
        s.serve_event.connect(self._on_serve_event)
        s.serve_ready.connect(self._on_serve_ready)
        s.serve_failed.connect(self._on_serve_failed)
        s.remote.connect(self._on_remote)
        self.view.selectionModel().selectionChanged.connect(lambda *_: self._on_selection())
        self.view.doubleClicked.connect(lambda idx: self._play_item(idx.data(ItemRole)))
        self.view.action_clicked.connect(self._on_action)
        self.view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._context_menu)
        self.header.mode_changed.connect(self.set_view_mode)
        self.header.sort_by.connect(self._sort_by)
        self.header.head_menu.connect(self._column_menu)
        self.filterbar.remove.connect(self._remove_filter)
        self.filterbar.clear_all.connect(self._clear_all_filters)
        self.search = self.header.search  # the search field lives in the header; wire it to the debounced filter
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(200)
        self._search_timer.timeout.connect(self._apply_search)
        self.search.textChanged.connect(lambda _=None: self._search_timer.start())
        self.grid.selection_changed.connect(lambda: self._on_selection())
        self.grid.activated.connect(self._play_item)
        self.grid.context_requested.connect(lambda it, gp: self._menu_for(it, self._selected(), gp))
        self.view.hover_changed.connect(self._on_list_hover)
        self.grid.hover_item.connect(self._hover_set)
        self.grid.zoom_changed.connect(self._on_grid_zoom)
        self.log.collapse.connect(self.log_window.hide)
        self.quality.currentTextChanged.connect(self._quality_changed)
        QShortcut(QKeySequence(Qt.Key.Key_Delete), self, activated=self.remove_selected)
        QShortcut(QKeySequence(Qt.Key.Key_Return), self.view, activated=self.retry_selected)
        QShortcut(QKeySequence.StandardKey.Paste, self, activated=self.paste)
        QShortcut(QKeySequence.StandardKey.Open, self, activated=self.import_txt)
        QShortcut(QKeySequence.StandardKey.New, self, activated=self.add_dialog)
        QShortcut(QKeySequence.StandardKey.ZoomIn, self, activated=self.grid.zoom_in)   # Ctrl+=  (grid cards)
        QShortcut(QKeySequence(Qt.Modifier.CTRL | Qt.Key.Key_Equal), self, activated=self.grid.zoom_in)
        QShortcut(QKeySequence.StandardKey.ZoomOut, self, activated=self.grid.zoom_out)  # Ctrl+-
        QShortcut(QKeySequence(Qt.Modifier.CTRL | Qt.Key.Key_L), self, activated=self.lock)
        self._update_buttons()

    def _center(self) -> None:
        scr = QGuiApplication.primaryScreen()
        if scr:
            g = scr.availableGeometry()
            self.move(g.center() - QPoint(self.width() // 2, self.height() // 2))

    # ------------------------------------------------------------------ layout events
    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self.topbar.setGeometry(0, 0, self.hero.width(), theme.TOPBAR_H)
        self.topbar.raise_()
        self._apply_compact(self.width() < COMPACT_BELOW, self.width() < PILLS_COMPACT_BELOW)
        self._update_folder_labels()
        self.toast.place()
        self.header.update()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.topbar.setGeometry(0, 0, self.hero.width(), theme.TOPBAR_H)
        self.topbar.raise_()

    def _apply_compact(self, compact: bool, pills: bool) -> None:
        if pills != self._pills_compact:
            self._pills_compact = pills
            self._update_lock()                      # the LOCK pill keeps its lock only
        if compact == self._compact:
            return
        self._compact = compact
        for b, text in self._labelled:
            if b is self.b_start and self.bridge.running and self.bridge.paused:
                text = "Resume"
            b.setText("" if compact else text)
            if compact:
                b.setMinimumWidth(38)
                b.setMaximumWidth(38)
            else:
                b.setMinimumWidth(0)
                b.setMaximumWidth(16777215)
        self.quality.setMinimumWidth(80 if compact else 92)
        self._set_brand(self._brand_mark if compact else self._brand_full)   # drop the word when space is tight; the mark stays

    def _set_brand(self, pm) -> None:
        self.brand.setPixmap(pm)
        self.brand.setFixedSize(int(pm.width() / pm.devicePixelRatio()), theme.LOGO_PX)

    def _show_log(self) -> None:
        """Open the live log window (gear menu). It keeps updating whether or not it is visible."""
        self.log_window.show()
        self.log_window.raise_()
        self.log_window.activateWindow()
        theme.dark_title_bar(self.log_window)

    # ------------------------------------------------------------------ public API (app.py)
    def set_tools_ready(self) -> None:
        self.tools_ready = True
        self._update_buttons()
        for it in self.model.all_items:
            self._probe_meta(it)
        self.scan_library()
        if self.pending_autostart:
            self.pending_autostart = False
            self.start()

    def set_tools_missing(self, err: str) -> None:
        self.tools_ready = False
        self.hero.show_idle(0, "Tools missing")
        self.hero.meta.setText(err[:160])
        self._update_buttons()

    def enable_screens(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.screens_dir = folder

    def set_quality(self, label: str) -> None:
        if label in quality.LABELS:
            self.quality.setCurrentText(label)

    def current_quality(self) -> str:
        return self.quality.currentText()

    # ------------------------------------------------------------------ adding URLs
    def add_dialog(self) -> None:
        dlg = AddUrlsDialog(self, self.current_quality())
        if dlg.exec():
            text, q = dlg.values()
            self.add_text(text, q)

    def import_txt(self) -> None:
        files = pick_files(self, "Import URL list", "Text files (*.txt);;All files (*)")
        if files:
            text = "\n".join(Path(f).read_text(encoding="utf-8", errors="replace") for f in files)
            self.add_text(text, self.current_quality())

    def paste(self) -> None:
        text = QApplication.clipboard().text()
        if not text.strip():
            self.toast.show_text("The clipboard has no text.")
            return
        self.add_text(text, self.current_quality())

    def add_text(self, text: str, q: str, autostart: bool = False) -> None:
        if not text.strip():
            self.toast.show_text("Nothing to add.")
            return
        self.statusBar().showMessage("Resolving links (unwrapping redirects)…")
        if autostart:
            self.pending_autostart = True
        pool().start(ParseJob(self.sig, text, q, network=True))

    def _on_parsed(self, parsed: list[ParsedUrl], dups: int, ignored: int, q: str) -> None:
        self.statusBar().clearMessage()
        # Duplicate add: the same link is skipped whether its existing row is queued, downloading, done or already-saved.
        existing = {i.url for i in self.model.all_items}
        existing |= {i.original_url for i in self.model.all_items if i.original_url}
        new: list[Item] = []
        for p in parsed:  # non-URL lines were already dropped by parse_list (keep_invalid=False); every p is valid
            if p.url in existing:
                dups += 1
                continue
            it = Item(url=p.url or p.original_url, original_url=p.original_url, quality=q)
            self.favorites.apply(it)
            for st in p.steps:
                it.log.append(f"[unwrap] {st}")
            if p.steps:
                it.log.append(f"[unwrap] final URL: {it.url}")
            existing.add(it.url)
            new.append(it)
        self.model.add(new, at_top=True)  # freshly added URLs appear at the top of the list
        if self.bridge.running:  # a running batch takes new rows at once
            self.bridge.enqueue([it for it in new if it.status == QUEUED])
        for it in new:
            if it.status == QUEUED:
                self._probe_meta(it)
        n = len(new)
        parts = [f"Accepted {n} URL{'s' if n != 1 else ''}"]
        if dups:
            parts.append(f"{dups} duplicate{'s' if dups != 1 else ''} skipped")
        if ignored:
            parts.append(f"{ignored} non-URL line{'s' if ignored != 1 else ''} ignored")
        # Auto-start: added links begin downloading at once (running batch already took them via enqueue above).
        want_start = bool(new) and (self.pending_autostart or self.settings.autostart_on_add)
        if want_start:
            parts[0] = f"Downloading {n} URL{'s' if n != 1 else ''}"
        self.toast.show_text(" · ".join(parts))
        self._dirty = True
        self._update_counts()
        self._update_buttons()
        if want_start:
            if self.tools_ready and not self.bridge.running:
                self.pending_autostart = False
                self.start()
            elif not self.tools_ready:
                self.pending_autostart = True  # tools still bootstrapping; start once they are ready

    def _probe_meta(self, it: Item) -> None:
        if self.tools_ready and it.status == QUEUED and not it.title and not it.url.startswith("file:"):
            pool().start(MetaJob(self.sig, it, self.settings, self.closing))

    def _on_meta(self, item_id: int, title: str, thumb: str, dur: float, size: float = 0.0) -> None:
        it = self.model.item(item_id)
        if it is None:
            return
        if size and not it.size_bytes:
            it.size_bytes = int(size)  # expected size: shown in the Size column and used by smallest-first
        if title and not it.title:
            it.title = title
        if thumb and not it.thumbnail:
            it.thumbnail = thumb
        if dur and not it.duration_s:
            it.duration_s = dur
        self.model.refresh(item_id)
        self._request_thumb(it)
        if self.log.item is it:
            self.log.refresh()

    def _request_thumb(self, it: Item) -> None:
        if it.thumbnail and it.id not in self.thumb_requested and it.id not in self.model.thumbs:
            self.thumb_requested.add(it.id)
            pool().start(ThumbJob(self.sig, it.id, it.thumbnail, self.settings.proxy, self.closing))

    def _on_thumb(self, item_id: int, data: bytes) -> None:
        pm = QPixmap()
        it = self.model.item(item_id)
        if it is not None and it.status != DONE and len(data) <= 512 * 1024:
            self._thumb_bytes[item_id] = data   # the phone shows it on the Queued / Downloading card
        if pm.loadFromData(data) and not pm.isNull():
            self.model.set_thumb(item_id, pm.scaled(480, 270, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                                    Qt.TransformationMode.SmoothTransformation))
            self._dirty = True

    def _maybe_start_reel(self) -> None:
        """After a library scan, grab a handful of frames from the library's videos for the hero backdrop (once)."""
        if self._reel_started:
            return
        srcs = [(i.file, i.duration_s or 0.0) for i in self.model.all_items
                if i.file and i.status == "Done" and i.duration_s]
        if srcs:
            self._reel_started = True
            pool().start(ReelJob(srcs, self.reel_sig, self.closing, count=24))

    def _on_reel_frame(self, data: bytes) -> None:
        pm = QPixmap()
        if pm.loadFromData(data) and not pm.isNull():
            self.hero.add_reel_frame(pm)
            self._dirty = True

    # ------------------------------------------------------------------ run control
    def start(self) -> None:
        if not self.tools_ready:
            self.toast.show_text("The tools are still being installed.")
            return
        if self.bridge.running:
            if self.bridge.paused:
                self.pause_toggle()
            return
        for it in self.model.all_items:
            if it.status in (theme.STOPPED, PAUSED):
                it.status, it.reason = QUEUED, ""
        self.stop_requested = False
        if self.bridge.start(self.model.all_items):
            self.model.refresh_all()
        else:
            self.toast.show_text("Nothing queued. Add URLs first.")
        self._dirty = True
        self._update_buttons()

    def pause_toggle(self) -> None:
        if not self.bridge.running:
            return
        if self.bridge.paused:
            self.bridge.resume()
        else:
            self.bridge.pause()
        self._update_buttons()

    def stop(self) -> None:
        if self.bridge.running:
            self.stop_requested = True
            self.bridge.stop()
            self.statusBar().showMessage("Stopping: killing the running tools…", 4000)
        self._update_buttons()

    def _on_run_finished(self) -> None:
        self.bridge.finished()
        self.model.refresh_all()
        if not self.stop_requested and any(i.status == QUEUED for i in self.model.all_items):
            # rows added or re-queued (retry / quality change) while the last batch ran
            if self.bridge.start(self.model.all_items):
                self._update_buttons()
                return
        self.stop_requested = False
        text = summary(self.model.all_items)
        self.toast.show_text(f"Run finished: {text}", 9000)
        batch = [i for i in self.model.all_items if i.method != "library"]  # library rows are not part of the run
        done = sum(1 for i in batch if i.status == DONE)
        self.hero.show_summary(f"{done} of {len(batch)} saved", text + f" · {self.settings.output_root}")
        self._dirty = True
        self._update_buttons()
        if self.export_dir:
            pool().start(ExportJob(self.sig, self.model.all_items, self.export_dir))
        if self.screens_dir and "after" not in self.screens_taken:
            QTimer.singleShot(1200, lambda: self._screenshot("after"))
        if self.quit_when_done:
            QTimer.singleShot(2600, self.close)

    # ------------------------------------------------------------------ engine callbacks (GUI thread)
    def _on_status(self, item_id: int) -> None:
        it = self.model.item(item_id)
        if it is None:
            return
        if it.status == RUNNING:
            it.attempts += 1
            it.percent, it.speed, it.eta = 0.0, None, None
            self.model.move_to_top(item_id)  # active downloads float to the top of the list
        elif it.status in (C.FAILED, C.TIMEOUT) and it.attempts <= self.settings.retries and not self.stop_requested:
            it.log.append(f"[retry] attempt {it.attempts} ended as {it.status}; re-queued ({self.settings.retries - it.attempts + 1} left)")
            it.status, it.reason = QUEUED, f"Retrying after: {it.reason}"
        elif (theme.is_failed(it.status) or theme.is_blocked(it.status)) and self.settings.failure_log \
                and not it.url.startswith("file:"):
            if self.faillog.record(it.url, it.status, it.reason):
                it.log.append(f"[log] written to {self.faillog.path}")
        self._request_thumb(it)
        self.model.refresh(item_id)
        if self.log.item is it:
            self.log.refresh()
        self._dirty = True

    def _on_progress(self, item_id: int) -> None:
        self.model.refresh(item_id)
        self._dirty = True

    def _on_log(self, item_id: int, line: str) -> None:
        self.log.append_line(item_id, line)
        it = self.model.item(item_id)
        if it is not None and it.thumbnail:
            self._request_thumb(it)

    def _on_error(self, text: str) -> None:
        first = text.strip().splitlines()[0] if text.strip() else "error"
        self.toast.show_text(f"Background task failed: {first}")
        if self.log.item is not None:
            self.log.item.log.append(f"[app] {text.strip()}")
            self.log.refresh()

    def _on_tick(self) -> None:
        if not self._dirty and not self.bridge.running:
            return
        self._dirty = False
        self._update_hero()
        self._update_counts()
        if self.screens_dir and "during" not in self.screens_taken and self.bridge.running:
            if any(i.status == RUNNING and 15 <= (i.percent or 0) <= 92 for i in self.model.all_items):
                self._screenshot("during")

    # ------------------------------------------------------------------ hero / status bar
    def _running(self) -> list[Item]:
        return [i for i in self.model.all_items if i.status == RUNNING]

    def _update_hero(self) -> None:
        running = self._running()
        if running:
            lead = max(running, key=lambda i: (i.percent or 0, i.speed or 0))
            # the strip shows the whole batch (each row has its own bar); the lead row supplies art and title
            self.hero.show_batch(self.model.all_items, running, lead, self.settings, self.model.thumb(lead.id))
        elif not self.bridge.running:
            if self._lib_scan is not None:  # the folder scan owns the strip until it is done
                self.hero.show_scanning(*self._lib_scan, str(self.settings.output_root))
                return
            if self.hero.kicker.text().startswith("● RUN FINISHED"):
                return
            self.hero.show_idle(sum(1 for i in self.model.all_items if i.status == QUEUED))

    def _update_counts(self) -> None:
        items = self.model.all_items
        total = len(items)
        done = sum(1 for i in items if i.status == DONE)
        already = sum(1 for i in items if i.status == C.ALREADY)
        failed = sum(1 for i in items if theme.is_failed(i.status))
        drm = sum(1 for i in items if i.status == C.DRM)
        blocked = sum(1 for i in items if theme.is_blocked(i.status))
        speed = sum(i.speed or 0 for i in self._running())
        remaining = 0.0
        unknown = False
        for i in self._running():
            if i.size_bytes and i.percent:
                remaining += i.size_bytes * (1 - min(100.0, i.percent) / 100)
            else:
                unknown = True
        eta = ""
        if speed > 0 and remaining > 0:
            eta = fmt_eta(remaining / speed) + ("+" if unknown or any(i.status == QUEUED for i in items) else "")
        elif self._running():
            etas = [i.eta for i in self._running() if i.eta is not None]
            eta = (fmt_eta(max(etas)) + "+") if etas else ""
        b = lambda n: f"<b style='color:{theme.TEXT}'>{n}</b>"  # noqa: E731
        parts = [f"Total {b(total)}", f"Done {b(done)}"]
        if already:
            parts.append(f"Already {b(already)}")
        parts += [f"Failed {b(failed)}", f"DRM {b(drm)}", f"Blocked {b(blocked)}"]
        tail = []
        if speed:
            tail.append(f"↓ {b(fmt_speed(speed))}")
        if eta:
            tail.append(f"ETA {b(eta)}")
        if self._lib_scan is not None:  # visible here even while a run owns the hero strip
            checked, files = self._lib_scan
            tail.append(f"Scanning folder {b(f'{checked} / {files}' if files else '…')}")
        sep = f"&nbsp;&nbsp;<span style='color:#2A2A2A'>|</span>&nbsp;&nbsp;" if tail else ""
        self.sb_counts.setText("&nbsp;&nbsp;&nbsp;".join(parts) + sep + "&nbsp;&nbsp;&nbsp;".join(tail))
        self.header.set_count(total)

    def _update_buttons(self) -> None:
        running = self.bridge.running
        queued = any(i.status in (QUEUED, theme.STOPPED, PAUSED) for i in self.model.all_items)
        self.b_start.setEnabled(self.tools_ready and (queued and not running or (running and self.bridge.paused)))
        if not self._compact:
            self.b_start.setText("Resume" if running and self.bridge.paused else "Start")
        primary = bool(self.tools_ready and queued and not running)  # red only when non-empty and idle (review)
        if self.b_start.property("primary") != primary:
            self.b_start.setProperty("primary", primary)
            theme.repolish(self.b_start)
        self.b_pause.setEnabled(running)
        if not self._compact:
            self.b_pause.setText("Resume" if (running and self.bridge.paused) else "Pause")
        self.b_pause.setIcon(icons.icon("play" if (running and self.bridge.paused) else "pause", theme.TEXT))
        self.b_stop.setEnabled(running)

    def _update_folder_labels(self) -> None:
        path = str(self.settings.output_root)
        leaf = Path(path).name or path  # just the folder's own name (drive roots like 'D:\\' keep the path)
        fm = QFontMetrics(self.b_folder.font())
        avail = max(60, self.b_folder.width() - 44) if self.b_folder.width() > 60 else 220
        self.b_folder.setText(fm.elidedText(leaf, Qt.TextElideMode.ElideMiddle, avail))
        self.b_folder.setToolTip(f"Output folder: {path}\nClick to change it.")
        self.sb_folder.setText(fm.elidedText(path, Qt.TextElideMode.ElideMiddle, 320))

    def _update_lock(self) -> None:
        compact = getattr(self, "_pills_compact", False)   # a narrow bar: the padlock alone
        self.b_lock.setText("" if compact else "LOCK")
        self.b_lock.setMinimumWidth(38 if compact else 0)
        self.b_lock.setMaximumWidth(38 if compact else 16777215)
        self.b_lock.setToolTip("Lock VidGrab (Ctrl+L): its windows leave the screen until the web page's user name and "
                               "password are typed.\nThe downloads and the serving stay exactly as they are.")

    def lock(self) -> None:
        """The windows off the screen until the web page's sign-in is typed (ui/lockscreen.py). Nothing stops: the
        page keeps being served and the downloads run."""
        s = self.settings
        if not (s.serve_user and s.serve_password_hash):
            self.toast.show_text("The lock uses the web page's sign-in. Set a user name and a password in the Serve "
                                 "window first.", 8000)
            self.open_serve()
            return
        if self.lock_win is None:
            self.lock_win = LockWindow(self)
        self.lock_win.engage()

    # ------------------------------------------------------------------ folder / privacy / settings
    def pick_output_folder(self) -> None:
        d = pick_folder(self, str(self.settings.output_root))
        if d:
            self.settings.output_root = Path(d)
            self._update_folder_labels()
            self._folder_changed()
            self.toast.show_text(f"Videos go to {d}")

    def open_filters(self) -> None:
        AdvancedFiltersDialog(self, self.model).exec()  # applies live to the shared model (both views)
        self._after_filter()


    def _on_grid_zoom(self, level: int) -> None:
        self.settings.grid_zoom = int(level)

    # ------------------------------------------------------------------ library (videos already in the folder), failure log
    def _folder_changed(self) -> None:
        root = Path(self.settings.output_root)
        if self.faillog.path.parent != root:
            self.faillog = FailureLog(root)
            self.favorites = Favorites(root)  # favorites live in the output folder, so they follow the folder
            self.canvas.set_library(root)     # frames.json lives with the videos, so it follows the folder
            self.scan_library()

    def scan_library(self) -> None:
        """Show the videos already in the output folder as rows: Done only when ffprobe confirms a real video."""
        if not self.tools_ready:
            return
        known = {i.file for i in self.model.all_items if i.file}
        self._lib_scan = (0, 0)  # listing the files; the first progress signal brings the total
        self._dirty = True
        pool().start(LibraryJob(self.sig, Path(self.settings.output_root), self.settings.per_site_folder, known,
                                self.session.subdir("library"), self.closing))

    def _on_library_progress(self, done: int, total: int) -> None:
        self._lib_scan = (done, total)
        self._dirty = True  # the tick redraws the hero bar and the status bar

    def _on_library_done(self, ok: int, broken: int) -> None:
        self._lib_scan = None
        self._dirty = True
        self._maybe_start_reel()
        if not ok and not broken:
            return
        msg = f"Library: {ok} video{'s' if ok != 1 else ''} found in {self.settings.output_root}"
        if broken:
            msg += f" · {broken} file{'s' if broken != 1 else ''} not playable (shown as failed, not done)"
        self.toast.show_text(msg, 7000)

    def _on_library(self, rows: list) -> None:
        """A chunk of rows from the running scan (several chunks per scan; the toast comes with library_done)."""
        known = {i.file for i in self.model.all_items if i.file}
        new = [r for r in rows if r.file not in known]
        if not new:
            return
        for r in new:
            self.favorites.apply(r)  # a video starred before (recorded in the folder) stays starred
        self.model.add(new)
        self._dirty = True
        self._update_buttons()

    def show_failure_log(self) -> None:
        dlg = FailureLogDialog(self, self.faillog)
        dlg.requeue.connect(lambda text: self.add_text(text, self.current_quality()))
        dlg.exec()

    def open_settings(self, section: str = "") -> None:
        """Settings (everything but the serve set-up, which is the Serve window's)."""
        dlg = SettingsDialog(self, self.settings, section if isinstance(section, str) else "")
        if not dlg.exec():
            return
        new = dlg.result_settings()
        pw_changed = new.serve_password_hash != self.settings.serve_password_hash
        for f in fields(Settings):  # keep the same object: the engine Context holds this reference
            setattr(self.settings, f.name, getattr(new, f.name))
        self.quality.blockSignals(True)
        self.quality.setCurrentText(quality.label(new.max_height, new.audio_only))
        self.quality.blockSignals(False)
        self._update_folder_labels()
        self.model.refresh_all()
        self._folder_changed()
        note = self._password_changed() if pw_changed else ""
        self.toast.show_text("Settings saved for this session (VidGrab keeps none on disk)." + note, 9000 if note else 7000)

    def _password_changed(self) -> str:
        """Settings → Sign-in replaced the password: keep it in serve.bin (as the Serve window would), hand it to a
        running server and sign every phone out, so the old password opens nothing from now on. Returns the
        sentence for the toast."""
        from . import store
        note = " The new password is in use; the Lock takes it too."
        try:
            store.save_serve(self.settings)
        except OSError as e:
            note = f" The new password is in use until VidGrab closes, but could not be saved: {e}."
        if self.server is not None:
            self.server.cfg.password_hash = self.settings.serve_password_hash
            self.server.sign_out_all()
            self._update_serve_status()
            note += " Every phone has to sign in again."
        return note

    # ------------------------------------------------------------------ casting to a TV (vidgrab/cast)
    def open_cast(self, it: Item | None = None) -> None:
        """The row menu's "Cast to TV…" (with that video ready to send) and the gear menu's (just the window)."""
        if self.cast_dlg is None:
            self.cast_dlg = CastDialog(self, self.caster)
        if it is not None and it.status == DONE and it.file:
            if not Path(it.file).is_file():
                self.toast.show_text("The file is no longer there.")
                return
            self.cast_dlg.offer(it.file, title_of(it), float(it.duration_s or 0.0))
        self.cast_dlg.open_and_search()
        theme.dark_title_bar(self.cast_dlg)

    def stop_casting(self) -> None:
        """Let go of the file being cast at once (the app is quitting) and stop the TV."""
        self.caster.halt()

    # ------------------------------------------------------------------ what a signed-in phone asks the PC to do
    def _on_remote(self, action: str, data: dict) -> None:
        """A phone's "Where are the videos?" sheet (ui/remote.py), on the GUI thread: the output folder picked over
        there (as the folder button does), or a video starred, renamed or deleted from the page."""
        data = dict(data or {})
        if action == "folder":
            p = Path(data.get("path", ""))
            if not p.is_dir():
                return
            self.settings.output_root = p
            self._update_folder_labels()
            self._folder_changed()
            self.toast.show_text(f"Web: videos go to {p} (picked from a phone).", 7000)
        elif action in ("favorite", "rename", "delete"):   # the page's star / rename / delete: the server waits
            box, why = data.get("_box"), "Something went wrong on the PC."
            try:
                why = self._remote_edit(action, data)
            finally:
                if isinstance(box, dict):
                    box["why"] = why
                    box["done"].set()

    def _remote_edit(self, action: str, data: dict) -> str:
        """One video starred, renamed or deleted from the page; '' when done, else why not (shown on the page)."""
        it = next((i for i in self.model.all_items if i.id == data.get("id")), None)
        if it is None:
            return "That video is no longer in the list."
        if action == "favorite":
            if not self.favorites.mark(it, bool(data.get("on"))):
                return "Could not write the favorites file in the videos' folder."
            self.model.refresh(it.id)
            if self.model.fav_only:
                self.model._apply()
            self.grid.viewport().update()
        elif action == "rename":
            why = library.rename_item(it, data.get("name", ""), self.favorites)
            if why:
                return why
            self.model.refresh(it.id)
            self.toast.show_text(f"Web: renamed to {Path(it.file).name}", 5000)
        else:
            if it.status == RUNNING and self.bridge.running:
                return "It is downloading right now. Stop the run on the PC first."
            if it.file:
                _, errors = delete_files([it.file])
                if errors:
                    return f"Could not delete {errors[0]}"
            if it.favorite:
                self.favorites.mark(it, False)
            self._hover_set(None, None)
            self.model.remove_ids({it.id})
            self.thumb_requested.discard(it.id)
            self._on_selection()
            self._update_counts()
            self._update_buttons()
            self.toast.show_text("Web: a video was deleted from the page.", 5000)
        self._dirty = True
        self._push_catalog()   # the page's next list has the change
        return ""

    # ------------------------------------------------------------------ serve to a phone / browser
    def _serve_configured(self) -> bool:
        return bool(self.settings.serve_user and self.settings.serve_password_hash)

    def open_serve(self) -> None:
        """The SERVE pill and the gear menu: the Serve window (status, link + QR code, Start/Stop, the set-up)."""
        if self.serve_dlg is None:
            self.serve_dlg = ServeDialog(self)
        self.serve_dlg.refresh()
        self.serve_dlg.show()
        self.serve_dlg.raise_()
        self.serve_dlg.activateWindow()

    def serve_store_dir(self) -> Path:
        """Where VidGrab's own (self-signed) certificate is kept between runs, next to serve.bin."""
        return default_state_dir() / "serve"

    def start_serving(self, show: bool = False) -> None:
        """Bind the chosen address with the chosen security, on a worker (VidGrab's own certificate is minted once,
        which takes a moment); the pill reads STARTING meanwhile. `show`: open the
        Serve window with the link and QR code once it is up (not for the auto-start at launch)."""
        if self._serve_starting or (self.server is not None and self.server.running):
            return
        if not self._serve_configured():
            self._update_serve()
            self.open_serve()
            return
        s = self.settings
        ffmpeg = bins.tool("ffmpeg")
        cfg = ServeConfig(web_dir=paths.assets_dir() / "web", fonts_dir=paths.fonts_dir(), user=s.serve_user,
                          password_hash=s.serve_password_hash, port=int(s.serve_port), network=s.serve_network,
                          cache_dir=self.session.subdir("serve"), strips_dir=self.session.subdir("serve-strips"),
                          ffmpeg=ffmpeg if ffmpeg.is_file() else None,
                          library_root=Path(s.output_root))
        catalog = Catalog(catalog_snapshot(self.model.all_items, s), self._catalog_meta())
        self._serve_starting, self._serve_cancel, self._serve_show_when_ready = True, False, show
        self._update_serve()
        pool().start(ServeStartJob(self.sig, cfg, catalog, lambda kind, text: self.sig.serve_event.emit(kind, text),
                                   self.session.subdir("serve-cert"), s.serve_tls, self.serve_store_dir(),
                                   library=self.remote, caster=self.caster))

    def restart_serving(self) -> None:
        """The set-up changed while serving: stop and start again with it (every phone signs in again)."""
        self.stop_serving(quiet=True)
        self.start_serving()

    def _on_serve_ready(self, srv, url: str) -> None:
        self._serve_starting = False
        if self._serve_cancel or self.closing.is_set():   # stopped (or quit) while the certificate was fetched
            srv.stop()
            self._update_serve()
            return
        self.server = srv
        srv.cfg.password_hash = self.settings.serve_password_hash   # changed in Settings while it started
        self._serve_timer.start()
        self._push_catalog()
        self._update_serve()
        self.toast.show_text(f"Serving at {url} ({describe_serve(self.settings)}). Open it on your phone and sign in "
                             f"as '{self.settings.serve_user}'.", 10000)
        if self._serve_show_when_ready:
            self._serve_show_when_ready = False
            self.open_serve()

    def _on_serve_failed(self, why: str) -> None:
        self._serve_starting = False
        self._update_serve()
        self.toast.show_text(f"Could not start serving: {why}", 14000)
        if self.serve_dlg is not None and self.serve_dlg.isVisible():
            self.serve_dlg.meta.setText(f"Could not start: {why}")

    def stop_serving(self, quiet: bool = False) -> None:
        self._serve_timer.stop()
        self._serve_show_when_ready = False
        if self._serve_starting:
            self._serve_cancel = True
        srv, self.server = self.server, None
        if srv is not None:
            srv.stop()
        self._update_serve()
        if srv is not None and not quiet:
            self.toast.show_text("Stopped serving; every phone is signed out.")

    def _catalog_meta(self) -> dict:
        return {"frames_progress": list(self._frames_progress) if self._frames_progress else None,
                # [files checked, files total] while the output folder is being read; None once the rows are all
                # there. The page shows it as a progress ring.
                "library_scan": list(self._lib_scan) if self._lib_scan is not None else None}

    def _push_catalog(self) -> None:
        """Once a second while serving: the browser sees the queue as it is now (new downloads, progress, stars,
        deletes), the frame wall's progress, and the thumbnails of rows that have no file yet."""
        if self.server is None:
            return
        items = self.model.all_items
        live = {i.id for i in items if i.status != DONE}
        for k in [k for k in self._thumb_bytes if k not in live]:   # a row finished or went away: drop its bytes
            self._thumb_bytes.pop(k, None)
        self.server.state.catalog.set(catalog_snapshot(items, self.settings), self._catalog_meta(),
                                      dict(self._thumb_bytes))
        self.server.cfg.library_root = Path(self.settings.output_root)
        self._update_serve_status()

    def serve_url(self) -> str:
        return self.server.url if self.server is not None else ""

    def _update_serve(self) -> None:
        on = self.server is not None and self.server.running
        starting = self._serve_starting and not self._serve_cancel
        self.b_serve.setProperty("on", "true" if (on or starting) else "false")
        theme.repolish(self.b_serve)
        self.b_serve.setText("SERVING" if on else ("STARTING…" if starting else "SERVE"))
        self.b_serve.setIcon(icons.icon("globe", theme.RED if (on or starting) else theme.TEXT3, 14))
        if on:
            self.b_serve.setToolTip(f"Serving your videos at {self.serve_url()} ({describe_serve(self.settings)}).\n"
                                    "Click for the link, the QR code and Stop. Right-click for a quick menu.")
        elif starting:
            self.b_serve.setToolTip("Starting the server…")
        else:
            self.b_serve.setToolTip("Serve your videos to your phone's browser (play only, sign-in required).\n"
                                    "Click to open the Serve window.")
        self._update_serve_status()

    def _update_serve_status(self) -> None:
        if not hasattr(self, "sb_serve"):   # the top bar (and its pill) is built before the status bar
            return
        on = self.server is not None and self.server.running
        if on:
            n = self.server.viewers()
            self.sb_serve.setText(f"{self.serve_url()}  ·  {n} signed in")
        self.sb_serve.setVisible(on)
        if self.serve_dlg is not None and self.serve_dlg.isVisible():
            self.serve_dlg.refresh()

    def _serve_menu(self, global_pos: QPoint | None) -> None:
        m = QMenu(self)
        on = self.server is not None and self.server.running
        if on:
            m.addAction(icons.icon("globe", theme.TEXT), f"Open {self.serve_url()} in this PC's browser", self.open_serve_url)
            m.addAction(icons.icon("copy", theme.TEXT), "Copy the link", self.copy_serve_url)
            m.addAction(icons.icon("key", theme.TEXT), "Sign out every phone", self.sign_out_phones)
            m.addSeparator()
            m.addAction(icons.icon("stop", theme.TEXT), "Stop serving", self.stop_serving)
        elif self._serve_starting:
            m.addAction(icons.icon("stop", theme.TEXT), "Cancel starting", self.stop_serving)
        else:
            m.addAction(icons.icon("play", theme.TEXT), "Start serving", lambda: self.start_serving(show=True))
        m.addSeparator()
        m.addAction(icons.icon("gear", theme.TEXT), "Serve window (link, QR code, set-up)…", self.open_serve)
        m.exec(global_pos if global_pos is not None else self.b_serve.mapToGlobal(QPoint(0, self.b_serve.height())))

    def open_serve_url(self) -> None:
        if self.serve_url():
            QDesktopServices.openUrl(QUrl(self.serve_url()))

    def copy_serve_url(self) -> None:
        if self.serve_url():
            QGuiApplication.clipboard().setText(self.serve_url())
            self.toast.show_text(f"Copied {self.serve_url()}")

    def sign_out_phones(self) -> None:
        if self.server is not None:
            self.server.sign_out_all()
            self._update_serve_status()
            self.toast.show_text("Every phone has been signed out; they will see the sign-in page next.")

    def _on_serve_event(self, kind: str, text: str) -> None:
        """Server-thread events, delivered on the GUI thread: sign-ins are worth a toast, requests are not."""
        if kind == "login":
            self.toast.show_text(f"Web: {text}", 6000)
            self._update_serve_status()
        elif kind in ("fail", "locked", "denied"):
            self.toast.show_text(f"Web: {text}", 8000)
        elif kind == "library":
            self.toast.show_text(f"Web: {text}", 6000)
        # "tls": a failed handshake (someone tried plain http on the https port); not worth a toast
        elif kind == "error":
            self.toast.show_text(f"Web server error: {text.splitlines()[0][:160]}", 8000)

    def _quality_changed(self, label: str) -> None:
        h, audio = quality.parse(label)
        self.settings.max_height, self.settings.audio_only = h, audio

    # ------------------------------------------------------------------ rows: selection, actions, menu
    def set_view_mode(self, mode: str) -> None:
        """LIST / GRID / CANVAS (the header toggle). List and grid share the queue model; Canvas reads frames.json."""
        self._hover_set(None, None)  # drop any hover preview when switching views
        widget = {"grid": self.grid, "canvas": self.canvas}.get(mode, self.view)
        self.stack.setCurrentWidget(widget)
        self.header.set_mode(mode)
        if mode == "grid":
            self.grid.relayout()
            sel = self._selected_rows()
            if sel:
                self.grid.selected = {i.id for i in sel}
        elif mode == "canvas":
            self.canvas.set_library(self.settings.output_root)
            self.canvas.reload()
            self.canvas.set_query(self.search.text())  # apply the current search to the frame wall
        self._on_selection()

    def _play_frame(self, frame: dict) -> None:
        """A Canvas card was clicked: play its video, seeking to the frame's timestamp when known."""
        rel = frame.get("videoFile") or ""
        path = Path(self.settings.output_root) / rel
        self.play_file(str(path), frame.get("title") or Path(rel).stem, start_ms=_ts_to_ms(frame.get("timestamp")))

    def _generate_frames(self) -> None:
        """Sample frames from every library video into frames.json (for the Canvas), in the background."""
        root = Path(self.settings.output_root)
        if not root.is_dir():
            self.toast.show_text("The library folder is not available.")
            return
        ask = QMessageBox(QMessageBox.Icon.Question, "Generate Canvas frames",
                          f"Sample frames from every video in\n{root}\nand write frames.json? This can take a while.",
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        if ask.exec() != QMessageBox.StandardButton.Yes:
            return
        self.set_view_mode("canvas")
        self.canvas.set_progress(0, 0)   # show the ring immediately; the first progress tick fills in the total
        pool().start(FramesJob(self.sig, str(root), self.closing))
        self.toast.show_text("Extracting Canvas frames in the background…")

    def _on_frames_done(self, n: int) -> None:
        self._frames_progress = None
        self.canvas.reload()
        self.toast.show_text(f"Canvas: frames from {n} video(s) ready." if n else "Canvas: no frames generated.")

    # --- hover preview (scrub thumbnails) shown over a list row or a grid card ---------------------
    def _on_list_hover(self, row: int) -> None:
        if row is None or row < 0 or row >= len(self.model.items):
            self._hover_set(None, None)
            return
        it = self.model.items[row]
        r = self.view.visualRect(self.model.index(row, 0))
        tl = self.view.viewport().mapToGlobal(r.topLeft())
        self._hover_set(it, QRect(tl.x(), tl.y(), self.view.viewport().width(), r.height()))

    def _hover_set(self, it: Item | None, rect) -> None:
        """A row/card was hovered (or left). Only a Done video with a real file gets a preview."""
        if it is None or it.status != DONE or not it.file or not Path(it.file).is_file():
            self._hover_pending = None
            self._hover_timer.stop()
            self.hover_preview.stop()
            self._hover_key = None
            return
        if it.id == self._hover_key and self.hover_preview.isVisible():
            return  # already previewing this one
        self._hover_pending = (it, rect)
        self._hover_timer.start()

    def _hover_fire(self) -> None:
        if not self._hover_pending:
            return
        it, rect = self._hover_pending
        self._hover_key = it.id
        strip = self._hover_strips.get(it.id)
        if strip is not None:
            self.hover_preview.play(strip, rect)
            return
        pm = self.model.thumb(it.id)  # show the poster at once; swap to the animation when it is built
        if pm is not None:
            self.hover_preview.show_static(pm, rect)
        else:
            self.hover_preview.stop()
        if it.id not in self._hover_building:
            self._hover_building.add(it.id)
            pool().start(StripJob(it.file, self.session.subdir("hoverstrips"), self._hover_sig, key=it.id))

    def _on_hover_strip(self, key, sprite: str, plan) -> None:
        self._hover_building.discard(key)
        strip = ThumbStrip(sprite, plan)
        if not strip.ok:
            return
        self._hover_strips[key] = strip
        if self._hover_key == key and self._hover_pending:
            self.hover_preview.play(strip, self._hover_pending[1])

    def _on_hover_strip_failed(self, key, _why: str) -> None:
        self._hover_building.discard(key)

    # --- search / sort / favorites filter (list and grid share the model) --------------------------
    def _apply_search(self) -> None:
        self.model.set_query(self.search.text())
        self.grid.relayout()
        self.canvas.set_query(self.search.text())   # the Canvas keeps only the frames whose video matches
        self.header.set_count(len(self.model.items))
        active = self.model.has_active_filters()   # the Filter button lights for any narrowing, search included
        if self.b_filter.property("active") != active:
            self.b_filter.setProperty("active", active)
            theme.repolish(self.b_filter)

    def _sort_by(self, key: str) -> None:
        self.model.set_sort(key)
        self.header.set_sort_state(self.model.sort, self.model.sort_desc)
        self.grid.relayout()

    def _sort_dir(self, key: str, desc: bool) -> None:
        self.model.set_sort(key, desc)
        self.header.set_sort_state(self.model.sort, self.model.sort_desc)
        self.grid.relayout()

    @staticmethod
    def _radio(menu, label, checked, slot):
        a = menu.addAction(label, slot)
        a.setCheckable(True)
        a.setChecked(checked)
        return a

    # Per-dimension filter option lists, shared by the column dropdowns and the top-bar Filter menu so they never
    # diverge. Each fills the given menu (or submenu) with the choices for one dimension.
    def _fill_status(self, m) -> None:
        for k, label in (("all", "All"), ("downloading", "Downloading"), ("queued", "Queued"),
                         ("done", "Done"), ("attention", "Needs attention")):
            self._radio(m, label, self.model.category == k, lambda _=False, k=k: self._set_category(k))
        m.addSeparator()
        self._radio(m, "Favorites only", self.model.fav_only, lambda: self._set_fav_only(not self.model.fav_only))

    def _fill_quality(self, m) -> None:
        for h, label in ((0, "Any quality"), (360, "360p or better"), (480, "480p or better"),
                         (720, "720p or better"), (1080, "1080p or better"), (1440, "1440p or better"),
                         (2160, "2160p or better")):
            self._radio(m, label, self.model.quality_min == h, lambda _=False, h=h: self._set_quality_min(h))

    def _fill_duration(self, m) -> None:
        for b, label in (("", "Any length"), ("0_10", "0–10 min"), ("10_20", "10–20 min"),
                         ("20_40", "20–40 min"), ("40_plus", "40+ min")):
            self._radio(m, label, self.model.duration_bucket == b, lambda _=False, b=b: self._set_duration_bucket(b))

    def _fill_date(self, m) -> None:
        self._radio(m, "Any time", self.model.date_window == "all", lambda: self._set_date_window("all"))
        newer = m.addMenu("Newer than")
        for k, label in (("today", "Today"), ("week", "A week"), ("month", "A month"), ("year", "A year")):
            self._radio(newer, label, self.model.date_window == k, lambda _=False, k=k: self._set_date_window(k))
        older = m.addMenu("Older than")
        for k, label in (("older_week", "A week"), ("older_month", "A month"), ("older_year", "A year")):
            self._radio(older, label, self.model.date_window == k, lambda _=False, k=k: self._set_date_window(k))

    _FILLERS = {COL_STATUS: "_fill_status", COL_QUALITY: "_fill_quality",
                COL_DURATION: "_fill_duration", COL_DATE: "_fill_date"}

    def _column_menu(self, col: int, global_pos) -> None:
        """A column head's dropdown: sort options, then that column's filter."""
        m = QMenu(self)
        key = COL_SORT_KEY.get(col)
        if key:
            self._radio(m, "Sort ascending", False, lambda: self._sort_dir(key, False))
            self._radio(m, "Sort descending", False, lambda: self._sort_dir(key, True))
            m.addSeparator()
        filler = self._FILLERS.get(col)
        if filler:
            getattr(self, filler)(m)
        m.exec(global_pos)

    def _open_filter_menu(self) -> None:
        """Top-bar Filter button: every filter dimension in one menu, reachable at any window width (review)."""
        m = QMenu(self)
        for title, filler in (("Status", "_fill_status"), ("Quality", "_fill_quality"),
                              ("Duration", "_fill_duration"), ("Date", "_fill_date")):
            getattr(self, filler)(m.addMenu(title))
        m.addSeparator()
        a = m.addAction(icons.icon("x", theme.TEXT), "Clear all filters", self._clear_all_filters)
        a.setEnabled(self.model.has_active_filters())
        m.exec(self.b_filter.mapToGlobal(QPoint(0, self.b_filter.height())))

    def _remove_filter(self, key: str) -> None:
        self.model.clear_filter(key)
        self._after_filter()

    def _clear_all_filters(self) -> None:
        self.model.clear_filters()
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self._after_filter()

    def _set_category(self, cat: str) -> None:
        self.model.set_category(cat)
        self._after_filter()

    def _set_fav_only(self, on: bool) -> None:
        self.model.set_fav_only(on)
        self._after_filter()

    def _set_date_window(self, w: str) -> None:
        self.model.set_date_window(w)
        self._after_filter()

    def _set_quality_min(self, height: int) -> None:
        self.model.set_quality_min(height)
        self._after_filter()

    def _set_duration_bucket(self, bucket: str) -> None:
        self.model.set_duration_bucket(bucket)
        self._after_filter()

    def _after_filter(self) -> None:
        m = self.model
        cols = set()
        if m.category != "all" or m.fav_only:
            cols.add(COL_STATUS)
        if m.quality_min:
            cols.add(COL_QUALITY)
        if m.duration_bucket:
            cols.add(COL_DURATION)
        if m.date_window != "all":
            cols.add(COL_DATE)
        self.header.set_filtered_cols(cols)
        self.filterbar.set_filters(m.active_filters())  # removable chips, width-independent
        active = m.has_active_filters()
        if self.b_filter.property("active") != active:
            self.b_filter.setProperty("active", active)
            theme.repolish(self.b_filter)
        self.header.set_count(len(self.model.items))
        self.grid.relayout()

    def toggle_favorite(self, items: list[Item]) -> None:
        """Star or unstar rows; persisted in the output folder (VidGrab-favorites.txt), never in the app."""
        if not items:
            return
        on = not all(i.favorite for i in items)  # if any is not a favorite, favorite all; else unfavorite all
        for it in items:
            self.favorites.mark(it, on)
            self.model.refresh(it.id)
        if self.model.fav_only:
            self.model._apply()
        self.grid.viewport().update()
        self.toast.show_text(f"{'Added to' if on else 'Removed from'} favorites: {len(items)}")

    def _selected_rows(self) -> list[Item]:
        rows = sorted({i.row() for i in self.view.selectionModel().selectedRows()})
        return [self.model.items[r] for r in rows if 0 <= r < len(self.model.items)]

    def _selected(self) -> list[Item]:
        if self.stack.currentWidget() is self.grid:
            return self.grid.selected_items()
        return self._selected_rows()

    def _on_selection(self) -> None:
        sel = self._selected()
        self.log.set_item(sel[0] if sel else None)

    def _on_action(self, name: str, item_id: int) -> None:
        it = self.model.item(item_id)
        if it is None:
            return
        if name == "x":
            self.remove_items([it])
        elif name == "folder":
            self.open_item_folder(it)
        elif name == "play":
            self._play_item(it)
        elif name == "star":
            self.toggle_favorite([it])

    def _context_menu(self, pos: QPoint) -> None:
        idx = self.view.indexAt(pos)
        if not idx.isValid():
            return
        if not self.view.selectionModel().isSelected(idx):
            self.view.selectRow(idx.row())
        self._menu_for(idx.data(ItemRole), self._selected(), self.view.viewport().mapToGlobal(pos))

    def _menu_for(self, it: Item, sel: list[Item], global_pos: QPoint) -> None:
        """The row menu, shared by the list (right-click on a row) and the grid (right-click on a card)."""
        if not sel:
            sel = [it]
        m = QMenu(self)
        m.setToolTipsVisible(True)
        a = m.addAction(icons.icon("retry", theme.TEXT), "Retry", lambda: self.retry_items(sel))
        a.setEnabled(any(i.status != RUNNING for i in sel))
        if any(i.status == RUNNING for i in sel):
            m.addAction(icons.icon("pause", theme.TEXT), "Pause this download" if len(sel) == 1 else f"Pause ({len(sel)})",
                        lambda: self.pause_items(sel))
        if any(i.status == PAUSED for i in sel):
            m.addAction(icons.icon("play", theme.TEXT), "Resume" if len(sel) == 1 else f"Resume ({len(sel)})",
                        lambda: self.resume_items(sel))
        deep = m.addAction("Retry with Deep mode", lambda: self.retry_items(sel, deep=True))
        deep.setEnabled(any(i.status != RUNNING and not i.url.startswith("file:") for i in sel))
        deep.setToolTip("Re-run through a headless browser that executes the page's JavaScript and captures the "
                        "media it loads. Slower; for JavaScript-built players the normal ladder can't read.")
        qm = m.addMenu(icons.icon("quality", theme.TEXT), "Quality")
        cur = it.quality or quality.label(self.settings.max_height, self.settings.audio_only)
        for lab in quality.LABELS:
            act = QAction(lab, qm)
            act.setCheckable(True)
            act.setChecked(lab == cur)
            act.triggered.connect(lambda _=False, l=lab: self.set_items_quality(sel, l))
            qm.addAction(act)
        qm.setToolTip("Re-queues the row (unless it is Done) with this quality")
        m.addSeparator()
        star = all(i.favorite for i in sel)
        fav = m.addAction("★  " + ("Unfavorite" if star else "Favorite") + (f" ({len(sel)})" if len(sel) > 1 else ""),
                          lambda: self.toggle_favorite(sel))
        fav.setToolTip("Star this video; the list is kept with your videos, not in the app")
        p = m.addAction(icons.icon("play", theme.TEXT), "Play", lambda: self._play_item(it))
        p.setEnabled(it.status == DONE and bool(it.file))
        ct = m.addAction(icons.icon("full", theme.TEXT), "Cast to TV…", lambda: self.open_cast(it))
        ct.setEnabled(it.status == DONE and bool(it.file))
        ct.setToolTip("Play this video on a smart TV (DLNA) or a Chromecast on this network")
        f = m.addAction(icons.icon("folder", theme.TEXT), "Open folder", lambda: self.open_item_folder(it))
        rn = m.addAction(icons.icon("edit", theme.TEXT), "Rename…", lambda: self.rename_item(it))
        rn.setEnabled(len(sel) == 1 and it.status == DONE and bool(it.file))
        rn.setToolTip("Rename the video file and its sidecars (.nfo, .info.json, thumbnails)")
        m.addAction(icons.icon("copy", theme.TEXT), "Copy URL", lambda: self.copy_urls(sel))
        m.addSeparator()
        rm = m.addAction(icons.icon("trash", theme.TEXT),
                         f"Delete ({len(sel)}) — removes the file" if len(sel) > 1 else "Delete — removes the file",
                         lambda: self.remove_items(sel))
        rm.setToolTip("Removes the row and permanently deletes the downloaded file (no Recycle Bin)")
        m.exec(global_pos)

    def rename_item(self, it: Item) -> None:
        """Rename a Done video (and its sidecars) to a name the user types; the row updates in place."""
        if it.status != DONE or not it.file:
            return
        src = Path(it.file)
        if not src.exists():
            self.toast.show_text("That file is no longer there.")
            return
        new, ok = QInputDialog.getText(self, "Rename video", "New name (the extension is kept):", text=src.stem)
        if not ok or not library.safe_name(new) or library.safe_name(new) == src.stem:
            return
        why = library.rename_item(it, new, self.favorites)   # the star follows the new name
        if why:
            self.toast.show_text(why)
            return
        self.model.refresh(it.id)
        self.toast.show_text(f"Renamed to {Path(it.file).name}")

    def retry_selected(self) -> None:
        self.retry_items(self._selected())

    def retry_items(self, items: list[Item], deep: bool = False) -> None:
        n = 0
        for it in items:
            if it.status == RUNNING or it.url.startswith("file:"):
                continue  # running rows, and library rows (files, not links), cannot be retried
            it.status, it.reason, it.percent, it.speed, it.eta = QUEUED, "", 0.0, None, None
            it.method, it.file, it.attempts = "", "", 0
            it.deep = deep  # force the headless capture for this row when the user asked for it
            it.log.append("[retry] re-queued by the user" + (" with Deep mode" if deep else ""))
            self.model.refresh(it.id)
            n += 1
        if n:
            self._dirty = True
            self._update_buttons()
            if self.bridge.running:
                self.bridge.enqueue([it for it in items if it.status == QUEUED])
                self.toast.show_text(f"{n} row(s) re-queued and added to the running batch.")
            elif self.tools_ready:
                self.start()

    def pause_items(self, items: list[Item]) -> None:
        n = sum(1 for it in items if it.status == RUNNING and self.bridge.pause_item(it))
        if n:
            self.toast.show_text(f"Pausing {n} download(s); the partial file is kept, Resume continues it.")

    def resume_items(self, items: list[Item]) -> None:
        todo = [it for it in items if it.status == PAUSED]
        for it in todo:
            it.status, it.reason, it.speed, it.eta = QUEUED, "", None, None
            it.log.append("[resume] re-queued by the user; yt-dlp continues the partial file")
            self.model.refresh(it.id)
        if not todo:
            return
        self._dirty = True
        if self.bridge.running:
            self.bridge.enqueue(todo)
        elif self.tools_ready:
            self.start()
        self._update_buttons()

    def set_items_quality(self, items: list[Item], label: str) -> None:
        requeue = []
        for it in items:
            it.quality = label
            if it.status not in (DONE, RUNNING):
                requeue.append(it)
            self.model.refresh(it.id)
        if requeue:
            self.retry_items(requeue)
        else:
            self.toast.show_text(f"Quality set to {label}" + (" (Done rows keep their file; Retry re-downloads)" if items else ""))

    def copy_urls(self, items: list[Item]) -> None:
        # the source link (original_url) when we have it, else the item's url (a file:// path for library rows)
        QApplication.clipboard().setText("\n".join(i.original_url or i.url for i in items))
        self.toast.show_text(f"Copied {len(items)} link(s)")

    def remove_selected(self) -> None:
        self.remove_items(self._selected())

    def remove_items(self, items: list[Item]) -> None:
        if not items:
            return
        self._hover_set(None, None)  # the hovered row may be among those removed
        ids = {i.id for i in items}
        running = [i for i in items if i.status == RUNNING]
        if running and self.bridge.running:
            self.toast.show_text("A running row cannot be removed; Stop the run first.")
            ids -= {i.id for i in running}
        # Remove deletes the file permanently (the user's explicit choice): no confirmation, no Recycle Bin.
        deleted, errors = delete_files([it.file for it in items if it.id in ids])
        for e in errors[:3]:
            self.toast.show_text(f"Could not delete {e}")
        self.model.remove_ids(ids)
        self.thumb_requested -= ids
        self._on_selection()
        self._dirty = True
        self._update_counts()
        self._update_buttons()
        if deleted:
            self.toast.show_text(f"Deleted {deleted} file{'s' if deleted != 1 else ''} from disk")

    def open_item_folder(self, it: Item) -> None:
        if it.file and Path(it.file).is_file():
            try:
                subprocess.Popen(["explorer", "/select,", str(Path(it.file))], creationflags=NO_WINDOW)
                return
            except OSError:
                pass
        self.open_path(self.settings.out_dir(it.url) if it.status == DONE else self.settings.output_root)

    def open_path(self, path: Path) -> None:
        try:
            path.mkdir(parents=True, exist_ok=True)
            os.startfile(str(path))  # noqa: S606 - user-initiated, opens the chosen output folder
        except OSError as e:
            self.toast.show_text(f"Could not open {path}: {e}")

    def _play_item(self, it: Item | None) -> None:
        if it is None or it.status != DONE or not it.file:
            return
        self.play_file(it.file, title_of(it))

    def play_file(self, path: str, title: str = "", start_ms: int = 0) -> None:
        if not Path(path).is_file():
            self.toast.show_text("The file is no longer there.")
            return
        dlg = PlayerDialog(path, title or Path(path).stem, self, temp_dir=self.session.subdir("trickplay"))
        dlg.finished.connect(lambda *_: self.players.remove(dlg) if dlg in self.players else None)
        self.players.append(dlg)
        if start_ms > 0:  # open at a specific moment (Canvas frame timestamp)
            seeked = {"done": False}

            def _seek(dur: int) -> None:
                if dur > 0 and not seeked["done"]:
                    seeked["done"] = True
                    dlg.player.setPosition(min(dur, start_ms))
            dlg.player.durationChanged.connect(_seek)
        dlg.show()
        theme.dark_title_bar(dlg)
        if self.screens_dir:  # test hook: record what the player sees, then quit if asked
            QTimer.singleShot(3500, lambda: self._player_check(dlg))

    def _player_check(self, dlg: PlayerDialog) -> None:
        try:
            p = dlg.player
            report = (f"hasVideo={p.hasVideo()} hasAudio={p.hasAudio()} position_ms={p.position()} "
                      f"duration_ms={p.duration()} state={p.playbackState().name} status={p.mediaStatus().name} "
                      f"error={p.error().name} failed={dlg.failed} volume={dlg.audio.volume():.2f} muted={dlg.audio.isMuted()}")
            (self.screens_dir / "player-check.txt").write_text(report, encoding="utf-8")
            dlg.grab().save(str(self.screens_dir / "player.png"))
        except Exception as e:  # never fatal
            (self.screens_dir / "player-check.txt").write_text(f"check failed: {e}", encoding="utf-8")
        if self.quit_when_done:
            QTimer.singleShot(300, self.close)

    # ------------------------------------------------------------------ tools
    def update_ytdlp(self) -> None:
        if self.bridge.running:
            self.toast.show_text("Update yt-dlp after the run has finished.")
            return
        self.toast.show_text("Updating yt-dlp…")
        pool().start(UpdateJob(self.sig))

    def export_report(self) -> None:
        d = pick_folder(self, str(self.settings.output_root))
        if d:
            pool().start(ExportJob(self.sig, self.model.all_items, Path(d)))

    # ------------------------------------------------------------------ drag & drop
    def dragEnterEvent(self, e) -> None:
        md = e.mimeData()
        if md.hasUrls() or md.hasText():
            e.acceptProposedAction()

    def dropEvent(self, e) -> None:
        md = e.mimeData()
        lines: list[str] = []
        if md.hasUrls():
            for u in md.urls():
                if u.isLocalFile():
                    p = Path(u.toLocalFile())
                    if p.is_file() and p.suffix.lower() in (".txt", ".csv", ".lst"):
                        lines.append(p.read_text(encoding="utf-8", errors="replace"))
                else:
                    lines.append(u.toString())
        if not lines and md.hasText():
            lines.append(md.text())
        if lines:
            self.add_text("\n".join(lines), self.current_quality())
            e.acceptProposedAction()

    # ------------------------------------------------------------------ screenshots (test hook) and shutdown
    def _screenshot(self, name: str) -> None:
        if not self.screens_dir or name in self.screens_taken:
            return
        self.screens_taken.add(name)
        try:
            self.grab().save(str(self.screens_dir / f"{name}.png"))
        except Exception as e:  # never fatal
            self.toast.show_text(f"Screenshot failed: {e}")

    def closeEvent(self, e) -> None:
        self.closing.set()
        if self.lock_win is not None:
            self.lock_win.release(show=False)
            self.lock_win.close()
        self._hover_timer.stop()
        self.hover_preview.stop()
        for p in list(self.players):
            p.close()
        if self.cast_dlg is not None:
            self.cast_dlg.shutdown()
        self.caster.shutdown()         # the TV is told to stop: the video would end with the app anyway
        if self.bridge.running:
            self.bridge.stop()
        self.stop_serving(quiet=True)
        e.accept()

    def shutdown(self) -> None:
        """After app.exec(): stop workers (bounded wait) so the session temp dir can be wiped."""
        self.closing.set()
        self.stop_serving(quiet=True)
        if self.cast_dlg is not None:
            self.cast_dlg.shutdown()
        self.caster.shutdown()
        self.bridge.shutdown(20.0)
        pool().clear()
        pool().waitForDone(5000)
