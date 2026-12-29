# coding=utf-8
"""可输入搜索且只接受有效候选项的下拉框及设置卡片。"""

from __future__ import annotations

from typing import List, Optional, Union

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QIcon
from PyQt5.QtWidgets import QCompleter
from qfluentwidgets import EditableComboBox, SettingCard
from qfluentwidgets.common.config import ConfigItem, qconfig


class SearchableComboBox(EditableComboBox):
    """可输入搜索的下拉框，未匹配到候选项时恢复为当前有效选择。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._last_valid_index = -1
        self.editingFinished.connect(self._restore_valid_selection)

    def set_last_valid_index(self, index: int):
        if 0 <= index < self.count() and self.itemData(index):
            self._last_valid_index = index

    def setCurrentIndex(self, index: int):
        super().setCurrentIndex(index)
        if 0 <= index < self.count() and self.itemData(index):
            self._last_valid_index = index

    def _find_match(self, text: str) -> int:
        lowered = text.lower()
        exact = []
        partial = []
        for index in range(self.count()):
            if not self.itemData(index):
                continue
            label = self.itemText(index)
            if label == text:
                return index
            if label.lower() == lowered:
                exact.append(index)
            elif lowered in label.lower():
                partial.append(index)
        if exact:
            return exact[0]
        if len(partial) == 1:
            return partial[0]
        return -1

    def _restore_valid_selection(self):
        if self.count() == 0:
            return
        text = self.currentText().strip()
        for index in range(self.count()):
            if self.itemData(index) and self.itemText(index) == text:
                self._last_valid_index = index
                return
        if (
            0 <= self._last_valid_index < self.count()
            and self.itemData(self._last_valid_index)
        ):
            self.setCurrentIndex(self._last_valid_index)

    def _onReturnPressed(self):
        text = self.currentText().strip()
        if not text:
            self._restore_valid_selection()
            return
        match = self._find_match(text)
        if match >= 0:
            self.setCurrentIndex(match)
        else:
            self._restore_valid_selection()

    def set_search_items(self, labels: List[str]):
        old = self.completer()
        if not labels:
            self.setCompleter(None)
            if old is not None:
                old.deleteLater()
            return

        completer = QCompleter(list(labels), self)
        completer.setCaseSensitivity(Qt.CaseInsensitive)
        completer.setFilterMode(Qt.MatchContains)
        completer.setMaxVisibleItems(12)
        self.setCompleter(completer)
        if old is not None and old is not completer:
            old.deleteLater()

    def refresh_search_items(self):
        labels = [
            self.itemText(i) for i in range(self.count()) if self.itemData(i)
        ]
        self.set_search_items(labels)


class SearchableComboBoxSettingCard(SettingCard):
    """带搜索下拉框的设置卡片，配置值只允许来自有效候选项。"""

    def __init__(
        self,
        configItem: ConfigItem,
        icon: Union[str, QIcon],
        title: str,
        content: Optional[str] = None,
        texts: Optional[List[str]] = None,
        parent=None,
    ):
        super().__init__(icon, title, content, parent)
        self.configItem = configItem
        self.comboBox = SearchableComboBox(self)
        self.comboBox.setMinimumWidth(200)
        self.comboBox.setPlaceholderText(self.tr("输入名称搜索或点击下拉选择"))

        self.hBoxLayout.addWidget(self.comboBox, 0, Qt.AlignRight)
        self.hBoxLayout.addSpacing(16)

        labels = texts or []
        self.optionToText = {
            option: text for option, text in zip(configItem.options, labels)
        }
        for text, option in zip(labels, configItem.options):
            self.comboBox.addItem(text, userData=option)

        self._apply_value(qconfig.get(configItem))
        self.comboBox.currentIndexChanged.connect(self._onCurrentIndexChanged)
        configItem.valueChanged.connect(self.setValue)
        self.comboBox.refresh_search_items()

    def _apply_value(self, value) -> bool:
        text = self.optionToText.get(value)
        if text is None:
            return False
        index = self.comboBox.findText(text)
        if index < 0:
            return False
        self.comboBox.setCurrentIndex(index)
        self.comboBox.set_last_valid_index(index)
        return True

    def _onCurrentIndexChanged(self, index: int):
        if index < 0:
            return
        option = self.comboBox.itemData(index)
        if option is None:
            return
        self.comboBox.set_last_valid_index(index)
        qconfig.set(self.configItem, option)

    def setValue(self, value):
        if value not in self.optionToText:
            return
        if self._apply_value(value):
            qconfig.set(self.configItem, value)

    def refresh_search_items(self):
        self.comboBox.refresh_search_items()