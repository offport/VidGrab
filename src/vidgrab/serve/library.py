"""The phone's "Where are the videos?" sheet: a signed-in phone picks the output folder on the PC when the videos
are not where the page can see them (the folder is gone, or it is the wrong one).

The server knows nothing of the GUI. It talks to a LibraryBridge the app hands it (ui/remote.py): reads come
straight back, changes are queued to the GUI thread and the page polls /api/library until they are done. The
terminal runner hands no bridge, so there the sheet is never offered (/api/library answers {"available": false}).

Unlike the rest of the server this shows the signed-in user folder names on the PC: that is the point of picking
one.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Protocol

MAX_ENTRIES = 600                       # most folders listed for one folder (a phone list, not Explorer)
HIDDEN = getattr(stat, "FILE_ATTRIBUTE_HIDDEN", 2) | getattr(stat, "FILE_ATTRIBUTE_SYSTEM", 4)


class LibraryBridge(Protocol):
    """What the app gives the server for the sheet. Every call happens on a server thread; a change (set_folder)
    must only queue the work and answer '' (or why it was refused, in plain English)."""

    def state(self) -> dict: ...
    def set_folder(self, path: str) -> str: ...


def _label_of(root: str) -> str:
    """A drive's volume label on Windows ('' elsewhere or when it has none)."""
    if os.name != "nt":
        return ""
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(261)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(root, buf, 261, None, None, None, None, 0)
        return buf.value.strip() if ok else ""
    except Exception:
        return ""


def roots() -> list[dict]:
    """The drives on this PC (Windows: C:\\, D:\\ ...; elsewhere the one root), as the sheet's top level."""
    if os.name != "nt":
        return [{"name": "/", "path": "/", "kind": "drive"}]
    out = []
    for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        root = f"{ch}:\\"
        try:
            if not os.path.isdir(root):
                continue
        except OSError:
            continue
        label = _label_of(root)
        out.append({"name": f"{ch}:" + (f"  {label}" if label else ""), "path": root, "kind": "drive"})
    return out


def _hidden(entry: os.DirEntry) -> bool:
    if entry.name.startswith(".") or entry.name in ("$RECYCLE.BIN", "System Volume Information"):
        return True
    try:
        return bool(entry.stat(follow_symlinks=False).st_file_attributes & HIDDEN)
    except (OSError, AttributeError):
        return False


def listing(path: str) -> dict:
    """One folder as the sheet shows it: its sub-folders, its parent, and where it is. An empty path is the top
    level: the drives. Never raises: a folder that cannot be read answers with "error"."""
    text = (path or "").strip().strip('"')
    if not text:
        return {"path": "", "parent": None, "dirs": roots(), "more": False}
    p = Path(text)
    if not p.is_absolute():
        return {"path": text, "error": "Give the whole path, drive letter included (C:\\Users\\you\\Videos)."}
    try:
        if not p.is_dir():
            return {"path": text, "error": f"Not a folder on this PC: {text}"}
        p = p.resolve()
    except OSError as e:
        return {"path": text, "error": f"Could not open {text}: {e.strerror or e}"}
    dirs, more = [], False
    try:
        with os.scandir(p) as it:
            for entry in it:
                if _hidden(entry):
                    continue
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                except OSError:
                    continue
                if is_dir:
                    dirs.append({"name": entry.name, "path": str(Path(p) / entry.name), "kind": "folder"})
    except OSError as e:
        return {"path": str(p), "error": f"Could not read {p}: {e.strerror or e}"}
    dirs.sort(key=lambda d: d["name"].lower())
    if len(dirs) > MAX_ENTRIES:
        dirs, more = dirs[:MAX_ENTRIES], True
    parent = p.parent
    return {"path": str(p), "parent": "" if parent == p else str(parent), "dirs": dirs, "more": more}
