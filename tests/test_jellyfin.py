"""The Jellyfin layout: page metadata, naming, .nfo files, filing, the organizer (plan / apply / undo), the library
scan of the three-level tree and the yt-dlp sidecar flags."""
import json
import os
import time
from datetime import datetime
from pathlib import Path

from vidgrab import organize
from vidgrab.core import jellyfin as J
from vidgrab.core import library, metadata
from vidgrab.core.model import LAYOUT_SHOWS, LAYOUT_SITES, Settings, delete_files
from vidgrab.ladder.ytdlp import STEP_DIRECT, build_cmd
from vidgrab.sniff.probe import Probe

JPEG = b"\xff\xd8\xff\xe0" + b"\0" * 64

LD_PAGE = """<html><head><title>Fallback - Site</title>
<meta property="og:image" content="/img/og.jpg">
<script type="application/ld+json">{"@context":"https://schema.org","@type":"VideoObject","name":"Real Title",
"description":"What it is about.","uploadDate":"2023-12-06T10:11:12+00:00","duration":"PT1H2M3S",
"author":{"@type":"Person","name":"Some Channel"},"thumbnailUrl":["https://cdn.example/t/1.jpg"]}</script>
</head><body></body></html>"""

META_PAGE = """<html><head><title>Only Meta</title><meta property="og:title" content="Meta Title">
<meta name="author" content="Meta Author"><meta property="article:published_time" content="2021-02-03">
<meta property="og:description" content="desc"><meta property="og:image" content="//cdn.example/p.webp">
</head><body></body></html>"""


def test_page_metadata_prefers_ldjson_then_meta_tags():
    m = metadata.from_html(LD_PAGE, "https://site.example/v/1")
    assert (m.title, m.uploader, m.upload_date, m.description) == ("Real Title", "Some Channel", "20231206", "What it is about.")
    assert m.thumbnail == "https://cdn.example/t/1.jpg" and m.duration_s == 3723
    m2 = metadata.from_html(META_PAGE, "https://site.example/v/2")
    assert (m2.title, m2.uploader, m2.upload_date) == ("Meta Title", "Meta Author", "20210203")
    assert m2.thumbnail == "https://cdn.example/p.webp"  # scheme-relative made absolute
    assert not metadata.from_html("", "") and not metadata.from_html("<html><body>nothing</body></html>")


def test_fill_only_touches_gaps_and_records_what_came_from_the_page():
    info = {"title": "yt-dlp title", "uploader": "", "duration": 10}
    filled = metadata.fill(info, metadata.from_html(LD_PAGE))
    assert info["title"] == "yt-dlp title" and info["uploader"] == "Some Channel" and info["upload_date"] == "20231206"
    assert info["duration"] == 10 and set(filled) == {"uploader", "upload_date", "description", "thumbnail"}
    assert info["vidgrab_page_fields"] == sorted(filled)
    assert metadata.gaps({"uploader": "x"}) and not metadata.gaps({"channel": "c", "timestamp": 1})


def test_parse_date_shapes():
    assert metadata.parse_date("2023-12-06T10:11:12Z") == "20231206"
    assert metadata.parse_date("20231206") == "20231206" and metadata.parse_date("2023/12/06") == "20231206"
    assert metadata.parse_date("06.12.2023") == "20231206" and metadata.parse_date(1701856272) == "20231206"
    assert metadata.parse_date("2023-13-45") == "" and metadata.parse_date("soon") == ""


