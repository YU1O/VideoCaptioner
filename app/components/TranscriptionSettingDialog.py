# -*- coding: utf-8 -*-
from qfluentwidgets import (
    BodyLabel,
    ComboBoxSettingCard,
    MessageBoxBase,
)
from qfluentwidgets import FluentIcon as FIF

from app.common.config import cfg
from app.core.entities import TranscribeOutputFormatEnum


class TranscriptionSettingDialog(MessageBoxBase):
    """转录设置对话框"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.titleLabel = BodyLabel(self.tr("转录设置"), self)

        self.output_format_card = ComboBoxSettingCard(
            cfg.transcribe_output_format,
            FIF.SAVE,
            self.tr("输出格式"),
            self.tr("选择转录字幕的输出格式"),
            texts=[fmt.value for fmt in TranscribeOutputFormatEnum],
            parent=self,
        )
        self.output_format_card.setMinimumWidth(420)

        self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addWidget(self.output_format_card)
        self.viewLayout.setSpacing(10)

        self.setWindowTitle(self.tr("转录设置"))
        self.widget.setMinimumWidth(380)

        # 只显示关闭按钮
        self.yesButton.hide()
        self.cancelButton.setText(self.tr("关闭"))
