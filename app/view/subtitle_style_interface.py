import json
from pathlib import Path
from typing import Optional, Tuple

from PIL import ImageFont
from app.core.subtitle.font_utils import resolve_font_path
from PyQt5.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QFontDatabase
from PyQt5.QtWidgets import QFileDialog, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel, CardWidget
from qfluentwidgets import FluentIcon as FIF
from qfluentwidgets import (
    ImageLabel,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    MessageBoxBase,
    PushSettingCard,
    ScrollArea,
    SettingCardGroup,
)

from app.common.config import cfg
from app.common.signal_bus import signalBus
from app.components.MySettingCard import (
    ColorSettingCard,
    ComboBoxSettingCard,
    DoubleSpinBoxSettingCard,
    SpinBoxSettingCard,
)
from app.config import ASSETS_PATH, SUBTITLE_STYLE_PATH
from app.core.entities import SubtitleLayoutEnum, SubtitleRenderModeEnum
from app.core.subtitle import (
    get_builtin_fonts,
    render_ass_preview,
    render_preview,
)
from app.core.subtitle.style_manager import (
    SecondaryStyle,
    StyleMode,
    SubtitleStyle,
    list_styles,
    load_style,
    validate_style_name,
)
from app.core.subtitle.styles import RoundedBgStyle
from app.core.utils.logger import setup_logger
from app.core.utils.platform_utils import open_folder

logger = setup_logger("subtitle_style_interface")

PERVIEW_TEXTS = {
    "长文本": (
        "This is a long text used for testing subtitle preview and style settings.",
        "这是一段用于测试字幕预览和样式设置的长文本内容",
    ),
    "中文本": (
        "Welcome to apply for the prestigious South China Normal University!",
        "欢迎报考百年名校华南师范大学",
    ),
    "短文本": ("Elementary school students know this", "小学二年级的都知道"),
}

DEFAULT_BG_LANDSCAPE = {
    "path": ASSETS_PATH / "default_bg_landscape.png",
    "width": 1280,
    "height": 720,
}
DEFAULT_BG_PORTRAIT = {
    "path": ASSETS_PATH / "default_bg_portrait.png",
    "width": 480,
    "height": 852,
}


class PreviewThread(QThread):
    previewReady = pyqtSignal(str)

    def __init__(
        self,
        render_mode: SubtitleRenderModeEnum,
        preview_text: Tuple[str, Optional[str]],
        bg_path: str,
        width: Optional[int],
        height: Optional[int],
        style_str: str = "",
        rounded_style: Optional[RoundedBgStyle] = None,
        line_gap: int = 0,
    ):
        super().__init__()
        self.render_mode = render_mode
        self.preview_text = preview_text
        self.bg_path = bg_path
        self.width = width
        self.height = height
        self.style_str = style_str
        self.rounded_style = rounded_style
        self.line_gap = line_gap

    def run(self):
        try:
            if self.render_mode == SubtitleRenderModeEnum.ROUNDED_BG:
                preview_path = render_preview(
                    primary_text=self.preview_text[0] or "",
                    secondary_text=self.preview_text[1] or "",
                    width=self.width,
                    height=self.height,
                    style=self.rounded_style or RoundedBgStyle(),
                    bg_image_path=self.bg_path,
                )
            else:
                preview_path = render_ass_preview(
                    style_str=self.style_str,
                    preview_text=self.preview_text,
                    bg_image_path=self.bg_path,
                    width=self.width,
                    height=self.height,
                    line_gap=self.line_gap,
                )
            self.previewReady.emit(preview_path)
        except Exception as e:
            logger.exception(f"生成字幕样式预览失败: {e}")


