"""Quality picker: format string with graceful fallback, label parsing, manifest fallback, honest result label."""
from pathlib import Path

import pytest

from vidgrab.core import quality as Q
from vidgrab.core.model import Item, Settings
from vidgrab.ladder import engine
from vidgrab.ladder.ytdlp import STEP_DIRECT, build_cmd
from vidgrab.sniff import manifest

MASTER = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360
v360.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2500000,RESOLUTION=1280x720
v720.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=1920x1080
v1080.m3u8
"""


@pytest.mark.parametrize("label,expected", [
    ("Best", (None, False)), ("", (None, False)), ("2160p", (2160, False)), ("720", (720, False)),
    ("Audio only", (None, True)),
])
def test_parse_labels(label, expected):
    assert Q.parse(label) == expected
    assert Q.label(*expected) == (label if label not in ("", "720") else {"": "Best", "720": "720p"}[label])


def test_format_string_falls_back_to_best_overall():
    assert Q.format_args(1080, False)[1] == "bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b"
    assert Q.format_args(None, False)[1] == "bv*+ba/b"
    assert Q.format_args(None, True)[:2] == ["-f", "ba/b"]


def _load_height_hint_plugin():
    """Import VidGrab's yt-dlp plugin from assets/ with a stand-in for yt_dlp (not installed in the venv)."""
    import importlib.util
    import sys
    import types

    from vidgrab.core import bins
    if "yt_dlp.postprocessor.common" not in sys.modules:
        class PostProcessor:
            def __init__(self, downloader=None):
                self._downloader = downloader

            def to_screen(self, *a, **k):
                pass

        mods = {n: types.ModuleType(n) for n in ("yt_dlp", "yt_dlp.postprocessor", "yt_dlp.postprocessor.common")}
        mods["yt_dlp.postprocessor.common"].PostProcessor = PostProcessor
        sys.modules.update(mods)
    path = bins.plugin_dir() / "vidgrab" / "yt_dlp_plugins" / "postprocessor" / "vidgrab_heighthint.py"
    spec = importlib.util.spec_from_file_location("vidgrab_heighthint", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_height_hint_plugin_fills_heights_from_names_and_resorts():
    mod = _load_height_hint_plugin()
    formats = [  # a site whose extractor only reads '-1080p.mp4': the '_60fps' files come with no height
        {"format_id": "x-1080p_60fps", "url": "https://c/x-1080p_60fps.mp4"},
        {"format_id": "x-360p_60fps", "url": "https://c/x-360p_60fps.mp4"},
        {"format_id": "240p", "url": "https://c/x-240p.mp4", "height": 240},
        {"format_id": "hls-2", "url": "https://c/v/1920x1080/index.m3u8"},
        {"format_id": "audio", "url": "https://c/a-720p.m4a", "vcodec": "none"},   # audio: left alone
        {"format_id": "1720p", "url": "https://c/clip.mp4"},                       # not a height token
    ]
    assert mod.fill_heights(formats) == 3
    assert [f.get("height") for f in formats] == [1080, 360, 240, 1080, None, None]
    assert formats[0]["resolution"] == "1080p" and formats[3]["width"] == 1920 and formats[3]["resolution"] == "1920x1080"
    assert mod.hint("v_720p.mp4") == (None, 720) and mod.hint("x1720px") == (None, None) and mod.hint("") == (None, None)
    assert mod.hint("thumbs/320x50/x.mp4") == (None, None)  # not a video height

    class DL:
        sorted_ = False

        def sort_formats(self, info):
            self.sorted_ = True

    dl = DL()
    pp = mod.VidGrabHeightHintPP(dl)
    info = {"formats": [{"format_id": "a-720p", "url": "u"}]}
    assert pp.run(info) == ([], info) and info["formats"][0]["height"] == 720 and dl.sorted_
    dl.sorted_ = False
    pp.run({"formats": [{"format_id": "137", "height": 1080, "url": "u"}]})
    assert not dl.sorted_  # nothing to fill: yt-dlp's own order stands


def test_build_cmd_loads_the_height_hint_plugin(tmp_path):
    from vidgrab.core import bins
    cmd = build_cmd(STEP_DIRECT, "https://tube.example/v/1", Settings(), tmp_path, tmp_path)
    assert cmd[cmd.index("--plugin-dirs") + 1] == str(bins.plugin_dir())
    assert cmd[cmd.index("--use-postprocessor") + 1] == "VidGrabHeightHint:when=pre_process"
    assert (bins.plugin_dir() / "vidgrab" / "yt_dlp_plugins" / "postprocessor" / "vidgrab_heighthint.py").is_file()


def test_build_cmd_uses_item_quality_over_settings(tmp_path):
    s = Settings(max_height=2160)
    item = Item(url="https://example.com/v", quality="480p")
    eff = Q.effective(s, item)
    assert (eff.max_height, eff.audio_only) == (480, False)
    cmd = build_cmd(STEP_DIRECT, item.url, eff, tmp_path, tmp_path)
    assert cmd[cmd.index("-f") + 1].startswith("bv*[height<=480]")
    assert Q.effective(s, Item(url="https://example.com/v")) is s  # no override -> the Settings default
    ctx = engine.Context(s, session=None)
    assert engine.for_item(ctx, item).settings.max_height == 480 and ctx.settings.max_height == 2160


def test_manifest_variant_up_to_height_else_best_overall():
    assert manifest.pick_variant(MASTER, "https://h/", 720) == ("https://h/v720.m3u8", 720)
    assert manifest.pick_variant(MASTER, "https://h/", 480) == ("https://h/v360.m3u8", 360)   # best below
    assert manifest.pick_variant(MASTER, "https://h/", 240) == ("https://h/v1080.m3u8", 1080)  # none fit -> best overall
    assert manifest.pick_variant(MASTER, "https://h/", None) == ("https://h/v1080.m3u8", 1080)


def test_direct_candidates_ordered_by_resolution_hint():
    hints = [("a_1080p.mp4", 1080), ("b_720.mp4", None), ("c.mp4", None), ("d_480p.mp4", 480)]
    hints = [(u, h or Q.height_hint(u)) for u, h in hints]
    order = Q.order_for(hints, 720)
    assert [hints[i][0] for i in order] == ["b_720.mp4", "d_480p.mp4", "c.mp4", "a_1080p.mp4"]
    assert Q.order_for(hints, None) == [0, 1, 2, 3]


def test_actual_label_is_honest_about_fallback():
    assert Q.actual_label(Item(url="u", quality="2160p", resolution="1920x1080")) == "1080p (asked 2160p)"
    assert Q.actual_label(Item(url="u", quality="1080p", resolution="1920x1080")) == "1080p"
    assert Q.actual_label(Item(url="u", quality="1080p", resolution="1920x1088")) == "1088p"
    assert Q.actual_label(Item(url="u", quality="Audio only", resolution="")) == "audio"
    assert Q.actual_label(Item(url="u", resolution="640x360"), Settings(max_height=720)) == "360p (asked 720p)"
    assert Q.actual_label(Item(url="u", resolution="")) == ""
