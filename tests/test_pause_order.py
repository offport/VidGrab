"""Per-row pause, smallest-first dispatch, and rows joining a running batch."""
import threading
import time

from vidgrab.core.model import DONE, PAUSED, QUEUED, Item, Settings
from vidgrab.core.privacy import PrivateSession
from vidgrab.ladder import classify as C
from vidgrab.ladder import engine
from vidgrab.ladder.outcome import StepOutcome
from vidgrab.ladder.queue import QueueRunner


def _runner(items, s, sess, fn):
    return QueueRunner(items, engine.Context(s, sess), process_fn=fn)


def test_smallest_known_size_goes_first_then_duration_then_arrival(tmp_path):
    order = []

    def fast(item, ctx):
        order.append(item.url)
        item.status = DONE
        return item

    items = [Item(url="https://a.example/big"), Item(url="https://b.example/small"), Item(url="https://c.example/mid"),
             Item(url="https://d.example/short-unknown-size"), Item(url="https://e.example/unknown")]
    items[0].size_bytes, items[1].size_bytes, items[2].size_bytes = 300, 100, 200
    items[3].duration_s = 60
    with PrivateSession(temp_root=str(tmp_path)) as sess:
        _runner(items, Settings(output_root=tmp_path, concurrency=1), sess, fast).run()
    assert [u.rsplit("/", 1)[1] for u in order] == ["small", "mid", "big", "short-unknown-size", "unknown"]

    order.clear()
    with PrivateSession(temp_root=str(tmp_path)) as sess:
        for it in items:
            it.status = QUEUED
        _runner(items, Settings(output_root=tmp_path, concurrency=1, smallest_first=False), sess, fast).run()
    assert [u.rsplit("/", 1)[1] for u in order] == ["big", "small", "mid", "short-unknown-size", "unknown"]


def test_rows_added_while_running_join_the_batch(tmp_path):
    def slow(item, ctx):
        time.sleep(0.4)
        item.status = DONE
        return item

    first = Item(url="https://a.example/1")
    late = Item(url="https://b.example/2")
    with PrivateSession(temp_root=str(tmp_path)) as sess:
        r = _runner([first], Settings(output_root=tmp_path, concurrency=2), sess, slow)
        r.start()
        time.sleep(0.1)
        r.add([late])
        assert r.wait(10)
    assert first.status == DONE and late.status == DONE


def test_pause_one_row_keeps_its_temp_dir_and_marks_it_paused(monkeypatch, tmp_path):
    def fake_ytdlp(item, step, ctx, out_dir=None):
        d = ctx.session.subdir(f"item-{item.id}")
        (d / "video.part").write_bytes(b"partial")
        ctx.stop.wait(5)  # "downloading" until Stop or this row's Pause
        return StepOutcome(False, C.Blocker(engine.STOPPED, "Stopped by user."))

    monkeypatch.setattr(engine, "run_ytdlp", fake_ytdlp)
    s = Settings(output_root=tmp_path / "out")
    with PrivateSession(temp_root=str(tmp_path)) as sess:
        item = Item(url="https://tube.example/v/1")
        ctx = engine.Context(s, sess)
        t = threading.Thread(target=engine.process, args=(item, ctx))
        t.start()
        for _ in range(50):
            if engine.request_pause(item.id):
                break
            time.sleep(0.05)
        else:
            raise AssertionError("the row never registered for pausing")
        t.join(5)
        assert item.status == PAUSED and "Resume" in item.reason
        assert (sess.dir / f"item-{item.id}" / "video.part").exists()  # kept for yt-dlp's resume
        assert not engine.request_pause(item.id)  # nothing running any more


def test_run_stop_still_ends_as_stopped_and_cleans_up(monkeypatch, tmp_path):
    def fake_ytdlp(item, step, ctx, out_dir=None):
        ctx.session.subdir(f"item-{item.id}")
        ctx.stop.wait(5)
        return StepOutcome(False, C.Blocker(engine.STOPPED, "Stopped by user."))

    monkeypatch.setattr(engine, "run_ytdlp", fake_ytdlp)
    s = Settings(output_root=tmp_path / "out")
    with PrivateSession(temp_root=str(tmp_path)) as sess:
        item = Item(url="https://tube.example/v/2")
        ctx = engine.Context(s, sess)
        t = threading.Thread(target=engine.process, args=(item, ctx))
        t.start()
        time.sleep(0.2)
        ctx.stop.set()
        t.join(5)
        assert item.status == engine.STOPPED
        assert not (sess.dir / f"item-{item.id}").exists()


def test_model_add_at_top_sort_and_search():
    from vidgrab.ui.qmodel import QueueModel
    m = QueueModel(Settings())
    a, b, c = (Item(url=f"https://x.example/{n}") for n in range(3))
    a.title, b.title, c.title = "alpha", "beta", "gamma"
    a.size_bytes, b.size_bytes, c.size_bytes = 300, 100, 200
    a.duration_s, b.duration_s, c.duration_s = 60, 600, 120
    m.add([a, b])
    m.add([c], at_top=True)                       # new URL goes to the top
    assert [i.id for i in m.items] == [c.id, a.id, b.id]
    m.set_sort("size")                            # largest first
    assert [i.title for i in m.items] == ["alpha", "gamma", "beta"]
    m.set_sort("length")                          # longest first
    assert [i.title for i in m.items] == ["beta", "gamma", "alpha"]
    m.set_query("bet")                            # smart search by title substring
    assert [i.title for i in m.items] == ["beta"] and len(m.all_items) == 3
    assert m.item(a.id) is a                      # hidden rows still reachable by id
    m.set_query("")
    m.set_sort("added")
    assert [i.id for i in m.items] == [c.id, a.id, b.id]


def test_model_search_matches_site_and_url():
    from vidgrab.ui.qmodel import QueueModel, search_text
    it = Item(url="https://www.host.example/video/292016961/")
    it.title = "A clip"
    assert "host.example" in search_text(it)
    m = QueueModel(Settings())
    m.add([it])
    m.set_query("host.exa")
    assert m.items and m.items[0] is it
    m.set_query("nomatch")
    assert not m.items
