"""Collapsible LIVE LOG panel (360 wide): the selected row's ladder steps, exact commands and rejected candidates."""
from __future__ import annotations

import re

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPlainTextEdit, QScrollArea, QToolButton, QVBoxLayout, QWidget

from ..core.model import DONE, Item
from . import icons, theme
from .qmodel import title_of

STEPS = ["yt-dlp direct", "yt-dlp + cookies", "yt-dlp generic", "page sniff"]
_STEP_RE = re.compile(r"^(?:\d\d:\d\d:\d\d )?\[([^\]]+)\] (.*)$")
_IGNORED = {"retry", "app"}


class StepDot(QWidget):
    """20 px circle: number, check (ok), x (rejected) or red ring (running)."""

    def __init__(self, n: int, parent=None):
        super().__init__(parent)
        self.n, self.state = n, "idle"  # idle | run | ok | rej | skip
        self.setFixedSize(20, 20)

    def set_state(self, s: str) -> None:
        self.state = s
        self.update()

    def paintEvent(self, e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self.rect().adjusted(1, 1, -1, -1)
        border = {"run": theme.RED, "rej": theme.MRED_BD, "ok": theme.CONTROL}.get(self.state, "#444444")
        fill = theme.CONTROL if self.state == "ok" else None
        p.setPen(QPen(QColor(border), 1))
        p.setBrush(QColor(fill) if fill else Qt.BrushStyle.NoBrush)
        p.drawEllipse(r)
        if self.state == "ok":
            icons.paint(p, "check", 4, 4, 11, theme.TEXT, 2.4)
        elif self.state == "rej":
            icons.paint(p, "x", 4, 4, 11, theme.MRED, 2.4)
        else:
            p.setFont(theme.font(theme.BODY, 11, 700))
            p.setPen(QColor(theme.TEXT if self.state == "run" else theme.TEXT2))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, str(self.n))
        p.end()


class LadderRow(QWidget):
    def __init__(self, n: int, name: str, parent=None):
        super().__init__(parent)
        self.dot = StepDot(n)
        self.label = QLabel()
        self.label.setWordWrap(True)
        self.label.setTextFormat(Qt.TextFormat.RichText)
        self.label.setObjectName("panelSub")
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(10)
        h.addWidget(self.dot, 0, Qt.AlignmentFlag.AlignTop)
        h.addWidget(self.label, 1)
        self.name = name
        self.set(name, "", "idle")

    def set(self, name: str, detail: str, state: str) -> None:
        self.dot.set_state(state)
        d = f"<br><span style='color:{theme.TEXT2}'>{detail}</span>" if detail else ""
        self.label.setText(f"<b style='color:{theme.TEXT}'>{name}</b>{d}")


class LogPanel(QWidget):
    collapse = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("logPanel")
        self.setFixedWidth(theme.LOG_W)
        self.item: Item | None = None
        v = QVBoxLayout(self)
        v.setContentsMargins(16, 12, 16, 12)
        v.setSpacing(0)
        head = QHBoxLayout()
        t = QLabel("LIVE LOG")
        t.setObjectName("panelTitle")
        t.setFont(theme.font(theme.BODY, 11, 700, spacing=2.0))
        btn = QToolButton()
        btn.setIcon(icons.icon("chev", theme.TEXT2))
        btn.setToolTip("Hide the log panel")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.clicked.connect(self.collapse.emit)
        head.addWidget(t)
        head.addStretch(1)
        head.addWidget(btn)
        v.addLayout(head)
        self.sub = QLabel("Select a row to see its ladder and commands.")
        self.sub.setObjectName("panelSub")
        v.addSpacing(2)
        v.addWidget(self.sub)
        v.addSpacing(10)
        self.unwrap = LadderRow(0, "Unwrap")
        v.addWidget(self.unwrap)
        v.addSpacing(8)
        self.rows = [LadderRow(i + 1, s) for i, s in enumerate(STEPS)]
        for r in self.rows:
            v.addWidget(r)
            v.addSpacing(8)
        self.text = QPlainTextEdit()
        self.text.setObjectName("log")
        self.text.setReadOnly(True)
        self.text.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.text.setFont(theme.mono_font(12))
        v.addWidget(self.text, 1)

    # --- data --------------------------------------------------------------------------------------
    def set_item(self, it: Item | None) -> None:
        self.item = it
        self.refresh()

    def append_line(self, item_id: int, line: str) -> None:
        if self.item is not None and self.item.id == item_id:
            self.text.appendPlainText(line)
            self._refresh_steps()

    def refresh(self) -> None:
        it = self.item
        if it is None:
            fm = QFontMetrics(self.sub.font())
            self.sub.setText("Select a row to see its ladder and commands.")
            self.sub.setToolTip("")
            self.unwrap.set("Unwrap", "", "idle")
            for r in self.rows:
                r.set(r.name, "", "idle")
            self.text.setPlainText("")
            return
        fm = QFontMetrics(self.sub.font())
        self.sub.setText(fm.elidedText(title_of(it), Qt.TextElideMode.ElideRight, theme.LOG_W - 32))
        self.sub.setToolTip(it.url)
        self.text.setPlainText("\n".join(l for l in it.log))   # the links in the commands, not the words
        self.text.verticalScrollBar().setValue(self.text.verticalScrollBar().maximum())
        self._refresh_steps()

    def _refresh_steps(self) -> None:
        it = self.item
        if it is None:
            return
        states = {s: ("idle", "") for s in STEPS}
        extra = []  # reddit api / embed lines shown under step 4
        unwrap = [l for l in it.log if l.startswith("[unwrap] ") and not l.startswith("[unwrap] final")]
        if unwrap:
            self.unwrap.set("Unwrap", "<br>".join(u[len("[unwrap] "):][:90] for u in unwrap[:3]), "ok")
        else:
            self.unwrap.set("Unwrap", "no redirect wrapper on this link", "idle")
        seen_rej = 0
        for line in it.log:
            m = _STEP_RE.match(line)
            if not m:
                continue
            step, msg = m.group(1), m.group(2)
            if step in _IGNORED or step == "unwrap":
                continue
            if step in states:
                if msg.startswith("$ "):
                    states[step] = ("run", "running")
                elif msg.startswith("-> "):
                    states[step] = ("rej", msg[3:][:90])
                elif msg.startswith("rejected "):
                    seen_rej += 1
                    states[step] = (states[step][0], f"{seen_rej} candidate(s) rejected (see below)")
                elif msg.startswith("saved "):
                    states[step] = ("ok", "saved " + msg[6:90])   # the file's name
            else:
                extra.append(f"{step}: {msg[:80]}")
        if it.status == DONE and it.method:
            for s in STEPS:
                if it.method.startswith(s) or s in it.method:
                    states[s] = ("ok", f"saved via {it.method}")
                    break
        for r in self.rows:
            st, detail = states[r.name]
            if r.name == "page sniff" and extra and st == "idle":
                detail = extra[-1]
            if r.name == "yt-dlp + cookies" and st == "idle":
                detail = "runs only on Paywall/Login with a cookies source"
            r.set(r.name, detail, st)
