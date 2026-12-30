import os
import re
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import requests
import yt_dlp
from PyQt5.QtCore import QThread, pyqtSignal

from app.config import APPDATA_PATH
from app.core.download.bilibili import (
    download_bilibili_via_api,
    fetch_video_info,
    inject_bilibili_buvid,
    is_bilibili_url,
)
from app.core.utils.logger import setup_logger

logger = setup_logger("video_download_thread")

_SUBTITLE_EXTS = {".srt", ".ass", ".vtt"}
_VIDEO_EXTS = {
    ".mp4",
    ".mkv",
    ".webm",
    ".mov",
    ".flv",
    ".avi",
    ".m4v",
    ".ts",
}


def is_bilibili_fallback_error(exc: Exception) -> bool:
    """判断 yt-dlp 的 B 站失败是否适合走 API 回退（412/403/风控）。"""
    text = str(exc).lower()
    return bool(
        re.search(r"\b412\b", text)
        or re.search(r"\b403\b", text)
        or "precondition failed" in text
        or "风控" in text
    )


def get_subtitle_download_link(
    info_dict: dict, language: Optional[str]
) -> Optional[str]:
    """从 yt-dlp 信息中按语言优先级取一个字幕直链。"""
    if not language:
        return None
    lang = language.lower()
    for key in ("subtitles", "automatic_captions"):
        tracks = info_dict.get(key) or {}
        if not isinstance(tracks, dict):
            continue
        keys = list(tracks.keys())
        ordered = [k for k in keys if k.lower() == lang] + [
            k for k in keys if k.lower().startswith(lang) and k.lower() != lang
        ]
        for track_lang in ordered:
            entries = tracks.get(track_lang) or []
            for entry in reversed(entries):
                if isinstance(entry, dict) and entry.get("url"):
                    return entry["url"]
    return None


def find_downloaded_subtitle(
    video_work_dir: Path, language: Optional[str] = None
) -> Optional[Path]:
    """查找 yt-dlp 下载的有效字幕文件，忽略 .danmaku.xml 等非字幕 sidecar。"""
    if not video_work_dir.exists():
        return None
    files = [
        p
        for p in video_work_dir.rglob("*")
        if p.is_file()
        and p.name.startswith("【下载字幕】")
        and p.suffix.lower() in _SUBTITLE_EXTS
    ]
    if not files:
        return None
    if language:
        lang = language.lower()
        matching = [p for p in files if lang in p.name.lower()]
        if matching:
            return max(matching, key=lambda p: p.stat().st_mtime)
    return max(files, key=lambda p: p.stat().st_mtime)


