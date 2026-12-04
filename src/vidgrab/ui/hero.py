"""Hero 'now downloading' strip: thumbnail cover-fit at the right, fades painted in paintEvent, title, red bar, speed/ETA."""
from __future__ import annotations

import random

from PySide6.QtCore import Property, QEasingCurve, QPropertyAnimation, QRect, Qt, QTimer
from PySide6.QtGui import QColor, QFontMetrics, QLinearGradient, QPainter, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QLabel, QProgressBar, QVBoxLayout, QWidget

from ..core.model import Item, Settings
from . import theme
from .qmodel import fmt_eta, fmt_size, fmt_speed, title_of
from ..core import quality


OPEN = {"Queued", "Downloading", "Paused", "Probing"}  # rows that still count as unfinished work
REEL_OPACITY = 0.55  # the backdrop mosaic sits behind the text at this opacity


def batch_progress(items: list[Item], running: list[Item]) -> tuple[float, int, int, int, float, float | None]:
    """Overall batch state: (fraction 0..1, finished rows, saved rows, queued rows, total speed B/s, ETA s or None).
    A finished row (saved, failed or blocked) counts 1, a running row counts its own percent; the ETA covers the
    running rows' remaining bytes at the summed speed (None when a size or the speed is unknown)."""
    items = [i for i in items if getattr(i, "method", "") != "library"]  # files found in the folder are not the batch
    total = len(items)
    if not total:
        return 0.0, 0, 0, 0, 0.0, None
    finished = sum(1 for i in items if i.status not in OPEN)
    done = sum(1 for i in items if i.status == "Done")
    queued = sum(1 for i in items if i.status == "Queued")
    partial = sum(min(100.0, i.percent or 0) / 100 for i in running)
    speed = sum(i.speed or 0 for i in running)
    remaining, unknown = 0.0, False
    for i in running:
        if i.size_bytes and i.percent:
            remaining += i.size_bytes * (1 - min(100.0, i.percent) / 100)
        else:
            unknown = True
    eta = remaining / speed if speed and not unknown and running else None
    return min(1.0, (finished + partial) / total), finished, done, queued, speed, eta


