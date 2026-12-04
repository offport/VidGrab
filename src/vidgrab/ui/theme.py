"""Design tokens (design/tokens.md, binding) as constants, the QSS, fonts and the dark title bar."""
from __future__ import annotations

import ctypes
import sys

from PySide6.QtCore import QEvent, QObject
from PySide6.QtGui import QColor, QFont, QFontDatabase
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QComboBox, QWidget

from ..core.model import DONE, PAUSED, QUEUED, RUNNING  # noqa: F401  (re-exported for the views)
from ..core.status import (BLOCKED_STATUSES, CHIPS, FAILED_STATUSES, NOT_URL, PROBING, RETRYABLE,  # noqa: F401
                           STOPPED, chip_for, is_blocked, is_failed)
from ..ladder import classify as C  # noqa: F401
from . import paths

# ---- colour -------------------------------------------------------------------------------
BG, BLACK, PANEL, PANEL2, LOGBG, CONTROL, BORDER = "#141414", "#000000", "#181818", "#222222", "#0F0F0F", "#2A2A2A", "#333333"
RED, RED_HOVER, RED_PRESS = "#E50914", "#F6121D", "#B20710"
TEXT, TEXT2, TEXT3 = "#FFFFFF", "#B3B3B3", "#8C8C8C"
AMBER, AMBER_BG, AMBER_BD = "#F5A623", "#2A2010", "#6B4A12"
MRED, MRED_BG, MRED_BD = "#E58A84", "#2A1514", "#5A2623"
WORD_PX = 28                       # the wordmark next to the mark in the top bar (the QSS below says the same)
WORD_GAP = 10                      # px between the mark's edge and the V (icons.lockup_pixmap)
WORDMARK = (("VIDGRAB", TEXT),)    # drawn by icons.text_pixmap, tight to the caps
LOGO_BODY_Y = 0.5                  # the wordmark's caps are centred on the mark

# ---- sizes (binding) -----------------------------------------------------------------------
LOGO_PX = 32                 # the mark in the top bar
TOPBAR_H, HERO_H, ROW_H, LOG_W, STATUS_H = 56, 210, 68, 360, 28
HERO_IDLE_H = 150            # the hero collapses to this compact height when idle (its text still clears the top bar)
HERO_TOP = 84                # the hero's text block starts here (below the overlaid top bar) in the full billboard
THUMB_W, THUMB_H = 104, 58
PAD, GAP = 24, 8
MIN_W, MIN_H = 1100, 680
DESIGN_W, DESIGN_H = 1366, 768

# The chip table, the blocked/failed sets and chip_for() live in core/status.py (shared with the web server).
# chip state -> (background, text, border)
CHIP_STYLE: dict[str, tuple[str, str, str]] = {
    "done": (CONTROL, TEXT, "#3A3A3A"),
    "downloading": (RED, TEXT, RED),
    "probing": ("transparent", TEXT, RED),
    "queued": ("transparent", TEXT2, "#444444"),
    "blocked": (AMBER_BG, AMBER, AMBER_BD),
    "failed": (MRED_BG, MRED, MRED_BD),
}

# ---- fonts ---------------------------------------------------------------------------------
DISPLAY, BODY, MONO = "Bebas Neue", "Inter", "Cascadia Mono"


def load_fonts() -> list[str]:
    loaded = []
    for f in sorted(paths.fonts_dir().glob("*.ttf")):
        fid = QFontDatabase.addApplicationFont(str(f))
        if fid >= 0:
            loaded += QFontDatabase.applicationFontFamilies(fid)
    return loaded


def font(family: str = BODY, px: int = 13, weight: int = QFont.Weight.Normal, spacing: float = 0.0) -> QFont:
    f = QFont(family)
    f.setPixelSize(px)
    if family != DISPLAY:  # Bebas Neue has one weight: never set bold on it
        f.setWeight(QFont.Weight(weight))
    if spacing:
        f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
    return f


def display_font(px: int, spacing: float = 1.0) -> QFont:
    return font(DISPLAY, px, spacing=spacing)


def mono_font(px: int = 12) -> QFont:
    f = QFont([MONO, "Consolas"])
    f.setPixelSize(px)
    return f


def qcolor(hexs: str, alpha: int = 255) -> QColor:
    c = QColor(hexs)
    c.setAlpha(alpha)
    return c


