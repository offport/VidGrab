"""Canvas view: an infinite, draggable, zoomable wall of video frames (the third view, after List and Grid).

It reads a frames.json manifest from the library folder (generated separately by a frame-extraction script) and
lays the frames out as cards on a virtual (col, row) grid. The grid is unbounded: every cell maps deterministically
to one frame from the manifest, so dragging into new territory "spawns" more cards (the manifest repeats). Drag to
pan with momentum on release; the wheel zooms about the cursor (0.2x - 4x). Clicking a card plays that video.

This is the Qt rendering of the spec's web engine: instead of a CSS-transformed <div>, a painted widget maps the
world through screen = world * scale + offset, and visible cells are computed by inverting that per frame.
"""
from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QWidget

from . import icons, theme

CARD_W, CARD_H, GAP = 260, 146, 0   # GAP 0 = frames tile flush, no wasted margin
CELL_W, CELL_H = CARD_W + GAP, CARD_H + GAP
MIN_SCALE, MAX_SCALE = 0.2, 4.0


def _cell_index(col: int, row: int, n: int) -> int:
    """Deterministic frame for a cell, so a cell always shows the same frame and panning reveals the manifest."""
    h = (col * 73856093) ^ (row * 19349663)
    return (h & 0x7FFFFFFF) % n


