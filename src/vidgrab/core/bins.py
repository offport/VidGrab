"""Bootstrap of the external tools in ./bin (yt-dlp, ffmpeg, ffprobe).

Binaries come only from the official GitHub releases and are verified against
the SHA-256 sums those releases publish before they are moved into ./bin.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from typing import Callable

import requests

YTDLP_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe"
YTDLP_SUMS = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/SHA2-256SUMS"
FFMPEG_ZIP = "ffmpeg-master-latest-win64-gpl.zip"
FFMPEG_URL = f"https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/{FFMPEG_ZIP}"
FFMPEG_SUMS = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/checksums.sha256"

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
TIMEOUT = 60  # seconds per network read

# progress(label, done_bytes, total_bytes or 0)
Progress = Callable[[str, int, int], None]


class BinError(RuntimeError):
    pass


def bin_dir() -> Path:
    """./bin next to the exe when frozen, else at the repo root."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent / "bin"
    return Path(__file__).resolve().parents[3] / "bin"


def tool(name: str) -> Path:
    return bin_dir() / f"{name}.exe"


def plugin_dir() -> Path:
    """assets/yt-dlp-plugins: the yt-dlp plugin tree VidGrab ships (bundled by PyInstaller; in the repo otherwise).
    Passed as yt-dlp's only --plugin-dirs, so no plugin from the user's profile can change a download."""
    base = getattr(sys, "_MEIPASS", None)
    root = Path(base) if base else Path(__file__).resolve().parents[3]
    return root / "assets" / "yt-dlp-plugins"


def missing() -> list[str]:
    return [n for n in ("yt-dlp", "ffmpeg", "ffprobe") if not tool(n).is_file()]


def _download(url: str, dest: Path, label: str, progress: Progress | None) -> str:
    """Stream url to dest and return its SHA-256 hex digest."""
    h = hashlib.sha256()
    with requests.get(url, stream=True, timeout=TIMEOUT, allow_redirects=True) as r:
        r.raise_for_status()
        total = int(r.headers.get("content-length") or 0)
        done = 0
        with open(dest, "wb") as f:
            for chunk in r.iter_content(1 << 16):
                f.write(chunk)
                h.update(chunk)
                done += len(chunk)
                if progress:
                    progress(label, done, total)
    return h.hexdigest()


def _expected_sum(sums_url: str, filename: str) -> str:
    r = requests.get(sums_url, timeout=TIMEOUT)
    r.raise_for_status()
    for line in r.text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == filename:
            return parts[0].lower()
    raise BinError(f"No published checksum for {filename}")


def _verify(actual: str, sums_url: str, filename: str) -> None:
    expected = _expected_sum(sums_url, filename)
    if actual.lower() != expected:
        raise BinError(f"Checksum mismatch for {filename}: refusing to install it")


def ensure_bins(progress: Progress | None = None, work_dir: str | None = None) -> Path:
    """Download any missing tool into ./bin. Returns the bin dir. Raises BinError."""
    need = missing()
    target = bin_dir()
    if not need:
        return target
    target.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="vidgrab-bins-", dir=work_dir))
    try:
        if "yt-dlp" in need:
            dl = tmp / "yt-dlp.exe"
            _verify(_download(YTDLP_URL, dl, "yt-dlp", progress), YTDLP_SUMS, "yt-dlp.exe")
            shutil.move(str(dl), tool("yt-dlp"))
        if "ffmpeg" in need or "ffprobe" in need:
            z = tmp / FFMPEG_ZIP
            _verify(_download(FFMPEG_URL, z, "ffmpeg", progress), FFMPEG_SUMS, FFMPEG_ZIP)
            with zipfile.ZipFile(z) as zf:
                for name in ("ffmpeg", "ffprobe"):
                    member = next((m for m in zf.namelist() if m.endswith(f"/bin/{name}.exe")), None)
                    if not member:
                        raise BinError(f"{name}.exe not found in {FFMPEG_ZIP}")
                    # Fixed output name: never trust archive paths.
                    with zf.open(member) as src, open(tool(name), "wb") as dst:
                        shutil.copyfileobj(src, dst)
    except requests.RequestException as e:
        raise BinError(f"Could not download tools: {e}") from e
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if missing():
        raise BinError(f"Still missing: {', '.join(missing())}")
    return target


def update_ytdlp(timeout: int = 120) -> tuple[bool, str]:
    """Run `yt-dlp -U`. Returns (ok, output)."""
    exe = tool("yt-dlp")
    if not exe.is_file():
        return False, "yt-dlp.exe is not installed"
    try:
        p = subprocess.run([str(exe), "-U"], capture_output=True, text=True, timeout=timeout,
                           creationflags=NO_WINDOW, encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, str(e)
    return p.returncode == 0, (p.stdout + p.stderr).strip()


if __name__ == "__main__":  # python -m vidgrab.core.bins
    def _p(label: str, done: int, total: int) -> None:
        if total and done % (1 << 22) < (1 << 16):
            print(f"{label}: {done * 100 // total}%", file=sys.stderr)
    print(ensure_bins(_p))
