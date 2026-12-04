"""Worker layer: everything slow runs off the GUI thread and reports back through Qt signals.

- EngineBridge: wraps Context callbacks (fired on engine worker threads) into signals, owns the QueueRunner.
- QRunnables on a QThreadPool: URL parsing (network unwrap), yt-dlp metadata probe (title/thumbnail/duration),
  thumbnail bytes (memory only), bin bootstrap, yt-dlp update, report export.
"""
from __future__ import annotations

import socket
import subprocess
import threading
import time
import traceback
from pathlib import Path

import requests
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal

from ..core import bins
from ..core import library as libscan
from ..core.model import DONE, QUEUED, TLS_SELFSIGNED, Item, Settings
from ..core.privacy import PrivateSession
from ..core.urls import UA, ParsedUrl, parse_list
from ..ladder import proc
from ..ladder.engine import Context, request_pause
from ..ladder.queue import QueueRunner
from ..report.report import export

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

DISPLAY_CAP = 2000   # most library thumbnails to hold in memory (posters are cheap to read; bounds a huge library)
EXTRACT_CAP = 200    # most frames to ffmpeg-extract per scan for videos with no picture (they are cached as posters)
_find_poster = libscan.find_poster  # the picture sidecar next to a video (shared with the web server)


class Signals(QObject):
    status = Signal(int)                 # item id
    progress = Signal(int)               # item id
    log = Signal(int, str)               # item id, line
    run_finished = Signal()
    parsed = Signal(object, int, int, str)  # list[ParsedUrl], duplicates dropped, non-URL lines ignored, quality
    meta = Signal(int, str, str, float, float)  # item id, title, thumbnail url, duration, size in bytes (0 = unknown)
    thumb = Signal(int, bytes)           # item id, image bytes (memory only)
    library = Signal(object)             # list[Item]: videos found in the output folder (a chunk; several per scan)
    library_progress = Signal(int, int)  # library scan: files checked so far, files to check
    frames_line = Signal(str)            # Canvas frame extraction: one progress line (console/debug)
    frames_progress = Signal(int, int)   # Canvas frame extraction: (done, total) for the progress ring
    frames_done = Signal(int)            # Canvas frame extraction finished (videos processed)
    library_done = Signal(int, int)      # library scan finished: playable rows, unplayable rows
    bins_progress = Signal(str, int, int)
    bins_done = Signal(str)              # '' = ok, else the error
    toast = Signal(str)
    error = Signal(str)                  # surfaced in the log panel + toast; never crashes the app
    serve_event = Signal(str, str)       # web server: (kind, text) — login / fail / locked / denied / error / access
    serve_ready = Signal(object, str)    # web server started: (VidGrabServer, url)
    serve_failed = Signal(str)           # web server could not start: the reason, in plain English
    remote = Signal(str, object)         # a phone asked for a change (ui/remote.py): (action, its data), GUI thread


class EngineBridge:
    """Owns the Context + QueueRunner. All callbacks are marshalled to the GUI thread via Signals."""

    def __init__(self, settings: Settings, session: PrivateSession, signals: Signals):
        self.settings, self.session, self.sig = settings, session, signals
        self.stop_event = threading.Event()
        self.ctx = Context(settings, session,
                           on_status=lambda it: self.sig.status.emit(it.id),
                           on_progress=lambda it: self.sig.progress.emit(it.id),
                           on_log=lambda it, line: self.sig.log.emit(it.id, line),
                           stop=self.stop_event)
        self.runner: QueueRunner | None = None
        self.paused = False

    @property
    def running(self) -> bool:
        return self.runner is not None

    def start(self, items: list[Item]) -> bool:
        todo = [i for i in items if i.status == QUEUED]
        if not todo or self.runner is not None:
            return False
        self.stop_event.clear()
        self.paused = False
        self.runner = QueueRunner(todo, self.ctx, on_finished=lambda _items: self.sig.run_finished.emit())
        self.runner.start()
        return True

    def pause(self) -> None:
        if self.runner:
            self.runner.pause()
            self.paused = True

    def resume(self) -> None:
        if self.runner:
            self.runner.resume()
            self.paused = False

    def stop(self) -> None:
        if self.runner:
            self.runner.stop()

    def enqueue(self, items: list[Item]) -> bool:
        """Add rows to the running batch (Resume / Retry / URLs added while running)."""
        if self.runner is None:
            return False
        self.runner.add(items)
        return True

    def pause_item(self, item: Item) -> bool:
        return request_pause(item.id)

    def finished(self) -> None:
        """Called on the GUI thread after run_finished."""
        self.runner = None
        self.paused = False

    def shutdown(self, timeout: float = 20.0) -> None:
        self.stop_event.set()
        if self.runner:
            self.runner.stop()
            self.runner.wait(timeout)
            self.runner = None