# ---- QSS (design/tokens.qss.txt, with the token hexes formatted in) -------------------------------
QSS = """
* {{ font-family: "Inter", "Segoe UI"; font-size: 13px; color: {TEXT}; outline: 0; }}
QMainWindow, QDialog, QWidget#root {{ background: {BG}; }}
QWidget {{ background: transparent; }}
QToolTip {{ background: {PANEL2}; color: {TEXT}; border: 1px solid {BORDER}; padding: 6px 8px; }}

QWidget#topbar {{ background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 rgba(0,0,0,235), stop:1 rgba(20,20,20,0)); }}
QLabel#wordmark {{ font-family: "Bebas Neue"; font-size: 28px; color: {TEXT}; }}
QFrame#sep {{ background: #3A3A3A; min-width: 1px; max-width: 1px; min-height: 22px; max-height: 22px; }}

QPushButton {{ background: {CONTROL}; color: {TEXT}; border: 1px solid {BORDER}; border-radius: 4px;
              padding: 0 14px; min-height: 34px; max-height: 34px; font-weight: 600; }}
QPushButton:hover {{ background: {BORDER}; }}
QPushButton:pressed {{ background: #1F1F1F; }}
QPushButton:focus {{ border: 1px solid {RED}; }}
QPushButton:disabled {{ background: #1C1C1C; color: #666666; border-color: #262626; }}
QPushButton[primary="true"] {{ background: {RED}; border: 1px solid {RED}; }}
QPushButton[primary="true"]:hover {{ background: {RED_HOVER}; }}
QPushButton[primary="true"]:pressed {{ background: {RED_PRESS}; }}
QPushButton[primary="true"]:disabled {{ background: #3A1215; border-color: #3A1215; color: #8A6A6C; }}
QPushButton[ghost="true"] {{ background: transparent; border: 1px solid transparent; color: {TEXT2}; }}
QPushButton[ghost="true"]:hover {{ background: rgba(255,255,255,0.08); color: {TEXT}; }}
QPushButton#gear {{ background: transparent; border: 1px solid transparent; min-width: 34px; max-width: 34px; padding: 0; }}
QPushButton#gear:hover {{ background: rgba(255,255,255,0.10); }}
QPushButton#gear::menu-indicator {{ image: none; width: 0; }}
QPushButton#notes {{ background: transparent; border: 1px solid transparent; min-width: 34px; max-width: 34px; padding: 0; }}
QPushButton#notes:hover {{ background: rgba(255,255,255,0.10); }}
QPushButton#notes[active="true"] {{ background: #2B0A0C; border: 1px solid {RED}; }}
QPushButton#hdrFilter[active="true"] {{ background: #2B0A0C; border: 1px solid {RED}; color: {TEXT}; }}
QToolButton {{ background: transparent; border: 1px solid transparent; border-radius: 4px; padding: 6px; }}
QToolButton:hover {{ background: rgba(255,255,255,0.10); }}
QToolButton:focus {{ border: 1px solid {RED}; }}

QPushButton#folder {{ background: {PANEL2}; border: 1px solid {BORDER}; color: {TEXT2}; text-align: left; min-width: 84px; max-width: 220px; font-weight: 400; }}
QPushButton#folder:hover {{ border-color: #5A5A5A; color: {TEXT}; }}
QPushButton#incog {{ background: transparent; border: 1px solid {BORDER}; border-radius: 12px; min-height: 24px; max-height: 24px; padding: 0 12px;
                    font-size: 11px; font-weight: 700; color: {TEXT3}; }}
QPushButton#incog:hover {{ border-color: #5A5A5A; color: {TEXT2}; }}
QPushButton#incog:checked {{ background: transparent; border: 1px solid {MRED_BD}; color: {TEXT2}; }}
QPushButton#serve {{ background: transparent; border: 1px solid {BORDER}; border-radius: 12px; min-height: 24px; max-height: 24px; padding: 0 12px;
                    font-size: 11px; font-weight: 700; color: {TEXT3}; }}
QPushButton#serve:hover {{ border-color: #5A5A5A; color: {TEXT2}; }}
QPushButton#serve[on="true"] {{ background: #2B0A0C; border: 1px solid {RED}; color: {TEXT}; }}
QPushButton#serve::menu-indicator {{ image: none; width: 0; }}

/* filter chips: the active filters shown under the queue header, removable; width-independent (review) */
QWidget#filterBar {{ background: {BG}; }}
QLabel#filterBarLabel {{ color: {TEXT3}; font-size: 11px; font-weight: 700; }}
QPushButton#filterChip {{ background: {PANEL2}; border: 1px solid {BORDER}; border-radius: 11px; min-height: 22px; max-height: 22px;
                         padding: 0 10px; color: {TEXT}; font-size: 11px; font-weight: 600; }}
QPushButton#filterChip:hover {{ border-color: {RED}; }}
QPushButton#filterClear {{ background: transparent; border: 0; color: {TEXT3}; font-size: 11px; font-weight: 700; padding: 0 6px; }}
QPushButton#filterClear:hover {{ color: {TEXT}; }}
QPushButton#filterbtn {{ background: transparent; border: 1px solid transparent; min-width: 34px; max-width: 34px; padding: 0; }}
QPushButton#filterbtn:hover {{ background: rgba(255,255,255,0.10); }}
QPushButton#filterbtn[active="true"] {{ background: #2B0A0C; border: 1px solid {RED}; }}
QPushButton#filterbtn::menu-indicator {{ image: none; width: 0; }}
QComboBox#quality, QComboBox#sort {{ background: {CONTROL}; border: 1px solid {BORDER}; border-radius: 4px; padding: 0 28px 0 12px; min-height: 32px; max-height: 32px; font-weight: 600; min-width: 92px; }}
QLineEdit#search {{ background: {PANEL2}; border: 1px solid {BORDER}; border-radius: 12px; padding: 0 10px; min-height: 24px; max-height: 24px; color: {TEXT}; selection-background-color: {RED}; }}
QLineEdit#search:focus {{ border: 1px solid {RED}; }}
QPushButton#fav {{ background: {PANEL2}; border: 1px solid {BORDER}; border-radius: 16px; min-height: 32px; max-height: 32px; padding: 0 14px; color: {TEXT2}; font-weight: 700; }}
QPushButton#fav:checked {{ color: {RED}; border: 1px solid {RED}; }}
QComboBox#quality:hover {{ background: {BORDER}; }}
QComboBox#quality::drop-down {{ border: 0; width: 24px; }}
QComboBox#quality::down-arrow {{ image: none; width: 0; height: 0; }}
QComboBox QAbstractItemView {{ background: {PANEL2}; border: 1px solid {BORDER}; selection-background-color: {RED}; outline: 0; padding: 4px; }}

QWidget#hero {{ background: {BLACK}; }}
QLabel#heroKicker {{ color: {TEXT2}; font-size: 11px; font-weight: 700; }}
QLabel#heroTitle  {{ font-family: "Bebas Neue"; font-size: 40px; }}
QLabel#heroMeta   {{ color: {TEXT2}; font-size: 13px; }}
QLabel#heroPct    {{ font-family: "Bebas Neue"; font-size: 30px; }}
QLabel#heroSpeed  {{ font-family: "Bebas Neue"; font-size: 30px; }}
QLabel#heroEta    {{ color: {TEXT2}; font-size: 13px; }}
QProgressBar#heroBar {{ background: {BORDER}; border: 0; border-radius: 4px; max-height: 8px; min-height: 8px; text-align: center; color: transparent; }}
QProgressBar#heroBar::chunk {{ background: {RED}; border-radius: 4px; }}

QTableView#queue {{ background: {BG}; border: 0; selection-background-color: transparent; gridline-color: transparent; }}
QTableView#queue::item {{ border: 0; padding: 0; }}
QTableView#queue::item:selected {{ background: transparent; color: {TEXT}; }}
QHeaderView::section {{ background: {BG}; color: {TEXT3}; border: 0; border-bottom: 1px solid {PANEL2};
                       padding: 6px 12px; font-size: 11px; font-weight: 700; }}

QWidget#logPanel {{ background: #101010; border-left: 1px solid {PANEL2}; }}
QPlainTextEdit#log {{ background: {LOGBG}; border: 1px solid {PANEL2}; border-radius: 4px; padding: 8px;
                     font-family: "Cascadia Mono", "Consolas"; font-size: 12px; color: {TEXT2};
                     selection-background-color: {RED}; }}
QLabel#panelTitle {{ color: {TEXT3}; font-size: 11px; font-weight: 700; }}
QLabel#panelSub {{ color: {TEXT2}; font-size: 12px; }}

QStatusBar {{ background: {LOGBG}; border-top: 1px solid {PANEL2}; color: {TEXT2}; font-size: 12px; min-height: 28px; max-height: 28px; }}
QStatusBar::item {{ border: 0; }}
QLabel#sbCounts {{ color: {TEXT2}; font-size: 12px; }}
QPushButton#folderLink {{ background: transparent; border: 0; color: {TEXT2}; min-height: 20px; max-height: 20px; padding: 0 6px; text-align: left; font-weight: 400; font-size: 12px; }}
QPushButton#folderLink:hover {{ color: {TEXT}; text-decoration: underline; }}

QLineEdit, QPlainTextEdit, QComboBox, QSpinBox {{ background: {PANEL2}; border: 1px solid {BORDER}; border-radius: 4px; padding: 6px 8px; selection-background-color: {RED}; }}
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus {{ border: 1px solid {RED}; }}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled, QCheckBox:disabled {{ color: #666666; }}
QSpinBox::up-button, QSpinBox::down-button {{ width: 16px; border: 0; background: {CONTROL}; }}
QCheckBox {{ spacing: 8px; }}
QCheckBox::indicator {{ width: 16px; height: 16px; border: 1px solid {BORDER}; border-radius: 3px; background: {PANEL2}; }}
QCheckBox::indicator:checked {{ background: {RED}; border-color: {RED}; }}
QCheckBox::indicator:disabled {{ border-color: #2A2A2A; background: #1C1C1C; }}
QRadioButton {{ spacing: 8px; }}
QRadioButton::indicator {{ width: 16px; height: 16px; border: 1px solid {BORDER}; border-radius: 8px; background: {PANEL2}; }}
QRadioButton::indicator:checked {{ background: {RED}; border: 4px solid {PANEL2}; outline: 0; }}
QRadioButton::indicator:disabled {{ border-color: #2A2A2A; background: #1C1C1C; }}
QRadioButton:disabled {{ color: #666666; }}
QLabel#formHint {{ color: {TEXT3}; font-size: 11px; }}
QLabel#dlgTitle {{ font-family: "Bebas Neue"; font-size: 26px; }}
QLabel#pageTitle {{ font-family: "Bebas Neue"; font-size: 22px; }}
QLabel#sectionHead {{ color: {TEXT2}; font-size: 11px; font-weight: 700; }}
/* the Settings dialog's section list and the Serve window's status card */
QListWidget#settingsNav {{ background: {LOGBG}; border: 0; border-right: 1px solid {PANEL2}; outline: 0; padding: 8px 0; font-size: 13px; font-weight: 600; color: {TEXT2}; }}
QListWidget#settingsNav::item {{ padding: 9px 16px 9px 14px; border-left: 3px solid transparent; }}
QListWidget#settingsNav::item:hover {{ color: {TEXT}; background: rgba(255,255,255,0.05); }}
QListWidget#settingsNav::item:selected {{ color: {TEXT}; background: #1E1E1E; border-left: 3px solid {RED}; }}
QFrame#serveCard {{ background: {LOGBG}; border: 1px solid {PANEL2}; border-radius: 8px; }}
QListWidget#castList {{ background: {LOGBG}; border: 1px solid {PANEL2}; border-radius: 6px; outline: 0; padding: 4px; font-size: 13px; color: {TEXT2}; }}
QListWidget#castList::item {{ padding: 9px 12px; border-radius: 4px; border-left: 3px solid transparent; }}
QListWidget#castList::item:hover {{ color: {TEXT}; background: rgba(255,255,255,0.05); }}
QListWidget#castList::item:selected {{ color: {TEXT}; background: #1E1E1E; border-left: 3px solid {RED}; }}
QFrame#serveCard[on="true"] {{ border: 1px solid {MRED_BD}; }}
QLabel#serveState {{ font-family: "Bebas Neue"; font-size: 22px; color: {TEXT3}; }}
QLabel#serveState[on="true"] {{ color: {RED}; }}
QLabel#serveLink {{ font-size: 14px; font-weight: 600; color: {TEXT}; }}
QLabel#serveMeta {{ color: {TEXT2}; font-size: 12px; }}
QLabel#serveQr {{ background: {TEXT}; border-radius: 6px; }}
QLabel#serveQrEmpty {{ background: {PANEL2}; border: 1px dashed {BORDER}; border-radius: 6px; color: {TEXT3}; font-size: 11px; }}
QLabel#mono {{ font-family: "Cascadia Mono", "Consolas"; font-size: 11px; color: {TEXT3}; }}
QMenu {{ background: {PANEL2}; border: 1px solid {BORDER}; padding: 4px; }}
QMenu::item {{ padding: 6px 24px 6px 12px; border-radius: 3px; }}
QMenu::item:selected {{ background: {RED}; }}
QMenu::item:disabled {{ color: #666666; }}
QMenu::separator {{ height: 1px; background: {BORDER}; margin: 4px 6px; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: #3A3A3A; border-radius: 5px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: #5A5A5A; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0; }}
QScrollBar::handle:horizontal {{ background: #3A3A3A; border-radius: 5px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line, QScrollBar::add-page, QScrollBar::sub-page {{ background: none; height: 0; width: 0; }}
QSplitter::handle {{ background: {PANEL2}; width: 1px; }}
QProgressBar#dlgBar {{ background: {BORDER}; border: 0; border-radius: 4px; max-height: 8px; min-height: 8px; text-align: center; color: transparent; }}
QProgressBar#dlgBar::chunk {{ background: {RED}; border-radius: 4px; }}
QLabel#toast {{ background: {PANEL2}; border: 1px solid {BORDER}; border-left: 3px solid {RED}; border-radius: 4px; padding: 10px 14px; font-size: 13px; }}

/* player */
QDialog#player {{ background: {BLACK}; }}
QLabel#playerTitle {{ font-family: "Bebas Neue"; font-size: 26px; color: {TEXT}; }}
QWidget#playerBar {{ background: rgba(0,0,0,200); }}
QSlider#seek::groove:horizontal {{ background: #3A3A3A; height: 4px; border-radius: 2px; }}
QSlider#seek::sub-page:horizontal {{ background: {RED}; height: 4px; border-radius: 2px; }}
QSlider#seek::handle:horizontal {{ background: {RED}; width: 14px; height: 14px; margin: -5px 0; border-radius: 7px; }}
QSlider#vol::groove:horizontal {{ background: #3A3A3A; height: 4px; border-radius: 2px; }}
QSlider#vol::sub-page:horizontal {{ background: {TEXT2}; height: 4px; border-radius: 2px; }}
QSlider#vol::handle:horizontal {{ background: {TEXT}; width: 10px; height: 10px; margin: -3px 0; border-radius: 5px; }}
QLabel#playerTime {{ color: {TEXT2}; font-size: 12px; }}
QLabel#playerMsg {{ color: {TEXT}; font-size: 15px; background: rgba(20,20,20,230); border: 1px solid {BORDER}; border-radius: 4px; padding: 16px 20px; }}
QPushButton#playerBtn {{ background: transparent; border: 1px solid transparent; min-width: 34px; max-width: 34px; padding: 0; }}
QPushButton#playerBtn:hover {{ background: rgba(255,255,255,0.12); }}
QFrame#scrubPreview {{ background: rgba(20,20,20,235); border: 1px solid {BORDER}; border-radius: 6px; }}
QLabel#scrubThumb {{ background: {BLACK}; border-radius: 3px; }}
QFrame#hoverPreview {{ background: rgba(10,10,10,245); border: 1px solid {BORDER}; border-radius: 6px; }}
QLabel#hoverThumb {{ background: {BLACK}; border-radius: 3px; }}
""".format(**{k: v for k, v in globals().items() if isinstance(v, str) and k.isupper()})


