"""The Serve window: everything about serving to a phone, in one place.

Top, the status card: NOT SERVING / STARTING / SERVING, the link (click to open, Copy, Open), its QR code for the
phone's camera, who is signed in, and the one big button (Start / Stop). Below, the set-up: where it listens
(this Wi-Fi or LAN / this PC only), how it is secured (HTTPS with VidGrab's own self-signed certificate / plain
http), the port (2676 unless changed), the sign-in and auto-start. Saved to serve.bin (ui/store.py), the one thing
VidGrab keeps, so it is the same after a restart. The Lock uses the same sign-in.

Non-modal: the main window keeps running and calls refresh() whenever the server's state changes.
"""
from __future__ import annotations

import socket

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
                               QMessageBox, QPushButton, QRadioButton, QSpinBox, QVBoxLayout)

from ..core import auth
from ..core.model import SERVE_KEYS, SERVE_LAN, SERVE_LOCAL, TLS_NONE, TLS_SELFSIGNED, Settings
from ..serve.server import lan_ipv4, port_problem
from . import icons, qr, store, theme
from .dialogs import _title, fit_to_content, hint

QR_PX = 176

NETWORKS = (
    (SERVE_LAN, "Local network", "Any device on this Wi-Fi or LAN; nothing from the internet."),
    (SERVE_LOCAL, "This PC only", "This PC's own browser, to try the page."),
)
TLS_MODES = (
    (TLS_SELFSIGNED, "HTTPS, VidGrab's own certificate", "Works anywhere. The phone warns once; compare the "
                                                        "fingerprint shown while serving."),
    (TLS_NONE, "HTTP, not encrypted", "Anyone on the path can read the traffic. The sign-in is still required."),
)
FIREWALL = "If a phone cannot connect, allow VidGrab in Windows Defender Firewall for private networks."


def _link_html(url: str) -> str:
    return f'<a href="{url}" style="color:{theme.TEXT};text-decoration:underline;">{url}</a>'


def describe(s: Settings) -> str:
    """One line: how the server is (or would be) reached, from the settings."""
    where = {SERVE_LAN: "this Wi-Fi / LAN", SERVE_LOCAL: "this PC only"}.get(s.serve_network, "this Wi-Fi / LAN")
    how = {TLS_SELFSIGNED: "HTTPS, VidGrab's own certificate", TLS_NONE: "HTTP, not encrypted"}.get(
        s.serve_tls, "HTTPS, VidGrab's own certificate")
    return f"{how} · {where} · port {s.serve_port}"


