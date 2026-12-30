import os

from PyQt5.QtCore import Qt, QTimer
from PyQt5.QtGui import QTextCursor
from PyQt5.QtWidgets import QVBoxLayout, QWidget, QHBoxLayout
from qfluentwidgets import FluentStyleSheet, TextEdit, isDarkTheme, PushButton

from app.config import LOG_PATH, RESOURCE_PATH
from app.core.utils.platform_utils import reveal_in_explorer


class LogWindow(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("日志查看器")
        self.resize(800, 600)

        FluentStyleSheet.FLUENT_WINDOW.apply(self)

        theme = "dark" if isDarkTheme() else "light"
        with open(
            RESOURCE_PATH / "assets" / "qss" / theme / "demo.qss", encoding="utf-8"
        ) as f:
            self.setStyleSheet(f.read())

        # 设置为非模态对话框
        self.setWindowModality(Qt.NonModal)
        # 设置窗口标志
        self.setWindowFlags(
            Qt.Window  # 让窗口成为独立窗口
            | Qt.WindowCloseButtonHint  # 添加关闭按钮
            | Qt.WindowMinMaxButtonsHint  # 添加最小化最大化按钮
        )
        # 创建主布局
        layout = QVBoxLayout(self)

        # 创建顶部按钮布局
        top_layout = QHBoxLayout()
        self.open_folder_btn = PushButton("打开日志文件夹", self)
        self.open_folder_btn.clicked.connect(self.open_log_folder)
        top_layout.addWidget(self.open_folder_btn)
        top_layout.addStretch()
        layout.addLayout(top_layout)

        # 创建文本编辑器用于显示日志
        self.log_text = TextEdit(self)
        self.log_text.setReadOnly(True)
        layout.addWidget(self.log_text)

        # 设置定时器用于更新日志
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_log)
        self.timer.start(500)  # 每2秒更新一次

        # 获取日志文件路径并以二进制打开，避免非 UTF-8 字节导致读取失败
        self.log_path = LOG_PATH / "app.log"
        try:
            self.log_file = open(self.log_path, "rb")
            self.load_last_lines(20480)
            self.log_text.moveCursor(QTextCursor.End)
            self.log_text.insertPlainText(f"\n{'='*25}以上是历史日志{'='*25}\n\n")
        except Exception as e:
            self.log_file = None
            self.log_text.setPlainText(f"打开日志文件失败: {str(e)}")

        # 添加文件大小跟踪
        self.last_position = self.log_file.tell() if self.log_file else 0
        self.auto_scroll = True  # 添加自动滚动标志

        # 监听滚动条变化
        self.log_text.verticalScrollBar().valueChanged.connect(self.on_scroll_changed)

    def load_last_lines(self, read_size):
        """加载文件最后的内容
        Args:
            read_size: 要读取的字节数，比如102400表示读取最后100KB
        """
        try:
            # 只读末尾一段：全量读取在无轮转的大日志上会卡住打开
            self.log_file.seek(0, 2)
            file_size = self.log_file.tell()
            start = max(0, file_size - read_size)
            self.log_file.seek(start)
            content = self.log_file.read().decode("utf-8", errors="replace")
            if start > 0:
                # 丢弃开头被截断的半行
                newline_pos = content.find("\n")
                if newline_pos != -1:
                    content = content[newline_pos + 1 :]

            self.last_position = self.log_file.tell()
            self.log_text.moveCursor(QTextCursor.End)
            self.log_text.setPlainText(content)

            # 滚动到底部
            self.log_text.verticalScrollBar().setValue(
                self.log_text.verticalScrollBar().maximum()
            )

        except Exception as e:
            self.log_text.setPlainText(f"读取日志文件失败: {str(e)}")

    def on_scroll_changed(self, value):
        """监听滚动条变化"""
        scrollbar = self.log_text.verticalScrollBar()
        max_value = scrollbar.maximum()
        self.auto_scroll = value <= max_value and value >= max_value * 0.85

    def _close_log_file(self):
        if self.log_file:
            try:
                self.log_file.close()
            except Exception:
                pass
        self.log_file = None

    def _reopen_log_file(self):
        """日志被轮转/截断后重新打开文件，从头读取新内容。"""
        self._close_log_file()
        self.log_file = open(self.log_path, "rb")
        self.last_position = 0

    def update_log(self):
        """更新日志内容"""
        try:
            if self.log_file is None:
                if not self.log_path.exists():
                    return
                self.log_file = open(self.log_path, "rb")
                self.last_position = 0
            try:
                path_stat = os.stat(self.log_path)
                opened_stat = os.fstat(self.log_file.fileno())
                rotated = path_stat.st_ino != opened_stat.st_ino
                truncated = path_stat.st_size < self.last_position
            except OSError:
                rotated = True
                truncated = False
            if rotated or truncated:
                self._reopen_log_file()

            # 移动到上次读取的位置
            self.log_file.seek(self.last_position)
            new_content = self.log_file.read().decode("utf-8", errors="replace")

            if new_content:
                self.log_text.moveCursor(QTextCursor.End)
                self.log_text.insertPlainText(new_content)
                self.last_position = self.log_file.tell()

                if self.auto_scroll:
                    self.log_text.verticalScrollBar().setValue(
                        self.log_text.verticalScrollBar().maximum()
                    )

        except Exception as e:
            self.log_text.setPlainText(f"读取日志文件出错: {str(e)}")

    def closeEvent(self, event):
        self.timer.stop()
        self._close_log_file()
        super().closeEvent(event)

    def open_log_folder(self):
        """打开日志文件所在文件夹"""
        reveal_in_explorer(str(self.log_path))
