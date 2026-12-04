# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller onedir build: dist/VidGrab/VidGrab.exe (windowed, icon, fonts + data bundled).

./bin (yt-dlp, ffmpeg, ffprobe) is NOT bundled: the app downloads it next to the exe on first run.
"""
from pathlib import Path

ROOT = Path(SPECPATH)

a = Analysis(
    [str(ROOT / "run_vidgrab.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=[
        (str(ROOT / "assets" / "fonts" / "*.ttf"), "assets/fonts"),
        (str(ROOT / "assets" / "fonts" / "*.txt"), "assets/fonts"),
        (str(ROOT / "assets" / "vidgrab.svg"), "assets"),
        (str(ROOT / "assets" / "vidgrab.ico"), "assets"),
        (str(ROOT / "data" / "ad_domains.txt"), "data"),
        # the web page the Serve button hands to phones (vidgrab/serve): html, css, js, manifest, icons
        (str(ROOT / "assets" / "web" / "*"), "assets/web"),
        # yt-dlp plugin tree, loaded by yt-dlp.exe with --plugin-dirs (source only; no __pycache__)
        (str(ROOT / "assets" / "yt-dlp-plugins" / "vidgrab" / "yt_dlp_plugins" / "postprocessor" / "*.py"),
         "assets/yt-dlp-plugins/vidgrab/yt_dlp_plugins/postprocessor"),
    ],
    # QtWebEngine (Chromium) powers Deep mode (headless capture); it pulls Quick/Qml/WebChannel/Positioning, and
    # QtTest supplies the trusted click that starts gesture-gated players.
    hiddenimports=["PySide6.QtMultimedia", "PySide6.QtMultimediaWidgets", "PySide6.QtSvg",
                   "PySide6.QtWebEngineCore", "PySide6.QtWebEngineWidgets", "PySide6.QtWebChannel",
                   "PySide6.QtTest", "vidgrab.sniff.deep_capture", "segno"],
    hookspath=[],
    runtime_hooks=[],
    excludes=[
        "tkinter", "PySide6.QtPdf", "PySide6.QtPdfWidgets", "PySide6.QtQuick3D",
        "PySide6.QtCharts", "PySide6.QtDataVisualization", "PySide6.Qt3DCore", "PySide6.Qt3DRender",
        "PySide6.QtBluetooth", "PySide6.QtNfc", "PySide6.QtSensors", "PySide6.QtSerialPort",
        "PySide6.QtWebSockets", "PySide6.QtRemoteObjects", "PySide6.QtLocation",
        "PySide6.QtTextToSpeech", "PySide6.QtDesigner", "PySide6.QtHelp",
        "PySide6.QtSql", "PySide6.QtGraphs", "PySide6.QtHttpServer", "PySide6.QtSpatialAudio",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="VidGrab",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=str(ROOT / "assets" / "vidgrab.ico"),
)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="VidGrab")
