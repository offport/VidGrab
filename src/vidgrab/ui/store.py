"""Persistence, under %LOCALAPPDATA%/VidGrab. No QSettings, no registry.

VidGrab is always incognito: no settings file, no queue, no history. One thing is kept, on purpose:

serve.bin      the serve set-up (port, where, how, user name, password hash, auto-start), because a phone must keep
               working across restarts and the Lock uses the same sign-in. Protected with Windows DPAPI for this
               account (core/dpapi.py); the password is in it only as a salted hash, never itself.
"""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from ..core import dpapi
from ..core.model import SERVE_KEYS, SERVE_NETWORKS, SERVE_TLS_MODES, Settings
from ..core.privacy import default_state_dir


def serve_path() -> Path:
    return default_state_dir() / "serve.bin"


def _clean_serve(d: dict) -> dict:
    """Only the serve keys, each of the right type and within range; anything odd falls back to the default."""
    dflt = Settings()
    out: dict = {}
    for k in SERVE_KEYS:
        v, want = d.get(k, None), getattr(dflt, k)
        if isinstance(want, bool):
            out[k] = bool(v) if isinstance(v, bool) else want
        elif isinstance(want, int):
            out[k] = v if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 65535 else want
        else:
            out[k] = v if isinstance(v, str) else want
    if out["serve_network"] not in SERVE_NETWORKS:
        out["serve_network"] = dflt.serve_network
    if out["serve_tls"] not in SERVE_TLS_MODES:
        out["serve_tls"] = dflt.serve_tls
    return out


def load_serve() -> dict:
    """The kept serve set-up as {serve_*: value}, or {} when there is none (or it belongs to another account)."""
    p = serve_path()
    if not p.is_file():
        return {}
    try:
        return _clean_serve(json.loads(dpapi.unprotect(p.read_bytes()).decode("utf-8")))
    except (OSError, ValueError, AttributeError):
        return {}


def save_serve(s: Settings) -> bool:
    """Keep the serve set-up. Returns True when written."""
    p = serve_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    body = dpapi.protect(json.dumps({k: getattr(s, k) for k in SERVE_KEYS}).encode("utf-8"))
    tmp = p.with_suffix(".tmp")
    tmp.write_bytes(body)
    tmp.replace(p)
    return True


def forget_serve() -> bool:
    """Remove the kept serve set-up (the sign-in included). Returns True when there was one."""
    p = serve_path()
    try:
        if p.is_file():
            p.unlink()
            return True
    except OSError:
        pass
    return False


def with_serve(s: Settings, kept: dict | None = None) -> Settings:
    """`s` with the kept serve set-up (load_serve() unless given) laid over it."""
    kept = load_serve() if kept is None else _clean_serve(kept)
    return replace(s, **kept) if kept else s


def wipe_state() -> list[Path]:
    """Remove what a version that could switch incognito off left behind (settings.json, queue.json). serve.bin
    stays: it is kept on purpose, and the Serve window's 'Forget' removes it."""
    gone = []
    for name in ("settings.json", "queue.json", "settings.tmp", "queue.tmp"):
        f = default_state_dir() / name
        try:
            if f.is_file():
                f.unlink()
                gone.append(f)
        except OSError:
            pass
    try:
        default_state_dir().rmdir()  # only if empty
    except OSError:
        pass
    return gone
