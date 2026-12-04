"""Netflix-style in-app player: QMediaPlayer + QAudioOutput + QVideoWidget, red seek bar, keys, full-screen,
and trick play: hovering or dragging on the seek bar shows a thumbnail of that moment with its time.
Nothing is persisted (no recent list). Unsupported codecs show a message + 'Open in system player'."""
from __future__ import annotations

import json
import os
from pathlib import Path

from PySide6.QtCore import QEvent, QPoint, Qt, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaMetaData, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (QApplication, QDialog, QFrame, QHBoxLayout, QLabel, QMenu, QPushButton, QSlider, QStyle,
                               QVBoxLayout, QWidget)

from . import icons, theme
from .qmodel import fmt_eta
from .trickplay import THUMB_H, THUMB_W, StripJob, StripSignals, ThumbStrip
from .workers import pool

SEEK_STEP_MS = 10_000
SPEEDS = [0.25, 0.5, 0.75, 1.0, 1.25, 1.5, 2.0, 3.0, 4.0]
ASPECTS = [("Fit", Qt.AspectRatioMode.KeepAspectRatio), ("Fill", Qt.AspectRatioMode.KeepAspectRatioByExpanding),
           ("Stretch", Qt.AspectRatioMode.IgnoreAspectRatio)]

# remembered across players within this app session only (incognito: in memory, never written to disk)
_last_volume = 0.8
_last_muted = False
_resume: dict[str, int] = {}
_bookmarks: dict[str, list[int]] = {}


