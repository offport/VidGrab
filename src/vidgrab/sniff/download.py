"""Downloads for the sniff step: resumable HTTP (Range) and ffmpeg remux for HLS/DASH.

Files are written into the private session dir and moved to the output folder by the caller
only after the ffprobe check passed.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import requests

from ..core import bins
from ..core.urls import UA
from ..ladder import proc
from . import fetch

CHUNK = 1 << 16
RETRIES = 3
_PROG = re.compile(r"^(out_time_us|out_time_ms|total_size|speed|progress)=(.*)$")


class Stopped(Exception):
    """Stop was requested while downloading."""


class NotMedia(Exception):
    """The server answered with HTML / JSON instead of media."""


@dataclass
class Progress:
    done: int
    total: int | None
    speed: float | None  # bytes per second
    eta: int | None      # seconds

    @property
    def percent(self) -> float | None:
        return min(100.0, self.done * 100 / self.total) if self.total else None


ProgressFn = Callable[[Progress], None]


def _total_from_range(cr: str | None) -> int | None:
    if cr and "/" in cr:
        tail = cr.rsplit("/", 1)[1].strip()
        if tail.isdigit():
            return int(tail)
    return None


def _stream(sess: requests.Session, url: str, headers: dict, dest: Path, pos: int,
            progress: ProgressFn | None, stop: threading.Event | None, timeout: float) -> int:
    with sess.get(url, headers=headers, stream=True, timeout=timeout, allow_redirects=True) as r:
        if r.status_code == 416 and pos:
            return pos  # the partial file is already complete
        r.raise_for_status()
        ct = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
        if ct.startswith(("text/html", "application/xhtml", "application/json")):
            raise NotMedia(ct)
        if r.status_code == 206 and pos:
            mode, total = "ab", _total_from_range(r.headers.get("content-range"))
        else:
            mode, pos = "wb", 0  # the server ignored Range: start over
            cl = r.headers.get("content-length") or ""
            total = int(cl) if cl.isdigit() else None
        done, d_last, t_last, speed = pos, pos, time.monotonic(), None
        with open(dest, mode) as f:
            for chunk in r.iter_content(CHUNK):
                if stop is not None and stop.is_set():
                    raise Stopped()
                f.write(chunk)
                done += len(chunk)
                now = time.monotonic()
                if progress and now - t_last >= 0.5:
                    speed = (done - d_last) / (now - t_last)
                    eta = int((total - done) / speed) if total and speed else None
                    progress(Progress(done, total, speed, eta))
                    t_last, d_last = now, done
        if total is not None and done < total:
            raise requests.ConnectionError(f"connection closed early at {done}/{total} bytes")
        if progress:
            progress(Progress(done, total or done, speed, 0))
        return done


def http_download(url: str, dest: Path, headers: dict, progress: ProgressFn | None = None,
                  stop: threading.Event | None = None, timeout: float = 30, proxy: str | None = None,
                  retries: int = RETRIES) -> int:
    """Download url to dest, resuming a partial dest with a Range request. Returns the byte count.
    Raises Stopped, NotMedia or requests.RequestException (HTTP errors are not retried)."""
    sess = fetch.new_session(proxy)
    attempt = 0
    while True:
        pos = dest.stat().st_size if dest.exists() else 0
        h = dict(headers)
        if pos:
            h["Range"] = f"bytes={pos}-"
        try:
            return _stream(sess, url, h, dest, pos, progress, stop, timeout)
        except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError,
                requests.exceptions.ContentDecodingError):
            attempt += 1
            if attempt > retries:
                raise
            if stop is not None and stop.wait(min(2 ** attempt, 8)):
                raise Stopped()
            if not stop:
                time.sleep(min(2 ** attempt, 8))
        finally:
            sess.cookies.clear()


def ffmpeg_remux(src: str, dest: Path, referer: str | None, stall_timeout: float,
                 stop: threading.Event | None = None, progress: ProgressFn | None = None,
                 proxy: str | None = None, duration_s: float | None = None,
                 local_playlist: bool = False) -> proc.ProcResult:
    """ffmpeg -headers "Referer: ..." -user_agent ... -i src -c copy -bsf:a aac_adtstoasc dest.
    Retries once without the AAC bitstream filter when the audio is not ADTS AAC."""
    exe = str(bins.tool("ffmpeg"))

    def cmd(with_bsf: bool) -> list[str]:
        c = [exe, "-hide_banner", "-nostdin", "-loglevel", "error", "-y", "-user_agent", UA]
        if referer:
            c += ["-headers", f"Referer: {referer}\r\n"]
        if proxy:
            c += ["-http_proxy", proxy]
        if local_playlist:
            c += ["-protocol_whitelist", "file,http,https,tcp,tls,crypto,data", "-allowed_extensions", "ALL"]
        c += ["-i", src, "-c", "copy"]
        if with_bsf:
            c += ["-bsf:a", "aac_adtstoasc"]
        return c + ["-movflags", "+faststart", "-progress", "pipe:1", "-nostats", str(dest)]

    state = {"t0": time.monotonic(), "out_us": 0, "size": 0, "speed_x": None}

    def on_line(line: str) -> None:
        m = _PROG.match(line.strip())
        if not m:
            return
        k, v = m.group(1), m.group(2).strip()
        if k in ("out_time_us", "out_time_ms") and v.lstrip("-").isdigit():
            state["out_us"] = max(0, int(v))  # both keys are microseconds in ffmpeg's output
        elif k == "total_size" and v.isdigit():
            state["size"] = int(v)
        elif k == "speed":
            try:
                state["speed_x"] = float(v.rstrip("x"))
            except ValueError:
                pass
        elif k == "progress" and progress:
            done = state["size"]
            elapsed = time.monotonic() - state["t0"]
            bps = done / elapsed if elapsed > 0 else None
            total = eta = None
            if duration_s and duration_s > 0:
                frac = min(1.0, state["out_us"] / 1e6 / duration_s)
                total = int(done / frac) if frac > 0.01 else None
                if state["speed_x"]:
                    eta = max(0, int((duration_s - state["out_us"] / 1e6) / state["speed_x"]))
            progress(Progress(done, total, bps, eta))

    res = proc.run(cmd(True), stall_timeout, on_line, stop)
    if res.returncode not in (0, None) and not res.stopped and not res.timed_out and "aac_adtstoasc" in res.output:
        dest.unlink(missing_ok=True)
        res = proc.run(cmd(False), stall_timeout, on_line, stop)
    return res


def ffmpeg_merge(video: Path, audio: Path, dest: Path, stall_timeout: float,
                 stop: threading.Event | None = None) -> proc.ProcResult:
    """Mux a video-only mp4 and a separate audio track into dest with `-c copy` (no re-encode)."""
    cmd = [str(bins.tool("ffmpeg")), "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
           "-i", str(video), "-i", str(audio), "-map", "0:v:0", "-map", "1:a:0", "-c", "copy",
           "-movflags", "+faststart", "-nostats", str(dest)]
    return proc.run(cmd, stall_timeout, None, stop)
