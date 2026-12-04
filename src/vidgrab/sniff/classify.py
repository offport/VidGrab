"""Detect CAPTCHA / Cloudflare / login walls and HTTP blockers in a fetched page.

Detection only: VidGrab never solves challenges and never bypasses a login wall.
Hard walls are checked before parsing (the page is not what we asked for). Soft walls
(login form, "removed", geo text) are only consulted when no candidate was found, because
a normal video page may well have a login button or a comment-form CAPTCHA.
"""
from __future__ import annotations

import re

from ..ladder import classify as C
from ..ladder.classify import Blocker

_CF = re.compile(r"<title>\s*just a moment|cf-chl|cf_chl|challenge-platform|cf-browser-verification|"
                 r"attention required!?\s*\|\s*cloudflare|/cdn-cgi/challenge|cf-turnstile", re.I)
_CAPTCHA_MARKUP = re.compile(r"g-recaptcha|recaptcha/api\.js|recaptcha/enterprise|h-captcha|hcaptcha\.com|"
                             r"challenges\.cloudflare\.com/turnstile|captcha-delivery\.com|datadome|perimeterx|"
                             r"arkoselabs|funcaptcha|\bcaptcha\b", re.I)
_CAPTCHA_TEXT = re.compile(r"verify (that )?you(?: are|'re|’re|r)?(?: a)? human|are you a (human|robot)|not a robot|"
                           r"unusual traffic|security check|prove you(’|')?re human|complete the captcha|"
                           r"press and hold|checking your browser|enable javascript and cookies to continue|"
                           r"access denied.{0,60}bot", re.I)
_LOGIN_TEXT = re.compile(r"(log ?in|sign ?in) to (view|watch|continue|see)|login (is )?required|members[- ]only|"
                         r"subscribe to (watch|view|continue)|for subscribers only|"
                         r"this (content|video) is (for|available to|only for) (subscribers|members)|"
                         r"confirm your age|age[- ]verification|you must be (18|21)|premium (content|members)", re.I)
_GEO_TEXT = re.compile(r"not available in your (country|region|location)|unavailable in your (country|region)|"
                       r"blocked in your country|geo-?(blocked|restricted)", re.I)
_GONE_TEXT = re.compile(r"video (was|has been|is) (removed|deleted|taken down)|video not found|"
                        r"video (is )?(no longer|not) available|this video (does not|doesn't) exist|"
                        r"content (has been )?removed", re.I)
_LIVE_TEXT = re.compile(r"premieres? (in|on)|live stream (will|has not)|stream (starts|begins) (in|at)|"
                        r"upcoming (live|stream)", re.I)
_TAGS = re.compile(r"<script\b.*?</script>|<style\b.*?</style>|<[^>]+>", re.S | re.I)
_LOGIN_TITLE = re.compile(r"\b(log ?in|sign ?in|anmelden|connexion|iniciar sesi.n|accedi)\b", re.I)


def visible_text(html: str, limit: int = 300_000) -> str:
    return re.sub(r"\s+", " ", _TAGS.sub(" ", html[:limit])).strip()


def reason_for(status: str) -> str:
    return next((r for s, _, r in C._RULES if s == status), status)


def detect_hard_wall(html: str, status: int) -> Blocker | None:
    """Cloudflare / CAPTCHA pages and blocking HTTP statuses. None = looks like a normal page."""
    text = visible_text(html)
    if _CF.search(html):
        return Blocker(C.CLOUDFLARE, reason_for(C.CLOUDFLARE))
    if _CAPTCHA_MARKUP.search(html) and (_CAPTCHA_TEXT.search(text) or len(text) < 1500):
        return Blocker(C.CAPTCHA, reason_for(C.CAPTCHA))
    if _CAPTCHA_TEXT.search(text) and len(text) < 3000:
        return Blocker(C.CAPTCHA, reason_for(C.CAPTCHA))
    if status in (401, 403, 404, 410, 429, 451):
        b = C.classify("", http_status=status)
        return Blocker(b.status, f"{b.reason} (HTTP {status})")
    if status >= 500:
        return Blocker(C.FAILED, f"Failed: the page returned HTTP {status}.")
    return None


def detect_soft_wall(html: str, title: str = "", has_login_form: bool = False) -> Blocker | None:
    """Walls that only count when the page yielded no media candidate."""
    text = visible_text(html)
    if has_login_form and _LOGIN_TITLE.search(title or ""):
        return Blocker(C.PAYWALL, reason_for(C.PAYWALL) + " (login form)")
    for rx, status, note in ((_LOGIN_TEXT, C.PAYWALL, ""), (_GEO_TEXT, C.GEO, ""),
                             (_LIVE_TEXT, C.NOT_YET, ""), (_GONE_TEXT, C.GONE, "")):
        m = rx.search(text)
        if m:
            return Blocker(status, f"{reason_for(status)} (page says: \"{m.group(0)[:60]}\")")
    return None
