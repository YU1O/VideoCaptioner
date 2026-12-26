import inspect
import io
import logging
import re
import sys
from typing import Callable

from modelscope.hub.snapshot_download import snapshot_download
from PyQt5.QtCore import QThread, pyqtSignal

try:  # 新版 modelscope 才提供 progress_callbacks 接口
    from modelscope.hub.callback import ProgressCallback
except Exception:  # pragma: no cover - 旧版 modelscope 回退到 stdout 解析
    ProgressCallback = None  # type: ignore[assignment]


class SuppressOutput:
    """上下文管理器：抑制 stdout/stderr 和 modelscope 日志"""

    def __enter__(self):
        self._stdout = sys.stdout
        self._stderr = sys.stderr
        sys.stdout = io.StringIO()
        sys.stderr = io.StringIO()
        self._loggers: dict[str, int] = {}
        for name in ["modelscope", "tqdm"]:
            logger = logging.getLogger(name)
            self._loggers[name] = logger.level
            logger.setLevel(logging.CRITICAL)
        return self

    def __exit__(self, *args):
        sys.stdout = self._stdout
        sys.stderr = self._stderr
        for name, level in self._loggers.items():
            logging.getLogger(name).setLevel(level)


def create_progress_callback_class(
    progress_callback: Callable[[int, str], None],
):
    """创建一个自定义的 ProgressCallback 类，用于接收下载进度"""

    class CustomProgressCallback(ProgressCallback):  # type: ignore[misc]
        def __init__(self, filename: str, file_size: int):
            super().__init__(filename, file_size)
            self.downloaded = 0

        def update(self, size: int):
            self.downloaded += size
            if self.file_size > 0:
                percentage = min(int(self.downloaded * 100 / self.file_size), 99)
                progress_callback(percentage, f"{self.filename}: {percentage}%")

        def end(self):
            pass

    return CustomProgressCallback


class ModelscopeDownloadThread(QThread):
    progress = pyqtSignal(int, str)  # 进度值和状态消息
    error = pyqtSignal(str)  # 错误信息

    def __init__(self, model_id: str, save_path: str):
        super().__init__()
        self.model_id = model_id
        self.save_path = save_path
        self._original_stdout = None
        self._original_stderr = None

    @staticmethod
    def _supports_progress_callbacks() -> bool:
        if ProgressCallback is None:
            return False
        try:
            return "progress_callbacks" in inspect.signature(
                snapshot_download
            ).parameters
        except (TypeError, ValueError):
            return False

    def custom_write(self, text):
        # 解析进度信息（旧版 modelscope 的 stdout 进度条）
        if "%|" in text:
            try:
                match = re.search(r"(\d+)%", text)
                if match:
                    percentage = int(match.group(1))
                    file_match = re.search(r"\[(.*?)\]:", text)
                    if file_match:
                        filename = file_match.group(1)
                        self.progress.emit(
                            percentage, f"正在下载 {filename}: {percentage}%"
                        )
            except Exception:
                pass
        self._original_stdout.write(text)
        self._original_stdout.flush()

    def _run_with_callback(self):
        callback_class = create_progress_callback_class(self.progress.emit)
        with SuppressOutput():
            snapshot_download(
                self.model_id,
                local_dir=self.save_path,
                progress_callbacks=[callback_class],
            )

    def _run_with_stdout_parser(self):
        self._original_stdout = sys.stdout
        self._original_stderr = sys.stderr

        class CustomOutput:
            def __init__(self, callback):
                self.callback = callback

            def write(self, text):
                self.callback(text)

            def flush(self):
                pass

        sys.stdout = CustomOutput(self.custom_write)
        sys.stderr = CustomOutput(self.custom_write)
        try:
            snapshot_download(self.model_id, local_dir=self.save_path)
        finally:
            sys.stdout = self._original_stdout
            sys.stderr = self._original_stderr

    def run(self):
        try:
            self.progress.emit(0, self.tr("开始下载..."))

            if self._supports_progress_callbacks():
                self._run_with_callback()
            else:
                self._run_with_stdout_parser()

            self.progress.emit(100, self.tr("下载完成"))

        except Exception as e:
            self.error.emit(str(e))


if __name__ == "__main__":
    from PyQt5.QtCore import QCoreApplication

    app = QCoreApplication(sys.argv)
    model_id = "pengzhendong/faster-whisper-tiny"
    save_path = r"models\faster-whisper-tiny"
    downloader = ModelscopeDownloadThread(model_id, save_path)

    def on_progress(percentage, message):
        print(f"进度: {message}")

    def on_error(error_msg):
        print(f"错误: {error_msg}")
        app.quit()

    downloader.progress.connect(on_progress)
    downloader.error.connect(on_error)
    downloader.finished.connect(app.quit)
    downloader.start()
    sys.exit(app.exec_())