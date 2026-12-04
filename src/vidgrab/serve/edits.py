"""The page is not read-only: a signed-in browser can star a video, rename it and delete it.

The server knows nothing of the GUI. It talks to an Editor the app hands it: the main window's (ui/remote.py, which
does each change on the GUI thread, exactly as the desktop's own menu would) or, from a terminal, the FolderEditor
below, which works on the scanned folder directly. Every method answers '' when the change is done, else why it
was not, in plain English. A video is named by its row id only: the browser never sends or sees a path.

Deleting removes the file from the disk for good (no Recycle Bin), like the desktop's Remove; the page asks first.
"""
from __future__ import annotations

import threading
from typing import Protocol

from ..core import library
from ..core.model import DONE, delete_files

MAX_NAME = 180          # the longest name the page may give a file (the extension is kept and comes on top)


class Editor(Protocol):
    def favorite(self, vid: int, on: bool) -> str: ...
    def rename(self, vid: int, name: str) -> str: ...
    def delete(self, vid: int) -> str: ...


def clean_name(name) -> tuple[str, str]:
    """The name typed on the page as a file name: (the safe name, '' or why it will not do)."""
    if not isinstance(name, str):
        return "", "Type a name first."
    new = library.safe_name(name)
    if not new:
        return "", "Type a name first."
    if len(new) > MAX_NAME:
        return "", f"That name is too long (at most {MAX_NAME} characters)."
    return new, ""


class FolderEditor:
    """The terminal runner's editor: the scanned items, the favorites file in the folder, and the catalog the
    handlers read, kept in step under one lock."""

    def __init__(self, items: list, catalog, favorites, snapshot):
        self.items, self.catalog, self.favorites, self._snapshot = items, catalog, favorites, snapshot
        self._lock = threading.Lock()

    def _find(self, vid: int):
        return next((it for it in self.items if it.id == vid), None)

    def _push(self) -> None:
        self.catalog.set(self._snapshot(self.items))

    def favorite(self, vid: int, on: bool) -> str:
        with self._lock:
            it = self._find(vid)
            if it is None:
                return "That video is no longer in the list."
            if not self.favorites.mark(it, bool(on)):
                return "Could not write the favorites file in the videos' folder."
            self._push()
            return ""

    def rename(self, vid: int, name: str) -> str:
        with self._lock:
            it = self._find(vid)
            if it is None:
                return "That video is no longer in the list."
            why = library.rename_item(it, name, self.favorites)
            if not why:
                self._push()
            return why

    def delete(self, vid: int) -> str:
        with self._lock:
            it = self._find(vid)
            if it is None:
                return "That video is no longer in the list."
            if it.status == DONE and it.file:
                _, errors = delete_files([it.file])
                if errors:
                    return f"Could not delete {errors[0]}"
            if it.favorite:
                self.favorites.mark(it, False)
            self.items.remove(it)
            self._push()
            return ""