def test_show_name_site_label_and_dates():
    assert J.show_name({"uploader": "  Some  Channel "}) == "Some Channel"
    assert J.show_name({"uploader": "Creators", "uploader_id": "realname"}) == "realname"  # a page label is skipped
    assert J.title_of({"title": "b&#039;day &amp; co"}, "x.mp4") == "b'day & co"
    assert J.thumbnail_url({"thumbnail": "https://c.example/a.avif", "thumbnails": [
        {"url": "https://c.example/s.jpg", "width": 100}, {"url": "https://c.example/l.jpg", "width": 800},
        {"url": "https://c.example/x.avif", "width": 1600}]}) == "https://c.example/l.jpg"
    assert J.thumbnail_url({"thumbnail": "https://c.example/only.avif"}) == "https://c.example/only.avif"
    assert J.show_name({"channel": "Chan", "uploader": ""}) == "Chan"
    assert J.show_name({"title": "t"}, "https://www.tube.example/v/1") == "Tube"
    assert J.show_name({"title": "t", "webpage_url": "https://a.tube.co.uk/v/1"}) == "Tube"
    assert J.show_name({}, "http://127.0.0.1:8000/x") == "127.0.0.1"
    assert J.show_name(None) == J.UNSORTED
    fb = datetime(2026, 10, 17)
    assert J.when_of({"upload_date": "20231206"}, fb) == datetime(2023, 12, 6)
    assert J.when_of({"timestamp": 1701856272}, fb).date() == datetime(2023, 12, 6).date()
    assert J.when_of({"upload_date": "bad"}, fb) == fb


def test_file_name_is_windows_safe_and_bounded():
    n = J.file_name("Some: Channel", 2023, 7, "A/B title?" + "x" * 300, "mp4")
    assert n.startswith("Some_ Channel S2023E07 - A_B title_") and n.endswith(".mp4") and len(n) <= J.NAME_MAX
    assert J.file_name("S", 2023, 1, "", "mkv") == "S S2023E01 - Untitled.mkv"
    m = J.EP_RE.match(Path(n).stem)
    assert m and m.group("show") == "Some_ Channel" and m.group("ep") == "07"
    assert J.title_from_name(Path(n)) == m.group("title")
    assert J.title_from_name("Great Title [abc123] (2).mp4") == "Great Title"


def test_next_number_continues_after_existing_episodes(tmp_path: Path):
    sd = tmp_path / "Chan" / "Season 2023"
    sd.mkdir(parents=True)
    (sd / "Chan S2023E01 - a.mp4").write_bytes(b"x")
    (sd / "Chan S2023E07 - b.mkv").write_bytes(b"x")
    (sd / "Other S2023E09 - c.mp4").write_bytes(b"x")
    assert J.used_numbers(sd, "Chan") == {1, 7} and J.next_number(sd, "Chan") == 8
    assert J.next_number(tmp_path / "nope", "Chan") == 1


def test_nfo_contents_are_escaped_and_complete():
    ep = J.Episode("Chan & Co", 2023, 3, "T <1>", aired="2023-12-06", plot="p", studio="Tube", url="https://t.example/v?a=1&b=2",
                   extractor="tube", vid="v1", runtime_min=62)
    x = J.episode_nfo(ep)
    assert x.startswith('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<episodedetails>')
    for frag in ("<title>T &lt;1&gt;</title>", "<showtitle>Chan &amp; Co</showtitle>", "<season>2023</season>",
                 "<episode>3</episode>", "<aired>2023-12-06</aired>", "<studio>Tube</studio>", "<runtime>62</runtime>",
                 '<uniqueid type="vidgrab" default="true">tube:v1</uniqueid>',
                 '<uniqueid type="url" default="false">https://t.example/v?a=1&amp;b=2</uniqueid>', "<lockdata>true</lockdata>"):
        assert frag in x, frag
    t = J.tvshow_nfo("Chan & Co", "Videos by Chan & Co on Tube.", "Tube")
    assert "<tvshow>" in t and "<title>Chan &amp; Co</title>" in t and "<studio>Tube</studio>" in t


