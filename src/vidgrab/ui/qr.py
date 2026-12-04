"""The QR code of the serve link, as a pixmap for the Serve window (segno encodes; Qt paints: black modules on a
white tile with the 4-module quiet zone a phone camera needs)."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPainter, QPixmap

try:
    import segno
except ImportError:  # the build bundles it; a bare checkout without it still gets the link, just no code
    segno = None

QUIET = 4


def available() -> bool:
    return segno is not None


def qr_pixmap(text: str, size: int = 176, dpr: float = 1.0) -> QPixmap | None:
    """A `size` x `size` (logical px) pixmap of `text`'s QR code, or None when segno is missing / text is empty."""
    if not text or segno is None:
        return None
    code = segno.make(text, error="m")
    rows = [list(r) for r in code.matrix]
    n = len(rows) + 2 * QUIET
    px = max(1, int(size * dpr) // n)              # whole pixels per module: crisp edges scan better
    side = px * n
    pm = QPixmap(side, side)
    pm.setDevicePixelRatio(dpr)
    pm.fill(QColor("#FFFFFF"))
    p = QPainter(pm)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#000000"))
    for y, row in enumerate(rows):
        for x, on in enumerate(row):
            if on:
                p.drawRect((x + QUIET) * px, (y + QUIET) * px, px, px)
    p.end()
    return pm
