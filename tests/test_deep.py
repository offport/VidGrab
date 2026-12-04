"""Deep mode (headless capture) orchestration: command shape + the step's handling of captured URLs.

The browser subprocess and the download are stubbed, so these run offline with no QtWebEngine.
"""
import threading
import types
from pathlib import Path

from vidgrab.core.model import Item, Settings
from vidgrab.ladder import classify as C
from vidgrab.ladder.outcome import StepOutcome
from vidgrab.sniff import step


class _Session:
    def __init__(self, tmp: Path):
        self._tmp = tmp

    def subdir(self, name: str) -> Path:
        p = self._tmp / name
        p.mkdir(parents=True, exist_ok=True)
        return p


class _Ctx:
    def __init__(self, tmp: Path):
        self.settings = Settings(deep_timeout_s=15)
        self.session = _Session(tmp)
        self.stop = threading.Event()

    def log(self, item, msg): pass
    def progress(self, item): pass
    def _call(self, *a): pass


def _canned(stdout: str):
    return lambda *a, **k: types.SimpleNamespace(stdout=stdout, returncode=0)


def test_deep_cmd_shape(monkeypatch):
    monkeypatch.setattr(step.sys, "frozen", False, raising=False)
    assert step._deep_cmd("U", 45)[-4:] == ["--deep-capture", "U", "--timeout", "45"]
    assert "-m" in step._deep_cmd("U", 45)                      # dev: python -m vidgrab
    monkeypatch.setattr(step.sys, "frozen", True, raising=False)
    frozen = step._deep_cmd("U", 45)
    assert frozen[0] == step.sys.executable and "-m" not in frozen  # frozen: re-exec the app itself


def test_deep_reports_no_video_when_capture_empty(monkeypatch, tmp_path):
    monkeypatch.setattr(step.subprocess, "run", _canned('{"urls": []}'))
    out = step.deep(Item(url="https://example.test/v"), _Ctx(tmp_path))
    assert not out.ok and out.blocker.status == C.NO_VIDEO


def test_deep_downloads_captured_url_and_labels_method(monkeypatch, tmp_path):
    monkeypatch.setattr(step.subprocess, "run",
                        _canned('{"urls": ["https://cdn.example.test/media/clip-42.mp4"]}'))
    seen = {}
    def fake_try(self, c, page):
        seen["url"] = c.url
        return StepOutcome(True, file="/tmp/clip.mp4", method=step.STEP_SNIFF)
    monkeypatch.setattr(step._Run, "_try", fake_try)
    out = step.deep(Item(url="https://example.test/v"), _Ctx(tmp_path))
    assert out.ok
    assert out.method == step.STEP_DEEP          # relabelled from the generic sniff download
    assert seen["url"] == "https://cdn.example.test/media/clip-42.mp4"


def test_deep_malformed_output_is_not_fatal(monkeypatch, tmp_path):
    monkeypatch.setattr(step.subprocess, "run", _canned("not json at all"))
    out = step.deep(Item(url="https://example.test/v"), _Ctx(tmp_path))
    assert not out.ok and out.blocker.status == C.NO_VIDEO
