"""The page is not read-only: star, rename and delete a video from a signed-in browser (serve/edits.py), done by
the app on its own thread (ui/remote.py + MainWindow._remote_edit). And the desktop's lock (ui/lockscreen.py): the
windows off the screen until the web page's sign-in is typed, with nothing stopped."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest

from vidgrab.core import auth, library
from vidgrab.core.favorites import Favorites
from vidgrab.core.model import DONE, QUEUED, Item, Settings
from vidgrab.serve import catalog as cat
from vidgrab.serve import server as S
from vidgrab.serve.edits import FolderEditor, clean_name

from test_serve import FONTS, WEB, Client


def _item(folder: Path, name: str) -> Item:
    f = folder / name
    f.write_bytes(b"video" * 20)
    it = Item(url=f.resolve().as_uri())
    it.file, it.title, it.status = str(f), library.title_from(f), DONE
    return it


@pytest.fixture
def editable(tmp_path: Path):
    items = [_item(tmp_path, "First clip.mp4"), _item(tmp_path, "Second clip.mp4")]
    (tmp_path / "First clip-poster.jpg").write_bytes(b"\xff\xd8\xff poster")
    waiting = Item(url="https://tube.example/v/9")
    waiting.status = QUEUED
    items.append(waiting)
    favs = Favorites(tmp_path)
    catalog = cat.Catalog(cat.snapshot(items))
    cfg = S.ServeConfig(web_dir=WEB, fonts_dir=FONTS, user="alice", password_hash=auth.hash_password("pw-secret", 1000),
                        port=0, host="127.0.0.1")
    events: list = []
    srv = S.VidGrabServer(cfg, catalog, lambda k, t: events.append((k, t)),
                          editor=FolderEditor(items, catalog, favs, cat.snapshot))
    srv.start()
    try:
        yield srv, Client("127.0.0.1", srv.port), items, tmp_path, events
    finally:
        srv.stop()


def _videos(c) -> dict:
    return json.loads(c.req("GET", "/api/videos")[2])


def test_star_rename_and_delete_from_the_page(editable):
    srv, c, items, folder, events = editable
    a, b, w = items
    assert c.post_json("/api/video/favorite", {"id": a.id, "on": True})[0] == 401          # a sign-in first
    c.login("alice", "pw-secret")
    d = _videos(c)
    assert d["edit"] is True and not any(r["favorite"] for r in d["rows"])

    # star: kept in the folder's own favorites file, like the desktop's
    assert c.post_json("/api/video/favorite", {"id": a.id, "on": True})[0] == 200
    assert [r["favorite"] for r in _videos(c)["rows"]] == [True, False, False]
    assert "First clip.mp4" in (folder / "VidGrab-favorites.txt").read_text(encoding="utf-8")

    # rename: the file and its sidecars move, the extension stays, the star follows, no path comes back
    st, _, body = c.post_json("/api/video/rename", {"id": a.id, "name": 'Better: name?'})
    assert st == 200 and json.loads(body) == {"ok": True}
    assert (folder / "Better_ name_.mp4").is_file() and (folder / "Better_ name_-poster.jpg").is_file()
    assert not (folder / "First clip.mp4").exists()
    row = _videos(c)["rows"][0]
    assert row["title"] == library.title_from(folder / "Better_ name_.mp4") and row["favorite"] is True
    assert str(folder) not in json.dumps(_videos(c))
    assert "Better_ name_.mp4" in (folder / "VidGrab-favorites.txt").read_text(encoding="utf-8")
    # a name that is taken, an empty one, a row that is not a file, an unknown row
    st, _, body = c.post_json("/api/video/rename", {"id": a.id, "name": "Second clip"})
    assert st == 409 and "already exists" in json.loads(body)["error"] and (folder / "Better_ name_.mp4").is_file()
    assert c.post_json("/api/video/rename", {"id": a.id, "name": "  "})[0] == 400
    assert c.post_json("/api/video/rename", {"id": w.id, "name": "x"})[0] == 409
    assert c.post_json("/api/video/rename", {"id": 987654, "name": "x"})[0] == 404
    assert c.post_json("/api/video/delete", {"id": "abc"})[0] == 400

    # delete: the file and its sidecars leave the disk, the row leaves the list
    assert c.post_json("/api/video/delete", {"id": a.id})[0] == 200
    assert not (folder / "Better_ name_.mp4").exists() and not (folder / "Better_ name_-poster.jpg").exists()
    assert [r["id"] for r in _videos(c)["rows"]] == [b.id, w.id] and (folder / "Second clip.mp4").is_file()
    assert c.post_json("/api/video/delete", {"id": w.id})[0] == 200                          # a row without a file
    assert [r["id"] for r in _videos(c)["rows"]] == [b.id]
    said = " ".join(t for k, t in events if k == "edit")
    assert "renamed a video" in said and "deleted a video" in said and "Better" not in said   # no names in the events

    # another site cannot ask for it
    st, _, _ = c.req("POST", "/api/video/delete", json.dumps({"id": b.id}),
                     {"Content-Type": "application/json", "Origin": "https://evil.example"})
    assert st == 403 and (folder / "Second clip.mp4").is_file()


def test_without_an_editor_the_page_is_read_only(tmp_path: Path):
    cfg = S.ServeConfig(web_dir=WEB, fonts_dir=FONTS, user="alice", password_hash=auth.hash_password("pw-secret", 1000),
                        port=0, host="127.0.0.1")
    it = _item(tmp_path, "Only.mp4")
    srv = S.VidGrabServer(cfg, cat.Catalog(cat.snapshot([it])))
    srv.start()
    try:
        c = Client("127.0.0.1", srv.port)
        c.login("alice", "pw-secret")
        assert _videos(c)["edit"] is False
        assert c.post_json("/api/video/delete", {"id": it.id})[0] == 404 and Path(it.file).is_file()
    finally:
        srv.stop()


def test_names_are_cleaned():
    assert clean_name("  A/B: c?  ") == ("A_B_ c_", "")
    assert clean_name("")[1] and clean_name(None)[1] and clean_name("x" * 400)[1]


def test_the_page_offers_the_actions_the_loader_and_the_focus_preview():
    html = (WEB / "index.html").read_text(encoding="utf-8")
    js = (WEB / "app.js").read_text(encoding="utf-8")
    css = (WEB / "app.css").read_text(encoding="utf-8")
    for must in ('id="act"', 'id="actfav"', 'id="actrename"', 'id="actdelete"', 'id="actdeleteyes"', 'id="actname"',
                 'id="pfav"', 'id="pmore"', 'id="more"', 'id="dots"'):
        assert must in html, must
    assert '<div id="scan" class="scan" role="status"' in html            # the ring is up before the first list arrives
    assert 'id="blurbtn"' not in html and 'id="maskbtn"' not in html and 'id="privbtn"' not in html   # no privacy switch
    for must in ("/api/video/favorite", "/api/video/rename", "/api/video/delete", "state.limit += PAGE", "checkMore",
                 "showInline", "focus-visible", "!state.loaded", "openAct"):
        assert must in js, must
    assert ".poster .pv" in css and ".actrow" in css and "prefers-reduced-motion" in css


# ---------------------------------------------------------------- the window, offscreen
@pytest.fixture
def gui(tmp_path: Path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "appdata"))
    pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtWidgets import QApplication
    from vidgrab.core.privacy import PrivateSession
    from vidgrab.ui import theme
    from vidgrab.ui.mainwindow import MainWindow
    app = QApplication.instance() or QApplication(["vidgrab-tests"])
    theme.apply(app)
    (tmp_path / "session").mkdir()
    session = PrivateSession(temp_root=str(tmp_path / "session"))
    home = tmp_path / "Videos"
    home.mkdir()
    win = MainWindow(Settings(output_root=home, serve_user="alice",
                              serve_password_hash=auth.hash_password("pw-secret", 1000)), session)
    win.resize(1920, 720)
    win.show()
    app.processEvents()
    yield app, win, home
    win.close()
    win.shutdown()
    session.close()


def test_the_main_window_does_what_the_page_asks(gui):
    app, win, home = gui
    a, b = _item(home, "One.mp4"), _item(home, "Two.mp4")
    win.model.add([a, b])
    app.processEvents()
    out: dict = {}

    def ask(fn, *args):     # a server thread asks; the GUI thread (pumped here) answers
        t = threading.Thread(target=lambda: out.__setitem__("why", fn(*args)))
        t.start()
        end = time.time() + 10
        while t.is_alive() and time.time() < end:
            app.processEvents()
            time.sleep(0.01)
        assert not t.is_alive()
        return out["why"]

    assert ask(win.remote.favorite, a.id, True) == "" and a.favorite
    assert "One.mp4" in (home / "VidGrab-favorites.txt").read_text(encoding="utf-8")
    assert ask(win.remote.rename, a.id, "Uno") == ""
    assert a.file == str(home / "Uno.mp4") and (home / "Uno.mp4").is_file() and a.favorite
    assert "Uno.mp4" in (home / "VidGrab-favorites.txt").read_text(encoding="utf-8")
    assert "already exists" in ask(win.remote.rename, a.id, "Two")
    assert ask(win.remote.delete, a.id) == ""
    assert not (home / "Uno.mp4").exists() and [i.id for i in win.model.all_items] == [b.id]
    assert "no longer" in ask(win.remote.delete, a.id)


def test_the_lock_hides_the_windows_and_only_the_sign_in_brings_them_back(gui):
    app, win, home = gui
    assert not hasattr(win, "b_incog") and not hasattr(win.settings, "incognito")   # incognito is the only mode: no switch
    assert not hasattr(win, "b_privacy") and not hasattr(win, "b_vpn") and not hasattr(win, "sb_vault")
    win.lock()
    app.processEvents()
    lw = win.lock_win
    assert lw is not None and lw.locked and lw.isVisible() and not win.isVisible()
    lw.close()                                                           # the X does not unlock
    app.processEvents()
    assert lw.locked and not win.isVisible()
    lw.user.setText("alice"); lw.pw.setText("wrong")
    lw.try_unlock()
    assert lw.locked and not win.isVisible() and "Wrong" in lw.err.text() and lw.pw.text() == ""
    lw.user.setText("alice"); lw.pw.setText("pw-secret")
    lw.try_unlock()
    app.processEvents()
    assert not lw.locked and not lw.isVisible() and win.isVisible()


def test_the_lock_needs_the_web_sign_in_to_exist(gui):
    app, win, home = gui
    win.settings.serve_password_hash = ""
    win.lock()
    app.processEvents()
    assert win.lock_win is None and win.isVisible()
    if win.serve_dlg is not None:
        win.serve_dlg.close()
