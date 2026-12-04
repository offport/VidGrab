"""The remote control behind the Cast window: one cast at a time, every network call off the GUI thread.

Calls (search, cast, pause, seek, ...) return at once: they queue a job for one worker thread, which talks to the
device and then calls `on_change` (from that thread; the window turns it into a Qt signal). What the window shows is
read from the plain fields here: devices, searching, device, title, status, busy, note, error, active.
"""
from __future__ import annotations

import queue
import threading
import time
from pathlib import Path
from typing import Callable

from . import IDLE, LOADING, PAUSED, PLAYING, CastError, Device, Status, mime_of
from . import discover as _discover, open_session as _open_session
from .stream import Streamer

SPEEDS = (1, 2, 4, 8)         # fast forward: 1 = normal
SCAN_STEP_S = 1.5             # fast forward is done by jumping ahead this often (see Remote.set_speed)
START_GRACE_S = 30.0          # how long a device may take to start playing before the cast counts as failed
NOT_STARTED = ("The device did not start playing. It may not play this file's format, or Windows Defender Firewall "
               "kept it from fetching the video from this PC (allow VidGrab on private networks).")


class Remote:
    def __init__(self, on_change: Callable[[], None] | None = None, discover=_discover, open_session=_open_session,
                 streamer: Streamer | None = None, autopoll: float = 0.0, scan_step: float = SCAN_STEP_S):
        self.on_change = on_change
        self.autopoll = autopoll                 # > 0: ask the device every so many seconds by itself while casting
        self.speed = 1                           # 1, or the fast-forward factor (2 / 4 / 8)
        self.scan_step = scan_step
        self._scanner: threading.Thread | None = None
        self._scan_queued = False
        self.tag = None                          # what the caller said is being cast (the web page: the video's id)
        self._ticker: threading.Thread | None = None
        self._tick_lock = threading.Lock()
        self._discover, self._open_session = discover, open_session
        self.streamer = streamer or Streamer()
        self.devices: list[Device] = []
        self.searching = False
        self.device: Device | None = None        # the device being cast to (None = not casting)
        self.title = ""
        self.status = Status()
        self.busy = ""                           # "" or what is being done right now ("Starting on ...")
        self.note = ""                           # the last thing that happened ("Finished", "Stopped")
        self.error = ""
        self.active = False
        self._session = None
        self._seen_playing = False
        self._idle_polls = 0
        self._started = 0.0
        self._poll_queued = False
        self._q: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._down = False

    # -- the worker
    def _changed(self) -> None:
        if self.on_change:
            try:
                self.on_change()
            except Exception:
                pass

    def _post(self, job: Callable[[], None]) -> None:
        if self._down:
            return
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="cast-remote", daemon=True)
            self._thread.start()
        self._q.put(job)

    def _run(self) -> None:
        while True:
            job = self._q.get()
            if job is None:
                return
            try:
                job()
            except CastError as e:
                self.error, self.busy = str(e), ""
            except Exception as e:               # a device that answers nonsense must never take the app down
                self.error, self.busy = f"Casting failed ({type(e).__name__}).", ""
            self._changed()

    def _end(self, note: str = "", error: str = "", stop_device: bool = False) -> None:
        """The cast is over: the link is withdrawn (the file is let go of), the connection closed."""
        s, self._session = self._session, None
        self.streamer.stop()
        if s is not None:
            if stop_device:
                try:
                    s.stop()
                except Exception:
                    pass
            try:
                s.close()
            except Exception:
                pass
        self.active, self.device, self.busy, self.speed = False, None, "", 1
        self.status = Status()
        self.note, self.error = note, error

    # -- what the window calls
    def search(self, timeout: float = 3.0) -> None:
        if self.searching:
            return
        self.searching = True
        self._changed()

        def job() -> None:                       # on its own thread: a search never holds up the remote's keys
            try:
                found = self._discover(timeout)
            except Exception:
                found = []
            self.devices, self.searching = found, False
            self._changed()

        threading.Thread(target=job, name="cast-search", daemon=True).start()

    def _tick(self) -> None:
        while True:
            time.sleep(self.autopoll)
            with self._tick_lock:
                if self._down or not (self.active or self.busy):
                    self._ticker = None
                    return
            self.poll()

    def cast(self, device: Device, path: str, title: str, duration: float = 0.0, start: float = 0.0, tag=None) -> None:
        self.busy, self.error, self.note = f"Starting on {device.name}…", "", ""
        self._changed()
        if self.autopoll > 0:
            with self._tick_lock:
                if self._ticker is None and not self._down:
                    self._ticker = threading.Thread(target=self._tick, name="cast-poll", daemon=True)
                    self._ticker.start()

        def job() -> None:
            if self._session is not None:
                self._end(stop_device=True)
            self.busy = f"Starting on {device.name}…"
            p = Path(path)
            try:
                size = p.stat().st_size
            except OSError:
                raise CastError("The file is no longer there.")
            url = self.streamer.offer(p, device.host)
            session = self._open_session(device)
            self._session, self.device, self.title, self.tag = session, device, title, tag
            self.active, self._seen_playing, self._idle_polls, self._started = True, False, 0, time.monotonic()
            self.speed = 1
            self.status = Status(state=LOADING, duration=duration)
            try:
                session.play(url, title, mime_of(p), size, duration, start)
            except CastError as e:
                self._end(error=str(e))
                return
            self.busy = ""

        self._post(job)

    def poll(self) -> None:
        """Ask the device where it is (the window's timer calls this every second while casting)."""
        if not self.active or self._poll_queued:
            return
        self._poll_queued = True

        def job() -> None:
            self._poll_queued = False
            s = self._session
            if s is None or self.busy:
                return
            try:
                st = s.status()
            except CastError as e:
                st = Status(error=str(e))
            if st.state in (PLAYING, PAUSED):
                self._seen_playing = True
            self._idle_polls = self._idle_polls + 1 if st.state == IDLE else 0
            if st.duration <= 0:
                st.duration = self.status.duration
            self.status = st
            waited = time.monotonic() - self._started
            if self._seen_playing and self._idle_polls >= 2:
                self._end(note="" if st.error else "Finished.", error=st.error)
            elif not self._seen_playing and st.error and waited > 3:
                self._end(error=st.error)
            elif not self._seen_playing and self._idle_polls >= 2 and waited > START_GRACE_S:
                self._end(error=NOT_STARTED, stop_device=True)

        self._post(job)

    def _do(self, fn: Callable) -> None:
        def job() -> None:
            if self._session is not None:
                fn(self._session)
        self._post(job)

    def pause(self) -> None:
        self.speed = 1                           # pausing ends a fast forward
        self._do(lambda s: s.pause())

    def resume(self) -> None:
        self._do(lambda s: s.resume())

    def toggle(self) -> None:
        self.pause() if self.status.state == PLAYING else self.resume()

    def seek(self, seconds: float) -> None:
        target = max(0.0, float(seconds))
        self.status.position = target            # the bar shows the new spot at once
        self._do(lambda s: s.seek(target))

    def nudge(self, delta: float) -> None:
        dur = self.status.duration
        t = self.status.position + delta
        self.seek(min(t, max(0.0, dur - 2)) if dur > 0 else t)

    def set_speed(self, speed: int) -> None:
        """Fast forward at 2, 4 or 8 times (1 = back to normal). Televisions and Chromecasts do not take a play
        speed worth the name, so it is done the way a DVD player scans: every `scan_step` seconds the video jumps
        ahead far enough to cover `speed` times that much. It ends by itself near the end, on pause and on stop."""
        speed = int(speed)
        if speed not in SPEEDS:
            raise ValueError("speed")
        if not self.active:
            return
        self.speed = speed
        self._changed()
        if speed > 1:
            with self._tick_lock:
                if self._scanner is None and not self._down:
                    self._scanner = threading.Thread(target=self._scan, name="cast-scan", daemon=True)
                    self._scanner.start()

    def _scan(self) -> None:
        while True:
            time.sleep(self.scan_step)
            with self._tick_lock:
                if self._down or not self.active or self.speed <= 1:
                    self._scanner = None
                    return
            if self._scan_queued:                # the device is still busy with the last jump
                continue
            self._scan_queued = True
            self._post(self._scan_job)

    def _scan_job(self) -> None:
        self._scan_queued = False
        s, speed = self._session, self.speed
        if s is None or speed <= 1 or self.busy:
            return
        st = s.status()
        if st.state != PLAYING:                  # loading after the last jump, or paused on the TV's own remote
            return
        dur = st.duration if st.duration > 0 else self.status.duration
        target = st.position + (speed - 1) * self.scan_step
        if dur > 0 and target >= dur - 3:        # the end is near: let it play out at normal speed
            self.speed = 1
            return
        s.seek(target)
        self.status.position = target

    def set_volume(self, percent: int) -> None:
        self._do(lambda s: s.set_volume(percent))

    def stop(self) -> None:
        if self._session is None and not self.active:
            return
        self.busy = "Stopping…"
        self._changed()
        self._post(lambda: self._end(note="Stopped.", stop_device=True))

    def halt(self) -> None:
        """Right now (the app is quitting): the file is let go of at once; the device
        is told to stop in the background."""
        self.streamer.stop()
        if self._session is not None or self.active:
            self._post(lambda: self._end(note="Stopped.", stop_device=True))

    def shutdown(self, wait: float = 3.0) -> None:
        self.halt()
        self._down = True
        self._q.put(None)
        t = self._thread
        if t is not None and t.is_alive():
            t.join(wait)
