"""The server-side TLS context for HTTPS with VidGrab's own certificate (serve/selfsigned.py)."""
from __future__ import annotations

import ssl
from pathlib import Path


def make_context(certfile: Path | str, keyfile: Path | str) -> ssl.SSLContext:
    """A server-side TLS context: TLS 1.2+, the given chain."""
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(str(certfile), str(keyfile))
    return ctx
