"""Grid view of the queue: poster cards (16:9 thumbnail, title, site, status chip, 3 px progress line) grouped
into sections, Downloading / Queued / Done / Needs attention, behind the header's LIST / GRID toggle.

It shares the QueueModel with the list; selection, double-click (play) and right-click (the row menu) are routed
to the same main-window actions. Pure layout lives in compute_layout() so it can be unit-tested without widgets.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from PySide6.QtCore import QEvent, QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QMouseEvent, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import QAbstractScrollArea, QWidget

from ..core import quality
from ..core.model import DONE, PAUSED, QUEUED, RUNNING, Item  # noqa: F401
from ..core.status import SECTIONS, section_of  # noqa: F401  (shared with the web server's grid)
from . import icons, theme
from .delegate import _poster_fallback
from .qmodel import QueueModel, fmt_duration, fmt_size, title_of

CARD_W, GAP, PAD = 236, 16, 24
THUMB_H = 133                     # 16:9 of CARD_W
TEXT_H = 92                       # title + site + chip row
CARD_H = THUMB_H + TEXT_H
ZOOM_WIDTHS = (188, 236, 300, 380)  # the four grid zoom levels (card width); the thumbnail stays 16:9
DEFAULT_ZOOM = 1                  # index into ZOOM_WIDTHS (236 px, the original card size)
SECTION_H = 36                    # section label row
HOVER_GROW = 4                    # hovered card grows by this many px on each side


@dataclass
class Section:
    title: str
    label_rect: QRect
    cards: list[tuple[Item, QRect]] = field(default_factory=list)


def compute_layout(items: list[Item], width: int, card_w: int = CARD_W) -> tuple[list[Section], int]:
    """Cards in content coordinates (y grows downwards from 0); returns the sections and the total height.

    card_w is the grid-zoom card width; the thumbnail keeps the 16:9 ratio and the text block its fixed height."""
    card_h = round(card_w * THUMB_H / CARD_W) + TEXT_H
    cols = max(1, (max(0, width - 2 * PAD) + GAP) // (card_w + GAP))
    groups: dict[str, list[Item]] = {s: [] for s in SECTIONS}
    for it in items:
        groups[section_of(it)].append(it)
    y = 8
    out: list[Section] = []
    for name in SECTIONS:
        rows_items = groups[name]
        if not rows_items:
            continue
        sec = Section(name, QRect(PAD, y, max(0, width - 2 * PAD), SECTION_H))
        y += SECTION_H
        for n, it in enumerate(rows_items):
            r, c = divmod(n, cols)
            sec.cards.append((it, QRect(PAD + c * (card_w + GAP), y + r * (card_h + GAP), card_w, card_h)))
        rows = (len(rows_items) + cols - 1) // cols
        y += rows * (card_h + GAP) + 8
        out.append(sec)
    return out, y + PAD


class QueueGrid(QAbstractScrollArea):
    selection_changed = Signal()
    activated = Signal(object)                 # Item (double-click)
    context_requested = Signal(object, QPoint)  # Item, global position
    hover_item = Signal(object, object)         # Item (or None), global QRect of the card
    zoom_changed = Signal(int)                 # new zoom level (index into ZOOM_WIDTHS), for persistence

    def __init__(self, model: QueueModel, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("queueGrid")
        self.model = model
        z = getattr(getattr(model, "settings", None), "grid_zoom", DEFAULT_ZOOM)
        self.zoom = min(len(ZOOM_WIDTHS) - 1, max(0, int(z)))  # 0..3 card-size level
        self.selected: set[int] = set()
        self.hover_id: int | None = None
        self.sections: list[Section] = []
        self.content_h = 0
        self.f_sec = theme.font(theme.BODY, 11, 700, spacing=2.0)
        self.f_title = theme.font(theme.BODY, 13, 600)
        self.f_meta = theme.font(theme.BODY, 11)
        self.f_chip = theme.font(theme.BODY, 10, 700, spacing=0.5)
        self.f_badge = theme.font(theme.BODY, 10, 600)
        self.setFrameShape(QAbstractScrollArea.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.verticalScrollBar().setSingleStep(40)
        self.viewport().setMouseTracking(True)
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        for sig in (model.rowsInserted, model.rowsRemoved, model.modelReset, model.layoutChanged):
            sig.connect(self.relayout)
        model.dataChanged.connect(self._changed)

    # --- layout -------------------------------------------------------------------------------------
    def _card_w(self) -> int:
        return ZOOM_WIDTHS[self.zoom]

    def relayout(self, *_) -> None:
        self.sections, self.content_h = compute_layout(self.model.items, self.viewport().width(), self._card_w())
        live = {i.id for i in self.model.items}
        self.selected &= live
        sb = self.verticalScrollBar()
        sb.setRange(0, max(0, self.content_h - self.viewport().height()))
        sb.setPageStep(self.viewport().height())
        self.viewport().update()

    def _changed(self, *_) -> None:
        # a status change can move a card to another section
        self.sections, self.content_h = compute_layout(self.model.items, self.viewport().width(), self._card_w())
        self.verticalScrollBar().setRange(0, max(0, self.content_h - self.viewport().height()))
        self.viewport().update()

    # --- zoom ---------------------------------------------------------------------------------------
    def set_zoom(self, level: int) -> None:
        level = min(len(ZOOM_WIDTHS) - 1, max(0, int(level)))
        if level != self.zoom:
            self.zoom = level
            self.relayout()
            self.zoom_changed.emit(level)

    def zoom_in(self) -> None:
        self.set_zoom(self.zoom + 1)

    def zoom_out(self) -> None:
        self.set_zoom(self.zoom - 1)

    def wheelEvent(self, e) -> None:
        if e.modifiers() & Qt.KeyboardModifier.ControlModifier:  # Ctrl+wheel = zoom the cards
            self.set_zoom(self.zoom + (1 if e.angleDelta().y() > 0 else -1))
            e.accept()
        else:
            super().wheelEvent(e)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self.relayout()

    def showEvent(self, e) -> None:
        super().showEvent(e)
        self.relayout()

    def _offset(self) -> int:
        return self.verticalScrollBar().value()

    def card_at(self, pt: QPoint) -> tuple[Item, QRect] | None:
        y = pt.y() + self._offset()
        for sec in self.sections:
            for it, r in sec.cards:
                if r.contains(pt.x(), y):
                    return it, r
        return None

    def selected_items(self) -> list[Item]:
        return [i for i in self.model.items if i.id in self.selected]

    def select_only(self, it: Item) -> None:
        self.selected = {it.id}
        self.viewport().update()
        self.selection_changed.emit()

    # --- painting -----------------------------------------------------------------------------------
    def paintEvent(self, e) -> None:
        p = QPainter(self.viewport())
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        vp = self.viewport().rect()
        p.fillRect(vp, QColor(theme.BG))
        if not self.model.items:
            self._paint_empty(p, vp)
            p.end()
            return
        off = self._offset()
        hovered: tuple[Item, QRect] | None = None
        for sec in self.sections:
            lr = sec.label_rect.translated(0, -off)
            if lr.bottom() >= 0 and lr.top() <= vp.bottom():
                p.setFont(self.f_sec)
                p.setPen(QColor(theme.TEXT3))
                p.drawText(lr, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                           f"{sec.title.upper()} · {len(sec.cards)}")
                p.fillRect(QRect(lr.left(), lr.bottom() - 1, lr.width(), 1), QColor(theme.PANEL2))
            for it, r in sec.cards:
                cr = r.translated(0, -off)
                if cr.bottom() < 0 or cr.top() > vp.bottom():
                    continue
                if it.id == self.hover_id:
                    hovered = (it, cr)  # painted last, on top of its neighbours
                    continue
                self._paint_card(p, it, cr, it.id in self.selected, False)
        if hovered:
            it, cr = hovered
            self._paint_card(p, it, cr.adjusted(-HOVER_GROW, -HOVER_GROW, HOVER_GROW, HOVER_GROW), it.id in self.selected, True)
        p.end()

    def _paint_card(self, p: QPainter, it: Item, r: QRect, selected: bool, hovered: bool) -> None:
        path = QPainterPath()
        path.addRoundedRect(QRectF(r), 6, 6)
        p.save()
        p.setClipPath(path)
        p.fillRect(r, QColor(theme.PANEL2 if hovered else theme.PANEL))
        th = int(THUMB_H * r.width() / CARD_W)
        thumb = QRect(r.left(), r.top(), r.width(), th)
        pm: QPixmap | None = self.model.thumb(it.id)
        if pm and not pm.isNull():
            scaled = pm.scaled(thumb.width(), thumb.height(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                               Qt.TransformationMode.SmoothTransformation)
            p.drawPixmap(thumb.left() - (scaled.width() - thumb.width()) // 2,
                         thumb.top() - (scaled.height() - thumb.height()) // 2, scaled)
        else:
            _poster_fallback(p, QRectF(thumb), it, selected or hovered)
        # 3 px progress line at the bottom of the thumbnail while downloading
        if it.status == RUNNING and it.percent:
            y = thumb.bottom() - 2
            p.fillRect(QRect(thumb.left(), y, thumb.width(), 3), QColor(theme.BORDER))
            p.fillRect(QRect(thumb.left(), y, int(thumb.width() * min(100.0, it.percent) / 100), 3), QColor(theme.RED))
        dur = fmt_duration(it.duration_s)
        if dur:
            fm = QFontMetrics(self.f_badge)
            w = fm.horizontalAdvance(dur) + 8
            br = QRectF(thumb.right() - 6 - w, thumb.bottom() - 6 - 15 - (3 if it.status == RUNNING else 0), w, 15)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 190))
            p.drawRoundedRect(br, 2, 2)
            p.setPen(QColor(theme.TEXT))
            p.setFont(self.f_badge)
            p.drawText(br, Qt.AlignmentFlag.AlignCenter, dur)
        q = quality.actual_label(it, self.model.settings) if it.status == DONE else ""
        if q:  # quality badge, top-left of the thumbnail
            fm = QFontMetrics(self.f_badge)
            qw = fm.horizontalAdvance(q) + 8
            qr = QRectF(thumb.left() + 6, thumb.top() + 6, qw, 15)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 190))
            p.drawRoundedRect(qr, 2, 2)
            p.setPen(QColor(theme.TEXT))
            p.setFont(self.f_badge)
            p.drawText(qr, Qt.AlignmentFlag.AlignCenter, q)
        # text block
        x0, w = r.left() + 10, r.width() - 20
        fm_t, fm_m = QFontMetrics(self.f_title), QFontMetrics(self.f_meta)
        p.setFont(self.f_title)
        p.setPen(QColor(theme.TEXT))
        p.drawText(QRect(x0, thumb.bottom() + 8, w, fm_t.height()), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   fm_t.elidedText(title_of(it), Qt.TextElideMode.ElideRight, w))
        meta = it.site
        extra = fmt_size(it.size_bytes) if it.size_bytes else ""
        if it.status == RUNNING and it.percent:
            extra = f"{it.percent:.0f}%" + (f" · {extra}" if extra else "")
        p.setFont(self.f_meta)
        p.setPen(QColor(theme.TEXT2))
        my = thumb.bottom() + 8 + fm_t.height() + 2
        p.drawText(QRect(x0, my, w, fm_m.height()), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   fm_m.elidedText(meta + (f" · {extra}" if extra else ""), Qt.TextElideMode.ElideRight, w))
        # chip
        text, state, icon = theme.chip_for(it)
        bg, fg, bd = theme.CHIP_STYLE[state]
        fm_c = QFontMetrics(self.f_chip)
        cw = min(8 + 12 + 6 + fm_c.horizontalAdvance(text) + 8, w)
        cr = QRectF(x0, r.bottom() - 10 - 20, cw, 20)
        p.setPen(QPen(QColor(bd), 1))
        p.setBrush(QColor(bg) if bg != "transparent" else Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(cr.adjusted(0.5, 0.5, -0.5, -0.5), 3, 3)
        icons.paint(p, icon, cr.left() + 8, cr.top() + 4, 12, fg, 2.2)
        p.setFont(self.f_chip)
        p.setPen(QColor(fg))
        p.drawText(QRectF(cr.left() + 26, cr.top(), cr.width() - 34, cr.height()),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   fm_c.elidedText(text, Qt.TextElideMode.ElideRight, int(cr.width() - 34)))
        p.restore()
        if selected:
            p.setPen(QPen(QColor(theme.RED), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)

    def _paint_empty(self, p: QPainter, r: QRect) -> None:
        p.setFont(theme.display_font(26, 1.0))
        p.setPen(QColor(theme.TEXT2))
        p.drawText(r.adjusted(0, -30, 0, -30), Qt.AlignmentFlag.AlignCenter, "The queue is empty")
        p.setFont(theme.font(theme.BODY, 13))
        p.setPen(QColor(theme.TEXT3))
        p.drawText(r.adjusted(0, 16, 0, 16), Qt.AlignmentFlag.AlignCenter,
                   "Add URLs, import a .txt, paste, or drop links and files onto this window")

    # --- mouse --------------------------------------------------------------------------------------
    def _emit_hover(self, hit) -> None:
        if hit is None:
            self.hover_item.emit(None, None)
            return
        it, r = hit
        vp = r.translated(0, -self._offset())  # content -> viewport
        tl = self.viewport().mapToGlobal(vp.topLeft())
        self.hover_item.emit(it, QRect(tl.x(), tl.y(), r.width(), r.height()))

    def mouseMoveEvent(self, e: QMouseEvent) -> None:
        hit = self.card_at(e.position().toPoint())
        hid = hit[0].id if hit else None
        if hid != self.hover_id:
            self.hover_id = hid
            self.viewport().update()
            self._emit_hover(hit)
        super().mouseMoveEvent(e)

    def leaveEvent(self, e) -> None:
        super().leaveEvent(e)
        if self.hover_id is not None:
            self.hover_id = None
            self.viewport().update()
            self.hover_item.emit(None, None)

    def mousePressEvent(self, e: QMouseEvent) -> None:
        hit = self.card_at(e.position().toPoint())
        if hit is None:
            if e.button() == Qt.MouseButton.LeftButton and self.selected:
                self.selected.clear()
                self.viewport().update()
                self.selection_changed.emit()
            return super().mousePressEvent(e)
        it = hit[0]
        if e.button() == Qt.MouseButton.LeftButton:
            if e.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self.selected ^= {it.id}
            else:
                self.selected = {it.id}
            self.viewport().update()
            self.selection_changed.emit()
        elif e.button() == Qt.MouseButton.RightButton:
            if it.id not in self.selected:
                self.select_only(it)
            self.context_requested.emit(it, e.globalPosition().toPoint())
        super().mousePressEvent(e)

    def mouseDoubleClickEvent(self, e: QMouseEvent) -> None:
        hit = self.card_at(e.position().toPoint())
        if hit and e.button() == Qt.MouseButton.LeftButton:
            self.activated.emit(hit[0])
        super().mouseDoubleClickEvent(e)

    def event(self, e: QEvent) -> bool:
        if e.type() == QEvent.Type.ToolTip:
            hit = self.card_at(self.viewport().mapFromGlobal(e.globalPos()))
            if hit:
                it = hit[0]
                self.setToolTip(f"<b>{title_of(it)}</b><br>{it.status}: {it.reason or ''}<br>{it.url}")
            else:
                self.setToolTip("")
        return super().event(e)