def _load_chapters(path: str) -> list[dict]:
    """Chapters from the video's .info.json sidecar as [{ms, title}], sorted; empty when there are none."""
    info = Path(path).with_name(Path(path).stem + ".info.json")
    if not info.is_file():
        return []
    try:
        data = json.loads(info.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return []
    out = []
    for c in (data.get("chapters") or []):
        try:
            out.append({"ms": int(float(c.get("start_time", 0)) * 1000), "title": str(c.get("title") or "")})
        except (TypeError, ValueError):
            pass
    return sorted(out, key=lambda c: c["ms"])


class PlayerDialog(QDialog):
    def __init__(self, path: str, title: str, parent: QWidget | None = None, temp_dir: Path | None = None):
        super().__init__(parent)
        self.setObjectName("player")
        self.setWindowTitle(f"VidGrab · {title}")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.resize(1100, 660)
        self.path = path
        self.failed = False
        self._was_playing = False

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.audio.setVolume(_last_volume)
        self.audio.setMuted(_last_muted)
        self.player.setAudioOutput(self.audio)
        self.video = QVideoWidget(self)
        self.player.setVideoOutput(self.video)

        self.title_lbl = QLabel(title)
        self.title_lbl.setObjectName("playerTitle")
        self.title_lbl.setFont(theme.display_font(26, 1.0))
        close = QPushButton()
        close.setObjectName("playerBtn")
        close.setIcon(icons.icon("x", theme.TEXT2, 18))
        close.setToolTip("Close (Esc)")
        close.clicked.connect(self.close)
        top = QHBoxLayout()
        top.setContentsMargins(20, 12, 12, 8)
        top.addWidget(self.title_lbl, 1)
        top.addWidget(close)

        self.msg = QLabel(self.video)
        self.msg.setObjectName("playerMsg")
        self.msg.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.msg.setWordWrap(True)
        self.msg.hide()
        self.open_ext = QPushButton("Open in system player", self.video)
        self.open_ext.setProperty("primary", True)
        self.open_ext.clicked.connect(self.open_in_system_player)
        self.open_ext.hide()

        # controls
        self.play_btn = self._btn("pause", "Play/Pause (Space)", self.toggle)
        self.time_lbl = QLabel("00:00 / 00:00")
        self.time_lbl.setObjectName("playerTime")
        self.seek = QSlider(Qt.Orientation.Horizontal)
        self.seek.setObjectName("seek")
        self.seek.setRange(0, 1000)
        self.seek.sliderPressed.connect(self._seek_begin)
        self.seek.sliderReleased.connect(self._seek_end)
        self.seek.sliderMoved.connect(self._seek_preview)
        self.seek.setMouseTracking(True)
        self.seek.installEventFilter(self)
        self.mute_btn = self._btn("volume", "Mute (M)", self.toggle_mute)
        self.vol = QSlider(Qt.Orientation.Horizontal)
        self.vol.setObjectName("vol")
        self.vol.setRange(0, 100)
        self.vol.setValue(int(_last_volume * 100))
        self.vol.setFixedWidth(100)
        self.vol.valueChanged.connect(self._on_volume)
        # advanced controls
        self.speed_i = SPEEDS.index(1.0)
        self.aspect_i = 0
        self.loop_a: int | None = None
        self.loop_b: int | None = None
        self.chapters = _load_chapters(self.path)
        self.popped = False
        self._resumed = False
        self.speed_btn = QPushButton("1×")
        self.speed_btn.setObjectName("playerBtn")
        self.speed_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.speed_btn.setToolTip("Playback speed")
        self.speed_btn.clicked.connect(self._speed_menu)
        self.more_btn = self._btn("dots", "More — aspect, chapters, bookmarks, A–B loop, pop-out", self._more_menu)
        self.full_btn = self._btn("full", "Full screen (F)", self.toggle_fullscreen)
        bar = QWidget()
        bar.setObjectName("playerBar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(16, 8, 16, 10)
        bl.setSpacing(10)
        bl.addWidget(self.play_btn)
        bl.addWidget(self.time_lbl)
        bl.addWidget(self.seek, 1)
        bl.addWidget(self.mute_btn)
        bl.addWidget(self.vol)
        bl.addWidget(self.speed_btn)
        bl.addWidget(self.more_btn)
        bl.addWidget(self.full_btn)

        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addLayout(top)
        v.addWidget(self.video, 1)
        v.addWidget(bar)
        self.bar = bar
        self.top_widget = QWidget()  # placeholder for the top layout toggle in full screen

        self.player.positionChanged.connect(self._pos)
        self.player.durationChanged.connect(self._dur)
        self.player.playbackStateChanged.connect(self._state)
        self.player.errorOccurred.connect(self._error)
        self.player.mediaStatusChanged.connect(self._media_status)
        self.audio.mutedChanged.connect(self._on_muted)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.video.installEventFilter(self)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._auto_hide_bar)
        self.setMouseTracking(True)
        self.video.setMouseTracking(True)

        # trick play: a thumbnail + time bubble above the seek bar while hovering or scrubbing. The strip is
        # built by ffmpeg off the GUI thread into the session temp folder (wiped on exit); until it is ready,
        # or if ffmpeg cannot read the file, the bubble shows the time alone.
        self.strip: ThumbStrip | None = None
        # A floating tool-tip window, not a child widget: the video surface is a native window on Windows and would
        # hide any sibling widget drawn over it.
        self.preview = QFrame(self, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint
                              | Qt.WindowType.WindowDoesNotAcceptFocus)
        self.preview.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.preview.setObjectName("scrubPreview")
        pv = QVBoxLayout(self.preview)
        pv.setContentsMargins(4, 4, 4, 4)
        pv.setSpacing(3)
        self.preview_img = QLabel()
        self.preview_img.setObjectName("scrubThumb")
        self.preview_img.setFixedSize(THUMB_W, THUMB_H)
        self.preview_img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_time = QLabel("00:00")
        self.preview_time.setObjectName("playerTime")
        self.preview_time.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pv.addWidget(self.preview_img)
        pv.addWidget(self.preview_time)
        self.preview.hide()
        self._strip_sig = StripSignals()
        self._strip_sig.ready.connect(self._strip_ready)
        self._strip_sig.failed.connect(lambda *_: None)  # no thumbnails then; the player itself is unaffected
        if temp_dir is not None:
            pool().start(StripJob(path, Path(temp_dir), self._strip_sig))

        self.player.setSource(QUrl.fromLocalFile(path))
        self.player.play()

    # --- helpers --------------------------------------------------------------------------------
    def _btn(self, icon: str, tip: str, slot) -> QPushButton:
        b = QPushButton()
        b.setObjectName("playerBtn")
        b.setIcon(icons.icon(icon, theme.TEXT, 18))
        b.setIconSize(icons.icon_size(18))
        b.setToolTip(tip)
        b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        b.clicked.connect(slot)
        return b

    def toggle(self) -> None:
        if self.failed:
            return
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            self.player.play()

    def toggle_mute(self) -> None:
        self.audio.setMuted(not self.audio.isMuted())

    def toggle_fullscreen(self) -> None:
        if self.isFullScreen():
            self.showNormal()
            self.full_btn.setIcon(icons.icon("full", theme.TEXT, 18))
        else:
            self.showFullScreen()
            self.full_btn.setIcon(icons.icon("unfull", theme.TEXT, 18))

    def seek_by(self, ms: int) -> None:
        if self.player.duration() > 0:
            self.player.setPosition(max(0, min(self.player.duration(), self.player.position() + ms)))

    def open_in_system_player(self) -> None:
        try:
            os.startfile(self.path)  # noqa: S606 - the user asked to open their own downloaded file
        except OSError as e:
            self._show_message(f"Could not open the system player: {e}")

    # --- advanced controls ------------------------------------------------------------------------
    def _on_volume(self, v: int) -> None:
        global _last_volume
        _last_volume = v / 100
        self.audio.setVolume(_last_volume)

    def _on_muted(self, m: bool) -> None:
        global _last_muted
        _last_muted = m
        self.mute_btn.setIcon(icons.icon("mute" if m else "volume", theme.TEXT, 18))

    def set_speed(self, i: int) -> None:
        self.speed_i = max(0, min(len(SPEEDS) - 1, i))
        rate = SPEEDS[self.speed_i]
        self.player.setPlaybackRate(rate)
        self.speed_btn.setText(f"{rate:g}×")

    def _speed_menu(self) -> None:
        m = QMenu(self)
        for i, s in enumerate(SPEEDS):
            a = m.addAction(f"{s:g}×", lambda _=False, i=i: self.set_speed(i))
            a.setCheckable(True)
            a.setChecked(i == self.speed_i)
        m.exec(self.speed_btn.mapToGlobal(QPoint(0, -len(SPEEDS) * 26)))

    def set_aspect(self, i: int) -> None:
        self.aspect_i = i % len(ASPECTS)
        self.video.setAspectRatioMode(ASPECTS[self.aspect_i][1])

    def frame_step(self, forward: bool) -> None:
        self.player.pause()
        fps = self.player.metaData().value(QMediaMetaData.Key.VideoFrameRate) or 30
        step = max(20, int(1000 / float(fps)))
        self.player.setPosition(max(0, self.player.position() + (step if forward else -step)))

    def set_loop_a(self) -> None:
        self.loop_a = self.player.position()
        if self.loop_b is not None and self.loop_b <= self.loop_a:
            self.loop_b = None
        self._flash(f"Loop start {fmt_eta(self.loop_a // 1000)}")

    def set_loop_b(self) -> None:
        self.loop_b = self.player.position()
        if self.loop_a is None or self.loop_a >= self.loop_b:
            self.loop_a = 0
        self._flash(f"Loop {fmt_eta((self.loop_a or 0) // 1000)}–{fmt_eta(self.loop_b // 1000)}")

    def clear_loop(self) -> None:
        self.loop_a = self.loop_b = None
        self._flash("Loop cleared")

    def add_bookmark(self) -> None:
        marks = _bookmarks.setdefault(self.path, [])
        pos = self.player.position()
        if all(abs(pos - b) > 1000 for b in marks):
            marks.append(pos)
            marks.sort()
            self._flash(f"Bookmark {fmt_eta(pos // 1000)}")

    def jump_to(self, ms: int) -> None:
        self.player.setPosition(max(0, ms))

    def toggle_popout(self) -> None:
        self.popped = not self.popped
        if self.popped:
            self._normal_geom = self.geometry()
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
            self.showNormal()
            self.resize(480, 300)
            scr = (self.screen() or QApplication.primaryScreen()).availableGeometry()
            self.move(scr.right() - 500, scr.bottom() - 340)
        else:
            self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, False)
            self.showNormal()
            if getattr(self, "_normal_geom", None):
                self.setGeometry(self._normal_geom)
        self.show()  # re-apply after changing window flags

    def _flash(self, text: str) -> None:
        self.title_lbl.setText(text)
        QTimer.singleShot(1500, lambda: self.title_lbl.setText(self.windowTitle().split("· ", 1)[-1]))

    def _more_menu(self) -> None:
        m = QMenu(self)
        asp = m.addMenu("Aspect ratio")
        for i, (name, _mode) in enumerate(ASPECTS):
            a = asp.addAction(name, lambda _=False, i=i: self.set_aspect(i))
            a.setCheckable(True)
            a.setChecked(i == self.aspect_i)
        if self.chapters:
            ch = m.addMenu("Chapters")
            for c in self.chapters:
                ch.addAction(f"{fmt_eta(c['ms'] // 1000) or '00:00'}  {c['title']}".rstrip(),
                             lambda _=False, ms=c["ms"]: self.jump_to(ms))
        bm = m.addMenu("Bookmarks")
        bm.addAction("Add bookmark (B)", self.add_bookmark)
        marks = _bookmarks.get(self.path, [])
        if marks:
            bm.addSeparator()
            for b in marks:
                bm.addAction(f"Go to {fmt_eta(b // 1000) or '00:00'}", lambda _=False, ms=b: self.jump_to(ms))
            bm.addSeparator()
            bm.addAction("Clear bookmarks", lambda: _bookmarks.pop(self.path, None))
        m.addSeparator()
        lp = m.addMenu("A–B loop")
        lp.addAction("Set start A ( [ )", self.set_loop_a)
        lp.addAction("Set end B ( ] )", self.set_loop_b)
        lp.addAction("Clear loop ( \\ )", self.clear_loop)
        m.addSeparator()
        m.addAction("Exit pop-out" if self.popped else "Pop out — mini, always on top", self.toggle_popout)
        m.exec(self.more_btn.mapToGlobal(QPoint(0, -280)))

    # --- trick play --------------------------------------------------------------------------------
    def _strip_ready(self, _key, sprite: str, p) -> None:
        strip = ThumbStrip(sprite, p)
        self.strip = strip if strip.ok else None

    def _time_at_x(self, x: float) -> int:
        """Seek-bar x (widget coordinates) -> media position in ms."""
        d = self.player.duration()
        if d <= 0:
            return 0
        v = QStyle.sliderValueFromPosition(self.seek.minimum(), self.seek.maximum(), int(x), self.seek.width())
        return int(v * d / self.seek.maximum())

    def _show_preview(self, x: float, ms: int) -> None:
        if self.failed or self.player.duration() <= 0:
            return
        t = ms / 1000
        if self.strip is not None:
            self.preview_img.setPixmap(self.strip.frame_at(t))
        else:
            self.preview_img.clear()
        self.preview_time.setText(fmt_eta(int(t)) or "00:00")
        self.preview.adjustSize()
        g = self.seek.mapToGlobal(QPoint(int(x), 0))  # global: the bubble is its own window
        w, h = self.preview.width(), self.preview.height()
        scr = (self.screen() or QApplication.primaryScreen()).availableGeometry()
        px = max(scr.left() + 8, min(scr.right() - w - 8, g.x() - w // 2))
        self.preview.move(px, max(scr.top(), g.y() - h - 10))
        if not self.preview.isVisible():
            self.preview.show()

    # --- slots -------------------------------------------------------------------------------------
    def _pos(self, ms: int) -> None:
        d = self.player.duration()
        if self.loop_b is not None and ms >= self.loop_b:  # A–B loop: jump back to A
            self.player.setPosition(self.loop_a or 0)
            return
        if d > 0:
            _resume[self.path] = ms if ms < d - 2000 else 0   # remember position (this session only, in memory)
            if not self.seek.isSliderDown():
                self.seek.setValue(int(ms * 1000 / d))
        self.time_lbl.setText(f"{fmt_eta(ms // 1000) or '00:00'} / {fmt_eta(d // 1000) or '00:00'}")

    def _dur(self, ms: int) -> None:
        if not self._resumed and ms > 0:           # resume where we left off (same file, same session)
            self._resumed = True
            at = _resume.get(self.path, 0)
            if 3000 < at < ms - 5000:
                self.player.setPosition(at)
        self._pos(self.player.position())

    def _state(self, st) -> None:
        playing = st == QMediaPlayer.PlaybackState.PlayingState
        self.play_btn.setIcon(icons.icon("pause" if playing else "play", theme.TEXT, 18))

    def _seek_begin(self) -> None:
        self._was_playing = self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState
        self.player.pause()

    def _seek_preview(self, v: int) -> None:
        d = self.player.duration()
        if d > 0:
            self.time_lbl.setText(f"{fmt_eta(int(v * d / 1000) // 1000) or '00:00'} / {fmt_eta(d // 1000) or '00:00'}")

    def _seek_end(self) -> None:
        self.preview.hide()
        d = self.player.duration()
        if d > 0:
            self.player.setPosition(int(self.seek.value() * d / 1000))
        if self._was_playing:
            self.player.play()

    def _error(self, err, text: str) -> None:
        self.failed = True
        name = Path(self.path).name
        why = text or str(err).split(".")[-1]
        self._show_message(f"This file cannot be played in the built-in player.\n{name}\n\n{why}\n\n"
                           "The video itself is fine; the codec is just not supported here.", with_button=True)

    def _media_status(self, st) -> None:
        if st == QMediaPlayer.MediaStatus.InvalidMedia and not self.failed:
            self._error(QMediaPlayer.Error.FormatError, "Unsupported or unreadable media")
        elif st == QMediaPlayer.MediaStatus.EndOfMedia:
            self.player.setPosition(0)
            self.player.pause()

    def _show_message(self, text: str, with_button: bool = False) -> None:
        self.msg.setText(text)
        self.msg.adjustSize()
        self.msg.setFixedWidth(min(560, self.video.width() - 40))
        self.msg.adjustSize()
        self.msg.move((self.video.width() - self.msg.width()) // 2, (self.video.height() - self.msg.height()) // 2 - 30)
        self.msg.show()
        self.msg.raise_()
        if with_button:
            self.open_ext.adjustSize()
            self.open_ext.move((self.video.width() - self.open_ext.width()) // 2, self.msg.geometry().bottom() + 16)
            self.open_ext.show()
            self.open_ext.raise_()

    def _auto_hide_bar(self) -> None:
        if self.isFullScreen() and self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.bar.hide()
            self.setCursor(Qt.CursorShape.BlankCursor)

    def _reveal_bar(self) -> None:
        self.bar.show()
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self._hide_timer.start(2500)

    # --- events ------------------------------------------------------------------------------------
    def eventFilter(self, obj, e) -> bool:
        if obj is self.seek:
            if e.type() == QEvent.Type.MouseMove:  # hover, and also drag (hover scrub)
                x = e.position().x()
                self._show_preview(x, self._time_at_x(x))
            elif e.type() in (QEvent.Type.Leave, QEvent.Type.MouseButtonRelease, QEvent.Type.Hide):
                self.preview.hide()
        if obj is self.video:
            if e.type() == QEvent.Type.MouseButtonDblClick:
                self.toggle_fullscreen()
                return True
            if e.type() == QEvent.Type.MouseButtonRelease and not self.failed:
                self.toggle()
                return True
            if e.type() == QEvent.Type.MouseMove:
                self._reveal_bar()
            if e.type() == QEvent.Type.Resize and self.msg.isVisible():
                self._show_message(self.msg.text(), self.open_ext.isVisible())
        return super().eventFilter(obj, e)

    def mouseMoveEvent(self, e) -> None:
        self._reveal_bar()
        super().mouseMoveEvent(e)

    def keyPressEvent(self, e) -> None:
        k = e.key()
        if k == Qt.Key.Key_Space:
            self.toggle()
        elif k == Qt.Key.Key_Left:
            self.seek_by(-SEEK_STEP_MS)
        elif k == Qt.Key.Key_Right:
            self.seek_by(SEEK_STEP_MS)
        elif k == Qt.Key.Key_F:
            self.toggle_fullscreen()
        elif k == Qt.Key.Key_M:
            self.toggle_mute()
        elif k == Qt.Key.Key_J:
            self.seek_by(-SEEK_STEP_MS)
        elif k == Qt.Key.Key_K:
            self.toggle()
        elif k == Qt.Key.Key_L:
            self.seek_by(SEEK_STEP_MS)
        elif k == Qt.Key.Key_Comma:
            self.frame_step(False)
        elif k == Qt.Key.Key_Period:
            self.frame_step(True)
        elif k == Qt.Key.Key_B:
            self.add_bookmark()
        elif k == Qt.Key.Key_BracketLeft:
            self.set_loop_a()
        elif k == Qt.Key.Key_BracketRight:
            self.set_loop_b()
        elif k == Qt.Key.Key_Backslash:
            self.clear_loop()
        elif k == Qt.Key.Key_Escape:
            if self.isFullScreen():
                self.toggle_fullscreen()
            else:
                self.close()
        else:
            super().keyPressEvent(e)

    def closeEvent(self, e) -> None:
        if self.player.duration() > 0:
            _resume[self.path] = self.player.position()  # so reopening the same file this session resumes
        self.preview.hide()  # a floating window: never leave it behind
        self.player.stop()
        self.player.setSource(QUrl())
        super().closeEvent(e)
