"""Favorites the user stars, kept in the output folder as VidGrab-favorites.txt — never in the app's own files or
the project, so nothing about what was watched lives on the app's disk. One identity per line: the downloaded file's
name when there is a file, otherwise the URL. Plain text: delete a line to unfavorite by hand. Can be turned off with
the failure/privacy settings pattern; it is written only when the user stars something."""
from __future__ import annotations

from pathlib import Path

FILE_NAME = "VidGrab-favorites.txt"
HEADER = ("# VidGrab favorites: videos you starred. One identity per line (the file name, or the URL if not yet\n"
          "# downloaded). Delete a line to unfavorite. This file lives with your videos, not in the app.\n")


def identity(item) -> str:
    f = getattr(item, "file", "") or ""
    return Path(f).name if f else (getattr(item, "url", "") or "")


def path_for(root: Path | str) -> Path:
    return Path(root) / FILE_NAME


class Favorites:
    def __init__(self, root: Path | str):
        self.path = path_for(root)
        self._ids: set[str] = set()
        self.reload()

    def reload(self) -> None:
        self._ids = set()
        try:
            for ln in self.path.read_text(encoding="utf-8", errors="replace").splitlines():
                s = ln.strip()
                if s and not s.startswith("#"):
                    self._ids.add(s)
        except OSError:
            pass

    def contains(self, item) -> bool:
        return identity(item) in self._ids

    def apply(self, item) -> None:
        """Set item.favorite from the file (used when rows are created / the folder is scanned)."""
        item.favorite = self.contains(item)

    def mark(self, item, on: bool) -> bool:
        key = identity(item)
        if not key:
            return False
        if on:
            self._ids.add(key)
        else:
            self._ids.discard(key)
        item.favorite = on
        return self._save()

    def rename(self, old_name: str, new_name: str) -> bool:
        """A starred file was renamed (filed under its show): keep the star. True when the file changed."""
        if old_name not in self._ids or old_name == new_name:
            return False
        self._ids.discard(old_name)
        self._ids.add(new_name)
        return self._save()

    def _save(self) -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            body = HEADER + ("".join(f"{i}\n" for i in sorted(self._ids)) if self._ids else "")
            self.path.write_text(body, encoding="utf-8")
            return True
        except OSError:
            return False
