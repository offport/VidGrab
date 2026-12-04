"""Turn tool output / HTTP status into a clear blocker status with a plain-English reason.

Detection only: VidGrab never solves CAPTCHAs and never circumvents DRM.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

DONE = "Done"
CAPTCHA = "Blocked: CAPTCHA"
CLOUDFLARE = "Blocked: Cloudflare"
RATE_LIMITED = "Rate-limited"
GEO = "Geo-blocked"
PAYWALL = "Paywall/Login"
GONE = "Gone"
NOT_YET = "Not available yet"
DRM = "DRM: intentionally unsupported"
TIMEOUT = "Timeout"
NO_VIDEO = "No video found"
FAILED = "Failed"
LOGIN_REDDIT = "Login required (Reddit)"   # private / quarantined / login-only post; cookies (step 2) may help
BLOCKED_REDDIT = "Blocked (Reddit)"        # Reddit's "blocked by network security" page for this network/client
ALREADY = "Already downloaded"             # the video is already in the output folder; it was not fetched again

# Blockers where another ladder step cannot help (ALREADY is a success-like stop: the video is already here).
TERMINAL = {CAPTCHA, CLOUDFLARE, GEO, GONE, NOT_YET, DRM, BLOCKED_REDDIT, ALREADY}


@dataclass(frozen=True)
class Blocker:
    status: str
    reason: str


_RULES: list[tuple[str, re.Pattern, str]] = [
    (DRM, re.compile(r"\bdrm\b|widevine|playready|sample-aes|fairplay|pssh", re.I),
     "The video is DRM-protected. VidGrab intentionally does not bypass DRM."),
    (CLOUDFLARE, re.compile(r"just a moment\.\.\.|cf-chl|cf_chl|challenge-platform|attention required.{0,40}cloudflare|cloudflare.{0,80}(challenge|anti-bot)", re.I),
     "Cloudflare bot check blocked the page. VidGrab does not solve challenges; open it in a browser or try cookies."),
    (CAPTCHA, re.compile(r"captcha|g-recaptcha|h-captcha|cf-turnstile|turnstile|verify (that )?you are (a )?human|not a bot|unusual traffic", re.I),
     "The site asked for a CAPTCHA / bot check. VidGrab never solves CAPTCHAs; try again later or with browser cookies."),
    (RATE_LIMITED, re.compile(r"\b429\b|too many requests|rate[- ]limit", re.I),
     "The site is rate-limiting requests (HTTP 429). Try again later or lower concurrency."),
    (GEO, re.compile(r"available in your (country|region|location)|geo[- ]?(restrict|block)|blocked in your country|from your location", re.I),
     "The video is geo-blocked in your region. A proxy (Settings) may help."),
    (NOT_YET, re.compile(r"premieres? in|is live\b|live event will begin|this live stream|upcoming|is_upcoming|scheduled to start|not started yet", re.I),
     "The video is a live stream or premiere that is not downloadable yet."),
    (GONE, re.compile(r"http error 40[4]|http error 410|\b(404|410)\b.{0,20}not found|video (is )?unavailable|has been removed|no longer available|does not exist|account (has been )?terminated|been deleted", re.I),
     "The video is gone (removed, deleted or 404/410)."),
    (PAYWALL, re.compile(r"http error 40[13]|\b40[13]\b.{0,20}(forbidden|unauthorized)|sign in|log ?in (is )?required|login required|members[- ]only|subscri(ber|ption)|private video|requires (payment|purchase)|confirm your age|age[- ]restricted|paywall|premium", re.I),
     "Paywall or login required. Set a cookies source (Settings) and retry."),
    (NO_VIDEO, re.compile(r"unsupported url|no video formats found|no video could be found|no media found|unable to extract", re.I),
     "No downloadable video was found on this page."),
]


_HTTP_GONE = re.compile(r"HTTP Error 40[4]|HTTP Error 410|\b(?:404|410)\b.{0,20}not found", re.I)


def http_gone(output: str) -> bool:
    """True when a Gone verdict came from an HTTP 404/410 answer rather than from a 'video unavailable' text marker."""
    return bool(_HTTP_GONE.search(output or ""))


def last_error_line(text: str) -> str:
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    for l in reversed(lines):
        if l.startswith("ERROR:"):
            return l[6:].strip()
    return lines[-1] if lines else ""


def classify(text: str = "", http_status: int | None = None, timed_out: bool = False) -> Blocker:
    if timed_out:
        return Blocker(TIMEOUT, "The step took longer than its timeout and was stopped.")
    status_map = {429: RATE_LIMITED, 404: GONE, 410: GONE, 401: PAYWALL, 403: PAYWALL, 451: GEO}
    # Body markers beat a bare status code (Cloudflare challenges come back as 403/503).
    for status, rx, reason in _RULES:
        if rx.search(text or ""):
            if status == PAYWALL and http_status in (404, 410, 429):
                break
            return Blocker(status, reason)
    if http_status in status_map:
        st = status_map[http_status]
        reason = next(r for s, _, r in _RULES if s == st)
        return Blocker(st, reason)
    err = last_error_line(text)
    return Blocker(FAILED, f"Failed: {err}" if err else "Failed with no error output.")


def pick_final(blockers: list[Blocker]) -> Blocker:
    """Choose the most informative blocker across ladder steps."""
    if not blockers:
        return Blocker(NO_VIDEO, "No downloadable video was found on this page.")
    for b in blockers:
        if b.status in TERMINAL:
            return b
    for pref in (LOGIN_REDDIT, PAYWALL, RATE_LIMITED, TIMEOUT, FAILED, NO_VIDEO):
        for b in reversed(blockers):  # the latest step (the sniff) has the most informative reason
            if b.status == pref:
                return b
    return blockers[-1]
