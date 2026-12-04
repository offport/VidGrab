"""The phone's "Where are the videos?" sheet, answered by the main window (serve/library.py's LibraryBridge).

Every method runs on a server thread. Reads look straight at the settings (plain attributes, read once each). A
change is checked here, then queued to the GUI thread through Signals.remote, where the main window does what its
own folder button would do (MainWindow._on_remote). Nothing in here touches a widget.
"""
from __future__ import annotations

import threading
from pathlib import Path

EDIT_WAIT_S = 20.0      # how long a server thread waits for the GUI thread to star / rename / delete


class RemoteLibrary:
    def __init__(self, win):
        self.win = win

    # ------------------------------------------------------------------ star / rename / delete (serve/edits.Editor)
    def _ask(self, action: str, data: dict) -> str:
        """Hand one change to the GUI thread and wait for its answer ('' = done, else why not): the page shows
        the reason at once, and the next list it asks for already has the change."""
        box = {"done": threading.Event(), "why": ""}
        self.win.sig.remote.emit(action, {**data, "_box": box})
        if not box["done"].wait(EDIT_WAIT_S):
            return "The PC did not answer in time."
        return str(box["why"] or "")

    def favorite(self, vid: int, on: bool) -> str:
        return self._ask("favorite", {"id": int(vid), "on": bool(on)})

    def rename(self, vid: int, name: str) -> str:
        return self._ask("rename", {"id": int(vid), "name": str(name)})

    def delete(self, vid: int) -> str:
        return self._ask("delete", {"id": int(vid)})

    # ------------------------------------------------------------------ reads
    def state(self) -> dict:
        folder = str(self.win.settings.output_root)
        try:
            exists = Path(folder).is_dir()
        except OSError:
            exists = False
        # "chosen": the page shows the videos as they are; False brings the sheet up after a sign-in: the folder
        # is not there at all
        return {"chosen": exists, "folder": folder, "exists": exists}

    # ------------------------------------------------------------------ changes (queued to the GUI thread)
    def set_folder(self, path: str) -> str:
        text = (path or "").strip().strip('"')
        if not text:
            return "Type or pick a folder first."
        p = Path(text)
        if not p.is_absolute():
            return "Give the whole path, drive letter included (C:\\Users\\you\\Videos)."
        try:
            if not p.is_dir():
                return f"Not a folder on this PC: {text}"
        except OSError as e:
            return f"Could not open {text}: {e.strerror or e}"
        self.win.sig.remote.emit("folder", {"path": str(p)})
        return ""
