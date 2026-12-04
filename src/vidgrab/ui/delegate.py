"""Queue rows to the mockup: QStyledItemDelegate paint + the QueueView (hover row, 3 px progress line,
hover action icons) + QueueHeader ("QUEUE · N  LIST GRID", column heads, log toggle). The GRID side of the toggle
switches the main window to the poster-card grid (grid.py)."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QModelIndex, QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (QColor, QFontMetrics, QLinearGradient, QMouseEvent, QPainter, QPainterPath, QPen,
                           QPixmap)
from PySide6.QtWidgets import (QAbstractItemView, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton, QStyle,
                               QStyledItemDelegate, QStyleOptionViewItem, QTableView, QToolTip, QWidget)

from ..core.model import DONE, Item
from . import icons, theme
from .qmodel import (COL_ACTIONS, COL_DATE, COL_DURATION, COL_PROGRESS, COL_QUALITY, COL_REASON,
                     COL_SIZE, COL_SORT_KEY, COL_STATUS, COL_VIDEO, EXTRA_COLS, HEADERS, RIGHT_COLS, WIDTHS,
                     ItemRole, QueueModel, fmt_duration, link_of)

# Column heads that open a filter dropdown when clicked (the rest sort on click).
FILTER_COLS = (COL_STATUS, COL_QUALITY, COL_DURATION, COL_DATE)

ACTIONS = ("star", "folder", "play", "x")  # order of the hover icons at the right of a row
ACTION_SIZE = 28
# The title column must keep this many px before the extra value columns are shown: room for the header's QUEUE · N,
# LIST/GRID toggle and search field (about 400 px together) and for a readable title below them.
TITLE_MIN = 400


def _elide(fm: QFontMetrics, text: str, width: int, mode=Qt.TextElideMode.ElideRight) -> str:
    return fm.elidedText(text, mode, max(0, width))


def _poster_fallback(p: QPainter, rect: QRectF, it: Item, selected: bool) -> None:
    """Placeholder poster shown before a real thumbnail arrives: a soft vertical gradient + the site's monogram,
    instead of a flat grey tile (shared by the list row and the grid card)."""
    g = QLinearGradient(rect.left(), rect.top(), rect.left(), rect.bottom())
    g.setColorAt(0.0, QColor("#242424" if selected else "#1F1F1F"))
    g.setColorAt(1.0, QColor("#121212"))
    p.fillRect(rect, g)
    letter = next((ch for ch in (it.site or it.url or "") if ch.isalnum()), "").upper()
    if letter:
        p.setFont(theme.font(theme.BODY, max(14, int(rect.height() * 0.5)), 800))
        p.setPen(QColor("#343434"))
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, letter)
    else:
        icons.paint(p, "play", rect.center().x() - 9, rect.center().y() - 9, 18, "#3A3A3A")


class QueueDelegate(QStyledItemDelegate):
    def __init__(self, view: "QueueView"):
        super().__init__(view)
        self.view = view
        self.f_title = theme.font(theme.BODY, 14, 600)
        self.f_meta = theme.font(theme.BODY, 12)
        self.f_chip = theme.font(theme.BODY, 11, 700, spacing=0.5)
        self.f_badge = theme.font(theme.BODY, 10, 600)
        self.f_num = theme.font(theme.BODY, 12)

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:
        return QSize(WIDTHS.get(index.column(), 200), theme.ROW_H)

    # --- painting -----------------------------------------------------------------------------------
    def paint(self, p: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        it: Item | None = index.data(ItemRole)
        if it is None:
            return
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r: QRect = option.rect
        row = index.row()
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        hovered = self.view.hover_row == row
        bg = theme.PANEL2 if (selected or hovered) else theme.PANEL
        p.fillRect(r, QColor(bg))
        # bottom divider (1 px, #222) under the whole row
        p.fillRect(QRect(r.left(), r.bottom(), r.width(), 1), QColor(theme.PANEL2))
        c = index.column()
        if c == COL_VIDEO:  # the identity column keeps its thumbnail + left-aligned title/site
            self._paint_video(p, r, it, selected)
        elif c == COL_STATUS:
            self._paint_chip(p, r, it)  # chip centered
        elif c == COL_ACTIONS:
            if selected or hovered:
                self._paint_actions(p, r, it)
        else:  # every data column (method, progress, quality, size, duration, reason) is centered
            f = self.f_meta if c == COL_REASON else self.f_num
            self._paint_text(p, r, index.data(Qt.ItemDataRole.DisplayRole) or "", theme.TEXT2, f,
                             Qt.AlignmentFlag.AlignHCenter)
        p.restore()

    def _paint_video(self, p: QPainter, r: QRect, it: Item, selected: bool) -> None:
        if selected:  # 3 px red left edge (binding)
            p.fillRect(QRect(r.left(), r.top(), 3, r.height()), QColor(theme.RED))
        tx = r.left() + 12
        ty = r.top() + (r.height() - theme.THUMB_H) // 2 - 1
        thumb = QRectF(tx, ty, theme.THUMB_W, theme.THUMB_H)
        path = QPainterPath()
        path.addRoundedRect(thumb, 4, 4)
        pm: QPixmap | None = self.view.model_thumb(it.id)
        p.save()
        p.setClipPath(path)
        if pm and not pm.isNull():
            scaled = pm.scaled(theme.THUMB_W, theme.THUMB_H, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                               Qt.TransformationMode.SmoothTransformation)
            p.drawPixmap(int(tx) - (scaled.width() - theme.THUMB_W) // 2, int(ty) - (scaled.height() - theme.THUMB_H) // 2, scaled)
        else:  # fallback poster: a soft gradient with the site's monogram, instead of a flat grey tile
            _poster_fallback(p, thumb, it, selected)
        p.restore()
        dur = fmt_duration(it.duration_s)
        if dur:
            fm = QFontMetrics(self.f_badge)
            w = fm.horizontalAdvance(dur) + 8
            br = QRectF(thumb.right() - 4 - w, thumb.bottom() - 3 - 15, w, 15)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(0, 0, 0, 190))
            p.drawRoundedRect(br, 2, 2)
            p.setPen(QColor(theme.TEXT))
            p.setFont(self.f_badge)
            p.drawText(br, Qt.AlignmentFlag.AlignCenter, dur)
        x0 = int(thumb.right()) + 14
        w = r.right() - x0 - 12
        fm_t, fm_m = QFontMetrics(self.f_title), QFontMetrics(self.f_meta)
        title = self.view.model().data(self.view.model().index(self.view.model().row_of(it.id), COL_VIDEO)) or it.url
        p.setFont(self.f_title)
        p.setPen(QColor(theme.TEXT))
        p.drawText(QRect(x0, r.top() + 15, w, fm_t.height()), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                   _elide(fm_t, title, w))
        p.setFont(self.f_meta)
        p.setPen(QColor(theme.TEXT2))
        p.drawText(QRect(x0, r.top() + 15 + fm_t.height() + 3, w, fm_m.height()),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, _elide(fm_m, link_of(it) or it.site, w))

    def _paint_chip(self, p: QPainter, r: QRect, it: Item) -> None:
        text, state, icon = theme.chip_for(it)
        bg, fg, bd = theme.CHIP_STYLE[state]
        fm = QFontMetrics(self.f_chip)
        w = 8 + 12 + 6 + fm.horizontalAdvance(text) + 8
        w = min(w, r.width() - 4)
        cr = QRectF(r.left() + (r.width() - w) / 2, r.top() + (r.height() - 22) / 2 - 1, w, 22)  # centered
        p.setPen(QPen(QColor(bd), 1))
        p.setBrush(QColor(bg) if bg != "transparent" else Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(cr.adjusted(0.5, 0.5, -0.5, -0.5), 3, 3)
        icons.paint(p, icon, cr.left() + 8, cr.top() + 5, 12, fg, 2.2)
        p.setFont(self.f_chip)
        p.setPen(QColor(fg))
        p.drawText(QRectF(cr.left() + 26, cr.top(), cr.width() - 34, cr.height()),
                   Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, _elide(fm, text, int(cr.width() - 34)))

    def _paint_text(self, p: QPainter, r: QRect, text: str, color: str, f,
                    align=Qt.AlignmentFlag.AlignHCenter) -> None:
        fm = QFontMetrics(f)
        p.setFont(f)
        p.setPen(QColor(color))
        tr = r.adjusted(8, 0, -8, -2)  # equal side padding so centered text sits truly centered
        p.drawText(tr, align | Qt.AlignmentFlag.AlignVCenter, _elide(fm, text, tr.width()))

    def _paint_actions(self, p: QPainter, r: QRect, it: Item) -> None:
        for name, rect in self.view.action_rects(r).items():
            if name == "star":  # favorite toggle: filled red when starred, outline otherwise; works for any row
                icons.paint(p, "starfill" if it.favorite else "star", rect.left() + 6, rect.top() + 6, 16,
                            theme.RED if it.favorite else theme.TEXT2)
                continue
            enabled = name == "x" or (name in ("folder", "play") and it.status == DONE and bool(it.file))
            if not enabled and name == "play":
                continue
            color = theme.TEXT2 if enabled else "#444444"
            icons.paint(p, name, rect.left() + 6, rect.top() + 6, 16, color)

    # --- mouse ------------------------------------------------------------------------------------
    def editorEvent(self, event: QEvent, model, option: QStyleOptionViewItem, index: QModelIndex) -> bool:
        if index.column() == COL_ACTIONS and event.type() == QEvent.Type.MouseButtonRelease:
            me: QMouseEvent = event  # type: ignore[assignment]
            if me.button() == Qt.MouseButton.LeftButton:
                it: Item = index.data(ItemRole)
                for name, rect in self.view.action_rects(option.rect).items():
                    if rect.contains(me.position().toPoint()):
                        self.view.action_clicked.emit(name, it.id)
                        return True
        return super().editorEvent(event, model, option, index)


class QueueView(QTableView):
    action_clicked = Signal(str, int)  # (action name, item id)
    hover_changed = Signal(int)

    def __init__(self, model: QueueModel, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("queue")
        self.hover_row = -1
        self.setModel(model)
        self.setItemDelegate(QueueDelegate(self))
        self.setMouseTracking(True)
        self.setShowGrid(False)
        self.setFrameShape(QTableView.Shape.NoFrame)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.horizontalHeader().hide()  # QueueHeader draws the heads (mockup row: QUEUE · N, LIST/GRID, STATUS, REASON)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(theme.ROW_H)
        self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        hh = self.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        hh.setSectionResizeMode(COL_VIDEO, QHeaderView.ResizeMode.Stretch)
        for c, w in WIDTHS.items():
            self.setColumnWidth(c, w)
        self.setWordWrap(False)
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def model_thumb(self, item_id: int) -> QPixmap | None:
        m: QueueModel = self.model()  # type: ignore[assignment]
        return m.thumb(item_id)

    def action_rects(self, cell: QRect) -> dict[str, QRect]:
        """Icon hit rects inside the actions cell, right-aligned (folder, play, x)."""
        out = {}
        x = cell.right() - 12 - ACTION_SIZE
        y = cell.top() + (cell.height() - ACTION_SIZE) // 2 - 1
        for name in reversed(ACTIONS):
            out[name] = QRect(x, y, ACTION_SIZE, ACTION_SIZE)
            x -= ACTION_SIZE + 2
        return out

    # --- responsive columns (design review: log collapses first, then Reason hides) ------------------
    def apply_columns(self) -> None:
        w = self.viewport().width()
        reason = w >= 700
        self.setColumnHidden(COL_REASON, not reason)
        # The extra value columns come back only when the title column keeps TITLE_MIN px. Width alone (>= 1150)
        # put them on a 1366 px screen with a 200 px title column, and the search field landed on the STATUS head.
        fixed = sum(wd for c, wd in WIDTHS.items() if c not in EXTRA_COLS and (c != COL_REASON or reason))
        extras = w >= 1150 and w - fixed - sum(WIDTHS[c] for c in EXTRA_COLS) >= TITLE_MIN
        for c in EXTRA_COLS:
            self.setColumnHidden(c, not extras)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self.apply_columns()

    # --- hover row ------------------------------------------------------------------------------
    def mouseMoveEvent(self, e: QMouseEvent) -> None:
        super().mouseMoveEvent(e)
        row = self.indexAt(e.position().toPoint()).row()
        if row != self.hover_row:
            self.hover_row = row
            self.viewport().update()
            self.hover_changed.emit(row)

    def leaveEvent(self, e) -> None:
        super().leaveEvent(e)
        if self.hover_row != -1:
            self.hover_row = -1
            self.viewport().update()
            self.hover_changed.emit(-1)  # let the hover preview hide when the pointer leaves the list

    # --- the 3 px progress line across the whole row (painted after the cells) --------------------------
    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        m: QueueModel = self.model()  # type: ignore[assignment]
        if not m.items:
            self._paint_empty()
            return
        p = QPainter(self.viewport())
        vw = self.viewport().width()
        first = self.rowAt(0)
        last = self.rowAt(self.viewport().height() - 1)
        if first < 0:
            first = 0
        if last < 0:
            last = m.rowCount() - 1
        for row in range(first, min(last, m.rowCount() - 1) + 1):
            it = m.items[row]
            if it.status != "Downloading" or not it.percent:
                continue
            y = self.rowViewportPosition(row) + theme.ROW_H - 3
            p.fillRect(QRect(0, y, vw, 3), QColor(theme.BORDER))
            p.fillRect(QRect(0, y, int(vw * min(100.0, it.percent) / 100), 3), QColor(theme.RED))
        p.end()

    def _paint_empty(self) -> None:
        p = QPainter(self.viewport())
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.viewport().rect()
        p.setFont(theme.display_font(26, 1.0))
        p.setPen(QColor(theme.TEXT2))
        p.drawText(r.adjusted(0, -30, 0, -30), Qt.AlignmentFlag.AlignCenter, "The queue is empty")
        p.setFont(theme.font(theme.BODY, 13))
        p.setPen(QColor(theme.TEXT3))
        p.drawText(r.adjusted(0, 16, 0, 16), Qt.AlignmentFlag.AlignCenter,
                   "Add URLs, import a .txt, paste, or drop links and files onto this window")
        p.end()


class QueueHeader(QWidget):
    """32 px header row: 'QUEUE · N' + LIST/GRID toggle + column heads (click to sort, ▲/▼) + a status filter
    funnel + log toggle."""
    toggle_log = Signal()
    mode_changed = Signal(str)       # "list" | "grid"
    sort_by = Signal(str)            # a COL_SORT_KEY value, when a non-filter column head is clicked
    head_menu = Signal(int, object)  # column index, global QPoint: open that column's filter dropdown

    def __init__(self, view: QueueView, parent: QWidget | None = None):
        super().__init__(parent)
        self.view = view
        self.count = 0
        self.log_open = True
        self.mode = "list"
        self.sort_key = "added"
        self.sort_desc = True
        self.filtered_cols: set[int] = set()   # columns with an active filter (shown with a red caret)
        self.setFixedHeight(32)
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.f = theme.font(theme.BODY, 11, 700, spacing=2.0)
        self.f_tg = theme.font(theme.BODY, 11, 700)
        self._grid_rect = QRect()
        self._list_rect = QRect()
        self._chev_rect = QRect()
        self._canvas_rect = QRect()
        self._head_rects: dict[int, QRect] = {}
        # The search field lives in the header, right after QUEUE · N and the LIST/GRID toggle, over the title column.
        self.search = QLineEdit(self)
        self.search.setObjectName("search")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icons.icon("search", theme.TEXT2, 14), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setPlaceholderText("Search name, site, link, metadata…")
        self.search.setToolTip("Smart search across title, file name, site, link and metadata. Matches any part.")
        view.horizontalHeader().sectionResized.connect(lambda *_: self.update())

    def set_count(self, n: int) -> None:
        self.count = n
        self.update()

    def set_log_open(self, open_: bool) -> None:
        self.log_open = open_
        self.update()

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self.update()

    def set_sort_state(self, key: str, desc: bool) -> None:
        self.sort_key, self.sort_desc = key, desc
        self.update()

    def set_filtered_cols(self, cols) -> None:
        self.filtered_cols = set(cols)
        self.update()

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.rect()
        p.fillRect(QRect(0, r.bottom(), r.width(), 1), QColor(theme.PANEL2))
        p.setFont(self.f)
        p.setPen(QColor(theme.TEXT3))
        fm = QFontMetrics(self.f)
        label = f"QUEUE · {self.count}"
        p.drawText(QRect(0, 0, 300, r.height() - 1), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, label)
        # LIST / GRID toggle
        x = fm.horizontalAdvance(label) + 12
        fm2 = QFontMetrics(self.f_tg)
        wl = fm2.horizontalAdvance("LIST") + 16
        wg = fm2.horizontalAdvance("GRID") + 16
        wc = fm2.horizontalAdvance("CANVAS") + 16
        tg = QRectF(x, (r.height() - 1 - 20) / 2, wl + wg + wc, 20)
        p.setPen(QPen(QColor(theme.BORDER), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(tg.adjusted(0.5, 0.5, -0.5, -0.5), 4, 4)
        self._list_rect = QRect(int(tg.left()), int(tg.top()), wl, int(tg.height()))
        self._grid_rect = QRect(int(tg.left() + wl), int(tg.top()), wg, int(tg.height()))
        self._canvas_rect = QRect(int(tg.left() + wl + wg), int(tg.top()), wc, int(tg.height()))
        on_rect = {"grid": self._grid_rect, "canvas": self._canvas_rect}.get(self.mode, self._list_rect)
        on = QRectF(on_rect.left() + 1, tg.top() + 1, on_rect.width() - 1, tg.height() - 2)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.CONTROL))
        p.drawRoundedRect(on, 3, 3)
        p.setFont(self.f_tg)
        p.setPen(QColor(theme.TEXT if self.mode == "list" else theme.TEXT2))
        p.drawText(self._list_rect, Qt.AlignmentFlag.AlignCenter, "LIST")
        p.setPen(QColor(theme.TEXT if self.mode == "grid" else theme.TEXT2))
        p.drawText(self._grid_rect, Qt.AlignmentFlag.AlignCenter, "GRID")
        p.setPen(QColor(theme.TEXT if self.mode == "canvas" else theme.TEXT2))
        p.drawText(self._canvas_rect, Qt.AlignmentFlag.AlignCenter, "CANVAS")
        # column heads at the view's column positions (list mode only), centered; clicking one sorts, the active one
        # shows ▲/▼ kept inside its own column, and the Status head carries a filter funnel at its right edge.
        self._head_rects = {}
        p.setFont(self.f)
        cy = (r.height() - 1) // 2
        for c in (range(1, len(HEADERS)) if self.mode == "list" else ()):
            if self.view.isColumnHidden(c) or not HEADERS[c]:
                continue
            cx = self.view.columnViewportPosition(c)
            cw = self.view.columnWidth(c)
            self._head_rects[c] = QRect(cx, 0, cw, r.height() - 1)
            active = COL_SORT_KEY.get(c) == self.sort_key and self.sort_key != "added"
            filterable = c in FILTER_COLS
            filtered = c in self.filtered_cols
            label = HEADERS[c]
            tw = fm.horizontalAdvance(label)
            group = tw + (16 if active else 0) + (16 if filterable else 0)
            gx = cx + max(8, (cw - group) // 2)           # centre label + sort arrow + filter funnel within the column
            p.setPen(QColor(theme.RED if filtered else theme.TEXT if active else theme.TEXT3))
            p.drawText(QRect(gx, 0, tw, r.height() - 1), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, label)
            ax = gx + tw + 4
            if active:                                    # current sort direction
                icons.paint(p, "chevd" if self.sort_desc else "chevu", ax, cy - 6, 12, theme.TEXT)
                ax += 16
            if filterable:                                # a funnel marks a filterable column (red when set)
                icons.paint(p, "filter", ax, cy - 7, 13, theme.RED if filtered else theme.TEXT3)
        self._chev_rect = QRect()  # the log is its own window now (gear menu), so no docked-log toggle here
        # place the search field just after the LIST/GRID toggle, over the title column, never under a column head
        sx = self._canvas_rect.right() + 14
        avail_right = r.left() + int(r.width() * 0.46)     # safety ceiling before the heads are measured
        if self.mode == "list" and self._head_rects:
            avail_right = min(rect.left() for rect in self._head_rects.values()) - 16
        sw = min(320, avail_right - sx)  # never past the first column head, whatever the window width
        show = sw >= 90                  # narrower than that it is unusable; it comes back when there is room
        # The field's height comes from its style (min-height + border), capped so it never spills past the
        # header's bottom edge into the table. Centred on the 31 px above the separator line.
        fh = min(self.search.sizeHint().height(), r.height() - 1 - 4)
        geo = QRect(sx, (r.height() - 1 - fh) // 2, max(sw, 0), fh)
        if self.search.geometry() != geo:
            self.search.setGeometry(geo)
        if self.search.isHidden() == show:
            self.search.setVisible(show)
        p.end()

    def mouseReleaseEvent(self, e: QMouseEvent) -> None:
        pt = e.position().toPoint()
        if self._chev_rect.contains(pt):
            self.toggle_log.emit()
            return
        if self._grid_rect.contains(pt) and self.mode != "grid":
            self.mode_changed.emit("grid")
            return
        if self._list_rect.contains(pt) and self.mode != "list":
            self.mode_changed.emit("list")
            return
        if self._canvas_rect.contains(pt) and self.mode != "canvas":
            self.mode_changed.emit("canvas")
            return
        for c, rect in self._head_rects.items():
            if rect.contains(pt):
                if c in FILTER_COLS:                       # filterable column -> open its dropdown
                    self.head_menu.emit(c, e.globalPosition().toPoint())
                elif c in COL_SORT_KEY:                     # otherwise sort on click
                    self.sort_by.emit(COL_SORT_KEY[c])
                return

    def mouseMoveEvent(self, e: QMouseEvent) -> None:
        pt = e.position().toPoint()
        if self._grid_rect.contains(pt):
            self.setToolTip("Grid view: poster cards grouped into Downloading, Queued, Done and Needs attention")
        elif self._list_rect.contains(pt):
            self.setToolTip("List view")
        elif self._canvas_rect.contains(pt):
            self.setToolTip("Canvas: an infinite, zoomable wall of video frames (reads frames.json)")
        elif self._chev_rect.contains(pt):
            self.setToolTip("Hide the log panel" if self.log_open else "Show the log panel")
        elif any(rect.contains(pt) for c, rect in self._head_rects.items() if c in FILTER_COLS):
            self.setToolTip("Click to filter this column")
        elif any(rect.contains(pt) for c, rect in self._head_rects.items() if c in COL_SORT_KEY):
            self.setToolTip("Click to sort; click again to reverse")
        else:
            self.setToolTip("")


class FilterBar(QWidget):
    """A thin row of removable chips for the active filters, under the queue header. Width-independent, so filters
    stay visible and clearable even when their columns are hidden; the row hides itself when nothing is filtered."""
    remove = Signal(str)     # a chip's ✕ was clicked: clear that filter key
    clear_all = Signal()     # the 'Clear all' link

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("filterBar")
        self._h = QHBoxLayout(self)
        self._h.setContentsMargins(0, 2, 0, 8)
        self._h.setSpacing(6)
        self._label = QLabel("FILTERS")
        self._label.setObjectName("filterBarLabel")
        self._h.addWidget(self._label)
        self._h.addStretch(1)
        self.hide()

    def set_filters(self, filters: list[tuple[str, str]]) -> None:
        while self._h.count() > 1:                  # clear everything after the 'FILTERS' label, then rebuild
            item = self._h.takeAt(1)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        if not filters:
            self.hide()
            return
        for key, label in filters:
            chip = QPushButton(f"{label}  ×")   # U+00D7 ×, which Inter renders (U+2715 is tofu)
            chip.setObjectName("filterChip")
            chip.setCursor(Qt.CursorShape.PointingHandCursor)
            chip.setToolTip("Remove this filter")
            chip.clicked.connect(lambda _=False, k=key: self.remove.emit(k))
            self._h.addWidget(chip)
        clr = QPushButton("Clear all")
        clr.setObjectName("filterClear")
        clr.setCursor(Qt.CursorShape.PointingHandCursor)
        clr.clicked.connect(self.clear_all.emit)
        self._h.addWidget(clr)
        self._h.addStretch(1)
        self.show()