class CanvasView(QWidget):
    activated = Signal(object)   # a frame dict: play that video

    def __init__(self, settings, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("canvasView")
        self.settings = settings
        self.library: Path | None = None
        self._all_frames: list[dict] = []   # every frame from frames.json
        self.frames: list[dict] = []        # the frames actually tiled: _all_frames filtered by the search query
        self._query = ""                     # lower-case search text; "" shows every frame
        self.error = ""
        self._status = ""   # transient progress text shown over an empty canvas
        self._progress: tuple[int, int] | None = None   # (done, total) -> a red ring while extracting frames
        self.ox, self.oy, self.scale = 40.0, 40.0, 1.0
        self._cache: dict[str, QPixmap | None] = {}
        self._drag = False
        self._moved = False
        self._last = QPointF()
        self._press = QPointF()
        self._vx = self._vy = 0.0
        self._momentum = QTimer(self)
        self._momentum.setInterval(16)
        self._momentum.timeout.connect(self._coast)
        self.f_title = theme.font(theme.BODY, 12, 600)
        self.f_badge = theme.font(theme.BODY, 10, 700)
        self.f_empty = theme.font(theme.BODY, 13)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    # --- data --------------------------------------------------------------------------------------
    def set_library(self, library: str | Path) -> None:
        self.library = Path(library)

    def refresh_thumbs(self) -> None:
        """Drop cached frame images and repaint (e.g. after the frames were regenerated)."""
        self._cache = {}
        self.update()

    def set_status(self, text: str) -> None:
        """Plain progress text shown while the canvas is empty."""
        self._status, self._progress = text or "", None
        self.update()

    def set_progress(self, done: int, total: int) -> None:
        """Show the Netflix-style red ring with done/total in the centre (frame extraction)."""
        self._status, self._progress = "", (int(done), int(total))
        self.update()

    def reload(self) -> None:
        """Load frames.json from the library folder (best effort)."""
        self._all_frames, self.frames, self.error = [], [], ""
        self._cache, self._status, self._progress = {}, "", None
        if not self.library or not self.library.is_dir():
            self.error = "The library folder is not available."
        else:
            path = self.library / "frames.json"
            if not path.exists():
                self.error = "No frames yet.  Settings menu (gear) -> Generate Canvas frames."
            else:
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    self._all_frames = [f for f in data if isinstance(f, dict) and f.get("frameFile")]
                    if not self._all_frames:
                        self.error = "frames.json has no frames."
                except (OSError, ValueError) as e:
                    self.error = f"Could not read frames.json ({type(e).__name__})."
        self._apply_query()
        self._momentum.stop()
        self.update()

    @staticmethod
    def _frame_text(f: dict) -> str:
        """Everything a Canvas search matches a frame against: title, video file name, genre and site."""
        return " ".join(str(f.get(k) or "") for k in ("title", "videoFile", "genre", "site")).lower()

    def _apply_query(self) -> None:
        """Keep only the frames whose video matches the search: every space-separated word must appear (any
        order), not necessarily together. Empty query shows every frame."""
        terms = self._query.split()
        if not terms:
            self.frames = list(self._all_frames)
        else:
            self.frames = [f for f in self._all_frames if all(t in self._frame_text(f) for t in terms)]

    def set_query(self, text: str) -> None:
        """Filter the frame wall to the videos matching the shared search bar (same query as the list/grid)."""
        q = (text or "").strip().lower()
        if q == self._query:
            return
        self._query = q
        self._apply_query()
        self.ox, self.oy, self.scale = 40.0, 40.0, 1.0  # jump back to the start so the matches are in view
        self._momentum.stop()
        self.update()

    def _thumb(self, frame_file: str) -> QPixmap | None:
        if frame_file in self._cache:
            return self._cache[frame_file]
        pm = QPixmap(str(self.library / frame_file)) if self.library else QPixmap()
        if pm.isNull():
            self._cache[frame_file] = None
            return None
        pm = pm.scaled(CARD_W, CARD_H, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                       Qt.TransformationMode.SmoothTransformation)
        self._cache[frame_file] = pm
        return pm

    # --- painting ----------------------------------------------------------------------------------
    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(theme.BG))
        if not self.frames:
            if self._progress is not None:
                self._paint_progress(p)
            else:
                p.setFont(self.f_empty)
                p.setPen(QColor(theme.TEXT2))
                no_match = "No frames match the search." if self._query and self._all_frames else "No frames to show."
                p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                           self._status or self.error or no_match)
            p.end()
            return
        w, h, s = self.width(), self.height(), self.scale
        col0 = int((-self.ox / s) // CELL_W) - 1
        row0 = int((-self.oy / s) // CELL_H) - 1
        col1 = int(((w - self.ox) / s) // CELL_W) + 1
        row1 = int(((h - self.oy) / s) // CELL_H) + 1
        n = len(self.frames)
        show_text = s >= 0.45
        for row in range(row0, row1 + 1):
            for col in range(col0, col1 + 1):
                x = col * CELL_W * s + self.ox
                y = row * CELL_H * s + self.oy
                card = QRectF(x, y, CARD_W * s, CARD_H * s)
                if not card.intersects(QRectF(self.rect())):
                    continue
                self._paint_card(p, card, self.frames[_cell_index(col, row, n)], show_text)
        p.end()

    def _paint_progress(self, p: QPainter) -> None:
        """A red ring (Netflix-style) with done/total in the centre; no file name."""
        done, total = self._progress
        R = 54.0
        cx, cy = self.width() / 2.0, self.height() / 2.0
        ring = QRectF(cx - R, cy - R, 2 * R, 2 * R)
        frac = (done / total) if total else 0.0
        track = QPen(QColor(theme.PANEL2), 7)                # dim full-circle track
        p.setPen(track)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(ring, 0, 360 * 16)
        arc = QPen(QColor(theme.RED), 7)                     # red progress arc, from 12 o'clock, clockwise
        arc.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(arc)
        p.drawArc(ring, 90 * 16, -int(360 * 16 * frac))
        if total:
            p.setFont(QFont(self.f_title.family(), 20, QFont.Weight.Bold))
            p.setPen(QColor(theme.TEXT))
            p.drawText(ring, Qt.AlignmentFlag.AlignCenter, f"{done}/{total}")

    def _paint_card(self, p: QPainter, card: QRectF, frame: dict, show_text: bool) -> None:
        path = QPainterPath()
        path.addRect(card)                 # square corners so flush frames tile with no gaps
        p.save()
        p.setClipPath(path)
        pm = self._thumb(frame["frameFile"])
        if pm is not None:
            scaled = pm.scaled(card.size().toSize(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                               Qt.TransformationMode.SmoothTransformation)
            p.drawPixmap(card.topLeft(), scaled)
        else:
            p.fillRect(card, QColor(theme.PANEL2))
            icons.paint(p, "play", card.center().x() - 10, card.center().y() - 10, 20, "#4A4A4A")
        if show_text:
            band = QRectF(card.left(), card.bottom() - 30, card.width(), 30)
            p.fillRect(band, QColor(0, 0, 0, 150))
            fm = QFontMetrics(self.f_title)
            p.setFont(self.f_title)
            p.setPen(QColor(theme.TEXT))
            title = frame.get("title") or Path(frame.get("videoFile", "")).stem or "video"
            p.drawText(band.adjusted(8, 0, -8, -2), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                       fm.elidedText(title, Qt.TextElideMode.ElideRight, int(band.width() - 16)))
            ts = str(frame.get("timestamp") or "")
            if ts:
                p.setFont(self.f_badge)
                bw = QFontMetrics(self.f_badge).horizontalAdvance(ts) + 12
                badge = QRectF(card.right() - bw - 6, card.top() + 6, bw, 16)
                p.fillRect(badge, QColor(0, 0, 0, 170))
                p.setPen(QColor(theme.TEXT))
                p.drawText(badge, Qt.AlignmentFlag.AlignCenter, ts)
        p.restore()
        p.setPen(QColor(theme.BORDER))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)

    # --- interaction -------------------------------------------------------------------------------
    def wheelEvent(self, e) -> None:
        if not self.frames:
            return
        cursor = e.position()
        factor = 1.2 ** (e.angleDelta().y() / 120.0)
        new_scale = max(MIN_SCALE, min(MAX_SCALE, self.scale * factor))
        if new_scale == self.scale:
            return
        wx = (cursor.x() - self.ox) / self.scale   # keep the world point under the cursor fixed
        wy = (cursor.y() - self.oy) / self.scale
        self.scale = new_scale
        self.ox = cursor.x() - wx * new_scale
        self.oy = cursor.y() - wy * new_scale
        e.accept()
        self.update()

    def mousePressEvent(self, e) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            self._momentum.stop()
            self._drag = True
            self._moved = False
            self._press = self._last = e.position()
            self._vx = self._vy = 0.0
            self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, e) -> None:
        if self._drag:
            d = e.position() - self._last
            self.ox += d.x()
            self.oy += d.y()
            self._vx, self._vy = d.x(), d.y()
            self._last = e.position()
            if (e.position() - self._press).manhattanLength() > 4:
                self._moved = True
            self.update()

    def mouseReleaseEvent(self, e) -> None:
        if e.button() != Qt.MouseButton.LeftButton:
            return
        self._drag = False
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        if not self._moved:                       # a click (not a drag): open the card under the cursor
            frame = self._frame_at(self._press)
            if frame is not None:
                self.activated.emit(frame)
        elif abs(self._vx) > 1 or abs(self._vy) > 1:
            self._momentum.start()

    def _coast(self) -> None:
        self.ox += self._vx
        self.oy += self._vy
        self._vx *= 0.92
        self._vy *= 0.92
        if abs(self._vx) < 0.5 and abs(self._vy) < 0.5:
            self._momentum.stop()
        self.update()

    def _frame_at(self, pos: QPointF) -> dict | None:
        if not self.frames:
            return None
        wx = (pos.x() - self.ox) / self.scale
        wy = (pos.y() - self.oy) / self.scale
        col, row = int(wx // CELL_W), int(wy // CELL_H)
        if (wx - col * CELL_W) > CARD_W or (wy - row * CELL_H) > CARD_H:
            return None                            # clicked in the gap between cards
        return self.frames[_cell_index(col, row, len(self.frames))]
