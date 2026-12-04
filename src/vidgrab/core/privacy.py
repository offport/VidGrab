"""Incognito session: one private temp dir per run, wiped on exit and after a crash.

VidGrab is always incognito: nothing else is written, no queue, settings or logs.
"""
from __future__ import annotations

import atexit
import os
import shutil
import tempfile
import time
from pathlib import Path

PREFIX = "vidgrab-"
PID_FILE = ".owner-pid"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _rmtree(path: Path, tries: int = 5) -> None:
    for i in range(tries):
        shutil.rmtree(path, ignore_errors=True)
        if not path.exists():
            return
        time.sleep(0.2 * (i + 1))  # Windows may hold handles briefly after a kill


def wipe_stale(root: str | None = None) -> list[Path]:
    """Remove session dirs left by crashed runs (owner process no longer alive)."""
    wiped = []
    for d in Path(root or tempfile.gettempdir()).glob(PREFIX + "*"):
        if not d.is_dir() or d.name.startswith(PREFIX + "bins-"):
            continue
        try:
            pid = int((d / PID_FILE).read_text().strip())
        except (OSError, ValueError):
            pid = 0
        if not _pid_alive(pid):
            _rmtree(d)
            wiped.append(d)
    return wiped


def default_state_dir() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "VidGrab"


class PrivateSession:
    def __init__(self, temp_root: str | None = None):
        wipe_stale(temp_root)
        self.dir = Path(tempfile.mkdtemp(prefix=PREFIX, dir=temp_root))
        (self.dir / PID_FILE).write_text(str(os.getpid()))
        self.closed = False
        atexit.register(self.close)

    def subdir(self, name: str) -> Path:
        p = self.dir / name
        p.mkdir(parents=True, exist_ok=True)
        return p

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            _rmtree(self.dir)

    def __enter__(self) -> "PrivateSession":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
