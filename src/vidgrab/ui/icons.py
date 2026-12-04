"""16 px stroke icons (the mockup's SVG symbols) rendered with QtSvg into cached pixmaps."""
from __future__ import annotations

from PySide6.QtCore import QByteArray, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from . import paths

# Paths from design/mockup-main.html (viewBox 0 0 16 16, stroke 1.75, round caps) plus a few extras.
_PATHS: dict[str, str] = {
    "check": '<path d="M3 8.5l3.2 3L13 4.5"/>',
    "down": '<path d="M8 2.5v8M4.5 7.5L8 11l3.5-3.5M3 13.5h10"/>',
    "clock": '<circle cx="8" cy="8" r="5.5"/><path d="M8 5v3.2l2 1.3"/>',
    "shield": '<path d="M8 2l5 2v4c0 3-2.2 4.8-5 6-2.8-1.2-5-3-5-6V4z"/><path d="M6 8l1.5 1.5L10 6.8"/>',
    "lock": '<rect x="3.5" y="7" width="9" height="6.5" rx="1.2"/><path d="M5.5 7V5.2a2.5 2.5 0 015 0V7"/>',
    "key": '<circle cx="5.5" cy="10.5" r="2.7"/><path d="M7.4 8.6L13 3M10.5 5.5l1.7 1.7"/>',
    "xc": '<circle cx="8" cy="8" r="5.5"/><path d="M5.8 5.8l4.4 4.4M10.2 5.8l-4.4 4.4"/>',
    "retry": '<path d="M13 8a5 5 0 11-1.6-3.7M13 2.5v3h-3"/>',
    "folder": '<path d="M2 4.5A1.5 1.5 0 013.5 3H6l1.5 1.7h5A1.5 1.5 0 0114 6.2v5.3a1.5 1.5 0 01-1.5 1.5h-9A1.5 1.5 0 012 11.5z"/>',
    "x": '<path d="M4 4l8 8M12 4l-8 8"/>',
    "plus": '<path d="M8 3v10M3 8h10"/>',
    "file": '<path d="M4 2h5l3.5 3.5V14H4zM9 2v4h3.5"/>',
    "paste": '<rect x="3" y="3.5" width="10" height="10.5" rx="1.5"/><path d="M6 3.5V2.5h4v1M5.5 8h5M5.5 10.5h3"/>',
    "play": '<path d="M5 3l8 5-8 5z" fill="currentColor"/>',
    "pause": '<path d="M5.5 3.5v9M10.5 3.5v9"/>',
    "stop": '<rect x="4" y="4" width="8" height="8" rx="1"/>',
    "gear": '<circle cx="8" cy="8" r="2.2"/><path d="M8 1.8v1.7M8 12.5v1.7M1.8 8h1.7M12.5 8h1.7M3.6 3.6l1.2 1.2M11.2 11.2l1.2 1.2M12.4 3.6l-1.2 1.2M4.8 11.2l-1.2 1.2"/>',
    "chev": '<path d="M6 3.5L10.5 8 6 12.5"/>',
    "chevl": '<path d="M10 3.5L5.5 8 10 12.5"/>',
    "chevd": '<path d="M3.5 6L8 10.5 12.5 6"/>',
    "chevu": '<path d="M3.5 10L8 5.5 12.5 10"/>',
    "filter": '<path d="M2.5 4h11l-4.2 5v3.3l-2.6 1.2V9z"/>',
    "list": '<path d="M3 4h10M3 8h10M3 12h10"/>',
    "chart": '<path d="M2 14h12"/><path d="M4 14V8M8 14V3M12 14V6"/>',
    "alert": '<path d="M8 2.5l6 11H2z"/><path d="M8 6.5v3M8 11.3v.2"/>',
    "search": '<circle cx="7" cy="7" r="4.2"/><path d="M10.2 10.2L13.5 13.5"/>',
    "globe": '<circle cx="8" cy="8" r="5.5"/><path d="M2.5 8h11M8 2.5c2 2 2 9 0 11M8 2.5c-2 2-2 9 0 11"/>',
    "copy": '<rect x="5.5" y="5.5" width="8" height="8" rx="1.2"/><path d="M3 10.5V3.8A.8.8 0 013.8 3h6.7"/>',
    "trash": '<path d="M3 4.5h10M6.5 4.5V3h3v1.5M4.5 4.5l.7 8.5h5.6l.7-8.5"/>',
    "volume": '<path d="M3 6.5h2.5L9 3.5v9L5.5 9.5H3z"/><path d="M11 6a3 3 0 010 4M12.5 4.2a5.5 5.5 0 010 7.6"/>',
    "mute": '<path d="M3 6.5h2.5L9 3.5v9L5.5 9.5H3z"/><path d="M11 6.5l3 3M14 6.5l-3 3"/>',
    "full": '<path d="M3 6V3h3M13 6V3h-3M3 10v3h3M13 10v3h-3"/>',
    "unfull": '<path d="M6 3v3H3M10 3v3h3M6 13v-3H3M10 13v-3h3"/>',
    "update": '<path d="M8 13.5v-8M4.5 8.5L8 5l3.5 3.5"/><path d="M3 2.5h10"/>',
    "export": '<path d="M8 2.5v8M4.5 7L8 10.5 11.5 7"/><path d="M3 13.5h10"/>',
    "info": '<circle cx="8" cy="8" r="5.5"/><path d="M8 7.3v3.5M8 5v.2"/>',
    "dot": '<circle cx="8" cy="8" r="3.5" fill="currentColor" stroke="none"/>',
    "quality": '<rect x="2" y="3.5" width="12" height="9" rx="1.5"/><path d="M5 9.5l2-3 2 2 2-2.5"/>',
    "star": '<path d="M8 2.1 9.5 6.3 13.9 6.4 10.4 9.1 11.7 13.3 8 10.8 4.3 13.3 5.6 9.1 2.1 6.4 6.5 6.3Z"/>',
    "starfill": '<path d="M8 2.1 9.5 6.3 13.9 6.4 10.4 9.1 11.7 13.3 8 10.8 4.3 13.3 5.6 9.1 2.1 6.4 6.5 6.3Z" fill="currentColor"/>',
    "edit": '<path d="M3.8 12.2l.9-2.8 6-6 1.9 1.9-6 6z"/><path d="M9.2 4.9l1.9 1.9"/>',
    "code": '<path d="M5.5 4.5L2 8l3.5 3.5M10.5 4.5L14 8l-3.5 3.5"/>',   # the names switch: angle brackets
    "dots": '<circle cx="8" cy="3.4" r="1.3" fill="currentColor" stroke="none"/><circle cx="8" cy="8" r="1.3" fill="currentColor" stroke="none"/><circle cx="8" cy="12.6" r="1.3" fill="currentColor" stroke="none"/>',
}

