import base64
from urllib.parse import quote

from vidgrab.core.urls import normalise, parse_list, unwrap_offline

T = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"


def test_google_url_q():
    u, steps = unwrap_offline(f"https://www.google.com/url?sa=t&q={quote(T, safe='')}&usg=x")
    assert u == T and steps


def test_google_url_param_and_goto():
    assert unwrap_offline(f"https://www.google.co.uk/url?url={quote(T, safe='')}")[0] == T
    assert unwrap_offline(f"https://news.example.com/goto?url={quote(T, safe='')}")[0] == T


def test_double_encoded_and_base64():
    twice = quote(quote(T, safe=""), safe="")
    assert unwrap_offline(f"https://example.com/redirect?to={twice}")[0] == T
    b64 = base64.urlsafe_b64encode(T.encode()).decode().rstrip("=")
    assert unwrap_offline(f"https://example.com/out?u={b64}")[0] == T


def test_nested_wrappers():
    inner = f"https://l.facebook.com/l.php?u={quote(T, safe='')}"
    mid = f"https://www.youtube.com/redirect?q={quote(inner, safe='')}"
    outer = f"https://www.google.com/url?q={quote(mid, safe='')}"
    u, steps = unwrap_offline(outer)
    assert u == T and len(steps) == 3


def test_normalise_strips_tracking():
    n = normalise("HTTPS://WWW.Example.com:443/v?id=7&utm_source=x&fbclid=y&si=z#t=3")
    assert n == "https://www.example.com/v?id=7"


def test_parse_list_dedup_comments_and_non_urls():
    text = f"""
    # a comment
    {T}&utm_campaign=a
    https://www.google.com/url?q={quote(T, safe='')}
    not a url at all
    vimeo.com/76979871
    """
    items, dups, ignored = parse_list(text, network=False)
    assert dups == 1 and ignored == 0  # keep_invalid default: the non-URL line is kept and flagged
    assert [i.valid for i in items] == [True, False, True]
    assert items[0].url == T and items[1].note == "Not a URL"
    assert items[2].url == "https://vimeo.com/76979871"
    assert items[0].original_url.endswith("utm_campaign=a")
    # the GUI mode drops non-URL lines and counts them instead of adding a flagged row
    kept, d2, ig2 = parse_list(text, network=False, keep_invalid=False)
    assert ig2 == 1 and all(i.valid for i in kept) and len(kept) == 2


GOOGLE_STUB = """<html lang="en-CA"> <head> <meta content="origin" name="referrer">  <script nonce="x">window.google = {};
(function(){var redirectUrl='https://video.example/watch/8831595';google.navigateTo(parent,window,redirectUrl);})();</script>
<noscript> <meta content="0;url=https://video.example/watch/8831595" http-equiv="refresh"> </noscript> </head>  </html>"""


def test_google_token_link_stub_is_followed():
    """Google's /url links with an opaque url=CAES... token cannot be unwrapped offline; the page Google serves is a
    200 stub whose meta refresh has content= BEFORE http-equiv and whose JS sets redirectUrl. Both must be read, or
    yt-dlp gets the google.com link, falls back to its generic extractor on the redirected page and saves the
    144p preview under a google.com folder (seen with a video that exists at 1080p)."""
    from vidgrab.core.urls import _next_from_html
    target = "https://video.example/watch/8831595"
    assert _next_from_html("https://www.google.com/url?url=CAESdw", GOOGLE_STUB) == target
    noscript_only = GOOGLE_STUB.split("<noscript>")[1]
    assert _next_from_html("https://www.google.com/url?url=CAESdw", "<html>" + noscript_only) == target
    js_only = GOOGLE_STUB.split("<noscript>")[0] + "</head></html>"
    assert _next_from_html("https://www.google.com/url?url=CAESdw", js_only) == target
    quoted = """<meta http-equiv="refresh" content="0; URL='/next/page'">"""
    assert _next_from_html("https://a.example/x", quoted) == "https://a.example/next/page"
