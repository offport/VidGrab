"""Bundled resource paths (assets/, data/) for the repo checkout and the PyInstaller onedir build."""
from __future__ import annotations

import sys
from pathlib import Path


def bundle_root() -> Path:
    base = getattr(sys, "_MEIPASS", None)
    return Path(base) if base else Path(__file__).resolve().parents[3]


def assets_dir() -> Path:
    return bundle_root() / "assets"


def fonts_dir() -> Path:
    return assets_dir() / "fonts"


def icon_file() -> Path:
    return assets_dir() / "vidgrab.ico"


def logo_svg() -> Path:
    return assets_dir() / "vidgrab.svg"
