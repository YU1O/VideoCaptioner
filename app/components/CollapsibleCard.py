"""带展开/收起按钮的卡片容器。"""

from __future__ import annotations

from PyQt5.QtWidgets import QVBoxLayout, QWidget
from PyQt5.QtCore import pyqtSignal
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    FluentIcon as FIF,
    TransparentToolButton,
)
from PyQt5.QtWidgets import QHBoxLayout


class CollapsibleCard(CardWidget):
    """标题行 + 可折叠内容区；内容区默认隐藏，保持页面整洁。"""

    toggled = pyqtSignal(bool)

    def __init__(self, title: str, parent=None, expanded: bool = False):
        super().__init__(parent)
        self._expanded = bool(expanded)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 12, 18, 12)
        layout.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(8)
        self.titleLabel = BodyLabel(title, self)
        self.summaryLabel = CaptionLabel("", self)
        self.toggleBtn = TransparentToolButton(self)
        self.toggleBtn.setFixedSize(30, 30)
        self.toggleBtn.setToolTip("展开 / 收起")
        self.toggleBtn.clicked.connect(self.toggle)
        header.addWidget(self.titleLabel)
        header.addStretch(1)
        header.addWidget(self.summaryLabel)
        header.addWidget(self.toggleBtn)
        layout.addLayout(header)

        self.contentWidget = QWidget(self)
        self.contentLayout = QVBoxLayout(self.contentWidget)
        self.contentLayout.setContentsMargins(0, 2, 0, 0)
        self.contentLayout.setSpacing(8)
        layout.addWidget(self.contentWidget)
        self.set_expanded(self._expanded, emit=False)

    def set_summary(self, text: str) -> None:
        self.summaryLabel.setText(str(text or ""))

    def is_expanded(self) -> bool:
        return self._expanded

    def set_expanded(self, expanded: bool, emit: bool = True) -> None:
        self._expanded = bool(expanded)
        self.contentWidget.setVisible(self._expanded)
        self.toggleBtn.setIcon(FIF.UP if self._expanded else FIF.DOWN)
        if emit:
            self.toggled.emit(self._expanded)

    def toggle(self) -> None:
        self.set_expanded(not self._expanded)
