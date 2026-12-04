"""The lock: VidGrab's windows off the screen until the web page's sign-in is typed again.

Locking hides every VidGrab window (the main one, the players, the Serve and Cast windows) and shows this one
instead. Nothing else changes: the downloads go on, the page keeps being served to the phones and a cast keeps
playing. It is a screen lock for someone walking past, not encryption: the videos on the disk are as they were.

The sign-in is the Serve window's user name and password (the PBKDF2 hash in serve.bin), so there is one password
to remember. Wrong tries are throttled the way the page's sign-in is (core/auth.LoginGuard). Closing this window
only minimises it; "Quit VidGrab" quits the app as the main window's close would.
"""
from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget

from ..core import auth
from . import icons, theme
from .dialogs import hint

WHO = "desktop"   # the throttle's key (the page's sign-in uses the phone's address)


class LockWindow(QWidget):
    def __init__(self, win):
        super().__init__(None)              # a window of its own: hiding the main window must not hide this one
        self.win = win
        self.locked = False
        self._hidden: list[QWidget] = []    # what was on the screen when the lock went on: shown again on unlock
        self._ending = False                # Windows is logging off / shutting down: let the window close
        self.guard = auth.LoginGuard()
        self.setWindowTitle("VidGrab · locked")
        self.setWindowIcon(win.windowIcon())
        self.setObjectName("lockWindow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"QWidget#lockWindow {{ background: {theme.BG}; }}")
        self.setMinimumSize(520, 560)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(24, 24, 24, 24)
        outer.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        box = QWidget()
        box.setFixedWidth(360)
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(10)
        brand = QLabel()
        dpr = self.screen().devicePixelRatio() if self.screen() else 1.0
        brand.setPixmap(icons.lockup_pixmap(96, 72, theme.WORDMARK, theme.display_font(72, 1.0), theme.LOGO_BODY_Y,
                                            theme.WORD_GAP, dpr))
        brand.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        v.addWidget(brand)
        state = QLabel("LOCKED")
        state.setObjectName("serveState")
        state.setProperty("on", True)
        state.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        v.addWidget(state)
        self.note = hint("")
        self.note.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.note.setWordWrap(True)
        v.addWidget(self.note)
        v.addSpacing(8)
        self.user = QLineEdit()
        self.user.setPlaceholderText("User name (the web page's)")
        self.pw = QLineEdit()
        self.pw.setPlaceholderText("Password")
        self.pw.setEchoMode(QLineEdit.EchoMode.Password)
        for e in (self.user, self.pw):
            e.setMinimumHeight(36)
            e.returnPressed.connect(self.try_unlock)
            v.addWidget(e)
        self.err = QLabel("")
        self.err.setObjectName("formHint")
        self.err.setWordWrap(True)
        self.err.setStyleSheet(f"color: {theme.MRED};")
        self.err.setVisible(False)
        v.addWidget(self.err)
        self.b_unlock = QPushButton("Unlock")
        self.b_unlock.setProperty("primary", True)
        self.b_unlock.setMinimumHeight(38)
        self.b_unlock.setCursor(Qt.CursorShape.PointingHandCursor)
        self.b_unlock.clicked.connect(self.try_unlock)
        v.addWidget(self.b_unlock)
        self.b_quit = QPushButton("Quit VidGrab")
        self.b_quit.setProperty("ghost", True)
        self.b_quit.setCursor(Qt.CursorShape.PointingHandCursor)
        self.b_quit.setToolTip("Stops the downloads and the serving and closes VidGrab. "
                               "Needs no password: it shows nothing.")
        self.b_quit.clicked.connect(self.quit_app)
        v.addWidget(self.b_quit)
        row.addWidget(box)
        row.addStretch(1)
        outer.addLayout(row)
        outer.addStretch(2)
        self._watch = QTimer(self)          # a window that pops up while locked (a finished run's message) goes too
        self._watch.setInterval(400)
        self._watch.timeout.connect(self._sweep)
        app = QGuiApplication.instance()
        if app is not None:
            app.commitDataRequest.connect(lambda *_: setattr(self, "_ending", True))

    # ------------------------------------------------------------------ on / off
    def _status_line(self) -> str:
        w, bits = self.win, []
        if w.server is not None and w.server.running:
            bits.append("serving to the phones")
        if w.bridge.running:
            bits.append("downloading")
        return ("Still " + ", ".join(bits) + "." if bits else "Nothing is running.") + \
            " Sign in with the web page's user name and password."

    def engage(self) -> None:
        """Lock: every VidGrab window leaves the screen; the players are paused first."""
        if self.locked:
            return
        self.locked = True
        for p in list(self.win.players):
            try:
                p.player.pause()
            except Exception:
                pass
        self._hidden = []
        self._sweep()
        self.note.setText(self._status_line())
        self.user.setText(self.win.settings.serve_user or "")
        self.pw.clear()
        self._error("")
        self.showMaximized() if self.win.isMaximized() else self.showNormal()
        theme.dark_title_bar(self)
        self.raise_()
        self.activateWindow()
        self.pw.setFocus()
        self._watch.start()

    def _sweep(self) -> None:
        for w in QApplication.topLevelWidgets():
            if w is self or not w.isVisible():
                continue
            if w not in self._hidden:
                self._hidden.append(w)
            w.hide()

    def release(self, show: bool = True) -> None:
        if not self.locked:
            return
        self.locked = False
        self._watch.stop()
        self.pw.clear()
        self.hide()
        if show:
            from shiboken6 import isValid
            from PySide6.QtWidgets import QMenu
            for w in self._hidden:
                if isValid(w) and not isinstance(w, QMenu) and not (w.windowFlags() & Qt.WindowType.ToolTip == Qt.WindowType.ToolTip):
                    w.show()
            self.win.raise_()
            self.win.activateWindow()
        self._hidden = []

    # ------------------------------------------------------------------ the sign-in
    def _error(self, text: str) -> None:
        self.err.setText(text)
        self.err.setVisible(bool(text))

    def try_unlock(self) -> None:
        s = self.win.settings
        wait = self.guard.wait_s(WHO)
        if wait > 0:
            self._error(f"Too many wrong passwords. Try again in {int(wait + 0.999)} s.")
            return
        user, pw = self.user.text().strip(), self.pw.text()
        self.pw.clear()
        ok_user = auth.hmac.compare_digest(user.encode("utf-8"), (s.serve_user or "").encode("utf-8"))
        ok_pw = auth.verify_password(pw, s.serve_password_hash or "")
        if not (ok_user and ok_pw and s.serve_user and s.serve_password_hash):
            imposed = self.guard.failed(WHO)
            self._error(f"Too many wrong passwords. Try again in {int(imposed + 0.999)} s." if imposed
                        else "Wrong user name or password.")
            self.pw.setFocus()
            return
        self.guard.succeeded(WHO)
        self.release()

    def quit_app(self) -> None:
        self.release(show=False)
        self.win.close()
        QApplication.quit()

    def closeEvent(self, e) -> None:
        if self.locked and not self._ending:   # the X does not unlock and does not quit: off to the taskbar
            e.ignore()
            self.showMinimized()
            return
        e.accept()
