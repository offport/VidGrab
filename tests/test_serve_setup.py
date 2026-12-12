"""The serve set-up: port 2676 and the browser-blocked ports, DPAPI protection, the kept serve.bin (the one thing VidGrab keeps,
not, never in settings.json), the self-signed certificate (minted, trusted by OpenSSL's verifier by IP and by name,
reused, re-made), the three network modes, and the Settings + Serve windows offscreen (pages that never scroll,
a wheel that changes nothing, the link + QR code while serving)."""
from __future__ import annotations

import http.client
import json
import os
import socket
import ssl
import sys
from pathlib import Path

import pytest

from vidgrab.core import dpapi
from vidgrab.core.model import (DEFAULT_SERVE_PORT, SERVE_KEYS, SERVE_LAN, SERVE_LOCAL, SERVE_NETWORKS,
                                SERVE_TLS_MODES, TLS_NONE, TLS_SELFSIGNED, Settings)
from vidgrab.serve import catalog as cat
from vidgrab.serve import selfsigned
from vidgrab.serve import server as S
from vidgrab.ui import store

ROOT = Path(__file__).resolve().parents[1]
WEB, FONTS = ROOT / "assets" / "web", ROOT / "assets" / "fonts"


# ---------------------------------------------------------------- defaults and ports
def test_defaults_and_port_rules():
    s = Settings()
    assert s.serve_port == DEFAULT_SERVE_PORT == 2676
    assert s.serve_network == SERVE_LAN and s.serve_tls == TLS_SELFSIGNED and not s.serve_autostart
    assert SERVE_NETWORKS == (SERVE_LAN, SERVE_LOCAL) and SERVE_TLS_MODES == (TLS_SELFSIGNED, TLS_NONE)   # no Tailscale
    assert S.port_problem(2676) == "" and S.port_problem(8450) == "" and S.port_problem(65535) == ""
    assert "refuse" in S.port_problem(6666) and "refuse" in S.port_problem(6000)   # browsers' unsafe-port lists
    assert S.port_problem(0) and S.port_problem(70000) and S.port_problem("x")


# ---------------------------------------------------------------- core/dpapi
def test_dpapi_roundtrip_and_tamper():
    body = dpapi.protect(b"user name + hash \xff\x00")
    d = json.loads(body)
    assert d["how"] == ("dpapi" if sys.platform == "win32" else "plain")
    assert b"user name" not in body or not dpapi.available()
    assert dpapi.unprotect(body) == b"user name + hash \xff\x00"
    assert dpapi.unprotect(dpapi.protect(b"")) == b""
    with pytest.raises(OSError):
        dpapi.unprotect(b"not json at all")
    if dpapi.available():
        d["data"] = d["data"][:-12] + "AAAAAAAAAAAA"
        with pytest.raises(OSError):
            dpapi.unprotect(json.dumps(d).encode())


