"""report.csv rows and Export (report.csv + failed.txt). Nothing is written until export() is called."""
from __future__ import annotations

import csv
from pathlib import Path

from ..core.model import DONE, Item

COLUMNS = ["url", "original_url", "status", "method", "file", "size_bytes", "duration_s",
           "resolution", "started", "finished", "error"]


def rows(items: list[Item]) -> list[dict]:
    return [{
        "url": i.url, "original_url": i.original_url, "status": i.status, "method": i.method,
        "file": i.file, "size_bytes": i.size_bytes or "", "duration_s": "" if i.duration_s is None else i.duration_s,
        "resolution": i.resolution, "started": i.started, "finished": i.finished,
        "error": "" if i.status == DONE else i.reason,
    } for i in items]


def export(items: list[Item], folder: Path) -> tuple[Path, Path]:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    rep, failed = folder / "report.csv", folder / "failed.txt"
    with open(rep, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(rows(items))
    # Re-importable: '#' lines are ignored by the URL parser.
    lines = [f"# {i.status}: {i.reason}\n{i.original_url or i.url}" for i in items if i.status != DONE]
    failed.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    return rep, failed