_cache: dict[tuple, QPixmap] = {}


def svg(name: str, color: str, stroke: float = 1.75) -> str:
    body = _PATHS[name].replace("currentColor", color)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" fill="none" stroke="{color}" '
            f'stroke-width="{stroke}" stroke-linecap="round" stroke-linejoin="round">{body}</svg>')


def pixmap(name: str, color: str = "#FFFFFF", size: int = 16, stroke: float = 1.75, dpr: float = 1.0) -> QPixmap:
    key = (name, color, size, stroke, dpr)
    pm = _cache.get(key)
    if pm is None:
        px = int(size * dpr)
        pm = QPixmap(px, px)
        pm.fill(Qt.GlobalColor.transparent)
        r = QSvgRenderer(QByteArray(svg(name, color, stroke).encode()))
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r.render(p, QRectF(0, 0, px, px))
        p.end()
        pm.setDevicePixelRatio(dpr)
        _cache[key] = pm
    return pm


def icon(name: str, color: str = "#FFFFFF", size: int = 16, stroke: float = 1.75) -> QIcon:
    ic = QIcon()
    for dpr in (1.0, 2.0):
        ic.addPixmap(pixmap(name, color, size, stroke, dpr))
    return ic


def paint(p: QPainter, name: str, x: float, y: float, size: int, color: str, stroke: float = 1.75) -> None:
    dpr = p.device().devicePixelRatioF() if p.device() else 1.0
    p.drawPixmap(int(x), int(y), pixmap(name, color, size, stroke, dpr))


def logo_pixmap(size: int = 32, dpr: float = 1.0) -> QPixmap:
    px = int(size * dpr)
    pm = QPixmap(px, px)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    r = QSvgRenderer(str(paths.logo_svg()))
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    r.render(p, QRectF(0, 0, px, px))
    p.end()
    return pm


def lockup_pixmap(logo_px: int, word_px: int, parts: tuple[tuple[str, str], ...], font: QFont, body_y: float,
                  gap: int, dpr: float = 1.0, pad: int = 2) -> QPixmap:
    """The mark with the wordmark beside it as one picture: the word's caps are centred on the mark's body (body_y,
    a fraction of the mark's height) and start gap px right of the mark's edge AT THAT HEIGHT, not of the leaf tip
    above, so the pair reads as one mark. Width follows from the word."""
    mark = logo_pixmap(logo_px, dpr)
    word = text_pixmap(parts, font, dpr, pad)
    cap = QFontMetrics(font).capHeight()
    word_y = round(body_y * logo_px - cap / 2 - pad)
    img = mark.toImage()
    rows = range(max(0, int((word_y + pad) * dpr)), min(img.height(), int((word_y + pad + cap) * dpr)))
    right = max((x for y in rows for x in range(img.width()) if (img.pixel(x, y) >> 24) > 8), default=img.width())
    word_x = int(right / dpr) + 1 + gap
    pm = QPixmap(int((word_x + word.width() / dpr) * dpr), int(logo_px * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.drawPixmap(0, 0, mark)
    p.drawPixmap(word_x, word_y, word)
    p.end()
    return pm


def text_pixmap(parts: tuple[tuple[str, str], ...], font: QFont, dpr: float = 1.0, pad: int = 2) -> QPixmap:
    """Capital text drawn tight to its cap height, each (text, colour) part in its own colour: the VIDGRAB wordmark.
    The pixmap is cap height + 2 * pad tall, so a label can place the caps' centre exactly where it wants."""
    fm = QFontMetrics(font)
    w = sum(fm.horizontalAdvance(t) for t, _ in parts) + 2 * pad
    h = fm.capHeight() + 2 * pad
    pm = QPixmap(int(w * dpr), int(h * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
    p.setFont(font)
    x, baseline = float(pad), float(pad + fm.capHeight())
    for text, colour in parts:
        p.setPen(QColor(colour))
        p.drawText(QPointF(x, baseline), text)
        x += fm.horizontalAdvance(text)
    p.end()
    return pm


def icon_size(n: int = 16) -> QSize:
    return QSize(n, n)
