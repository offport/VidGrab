"""The Cast window: send one finished video to a television on this network, and be its remote.

Top, the status card: what is playing where, the time bar (drag to seek), play / pause, the 10-second jumps, Stop
and the TV's volume. Below, the video waiting to be cast (the row "Cast to TV…" was chosen on) and the devices found
on the network: DLNA televisions and Chromecast devices, searched for when the window opens.

The casting itself is cast/remote.py (one worker thread; nothing here waits on the network). Non-modal: the main
window keeps running. Closing the window does not stop the cast; Stop or quitting does.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (QDialog, QFrame, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
                               QSlider, QVBoxLayout)

from ..cast import IDLE, LOADING, PAUSED, PLAYING, Device, fmt_time, mime_of
from ..cast.remote import Remote
from . import icons, theme
from .dialogs import _title, fit_to_content, hint

ABOUT = ("The TV fetches the video straight from this PC over your home network: one random link, for that device "
         "only, for as long as the cast lasts. It is not encrypted on the way, and the TV shows the video's name. "
         "If Windows asks, allow VidGrab on private networks, or the TV cannot fetch it.")
NO_VIDEO = "No video chosen. Right-click a finished video in the list and pick “Cast to TV…”."


class _Bridge(QObject):
    changed = Signal()        # the remote's worker thread says something changed; delivered on the GUI thread


class CastDialog(QDialog):
    def __init__(self, win, remote: Remote | None = None):
        super().__init__(win)
        self.win = win
        self.setWindowTitle("Cast to a TV")
        self.setModal(False)
        self.resize(720, 620)
        self.setMinimumSize(640, 560)
        self._bridge = _Bridge(self)
        self._bridge.changed.connect(self.refresh)
        # the app's one remote (the phone's Cast sheet drives the same one, so this window shows its casts too)
        self.remote = remote or Remote()
        self.remote.on_change = self._bridge.changed.emit
        self._path, self._title_text, self._duration = "", "", 0.0
        self._last_key = ""                       # the device used last, picked again when it is found (this session)
        self._dragging = False
        self._shown_error = ""

        v = QVBoxLayout(self)
        v.setContentsMargins(24, 18, 24, 16)
        v.setSpacing(12)
        head = QHBoxLayout()
        head.addWidget(_title("CAST TO A TV"))
        head.addStretch(1)
        head.addWidget(hint("Play a finished video on a smart TV or a Chromecast on this network. This PC is the remote."))
        v.addLayout(head)
        v.addWidget(self._build_card())

        v.addWidget(_title("THE VIDEO", 18))
        self.video_label = QLabel(NO_VIDEO)
        self.video_label.setWordWrap(True)
        v.addWidget(self.video_label)

        row = QHBoxLayout()
        row.addWidget(_title("ON THIS NETWORK", 18))
        row.addStretch(1)
        self.b_search = QPushButton("Search again")
        self.b_search.clicked.connect(self.search)
        row.addWidget(self.b_search)
        v.addLayout(row)
        self.list = QListWidget()
        self.list.setObjectName("castList")
        self.list.setMinimumHeight(110)
        self.list.itemSelectionChanged.connect(self._selection_changed)
        self.list.itemDoubleClicked.connect(lambda *_: self.cast())
        v.addWidget(self.list, 1)
        self.list_note = hint("")
        v.addWidget(self.list_note)
        v.addWidget(hint(ABOUT))

        foot = QHBoxLayout()
        foot.addStretch(1)
        b_close = QPushButton("Close")
        b_close.clicked.connect(self.close)
        self.b_cast = QPushButton("CAST")
        self.b_cast.setProperty("primary", True)
        self.b_cast.setFont(theme.font(theme.BODY, 12, 700, spacing=1.0))
        self.b_cast.setMinimumHeight(36)
        self.b_cast.clicked.connect(self.cast)
        foot.addWidget(b_close)
        foot.addWidget(self.b_cast)
        v.addLayout(foot)

        self._timer = QTimer(self)                # where the TV is, once a second while casting
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self.remote.poll)
        self.refresh()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        QTimer.singleShot(0, lambda: fit_to_content(self))

    # ------------------------------------------------------------------ build
    def _build_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("serveCard")
        self.card = card
        col = QVBoxLayout(card)
        col.setContentsMargins(18, 16, 18, 14)
        col.setSpacing(6)
        self.state_label = QLabel("NOT CASTING")
        self.state_label.setObjectName("serveState")
        self.state_label.setFont(theme.display_font(22, 1.0))
        col.addWidget(self.state_label)
        self.meta = QLabel("")
        self.meta.setObjectName("serveMeta")
        self.meta.setWordWrap(True)
        col.addWidget(self.meta)
        self.note = hint("")
        col.addWidget(self.note)

        bar = QHBoxLayout()
        bar.setSpacing(10)
        self.t_pos = QLabel("0:00:00")
        self.seek = QSlider(Qt.Orientation.Horizontal)
        self.seek.setObjectName("seek")
        self.seek.setRange(0, 0)
        self.seek.setTracking(False)
        self.seek.sliderPressed.connect(lambda: setattr(self, "_dragging", True))
        self.seek.sliderReleased.connect(self._seek_released)
        self.seek.sliderMoved.connect(lambda val: self.t_pos.setText(fmt_time(val)))
        self.t_dur = QLabel("0:00:00")
        bar.addWidget(self.t_pos)
        bar.addWidget(self.seek, 1)
        bar.addWidget(self.t_dur)
        col.addLayout(bar)

        br = QHBoxLayout()
        br.setSpacing(8)
        self.b_back = QPushButton("−10 s")
        self.b_back.clicked.connect(lambda: self.remote.nudge(-10))
        self.b_play = QPushButton("Pause")
        self.b_play.setIcon(icons.icon("pause", theme.TEXT))
        self.b_play.setMinimumWidth(96)
        self.b_play.clicked.connect(self.remote.toggle)
        self.b_fwd = QPushButton("+10 s")
        self.b_fwd.clicked.connect(lambda: self.remote.nudge(10))
        self.b_stop = QPushButton("Stop")
        self.b_stop.setIcon(icons.icon("stop", theme.TEXT))
        self.b_stop.clicked.connect(self.remote.stop)
        for b in (self.b_back, self.b_play, self.b_fwd, self.b_stop):
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            br.addWidget(b)
        br.addStretch(1)
        self.vol_icon = QLabel()
        self.vol_icon.setPixmap(icons.icon("volume", theme.TEXT2).pixmap(icons.icon_size(16)))
        self.vol = QSlider(Qt.Orientation.Horizontal)
        self.vol.setObjectName("vol")
        self.vol.setRange(0, 100)
        self.vol.setFixedWidth(120)
        self.vol.setTracking(False)
        self.vol.setToolTip("The TV's own volume")
        self.vol.valueChanged.connect(self._volume_changed)
        self._vol_dragging = False
        self.vol.sliderPressed.connect(lambda: setattr(self, "_vol_dragging", True))
        self.vol.sliderReleased.connect(lambda: setattr(self, "_vol_dragging", False))
        br.addWidget(self.vol_icon)
        br.addWidget(self.vol)
        col.addLayout(br)
        return card

    # ------------------------------------------------------------------ what the main window calls
    def offer(self, path: str, title: str, duration: float = 0.0) -> None:
        """The video "Cast to TV…" was chosen on: shown as the one the CAST button sends."""
        self._path, self._title_text, self._duration = path, title, float(duration or 0.0)
        self.refresh()

    def open_and_search(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()
        if not self.remote.devices and not self.remote.searching:
            self.search()

    def search(self) -> None:
        self.remote.search()

    def halt(self) -> None:
        self.remote.halt()

    def shutdown(self) -> None:
        self._timer.stop()
        self.remote.shutdown()

    @property
    def casting(self) -> bool:
        return self.remote.active

    # ------------------------------------------------------------------ actions
    def _selected(self) -> Device | None:
        it = self.list.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it is not None else None

    def cast(self) -> None:
        dev = self._selected()
        if dev is None or not self._path or self.remote.busy:
            return
        if not Path(self._path).is_file():
            self.win.toast.show_text("The file is no longer there.")
            return
        self._last_key = dev.key
        self._shown_error = ""
        self.remote.cast(dev, self._path, self._title_text, self._duration)
        self._timer.start()

    def _seek_released(self) -> None:
        self._dragging = False
        if self.remote.active:
            self.remote.seek(self.seek.sliderPosition())

    def _volume_changed(self, value: int) -> None:
        if self.remote.active and not self._setting_volume:
            self.remote.set_volume(value)

    _setting_volume = False
    _filling = False

    def _selection_changed(self) -> None:
        if not self._filling:
            self._update_buttons()
            self._fill_devices()          # the note under the list is about the picked device

    # ------------------------------------------------------------------ show the state
    def _fill_devices(self) -> None:
        r = self.remote
        keys = [d.key for d in r.devices]
        shown = [self.list.item(i).data(Qt.ItemDataRole.UserRole).key for i in range(self.list.count())]
        if keys != shown:
            want = (self._selected().key if self._selected() else "") or self._last_key
            self._filling = True
            self.list.clear()
            for d in r.devices:
                item = QListWidgetItem(d.label + (f"  ·  {d.model}" if d.model and d.model not in d.name
                                                   and d.model != "MediaRenderer" else ""))
                item.setData(Qt.ItemDataRole.UserRole, d)
                self.list.addItem(item)
                if d.key == want:
                    self.list.setCurrentItem(item)
            if self.list.currentItem() is None and self.list.count() == 1:
                self.list.setCurrentRow(0)
            self._filling = False
        if r.searching:
            self.list_note.setText("Searching the network…")
        elif not r.devices:
            self.list_note.setText("Nothing found. The TV has to be on and on the same Wi-Fi or LAN as this PC; on some "
                                   "TVs, casting or “Renderer” has to be allowed in the network settings.")
        else:
            dev = self._selected()
            warn = ""
            if dev is not None and self._path and dev.sinks and mime_of(self._path) not in dev.sinks:
                warn = (f"{dev.name} does not list this file's format ({Path(self._path).suffix.lstrip('.').upper()}) "
                        "among those it plays; it may refuse it. MP4 is the safe one.")
            self.list_note.setText(warn or "Pick a device, then CAST (or double-click it).")
        self.b_search.setEnabled(not r.searching)

    def _update_buttons(self) -> None:
        r = self.remote
        dev = self._selected()
        self.b_cast.setEnabled(bool(dev is not None and self._path and not r.busy))
        self.b_cast.setText(f"CAST TO {dev.name.upper()}" if dev is not None else "CAST")

    def refresh(self) -> None:
        r, st = self.remote, self.remote.status
        self._fill_devices()
        self._update_buttons()
        self.video_label.setText(self._title_text or NO_VIDEO)
        on = r.active
        name = r.device.name if r.device else ""
        if r.busy:
            state = r.busy.upper()
        elif not on:
            state = "NOT CASTING"
        else:
            state = {PLAYING: "PLAYING ON ", PAUSED: "PAUSED ON ", LOADING: "LOADING ON ", IDLE: "STARTING ON "}[st.state] + name.upper()
        self.state_label.setText(state)
        self.meta.setText(r.title if on else "")
        self.note.setText(r.error or r.note or ("" if on else "Nothing is being cast."))
        self.card.setProperty("on", bool(on))
        self.card.style().unpolish(self.card)
        self.card.style().polish(self.card)
        for b in (self.b_back, self.b_play, self.b_fwd, self.seek):
            b.setEnabled(on and not r.busy and st.state in (PLAYING, PAUSED, LOADING))
        self.b_stop.setEnabled(on or bool(r.busy))
        playing = st.state != PAUSED
        self.b_play.setText("Pause" if playing else "Play")
        self.b_play.setIcon(icons.icon("pause" if playing else "play", theme.TEXT))
        if not self._dragging:
            dur = int(st.duration) if on else 0
            self.seek.setRange(0, max(0, dur))
            self.seek.setValue(min(int(st.position), dur) if on else 0)
            self.t_pos.setText(fmt_time(st.position if on else 0))
        self.t_dur.setText(fmt_time(st.duration if on else 0))
        has_vol = on and st.volume >= 0
        self.vol.setEnabled(has_vol)
        self.vol_icon.setEnabled(has_vol)
        if has_vol and not self._vol_dragging and self.vol.value() != st.volume:
            self._setting_volume = True
            self.vol.setValue(st.volume)
            self._setting_volume = False
        if not on and not r.busy:
            self._timer.stop()
        elif not self._timer.isActive():
            self._timer.start()
        if r.error and r.error != self._shown_error:      # also where the main window is looked at
            self._shown_error = r.error
            self.win.toast.show_text("Cast: " + r.error, 8000)