def test_place_files_the_video_with_its_sidecars_and_show_files(tmp_path: Path):
    root = tmp_path / "out"
    stage = root / ".vidgrab" / "incoming" / "item-1"
    stage.mkdir(parents=True)
    v = stage / "Some Title [v1].mp4"
    v.write_bytes(b"\0" * 1000)
    (stage / "Some Title [v1].jpg").write_bytes(JPEG)
    info = {"id": "v1", "extractor": "tube", "title": "Some Title", "uploader": "Chan", "upload_date": "20230506",
            "description": "About it.", "webpage_url": "https://tube.example/v/v1", "duration": 125}
    (stage / "Some Title [v1].info.json").write_text(json.dumps(info), encoding="utf-8")
    placed = J.place(v, info, root, thumb=stage / "Some Title [v1].jpg", info_json=stage / "Some Title [v1].info.json",
                     fetch_art=False)
    assert placed.video == root / "Chan" / "Season 2023" / "Chan S2023E01 - Some Title.mp4" and placed.video.is_file()
    assert not v.exists()
    assert placed.new_show and placed.show == "Chan" and placed.season == 2023 and placed.number == 1
    base = placed.video.with_suffix("")
    assert placed.nfo == Path(str(base) + ".nfo") and "<aired>2023-05-06</aired>" in placed.nfo.read_text(encoding="utf-8")
    assert "<runtime>2</runtime>" in placed.nfo.read_text(encoding="utf-8")
    assert placed.thumb == Path(str(base) + "-thumb.jpg") and placed.thumb.read_bytes() == JPEG
    assert placed.info_json == Path(str(base) + ".info.json") and json.loads(placed.info_json.read_text(encoding="utf-8"))["id"] == "v1"
    assert (root / "Chan" / "tvshow.nfo").is_file() and (root / "Chan" / "poster.jpg").read_bytes() == JPEG
    assert not any(stage.iterdir())  # everything moved out of staging
    assert J.index_find(root, "v1") == placed.video and J.index_find(root, "nope") is None
    # a second video of the same show and year gets E02, no tvshow.nfo rewrite, no poster change
    v2 = stage / "Another [v2].mp4"
    v2.write_bytes(b"\0" * 10)
    p2 = J.place(v2, {"id": "v2", "title": "Another", "uploader": "Chan", "upload_date": "20231231"}, root, fetch_art=False)
    assert p2.video.name == "Chan S2023E02 - Another.mp4" and not p2.new_show
    # the sidecars are what delete_files removes with the video
    assert set(J.sidecars_of(placed.video)) == {placed.nfo, placed.thumb, placed.info_json}
    assert delete_files([str(placed.video)]) == (1, []) and not placed.nfo.exists() and not placed.thumb.exists()
    assert p2.nfo.is_file()  # only E01's own files went


def test_place_without_metadata_goes_to_unsorted_with_the_file_date(tmp_path: Path):
    root = tmp_path / "out"
    (root / "x").mkdir(parents=True)
    v = root / "x" / "Loose clip [abc].mp4"
    v.write_bytes(b"\0" * 10)
    old = time.mktime((2022, 3, 4, 5, 6, 7, 0, 0, -1))
    os.utime(v, (old, old))
    p = J.place(v, None, root, studio="Tube", fetch_art=False)
    assert p.video == root / J.UNSORTED / "Season 2022" / "_Unsorted S2022E01 - Loose clip.mp4"
    x = p.nfo.read_text(encoding="utf-8")
    assert "<aired>2022-03-04</aired>" in x and "<studio>Tube</studio>" in x and "<title>Loose clip</title>" in x
    assert not (root / J.UNSORTED / "poster.jpg").exists() and (root / J.UNSORTED / "tvshow.nfo").is_file()


def _fake_probe(path, min_duration_s=30, allow_short=False):
    size = Path(path).stat().st_size
    if size < 200:
        return Probe(True, "", 2.0, 320, 240, has_video=True)
    if Path(path).name.startswith("broken"):
        return Probe(False, "ffprobe: Invalid data found when processing input")
    return Probe(True, "", 600.0, 1280, 720, has_video=True)


