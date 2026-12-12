"""Dialogs: Add URLs (with quality), Settings (sections + pages; the serve set-up is servedialog.py), first-run
bootstrap progress, toast, About."""
from __future__ import annotations

import os
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QPoint, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame,
                               QGraphicsDropShadowEffect, QGraphicsOpacityEffect, QGridLayout, QHBoxLayout, QLabel,
                               QLayout, QLineEdit, QListWidget, QPlainTextEdit, QProgressBar, QPushButton,
                               QScrollArea, QSpinBox, QStackedWidget, QVBoxLayout, QWidget)

from ..core import auth, faillog, quality
from ..core.model import (LAYOUT_FLAT, LAYOUT_MOVIES, LAYOUT_SHOWS, LAYOUT_SITES, MAX_CONCURRENCY, MAX_PER_SITE,
                          Settings, site_of)

LAYOUTS = [LAYOUT_MOVIES, LAYOUT_FLAT, LAYOUT_SHOWS, LAYOUT_SITES]  # the Folder layout combo, in order
from . import icons, theme


def shadow(w: QWidget) -> None:
    eff = QGraphicsDropShadowEffect(w)
    eff.setBlurRadius(24)
    eff.setOffset(0, 6)
    eff.setColor(QColor(0, 0, 0, 160))
    w.setGraphicsEffect(eff)


def file_dialog_options() -> QFileDialog.Option:
    """Qt's own dialog (VidGrab is incognito): Windows writes no OpenSave MRU / Recent items for it."""
    return QFileDialog.Option.DontUseNativeDialog


def pick_folder(parent: QWidget, start: str) -> str:
    return QFileDialog.getExistingDirectory(parent, "Output folder", start,
                                            file_dialog_options() | QFileDialog.Option.ShowDirsOnly)


def pick_files(parent: QWidget, title: str, filt: str) -> list[str]:
    files, _ = QFileDialog.getOpenFileNames(parent, title, "", filt, options=file_dialog_options())
    return files


def _title(text: str, px: int = 26) -> QLabel:
    l = QLabel(text)   # rich text (the two-colour wordmark) is detected by QLabel on its own
    l.setObjectName("dlgTitle")
    l.setFont(theme.display_font(px, 1.0))
    l.setStyleSheet(f"font-size: {px}px;")   # the QSS rule for #dlgTitle would pin 26 px otherwise
    return l


def _buttons(ok_text: str, ok, cancel, primary: bool = True) -> QHBoxLayout:
    h = QHBoxLayout()
    h.addStretch(1)
    c = QPushButton("Cancel")
    c.clicked.connect(cancel)
    o = QPushButton(ok_text)
    o.setProperty("primary", primary)
    o.setDefault(True)
    o.clicked.connect(ok)
    h.addWidget(c)
    h.addWidget(o)
    return h


def quality_combo(current: str = quality.BEST) -> QComboBox:
    cb = QComboBox()
    cb.addItems(list(quality.LABELS))
    cb.setCurrentText(current if current in quality.LABELS else quality.BEST)
    cb.setToolTip("Quality is 'up to': if the site does not offer it, the best available below it is taken, "
                  "else the best overall. The row shows what was actually downloaded.")
    return cb


class AddUrlsDialog(QDialog):
    def __init__(self, parent: QWidget, default_quality: str):
        super().__init__(parent)
        self.setWindowTitle("Add URLs")
        self.setModal(True)
        self.resize(640, 420)
        v = QVBoxLayout(self)
        v.setContentsMargins(24, 20, 24, 20)
        v.setSpacing(12)
        v.addWidget(_title("ADD URLS"))
        hint = QLabel("One URL per line. Blank lines and lines starting with # are ignored. "
                      "Google /url?q= and other redirect wrappers are unwrapped automatically.")
        hint.setObjectName("formHint")
        hint.setWordWrap(True)
        v.addWidget(hint)
        self.text = QPlainTextEdit()
        self.text.setPlaceholderText("https://example.com/watch?v=...\nhttps://www.google.com/url?q=https%3A%2F%2F...")
        self.text.setFont(theme.mono_font(12))
        self.text.textChanged.connect(self._count)
        v.addWidget(self.text, 1)
        row = QHBoxLayout()
        self.count = QLabel("0 lines")
        self.count.setObjectName("formHint")
        row.addWidget(self.count)
        row.addStretch(1)
        row.addWidget(QLabel("Quality"))
        self.quality = quality_combo(default_quality)
        row.addWidget(self.quality)
        v.addLayout(row)
        v.addLayout(_buttons("Add to queue", self.accept, self.reject))
        self.text.setFocus()

    def _count(self) -> None:
        n = sum(1 for l in self.text.toPlainText().splitlines() if l.strip() and not l.strip().startswith("#"))
        self.count.setText(f"{n} line{'s' if n != 1 else ''}")

    def values(self) -> tuple[str, str]:
        return self.text.toPlainText(), self.quality.currentText()


