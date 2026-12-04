"""Run a tool with a timeout, line callback, stop event and a process-TREE kill."""
from __future__ import annotations

import os
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass
class ProcResult:
    returncode: int | None
    output: str
    timed_out: bool = False
    stopped: bool = False


def kill_tree(p: subprocess.Popen) -> None:
    if p.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True,
                       creationflags=NO_WINDOW)
    else:
        p.kill()
    try:
        p.wait(timeout=10)
    except subprocess.TimeoutExpired:
        p.kill()


def run(cmd: list[str], timeout: float, on_line: Callable[[str], None] | None = None,
        stop: threading.Event | None = None, cwd: str | None = None,
        hard_cap: float = 6 * 3600) -> ProcResult:
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         text=True, encoding="utf-8", errors="replace", bufsize=1,
                         creationflags=NO_WINDOW, cwd=cwd)
    lines: list[str] = []
    last = [time.monotonic()]

    def pump() -> None:
        assert p.stdout
        for line in p.stdout:
            line = line.rstrip("\r\n")
            lines.append(line)
            last[0] = time.monotonic()
            if on_line:
                try:
                    on_line(line)
                except Exception:  # a UI callback must never kill the reader
                    pass

    t = threading.Thread(target=pump, daemon=True)
    t.start()
    # `timeout` is a stall timeout: any output (e.g. progress) resets it, so long
    # healthy downloads are not killed; `hard_cap` bounds the whole step.
    start = time.monotonic()
    timed_out = stopped = False
    while p.poll() is None:
        if stop is not None and stop.is_set():
            stopped = True
            kill_tree(p)
            break
        now = time.monotonic()
        if now - last[0] > timeout or now - start > hard_cap:
            timed_out = True
            kill_tree(p)
            break
        time.sleep(0.1)
    t.join(timeout=5)
    return ProcResult(p.returncode, "\n".join(lines), timed_out, stopped)