def _tree(root: Path) -> dict:
    (root / "site.example").mkdir(parents=True)
    (root / "other.example").mkdir()
    a = root / "site.example" / "Clip A [a1].mp4"
    a.write_bytes(b"\0" * 5000)
    (root / "site.example" / "Clip A [a1].jpg").write_bytes(JPEG)
    (root / "site.example" / "Clip A [a1].info.json").write_text(json.dumps(
        {"id": "a1", "extractor": "site", "title": "Clip A", "uploader": "Chan", "upload_date": "20230506",
         "webpage_url": "https://site.example/v/a1", "description": "A."}), encoding="utf-8")
    b = root / "site.example" / "Clip B [b2].mp4"
    b.write_bytes(b"\0" * 4000)
    (root / "site.example" / "Clip B [b2].info.json").write_text(json.dumps(
        {"id": "b2", "extractor": "site", "title": "Clip B", "uploader": "Chan", "upload_date": "20230102",
         "webpage_url": "https://site.example/v/b2"}), encoding="utf-8")
    c = root / "other.example" / "No Meta [c3].mp4"
    c.write_bytes(b"\0" * 3000)
    old = time.mktime((2022, 3, 4, 5, 6, 7, 0, 0, -1))
    os.utime(c, (old, old))
    d = root / "other.example" / "dup of A [a1].mp4"
    d.write_bytes(b"\0" * 5000)
    t = root / "other.example" / "tiny [t9].mp4"
    t.write_bytes(b"\0" * 100)
    br = root / "other.example" / "broken [z].mp4"
    br.write_bytes(b"<html>" + b"\0" * 1000)
    (root / "VidGrab-favorites.txt").write_text("# favorites\nClip A [a1].mp4\n", encoding="utf-8")
    return {"a": a, "b": b, "c": c, "d": d, "t": t, "br": br}