class ServeDialog(QDialog):
    def __init__(self, win):
        super().__init__(win)
        self.win = win                      # the main window: settings, server, start/stop, toasts
        self.setWindowTitle("Serve to a phone")
        self.setModal(False)
        self.resize(840, 640)
        self.setMinimumSize(760, 520)
        self._qr_for = ""                   # the url the shown QR code encodes (re-made only when it changes)
        v = QVBoxLayout(self)
        v.setContentsMargins(24, 18, 24, 16)
        v.setSpacing(12)
        head = QHBoxLayout()
        head.addWidget(_title("SERVE TO A PHONE"))
        head.addStretch(1)
        head.addWidget(hint("Open the link on your phone or in your TV's browser, sign in, play. Play only: nothing can be downloaded from the page."))
        v.addLayout(head)
        v.addWidget(self._build_card())
        v.addLayout(self._build_setup())
        v.addStretch(1)
        foot = QHBoxLayout()
        self.b_forget = QPushButton("Forget set-up…")
        self.b_forget.setProperty("ghost", True)
        self.b_forget.setToolTip("Remove the saved sign-in, port and reach from this PC (and VidGrab's own certificate).")
        self.b_forget.clicked.connect(self.forget)
        foot.addWidget(self.b_forget)
        foot.addStretch(1)
        b_close = QPushButton("Close")
        b_close.clicked.connect(self.close)
        self.b_save = QPushButton("Save")
        self.b_save.setProperty("primary", True)
        self.b_save.clicked.connect(self.save)
        foot.addWidget(b_close)
        foot.addWidget(self.b_save)
        v.addLayout(foot)
        self.load_form()
        self.refresh()
        QTimer.singleShot(0, self.probe)   # what the LAN offers right now, after the window has painted

    def showEvent(self, e) -> None:
        super().showEvent(e)
        QTimer.singleShot(0, lambda: fit_to_content(self))   # once laid out: never squeeze the wrapped notes

    # ------------------------------------------------------------------ build
    def _build_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("serveCard")
        self.card = card
        h = QHBoxLayout(card)
        h.setContentsMargins(18, 16, 18, 16)
        h.setSpacing(18)
        self.qr_label = QLabel("The QR code\nappears here\nwhen serving")
        self.qr_label.setObjectName("serveQrEmpty")
        self.qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_label.setFixedSize(QR_PX, QR_PX)
        self.qr_label.setToolTip("Point the phone's camera at it to open the link.")
        h.addWidget(self.qr_label, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(6)
        self.state_label = QLabel("NOT SERVING")
        self.state_label.setObjectName("serveState")
        self.state_label.setFont(theme.display_font(22, 1.0))
        col.addWidget(self.state_label)
        lr = QHBoxLayout()
        lr.setSpacing(6)
        self.link = QLabel("")
        self.link.setObjectName("serveLink")
        self.link.setTextFormat(Qt.TextFormat.RichText)
        self.link.setOpenExternalLinks(True)
        self.link.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        self.link.setToolTip("Click to open in this PC's browser; drag over it to select and copy.")
        lr.addWidget(self.link, 1)
        self.b_copy = QPushButton("Copy")
        self.b_copy.setIcon(icons.icon("copy", theme.TEXT, 14))
        self.b_copy.setToolTip("Copy the link")
        self.b_copy.clicked.connect(self.win.copy_serve_url)
        self.b_open = QPushButton("Open")
        self.b_open.setIcon(icons.icon("globe", theme.TEXT, 14))
        self.b_open.setToolTip("Open the link in this PC's browser")
        self.b_open.clicked.connect(self.win.open_serve_url)
        lr.addWidget(self.b_copy)
        lr.addWidget(self.b_open)
        col.addLayout(lr)
        self.meta = QLabel("")
        self.meta.setObjectName("serveMeta")
        self.meta.setWordWrap(True)
        col.addWidget(self.meta)
        self.note = hint("")
        col.addWidget(self.note)
        self.fp = QLabel("")
        self.fp.setObjectName("mono")
        self.fp.setWordWrap(True)
        self.fp.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        col.addWidget(self.fp)
        col.addStretch(1)
        br = QHBoxLayout()
        self.b_start = QPushButton("START SERVING")
        self.b_start.setProperty("primary", True)
        self.b_start.setFont(theme.font(theme.BODY, 12, 700, spacing=1.0))
        self.b_start.setMinimumHeight(36)
        self.b_start.setCursor(Qt.CursorShape.PointingHandCursor)
        self.b_start.clicked.connect(self._start_or_stop)
        self.b_signout = QPushButton("Sign out every phone")
        self.b_signout.setProperty("ghost", True)
        self.b_signout.setIcon(icons.icon("key", theme.TEXT2, 14))
        self.b_signout.clicked.connect(self.win.sign_out_phones)
        br.addWidget(self.b_start)
        br.addWidget(self.b_signout)
        br.addStretch(1)
        col.addLayout(br)
        h.addLayout(col, 1)
        return card

    def _radios(self, title: str, options, group: QButtonGroup) -> tuple[QVBoxLayout, dict[str, QRadioButton], dict[str, QLabel]]:
        col = QVBoxLayout()
        col.setSpacing(4)
        head = QLabel(title)
        head.setObjectName("sectionHead")
        col.addWidget(head)
        radios, notes = {}, {}
        for key, label, blurb in options:
            r = QRadioButton(label)
            r.setCursor(Qt.CursorShape.PointingHandCursor)
            group.addButton(r)
            radios[key] = r
            col.addWidget(r)
            n = hint(blurb)
            n.setContentsMargins(24, 0, 0, 6)
            notes[key] = n
            col.addWidget(n)
        col.addStretch(1)
        return col, radios, notes

    def _build_setup(self) -> QGridLayout:
        g = QGridLayout()
        g.setHorizontalSpacing(28)
        g.setVerticalSpacing(10)
        self.net_group, self.tls_group = QButtonGroup(self), QButtonGroup(self)
        net_col, self.net_radio, self.net_note = self._radios("WHERE", NETWORKS, self.net_group)
        tls_col, self.tls_radio, self.tls_note = self._radios("HOW", TLS_MODES, self.tls_group)
        g.addLayout(net_col, 0, 0)
        g.addLayout(tls_col, 0, 1)
        for r in self.net_radio.values():
            r.toggled.connect(self._sync_choices)
        for r in self.tls_radio.values():
            r.toggled.connect(self._sync_choices)

        # port + auto-start, then the sign-in on one row
        pr = QHBoxLayout()
        pr.setSpacing(8)
        head = QLabel("PORT")
        head.setObjectName("sectionHead")
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setFixedWidth(96)
        self.port.setToolTip("The link ends in :port. 2676 unless you change it; browsers refuse a few ports (6666, 6000, …).")
        self.autostart = QCheckBox("Start serving when VidGrab opens")
        pr.addWidget(head)
        pr.addWidget(self.port)
        pr.addSpacing(16)
        pr.addWidget(self.autostart)
        pr.addStretch(1)
        g.addLayout(pr, 1, 0, 1, 2)

        sr = QHBoxLayout()
        sr.setSpacing(8)
        head = QLabel("SIGN-IN")
        head.setObjectName("sectionHead")
        self.user = QLineEdit()
        self.user.setPlaceholderText("user name")
        self.user.setMaximumWidth(220)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.password.setMaximumWidth(260)
        sr.addWidget(head)
        sr.addWidget(self.user, 1)
        sr.addWidget(self.password, 1)
        sr.addStretch(1)
        g.addLayout(sr, 2, 0, 1, 2)
        g.addWidget(hint("Kept between runs in %LOCALAPPDATA%\\VidGrab\\serve.bin, protected by "
                         "Windows for your account; the password only as a salted hash, which VidGrab can replace but "
                         "not show. The Lock (Ctrl+L) uses the same sign-in. Five wrong passwords lock a phone out for a minute, "
                         "then two, then four."), 3, 0, 1, 2)
        g.setColumnStretch(0, 1)
        g.setColumnStretch(1, 1)
        return g

    # ------------------------------------------------------------------ the form <-> settings
    def load_form(self) -> None:
        s = self.win.settings
        self.net_radio.get(s.serve_network, self.net_radio[SERVE_LAN]).setChecked(True)
        self.tls_radio.get(s.serve_tls, self.tls_radio[TLS_SELFSIGNED]).setChecked(True)
        self.port.setValue(int(s.serve_port))
        self.autostart.setChecked(bool(s.serve_autostart))
        self.user.setText(s.serve_user)
        self.password.clear()
        self.password.setPlaceholderText("saved · type to change" if s.serve_password_hash
                                         else f"choose a password ({auth.MIN_PASSWORD}+ characters)")
        self._sync_choices()

    def _checked(self, radios: dict[str, QRadioButton], default: str) -> str:
        for k, r in radios.items():
            if r.isChecked():
                return k
        return default

    def _sync_choices(self, *_) -> None:
        """A choice changed: the card's preview of the link follows."""
        self._update_preview()

    def _update_preview(self) -> None:
        """While not serving, the card says what the link will look like for the choices made."""
        if self.win.server is not None or self.win._serve_starting:
            return
        net, tls = self._checked(self.net_radio, SERVE_LAN), self._checked(self.tls_radio, TLS_SELFSIGNED)
        host = (getattr(self, "_lan_ip", None) or "<this PC's network address>") if net == SERVE_LAN else "127.0.0.1"
        self.meta.setText(f"Will be {'https' if tls != TLS_NONE else 'http'}://{host}:{self.port.value()}  ·  "
                          f"{describe(self._form_settings(check=False))}")

    def _form_settings(self, check: bool = True) -> Settings | None:
        """The form's values over the current settings; None (after a message) when they are not acceptable."""
        s = self.win.settings
        user, pw = self.user.text().strip(), self.password.text()
        if check:
            if pw and auth.password_problem(pw):
                QMessageBox.warning(self, "Serve", auth.password_problem(pw))
                self.password.setFocus()
                return None
            if user and not pw and not s.serve_password_hash:
                QMessageBox.warning(self, "Serve", "Choose a password for the sign-in as well.")
                self.password.setFocus()
                return None
            if pw and not user:
                QMessageBox.warning(self, "Serve", "Give the sign-in a user name as well.")
                self.user.setFocus()
                return None
            if port_problem(self.port.value()):
                QMessageBox.warning(self, "Serve", port_problem(self.port.value()))
                self.port.setFocus()
                return None
        from dataclasses import replace
        return replace(s, serve_network=self._checked(self.net_radio, SERVE_LAN),
                       serve_tls=self._checked(self.tls_radio, TLS_SELFSIGNED), serve_port=self.port.value(),
                       serve_autostart=self.autostart.isChecked(), serve_user=user,
                       serve_password_hash=auth.hash_password(pw) if pw else s.serve_password_hash)

    def save(self) -> bool:
        """Write the form into the settings and serve.bin; a running server is restarted when its set-up changed."""
        new = self._form_settings()
        if new is None:
            return False
        old = self.win.settings
        changed = [k for k in SERVE_KEYS if getattr(new, k) != getattr(old, k)]
        for k in SERVE_KEYS:
            setattr(old, k, getattr(new, k))
        try:
            store.save_serve(old)
        except OSError as e:
            self.win.toast.show_text(f"Could not save the serve set-up: {e}", 8000)
        self.password.clear()
        self.password.setPlaceholderText("saved · type to change" if old.serve_password_hash
                                         else f"choose a password ({auth.MIN_PASSWORD}+ characters)")
        restart = [k for k in changed if k != "serve_autostart"]
        if restart and (self.win.server is not None or self.win._serve_starting):
            self.win.restart_serving()
            self.win.toast.show_text("Serve set-up saved; restarting the server with it.", 5000)
        elif changed:
            self.win.toast.show_text("Serve set-up saved.", 4000)
        self.refresh()
        return True

    def _start_or_stop(self) -> None:
        if self.win.server is not None or self.win._serve_starting:
            self.win.stop_serving()
            return
        if not self.save():
            return
        if not (self.win.settings.serve_user and self.win.settings.serve_password_hash):
            QMessageBox.information(self, "Serve", "Set a user name and a password first: every phone has to sign in.")
            self.user.setFocus()
            return
        self.win.start_serving(show=True)

    def forget(self) -> None:
        if QMessageBox.question(self, "Forget the serve set-up",
                                "Remove the saved sign-in, port and reach from this PC, and VidGrab's own certificate "
                                "(phones will have to accept a new one)? Serving stops.",
                                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.win.stop_serving(quiet=True)
        store.forget_serve()
        from ..serve import selfsigned
        selfsigned.forget(self.win.serve_store_dir())
        dflt = Settings()
        for k in SERVE_KEYS:
            setattr(self.win.settings, k, getattr(dflt, k))
        self.load_form()
        self.refresh()
        self.win.toast.show_text("Serve set-up forgotten.", 5000)

    # ------------------------------------------------------------------ live state
    def probe(self) -> None:
        """What this PC offers right now: its LAN address (done once per opening, after the first paint)."""
        self._lan_ip = lan_ipv4()
        if self._lan_ip == "127.0.0.1":
            self._lan_ip = None
        try:
            host = socket.gethostname()
        except OSError:
            host = "this PC"
        self.net_note[SERVE_LAN].setText(NETWORKS[0][2] + (f" This PC is {self._lan_ip}." if self._lan_ip
                                                           else " This PC is on no network right now."))
        self.net_note[SERVE_LOCAL].setText(NETWORKS[1][2] + f" ({host}, 127.0.0.1)")
        self._update_preview()
        fit_to_content(self)

    def refresh(self) -> None:
        """Mirror the main window's server state on the card (called whenever it changes, and once a second)."""
        win = self.win
        on = win.server is not None and win.server.running
        starting = win._serve_starting and not getattr(win, "_serve_cancel", False)
        url = win.serve_url() if on else ""
        self.card.setProperty("on", "true" if on else "false")
        self.state_label.setProperty("on", "true" if (on or starting) else "false")
        self.state_label.setText("SERVING" if on else ("STARTING…" if starting else "NOT SERVING"))
        theme.repolish(self.card)
        theme.repolish(self.state_label)
        self.link.setText(_link_html(url) if url else "")
        self.link.setVisible(bool(url))
        self.b_copy.setVisible(bool(url))
        self.b_open.setVisible(bool(url))
        self.b_signout.setVisible(on)
        self.b_start.setText("STOP SERVING" if (on or starting) else "START SERVING")
        self.b_start.setIcon(icons.icon("stop" if (on or starting) else "play", theme.TEXT, 14))
        self.b_start.setProperty("primary", not (on or starting))
        theme.repolish(self.b_start)
        s = win.settings
        if on:
            n = win.server.viewers()
            tls_text = "HTTPS, VidGrab's own certificate" if win.server.tls else "HTTP, not encrypted"
            where = {SERVE_LAN: "this Wi-Fi / LAN", SERVE_LOCAL: "this PC only"}.get(
                win.server.cfg.network, "")
            self.meta.setText(f"{tls_text} · {where} · {n} signed in" if where else f"{tls_text} · {n} signed in")
            lan_tip = (" " + FIREWALL) if win.server.cfg.network == SERVE_LAN else ""
            if win.server.tls and win.server.cfg.fingerprint:
                self.note.setText("The phone warns once about the certificate (it is VidGrab's own, not from a public "
                                  "authority): open Advanced / Details and continue. Compare the fingerprint:" + lan_tip)
                self.fp.setText("SHA-256 " + win.server.cfg.fingerprint)
            elif not win.server.tls:
                self.note.setText("Plain http: the traffic is not encrypted. Prefer HTTPS unless this is a trusted network."
                                  + lan_tip)
                self.fp.setText("")
            else:
                self.note.setText("Scan the code with the phone's camera, or type the link. Sign in with the user name below."
                                  + lan_tip)
                self.fp.setText("")
            self.note.setVisible(True)
            self.fp.setVisible(bool(self.fp.text()))
        elif starting:
            self.meta.setText("Preparing VidGrab's certificate…" if s.serve_tls == TLS_SELFSIGNED else "Starting…")
            self.note.setVisible(False)
            self.fp.setVisible(False)
        else:
            self._update_preview()
            self.note.setText("Start serving, then open the link (or scan the code) on your phone and sign in."
                              if (s.serve_user and s.serve_password_hash) else
                              "Set a user name and a password below, then start serving.")
            self.note.setVisible(True)
            self.fp.setVisible(False)
        self._show_qr(url)
        self.b_forget.setEnabled(bool(s.serve_user or s.serve_password_hash or store.serve_path().is_file()))
        if self.isVisible():
            fit_to_content(self)   # the card grows while serving: the window follows, the notes never squeeze

    def _show_qr(self, url: str) -> None:
        if url == self._qr_for:
            return
        self._qr_for = url
        pm = qr.qr_pixmap(url, QR_PX, self.devicePixelRatioF()) if url else None
        if pm is not None:
            self.qr_label.setObjectName("serveQr")
            self.qr_label.setPixmap(pm)
            self.qr_label.setText("")
        else:
            self.qr_label.setObjectName("serveQrEmpty")
            self.qr_label.setPixmap(QPixmap())
            self.qr_label.setText("The QR code\nappears here\nwhen serving" if not url else "QR code\nunavailable")
        theme.repolish(self.qr_label)