COOKIE_SOURCES = ["none", "chrome", "edge", "firefox", "brave", "cookies.txt"]


SETTINGS_PAGES = (("output", "Output & library"), ("downloading", "Downloading"), ("network", "Cookies & network"),
                  ("privacy", "Privacy"), ("signin", "Sign-in"), ("advanced", "Advanced"))
_PW_GUARD = auth.LoginGuard()   # wrong current passwords in Settings → Sign-in: throttled like the Lock,
_PW_WHO = "settings"            # and for as long as the app runs (reopening the dialog resets nothing)
LAYOUT_NAMES = ["Folder per movie (Jellyfin)", "Flat library (Jellyfin)", "Shows: Uploader \\ Season (Jellyfin)",
                "One folder per site"]
LAYOUT_HINTS = {
    LAYOUT_MOVIES: "Each video in its own folder with a movie .nfo (title, description, upload date, site, uploader, "
                   "categories, link), poster, fanart and the .info.json. Point a Jellyfin Movies library at the output folder.",
    LAYOUT_FLAT: "<Title> [id].mp4 straight in the output folder with <same name>.nfo, -poster.jpg / -fanart.jpg and "
                 "the .info.json; no sub-folders. For a Jellyfin Movies library.",
    LAYOUT_SHOWS: "<Uploader>\\Season <year>\\<Uploader> S<year>E<nn> - <Title>.mp4 with an episode .nfo and "
                  "thumbnail, for a Jellyfin Shows library.",
    LAYOUT_SITES: "A plain folder per site (e.g. VidGrab\\youtube.com) and nothing else written next to the videos.",
}


def hint(text: str) -> QLabel:
    """A wrapped, dimmed explanation under a field: it folds to the width available, so a page never scrolls sideways."""
    l = QLabel(text)
    l.setObjectName("formHint")
    l.setWordWrap(True)
    return l


