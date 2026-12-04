"""The failure log: a plain-text file in the output folder listing every link that ended as failed or blocked,
with the time, the status and the plain-English reason. Human-readable and re-importable: each entry is a
'#' comment line followed by the bare URL, so "Import .txt" (or the Failure log dialog's Re-queue) retries them all.

This file is written on purpose, at the user's request, into the folder the user chose; it is the one exception
to incognito's "nothing but the videos" rule and can be switched off in Settings.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

FILE_NAME = "VidGrab-failed.txt"
HEADER = ("# VidGrab failure log: links that could not be downloaded, newest at the bottom.\n"
          "# Each entry is a comment line (time, status, reason) followed by the URL on its own line, so this file can be\n"
          "# re-imported with 'Import .txt' to retry everything in it. Lines starting with '#' are ignored on import.\n")
_ENTRY = re.compile(r"^# (?P<time>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})  (?P<status>[^|]+?)  \|  (?P<reason>.*)$")


@dataclass(frozen=True)
class Entry:
    time: str
    status: str
    reason: str
    url: str


def path_for(output_root: Path | str) -> Path:
    return Path(output_root) / FILE_NAME


class FailureLog:
    """Append-only within a session; the same URL + status is recorded once per session (retries do not spam)."""

    def __init__(self, output_root: Path | str):
        self.path = path_for(output_root)
        self._seen: set[tuple[str, str]] = set()

    def record(self, url: str, status: str, reason: str, when: datetime | None = None) -> bool:
        key = (url, status)
        if key in self._seen:
            return False
        self._seen.add(key)
        stamp = (when or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
        reason_1l = " ".join((reason or "").split())
        line = f"# {stamp}  {status}  |  {reason_1l}\n{url}\n"
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            new = not self.path.exists() or self.path.stat().st_size == 0
            with self.path.open("a", encoding="utf-8") as f:
                if new:
                    f.write(HEADER)
                f.write(line)
            return True
        except OSError:
            return False

    def read(self) -> str:
        try:
            return self.path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def entries(self) -> list[Entry]:
        return parse(self.read())

    def clear(self) -> None:
        self._seen.clear()
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass


def parse(text: str) -> list[Entry]:
    out: list[Entry] = []
    pending: tuple[str, str, str] | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = _ENTRY.match(line)
        if m:
            pending = (m.group("time"), m.group("status").strip(), m.group("reason").strip())
            continue
        if line.startswith("#"):
            continue
        if pending:
            out.append(Entry(*pending, url=line))
            pending = None
        else:
            out.append(Entry("", "", "", line))
    return out


def urls_in(text: str) -> list[str]:
    """Distinct URLs in log order (for Re-queue)."""
    seen: set[str] = set()
    urls = []
    for e in parse(text):
        if e.url not in seen:
            seen.add(e.url)
            urls.append(e.url)
    return urls