class WheelGuard(QObject):
    """The mouse wheel over a spin box or combo box no longer changes its value (it used to, while scrolling a
    settings page): the event is left for whatever scrolls. Arrow keys, typing and the +/- buttons still work."""

    def eventFilter(self, obj, ev) -> bool:
        if ev.type() == QEvent.Type.Wheel and isinstance(obj, (QAbstractSpinBox, QComboBox)):
            ev.ignore()
            return True
        return False


def apply(app: QApplication) -> None:
    load_fonts()
    app.setStyleSheet(QSS)
    app.setFont(font(BODY, 13))
    if getattr(app, "_wheel_guard", None) is None:
        app._wheel_guard = WheelGuard(app)
        app.installEventFilter(app._wheel_guard)


def dark_title_bar(widget: QWidget) -> None:
    """Windows 10/11: ask DWM for a dark caption (DWMWA_USE_IMMERSIVE_DARK_MODE = 20, 19 on old builds)."""
    if sys.platform != "win32":
        return
    try:
        hwnd = int(widget.winId())
        dwm = ctypes.windll.dwmapi
        val = ctypes.c_int(1)
        for attr in (20, 19):
            if dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(val), ctypes.sizeof(val)) == 0:
                break
    except Exception:
        pass


def repolish(w: QWidget) -> None:
    w.style().unpolish(w)
    w.style().polish(w)
