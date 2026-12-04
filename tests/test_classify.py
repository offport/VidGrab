import pytest

from vidgrab.ladder import classify as C


@pytest.mark.parametrize("text,status", [
    ("ERROR: [youtube] x: Sign in to confirm you're not a bot. Use --cookies", C.CAPTCHA),
    ('<div class="g-recaptcha" data-sitekey="k"></div>', C.CAPTCHA),
    ("<title>Just a moment...</title><script src='/cdn-cgi/challenge-platform/h/b'>", C.CLOUDFLARE),
    ("ERROR: Unable to download webpage: HTTP Error 429: Too Many Requests", C.RATE_LIMITED),
    ("ERROR: [x] 1: The uploader has not made this video available in your country", C.GEO),
    ("ERROR: [youtube] x: Video unavailable. This video has been removed by the uploader", C.GONE),
    ("ERROR: Unable to download webpage: HTTP Error 404: Not Found", C.GONE),
    ("ERROR: [youtube] BaW_jenozKc: This video is unavailable", C.GONE),
    ("ERROR: [x] 1: This video is DRM protected", C.DRM),
    ("ERROR: [youtube] x: Premieres in 3 hours", C.NOT_YET),
    ("ERROR: Unable to download webpage: HTTP Error 403: Forbidden", C.PAYWALL),
    ("ERROR: Unsupported URL: https://example.com/", C.NO_VIDEO),
    ("ERROR: something odd happened", C.FAILED),
])
def test_classify(text, status):
    b = C.classify(text)
    assert b.status == status and b.reason


def test_status_codes_timeout_and_last_line():
    assert C.classify("", http_status=429).status == C.RATE_LIMITED
    assert C.classify("", http_status=410).status == C.GONE
    assert C.classify("whatever", timed_out=True).status == C.TIMEOUT
    assert C.classify("[info] x\nERROR: boom here\n[debug] y").reason == "Failed: boom here"


def test_pick_final_prefers_terminal():
    bs = [C.classify("ERROR: Unsupported URL: x"), C.classify("This video is DRM protected")]
    assert C.pick_final(bs).status == C.DRM