class VideoDownloadThread(QThread):
    """视频下载线程类"""

    finished = pyqtSignal(
        str
    )  # 发送下载完成的信号(视频路径, 字幕路径, 缩略图路径, 视频信息)
    progress = pyqtSignal(int, str)  # 发送下载进度的信号
    error = pyqtSignal(str)  # 发送错误信息的信号

    def __init__(self, url: str, work_dir: str):
        super().__init__()
        self.url = url
        self.work_dir = work_dir

    def run(self):
        try:
            video_file_path, subtitle_file_path, thumbnail_file_path, info_dict = (
                self.download()
            )
            self.finished.emit(video_file_path)
        except Exception as e:
            logger.exception("下载视频失败: %s", str(e))
            self.error.emit(str(e))

    def progress_hook(self, d):
        """下载进度回调函数"""
        if d["status"] == "downloading":
            percent = d["_percent_str"]
            speed = d["_speed_str"]

            # 提取百分比和速度的纯文本
            clean_percent = (
                percent.replace("\x1b[0;94m", "")
                .replace("\x1b[0m", "")
                .strip()
                .replace("%", "")
            )
            clean_speed = speed.replace("\x1b[0;32m", "").replace("\x1b[0m", "").strip()

            self.progress.emit(
                int(float(clean_percent)),
                f"下载进度: {clean_percent}%  速度: {clean_speed}",
            )

    def postprocessor_hook(self, d):
        """合并音视频等后处理阶段给出提示，避免看起来卡在 100%。"""
        if d.get("status") == "started":
            name = d.get("postprocessor") or ""
            if "Merger" in name or "FFmpeg" in name:
                self.progress.emit(100, "正在合并音视频...")

    def sanitize_filename(self, name: str, replacement: str = "_") -> str:
        """清理文件名中不允许的字符"""
        # 定义不允许的字符
        forbidden_chars = r'<>:"/\\|?*'

        # 替换不允许的字符
        sanitized = re.sub(f"[{re.escape(forbidden_chars)}]", replacement, name)

        # 移除控制字符
        sanitized = re.sub(r"[\0-\31]", "", sanitized)

        # 去除文件名末尾的空格和点
        sanitized = sanitized.rstrip(" .")

        # 限制文件名长度
        max_length = 255
        if len(sanitized) > max_length:
            base, ext = os.path.splitext(sanitized)
            base_max_length = max_length - len(ext)
            sanitized = base[:base_max_length] + ext

        # 处理Windows保留名称
        windows_reserved_names = {
            "CON",
            "PRN",
            "AUX",
            "NUL",
            "COM1",
            "COM2",
            "COM3",
            "COM4",
            "COM5",
            "COM6",
            "COM7",
            "COM8",
            "COM9",
            "LPT1",
            "LPT2",
            "LPT3",
            "LPT4",
            "LPT5",
            "LPT6",
            "LPT7",
            "LPT8",
            "LPT9",
        }
        name_without_ext = os.path.splitext(sanitized)[0].upper()
        if name_without_ext in windows_reserved_names:
            sanitized = f"{sanitized}_"

        # 如果文件名为空，返回默认名称
        if not sanitized:
            sanitized = "default_filename"

        return sanitized

    def _build_ydl_opts(
        self, need_subtitle: bool, need_thumbnail: bool
    ) -> dict:
        opts = {
            "outtmpl": {
                "default": "%(title).200s.%(ext)s",  # 限制文件名最长200个字符
                "subtitle": "【下载字幕】.%(ext)s",
                "thumbnail": "thumbnail",
            },
            "format": "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",  # 优先下载mp4格式
            "progress_hooks": [self.progress_hook],  # 下载进度钩子
            "postprocessor_hooks": [self.postprocessor_hook],
            "quiet": True,  # 禁用日志输出
            "no_warnings": True,  # 禁用警告信息
            "noprogress": True,
            "noplaylist": True,
            "socket_timeout": 30,
            "retries": 5,
            "fragment_retries": 5,
            "writesubtitles": need_subtitle,  # 下载人工字幕
            "writeautomaticsub": need_subtitle,  # 下载自动生成的字幕
            "writethumbnail": need_thumbnail,  # 下载缩略图
            "thumbnail_format": "jpg",  # 指定缩略图的格式
        }
        cookiefile_path = APPDATA_PATH / "cookies.txt"
        if cookiefile_path.exists():
            logger.info(f"使用cookiefile: {cookiefile_path}")
            opts["cookiefile"] = str(cookiefile_path)
        return opts

    def _resolve_video_path(
        self, video_work_dir: Path, info_dict: dict, ydl
    ) -> Optional[str]:
        prepared = Path(ydl.prepare_filename(info_dict))
        if prepared.exists():
            return str(prepared)
        candidates = [
            p
            for p in video_work_dir.rglob("*")
            if p.is_file()
            and p.suffix.lower() in _VIDEO_EXTS
            and not p.name.endswith(".part")
        ]
        if candidates:
            return str(max(candidates, key=lambda p: p.stat().st_size))
        return None

    def _resolve_subtitle_path(
        self,
        video_work_dir: Path,
        info_dict: dict,
        language: Optional[str],
    ) -> Optional[str]:
        subtitle_file = find_downloaded_subtitle(video_work_dir, language)
        if not language:
            return str(subtitle_file) if subtitle_file else None
        if subtitle_file and language in subtitle_file.name.lower():
            return str(subtitle_file)

        link = get_subtitle_download_link(info_dict, language)
        if link:
            ext = Path(urlparse(link).path).suffix.lower()
            if ext not in _SUBTITLE_EXTS:
                ext = ".vtt"
            try:
                response = requests.get(link, timeout=30)
                response.raise_for_status()
                text = response.text
                if text.strip():
                    if subtitle_file:
                        subtitle_file.unlink(missing_ok=True)
                    out = (
                        video_work_dir
                        / "subtitle"
                        / f"【下载字幕】{language}{ext}"
                    )
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_text(text, encoding="utf-8")
                    return str(out)
            except Exception as exc:
                logger.warning("字幕直链重下失败，保留已下载字幕: %s", exc)

        # 没有匹配字幕且无法重下时，至少保留已有字幕文件供后续识别
        return str(subtitle_file) if subtitle_file else None

    def _download_ytdlp_once(
        self,
        need_subtitle: bool,
        need_thumbnail: bool,
        extra_opts: Optional[dict] = None,
    ):
        initial_ydl_opts = self._build_ydl_opts(need_subtitle, need_thumbnail)
        if extra_opts:
            initial_ydl_opts.update(extra_opts)

        with yt_dlp.YoutubeDL(initial_ydl_opts) as ydl:
            if is_bilibili_url(self.url):
                try:
                    if inject_bilibili_buvid(ydl):
                        logger.info("已为 B 站下载注入匿名 buvid Cookie")
                except Exception as exc:
                    logger.debug("注入 B 站 buvid 失败: %s", exc)

            # 提取视频信息（不下载）
            info_dict = ydl.extract_info(self.url, download=False)
            if not info_dict:
                raise RuntimeError("yt-dlp 未返回视频信息")

            # 设置动态下载文件夹为视频标题
            video_title = self.sanitize_filename(info_dict.get("title", "MyVideo"))
            video_work_dir = Path(self.work_dir) / self.sanitize_filename(video_title)
            subtitle_language = info_dict.get("language", None)
            if subtitle_language:
                subtitle_language = subtitle_language.lower().split("-")[0]

            # 设置 yt-dlp 下载选项
            ydl_opts = {
                "paths": {
                    "home": str(video_work_dir),
                    "subtitle": str(video_work_dir / "subtitle"),
                    "thumbnail": str(video_work_dir),
                },
            }
            ydl.params.update(ydl_opts)

            # 使用 process_info 进行下载
            ydl.process_info(info_dict)

            video_file_path = self._resolve_video_path(
                video_work_dir, info_dict, ydl
            )
            subtitle_file_path = self._resolve_subtitle_path(
                video_work_dir, info_dict, subtitle_language
            )

            thumbnail_file_path = None
            if video_work_dir.exists():
                for file in video_work_dir.glob("thumbnail*"):
                    if file.is_file():
                        thumbnail_file_path = str(file)
                        break

            logger.info(f"视频下载完成: {video_file_path}")
            logger.info(f"字幕文件路径: {subtitle_file_path}")
            return (
                video_file_path,
                subtitle_file_path,
                thumbnail_file_path,
                info_dict,
            )

    def _download_ytdlp(
        self, need_subtitle: bool, need_thumbnail: bool
    ):
        attempts: list[dict] = [{}]
        lower_url = self.url.lower()
        if "youtube.com" in lower_url or "youtu.be" in lower_url:
            attempts.append(
                {
                    "extractor_args": {
                        "youtube": {"player_client": ["android", "web_safari"]}
                    }
                }
            )
        if "ted.com" in lower_url:
            attempts.append({"format": "bestvideo*+bestaudio/best"})

        last_exc: Optional[Exception] = None
        for idx, extra in enumerate(attempts):
            try:
                return self._download_ytdlp_once(
                    need_subtitle, need_thumbnail, extra
                )
            except Exception as exc:
                last_exc = exc
                text = str(exc).lower()
                retryable = ("403" in text or "412" in text) and idx + 1 < len(
                    attempts
                )
                if retryable:
                    logger.warning(
                        "yt-dlp 第 %d 次尝试失败，切换兼容参数重试: %s",
                        idx + 1,
                        exc,
                    )
                    continue
                raise
        if last_exc:
            raise last_exc

    def _download_bilibili_fallback(self):
        self.progress.emit(0, "检测到 B 站下载限制，正在切换备用接口...")
        info = fetch_video_info(self.url)
        safe_title = self.sanitize_filename(info.get("title") or "MyVideo")
        video_work_dir = Path(self.work_dir) / safe_title
        video_work_dir.mkdir(parents=True, exist_ok=True)
        filename = f"{self.sanitize_filename(safe_title)[:160]}.mp4"

        def on_progress(percent: int, message: str):
            self.progress.emit(int(percent), message)

        video_file_path = download_bilibili_via_api(
            self.url,
            str(video_work_dir),
            filename=filename,
            on_progress=on_progress,
            info=info,
        )
        logger.info("B 站备用接口下载完成: %s", video_file_path)
        return video_file_path, None, None, info

    def download(self, need_subtitle: bool = True, need_thumbnail: bool = False):
        """下载视频"""
        logger.info("开始下载视频: %s", self.url)

        try:
            return self._download_ytdlp(need_subtitle, need_thumbnail)
        except Exception as exc:
            if is_bilibili_url(self.url) and is_bilibili_fallback_error(exc):
                logger.warning(
                    "yt-dlp 下载 B 站视频触发限制(%s)，改用 B 站 API 回退", exc
                )
                try:
                    return self._download_bilibili_fallback()
                except Exception as fallback_exc:
                    raise RuntimeError(
                        f"B 站备用接口下载失败：{fallback_exc}"
                    ) from fallback_exc
            raise
