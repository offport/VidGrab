"""The notes.txt the desktop's Notes button edits, readable and editable from the phone too.

Plain text in the output folder (never in the app's own files). Saves are atomic, and a save carries the
modification time it was based on: when the file changed meanwhile (the desktop dialog saved), the save is refused
with the current text so nothing written on either side is silently lost."""
from __future__ import annotations

import os
from pathlib import Path

MAX_BYTES = 1_000_000


def read(path: Path | str) -> tuple[str, float]:
    """(text, mtime); ('', 0.0) when the file does not exist. An unreadable file raises OSError."""
    p = Path(path)
    if not p.is_file():
        return "", 0.0
    return p.read_text(encoding="utf-8", errors="replace"), p.stat().st_mtime


def write(path: Path | str, text: str, base_mtime: float | None) -> tuple[bool, str, float]:
    """Save unless the file changed since base_mtime. Returns (saved, current text, current mtime)."""
    p = Path(path)
    current, mtime = read(p)
    if base_mtime is not None and abs(mtime - float(base_mtime)) > 1e-6:
        return False, current, mtime
    if current == text and mtime:
        return True, current, mtime           # nothing to write
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, p)
    return True, text, p.stat().st_mtime
