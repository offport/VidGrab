import os
import threading
import time
from pathlib import Path

from vidgrab.core.model import DONE, Item, Settings
from vidgrab.core.privacy import PID_FILE, PrivateSession, wipe_stale
from vidgrab.ladder import classify as C
from vidgrab.ladder.engine import Context
from vidgrab.ladder.queue import QueueRunner, summary
from vidgrab.report.report import export


def _fake(item, ctx):
    if "boom" in item.url:
        raise RuntimeError("kaboom")
    time.sleep(0.05)
    item.status = DONE
    return item


def test_isolation_one_raises_next_still_runs(tmp_path):
    s = Settings(output_root=tmp_path, concurrency=1)
    with PrivateSession(temp_root=str(tmp_path)) as sess:
        items = [Item(url="https://a.example/boom"), Item(url="https://a.example/ok"), Item(url="https://b.example/ok")]
        QueueRunner(items, Context(s, sess), process_fn=_fake).run()
    assert [i.status for i in items] == [C.FAILED, DONE, DONE]
    assert "kaboom" in items[0].reason
    assert summary(items).startswith("2 done")


def test_engine_process_isolates_exceptions(tmp_path, monkeypatch):
    from vidgrab.ladder import engine
    monkeypatch.setattr(engine, "run_ytdlp", lambda *a: (_ for _ in ()).throw(OSError("no exe")))
    with PrivateSession(temp_root=str(tmp_path)) as sess:
        it = engine.process(Item(url="https://x.example/v"), Context(Settings(output_root=tmp_path), sess))
    assert it.status == C.FAILED and "no exe" in it.reason and it.finished


def test_per_site_limit(tmp_path):
    peak, active, lock = {}, {}, threading.Lock()

    def slow(item, ctx):
        with lock:
            active[item.site] = active.get(item.site, 0) + 1
            peak[item.site] = max(peak.get(item.site, 0), active[item.site])
        time.sleep(0.1)
        with lock:
            active[item.site] -= 1
        item.status = DONE

    s = Settings(output_root=tmp_path, concurrency=5, per_site=2)
    with PrivateSession(temp_root=str(tmp_path)) as sess:
        items = [Item(url=f"https://same.example/{n}") for n in range(5)]
        QueueRunner(items, Context(s, sess), process_fn=slow).run()
    assert peak["same.example"] == 2 and all(i.status == DONE for i in items)


def test_incognito_session_wiped_and_no_state(tmp_path):
    sess = PrivateSession(temp_root=str(tmp_path))
    d = sess.dir
    (sess.subdir("item-1") / "part").write_text("x")
    sess.close()
    assert not d.exists() and list(tmp_path.iterdir()) == []
    # incognito is the only mode: the session has nothing to save a queue with
    assert not hasattr(sess, "save_queue") and not hasattr(sess, "load_queue") and not hasattr(sess, "incognito")


def test_stale_dir_wiped_on_next_launch(tmp_path):
    stale = tmp_path / "vidgrab-crashed"
    stale.mkdir()
    (stale / PID_FILE).write_text("999999")
    live = PrivateSession(temp_root=str(tmp_path))
    try:
        assert not stale.exists() and live.dir.exists()
        assert live.dir not in wipe_stale(str(tmp_path))  # our own live dir survives
    finally:
        live.close()


def test_export_writes_report_and_failed(tmp_path):
    a = Item(url="https://x.example/1", original_url="https://g.example/url?q=1")
    a.status, a.reason = C.CAPTCHA, "captcha"
    b = Item(url="https://x.example/2", status=DONE)
    rep, failed = export([a, b], tmp_path)
    assert "Blocked: CAPTCHA" in rep.read_text(encoding="utf-8-sig")
    assert failed.read_text().splitlines() == ["# Blocked: CAPTCHA: captcha", "https://g.example/url?q=1"]


def test_no_code_reads_a_setting_that_is_gone():
    """A removed setting read inside a Qt slot fails silently (thumbnails and titles stopped loading that way)."""
    import re
    from pathlib import Path
    from vidgrab.core.model import Settings
    known = set(dir(Settings()))
    src = Path(__file__).resolve().parents[1] / "src" / "vidgrab"
    for p in src.rglob("*.py"):
        for m in re.finditer(r"self\.settings\.(\w+)", p.read_text(encoding="utf-8")):
            assert m.group(1) in known, f"{p.name}: {m.group(0)}"
