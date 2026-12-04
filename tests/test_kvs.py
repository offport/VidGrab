"""KVS (Kernel Video Sharing) descramble: detection, the license-code URL restore, and candidate ranking.

Fixtures are synthetic (example.test); they exercise the algorithm, not any real site.
"""
from vidgrab.sniff import kvs, rank
from vidgrab.sniff import candidates as CD

LICENSE = "$7305421368901234"
SCRAMBLED = ("function/0/https://cdn.example.test/get_file/1/"
             "0123456789abcdef0123456789abcdef7777/720/clip.mp4")
EXPECTED = ("https://cdn.example.test/get_file/1/"
            "b8fd417534a0065fa2cebd63e81c29797777/720/clip.mp4")

PAGE = f"""<!doctype html><html><head><title>Sample</title></head><body>
<script>
var kt_player = new KtPlayer({{
  video_id: '42',
  license_code: '{LICENSE}',
  video_url: '{SCRAMBLED}',
  video_url_text: '720p',
  rnd: '123'
}});
</script>
<video><source src="https://www.example.test/videos/preview/clip-preview.mp4" type="video/mp4"></video>
</body></html>"""


def test_detect_requires_both_markers():
    assert kvs.detect(PAGE) is True
    assert kvs.detect("<html>kt_player but no license</html>") is False
    assert kvs.detect("license_code='$1' but no player") is False
    assert kvs.detect("") is False


def test_real_url_golden_and_passthrough():
    # scrambled -> restored (deterministic license-code permutation of the 32-char hash, tail preserved)
    assert kvs.real_url(SCRAMBLED, LICENSE) == EXPECTED
    # an already-plain URL is returned unchanged
    plain = "https://cdn.example.test/plain/clip.mp4"
    assert kvs.real_url(plain, LICENSE) == plain


def test_candidates_resolve_and_outrank_the_decoy():
    kv = kvs.candidates(PAGE, "https://www.example.test/videos/42/sample/")
    assert [c.url for c in kv] == [EXPECTED]
    assert kv[0].kind == "mp4" and kv[0].height == 720 and kv[0].sources == {"kvs"}

    page = CD.parse(PAGE, "https://www.example.test/videos/42/sample/")
    ranked = rank.rank(kv + page.candidates, page, 30)
    assert ranked[0].sources == {"kvs"}          # the resolved stream beats the preview decoy
    assert ranked[0].url == EXPECTED


def test_short_license_is_skipped_not_fatal():
    # a too-short license yields a <32 token; candidates() must swallow the IndexError, not raise
    bad = PAGE.replace(LICENSE, "$123")
    assert kvs.detect(bad) is True
    assert kvs.candidates(bad, "https://www.example.test/videos/42/sample/") == []