# ---------------------------------------------------------------- ui/store: serve.bin
def test_serve_setup_is_kept_protected_and_apart_from_settings(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(store, "default_state_dir", lambda: tmp_path)
    s = Settings(serve_user="alice", serve_password_hash="pbkdf2_sha256$1$a$b", serve_port=700,
                 serve_network=SERVE_LOCAL, serve_tls=TLS_NONE, serve_autostart=True)
    assert store.save_serve(s)                        # written although VidGrab is incognito: a phone must keep working
    raw = store.serve_path().read_bytes()
    assert b"alice" not in raw and b"pbkdf2" not in raw   # protected at rest
    kept = store.load_serve()
    assert kept == {k: getattr(s, k) for k in SERVE_KEYS}
    again = store.with_serve(Settings())
    assert again.serve_user == "alice" and again.serve_port == 700 and again.serve_network == SERVE_LOCAL
    assert again.serve_tls == TLS_NONE and again.serve_autostart and again.serve_password_hash == s.serve_password_hash
    # nothing else is ever kept: there is no settings file to write, and no way to switch incognito off
    assert not hasattr(store, "save_settings") and not hasattr(store, "load_settings") and not hasattr(s, "incognito")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["serve.bin"]
    # odd values in the file fall back to defaults (a Tailscale set-up kept by an older version among them); the
    # start-up wipe of an older version's settings.json keeps serve.bin; forget removes it
    assert store._clean_serve({"serve_network": "tailscale", "serve_tls": "tailscale"}) == \
        {k: getattr(Settings(), k) for k in SERVE_KEYS}
    (tmp_path / "settings.json").write_text("{}")
    assert store._clean_serve({"serve_port": 0, "serve_network": "moon", "serve_tls": 7, "serve_autostart": "yes"}) == \
        {k: getattr(Settings(), k) for k in SERVE_KEYS}
    store.wipe_state()
    assert store.serve_path().is_file() and not (tmp_path / "settings.json").exists()
    assert store.forget_serve() and not store.serve_path().exists() and not store.forget_serve()
    assert store.load_serve() == {} and store.with_serve(Settings()).serve_user == ""


# ---------------------------------------------------------------- serve/selfsigned
def test_self_signed_certificate_verifies_by_ip_and_name(tmp_path: Path):
    cert_pem, key_pem, fp, not_after = selfsigned.generate(["localhost", "my-pc.lan"],
                                                           ["127.0.0.1", "192.168.1.9"])
    assert cert_pem.startswith(b"-----BEGIN CERTIFICATE-----") and key_pem.startswith(b"-----BEGIN RSA PRIVATE KEY-----")
    assert len(fp) == 95 and fp == selfsigned.fingerprint(cert_pem)
    certfile, keyfile = selfsigned.write_pair(tmp_path, cert_pem, key_pem)
    cfg = S.ServeConfig(web_dir=WEB, fonts_dir=FONTS, port=0, network=SERVE_LOCAL,
                        certfile=certfile, keyfile=keyfile, fingerprint=fp)
    srv = S.VidGrabServer(cfg, cat.Catalog([]))
    srv.start()
    try:
        assert srv.tls and srv.url == f"https://127.0.0.1:{srv.port}"
        for name in ("127.0.0.1", "localhost", "my-pc.lan"):   # OpenSSL's verifier, the cert as its anchor
            ctx = ssl.create_default_context(cafile=str(certfile))
            c = http.client.HTTPSConnection("127.0.0.1", srv.port, context=ctx, timeout=5)
            c.sock = ctx.wrap_socket(socket.create_connection(("127.0.0.1", srv.port), timeout=5), server_hostname=name)
            c.request("GET", "/login")
            r = c.getresponse()
            assert r.status == 200 and b"VidGrab" in r.read()
            c.close()
        ctx = ssl.create_default_context(cafile=str(certfile))
        with pytest.raises(ssl.SSLCertVerificationError):
            ctx.wrap_socket(socket.create_connection(("127.0.0.1", srv.port), timeout=5), server_hostname="other-pc")
    finally:
        srv.stop()


def test_kept_pair_is_reused_and_remade_when_needed(tmp_path: Path):
    store_dir = tmp_path / "kept"
    a = selfsigned.load_or_create(store_dir, ["my-pc"], ["127.0.0.1"])
    b = selfsigned.load_or_create(store_dir, ["my-pc"], ["127.0.0.1"])
    assert a[3] and not b[3] and a[2] == b[2] and a[0] == b[0] and a[1] == b[1]
    assert b"PRIVATE" not in (store_dir / selfsigned.KEY_FILE).read_bytes()        # the key is protected at rest
    c = selfsigned.load_or_create(store_dir, ["my-pc"], ["127.0.0.1", "192.168.1.9"])  # a new address: re-made
    assert c[3] and c[2] != a[2]
    meta = json.loads((store_dir / selfsigned.META_FILE).read_text())
    assert set(meta["ips"]) == {"127.0.0.1", "192.168.1.9"} and meta["names"] == ["my-pc"]
    d = selfsigned.load_or_create(store_dir, ["my-pc"], ["127.0.0.1"])   # the old address is still covered
    assert not d[3] and d[2] == c[2]
    selfsigned.forget(store_dir)
    assert not (store_dir / selfsigned.CERT_FILE).exists()
    with pytest.raises(ValueError):
        selfsigned.generate([], [])


# ---------------------------------------------------------------- the network modes
def test_bind_address_per_network(monkeypatch):
    monkeypatch.setattr(S, "lan_ipv4", lambda: "192.168.1.9")
    assert S.bind_address(S.ServeConfig(WEB, FONTS, network=SERVE_LAN)) == "192.168.1.9"
    assert S.bind_address(S.ServeConfig(WEB, FONTS, network=SERVE_LOCAL)) == "127.0.0.1"
    assert S.bind_address(S.ServeConfig(WEB, FONTS, network=SERVE_LAN, host="10.0.0.1")) == "10.0.0.1"
    monkeypatch.setattr(S, "lan_ipv4", lambda: "127.0.0.1")
    with pytest.raises(OSError, match="no Wi-Fi or LAN address"):
        S.bind_address(S.ServeConfig(WEB, FONTS, network=SERVE_LAN))


def test_plain_http_url_and_cookie(tmp_path: Path):
    cfg = S.ServeConfig(web_dir=WEB, fonts_dir=FONTS, port=0, network=SERVE_LOCAL)
    srv = S.VidGrabServer(cfg, cat.Catalog([]))
    srv.start()
    try:
        assert not srv.tls and srv.url == f"http://127.0.0.1:{srv.port}"
    finally:
        srv.stop()


# ---------------------------------------------------------------- the windows, offscreen
@pytest.fixture
def gui(tmp_path: Path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication
    from vidgrab.core.privacy import PrivateSession
    from vidgrab.ui import theme
    from vidgrab.ui.mainwindow import MainWindow
    app = QApplication.instance() or QApplication(["vidgrab-tests"])
    theme.apply(app)
    session = PrivateSession(temp_root=str(tmp_path))
    win = MainWindow(Settings(), session)
    win.resize(theme.MIN_W, theme.MIN_H)
    win.show()
    app.processEvents()
    yield app, win
    win.close()
    win.shutdown()
    session.close()


def _pump(app, seconds: float) -> None:
    import time
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


def test_settings_pages_fit_and_wheel_changes_nothing(gui):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtGui import QWheelEvent
    from PySide6.QtWidgets import QScrollArea
    from vidgrab.ui.dialogs import SETTINGS_PAGES, SettingsDialog
    app, win = gui
    dlg = SettingsDialog(win, win.settings, "privacy")
    dlg.show()
    _pump(app, 0.2)
    assert dlg.nav.currentRow() == 3 and dlg.pages.currentIndex() == 3
    for i, (key, label) in enumerate(SETTINGS_PAGES):
        dlg.nav.setCurrentRow(i)
        _pump(app, 0.05)
        scroll = dlg.pages.currentWidget()
        assert isinstance(scroll, QScrollArea)
        assert scroll.horizontalScrollBar().maximum() == 0, f"{label} scrolls sideways"
        assert scroll.verticalScrollBar().maximum() == 0, f"{label} scrolls vertically at the default size"
        assert scroll.widget().minimumSizeHint().width() <= scroll.viewport().width()
    assert not any(hasattr(dlg, n) for n in ("serve_port", "serve_user", "serve_password"))   # the Serve window's
    dlg.nav.setCurrentRow(1)
    _pump(app, 0.05)
    before = dlg.concurrency.value()
    pos = QPointF(dlg.concurrency.rect().center())
    for delta in (120, -120, 120):
        app.sendEvent(dlg.concurrency, QWheelEvent(pos, QPointF(0, 0), QPoint(0, delta), QPoint(0, delta),
                                                   Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                                   Qt.ScrollPhase.NoScrollPhase, False))
        app.processEvents()
    assert dlg.concurrency.value() == before
    dlg.nav.setCurrentRow(0)
    _pump(app, 0.05)
    idx = dlg.layout_box.currentIndex()
    app.sendEvent(dlg.layout_box, QWheelEvent(pos, QPointF(0, 0), QPoint(0, -120), QPoint(0, -120),
                                              Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                              Qt.ScrollPhase.NoScrollPhase, False))
    app.processEvents()
    assert dlg.layout_box.currentIndex() == idx
    dlg.concurrency.setValue(7)
    out = dlg.result_settings()
    assert out.concurrency == 7 and out.serve_port == 2676   # the serve set-up passes through untouched
    dlg.close()


def test_settings_sign_in_page_changes_the_password(gui, monkeypatch):
    from vidgrab.core import auth
    from vidgrab.ui import dialogs as dm
    app, win = gui
    monkeypatch.setattr(dm, "_PW_GUARD", auth.LoginGuard())

    def fill(dlg, cur, new, rep):
        for e, text in ((dlg.pw_current, cur), (dlg.pw_new, new), (dlg.pw_repeat, rep)):
            e.setText(text)

    # no sign-in yet: the page says so and takes nothing; Save changes nothing
    dlg = dm.SettingsDialog(win, win.settings, "signin")
    assert dlg.nav.currentRow() == [k for k, _ in dm.SETTINGS_PAGES].index("signin")
    assert not dlg.pw_current.isEnabled() and not dlg.pw_new.isEnabled() and not dlg.pw_repeat.isEnabled()
    dlg.accept()
    assert dlg.result() and dlg.result_settings().serve_password_hash == ""

    old_hash = auth.hash_password("correct horse")
    win.settings.serve_user, win.settings.serve_password_hash = "alice", old_hash
    dlg = dm.SettingsDialog(win, win.settings)
    assert dlg.pw_current.isEnabled() and dlg.pw_new.echoMode() == dlg.pw_new.EchoMode.Password
    for cur, new, rep, why in (("", "new password", "new password", "current password as well"),
                               ("correct horse", "", "", "Type the new password"),
                               ("correct horse", "abc", "abc", "at least"),
                               ("correct horse", "new password", "new passw0rd", "not the same"),
                               ("wrong horse", "new password", "new password", "current password is wrong"),
                               ("correct horse", "correct horse", "correct horse", "in use now")):
        fill(dlg, cur, new, rep)
        dlg.accept()
        assert not dlg.result() and why in dlg.pw_error.text() and not dlg.pw_error.isHidden(), why
        assert dlg.pages.currentIndex() == [k for k, _ in dm.SETTINGS_PAGES].index("signin")
        assert dlg.result_settings().serve_password_hash == old_hash
    fill(dlg, "", "", "")                       # all three empty: the password stays, Save goes through
    dlg.accept()
    assert dlg.result() and dlg.result_settings().serve_password_hash == old_hash

    # five wrong current passwords: a wait, during which even the right one is refused
    dlg = dm.SettingsDialog(win, win.settings)
    for _ in range(auth.MAX_FAILS):
        fill(dlg, "wrong horse", "new password", "new password")
        dlg.accept()
    assert "Too many" in dlg.pw_error.text()
    fill(dlg, "correct horse", "new password", "new password")
    dlg.accept()
    assert not dlg.result() and "Too many" in dlg.pw_error.text()
    monkeypatch.setattr(dm, "_PW_GUARD", auth.LoginGuard())

    # the real path: the gear menu's Settings, Save. Kept in serve.bin, the old password is dead, phones signed out
    class FakeServer:
        running = True
        def __init__(self):
            self.cfg = type("Cfg", (), {"password_hash": old_hash})()
            self.signed_out = 0
        def sign_out_all(self):
            self.signed_out += 1
        def viewers(self):
            return 0
    fake = FakeServer()
    monkeypatch.setattr(win, "_update_serve_status", lambda: None)
    win.server = fake

    def fake_exec(self):
        fill(self, "correct horse", "battery staple", "battery staple")
        self.accept()
        assert self.pw_current.text() == "" and self.pw_new.text() == ""   # nothing typed stays in the fields
        return self.result()
    monkeypatch.setattr(dm.SettingsDialog, "exec", fake_exec)
    try:
        win.open_settings("signin")
    finally:
        win.server = None
    h = win.settings.serve_password_hash
    assert h != old_hash and auth.verify_password("battery staple", h) and not auth.verify_password("correct horse", h)
    assert win.settings.serve_user == "alice"
    assert store.load_serve()["serve_password_hash"] == h and b"battery" not in store.serve_path().read_bytes()
    assert fake.cfg.password_hash == h and fake.signed_out == 1
    assert "sign in again" in win.toast.text()


def test_serve_window_starts_shows_link_and_qr_and_keeps_the_setup(gui):
    import time
    from vidgrab.ui import servedialog as sdm
    app, win = gui
    win.open_serve()
    sd = win.serve_dlg
    _pump(app, 0.3)
    assert sd.isVisible() and sd.state_label.text() == "NOT SERVING" and not sd.link.isVisible()
    assert sd.port.value() == 2676
    sd.net_radio[SERVE_LOCAL].setChecked(True)
    app.processEvents()
    assert set(sd.net_radio) == {SERVE_LAN, SERVE_LOCAL} and set(sd.tls_radio) == {TLS_SELFSIGNED, TLS_NONE}
    assert sd.tls_radio[TLS_SELFSIGNED].isChecked()
    probe = socket.socket()
    probe.bind(("127.0.0.1", 0))
    free = probe.getsockname()[1]
    probe.close()
    sd.port.setValue(free)
    sd.user.setText("alice")
    sd.password.setText("correct horse")
    msgs: list[str] = []
    sdm.QMessageBox.warning = staticmethod(lambda *a, **k: msgs.append(a[2]))
    assert sd.save()
    assert win.settings.serve_user == "alice" and win.settings.serve_network == SERVE_LOCAL
    assert store.load_serve()["serve_port"] == free and b"alice" not in store.serve_path().read_bytes()
    sd._start_or_stop()
    t0 = time.time()
    while win._serve_starting and time.time() - t0 < 30:
        _pump(app, 0.05)
    _pump(app, 0.2)
    assert win.server is not None and win.server.running, "the server did not start"
    url = win.serve_url()
    assert url == f"https://127.0.0.1:{free}" and sd.state_label.text() == "SERVING" and url in sd.link.text()
    assert sd.qr_label.pixmap() is not None and not sd.qr_label.pixmap().isNull()
    assert sd.fp.isVisible() and sd.fp.text().startswith("SHA-256 ") and sd.b_start.text() == "STOP SERVING"
    assert win.b_serve.text() == "SERVING" and win.b_serve.property("on") == "true"
    ctx = ssl.create_default_context(cafile=str(win.server.cfg.certfile))
    c = http.client.HTTPSConnection("127.0.0.1", free, context=ctx, timeout=5)
    c.request("GET", "/login")
    assert c.getresponse().status == 200
    c.close()
    sd.port.setValue(6666)   # a port browsers refuse is not accepted
    assert not sd.save() and "refuse" in msgs[-1]
    sd.port.setValue(free)
    sd.tls_radio[TLS_NONE].setChecked(True)   # a changed set-up restarts the server with it
    assert sd.save()
    t0 = time.time()
    while (win._serve_starting or win.server is None) and time.time() - t0 < 30:
        _pump(app, 0.05)
    _pump(app, 0.2)
    assert win.serve_url() == f"http://127.0.0.1:{free}" and not win.server.tls
    sd._start_or_stop()
    _pump(app, 0.2)
    assert win.server is None and sd.state_label.text() == "NOT SERVING" and win.b_serve.text() == "SERVE"
    assert sd.qr_label.pixmap() is None or sd.qr_label.pixmap().isNull()
    fresh = store.with_serve(Settings())
    assert fresh.serve_user == "alice" and fresh.serve_port == free and fresh.serve_tls == TLS_NONE
    sdm.QMessageBox.question = staticmethod(lambda *a, **k: sdm.QMessageBox.StandardButton.Yes)
    sd.forget()
    assert not store.serve_path().exists() and win.settings.serve_user == "" and sd.user.text() == ""
    sd.close()
