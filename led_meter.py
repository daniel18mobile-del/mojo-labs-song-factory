import math

from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget


class LedMeter(QWidget):
    thresholds = (-42, -30, -22, -16, -10, -6, -3, -1.1)
    lit_colors = tuple(QColor(color) for color in (
        "#4fc88a", "#4fc88a", "#4fc88a", "#4fc88a", "#4fc88a",
        "#f1ca63", "#f1ca63", "#ef746d"))
    off_color = QColor("#263448")

    def __init__(self, labels, parent=None):
        super().__init__(parent)
        self.setAccessibleName(labels)
        self.setToolTip(labels + " (peak level)")
        self.setFixedSize(47, 9)
        self.pending = 0
        self.visible_segments = 0
        self.timer = QTimer(self)
        self.timer.setInterval(50)
        self.timer.timeout.connect(self.tick)

    def feed(self, peak):
        db = 20 * math.log10(peak) if peak > 0 else -math.inf
        self.pending = max(self.pending, sum(db >= limit for limit in self.thresholds))
        if self.pending and not self.timer.isActive():
            self.timer.start()
            self.tick()

    def tick(self):
        level = max(self.pending, self.visible_segments - 1)
        self.pending = 0
        if level != self.visible_segments:
            self.visible_segments = level
            self.update()
        if not level:
            self.timer.stop()

    def clear(self):
        self.timer.stop()
        self.pending = self.visible_segments = 0
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        for i, color in enumerate(self.lit_colors):
            painter.fillRect(i * 6, 2, 5, 5, color if i < self.visible_segments else self.off_color)