class _Form:
    """A two-column form on a QGridLayout: label right, field left. (QFormLayout would do, but it clips a
    word-wrapped hint that sits inside a nested layout; a grid gives every row its full height.)"""

    def __init__(self, grid: QGridLayout):
        self.grid = grid
        self.row = 0

    def addRow(self, label: str, field) -> None:
        if label:
            l = QLabel(label)
            l.setContentsMargins(0, 8, 0, 0)   # level with the text of a 34 px input on the field's first line
            self.grid.addWidget(l, self.row, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
        if isinstance(field, QWidget):
            self.grid.addWidget(field, self.row, 1)
        else:
            self.grid.addLayout(field, self.row, 1)
        self.row += 1


def fit_to_content(dialog: QDialog) -> None:
    """Size a dialog to what its layout needs at the current width (word-wrapped labels report their height for
    that width), so nothing is ever squeezed; it may still be enlarged."""
    lay = dialog.layout()
    if lay is None:
        return
    need = lay.totalHeightForWidth(dialog.width()) if lay.hasHeightForWidth() else lay.totalSizeHint().height()
    if need > dialog.minimumHeight():
        dialog.setMinimumHeight(need)
    if need > dialog.height():
        dialog.resize(dialog.width(), need)


def _stack(*widgets) -> QVBoxLayout:
    """A field and its hint (or several fields) stacked in the form's field column."""
    v = QVBoxLayout()
    v.setContentsMargins(0, 0, 0, 0)
    v.setSpacing(3)
    for w in widgets:
        if isinstance(w, QWidget):
            v.addWidget(w)
        else:
            v.addLayout(w)
    return v


class SettingsDialog(QDialog):
    """Every setting except the serve set-up (that has its own window behind the SERVE pill; only its password is
    changed here, on the Sign-in page, against the current one): a section list on the
    left, one page per section on the right. Each page is short enough to need no scrolling, its hints wrap, and
    the only wide things are text fields, so nothing ever scrolls sideways; the mouse wheel never changes a value
    (theme.WheelGuard). Every field, name, tooltip and signal of the old single-page form is kept."""

    def __init__(self, parent: QWidget, s: Settings, section: str = ""):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.setModal(True)
        self.s = s
        self.resize(880, 640)
        self.setMinimumSize(760, 560)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        head = QHBoxLayout()
        head.setContentsMargins(24, 18, 24, 12)
        head.addWidget(_title("SETTINGS"))
        head.addStretch(1)
        head.addWidget(hint("Serving to a phone has its own window: the SERVE pill in the top bar."))
        v.addLayout(head)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        self.nav = QListWidget()
        self.nav.setObjectName("settingsNav")
        self.nav.setFixedWidth(196)
        self.nav.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for _key, label in SETTINGS_PAGES:
            self.nav.addItem(label)
        self.pages = QStackedWidget()
        body.addWidget(self.nav)
        body.addWidget(self.pages, 1)
        v.addLayout(body, 1)
        foot = QHBoxLayout()
        foot.setContentsMargins(24, 10, 24, 16)
        foot.addLayout(_buttons("Save", self.accept, self.reject))
        v.addLayout(foot)
        self.nav.currentRowChanged.connect(self.pages.setCurrentIndex)

        # --- Output & library ---------------------------------------------------------------------
        form = self._page("OUTPUT & LIBRARY", "Where the videos go and how they are filed.")
        fr = QHBoxLayout()
        self.folder = QLineEdit(str(s.output_root))
        b = QPushButton("Browse")
        b.clicked.connect(self._browse)
        fr.addWidget(self.folder, 1)
        fr.addWidget(b)
        form.addRow("Output folder", fr)
        self.layout_box = QComboBox()
        self.layout_box.addItems(LAYOUT_NAMES)
        self.layout_box.setCurrentIndex(LAYOUTS.index(s.layout) if s.layout in LAYOUTS else 0)
        self.layout_box.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.layout_box.setMinimumContentsLength(24)
        self.layout_hint = hint(LAYOUT_HINTS[LAYOUTS[self.layout_box.currentIndex()]])
        self.layout_box.currentIndexChanged.connect(lambda i: self.layout_hint.setText(LAYOUT_HINTS[LAYOUTS[i]]))
        self.per_site = QCheckBox("Sub-folder per site (e.g. VidGrab\\youtube.com)")
        self.per_site.setChecked(s.per_site_folder)
        self.per_site.setEnabled(s.layout == LAYOUT_SITES)
        self.layout_box.currentIndexChanged.connect(lambda i: self.per_site.setEnabled(LAYOUTS[i] == LAYOUT_SITES))
        form.addRow("Folder layout", _stack(self.layout_box, self.layout_hint, self.per_site))
        self.template = QLineEdit(s.template)
        self.template.setToolTip("yt-dlp output template, sanitised for Windows")
        form.addRow("Filename template", _stack(self.template, hint("A yt-dlp output template, made Windows-safe.")))
        self.quality = quality_combo(quality.label(s.max_height, s.audio_only))
        form.addRow("Default quality", _stack(self.quality, hint("'Up to': if the site does not offer it, the best "
                                                                  "below it is taken. The top bar changes it too.")))

        # --- Downloading --------------------------------------------------------------------------
        form = self._page("DOWNLOADING", "How many at once, how long to wait, what to skip.")
        self.concurrency = QSpinBox()
        self.concurrency.setRange(1, MAX_CONCURRENCY)
        self.concurrency.setValue(s.concurrency)
        self.concurrency.setToolTip("Parallel downloads overall. Applies to the next Start.")
        self.site_limit = QSpinBox()
        self.site_limit.setRange(1, MAX_PER_SITE)
        self.site_limit.setValue(s.per_site)
        self.site_limit.setToolTip("Parallel downloads per site. A site that answers 429 is lowered to 1 for the rest of the run.")
        cr = QHBoxLayout()
        cr.addWidget(self.concurrency)
        cr.addWidget(QLabel("overall,"))
        cr.addWidget(self.site_limit)
        cr.addWidget(QLabel("per site"))
        cr.addStretch(1)
        form.addRow("Parallel downloads", _stack(cr, hint("Applies to the next Start. A site that answers 429 "
                                                            "(too many requests) is lowered to one for the rest of the run.")))
        self.timeout = QSpinBox()
        self.timeout.setRange(20, 3600)
        self.timeout.setSuffix(" s")
        self.timeout.setValue(s.step_timeout)
        self.timeout.setToolTip("Stall timeout per ladder step: the step is killed when it produces no output for this long.")
        self.retries = QSpinBox()
        self.retries.setRange(0, 5)
        self.retries.setValue(s.retries)
        self.retries.setToolTip("Automatic re-runs of a row that ends as Failed or Timeout.")
        tr = QHBoxLayout()
        tr.addWidget(self.timeout)
        tr.addWidget(QLabel("stall timeout,"))
        tr.addWidget(self.retries)
        tr.addWidget(QLabel("retries"))
        tr.addStretch(1)
        form.addRow("Patience", _stack(tr, hint("A download step is killed when it produces nothing for the stall "
                                                   "timeout; a row that ends Failed or Timeout is re-run that many times.")))
        self.smallest_first = QCheckBox("Smaller videos first")
        self.smallest_first.setChecked(s.smallest_first)
        self.smallest_first.setToolTip("Applies when several downloads run at once: the shortest known file goes next.")
        self.autostart = QCheckBox("Start downloading as soon as links are added")
        self.autostart.setChecked(s.autostart_on_add)
        self.autostart.setToolTip("Added, pasted, imported or dropped links begin downloading immediately.")
        form.addRow("Order", _stack(self.smallest_first, hint("Known size first, then shorter duration, then arrival order."),
                                    self.autostart, hint("Off: links wait in the queue until you press Start.")))
        mr = QHBoxLayout()
        self.min_dur = QSpinBox()
        self.min_dur.setRange(1, 3600)
        self.min_dur.setSuffix(" s")
        self.min_dur.setValue(s.min_duration_s)
        self.min_dur.setToolTip("Sniffed files shorter than this are treated as ads/GIFs")
        self.allow_short = QCheckBox("Allow short clips")
        self.allow_short.setChecked(s.allow_short)
        mr.addWidget(self.min_dur)
        mr.addWidget(self.allow_short)
        mr.addStretch(1)
        form.addRow("Min video duration", _stack(mr, hint("Files found on a page that are shorter than this are "
                                                           "treated as ads or GIFs and skipped, unless short clips are allowed.")))
        self.skip_existing = QCheckBox("Skip videos already in the output folder")
        self.skip_existing.setChecked(s.skip_existing)
        self.skip_existing.setToolTip("A video already on disk, or recorded in VidGrab-archive.txt, is marked "
                                      "'Already saved' instead of being downloaded again.")
        form.addRow("Duplicates", _stack(self.skip_existing, hint("A video already on disk, or recorded in "
                                                                   "VidGrab-archive.txt, is marked 'Already saved' instead.")))

        # --- Cookies & network --------------------------------------------------------------------
        form = self._page("COOKIES & NETWORK", "Only used when a site asks for them.")
        self.cookies = QComboBox()
        self.cookies.addItems(COOKIE_SOURCES)
        self.cookies.setCurrentText("cookies.txt" if s.cookies_file else (s.cookies_browser or "none"))
        self.cookies.currentTextChanged.connect(self._cookies_changed)
        cr = QHBoxLayout()
        self.cookies_file = QLineEdit(s.cookies_file or "")
        self.cookies_file.setPlaceholderText("path to cookies.txt (Netscape format)")
        cb = QPushButton("…")
        cb.setFixedWidth(40)
        cb.clicked.connect(self._browse_cookies)
        cr.addWidget(self.cookies, 0)
        cr.addWidget(self.cookies_file, 1)
        cr.addWidget(cb)
        form.addRow("Cookies source", _stack(cr, hint("Browser cookies are read from a temporary copy and never "
                                                        "modified. Used only on Paywall/Login.")))
        self.proxy = QLineEdit(s.proxy or "")
        self.proxy.setPlaceholderText("http://host:port or socks5://host:port (optional)")
        form.addRow("Proxy", _stack(self.proxy, hint("Everything the download side fetches goes through it.")))
        self.rate = QLineEdit(s.rate_limit or "")
        self.rate.setPlaceholderText("e.g. 2M (bytes/s, optional)")
        form.addRow("Rate limit", _stack(self.rate, hint("A cap per download, e.g. 2M for two megabytes a second.")))

        # --- Privacy ------------------------------------------------------------------------------
        form = self._page("PRIVACY", "What VidGrab leaves on this PC.")
        form.addRow("Incognito", hint("Always on: nothing is written to disk except the videos. No queue, settings, "
                                      "history or logs are kept; the private temp folder is wiped on exit. Kept on "
                                      "purpose: the serve set-up, which has its own Forget button."))
        self.failure_log = QCheckBox("Keep a failure log in the output folder")
        self.failure_log.setChecked(s.failure_log)
        self.failure_log.setToolTip("Written although VidGrab is incognito, because you asked for it; the gear menu opens it.")
        form.addRow("Failure log", _stack(self.failure_log, hint("VidGrab-failed.txt: the links that failed and why. "
                                                                 "Written although VidGrab is incognito, because you asked for it; "
                                                                 "the gear menu opens it.")))

        # --- Sign-in ------------------------------------------------------------------------------
        form = self._page("SIGN-IN", "The password of the web page's sign-in, which the Lock uses too.")
        self._new_hash = ""   # set by accept() once a new password has passed every check
        has = bool(s.serve_user and s.serve_password_hash)
        who = QLabel(s.serve_user if has else "No sign-in yet")
        who.setContentsMargins(0, 8, 0, 0)
        form.addRow("User name", _stack(who, hint("The user name is the Serve window's (the SERVE pill)." if has else
                                                  "Set a user name and a first password in the Serve window (the "
                                                  "SERVE pill); after that the password is changed here.")))
        self.pw_current, self.pw_new, self.pw_repeat = QLineEdit(), QLineEdit(), QLineEdit()
        for e, ph in ((self.pw_current, "the password in use now"),
                      (self.pw_new, f"{auth.MIN_PASSWORD} characters or more"), (self.pw_repeat, "the new password again")):
            e.setEchoMode(QLineEdit.EchoMode.Password)
            e.setPlaceholderText(ph)
            e.setMaximumWidth(320)
            e.setEnabled(has)

        def left(e: QLineEdit) -> QHBoxLayout:   # the field at its own width on the left, the rest of the row empty
            h = QHBoxLayout()
            h.addWidget(e, 1)
            h.addStretch(1)
            return h
        form.addRow("Current password", left(self.pw_current))
        form.addRow("New password", left(self.pw_new))
        self.pw_error = QLabel("")
        self.pw_error.setObjectName("formHint")
        self.pw_error.setWordWrap(True)
        self.pw_error.setStyleSheet(f"color: {theme.MRED};")
        self.pw_error.setVisible(False)
        form.addRow("Repeat it", _stack(left(self.pw_repeat), self.pw_error, hint(
            "Leave all three empty to keep the password. Save changes it: kept in serve.bin as a salted hash only, "
            "and every phone that is signed in has to sign in again with the new one.")))

        # --- Advanced -----------------------------------------------------------------------------
        form = self._page("ADVANCED", "Last resorts.")
        self.deep = QCheckBox("Deep mode (headless browser capture)")
        self.deep.setChecked(s.deep_mode)
        self.deep.setToolTip("When the normal ladder finds no video, load the page in a headless browser, let its "
                             "JavaScript build the player, and capture the media it requests. Slower; used as a last "
                             "resort. You can also right-click a failed row and choose 'Retry with Deep mode'.")
        form.addRow("Deep mode", _stack(self.deep, hint("When the normal ladder finds no video, load the page in a headless "
                                                        "browser, let its JavaScript build the player and capture the "
                                                        "media it requests. Slower; a last resort (also per row: right-click "
                                                        "a failed row → Retry with Deep mode). VidGrab never bypasses "
                                                        "CAPTCHA, bot-detection or DRM in any mode.")))

        self._cookies_changed(self.cookies.currentText())
        keys = [k for k, _ in SETTINGS_PAGES]
        self.nav.setCurrentRow(keys.index(section) if section in keys else 0)

    def _page(self, title: str, blurb: str) -> _Form:
        """One section: its title, a one-line blurb and a form, inside a vertical-only scroll area (a safety net for
        a very short screen; at the app's minimum window size no page needs it)."""
        page = QWidget()
        pl = QVBoxLayout(page)
        pl.setContentsMargins(28, 20, 28, 20)
        pl.setSpacing(6)
        t = QLabel(title)
        t.setObjectName("pageTitle")
        t.setFont(theme.display_font(22, 1.0))
        pl.addWidget(t)
        pl.addWidget(hint(blurb))
        pl.addSpacing(10)
        g = QGridLayout()
        g.setHorizontalSpacing(18)
        g.setVerticalSpacing(12)
        g.setColumnStretch(1, 1)
        g.setSizeConstraint(QLayout.SizeConstraint.SetMinimumSize)
        pl.addLayout(g)
        pl.addStretch(1)
        f = _Form(g)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(page)
        scroll.setStyleSheet("QScrollArea{background:transparent;border:0;}"
                             " QScrollArea > QWidget > QWidget{background:transparent;}")
        self.pages.addWidget(scroll)
        return f

    def _browse(self) -> None:
        d = pick_folder(self, self.folder.text())
        if d:
            self.folder.setText(d)

    def _browse_cookies(self) -> None:
        f = pick_files(self, "cookies.txt", "Cookies (*.txt);;All files (*)")
        if f:
            self.cookies_file.setText(f[0])
            self.cookies.setCurrentText("cookies.txt")

    def _cookies_changed(self, text: str) -> None:
        self.cookies_file.setEnabled(text == "cookies.txt")

    def _check_password(self) -> str:
        """Sign-in page: '' when the password stays or the change is good (then self._new_hash holds the new hash),
        else what is wrong, in plain words."""
        self._new_hash = ""
        cur, new, rep = self.pw_current.text(), self.pw_new.text(), self.pw_repeat.text()
        if not (cur or new or rep):
            return ""
        wait = _PW_GUARD.wait_s(_PW_WHO)
        if wait > 0:
            return f"Too many wrong passwords. Try again in {int(wait + 0.999)} s."
        if not cur:
            return "Type the current password as well."
        if not new:
            return "Type the new password."
        if auth.password_problem(new):
            return auth.password_problem(new)
        if new != rep:
            return "The new password and its repeat are not the same."
        if not auth.verify_password(cur, self.s.serve_password_hash or ""):
            imposed = _PW_GUARD.failed(_PW_WHO)
            return (f"Too many wrong passwords. Try again in {int(imposed + 0.999)} s." if imposed
                    else "The current password is wrong.")
        _PW_GUARD.succeeded(_PW_WHO)
        if new == cur:
            return "The new password is the one in use now."
        self._new_hash = auth.hash_password(new)
        return ""

    def accept(self) -> None:
        """Save: a password change that does not hold keeps the dialog open on the Sign-in page, saying why."""
        problem = self._check_password()
        self.pw_error.setText(problem)
        self.pw_error.setVisible(bool(problem))
        if problem:
            self.nav.setCurrentRow([k for k, _ in SETTINGS_PAGES].index("signin"))
            (self.pw_current if "current" in problem else self.pw_new).setFocus()
            return
        for e in (self.pw_current, self.pw_new, self.pw_repeat):
            e.clear()
        super().accept()

    def result_settings(self) -> Settings:
        """The dialog's values over the settings it opened with. The serve set-up passes through untouched, but for
        the password's hash when the Sign-in page changed it."""
        h, audio = quality.parse(self.quality.currentText())
        src = self.cookies.currentText()
        return replace(
            self.s,
            output_root=Path(self.folder.text().strip() or str(self.s.output_root)),
            per_site_folder=self.per_site.isChecked(),
            layout=LAYOUTS[self.layout_box.currentIndex()],
            template=self.template.text().strip() or self.s.template,
            max_height=h, audio_only=audio,
            cookies_browser=src if src in ("chrome", "edge", "firefox", "brave") else None,
            cookies_file=self.cookies_file.text().strip() or None if src == "cookies.txt" else None,
            concurrency=self.concurrency.value(), per_site=self.site_limit.value(),
            step_timeout=self.timeout.value(), retries=self.retries.value(),
            proxy=self.proxy.text().strip() or None, rate_limit=self.rate.text().strip() or None,
            min_duration_s=self.min_dur.value(),
            allow_short=self.allow_short.isChecked(), smallest_first=self.smallest_first.isChecked(),
            failure_log=self.failure_log.isChecked(), autostart_on_add=self.autostart.isChecked(),
            skip_existing=self.skip_existing.isChecked(), deep_mode=self.deep.isChecked(),
            serve_password_hash=self._new_hash or self.s.serve_password_hash,
        )


class BootstrapDialog(QDialog):
    """First-run download of yt-dlp + ffmpeg into ./bin, with progress. Cancel quits the app."""
    cancelled = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("VidGrab: first run")
        self.setModal(True)
        self.setFixedSize(520, 200)
        v = QVBoxLayout(self)
        v.setContentsMargins(24, 20, 24, 20)
        v.setSpacing(10)
        v.addWidget(_title("DOWNLOADING TOOLS"))
        self.label = QLabel("yt-dlp and ffmpeg are fetched once from their official GitHub releases and verified "
                            "against the published SHA-256 sums. They go to the bin folder next to the app.")
        self.label.setWordWrap(True)
        self.label.setObjectName("formHint")
        v.addWidget(self.label)
        self.bar = QProgressBar()
        self.bar.setObjectName("dlgBar")
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        v.addWidget(self.bar)
        self.status = QLabel("Starting…")
        v.addWidget(self.status)
        h = QHBoxLayout()
        h.addStretch(1)
        c = QPushButton("Cancel and quit")
        c.clicked.connect(self.cancelled.emit)
        h.addWidget(c)
        v.addLayout(h)

    def progress(self, label: str, done: int, total: int) -> None:
        if total:
            self.bar.setRange(0, 1000)
            self.bar.setValue(int(done * 1000 / total))
            self.status.setText(f"{label}: {done / 1e6:.1f} / {total / 1e6:.1f} MB")
        else:
            self.bar.setRange(0, 0)
            self.status.setText(f"{label}: {done / 1e6:.1f} MB")


class Toast(QLabel):
    """Transient summary at the bottom of the main window (auto-hides after 7 s)."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("toast")
        self.setWordWrap(True)
        self.hide()
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.hide)
        self.eff = QGraphicsOpacityEffect(self)
        self.setGraphicsEffect(self.eff)
        self.eff.setOpacity(0.97)

    def show_text(self, text: str, ms: int = 7000) -> None:
        self.setText(text)
        self.adjustSize()
        self.setFixedWidth(min(640, max(320, self.sizeHint().width() + 8)))
        self.adjustSize()
        self.place()
        self.show()
        self.raise_()
        self.timer.start(ms)

    def place(self) -> None:
        pw = self.parentWidget()
        if pw:
            self.move(QPoint((pw.width() - self.width()) // 2, pw.height() - self.height() - theme.STATUS_H - 16))

    def mousePressEvent(self, e) -> None:
        self.hide()


class AboutDialog(QDialog):
    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setWindowTitle("About VidGrab")
        self.setModal(True)
        self.setFixedWidth(560)
        v = QVBoxLayout(self)
        v.setContentsMargins(24, 20, 24, 20)
        v.setSpacing(12)
        h = QHBoxLayout()
        brand = QLabel()   # the lockup as in the top bar, larger
        brand.setPixmap(icons.lockup_pixmap(64, 48, theme.WORDMARK, theme.display_font(48, 1.0), theme.LOGO_BODY_Y, 14,
                                            self.screen().devicePixelRatio() if self.screen() else 1.0))
        h.addWidget(brand)
        h.addStretch(1)
        v.addLayout(h)
        t = QLabel(
            "Offline Windows video downloader. Each URL runs a fixed ladder: yt-dlp direct, yt-dlp with your browser "
            "cookies (only on a login wall), yt-dlp's generic extractor, then a page sniff that rejects ads and GIFs.<br><br>"
            "<b>Incognito, always</b>: no history, cache, cookies, settings or logs are written; downloads go through a "
            "private temp folder that is wiped on exit. <b>Limit:</b> Windows itself still records that the exe ran "
            "(Prefetch, and possibly UserAssist/BAM); the app cannot prevent that without admin rights.<br><br>"
            "VidGrab <b>never bypasses CAPTCHA or DRM</b>. Blocked videos are reported with a plain reason and the queue "
            "continues.")
        t.setWordWrap(True)
        t.setTextFormat(Qt.TextFormat.RichText)
        v.addWidget(t)
        h2 = QHBoxLayout()
        h2.addStretch(1)
        ok = QPushButton("Close")
        ok.setProperty("primary", True)
        ok.clicked.connect(self.accept)
        h2.addWidget(ok)
        v.addLayout(h2)


class FailureLogDialog(QDialog):
    """The failure log file (links that failed and why) as a read-only view, with Re-queue / Open / Clear."""
    requeue = Signal(str)  # the URLs in the log, one per line, to add to the queue

    def __init__(self, parent: QWidget | None, log: faillog.FailureLog):
        super().__init__(parent)
        self.log = log
        self.setWindowTitle("VidGrab: failure log")
        self.setModal(True)
        self.resize(840, 560)
        v = QVBoxLayout(self)
        v.setContentsMargins(24, 20, 24, 20)
        v.setSpacing(12)
        v.addWidget(_title("FAILURE LOG"))
        self.path_lbl = QLabel(str(log.path))
        self.path_lbl.setObjectName("formHint")
        self.path_lbl.setWordWrap(True)
        v.addWidget(self.path_lbl)
        self.text = QPlainTextEdit()
        self.text.setObjectName("log")
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        v.addWidget(self.text, 1)
        h = QHBoxLayout()
        self.b_requeue = QPushButton("Re-queue all")
        self.b_requeue.setToolTip("Add every link in the log to the queue; the file itself is left as it is")
        self.b_requeue.clicked.connect(self._requeue)
        b_open = QPushButton("Open in editor")
        b_open.clicked.connect(self._open)
        b_clear = QPushButton("Clear log")
        b_clear.clicked.connect(self._clear)
        close = QPushButton("Close")
        close.setProperty("primary", True)
        close.clicked.connect(self.accept)
        h.addWidget(self.b_requeue)
        h.addWidget(b_open)
        h.addWidget(b_clear)
        h.addStretch(1)
        h.addWidget(close)
        v.addLayout(h)
        self.reload()

    def reload(self) -> None:
        text = self.log.read()
        n = len(faillog.urls_in(text))
        self.text.setPlainText(text or "No failures logged yet. Links that end as failed or blocked are written here "
                                       "with the time, the status and the reason.")
        self.b_requeue.setText(f"Re-queue all ({n})")
        self.b_requeue.setEnabled(n > 0)

    def _requeue(self) -> None:
        urls = faillog.urls_in(self.log.read())
        if urls:
            self.requeue.emit("\n".join(urls))
            self.accept()

    def _open(self) -> None:
        if self.log.path.is_file():
            os.startfile(str(self.log.path))  # noqa: S606 - the user's own log file

    def _clear(self) -> None:
        self.log.clear()
        self.reload()


# ---- Advanced filters (view-independent; drive the shared model, so they affect both the list and the grid) ----
_STATUSES = [("downloading", "Downloading"), ("queued", "Queued"), ("done", "Done"), ("attention", "Needs attention")]
_DATE_WINDOWS = [("all", "Any time"), ("today", "Today"), ("week", "This week"), ("month", "This month"),
                 ("year", "This year")]
_QUALITY_MINS = [(0, "Any"), (360, "360p+"), (480, "480p+"), (720, "720p+"), (1080, "1080p+"),
                 (1440, "1440p+"), (2160, "2160p+")]


class AdvancedFiltersDialog(QDialog):
    """Favorites, status, date, minimum quality and search - applied once to the shared queue model."""

    def __init__(self, parent: QWidget, model):
        super().__init__(parent)
        self.model = model
        self.setWindowTitle("Filters")
        self.setModal(True)
        self.resize(520, 10)
        v = QVBoxLayout(self)
        v.setContentsMargins(24, 20, 24, 20)
        v.setSpacing(12)
        v.addWidget(_title("FILTERS"))
        hint = QLabel("Applied to both the list and the grid.")
        hint.setObjectName("formHint")
        v.addWidget(hint)
        form = QFormLayout()
        form.setSpacing(10)
        self.fav = QCheckBox("Favorites only")
        self.fav.setChecked(model.fav_only)
        form.addRow("Favorites", self.fav)
        srow = QHBoxLayout()
        self.status_boxes: dict[str, QCheckBox] = {}
        for key, label in _STATUSES:
            cb = QCheckBox(label)
            cb.setChecked(key in model.statuses)
            self.status_boxes[key] = cb
            srow.addWidget(cb)
        srow.addStretch(1)
        sw = QWidget()
        sw.setLayout(srow)
        form.addRow("Status", sw)
        self.date = QComboBox()
        for key, label in _DATE_WINDOWS:
            self.date.addItem(label, key)
        self.date.setCurrentIndex(max(0, self.date.findData(model.date_window)))
        form.addRow("Date added", self.date)
        self.qmin = QComboBox()
        for h, label in _QUALITY_MINS:
            self.qmin.addItem(label, h)
        self.qmin.setCurrentIndex(max(0, self.qmin.findData(model.quality_min)))
        form.addRow("Min quality", self.qmin)
        self.search = QLineEdit(model.query)
        self.search.setPlaceholderText("title, website, status...")
        form.addRow("Search", self.search)
        v.addLayout(form)
        note = QLabel("Status: none or all checked means any status.")
        note.setObjectName("formHint")
        v.addWidget(note)
        row = QHBoxLayout()
        clear = QPushButton("Clear all")
        clear.setProperty("ghost", True)
        clear.setCursor(Qt.CursorShape.PointingHandCursor)
        clear.clicked.connect(self._clear)
        row.addWidget(clear)
        row.addStretch(1)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        apply_btn = QPushButton("Apply")
        apply_btn.setProperty("primary", True)
        apply_btn.setDefault(True)
        apply_btn.clicked.connect(self._apply)
        row.addWidget(cancel)
        row.addWidget(apply_btn)
        v.addLayout(row)

    def _apply(self) -> None:
        checked = {k for k, cb in self.status_boxes.items() if cb.isChecked()}
        statuses = set() if len(checked) in (0, len(self.status_boxes)) else checked
        self.model.set_filters(fav_only=self.fav.isChecked(), statuses=statuses,
                               date_window=self.date.currentData(), quality_min=self.qmin.currentData(),
                               query=self.search.text())
        self.accept()

    def _clear(self) -> None:
        self.model.clear_filters()
        self.accept()
