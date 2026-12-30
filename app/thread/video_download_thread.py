"""在线视频下载线程：app/core/download/media.py 引擎的 Qt 信号薄壳。

下载逻辑（站点回退、浏览器登录态兜底、按站代理、B 站 API 回退、字幕解析）
全部在核心引擎里，与 CLI download 共用；这里只做信号映射。
"""

from app.core.download.media import (  # noqa: F401  (兼容旧导入)
    MediaDownloader,
    find_downloaded_subtitle,
    get_subtitle_download_link,
    is_bilibili_fallback_error,
)
from app.core.utils.logger import setup_logger
from PyQt5.QtCore import QThread, pyqtSignal

logger = setup_logger("video_download_thread")


class VideoDownloadThread(QThread):
    """视频下载线程类"""

    finished = pyqtSignal(str)
    progress = pyqtSignal(int, str)
    error = pyqtSignal(str)

    def __init__(self, url: str, work_dir: str):
        super().__init__()
        self.url = url
        self.work_dir = work_dir

    def run(self):
        try:
            video_file_path, _subtitle, _thumbnail, _info = self.download()
            self.finished.emit(video_file_path)
        except Exception as e:
            logger.exception("下载视频失败: %s", str(e))
            self.error.emit(str(e))

    def download(self, need_subtitle: bool = True, need_thumbnail: bool = False):
        downloader = MediaDownloader(
            self.url,
            self.work_dir,
            need_subtitle=need_subtitle,
            need_thumbnail=need_thumbnail,
            on_progress=self.progress.emit,
        )
        return downloader.run()
