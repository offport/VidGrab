"""GUI entry point: fonts, theme, private session, first-run bootstrap, main window.

Usage: VidGrab.exe [URL | list.txt ...] [-o DIR] [--quality Q] [--start] [--screens DIR] [--quit-when-done]
The last two are test hooks: --screens saves during.png/after.png of the main window, --quit-when-done closes the
app after the run (both used by the build verification; harmless for users).
"""
from __future__ import annotations

import argparse
import sys
import traceback
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from ..core import bins
from ..core.model import MAX_CONCURRENCY, MAX_PER_SITE, Settings
from ..core.privacy import PrivateSession
from . import paths, store, theme
from .dialogs import BootstrapDialog
from .workers import BinsJob, Signals, pool


def _args(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="VidGrab", add_help=True)
    ap.add_argument("inputs", nargs="*", help="URLs or .txt files to add at launch")
    ap.add_argument("-o", "--output", help="output folder")
    ap.add_argument("--quality", default=None, help="Best | 2160p | 1440p | 1080p | 720p | 480p | 360p | 'Audio only'")
    ap.add_argument("--rate", default=None, help="download rate limit for yt-dlp, e.g. 2M")
    ap.add_argument("--concurrency", type=int, default=None, help=f"parallel downloads overall, 1-{MAX_CONCURRENCY}")
    ap.add_argument("--per-site", dest="per_site", type=int, default=None,
                    help=f"parallel downloads per site, 1-{MAX_PER_SITE}")
    ap.add_argument("--start", action="store_true", help="start the queue after adding the inputs")
    ap.add_argument("--play", help="open this video file in the built-in player")
    ap.add_argument("--export", help="folder that gets report.csv + failed.txt when the run finishes")
    ap.add_argument("--screens", help="(test hook) folder for during.png / after.png")
    ap.add_argument("--quit-when-done", action="store_true", help="(test hook) close after the run")
    return ap.parse_args(argv)


def _excepthook(exc_type, exc, tb) -> None:
    """Last-resort guard: log to stderr and keep the app alive (the GUI also surfaces errors in the log panel)."""
    sys.stderr.write("".join(traceback.format_exception(exc_type, exc, tb)))


def main(argv: list[str] | None = None) -> int:
    raw = sys.argv[1:] if argv is None else argv
    if raw and raw[0] == "--deep-capture":  # headless capture child process (Deep mode); never launches the GUI
        from ..sniff.deep_capture import main as deep_capture_main
        return deep_capture_main(raw[1:])
    a = _args(raw)
    sys.excepthook = _excepthook
    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("VidGrab")
    app.setOrganizationName("VidGrab")
    app.setWindowIcon(QIcon(str(paths.icon_file())))
    theme.apply(app)

    # Settings: incognito is the only mode, so every run starts from the defaults and nothing is written but the
    # videos. What an older version saved with incognito off (settings.json, queue.json) is removed.
    store.wipe_state()
    settings = store.with_serve(Settings())   # the serve set-up (sign-in, port, reach) is the one thing kept
    if a.output:
        settings.output_root = Path(a.output)
    if a.rate:
        settings.rate_limit = a.rate
    if a.concurrency:
        settings.concurrency = max(1, min(MAX_CONCURRENCY, a.concurrency))
    if a.per_site:
        settings.per_site = max(1, min(MAX_PER_SITE, a.per_site))
    session = PrivateSession()

    from .mainwindow import MainWindow  # after the theme, so fonts resolve

    win = MainWindow(settings, session)
    if a.screens:
        win.show()            # test hook: keep the fixed design size so README screenshots stay deterministic
    else:
        win.showMaximized()   # normal launch: open filling the screen (restores to the centred design size)
    theme.dark_title_bar(win)

    # First-run bootstrap of ./bin with a progress dialog (worker thread; Cancel quits).
    if bins.missing():
        sig = Signals()
        dlg = BootstrapDialog(win)
        sig.bins_progress.connect(dlg.progress)

        def done(err: str) -> None:
            dlg.accept()
            if err:
                QMessageBox.critical(win, "VidGrab", f"The tools could not be installed:\n{err}\n\n"
                                     "Check the connection (or the proxy) and start VidGrab again.")
                win.set_tools_missing(err)
            else:
                win.set_tools_ready()
                _launch_inputs(win, a)

        sig.bins_done.connect(done)
        dlg.cancelled.connect(lambda: (dlg.reject(), app.quit()))
        pool().start(BinsJob(sig))
        dlg.open()
        win._bootstrap_refs = (sig, dlg)  # keep alive
    else:
        win.set_tools_ready()
        QTimer.singleShot(0, lambda: _launch_inputs(win, a))

    rc = app.exec()
    win.shutdown()
    session.close()
    return rc


def _launch_inputs(win, a: argparse.Namespace) -> None:
    if a.screens:
        win.enable_screens(Path(a.screens))
    if a.quit_when_done:
        win.quit_when_done = True
    if a.export:
        win.export_dir = Path(a.export)
    if a.quality:
        win.set_quality(a.quality)
    lines = []
    for inp in a.inputs:
        p = Path(inp)
        if p.suffix.lower() == ".txt" and p.is_file():
            lines.append(p.read_text(encoding="utf-8", errors="replace"))
        else:
            lines.append(inp)
    if lines:
        win.add_text("\n".join(lines), win.current_quality(), autostart=a.start)
    elif a.start:
        win.start()
    if a.play:
        win.play_file(a.play)


if __name__ == "__main__":
    sys.exit(main())
