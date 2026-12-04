"""Folder library scan and the failure log file."""
from datetime import datetime
from pathlib import Path

from vidgrab.core import faillog, library
from vidgrab.core.model import DONE
from vidgrab.ladder import classify as C
from vidgrab.sniff.probe import Probe


def test_failure_log_is_readable_reimportable_and_deduplicated(tmp_path: Path):
    log = faillog.FailureLog(tmp_path)
    when = datetime(2026, 10, 16, 17, 40, 12)
    assert log.record("https://a.example/v/1", C.CLOUDFLARE, "Cloudflare bot check blocked\nthe page.", when)
    assert not log.record("https://a.example/v/1", C.CLOUDFLARE, "again", when)  # same URL + status once per session
    assert log.record("https://b.example/v/2", C.NO_VIDEO, "No downloadable video was found on this page.", when)
    text = log.read()
    assert text.startswith("# VidGrab failure log") and "https://a.example/v/1\n" in text
    entries = log.entries()
    assert [e.url for e in entries] == ["https://a.example/v/1", "https://b.example/v/2"]
    assert entries[0].status == C.CLOUDFLARE and entries[0].time == "2026-10-16 17:40:12"
    assert "Cloudflare bot check blocked the page." == entries[0].reason  # newline folded
    assert faillog.urls_in(text) == ["https://a.example/v/1", "https://b.example/v/2"]
    # the file is a valid import list: comments ignored, two bare URLs
    from vidgrab.core.urls import parse_list
    parsed, dups, _ig = parse_list(text, network=False)
    assert [p.url for p in parsed if p.valid] == ["https://a.example/v/1", "https://b.example/v/2"]
    log.clear()
    assert log.read() == ""


def test_library_marks_only_probed_videos_done(monkeypatch, tmp_path: Path):
    root = tmp_path / "out"
    (root / "tube.example").mkdir(parents=True)
    good = root / "tube.example" / "Great Title [abc123].mp4"
    good.write_bytes(b"\0" * 5000)
    stub = root / "tube.example" / "Broken (1) [def456].mp4"
    stub.write_bytes(b"<html>")
    (root / "tube.example" / "video.mp4.part").write_bytes(b"x")
    (root / "notes.txt").write_text("x")

    def fake_verify(path, min_duration_s=30, allow_short=False):
        if Path(path) == good:
            return Probe(True, "", 612.0, 1920, 1080, has_video=True)
        return Probe(False, "ffprobe: Invalid data found when processing input")

    monkeypatch.setattr(library.probe, "verify_file", fake_verify)
    rows = library.scan(root, per_site_folder=True)
    by_name = {Path(r.file).name: r for r in rows}
    assert set(by_name) == {good.name, stub.name}  # .part and .txt skipped
    g, s = by_name[good.name], by_name[stub.name]
    assert g.status == DONE and g.title == "Great Title" and g.site == "tube.example" and g.duration_s == 612.0
    assert g.resolution == "1920x1080" and g.method == library.METHOD and g.url.startswith("file:///")
    assert s.status == C.FAILED and "Not a playable video" in s.reason and s.title == "Broken"
    # files already in the queue are not duplicated
    assert library.scan(root, True, known_files={str(good)}) and all(Path(r.file) != good for r in library.scan(root, True, {str(good)}))


def test_scan_reports_progress_per_file_and_stops_early(monkeypatch, tmp_path: Path):
    import threading
    root = tmp_path / "out"
    (root / "a.example").mkdir(parents=True)
    files = [root / "a.example" / f"clip {i} [id{i}].mp4" for i in range(4)]
    for f in files:
        f.write_bytes(b"\0" * 100)
    monkeypatch.setattr(library.probe, "verify_file",
                        lambda path, min_duration_s=30, allow_short=False: Probe(True, "", 60.0, 1280, 720, has_video=True))
    calls = []
    rows = library.scan(root, True, progress=lambda done, total, it: calls.append((done, total, it is not None)))
    assert len(rows) == 4
    assert calls[0] == (0, 4, False) and calls[1:] == [(n, 4, True) for n in range(1, 5)]  # a bar can be drawn from these
    # the known file is not counted in the total; a stop ends the scan with the rows so far
    calls.clear()
    stop = threading.Event()

    def prog(done, total, it):
        calls.append((done, total))
        if done == 2:
            stop.set()

    rows = library.scan(root, True, known_files={str(files[0])}, progress=prog, stop=stop)
    assert calls[0] == (0, 3) and len(rows) == 2 and calls[-1] == (2, 3)