class HeroStrip(QWidget):
    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("hero")
        self.setFixedHeight(theme.HERO_H)
        self.pixmap: QPixmap | None = None
        self._title_text = ""
        # content block (left 24, top theme.HERO_TOP, width up to 760)
        self.kicker = QLabel("● READY")
        self.kicker.setObjectName("heroKicker")
        self.kicker.setFont(theme.font(theme.BODY, 11, 700, spacing=2.0))
        self.title = QLabel("Add URLs to start")
        self.title.setObjectName("heroTitle")
        self.title.setFont(theme.display_font(40, 1.0))
        self.meta = QLabel("Paste a list, import a .txt or drop links here. Every video gets the full ladder.")
        self.meta.setObjectName("heroMeta")
        self.bar = QProgressBar()
        self.bar.setObjectName("heroBar")
        self.bar.setRange(0, 1000)
        self.bar.setValue(0)
        self.bar.setTextVisible(False)
        self.pct = QLabel("")
        self.pct.setObjectName("heroPct")
        self.pct.setFont(theme.display_font(30, 0))
        self.pct.setFixedWidth(60)
        self.pct.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.speed = QLabel("")
        self.speed.setObjectName("heroSpeed")
        self.speed.setFont(theme.display_font(30, 1.0))
        self.speed.setAlignment(Qt.AlignmentFlag.AlignRight)
        self.eta = QLabel("")
        self.eta.setObjectName("heroEta")
        self.eta.setAlignment(Qt.AlignmentFlag.AlignRight)

        self.content = QWidget(self)
        v = QVBoxLayout(self.content)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(self.kicker)
        v.addSpacing(6)
        v.addWidget(self.title)
        v.addSpacing(4)
        v.addWidget(self.meta)
        v.addSpacing(12)
        h = QHBoxLayout()
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(16)
        h.addWidget(self.bar, 1)
        h.addWidget(self.pct)
        v.addLayout(h)
        self.side = QWidget(self)
        sv = QVBoxLayout(self.side)
        sv.setContentsMargins(0, 0, 0, 0)
        sv.setSpacing(2)
        sv.addWidget(self.speed)
        sv.addWidget(self.eta)
        self.anim = QPropertyAnimation(self.bar, b"value", self)
        self.anim.setDuration(120)
        self.anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.bar.hide()
        self.pct.hide()
        # hero reel: a mosaic of random library frames that cross-fades to a new random mosaic
        self._reel: list[QPixmap] = []
        self._mosaic: list[tuple[int, QRect]] = []
        self._mosaic_next: list[tuple[int, QRect]] | None = None
        self._fade = 1.0
        self._reel_timer = QTimer(self)
        self._reel_timer.setInterval(7000)
        self._reel_timer.timeout.connect(self._advance_reel)
        self._fade_anim = QPropertyAnimation(self, b"reelFade", self)
        self._fade_anim.setDuration(1100)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._fade_anim.finished.connect(self._settle_reel)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        w, H = self.width(), self.height()
        cw = min(760, max(300, w - theme.PAD * 2 - 220))
        if H > theme.HERO_IDLE_H:                      # full billboard (an active download, scan or run summary)
            self.content.setGeometry(theme.PAD, theme.HERO_TOP, cw, H - theme.HERO_TOP - 12)
            self.side.setGeometry(w - theme.PAD - 220, theme.HERO_TOP + 42, 220, 60)
        else:                                          # compact idle strip: keep the text clear of the overlaid
            top = theme.TOPBAR_H + 2                    # top bar (y<TOPBAR_H), and reclaim the rest of the space
            self.content.setGeometry(theme.PAD, top, cw, max(40, H - top - 6))
            self.side.setGeometry(w - theme.PAD - 220, top, 220, 0)
        self._refit_title()
        if getattr(self, "_reel", None):   # re-fit the mosaic to the new width
            self._mosaic = self._make_mosaic(self._region())
            self._mosaic_next = None

    def _set_active(self, active: bool) -> None:
        """Tall billboard while something is happening; a compact strip when idle so the queue gets the space."""
        self.setFixedHeight(theme.HERO_H if active else theme.HERO_IDLE_H)

    # --- data --------------------------------------------------------------------------------------
    def show_idle(self, queued: int = 0, text: str | None = None) -> None:
        self._set_active(False)
        self.pixmap = None
        self.kicker.setText("● READY" if not queued else f"● READY · {queued} QUEUED")
        self._set_title(text or ("Add URLs to start" if not queued else "Press Start"))
        self.meta.setText("Paste a list, import a .txt or drop links here. Every video gets the full ladder."
                          if not queued else "Start runs the ladder on every queued URL; failures never stop the queue.")
        self.bar.hide()
        self.pct.hide()
        self.speed.setText("")
        self.eta.setText("")
        self.update()

    def show_scanning(self, done: int, total: int, folder: str) -> None:
        """Library scan running (app start, folder change, Rescan): the bar is the share of files checked."""
        self._set_active(True)
        self.pixmap = None
        self.anim.stop()
        self.kicker.setText("● SCANNING THE OUTPUT FOLDER")
        self._set_title("Reading the videos already there")
        self.meta.setText(f"{done} of {total} file{'s' if total != 1 else ''} checked with ffprobe · {folder}"
                          if total else f"Looking for video files · {folder}")
        self.bar.show()
        self.pct.show()
        self.bar.setValue(int(done * 1000 / total) if total else 0)
        self.pct.setText(f"{done * 100 // total}%" if total else "")
        self.speed.setText("")
        self.eta.setText("")
        self.update()

    def show_item(self, it: Item, active: int, settings: Settings, pm: QPixmap | None) -> None:
        self._set_active(True)
        self.pixmap = pm
        self.kicker.setText(f"● NOW DOWNLOADING · 1 OF {active} ACTIVE" if active > 1 else "● NOW DOWNLOADING")
        self._set_title(title_of(it))
        bits = [it.site]
        q = quality.actual_label(it, settings) if it.resolution else (it.quality or quality.label(settings.max_height, settings.audio_only))
        if q:
            bits.append(q if it.resolution else f"up to {q}" if q not in ("Best", "audio") else q)
        if it.size_bytes:
            bits.append(fmt_size(it.size_bytes))
        if it.method:
            bits.append(f"via {it.method}")
        self.meta.setText(" · ".join(b for b in bits if b))
        self.bar.show()
        self.pct.show()
        target = int(min(100.0, it.percent or 0) * 10)
        if abs(target - self.bar.value()) > 5:
            self.anim.stop()
            self.anim.setStartValue(self.bar.value())
            self.anim.setEndValue(target)
            self.anim.start()
        else:
            self.bar.setValue(target)
        self.pct.setText(f"{it.percent:.0f}%" if it.percent else "")
        self.speed.setText(fmt_speed(it.speed))
        self.eta.setText(f"ETA {fmt_eta(it.eta)}" if it.eta is not None else ("probing…" if not it.percent else ""))
        self.update()

    def show_batch(self, items: list[Item], running: list[Item], lead: Item, settings: Settings,
                   pm: QPixmap | None) -> None:
        """Whole-batch view: the bar and the percentage are the overall progress (each row has its own bar);
        the lead download's thumbnail and title keep the strip alive."""
        self._set_active(True)
        frac, finished, done, queued, speed, eta = batch_progress(items, running)
        total = sum(1 for i in items if getattr(i, "method", "") != "library")  # the batch, not the folder library
        self.pixmap = pm
        self.kicker.setText(f"● DOWNLOADING · {len(running)} ACTIVE · {queued} QUEUED" if queued
                            else f"● DOWNLOADING · {len(running)} ACTIVE")
        self._set_title(f"{finished} of {total} finished · {done} saved")
        now, site = title_of(lead), lead.site
        self.meta.setText(f"Now: {now[:80]}{'…' if len(now) > 80 else ''} · {site} · {lead.percent:.0f}%"
                          if lead.percent else f"Now: {now[:80]} · {site}")
        self.bar.show()
        self.pct.show()
        target = int(frac * 1000)
        if abs(target - self.bar.value()) > 5:
            self.anim.stop()
            self.anim.setStartValue(self.bar.value())
            self.anim.setEndValue(target)
            self.anim.start()
        else:
            self.bar.setValue(target)
        self.pct.setText(f"{frac * 100:.0f}%")
        self.speed.setText(fmt_speed(speed) if speed else "")
        if eta is not None:
            self.eta.setText(f"ETA {fmt_eta(int(eta))}" + ("+" if queued else ""))
        else:
            self.eta.setText("probing…" if not any(i.percent for i in running) else "")
        self.update()

    def show_summary(self, text: str, sub: str) -> None:
        self._set_active(False)
        self.pixmap = None
        self.kicker.setText("● RUN FINISHED")
        self._set_title(text)
        self.meta.setText(sub)
        self.bar.hide()
        self.pct.hide()
        self.speed.setText("")
        self.eta.setText("")
        self.update()

    def _set_title(self, text: str) -> None:
        self._title_text = text
        self._refit_title()

    def _refit_title(self) -> None:
        fm = QFontMetrics(self.title.font())
        self.title.setText(fm.elidedText(self._title_text, Qt.TextElideMode.ElideRight, max(50, self.content.width())))

    # --- hero reel: cross-fading frames from the library ------------------------------------------------
    def _get_reel_fade(self) -> float:
        return self._fade

    def _set_reel_fade(self, v: float) -> None:
        self._fade = float(v)
        self.update()

    reelFade = Property(float, _get_reel_fade, _set_reel_fade)

    def _region(self) -> QRect:
        w, h = self.width(), self.height()
        art_w = min(1000, w)
        return QRect(w - art_w, 0, art_w, h)

    def add_reel_frame(self, pm: QPixmap) -> None:
        """A frame arrived (built off the GUI thread, held only in memory). Once a few are in, build a mosaic."""
        if pm is None or pm.isNull():
            return
        self._reel.append(pm)
        if len(self._reel) >= 3 and not self._mosaic:
            self._mosaic = self._make_mosaic(self._region())
        if len(self._reel) >= 4 and not self._reel_timer.isActive():
            self._reel_timer.start()
        self.update()

    def _pick(self, k: int) -> list[int]:
        """k distinct frame indices, preferring ones not already in the current mosaic (so refreshes differ)."""
        n = len(self._reel)
        if n == 0:
            return []
        avoid = {idx for idx, _ in self._mosaic}
        pool = [i for i in range(n) if i not in avoid]
        if len(pool) < k:
            pool = list(range(n))
        random.shuffle(pool)
        return pool[:k] if k <= len(pool) else [pool[i % len(pool)] for i in range(k)]

    def _make_mosaic(self, region: QRect) -> list[tuple[int, QRect]]:
        """A row of random-width panels filling the region, each a distinct random frame (cover-fit)."""
        n = len(self._reel)
        if not n:
            return []
        W, H, x0, y0 = region.width(), region.height(), region.x(), region.y()
        cols = random.randint(3, min(6, max(3, n)))
        idxs = self._pick(cols)
        cols = len(idxs) or 1
        weights = [random.uniform(0.6, 1.7) for _ in range(cols)]
        tot = sum(weights) or 1.0
        widths = [max(70, int(W * wt / tot)) for wt in weights]
        widths[-1] += W - sum(widths)  # absorb rounding so the panels fill the width exactly
        tiles, x = [], x0
        for idx, wdt in zip(idxs, widths):
            tiles.append((idx, QRect(x, y0, max(1, wdt), H)))
            x += wdt
        return tiles

    def _advance_reel(self) -> None:
        if len(self._reel) < 3:
            return
        self._mosaic_next = self._make_mosaic(self._region())
        self._fade = 0.0
        self._fade_anim.stop()
        self._fade_anim.setStartValue(0.0)
        self._fade_anim.setEndValue(1.0)
        self._fade_anim.start()

    def _settle_reel(self) -> None:
        if self._mosaic_next is not None:
            self._mosaic = self._mosaic_next
            self._mosaic_next = None
        self._fade = 1.0
        self.update()

    def _blit_cover(self, p: QPainter, pm: QPixmap, region: QRect) -> None:
        scaled = pm.scaled(region.width(), region.height(), Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                           Qt.TransformationMode.SmoothTransformation)
        x = region.x() - max(0, (scaled.width() - region.width()) // 2)
        y = region.y() - max(0, (scaled.height() - region.height()) // 2)
        p.drawPixmap(x, y, scaled)

    def _draw_mosaic(self, p: QPainter, tiles: list[tuple[int, QRect]]) -> None:
        for idx, rect in tiles:
            if 0 <= idx < len(self._reel):
                p.save()
                p.setClipRect(rect)
                self._blit_cover(p, self._reel[idx], rect)
                p.restore()

    # --- painting: backdrop (reel / thumbnail / gradient) + the three fades (tokens.md) --------------------
    def paintEvent(self, e) -> None:
        p = QPainter(self)
        w, h = self.width(), self.height()
        p.fillRect(self.rect(), QColor(theme.BLACK))
        region = self._region()
        art_w = region.width()
        if self._mosaic:
            p.save()
            p.setClipRect(region)
            p.setOpacity(REEL_OPACITY)
            self._draw_mosaic(p, self._mosaic)
            if self._mosaic_next is not None and self._fade < 1.0:
                p.setOpacity(REEL_OPACITY * self._fade)   # the new combination fades in over the old
                self._draw_mosaic(p, self._mosaic_next)
            p.setOpacity(1.0)
            p.restore()
        elif self.pixmap and not self.pixmap.isNull():
            scaled = self.pixmap.scaled(art_w, h, Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                                        Qt.TransformationMode.SmoothTransformation)
            x = w - art_w - max(0, (scaled.width() - art_w) // 2)
            y = -max(0, (scaled.height() - h) // 2)
            p.save()
            p.setClipRect(region)
            p.drawPixmap(x, y, scaled)
            p.restore()
        else:
            g0 = QLinearGradient(w * 0.4, 0, w, h)
            g0.setColorAt(0, QColor("#141414"))
            g0.setColorAt(1, QColor("#1C1C1C"))
            p.fillRect(QRect(int(w * 0.3), 0, w - int(w * 0.3), h), g0)
        # left fade: #141414 solid to 34 %, transparent at 78 %
        g1 = QLinearGradient(0, 0, w, 0)
        g1.setColorAt(0.0, QColor(theme.BG))
        g1.setColorAt(0.34, QColor(theme.BG))
        g1.setColorAt(0.78, theme.qcolor(theme.BG, 0))
        g1.setColorAt(1.0, theme.qcolor(theme.BG, 0))
        p.fillRect(self.rect(), g1)
        # bottom fade (90 px) to #141414
        g2 = QLinearGradient(0, h - 90, 0, h)
        g2.setColorAt(0.0, theme.qcolor(theme.BG, 0))
        g2.setColorAt(1.0, QColor(theme.BG))
        p.fillRect(QRect(0, h - 90, w, 90), g2)
        # top fade (90 px) from black 92 %
        g3 = QLinearGradient(0, 0, 0, 90)
        g3.setColorAt(0.0, QColor(0, 0, 0, 235))
        g3.setColorAt(1.0, QColor(0, 0, 0, 0))
        p.fillRect(QRect(0, 0, w, 90), g3)
        p.end()