# --- runnables ----------------------------------------------------------------------------------
class _Job(QRunnable):
    def __init__(self, sig: Signals):
        super().__init__()
        self.sig = sig
        self.setAutoDelete(True)

    def run(self) -> None:
        try:
            self.work()
        except Exception as e:  # surfaced, never fatal
            self.sig.error.emit(f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=3)}")

    def work(self) -> None:  # pragma: no cover
        raise NotImplementedError


class ParseJob(_Job):
    def __init__(self, sig: Signals, text: str, quality: str, network: bool = True):
        super().__init__(sig)
        self.text, self.quality, self.network = text, quality, network

    def work(self) -> None:
        parsed, dups, ignored = parse_list(self.text, network=self.network, keep_invalid=False)
        self.sig.parsed.emit(parsed, dups, ignored, self.quality)


class MetaJob(_Job):
    """yt-dlp --skip-download metadata: title, thumbnail URL, duration. Cheap, cancellable, memory only."""

    def __init__(self, sig: Signals, item: Item, settings: Settings, stop: threading.Event):
        super().__init__(sig)
        self.item, self.settings, self.stop = item, settings, stop

    def work(self) -> None:
        exe = bins.tool("yt-dlp")
        if not exe.is_file() or self.stop.is_set():
            return
        cmd = [str(exe), "--ignore-config", "--no-cache-dir", "--no-playlist", "--skip-download", "--no-warnings",
               "--encoding", "utf-8", "--print", "VGMETA\t%(title)s\t%(thumbnail)s\t%(duration)s\t%(filesize,filesize_approx)s"]
        if self.settings.net_proxy:
            cmd += ["--proxy", self.settings.net_proxy]
        cmd += ["--", self.item.url]
        found: list[str] = []

        def on_line(line: str) -> None:
            if line.startswith("VGMETA\t"):
                found.append(line)

        proc.run(cmd, 30, on_line, self.stop, hard_cap=45)
        if not found or self.stop.is_set():
            return
        parts = found[-1].split("\t")
        title = parts[1] if len(parts) > 1 and parts[1] != "NA" else ""
        thumb = parts[2] if len(parts) > 2 and parts[2] != "NA" else ""
        try:
            dur = float(parts[3]) if len(parts) > 3 and parts[3] != "NA" else 0.0
        except ValueError:
            dur = 0.0
        try:
            size = float(parts[4]) if len(parts) > 4 and parts[4] != "NA" else 0.0
        except ValueError:
            size = 0.0
        self.sig.meta.emit(self.item.id, title, thumb, dur, size)


