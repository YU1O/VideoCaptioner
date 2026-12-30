"""
Copyright (c) 2024 [VideoCaptioner]
All rights reserved.

Author: Weifeng
"""

import os
import sys
import traceback
from datetime import datetime

# Add project root directory to Python path
project_root = os.path.dirname(os.path.abspath(__file__))
sys.path.append(project_root)


def _suppress_subprocess_console_windows():
    """GUI 进程的所有子进程统一不弹控制台窗口（Windows）。

    打包版主程序无控制台，任何缺 CREATE_NO_WINDOW 的子进程调用（含 pydub、
    yt-dlp 等三方库内部）都会闪黑框；在入口统一注入，覆盖全部调用点。
    """
    if os.name != "nt":
        return
    import subprocess

    original_init = subprocess.Popen.__init__

    def patched_init(self, *args, **kwargs):
        kwargs["creationflags"] = (
            kwargs.get("creationflags") or 0
        ) | subprocess.CREATE_NO_WINDOW
        original_init(self, *args, **kwargs)

    subprocess.Popen.__init__ = patched_init


_suppress_subprocess_console_windows()

# Fix Chinese path problem
plugin_path = os.path.join(
    sys.prefix, "Lib", "site-packages", "PyQt5", "Qt5", "plugins"
)
os.environ["QT_QPA_PLATFORM_PLUGIN_PATH"] = plugin_path

# Delete pyd files app*.pyd
for file in os.listdir():
    if file.startswith("app") and file.endswith(".pyd"):
        os.remove(file)

from PyQt5.QtCore import Qt, QTranslator
from PyQt5.QtWidgets import QApplication

# 屏蔽 qfluentwidgets 导入时打印的广告
with open(os.devnull, "w") as _devnull:
    sys.stdout, _stdout = _devnull, sys.stdout
    from qfluentwidgets import FluentTranslator
    sys.stdout = _stdout

from app.common.config import cfg
from app.config import RESOURCE_PATH
from app.core.storage.cache_manager import set_cache_enabled
from app.core.utils import logger
from app.view.main_window import MainWindow

set_cache_enabled(cfg.get(cfg.cache_enabled))

logger = logger.setup_logger("VideoCaptioner")


def exception_hook(exctype, value, tb):
    logger.error("".join(traceback.format_exception(exctype, value, tb)))
    sys.__excepthook__(exctype, value, tb)  # 调用默认的异常处理


sys.excepthook = exception_hook


# Enable DPI Scale
if cfg.get(cfg.dpiScale) == "Auto":
    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
else:
    os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "0"
    os.environ["QT_SCALE_FACTOR"] = str(cfg.get(cfg.dpiScale))
QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps)

app = QApplication(sys.argv)
app.setAttribute(Qt.AA_DontCreateNativeWidgetSiblings)

# Internationalization (Multi-language)
locale = cfg.get(cfg.language).value
translator = FluentTranslator(locale)
myTranslator = QTranslator()
translations_path = (
    RESOURCE_PATH / "translations" / f"VideoCaptioner_{locale.name()}.qm"
)
myTranslator.load(str(translations_path))
app.installTranslator(translator)
app.installTranslator(myTranslator)

w = MainWindow()
w.show()
sys.exit(app.exec_())