class SubtitleStyleInterface(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent=parent)
        self.setObjectName("SubtitleStyleInterface")
        self.setWindowTitle(self.tr("字幕样式配置"))

        # 创建主布局
        self.hBoxLayout = QHBoxLayout(self)

        # 初始化界面组件
        self._initSettingsArea()
        self._initPreviewArea()
        self._initSettingCards()
        self._initLayout()
        self._initStyle()

        # 添加一个标志位来控制是否触发 onSettingChanged
        self._loading_style = False
        self._updating_layout = False
        self.preview_thread = None
        self._preview_threads = []
        self._preview_generation = 0
        self._preview_pending = False
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(120)
        self._preview_timer.timeout.connect(self._on_preview_timer_timeout)

        # 设置初始值，加载样式
        self.__setValues()

        # 连接信号
        self.connectSignals()

    def _initSettingsArea(self):
        """初始化左侧设置区域"""
        self.settingsScrollArea = ScrollArea()
        self.settingsScrollArea.setFixedWidth(350)
        self.settingsWidget = QWidget()
        self.settingsLayout = QVBoxLayout(self.settingsWidget)
        self.settingsScrollArea.setWidget(self.settingsWidget)
        self.settingsScrollArea.setWidgetResizable(True)

        # 创建设置组
        self.layoutGroup = SettingCardGroup(self.tr("字幕排布"), self.settingsWidget)
        self.mainGroup = SettingCardGroup(self.tr("主字幕样式"), self.settingsWidget)
        self.subGroup = SettingCardGroup(self.tr("副字幕样式"), self.settingsWidget)
        self.roundedGroup = SettingCardGroup(
            self.tr("圆角背景样式"), self.settingsWidget
        )
        self.previewGroup = SettingCardGroup(self.tr("预览设置"), self.settingsWidget)

    def _initPreviewArea(self):
        """初始化右侧预览区域"""
        self.previewCard = CardWidget()
        self.previewLayout = QVBoxLayout(self.previewCard)
        self.previewLayout.setSpacing(16)

        # 顶部预览区域
        self.previewTopWidget = QWidget()
        self.previewTopWidget.setFixedHeight(430)
        self.previewTopLayout = QVBoxLayout(self.previewTopWidget)

        self.previewLabel = BodyLabel(self.tr("预览效果"))
        self.previewImage = ImageLabel()
        self.previewImage.setAlignment(Qt.AlignCenter)
        self.previewTopLayout.addWidget(self.previewImage, 0, Qt.AlignCenter)
        self.previewTopLayout.setAlignment(Qt.AlignVCenter)

        # 底部控件区域
        self.previewBottomWidget = QWidget()
        self.previewBottomLayout = QVBoxLayout(self.previewBottomWidget)

        self.styleNameComboBox = ComboBoxSettingCard(
            FIF.VIEW, self.tr("选择样式"), self.tr("选择已保存的字幕样式"), texts=[]
        )

        self.newStyleButton = PushSettingCard(
            self.tr("新建样式"),
            FIF.ADD,
            self.tr("新建样式"),
            self.tr("基于当前样式新建预设"),
        )

        self.openStyleFolderButton = PushSettingCard(
            self.tr("打开样式文件夹"),
            FIF.FOLDER,
            self.tr("打开样式文件夹"),
            self.tr("在文件管理器中打开样式文件夹"),
        )

        self.previewBottomLayout.addWidget(self.styleNameComboBox)
        self.previewBottomLayout.addWidget(self.newStyleButton)
        self.previewBottomLayout.addWidget(self.openStyleFolderButton)

        self.previewLayout.addWidget(self.previewTopWidget)
        self.previewLayout.addWidget(self.previewBottomWidget)
        self.previewLayout.addStretch(1)

    def _initSettingCards(self):
        """初始化所有设置卡片"""
        # 渲染模式
        self.renderModeCard = ComboBoxSettingCard(
            FIF.BRUSH,
            self.tr("渲染模式"),
            self.tr("选择 ASS 样式或圆角背景渲染模式"),
            texts=[mode.value for mode in SubtitleRenderModeEnum],
        )

        # 字幕排布设置
        self.layoutCard = ComboBoxSettingCard(
            FIF.ALIGNMENT,
            self.tr("字幕排布"),
            self.tr("设置主字幕和副字幕的显示方式"),
            texts=["译文在上", "原文在上", "仅译文", "仅原文"],
        )

        # 垂直间距
        self.verticalSpacingCard = SpinBoxSettingCard(
            FIF.ALIGNMENT,
            self.tr("垂直间距"),
            self.tr("设置字幕的垂直间距"),
            minimum=8,
            maximum=10000,
        )

        # 字幕最大宽度（占画面宽度百分比）
        self.maxWidthCard = SpinBoxSettingCard(
            FIF.ZOOM,
            self.tr("最大宽度"),
            self.tr("设置字幕文本最大宽度（占画面宽度百分比）"),
            minimum=30,
            maximum=100,
        )

        # 水平对齐
        self.alignCard = ComboBoxSettingCard(
            FIF.ALIGNMENT,
            self.tr("水平对齐"),
            self.tr("设置字幕文本的水平对齐方式"),
            texts=["左对齐", "居中", "右对齐"],
        )

        # 双语主副字幕额外间距
        self.lineGapCard = SpinBoxSettingCard(
            FIF.ALIGNMENT,
            self.tr("主副行间距"),
            self.tr("设置双语字幕主副行之间的额外间距（仅 ASS 样式）"),
            minimum=0,
            maximum=100,
        )

        # 主字幕样式设置
        self.mainFontCard = ComboBoxSettingCard(
            FIF.FONT,
            self.tr("主字幕字体"),
            self.tr("设置主字幕的字体"),
            texts=[],
        )

        self.mainSizeCard = SpinBoxSettingCard(
            FIF.FONT_SIZE,
            self.tr("主字幕字号"),
            self.tr("设置主字幕的大小"),
            minimum=8,
            maximum=1000,
        )

        self.mainSpacingCard = DoubleSpinBoxSettingCard(
            FIF.ALIGNMENT,
            self.tr("主字幕间距"),
            self.tr("设置主字幕的字符间距"),
            minimum=0.0,
            maximum=10.0,
            decimals=1,
        )

        self.mainColorCard = ColorSettingCard(
            QColor(255, 255, 255),
            FIF.PALETTE,
            self.tr("主字幕颜色"),
            self.tr("设置主字幕的颜色"),
        )

        self.mainOutlineColorCard = ColorSettingCard(
            QColor(0, 0, 0),
            FIF.PALETTE,
            self.tr("主字幕边框颜色"),
            self.tr("设置主字幕的边框颜色"),
        )

        self.mainOutlineSizeCard = DoubleSpinBoxSettingCard(
            FIF.ZOOM,
            self.tr("主字幕边框大小"),
            self.tr("设置主字幕的边框粗细"),
            minimum=0.0,
            maximum=10.0,
            decimals=1,
        )

        # 副字幕样式设置
        self.subFontCard = ComboBoxSettingCard(
            FIF.FONT,
            self.tr("副字幕字体"),
            self.tr("设置副字幕的字体"),
            texts=[],
        )

        self.subSizeCard = SpinBoxSettingCard(
            FIF.FONT_SIZE,
            self.tr("副字幕字号"),
            self.tr("设置副字幕的大小"),
            minimum=8,
            maximum=1000,
        )

        self.subSpacingCard = DoubleSpinBoxSettingCard(
            FIF.ALIGNMENT,
            self.tr("副字幕间距"),
            self.tr("设置副字幕的字符间距"),
            minimum=0.0,
            maximum=50.0,
            decimals=1,
        )

        self.subColorCard = ColorSettingCard(
            QColor(255, 255, 255),
            FIF.PALETTE,
            self.tr("副字幕颜色"),
            self.tr("设置副字幕的颜色"),
        )

        self.subOutlineColorCard = ColorSettingCard(
            QColor(0, 0, 0),
            FIF.PALETTE,
            self.tr("副字幕边框颜色"),
            self.tr("设置副字幕的边框颜色"),
        )

        self.subOutlineSizeCard = DoubleSpinBoxSettingCard(
            FIF.ZOOM,
            self.tr("副字幕边框大小"),
            self.tr("设置副字幕的边框粗细"),
            minimum=0.0,
            maximum=50.0,
            decimals=1,
        )

        self.subBoldCard = ComboBoxSettingCard(
            FIF.FONT,
            self.tr("副字幕加粗"),
            self.tr("设置副字幕是否独立加粗"),
            texts=["加粗", "正常"],
        )

        # 圆角背景样式设置
        self.roundedFontCard = ComboBoxSettingCard(
            FIF.FONT,
            self.tr("圆角字幕字体"),
            self.tr("设置圆角背景字幕的字体"),
            texts=[],
        )
        self.roundedFontSizeCard = SpinBoxSettingCard(
            FIF.FONT_SIZE,
            self.tr("圆角字幕字号"),
            self.tr("设置圆角背景字幕的大小"),
            minimum=16,
            maximum=120,
        )
        self.roundedBgColorCard = ColorSettingCard(
            QColor(25, 25, 25, 200),
            FIF.PALETTE,
            self.tr("背景颜色"),
            self.tr("设置圆角背景的颜色和透明度"),
            enableAlpha=True,
        )
        self.roundedTextColorCard = ColorSettingCard(
            QColor(255, 255, 255),
            FIF.PALETTE,
            self.tr("文字颜色"),
            self.tr("设置圆角背景字幕的文字颜色"),
        )
        self.roundedCornerRadiusCard = SpinBoxSettingCard(
            FIF.BRUSH,
            self.tr("圆角半径"),
            self.tr("设置背景圆角大小"),
            minimum=0,
            maximum=50,
        )
        self.roundedPaddingHCard = SpinBoxSettingCard(
            FIF.ALIGNMENT,
            self.tr("水平内边距"),
            self.tr("设置背景左右内边距"),
            minimum=4,
            maximum=100,
        )
        self.roundedPaddingVCard = SpinBoxSettingCard(
            FIF.ALIGNMENT,
            self.tr("垂直内边距"),
            self.tr("设置背景上下内边距"),
            minimum=4,
            maximum=50,
        )
        self.roundedMarginBottomCard = SpinBoxSettingCard(
            FIF.ALIGNMENT,
            self.tr("底部边距"),
            self.tr("设置字幕距离视频底部的距离"),
            minimum=20,
            maximum=300,
        )
        self.roundedLineSpacingCard = SpinBoxSettingCard(
            FIF.ALIGNMENT,
            self.tr("行间距"),
            self.tr("设置字幕多行之间的间距"),
            minimum=0,
            maximum=50,
        )
        self.roundedLetterSpacingCard = SpinBoxSettingCard(
            FIF.ALIGNMENT,
            self.tr("字符间距"),
            self.tr("设置字幕字符之间的间距"),
            minimum=0,
            maximum=20,
        )

        # 预览设置
        self.previewTextCard = ComboBoxSettingCard(
            FIF.MESSAGE,
            self.tr("预览文字"),
            self.tr("设置预览显示的文字内容"),
            texts=PERVIEW_TEXTS.keys(),
            parent=self.previewGroup,
        )

        self.orientationCard = ComboBoxSettingCard(
            FIF.LAYOUT,
            self.tr("预览方向"),
            self.tr("设置预览图片的显示方向"),
            texts=["横屏", "竖屏"],
            parent=self.previewGroup,
        )

        self.previewImageCard = PushSettingCard(
            self.tr("选择图片"),
            FIF.PHOTO,
            self.tr("预览背景"),
            self.tr("选择预览使用的背景图片"),
            parent=self.previewGroup,
        )

    def _initLayout(self):
        """初始化布局"""
        # 添加卡片到组
        self.layoutGroup.addSettingCard(self.renderModeCard)
        self.layoutGroup.addSettingCard(self.layoutCard)
        self.layoutGroup.addSettingCard(self.verticalSpacingCard)
        self.layoutGroup.addSettingCard(self.maxWidthCard)
        self.layoutGroup.addSettingCard(self.alignCard)
        self.layoutGroup.addSettingCard(self.lineGapCard)
        self.mainGroup.addSettingCard(self.mainFontCard)
        self.mainGroup.addSettingCard(self.mainSizeCard)
        self.mainGroup.addSettingCard(self.mainSpacingCard)
        self.mainGroup.addSettingCard(self.mainColorCard)
        self.mainGroup.addSettingCard(self.mainOutlineColorCard)
        self.mainGroup.addSettingCard(self.mainOutlineSizeCard)

        self.subGroup.addSettingCard(self.subFontCard)
        self.subGroup.addSettingCard(self.subSizeCard)
        self.subGroup.addSettingCard(self.subSpacingCard)
        self.subGroup.addSettingCard(self.subColorCard)
        self.subGroup.addSettingCard(self.subOutlineColorCard)
        self.subGroup.addSettingCard(self.subOutlineSizeCard)
        self.subGroup.addSettingCard(self.subBoldCard)

        self.roundedGroup.addSettingCard(self.roundedFontCard)
        self.roundedGroup.addSettingCard(self.roundedFontSizeCard)
        self.roundedGroup.addSettingCard(self.roundedBgColorCard)
        self.roundedGroup.addSettingCard(self.roundedTextColorCard)
        self.roundedGroup.addSettingCard(self.roundedCornerRadiusCard)
        self.roundedGroup.addSettingCard(self.roundedPaddingHCard)
        self.roundedGroup.addSettingCard(self.roundedPaddingVCard)
        self.roundedGroup.addSettingCard(self.roundedMarginBottomCard)
        self.roundedGroup.addSettingCard(self.roundedLineSpacingCard)
        self.roundedGroup.addSettingCard(self.roundedLetterSpacingCard)

        self.previewGroup.addSettingCard(self.previewTextCard)
        self.previewGroup.addSettingCard(self.orientationCard)
        self.previewGroup.addSettingCard(self.previewImageCard)

        # 添加组到布局
        self.settingsLayout.addWidget(self.layoutGroup)
        self.settingsLayout.addWidget(self.mainGroup)
        self.settingsLayout.addWidget(self.subGroup)
        self.settingsLayout.addWidget(self.roundedGroup)
        self.settingsLayout.addWidget(self.previewGroup)
        self.settingsLayout.addStretch(1)

        # 添加左右两侧到主布局
        self.hBoxLayout.addWidget(self.settingsScrollArea)
        self.hBoxLayout.addWidget(self.previewCard)

    def _initStyle(self):
        """初始化样式"""
        self.settingsWidget.setObjectName("settingsWidget")
        self.setStyleSheet(
            """
            SubtitleStyleInterface, #settingsWidget {
                background-color: transparent;
            }
            QScrollArea {
                border: none;
                background-color: transparent;
            }
        """
        )

    def _populate_font_combos(self):
        """填充内置字体与系统字体"""
        builtin_fonts = get_builtin_fonts()
        builtin_names = [f["name"] for f in builtin_fonts]

        font_database = QFontDatabase()
        system_fonts = [
            name
            for name in font_database.families()
            if not name.startswith(".") and name not in builtin_names
        ]

        ass_fonts = builtin_names + sorted(system_fonts)
        rounded_fonts = list(builtin_names)
        for font_name in sorted(system_fonts):
            resolved = resolve_font_path(font_name)
            if not resolved:
                continue
            try:
                ImageFont.truetype(resolved, 12)
            except (OSError, IOError):
                continue
            rounded_fonts.append(font_name)

        for card, fonts in (
            (self.mainFontCard, ass_fonts),
            (self.subFontCard, ass_fonts),
            (self.roundedFontCard, rounded_fonts),
        ):
            card.clear()
            card.addItems(fonts)
            card.comboBox.setMaxVisibleItems(12)

    def __setValues(self):
        """设置初始值"""
        mode = cfg.subtitle_render_mode.value
        self.renderModeCard.comboBox.setCurrentText(mode.value)

        layout_value = cfg.subtitle_layout.value
        if isinstance(layout_value, SubtitleLayoutEnum):
            layout_value = layout_value.value
        self.layoutCard.comboBox.setCurrentText(layout_value)

        self._populate_font_combos()
        self._apply_rounded_cfg_to_widgets()

        # 加载样式列表（根据当前模式）
        self._refreshStyleList()
        self._updateModePanels()

    @staticmethod
    def _set_combo_text(card, text: str):
        """确保候选项包含该文本后再选中，兼容旧样式中的系统字体名。"""
        if not text:
            return
        if card.comboBox.findText(text) < 0:
            card.addItem(text)
        card.setCurrentText(text)

    _ALIGN_LABELS = {"left": "左对齐", "center": "居中", "right": "右对齐"}

    def _set_align_widget(self, align: str):
        self._set_combo_text(
            self.alignCard, self._ALIGN_LABELS.get(align, "居中")
        )

    def _current_align_value(self) -> str:
        return {
            "左对齐": "left",
            "居中": "center",
            "右对齐": "right",
        }.get(self.alignCard.comboBox.currentText(), "center")

    def _set_sub_bold_widget(self, bold: bool):
        self._set_combo_text(self.subBoldCard, "加粗" if bold else "正常")

    def _current_sub_bold(self) -> bool:
        return self.subBoldCard.comboBox.currentText() != "正常"

    def _apply_rounded_cfg_to_widgets(self):
        self._set_combo_text(self.roundedFontCard, cfg.rounded_bg_font_name.value)
        self.roundedFontSizeCard.spinBox.setValue(cfg.rounded_bg_font_size.value)
        self.roundedBgColorCard.setColor(
            self._parse_rgba_hex(cfg.rounded_bg_color.value)
        )
        self.roundedTextColorCard.setColor(QColor(cfg.rounded_bg_text_color.value))
        self.maxWidthCard.spinBox.setValue(cfg.rounded_bg_max_width.value)
        self._set_align_widget(cfg.rounded_bg_align.value)
        self.roundedCornerRadiusCard.spinBox.setValue(
            cfg.rounded_bg_corner_radius.value
        )
        self.roundedPaddingHCard.spinBox.setValue(cfg.rounded_bg_padding_h.value)
        self.roundedPaddingVCard.spinBox.setValue(cfg.rounded_bg_padding_v.value)
        self.roundedMarginBottomCard.spinBox.setValue(
            cfg.rounded_bg_margin_bottom.value
        )
        self.roundedLineSpacingCard.spinBox.setValue(
            cfg.rounded_bg_line_spacing.value
        )
        self.roundedLetterSpacingCard.spinBox.setValue(
            cfg.rounded_bg_letter_spacing.value
        )

    def _sync_rounded_cfg_from_widgets(self):
        cfg.set(cfg.rounded_bg_font_name, self.roundedFontCard.comboBox.currentText())
        cfg.set(cfg.rounded_bg_font_size, self.roundedFontSizeCard.spinBox.value())
        bg_color = self.roundedBgColorCard.colorPicker.color
        bg_color_hex = (
            f"#{bg_color.red():02x}{bg_color.green():02x}"
            f"{bg_color.blue():02x}{bg_color.alpha():02x}"
        )
        cfg.set(cfg.rounded_bg_color, bg_color_hex)
        cfg.set(
            cfg.rounded_bg_text_color,
            self.roundedTextColorCard.colorPicker.color.name(),
        )
        cfg.set(
            cfg.rounded_bg_corner_radius,
            self.roundedCornerRadiusCard.spinBox.value(),
        )
        cfg.set(cfg.rounded_bg_padding_h, self.roundedPaddingHCard.spinBox.value())
        cfg.set(cfg.rounded_bg_padding_v, self.roundedPaddingVCard.spinBox.value())
        cfg.set(
            cfg.rounded_bg_margin_bottom,
            self.roundedMarginBottomCard.spinBox.value(),
        )
        cfg.set(
            cfg.rounded_bg_line_spacing,
            self.roundedLineSpacingCard.spinBox.value(),
        )
        cfg.set(
            cfg.rounded_bg_letter_spacing,
            self.roundedLetterSpacingCard.spinBox.value(),
        )
        cfg.set(cfg.rounded_bg_max_width, self.maxWidthCard.spinBox.value())
        cfg.set(cfg.rounded_bg_align, self._current_align_value())

    def _build_rounded_style(self) -> RoundedBgStyle:
        bg_color = self.roundedBgColorCard.colorPicker.color
        bg_color_hex = (
            f"#{bg_color.red():02x}{bg_color.green():02x}"
            f"{bg_color.blue():02x}{bg_color.alpha():02x}"
        )
        return RoundedBgStyle(
            font_name=self.roundedFontCard.comboBox.currentText(),
            font_size=self.roundedFontSizeCard.spinBox.value(),
            bg_color=bg_color_hex,
            text_color=self.roundedTextColorCard.colorPicker.color.name(),
            corner_radius=self.roundedCornerRadiusCard.spinBox.value(),
            padding_h=self.roundedPaddingHCard.spinBox.value(),
            padding_v=self.roundedPaddingVCard.spinBox.value(),
            margin_bottom=self.roundedMarginBottomCard.spinBox.value(),
            line_spacing=self.roundedLineSpacingCard.spinBox.value(),
            letter_spacing=self.roundedLetterSpacingCard.spinBox.value(),
            max_width=self.maxWidthCard.spinBox.value(),
            align=self._current_align_value(),
        )

    def _getCurrentRenderMode(self) -> SubtitleRenderModeEnum:
        return SubtitleRenderModeEnum(self.renderModeCard.comboBox.currentText())

    @staticmethod
    def _parse_rgba_hex(hex_color: str) -> QColor:
        """解析 #RRGGBBAA 或 #RRGGBB 颜色"""
        value = (hex_color or "").lstrip("#")
        if len(value) == 8:
            r = int(value[0:2], 16)
            g = int(value[2:4], 16)
            b = int(value[4:6], 16)
            a = int(value[6:8], 16)
            return QColor(r, g, b, a)
        if len(value) == 6:
            return QColor(f"#{value}")
        return QColor(25, 25, 25, 200)

    def _updateModePanels(self):
        """根据渲染模式显示或隐藏对应设置组"""
        is_ass = self._getCurrentRenderMode() == SubtitleRenderModeEnum.ASS_STYLE
        self.verticalSpacingCard.setVisible(is_ass)
        self.lineGapCard.setVisible(is_ass)
        self.mainGroup.setVisible(is_ass)
        self.subGroup.setVisible(is_ass)
        self.roundedGroup.setVisible(not is_ass)

    def _resolve_style_path(self, style_name: str) -> Path:
        """解析当前模式下样式对应的文件路径"""
        mode = self._getCurrentRenderMode()
        prefix = "rounded-" if mode == SubtitleRenderModeEnum.ROUNDED_BG else "ass-"
        prefixed = SUBTITLE_STYLE_PATH / f"{prefix}{style_name}.json"
        if prefixed.exists():
            return prefixed
        exact = SUBTITLE_STYLE_PATH / f"{style_name}.json"
        if exact.exists():
            return exact
        if mode == SubtitleRenderModeEnum.ASS_STYLE:
            legacy = SUBTITLE_STYLE_PATH / f"{style_name}.txt"
            if legacy.exists():
                return legacy
        return prefixed

    def _refreshStyleList(self):
        """根据当前渲染模式刷新样式列表"""
        mode = self._getCurrentRenderMode()
        target_mode = "rounded" if mode == SubtitleRenderModeEnum.ROUNDED_BG else "ass"

        style_files = []
        for style in list_styles():
            if style.mode.value != target_mode:
                continue
            name = style.name or ""
            if name and name not in style_files:
                style_files.append(name)

        if "default" not in style_files:
            style_files.insert(0, "default")
            self.saveStyle("default")
        else:
            style_files.insert(0, style_files.pop(style_files.index("default")))

        self.styleNameComboBox.comboBox.blockSignals(True)
        self.styleNameComboBox.comboBox.clear()
        self.styleNameComboBox.comboBox.addItems(style_files)

        current_name = cfg.get(cfg.subtitle_style_name)
        if current_name not in style_files:
            current_name = style_files[0]
        self.styleNameComboBox.comboBox.setCurrentText(current_name)
        self.styleNameComboBox.comboBox.blockSignals(False)

        self.loadStyle(current_name)

    def connectSignals(self):
        """连接所有设置变更的信号到预览更新函数"""
        # 渲染模式切换
        self.renderModeCard.currentTextChanged.connect(self.onRenderModeChanged)

        # 字幕排布
        self.layoutCard.currentTextChanged.connect(self.onLayoutChanged)

        # 垂直间距
        self.verticalSpacingCard.spinBox.valueChanged.connect(self.onSettingChanged)

        # 共享排版参数（根据当前渲染模式写入 ASS 或圆角样式）
        self.maxWidthCard.spinBox.valueChanged.connect(
            self._onSharedSettingChanged
        )
        self.alignCard.currentTextChanged.connect(self._onSharedSettingChanged)
        self.lineGapCard.spinBox.valueChanged.connect(self.onSettingChanged)

        # 主字幕样式
        self.mainFontCard.currentTextChanged.connect(self.onSettingChanged)
        self.mainSizeCard.spinBox.valueChanged.connect(self.onSettingChanged)
        self.mainSpacingCard.spinBox.valueChanged.connect(self.onSettingChanged)
        self.mainColorCard.colorChanged.connect(self.onSettingChanged)
        self.mainOutlineColorCard.colorChanged.connect(self.onSettingChanged)
        self.mainOutlineSizeCard.spinBox.valueChanged.connect(self.onSettingChanged)

        # 副字幕样式
        self.subFontCard.currentTextChanged.connect(self.onSettingChanged)
        self.subSizeCard.spinBox.valueChanged.connect(self.onSettingChanged)
        self.subSpacingCard.spinBox.valueChanged.connect(self.onSettingChanged)
        self.subColorCard.colorChanged.connect(self.onSettingChanged)
        self.subOutlineColorCard.colorChanged.connect(self.onSettingChanged)
        self.subOutlineSizeCard.spinBox.valueChanged.connect(self.onSettingChanged)
        self.subBoldCard.currentTextChanged.connect(self.onSettingChanged)

        # 圆角背景样式
        self.roundedFontCard.currentTextChanged.connect(self.onRoundedBgSettingChanged)
        self.roundedFontSizeCard.spinBox.valueChanged.connect(
            self.onRoundedBgSettingChanged
        )
        self.roundedBgColorCard.colorChanged.connect(self.onRoundedBgSettingChanged)
        self.roundedTextColorCard.colorChanged.connect(self.onRoundedBgSettingChanged)
        self.roundedCornerRadiusCard.spinBox.valueChanged.connect(
            self.onRoundedBgSettingChanged
        )
        self.roundedPaddingHCard.spinBox.valueChanged.connect(
            self.onRoundedBgSettingChanged
        )
        self.roundedPaddingVCard.spinBox.valueChanged.connect(
            self.onRoundedBgSettingChanged
        )
        self.roundedMarginBottomCard.spinBox.valueChanged.connect(
            self.onRoundedBgSettingChanged
        )
        self.roundedLineSpacingCard.spinBox.valueChanged.connect(
            self.onRoundedBgSettingChanged
        )
        self.roundedLetterSpacingCard.spinBox.valueChanged.connect(
            self.onRoundedBgSettingChanged
        )

        # 预览设置
        self.previewTextCard.currentTextChanged.connect(self.updatePreview)
        self.orientationCard.currentTextChanged.connect(self.onOrientationChanged)
        self.previewImageCard.clicked.connect(self.selectPreviewImage)

        # 连接样式切换信号
        self.styleNameComboBox.currentTextChanged.connect(self.loadStyle)
        self.newStyleButton.clicked.connect(self.createNewStyle)
        self.openStyleFolderButton.clicked.connect(self.on_open_style_folder_clicked)

        # 连接字幕排布与渲染模式同步信号
        signalBus.subtitle_layout_changed.connect(self.on_subtitle_layout_changed)
        signalBus.subtitle_render_mode_changed.connect(
            self.on_render_mode_changed_external
        )

    def on_open_style_folder_clicked(self):
        """打开样式文件夹"""
        open_folder(str(SUBTITLE_STYLE_PATH))

    def onLayoutChanged(self, layout: str):
        if self._loading_style or self._updating_layout:
            return
        cfg.set(cfg.subtitle_layout, layout)
        self._updating_layout = True
        signalBus.subtitle_layout_changed.emit(layout)
        self._updating_layout = False
        self.updatePreview()

    def on_subtitle_layout_changed(self, layout: str):
        if isinstance(layout, SubtitleLayoutEnum):
            layout = layout.value
        if (
            self.layoutCard.comboBox.currentText() == layout
            or self._updating_layout
        ):
            return
        self.layoutCard.comboBox.blockSignals(True)
        self.layoutCard.comboBox.setCurrentText(layout)
        self.layoutCard.comboBox.blockSignals(False)
        cfg.set(cfg.subtitle_layout, layout)
        self.updatePreview()

    def onRenderModeChanged(self):
        if self._loading_style:
            return
        mode = self._getCurrentRenderMode()
        cfg.set(cfg.subtitle_render_mode, mode)
        self._updateModePanels()
        self._refreshStyleList()
        signalBus.subtitle_render_mode_changed.emit(mode.value)

    def on_render_mode_changed_external(self, mode_text: str):
        if self.renderModeCard.comboBox.currentText() == mode_text:
            return
        self.renderModeCard.comboBox.blockSignals(True)
        self.renderModeCard.comboBox.setCurrentText(mode_text)
        self.renderModeCard.comboBox.blockSignals(False)
        self._updateModePanels()
        self._refreshStyleList()

    def onOrientationChanged(self):
        """当预览方向改变时调用"""
        orientation = self.orientationCard.comboBox.currentText()
        preview_image = (
            DEFAULT_BG_LANDSCAPE if orientation == "横屏" else DEFAULT_BG_PORTRAIT
        )
        cfg.set(cfg.subtitle_preview_image, str(Path(preview_image["path"])))
        self.updatePreview()

    def _onSharedSettingChanged(self, *_):
        if self._loading_style:
            return
        if self._getCurrentRenderMode() == SubtitleRenderModeEnum.ROUNDED_BG:
            self.onRoundedBgSettingChanged()
        else:
            self.onSettingChanged()

    def onSettingChanged(self):
        """当 ASS 样式设置改变时调用"""
        if self._loading_style:
            return

        self.updatePreview()
        current_style = self.styleNameComboBox.comboBox.currentText()
        if current_style:
            self.saveStyle(current_style)
        else:
            self.saveStyle("default")

    def onRoundedBgSettingChanged(self):
        """当圆角背景样式设置改变时调用"""
        if self._loading_style:
            return
        self._sync_rounded_cfg_from_widgets()
        self.updatePreview()
        current_style = self.styleNameComboBox.comboBox.currentText()
        if current_style:
            self.saveStyle(current_style)
        else:
            self.saveStyle("default")

    def selectPreviewImage(self):
        """选择预览背景图片"""
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            self.tr("选择背景图片"),
            "",
            self.tr("图片文件") + " (*.png *.jpg *.jpeg)",
        )
        if file_path:
            cfg.set(cfg.subtitle_preview_image, file_path)
            self.updatePreview()

    def generateAssStyles(self) -> str:
        """生成 ASS 样式字符串"""
        style_format = "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding"

        vertical_spacing = int(self.verticalSpacingCard.spinBox.value())
        max_width = int(self.maxWidthCard.spinBox.value())
        if max_width >= 100:
            margin_lr = 10
        else:
            margin_lr = int(1280 * (100 - max_width) / 200)
        align_code = {"left": 1, "center": 2, "right": 3}.get(
            self._current_align_value(), 2
        )
        sub_bold_flag = -1 if self._current_sub_bold() else 0

        main_font = self.mainFontCard.comboBox.currentText()
        main_size = self.mainSizeCard.spinBox.value()
        main_color_hex = self.mainColorCard.colorPicker.color.name()
        main_outline_hex = self.mainOutlineColorCard.colorPicker.color.name()
        main_color = (
            f"&H00{main_color_hex[5:7]}{main_color_hex[3:5]}{main_color_hex[1:3]}"
        )
        main_outline_color = (
            f"&H00{main_outline_hex[5:7]}{main_outline_hex[3:5]}{main_outline_hex[1:3]}"
        )
        main_spacing = self.mainSpacingCard.spinBox.value()
        main_outline_size = self.mainOutlineSizeCard.spinBox.value()

        sub_font = self.subFontCard.comboBox.currentText()
        sub_size = self.subSizeCard.spinBox.value()
        sub_color_hex = self.subColorCard.colorPicker.color.name()
        sub_outline_hex = self.subOutlineColorCard.colorPicker.color.name()
        sub_color = f"&H00{sub_color_hex[5:7]}{sub_color_hex[3:5]}{sub_color_hex[1:3]}"
        sub_outline_color = (
            f"&H00{sub_outline_hex[5:7]}{sub_outline_hex[3:5]}{sub_outline_hex[1:3]}"
        )
        sub_spacing = self.subSpacingCard.spinBox.value()
        sub_outline_size = self.subOutlineSizeCard.spinBox.value()

        main_style = f"Style: Default,{main_font},{main_size},{main_color},&H000000FF,{main_outline_color},&H00000000,-1,0,0,0,100,100,{main_spacing},0,1,{main_outline_size},0,{align_code},{margin_lr},{margin_lr},{vertical_spacing},1"
        sub_style = f"Style: Secondary,{sub_font},{sub_size},{sub_color},&H000000FF,{sub_outline_color},&H00000000,{sub_bold_flag},0,0,0,100,100,{sub_spacing},0,1,{sub_outline_size},0,{align_code},{margin_lr},{margin_lr},{vertical_spacing},1"

        return f"[V4+ Styles]\n{style_format}\n{main_style}\n{sub_style}"

    def _updatePreview(self):
        """兼容旧接口的内部方法别名"""
        self.updatePreview()

    def _on_preview_timer_timeout(self):
        if not self._preview_pending:
            return
        self._preview_pending = False
        self._render_preview_now()

    def updatePreview(self):
        """更新预览图片（首屏立即渲染，连续调整合并为 120ms 防抖）"""
        if not hasattr(self, "_loading_style"):
            return
        if self._preview_timer.isActive():
            self._preview_pending = True
            self._preview_timer.start()
            return
        self._render_preview_now()
        self._preview_timer.start()

    def _render_preview_now(self):
        """立即提交一次预览渲染。"""
        if not hasattr(self, "_loading_style") or self._loading_style:
            return

        main_text, sub_text = PERVIEW_TEXTS[self.previewTextCard.comboBox.currentText()]

        layout = self.layoutCard.comboBox.currentText()
        if layout == "译文在上":
            main_text, sub_text = sub_text, main_text
        elif layout == "原文在上":
            main_text, sub_text = main_text, sub_text
        elif layout == "仅译文":
            main_text, sub_text = sub_text, None
        elif layout == "仅原文":
            main_text, sub_text = main_text, None

        orientation = self.orientationCard.comboBox.currentText()
        default_preview = (
            DEFAULT_BG_LANDSCAPE if orientation == "横屏" else DEFAULT_BG_PORTRAIT
        )

        user_bg_path = cfg.get(cfg.subtitle_preview_image)
        if user_bg_path and Path(user_bg_path).exists():
            path = user_bg_path
        else:
            path = default_preview["path"]

        mode = self._getCurrentRenderMode()
        if mode == SubtitleRenderModeEnum.ROUNDED_BG:
            thread = PreviewThread(
                render_mode=mode,
                preview_text=(main_text, sub_text),
                bg_path=str(path),
                width=None,
                height=None,
                rounded_style=self._build_rounded_style(),
            )
        else:
            thread = PreviewThread(
                render_mode=mode,
                preview_text=(main_text, sub_text),
                bg_path=str(path),
                width=None,
                height=None,
                style_str=self.generateAssStyles(),
                line_gap=self.lineGapCard.spinBox.value(),
            )

        self._preview_generation += 1
        generation = self._preview_generation
        self.preview_thread = thread
        self._preview_threads.append(thread)
        thread.finished.connect(
            lambda th=thread: (
                self._preview_threads.remove(th)
                if th in self._preview_threads
                else None
            )
        )
        thread.previewReady.connect(
            lambda preview_path, gen=generation: self.onPreviewReady(
                preview_path, gen
            )
        )
        thread.start()

    def onPreviewReady(self, preview_path, generation=None):
        """预览图片生成完成的回调；忽略已被更新请求取代的结果。"""
        if generation is not None and generation != self._preview_generation:
            return
        self.previewImage.setImage(preview_path)
        self.updatePreviewImage()

    def updatePreviewImage(self):
        """更新预览图片"""
        height = int(self.previewTopWidget.height() * 0.98)
        width = int(self.previewTopWidget.width() * 0.98)
        self.previewImage.scaledToWidth(width)
        if self.previewImage.height() > height:
            self.previewImage.scaledToHeight(height)
        self.previewImage.setBorderRadius(8, 8, 8, 8)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.updatePreviewImage()

    def showEvent(self, event):
        """窗口显示事件"""
        super().showEvent(event)
        self.updatePreviewImage()

    def _loadAssStyle(self, style: SubtitleStyle):
        self._set_combo_text(self.mainFontCard, style.font_name)
        self.mainSizeCard.spinBox.setValue(style.font_size)
        self.verticalSpacingCard.spinBox.setValue(style.margin_bottom)
        self.mainColorCard.setColor(QColor(style.primary_color))
        self.mainOutlineColorCard.setColor(QColor(style.outline_color))
        self.mainSpacingCard.spinBox.setValue(style.spacing)
        self.mainOutlineSizeCard.spinBox.setValue(style.outline_width)
        self.maxWidthCard.spinBox.setValue(
            style.max_width if style.max_width is not None else 100
        )
        self._set_align_widget(style.align)
        self.lineGapCard.spinBox.setValue(style.line_gap)

        sec = style.secondary or SecondaryStyle(
            font_name=style.font_name,
            font_size=int(style.font_size * 0.72),
            bold=style.bold,
        )
        self._set_combo_text(self.subFontCard, sec.font_name)
        self.subSizeCard.spinBox.setValue(sec.font_size)
        self.subColorCard.setColor(QColor(sec.color))
        self.subOutlineColorCard.setColor(QColor(sec.outline_color))
        self.subSpacingCard.spinBox.setValue(sec.spacing)
        self.subOutlineSizeCard.spinBox.setValue(sec.outline_width)
        self._set_sub_bold_widget(sec.bold)

    def _loadRoundedBgStyle(self, style: SubtitleStyle):
        data = style.to_rounded_dict()
        self._set_combo_text(self.roundedFontCard, data["font_name"])
        self.roundedFontSizeCard.spinBox.setValue(data["font_size"])
        self.roundedBgColorCard.setColor(self._parse_rgba_hex(data["bg_color"]))
        self.roundedTextColorCard.setColor(QColor(data["text_color"]))
        self.roundedCornerRadiusCard.spinBox.setValue(data["corner_radius"])
        self.roundedPaddingHCard.spinBox.setValue(data["padding_h"])
        self.roundedPaddingVCard.spinBox.setValue(data["padding_v"])
        self.roundedMarginBottomCard.spinBox.setValue(data["margin_bottom"])
        self.roundedLineSpacingCard.spinBox.setValue(data["line_spacing"])
        self.roundedLetterSpacingCard.spinBox.setValue(data["letter_spacing"])
        self.maxWidthCard.spinBox.setValue(data.get("max_width", 90))
        self._set_align_widget(data.get("align", "center"))

    def loadStyle(self, style_name):
        """加载指定样式"""
        if not style_name:
            return
        mode = self._getCurrentRenderMode()
        target_mode = "rounded" if mode == SubtitleRenderModeEnum.ROUNDED_BG else "ass"
        style = load_style(style_name, mode=target_mode) or load_style(
            "default", mode=target_mode
        )
        if style is None:
            return

        self._preview_timer.stop()
        self._preview_pending = False
        self._loading_style = True
        if mode == SubtitleRenderModeEnum.ROUNDED_BG:
            self._loadRoundedBgStyle(style)
            self._sync_rounded_cfg_from_widgets()
        else:
            self._loadAssStyle(style)
        cfg.set(cfg.subtitle_style_name, style_name)
        self._loading_style = False

        self.updatePreview()
        InfoBar.success(
            title=self.tr("成功"),
            content=self.tr("已加载样式 ") + style_name,
            orient=Qt.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP,
            duration=1500,
            parent=self,
        )

    def createNewStyle(self):
        """创建新样式"""
        dialog = StyleNameDialog(self)
        if dialog.exec():
            style_name = dialog.nameLineEdit.text().strip()
            name_error = validate_style_name(style_name)
            if name_error:
                InfoBar.warning(
                    title=self.tr("警告"),
                    content=name_error,
                    orient=Qt.Horizontal,
                    isClosable=True,
                    position=InfoBarPosition.TOP,
                    duration=2500,
                    parent=self,
                )
                return

            mode = self._getCurrentRenderMode()
            target_mode = "rounded" if mode == SubtitleRenderModeEnum.ROUNDED_BG else "ass"
            if load_style(style_name, mode=target_mode) is not None:
                InfoBar.warning(
                    title=self.tr("警告"),
                    content=self.tr("样式 ") + style_name + self.tr(" 已存在"),
                    orient=Qt.Horizontal,
                    isClosable=True,
                    position=InfoBarPosition.TOP,
                    duration=2000,
                    parent=self,
                )
                return

            self.saveStyle(style_name)
            self.styleNameComboBox.addItem(style_name)
            self.styleNameComboBox.comboBox.setCurrentText(style_name)

            InfoBar.success(
                title=self.tr("成功"),
                content=self.tr("已创建新样式 ") + style_name,
                orient=Qt.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=2000,
                parent=self,
            )

    def saveStyle(self, style_name):
        """保存当前模式下的样式为 JSON 文件"""
        name_error = validate_style_name(style_name)
        if name_error:
            logger.warning("拒绝保存非法样式名 %r：%s", style_name, name_error)
            InfoBar.warning(
                title=self.tr("警告"),
                content=name_error,
                orient=Qt.Horizontal,
                isClosable=True,
                position=InfoBarPosition.TOP,
                duration=2500,
                parent=self,
            )
            return False
        SUBTITLE_STYLE_PATH.mkdir(parents=True, exist_ok=True)
        mode = self._getCurrentRenderMode()
        prefix = "rounded-" if mode == SubtitleRenderModeEnum.ROUNDED_BG else "ass-"
        style_path = SUBTITLE_STYLE_PATH / f"{prefix}{style_name}.json"

        if mode == SubtitleRenderModeEnum.ROUNDED_BG:
            style = self._build_rounded_style()
            data = {
                "name": style_name,
                "description": "",
                "mode": "rounded",
                "font_name": style.font_name,
                "font_size": style.font_size,
                "text_color": style.text_color,
                "bg_color": style.bg_color,
                "corner_radius": style.corner_radius,
                "padding_h": style.padding_h,
                "padding_v": style.padding_v,
                "margin_bottom": style.margin_bottom,
                "line_spacing": style.line_spacing,
                "letter_spacing": style.letter_spacing,
                "max_width": style.max_width,
                "align": style.align,
            }
        else:
            style = SubtitleStyle(
                name=style_name,
                mode=StyleMode.ASS,
                font_name=self.mainFontCard.comboBox.currentText(),
                font_size=self.mainSizeCard.spinBox.value(),
                max_width=self.maxWidthCard.spinBox.value(),
                align=self._current_align_value(),
                primary_color=self.mainColorCard.colorPicker.color.name(),
                outline_color=self.mainOutlineColorCard.colorPicker.color.name(),
                outline_width=self.mainOutlineSizeCard.spinBox.value(),
                bold=True,
                spacing=self.mainSpacingCard.spinBox.value(),
                margin_bottom=self.verticalSpacingCard.spinBox.value(),
                line_gap=self.lineGapCard.spinBox.value(),
                secondary=SecondaryStyle(
                    font_name=self.subFontCard.comboBox.currentText(),
                    font_size=self.subSizeCard.spinBox.value(),
                    color=self.subColorCard.colorPicker.color.name(),
                    outline_color=self.subOutlineColorCard.colorPicker.color.name(),
                    outline_width=self.subOutlineSizeCard.spinBox.value(),
                    spacing=self.subSpacingCard.spinBox.value(),
                    bold=self._current_sub_bold(),
                ),
            )
            data = style.to_json_dict()

        with open(style_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        return True


class StyleNameDialog(MessageBoxBase):
    """样式名称输入对话框"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.titleLabel = BodyLabel(self.tr("新建样式"), self)
        self.nameLineEdit = LineEdit(self)

        self.nameLineEdit.setPlaceholderText(self.tr("输入样式名称"))
        self.nameLineEdit.setClearButtonEnabled(True)

        self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addWidget(self.nameLineEdit)

        self.yesButton.setText(self.tr("确定"))
        self.cancelButton.setText(self.tr("取消"))

        self.widget.setMinimumWidth(350)
        self.yesButton.setDisabled(True)
        self.nameLineEdit.textChanged.connect(self._validateInput)

    def _validateInput(self, text):
        self.yesButton.setEnabled(validate_style_name(text) is None)