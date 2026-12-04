"""Status chips and grid sections, shared by the desktop views (ui/theme, ui/grid) and the web server (serve/).

Qt-free on purpose: the server builds the same chip (text, colour state, icon) for a phone that the grid paints.
"""
from __future__ import annotations

from .model import DONE, PAUSED, QUEUED, RUNNING
from ..ladder import classify as C

PROBING, STOPPED, NOT_URL = "Probing", "Stopped", "Not a URL"

# status -> (chip text, chip state, icon)
CHIPS: dict[str, tuple[str, str, str]] = {
    DONE: ("DONE", "done", "check"),
    C.ALREADY: ("ALREADY SAVED", "done", "check"),
    RUNNING: ("DOWNLOADING", "downloading", "down"),
    PROBING: ("PROBING", "probing", "search"),
    QUEUED: ("QUEUED", "queued", "clock"),
    STOPPED: ("STOPPED", "queued", "stop"),
    PAUSED: ("PAUSED", "queued", "pause"),
    C.CAPTCHA: ("BLOCKED: CAPTCHA", "blocked", "shield"),
    C.CLOUDFLARE: ("BLOCKED: CLOUDFLARE", "blocked", "shield"),
    C.DRM: ("DRM", "blocked", "lock"),
    C.PAYWALL: ("PAYWALL", "blocked", "key"),
    C.LOGIN_REDDIT: ("LOGIN (REDDIT)", "blocked", "key"),
    C.BLOCKED_REDDIT: ("BLOCKED (REDDIT)", "blocked", "shield"),
    C.GEO: ("GEO-BLOCKED", "blocked", "globe"),
    C.RATE_LIMITED: ("RATE-LIMITED", "blocked", "clock"),
    C.NOT_YET: ("NOT YET", "blocked", "clock"),
    C.GONE: ("GONE", "failed", "xc"),
    C.NO_VIDEO: ("NO VIDEO", "failed", "alert"),
    C.TIMEOUT: ("TIMEOUT", "failed", "alert"),
    C.FAILED: ("FAILED", "failed", "alert"),
    NOT_URL: ("NOT A URL", "failed", "alert"),
}
BLOCKED_STATUSES = {C.CAPTCHA, C.CLOUDFLARE, C.PAYWALL, C.LOGIN_REDDIT, C.BLOCKED_REDDIT, C.GEO, C.RATE_LIMITED, C.NOT_YET}
FAILED_STATUSES = {C.GONE, C.NO_VIDEO, C.TIMEOUT, C.FAILED, NOT_URL}
RETRYABLE = FAILED_STATUSES | BLOCKED_STATUSES | {STOPPED}
SECTIONS = ("Downloading", "Queued", "Done", "Needs attention")   # the grid's groups, in this order


def chip_for(item) -> tuple[str, str, str]:
    st = item.status
    if st == RUNNING and (item.percent or 0) <= 0 and not item.speed:
        st = PROBING
    return CHIPS.get(st, (st.upper()[:22], "failed", "alert"))


def is_blocked(status: str) -> bool:
    return status in BLOCKED_STATUSES


def is_failed(status: str) -> bool:
    return status in FAILED_STATUSES


def section_of(it) -> str:
    if it.status == RUNNING or it.status == PROBING:
        return "Downloading"
    if it.status in (QUEUED, PAUSED, STOPPED):
        return "Queued"
    if it.status in (DONE, "Already downloaded"):
        return "Done"
    return "Needs attention"
