"""Deep mode: a headless-browser capture of the media a page's JavaScript loads.

Some sites build their player entirely in JavaScript, so the real media URL never appears in the page
HTML (and yt-dlp cannot extract it). This module runs the page in an off-screen QtWebEngine (Chromium),
lets its scripts run, nudges the player into starting, and records the media requests the browser makes
(.mp4 / .m3u8 / KVS get_file). It prints the captured URLs as JSON on stdout.

It runs in its own process (``VidGrab.exe --deep-capture <url>`` when frozen, else
``python -m vidgrab --deep-capture <url>``), so the GUI never loads QtWebEngine unless Deep mode is used,
and a browser crash cannot take the app down. The profile is off-the-record: nothing is written to disk.

VidGrab never solves a CAPTCHA, defeats bot-detection or bypasses DRM here; it only observes the media a
normal page load fetches. Sites that refuse to start their player under automation are simply not captured.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from urllib.parse import urlsplit

_MEDIA = re.compile(r"\.mp4|\.m3u8|/get_file/", re.I)
# Short/decoy media the page auto-loads (hover previews, trailers, "shorts", ad bumpers) - never the full video.
_PREVIEW = re.compile(r"preview|teaser|trailer|sample|bumper|promo|\bshorts?\b", re.I)
_DEFAULT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

_PLAY_JS = r"""
(function () {
  var n = 0;
  document.querySelectorAll('video').forEach(function (v) {
    try { v.muted = true; var p = v.play(); if (p && p.catch) p.catch(function () {}); n++; } catch (e) {}
  });
  var sel = '[class*="play" i],[id*="play" i],.vjs-big-play-button,.fp-ui,#kt_player,.play-button,.kt-controls,video';
  document.querySelectorAll(sel).forEach(function (el) { try { el.click(); n++; } catch (e) {} });
  return n;
})();
"""


def _registered(host: str | None) -> str:
    labels = (host or "").lower().split(".")
    return ".".join(labels[-2:]) if len(labels) >= 2 else (host or "")


def run_capture(url: str, timeout_s: float = 45.0, ua: str = _DEFAULT_UA, proxy: str = "") -> list[str]:
    """Load the page off-screen, start the player, and return the media URLs the browser requested (deduped)."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    os.environ.setdefault(
        "QTWEBENGINE_CHROMIUM_FLAGS",
        "--disable-gpu --no-sandbox --autoplay-policy=no-user-gesture-required "
        "--disable-features=WebRtcHideLocalIpsWithMdns",
    )
    from PySide6.QtCore import QPoint, Qt, QTimer, QUrl
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from PySide6.QtWebEngineCore import (QWebEngineProfile, QWebEngineSettings,
                                         QWebEngineUrlRequestInterceptor)
    from PySide6.QtWebEngineWidgets import QWebEngineView

    page_reg = _registered(urlsplit(url).hostname)
    hits: list[str] = []

    class Interceptor(QWebEngineUrlRequestInterceptor):
        def interceptRequest(self, info) -> None:  # noqa: N802 (Qt signature)
            u = info.requestUrl().toString()
            if _MEDIA.search(u) and u not in hits:
                hits.append(u)

    app = QApplication.instance() or QApplication(sys.argv[:1])
    if proxy:   # the Proxy setting: the whole browser goes out through it
        from PySide6.QtNetwork import QNetworkProxy
        pu = urlsplit(proxy)
        kind = (QNetworkProxy.ProxyType.Socks5Proxy if pu.scheme.lower().startswith("socks")
                else QNetworkProxy.ProxyType.HttpProxy)
        QNetworkProxy.setApplicationProxy(QNetworkProxy(kind, pu.hostname or "127.0.0.1", pu.port or 8080,
                                                        pu.username or "", pu.password or ""))
    profile = QWebEngineProfile()  # unnamed = off-the-record: no cache/cookies persisted to disk
    profile.setHttpUserAgent(ua)
    interceptor = Interceptor()
    profile.setUrlRequestInterceptor(interceptor)

    view = QWebEngineView()
    page = view.page().__class__(profile, view)
    view.setPage(page)
    page.settings().setAttribute(QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture, False)
    view.resize(1280, 720)
    view.show()

    def good_hit() -> bool:
        # a same-site, non-preview media request is almost certainly the real player stream (requiring same-site
        # avoids quitting early on a cross-domain ad/decoy, which are common on these pages)
        return any(_registered(urlsplit(h).hostname) == page_reg and not _PREVIEW.search(h) for h in hits)

    def nudge() -> None:
        page.runJavaScript(_PLAY_JS)
        fp = view.focusProxy()
        if fp is not None:
            # click a grid across the viewport: the real player is often an embed whose play button we can't
            # reach from the page's JavaScript, but a real click at its coordinates starts it.
            for x, y in ((640, 360), (640, 260), (640, 460), (420, 360), (860, 360), (640, 540), (960, 300), (320, 300)):
                QTest.mouseClick(fp, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(x, y))

    def on_loaded(ok: bool) -> None:
        if not ok:
            return
        for delay in (1500, 4000, 8000, 14000, 22000):
            QTimer.singleShot(delay, nudge)

    # once a real stream shows up, give it a moment to settle, then stop early
    def poll() -> None:
        if good_hit():
            QTimer.singleShot(2500, app.quit)
        else:
            QTimer.singleShot(1000, poll)

    page.loadFinished.connect(on_loaded)
    page.load(QUrl(url))
    QTimer.singleShot(1500, poll)
    QTimer.singleShot(int(timeout_s * 1000), app.quit)
    app.exec()

    # dedupe, best first: same-site non-preview, then same-site, then the rest (cross-domain ads/decoys last); within
    # a tier prefer a non-preview HLS (the full video is usually HLS; the auto-loaded decoys are short mp4s).
    def key(h: str) -> tuple[int, int, int]:
        same = _registered(urlsplit(h).hostname) == page_reg
        preview = bool(_PREVIEW.search(h))
        m3u8 = ".m3u8" in h.lower()
        return (0 if (same and not preview) else 1 if same else 2, 0 if not preview else 1, 0 if m3u8 else 1)

    return sorted(dict.fromkeys(hits), key=key)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="vidgrab --deep-capture", add_help=True)
    ap.add_argument("url")
    ap.add_argument("--timeout", type=float, default=45.0)
    ap.add_argument("--ua", default=_DEFAULT_UA)
    ap.add_argument("--proxy", default="")
    a = ap.parse_args(argv)
    try:
        urls = run_capture(a.url, a.timeout, a.ua, a.proxy)
    except Exception as e:  # never crash the parent: report nothing captured
        sys.stderr.write(f"deep-capture error: {type(e).__name__}: {e}\n")
        urls = []
    sys.stdout.write(json.dumps({"urls": urls}))
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