class LibraryJob(_Job):
    """Scan the output folder for existing videos (read-only): one row per file, Done only when ffprobe agrees.
    Then one frame per playable file as its thumbnail (memory only; the temp file lives in the session dir)."""

    def __init__(self, sig: Signals, root: Path, per_site: bool, known_files: set[str], temp_dir: Path,
                 stop: threading.Event):
        super().__init__(sig)
        self.root, self.per_site, self.known = Path(root), per_site, known_files
        self.temp_dir, self.stop = temp_dir, stop

    def work(self) -> None:
        pending: list[Item] = []
        last = [time.monotonic()]

        def flush() -> None:
            if pending:
                self.sig.library.emit(list(pending))
                pending.clear()
            last[0] = time.monotonic()

        def on_progress(done: int, total: int, it: Item | None) -> None:
            self.sig.library_progress.emit(done, total)
            if it is not None:
                pending.append(it)
            # rows reach the queue while the scan still runs: a chunk every few files or every half second
            if len(pending) >= 8 or time.monotonic() - last[0] > 0.5:
                flush()

        rows: list[Item] = []
        try:
            rows = libscan.scan(self.root, self.per_site, self.known, progress=on_progress, stop=self.stop)
        finally:
            flush()
            ok = sum(1 for it in rows if it.status == DONE)
            self.sig.library_done.emit(ok, len(rows) - ok)  # always: the hero's scan bar must not stay up
        if self.stop.is_set():
            return
        ffmpeg = bins.tool("ffmpeg")
        try:
            if not ffmpeg.is_file():
                return
            self.temp_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            return  # the session temp folder may be gone (app closing); the rows were already emitted
        # Prefer the -poster.jpg already sitting next to each video (instant) over re-extracting a frame; only when a
        # video has no picture at all do we extract one (bounded per scan) and save it as its -poster.jpg, so Jellyfin
        # gets a thumbnail and the next scan is instant too. No small row cap any more: reading posters is cheap.
        extracted = 0
        for it in rows[:DISPLAY_CAP]:
            if self.stop.is_set():
                return
            if it.status != DONE or not it.file:
                continue
            poster = _find_poster(Path(it.file))
            if poster is not None:
                try:
                    data = poster.read_bytes()
                except OSError:
                    data = b""
                if data:
                    self.sig.thumb.emit(it.id, data)
                    continue
            if not it.duration_s or extracted >= EXTRACT_CAP:
                continue
            extracted += 1
            out = self.temp_dir / f"lib-{it.id}.jpg"
            at = max(1.0, min(it.duration_s * 0.1, 60.0))
            cmd = [str(ffmpeg), "-y", "-v", "error", "-ss", f"{at:.1f}", "-i", it.file, "-frames:v", "1",
                   "-vf", "scale=640:-2", "-q:v", "4", str(out)]
            try:
                subprocess.run(cmd, capture_output=True, timeout=30, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
                data = out.read_bytes() if out.is_file() else b""
            except (subprocess.TimeoutExpired, OSError):
                data = b""
            if data:
                self.sig.thumb.emit(it.id, data)
                try:  # persist the frame as the video's poster (never overwrite) -> Jellyfin + instant next scan
                    dest = Path(it.file)
                    dest = dest.with_name(dest.stem + "-poster.jpg")
                    if not dest.exists():
                        dest.write_bytes(data)
                except OSError:
                    pass
            try:
                out.unlink(missing_ok=True)
            except OSError:
                pass


class ServeStartJob(_Job):
    """Get the certificate ready and start the web server, off the GUI thread: VidGrab's own self-signed
    certificate (minted once, kept under store_dir, re-made when it would no longer cover this PC's names and
    addresses), or none for plain http.
    Reports serve_ready(server, url) or serve_failed(reason)."""

    def __init__(self, sig: Signals, cfg, catalog, on_event, cert_dir: Path, tls_mode: str = TLS_SELFSIGNED,
                 store_dir: Path | None = None, library=None, caster=None):
        super().__init__(sig)
        self.cfg, self.catalog, self.on_event, self.cert_dir = cfg, catalog, on_event, Path(cert_dir)
        self.tls_mode, self.store_dir = tls_mode, Path(store_dir) if store_dir else Path(cert_dir) / "kept"
        self.caster = caster     # the app's cast/remote.Remote: the phone's Cast sheet drives it
        self.library = library   # the phone's "Where are the videos?" bridge (ui/remote.py), None from a terminal

    def work(self) -> None:
        from ..serve import selfsigned
        from ..serve.server import VidGrabServer, bind_address, lan_ipv4
        cfg = self.cfg
        try:
            if self.tls_mode == TLS_SELFSIGNED:
                host = bind_address(cfg)
                names = {"localhost", socket.gethostname().strip().lower()}
                ips = {host, "127.0.0.1", lan_ipv4()}
                cert_pem, key_pem, fp, _made = selfsigned.load_or_create(self.store_dir, sorted(n for n in names if n),
                                                                         sorted(i for i in ips if i))
                cfg.certfile, cfg.keyfile = selfsigned.write_pair(self.cert_dir, cert_pem, key_pem)
                cfg.dns_name, cfg.fingerprint = "", fp
            else:
                cfg.certfile = cfg.keyfile = None
                cfg.dns_name = cfg.fingerprint = ""
            srv = VidGrabServer(cfg, self.catalog, self.on_event, library=self.library, caster=self.caster,
                                editor=self.library)   # the same bridge stars, renames and deletes (ui/remote.py)
            url = srv.start()
        except (OSError, ValueError) as e:
            self.sig.serve_failed.emit(str(e))
            return
        self.sig.serve_ready.emit(srv, url)


class ThumbJob(_Job):
    def __init__(self, sig: Signals, item_id: int, url: str, proxy: str | None, stop: threading.Event):
        super().__init__(sig)
        self.item_id, self.url, self.proxy, self.stop = item_id, url, proxy, stop

    def work(self) -> None:
        if self.stop.is_set():
            return
        proxies = {"http": self.proxy, "https": self.proxy} if self.proxy else None
        r = requests.get(self.url, headers={"User-Agent": UA, "Accept": "image/*,*/*;q=0.8"}, timeout=15,
                         proxies=proxies, stream=True)
        r.raise_for_status()
        data = r.raw.read(4 * 1024 * 1024, decode_content=True)  # 4 MB cap; never written to disk
        r.close()
        if data and not self.stop.is_set():
            self.sig.thumb.emit(self.item_id, bytes(data))


class BinsJob(_Job):
    def work(self) -> None:
        try:
            bins.ensure_bins(lambda lbl, d, t: self.sig.bins_progress.emit(lbl, d, t))
            self.sig.bins_done.emit("")
        except bins.BinError as e:
            self.sig.bins_done.emit(str(e))


class UpdateJob(_Job):
    def work(self) -> None:
        ok, out = bins.update_ytdlp()
        last = (out.strip().splitlines() or ["(no output)"])[-1]
        self.sig.toast.emit(("yt-dlp updated: " if ok else "yt-dlp update failed: ") + last[:160])


class ExportJob(_Job):
    def __init__(self, sig: Signals, items: list[Item], folder: Path):
        super().__init__(sig)
        self.items, self.folder = list(items), folder

    def work(self) -> None:
        rep, failed = export(self.items, self.folder)
        self.sig.toast.emit(f"Exported {rep.name} and {failed.name} to {self.folder}")


def pool() -> QThreadPool:
    return QThreadPool.globalInstance()


class FramesJob(_Job):
    """Extract frames + frames.json for the Canvas view, off the GUI thread (shells out to the bundled ffmpeg)."""

    def __init__(self, sig: Signals, library: str, stop: threading.Event, per_video: int = 6, width: int = 360):
        super().__init__(sig)
        self.library, self.stop, self.per_video, self.width = library, stop, per_video, width

    def work(self) -> None:
        from ..frames import extract
        n = extract(self.library, per_video=self.per_video, width=self.width,
                    log=lambda line: self.sig.frames_line.emit(line), is_cancelled=self.stop.is_set,
                    on_progress=lambda done, total: self.sig.frames_progress.emit(done, total))
        self.sig.frames_done.emit(n)
