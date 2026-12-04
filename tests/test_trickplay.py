"""Trick play: the thumbnail plan and the ffmpeg command (pure parts; no Qt event loop needed)."""
from pathlib import Path

from vidgrab.ui import trickplay as T


def test_plan_short_file_has_one_thumb_per_two_seconds():
    p = T.plan(30)
    assert p.count == 15 and abs(p.interval_s - 2.0) < 1e-9 and p.rows == 2


def test_plan_long_file_is_capped_and_covers_the_whole_duration():
    p = T.plan(3 * 3600)
    assert p.count == T.MAX_THUMBS and p.rows == 12
    assert abs(p.interval_s * p.count - 3 * 3600) < 1e-6
    assert p.index_for(0) == 0 and p.index_for(3 * 3600) == T.MAX_THUMBS - 1
    assert p.index_for(-5) == 0


def test_index_for_maps_time_to_cell():
    p = T.plan(100)  # 50 thumbs, 2 s each
    assert p.index_for(0.5) == 0 and p.index_for(2.0) == 1 and p.index_for(99.9) == 49


def test_ffmpeg_cmd_decodes_keyframes_only_and_tiles(tmp_path: Path):
    p = T.plan(600)
    cmd = T.ffmpeg_cmd(tmp_path / "v.mp4", tmp_path / "s.jpg", p)
    assert cmd[cmd.index("-skip_frame") + 1] == "nokey"
    vf = cmd[cmd.index("-vf") + 1]
    assert f"tile={p.cols}x{p.rows}" in vf and f"scale={T.THUMB_W}:{T.THUMB_H}" in vf and "fps=1/" in vf
    assert cmd[-1].endswith("s.jpg") and "-frames:v" in cmd