def test_organizer_plan_apply_rerun_and_undo(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(organize.probe, "verify_file", _fake_probe)
    root = tmp_path / "out"
    f = _tree(root)
    entries = organize.plan(root, LAYOUT_SHOWS)
    by = {e.path: e for e in entries}
    assert by[f["a"]].action == organize.MOVE and by[f["a"]].dest.number == 2  # May after January
    assert by[f["b"]].action == organize.MOVE and by[f["b"]].dest.number == 1
    assert by[f["b"]].dest_path == root / "Chan" / "Season 2023" / "Chan S2023E01 - Clip B.mp4"
    assert by[f["c"]].action == organize.MOVE and by[f["c"]].dest.show == J.UNSORTED and by[f["c"]].dest.season == 2022
    assert by[f["d"]].action == organize.DUPLICATE and "Clip A" in by[f["d"]].why
    assert by[f["t"]].action == organize.LEFTOVER and "preview" in by[f["t"]].why
    assert by[f["br"]].action == organize.LEFTOVER and "not a playable" in by[f["br"]].why
    plan_csv = organize.write_plan(root, entries)
    assert plan_csv == root / ".vidgrab" / "plan.csv" and "Chan S2023E01 - Clip B.mp4" in plan_csv.read_text(encoding="utf-8-sig")
    # dry run touched nothing but the plan
    assert all(p.is_file() for p in f.values())

    r = organize.apply(root, entries, LAYOUT_SHOWS, fetch_art=False, log=lambda m: None)
    assert r["done"] == {organize.MOVE: 3, organize.NFO: 0, organize.LEFTOVER: 2, organize.DUPLICATE: 1} and not r["errors"]
    season = root / "Chan" / "Season 2023"
    a_new = season / "Chan S2023E02 - Clip A.mp4"
    assert a_new.is_file() and (season / "Chan S2023E01 - Clip B.mp4").is_file()
    assert (season / "Chan S2023E02 - Clip A-thumb.jpg").read_bytes() == JPEG
    assert (season / "Chan S2023E02 - Clip A.info.json").is_file() and not (root / "site.example").exists()
    nfo = (season / "Chan S2023E01 - Clip B.nfo").read_text(encoding="utf-8")
    assert "<episode>1</episode>" in nfo and "<aired>2023-01-02</aired>" in nfo and "<studio>Site</studio>" in nfo
    assert (root / "Chan" / "tvshow.nfo").is_file() and (root / "Chan" / "poster.jpg").read_bytes() == JPEG
    assert (root / J.UNSORTED / "Season 2022" / "_Unsorted S2022E01 - No Meta.mp4").is_file()
    assert (root / ".vidgrab" / "leftovers" / "duplicates" / "other.example" / "dup of A [a1].mp4").is_file()
    assert (root / ".vidgrab" / "leftovers" / "other.example" / "tiny [t9].mp4").is_file()
    assert not (root / "other.example").exists() and set(r["pruned"]) == {root / "site.example", root / "other.example"}
    assert "Chan S2023E02 - Clip A.mp4" in (root / "VidGrab-favorites.txt").read_text(encoding="utf-8")
    manifest = (root / ".vidgrab" / "manifest.csv").read_text(encoding="utf-8")
    assert str(a_new) in manifest and manifest.count(organize.MOVE) >= 3

    # the library scan sees the filed videos with their episode titles and the show as the "site"
    monkeypatch.setattr(library.probe, "verify_file", _fake_probe)
    rows = {Path(r.file).name: r for r in library.scan(root, per_site_folder=True)}
    assert set(rows) == {"Chan S2023E01 - Clip B.mp4", "Chan S2023E02 - Clip A.mp4", "_Unsorted S2022E01 - No Meta.mp4"}
    assert rows["Chan S2023E01 - Clip B.mp4"].title == "Clip B" and rows["Chan S2023E01 - Clip B.mp4"].site == "Chan"

    # re-run: everything is already in place, nothing to do
    again = organize.plan(root, LAYOUT_SHOWS)
    assert {e.action for e in again} == {organize.SKIP}
    # a filed video that lost its .nfo gets it back without moving
    (season / "Chan S2023E01 - Clip B.nfo").unlink()
    again = organize.plan(root, LAYOUT_SHOWS)
    fix = [e for e in again if e.action == organize.NFO]
    assert len(fix) == 1 and fix[0].path.name == "Chan S2023E01 - Clip B.mp4"
    organize.apply(root, again, LAYOUT_SHOWS, fetch_art=False, log=lambda m: None)
    assert (season / "Chan S2023E01 - Clip B.nfo").is_file() and (season / "Chan S2023E01 - Clip B.mp4").is_file()

    # undo puts every file back where it was
    u = organize.undo(root, log=lambda m: None)
    assert u["undone"] == 6 and not u["errors"]
    assert all(p.is_file() for p in f.values())
    assert (root / "site.example" / "Clip A [a1].jpg").is_file() and (root / "site.example" / "Clip A [a1].info.json").is_file()
    assert not (root / "Chan").exists() and not (root / J.UNSORTED).exists()
    assert not (root / ".vidgrab" / "manifest.csv").exists()


def test_build_cmd_sidecar_flags_follow_the_layout(tmp_path: Path):
    plain = build_cmd(STEP_DIRECT, "https://tube.example/v/1", Settings(), tmp_path, tmp_path)
    assert "--no-write-info-json" in plain and "--write-info-json" not in plain
    side = build_cmd(STEP_DIRECT, "https://tube.example/v/1", Settings(), tmp_path, tmp_path, sidecars=True)
    assert "--write-info-json" in side and "--write-thumbnail" in side
    assert side[side.index("--convert-thumbnails") + 1] == "jpg" and "--no-write-info-json" not in side
    s = Settings(output_root=tmp_path)
    assert s.filing and s.download_dir("https://tube.example/v/1", 7) == tmp_path / ".vidgrab" / "incoming" / "item-7"
    s2 = Settings(output_root=tmp_path, layout=LAYOUT_SITES)
    assert not s2.filing and s2.download_dir("https://tube.example/v/1", 7) == tmp_path / "tube.example"


def test_library_walks_both_layouts_but_not_hidden_folders(monkeypatch, tmp_path: Path):
    root = tmp_path / "out"
    (root / "Chan" / "Season 2024").mkdir(parents=True)
    (root / "tube.example").mkdir()
    (root / ".vidgrab" / "incoming" / "item-1").mkdir(parents=True)
    (root / "Chan" / "Season 2024" / "Chan S2024E01 - Ep.mp4").write_bytes(b"\0" * 500)
    (root / "tube.example" / "Old [id1].mp4").write_bytes(b"\0" * 500)
    (root / "Top [id2].mp4").write_bytes(b"\0" * 500)
    (root / ".vidgrab" / "incoming" / "item-1" / "staged [id3].mp4").write_bytes(b"\0" * 500)
    files = library.video_files(root, True)
    assert [p.name for p in files] == ["Top [id2].mp4", "Chan S2024E01 - Ep.mp4", "Old [id1].mp4"]
    monkeypatch.setattr(library.probe, "verify_file", _fake_probe)
    rows = {Path(r.file).name: r for r in library.scan(root, True)}
    assert rows["Chan S2024E01 - Ep.mp4"].site == "Chan" and rows["Chan S2024E01 - Ep.mp4"].title == "Ep"
    assert rows["Old [id1].mp4"].site == "tube.example" and rows["Old [id1].mp4"].title == "Old"


def test_download_image_writes_images_and_refuses_html(tmp_path: Path):
    """The thumbnail fallback (an image URL from the info) must really save the file; HTML answers are refused."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            body, ct = (JPEG, "image/jpeg") if self.path.startswith("/pic") else (b"<html>no</html>", "text/html")
            self.send_response(200)
            self.send_header("Content-Type", ct)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        got = metadata.download_image(f"{base}/pic/original_", tmp_path / "in" / "t.img", f"{base}/page")
        assert got == tmp_path / "in" / "t.img" and got.read_bytes() == JPEG
        assert metadata.download_image(f"{base}/page", tmp_path / "no.img") is None and not (tmp_path / "no.img").exists()
        # place() uses it when no picture came with the file: the info's thumbnail URL becomes -thumb.jpg and poster.jpg
        root = tmp_path / "out"
        v = root / ".vidgrab" / "incoming" / "item-3" / "clip [c1].mp4"
        v.parent.mkdir(parents=True)
        v.write_bytes(b"\0" * 10)
        info = {"id": "c1", "title": "Clip", "uploader": "Chan", "upload_date": "20240101", "webpage_url": f"{base}/page",
                "thumbnail": f"{base}/pic/original_", "channel_url": ""}
        placed = J.place(v, info, root, fetch_art=True)
        assert placed.thumb is not None and placed.thumb.read_bytes() == JPEG and (root / "Chan" / "poster.jpg").is_file()
    finally:
        srv.shutdown()
        srv.server_close()


def test_movie_nfo_carries_details_and_people():
    m = J.movie_of({"description": "About.", "uploader": "Chan", "cast": ["Ann", "Bob"], "categories": ["Cat A"],
                    "tags": ["t1", "t2"]}, "T & co", datetime(2023, 12, 6), "Tube", "https://t.example/v?a=1&b=2", "tube",
                   "v1", 62, datetime(2026, 10, 17, 12, 0, 0))
    x = J.movie_nfo(m)
    for frag in ("<movie>", "<title>T &amp; co</title>", "<tagline>Uploaded by Chan to Tube</tagline>", "<plot>About.</plot>",
                 "<premiered>2023-12-06</premiered>", "<year>2023</year>", "<runtime>62</runtime>", "<studio>Tube</studio>",
                 "<genre>Cat A</genre>", "<tag>t1</tag>", "<tag>Tube</tag>", "<name>Chan</name>", "<role>Uploader</role>",
                 "<name>Ann</name>", "<role>Performer</role>", '<uniqueid type="vidgrab" default="true">tube:v1</uniqueid>',
                 '<uniqueid type="url" default="false">https://t.example/v?a=1&amp;b=2</uniqueid>',
                 "<dateadded>2026-10-17 12:00:00</dateadded>", "<lockdata>true</lockdata>"):
        assert frag in x, frag
    assert J.movie_of({}, "t", datetime(2020, 1, 1), "", "", "", "", None, datetime(2020, 1, 1)).tagline == ""


def test_place_flat_keeps_the_name_and_writes_movie_sidecars(tmp_path: Path):
    root = tmp_path / "out"
    stage = root / ".vidgrab" / "incoming" / "item-1"
    stage.mkdir(parents=True)
    v = stage / "Some Title [v1].mp4"
    v.write_bytes(b"\0" * 1000)
    (stage / "Some Title [v1].jpg").write_bytes(JPEG)
    (stage / "Some Title [v1].info.json").write_text("{}", encoding="utf-8")
    info = {"id": "v1", "extractor": "tube", "title": "Some Title", "uploader": "Chan", "upload_date": "20230506",
            "description": "About it.", "webpage_url": "https://tube.example/v/v1", "duration": 125}
    p = J.place_flat(v, info, root, thumb=stage / "Some Title [v1].jpg", info_json=stage / "Some Title [v1].info.json",
                     fetch_art=False)
    assert p.video == root / "Some Title [v1].mp4" and p.video.is_file() and not v.exists()
    assert p.nfo == root / "Some Title [v1].nfo" and p.thumb == root / "Some Title [v1]-poster.jpg"
    assert (root / "Some Title [v1]-fanart.jpg").read_bytes() == JPEG and p.thumb.read_bytes() == JPEG
    x = p.nfo.read_text(encoding="utf-8")
    assert "<movie>" in x and "<premiered>2023-05-06</premiered>" in x and "<studio>Tube</studio>" in x and "<runtime>2</runtime>" in x
    assert json.loads((root / "Some Title [v1].info.json").read_text(encoding="utf-8"))["id"] == "v1" and not any(stage.iterdir())
    assert J.index_find(root, "v1") == p.video
    assert set(J.sidecars_of(p.video)) == {p.nfo, p.thumb, root / "Some Title [v1]-fanart.jpg", root / "Some Title [v1].info.json"}
    # a second file with the same name is not overwritten; the sidecars are rewritten in place on keep_place
    v2 = stage / "Some Title [v1].mp4"
    v2.write_bytes(b"\0" * 10)
    p2 = J.place_flat(v2, {"id": "v1", "title": "Some Title"}, root, fetch_art=False)
    assert p2.video == root / "Some Title [v1] (2).mp4" and p.video.stat().st_size == 1000
    p3 = J.place_flat(p.video, info, root, fetch_art=False, keep_place=True)
    assert p3.video == p.video and p3.nfo.is_file()


def test_organizer_flat_from_site_folders_and_from_the_shows_tree(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(organize.probe, "verify_file", _fake_probe)
    monkeypatch.setattr(library.probe, "verify_file", _fake_probe)
    root = tmp_path / "out"
    f = _tree(root)
    # first into the shows tree (an earlier run), then flat: the original download names come back
    organize.apply(root, organize.plan(root, LAYOUT_SHOWS), LAYOUT_SHOWS, fetch_art=False, log=lambda m: None)
    assert (root / "Chan" / "Season 2023" / "Chan S2023E02 - Clip A.mp4").is_file()
    entries = organize.plan(root)
    moves = {e.dest_path.name: e for e in entries if e.action == organize.MOVE}
    assert set(moves) == {"Clip A [a1].mp4", "Clip B [b2].mp4", "No Meta [c3].mp4"}
    assert moves["Clip A [a1].mp4"].in_shows and moves["No Meta [c3].mp4"].studio == "Other"
    assert all(e.action == organize.SKIP for e in entries if e.action not in (organize.MOVE,))  # leftovers stay put
    r = organize.apply(root, entries, fetch_art=False, log=lambda m: None)
    assert r["done"][organize.MOVE] == 3 and not r["errors"]
    a = root / "Clip A [a1].mp4"
    assert a.is_file() and (root / "Clip A [a1]-poster.jpg").read_bytes() == JPEG and (root / "Clip A [a1]-fanart.jpg").is_file()
    x = (root / "Clip A [a1].nfo").read_text(encoding="utf-8")
    assert "<movie>" in x and "<title>Clip A</title>" in x and "<premiered>2023-05-06</premiered>" in x and "<name>Chan</name>" in x
    y = (root / "No Meta [c3].nfo").read_text(encoding="utf-8")
    assert "<title>No Meta</title>" in y and "<premiered>2022-03-04</premiered>" in y and "<studio>Other</studio>" in y
    assert not (root / "Chan").exists() and not (root / J.UNSORTED).exists()  # show folders and their files are gone
    assert not [q for q in root.iterdir() if q.is_dir() and not q.name.startswith(".")]
    assert sorted(q.name for q in root.glob("*.nfo")) == ["Clip A [a1].nfo", "Clip B [b2].nfo", "No Meta [c3].nfo"]
    # re-run: nothing to do; a lost .nfo is rewritten in place
    assert {e.action for e in organize.plan(root)} == {organize.SKIP}
    (root / "Clip B [b2].nfo").unlink()
    again = organize.plan(root)
    assert [e.path.name for e in again if e.action == organize.NFO] == ["Clip B [b2].mp4"]
    organize.apply(root, again, fetch_art=False, log=lambda m: None)
    assert (root / "Clip B [b2].nfo").is_file() and (root / "Clip B [b2].mp4").is_file()
    # the library scan shows them with their titles
    rows = {Path(r.file).name: r for r in library.scan(root, True)}
    assert rows["Clip A [a1].mp4"].title == "Clip A"
    # undo rolls the whole manifest back: the flat run, then the shows run, to the original site folders
    u = organize.undo(root, log=lambda m: None)
    assert u["undone"] == 9 and not u["errors"]
    assert all(p.is_file() for p in f.values()) and not a.exists() and not (root / "Chan").exists()
    assert not (root / "Clip A [a1].nfo").exists() and not (root / "Clip A [a1]-poster.jpg").exists()
    assert (root / "site.example" / "Clip A [a1].jpg").is_file() and (root / "site.example" / "Clip A [a1].info.json").is_file()


def test_organizer_flat_straight_from_site_folders(monkeypatch, tmp_path: Path):
    monkeypatch.setattr(organize.probe, "verify_file", _fake_probe)
    root = tmp_path / "out"
    f = _tree(root)
    entries = organize.plan(root)
    by = {e.path: e for e in entries}
    assert by[f["a"]].dest_path == root / "Clip A [a1].mp4" and by[f["c"]].dest_path == root / "No Meta [c3].mp4"
    assert by[f["d"]].action == organize.DUPLICATE and by[f["t"]].action == organize.LEFTOVER
    r = organize.apply(root, entries, fetch_art=False, log=lambda m: None)
    assert r["done"] == {organize.MOVE: 3, organize.NFO: 0, organize.LEFTOVER: 2, organize.DUPLICATE: 1}
    assert not (root / "site.example").exists() and not (root / "other.example").exists()
    assert "Clip A [a1].mp4" in (root / "VidGrab-favorites.txt").read_text(encoding="utf-8")
    u = organize.undo(root, log=lambda m: None)
    assert u["undone"] == 6 and all(p.is_file() for p in f.values())
    assert (root / "site.example" / "Clip A [a1].jpg").is_file() and not list(root.glob("*.nfo"))
