"""Small CLI for testing the engine: python -m vidgrab.cli URL [URL...] [-i list.txt] [-o DIR]."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .core import bins
from .core.model import LAYOUT_FLAT, LAYOUT_SHOWS, LAYOUT_SITES, MAX_CONCURRENCY, MAX_PER_SITE, Item, Settings
from .core.privacy import PrivateSession
from .core.urls import parse_list
from .ladder.engine import Context
from .ladder.queue import QueueRunner, summary
from .report.report import export


def _err(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="vidgrab", description="Download videos through the VidGrab ladder.")
    ap.add_argument("urls", nargs="*", help="video/page URLs (wrapped redirect links are fine)")
    ap.add_argument("-i", "--input", type=Path, help="text file, one URL per line ('#' = comment)")
    ap.add_argument("-o", "--output", type=Path, help="output root (default ~/Videos/VidGrab)")
    ap.add_argument("--layout", choices=[LAYOUT_FLAT, LAYOUT_SHOWS, LAYOUT_SITES], default=LAYOUT_FLAT,
                    help="flat: videos + movie .nfo straight in the folder (default, Jellyfin Movies library); "
                         "shows: <Uploader>/Season <YYYY>/episode + .nfo; sites: a folder per site")
    ap.add_argument("-c", "--concurrency", type=int, default=12, choices=range(1, MAX_CONCURRENCY + 1), metavar="N")
    ap.add_argument("--per-site", dest="per_site", type=int, default=6, choices=range(1, MAX_PER_SITE + 1), metavar="N",
                    help="parallel downloads per site")
    ap.add_argument("--timeout", type=int, default=120, help="per-step stall timeout, seconds")
    ap.add_argument("--max-height", type=int)
    ap.add_argument("--audio-only", action="store_true")
    ap.add_argument("--cookies-browser", choices=["chrome", "edge", "firefox", "brave"])
    ap.add_argument("--cookies-file")
    ap.add_argument("--export", type=Path, help="write report.csv + failed.txt to this folder")
    ap.add_argument("--no-network-unwrap", action="store_true", help="offline unwrap only")
    ap.add_argument("--no-skip-existing", action="store_true",
                    help="download again even if the video is already in the output folder (ignores VidGrab-archive.txt)")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")

    text = "\n".join(a.urls)
    if a.input:
        text += "\n" + a.input.read_text(encoding="utf-8", errors="replace")
    parsed, dups, _ignored = parse_list(text, network=not a.no_network_unwrap)
    if not parsed:
        ap.error("no URLs given")
    if dups:
        _err(f"dropped {dups} duplicate URL(s)")

    s = Settings(concurrency=a.concurrency, per_site=a.per_site, step_timeout=a.timeout, max_height=a.max_height,
                 audio_only=a.audio_only, cookies_browser=a.cookies_browser, cookies_file=a.cookies_file,
                 skip_existing=not a.no_skip_existing, layout=a.layout)
    if a.output:
        s.output_root = a.output

    try:
        bins.ensure_bins(lambda lbl, d, t: _err(f"downloading {lbl}: {d * 100 // t}%") if t and d % (1 << 23) < (1 << 16) else None)
    except bins.BinError as e:
        _err(f"tool bootstrap failed: {e}")
        return 2

    with PrivateSession() as sess:
        items: list[Item] = []
        for p in parsed:
            it = Item(url=p.url or p.original_url, original_url=p.original_url)
            if not p.valid:
                it.status, it.reason = "Failed", p.note
            items.append(it)
            for st in p.steps:
                _err(f"[unwrap] {st}")
        valid = [i for i in items if i.status != "Failed"]

        def on_status(it: Item) -> None:
            _err(f"#{it.id} {it.status}{': ' + it.reason if it.reason else ''}  {it.url}")

        shown: dict[int, int] = {}

        def on_progress(it: Item) -> None:
            step = int(it.percent // 10)
            if shown.get(it.id) == step:
                return  # print every 10%
            shown[it.id] = step
            sp = f"{it.speed / 1e6:.1f} MB/s" if it.speed else "-"
            _err(f"#{it.id} {it.percent:5.1f}%  {sp}  ETA {it.eta if it.eta is not None else '-'}s")

        ctx = Context(s, sess, on_status=on_status, on_progress=on_progress,
                      on_log=lambda it, line: _err(f"#{it.id} {line}"))
        runner = QueueRunner(valid, ctx)
        try:
            runner.run()
        except KeyboardInterrupt:
            runner.stop()
            runner.wait(30)
        for it in items:
            print(f"{it.status}\t{it.file or it.reason}\t{it.url}")
        _err(summary(items))
        if a.export:
            rep, failed = export(items, a.export)
            _err(f"exported {rep} and {failed}")
    return 0 if all(i.status == "Done" for i in items) else 1


if __name__ == "__main__":
    sys.exit(main())
