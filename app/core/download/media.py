"""yt-dlp 在线视频下载引擎（不依赖 Qt）。

界面线程（app/thread/video_download_thread.py）与 CLI download 命令共用本引擎：
站点专属回退（TED HLS、YouTube android 播放端）、浏览器登录态兜底、按站代理、
B 站 buvid 与 API 回退、同语言字幕解析都集中在这里。

返回四元组 ``(视频路径, 字幕路径, 缩略图路径, 视频信息)``，保持原有界面与 CLI 契约。
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

import requests
import yt_dlp

from app.core.download import net
from app.core.download.bilibili import (
    download_bilibili_via_api,
    fetch_video_info,
    is_bilibili_url,
)
from app.core.utils.logger import setup_logger

logger = setup_logger("media_download")

_WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

# 默认优先 mp4 直链；个别站点（TED）403 时退回 HLS 流
_DEFAULT_FORMAT = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best"
_HLS_FORMAT = (
    "bestvideo[protocol^=m3u8]+bestaudio[protocol^=m3u8]/"
    "best[protocol^=m3u8]/best"
)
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

ProgressCallback = Callable[[int, str], None]
CancelCheck = Callable[[], None]


def sanitize_filename(name: str, replacement: str = "_") -> str:
    """清理文件名：非法字符、控制符、结尾空格点、超长与 Windows 保留名。"""
    sanitized = re.sub(r'[<>:"/\\|?*]', replacement, name)
    sanitized = re.sub(r"[\x00-\x1f]", "", sanitized).rstrip(" .")
    if len(sanitized) > 255:
        base, ext = os.path.splitext(sanitized)
        sanitized = base[: 255 - len(ext)] + ext
    head, dot, rest = sanitized.partition(".")
    if head.rstrip(" ").upper() in _WINDOWS_RESERVED:
        # Windows 保留名对任意扩展名都生效（CON.mp4 也打不开），把下划线加在扩展名前
        sanitized = f"{head}_{dot}{rest}"
    return sanitized or "default_filename"


def is_bilibili_fallback_error(exc: BaseException) -> bool:
    """判断异常链里是否包含适合走 B 站 API 回退的风控错误（412/403）。"""
    cur: Optional[BaseException] = exc
    while cur is not None:
        text = str(cur).lower()
        if (
            re.search(r"\b412\b", text)
            or re.search(r"\b403\b", text)
            or "precondition failed" in text
            or "风控" in text
        ):
            return True
        cur = cur.__cause__
    return False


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


class MediaDownloader:
    """把一个 http(s) 链接下载到 target_dir 下的标题子目录，连同可用字幕/缩略图。"""

    def __init__(
        self,
        url: str,
        target_dir: str,
        *,
        need_subtitle: bool = True,
        need_thumbnail: bool = False,
        on_progress: Optional[ProgressCallback] = None,
        cancel_check: Optional[CancelCheck] = None,
    ):
        if not target_dir:
            raise ValueError("target_dir is required")
        self.url = url
        self.target_dir = target_dir
        self.need_subtitle = need_subtitle
        self.need_thumbnail = need_thumbnail
        self._on_progress = on_progress or (lambda _v, _m: None)
        self._cancel_check = cancel_check or (lambda: None)

    def run(self) -> tuple[Optional[str], Optional[str], Optional[str], dict]:
        """执行下载；登录态失效时按浏览器 cookies 兜底，B 站风控时走 API 回退。"""
        try:
            result, _used_browser = net.run_with_browser_cookie_fallback(
                self.url,
                self._download_any,
                on_attempt=lambda title: self._on_progress(
                    0, f"读取 {title} 登录态重试"
                ),
                cancel_check=self._cancel_check,
            )
            return result
        except Exception as exc:
            self._cancel_check()
            if is_bilibili_url(self.url) and is_bilibili_fallback_error(exc):
                logger.warning(
                    "yt-dlp 下载 B 站视频触发限制(%s)，改用 B 站 API 回退", exc
                )
                try:
                    return self._download_bilibili_fallback()
                except Exception as fallback_exc:
                    # 取消时保留取消异常本身，不被包装成“备用接口下载失败”
                    self._cancel_check()
                    raise RuntimeError(
                        f"B 站备用接口下载失败：{fallback_exc}"
                    ) from fallback_exc
            raise

    # ----- 站点专属回退 -----

    def _download_any(
        self, cookies_browser: Optional[str] = None
    ) -> tuple[Optional[str], Optional[str], Optional[str], dict]:
        """一次完整下载尝试，内含 TED HLS 与 YouTube 播放端回退。"""
        try:
            return self._download(_DEFAULT_FORMAT, cookies_browser)
        except Exception as exc:
            self._cancel_check()
            message = net.strip_ansi(str(exc))
            if "ted.com" in self.url.lower() and "http error 403" in message.lower():
                logger.warning("TED mp4 直链失败，改用 HLS 流重试: %s", exc)
                return self._download(_HLS_FORMAT, cookies_browser)
            if "youtu" in self.url.lower() and "http error 403" in message.lower():
                logger.warning("YouTube 403 节流，改用 android 播放端重试")
                self._on_progress(0, "切换播放端重试")
                return self._download(
                    _DEFAULT_FORMAT,
                    cookies_browser,
                    player_client=("android", "web_safari"),
                )
            raise

    # ----- yt-dlp -----

    def _progress_hook(self, data: dict):
        self._cancel_check()
        if data.get("status") != "downloading":
            return
        clean_percent = (
            net.strip_ansi(data.get("_percent_str", "0")).replace("%", "").strip()
        )
        clean_speed = net.strip_ansi(data.get("_speed_str", "")) or "--"
        try:
            value = int(float(clean_percent))
        except ValueError:
            value = 0
        self._on_progress(
            value, f"下载进度: {clean_percent}%  速度: {clean_speed}"
        )

    def _postprocessor_hook(self, data: dict):
        """合并音视频等后处理阶段给出提示，避免看起来卡在 100%。"""
        if data.get("status") == "started":
            name = data.get("postprocessor") or ""
            if "Merger" in name or "FFmpeg" in name:
                self._on_progress(100, "正在合并音视频...")

    def _build_ydl_opts(
        self,
        video_format: str,
        cookies_browser: Optional[str],
        player_client: Optional[tuple[str, ...]],
        proxy: Optional[str],
    ) -> dict:
        opts = {
            "outtmpl": {
                "default": "%(title).200s.%(ext)s",
                "subtitle": "【下载字幕】.%(ext)s",
                "thumbnail": "thumbnail",
            },
            "format": video_format,
            "progress_hooks": [self._progress_hook],
            "postprocessor_hooks": [self._postprocessor_hook],
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "noplaylist": True,
            "socket_timeout": 30,
            "retries": 5,
            "fragment_retries": 5,
            "writesubtitles": self.need_subtitle,
            "writeautomaticsub": self.need_subtitle,
            "writethumbnail": self.need_thumbnail,
            "thumbnail_format": "jpg",
        }
        if player_client is not None:
            opts["extractor_args"] = {
                "youtube": {"player_client": list(player_client)}
            }
        if proxy:
            logger.info("使用代理: %s", proxy)
            opts["proxy"] = proxy
        elif proxy == "":
            opts["proxy"] = ""
        if cookies_browser is not None:
            opts["cookiesfrombrowser"] = (cookies_browser,)
        elif net.cookies_file().exists():
            logger.info("使用 cookies: %s", net.cookies_file())
            opts["cookiefile"] = str(net.cookies_file())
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
        proxy: Optional[str],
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
                with requests.Session() as session:
                    if proxy:
                        session.proxies.update({"http": proxy, "https": proxy})
                    elif proxy == "":
                        session.trust_env = False
                    response = session.get(link, timeout=30)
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

        return str(subtitle_file) if subtitle_file else None

    def _download(
        self,
        video_format: str,
        cookies_browser: Optional[str] = None,
        player_client: Optional[tuple[str, ...]] = None,
    ) -> tuple[Optional[str], Optional[str], Optional[str], dict]:
        proxy = net.proxy_for_url(self.url)
        opts = self._build_ydl_opts(
            video_format, cookies_browser, player_client, proxy
        )
        with yt_dlp.YoutubeDL(opts) as ydl:
            if is_bilibili_url(self.url):
                try:
                    net.inject_bilibili_buvid(ydl)
                except Exception as exc:
                    logger.debug("注入 B 站 buvid 失败: %s", exc)
            self._on_progress(0, "解析视频信息")
            info_dict = ydl.extract_info(self.url, download=False)
            self._cancel_check()
            if not info_dict:
                raise RuntimeError("yt-dlp 未返回视频信息")
            if info_dict.get("_type") == "playlist":
                entries = [e for e in info_dict.get("entries") or [] if e]
                if not entries:
                    raise RuntimeError("链接里没有可下载的视频。")
                info_dict = entries[0]
            if info_dict.get("is_live"):
                raise RuntimeError("暂不支持下载直播，请等视频生成回放后再试。")

            video_title = sanitize_filename(info_dict.get("title") or "MyVideo")
            video_work_dir = Path(self.target_dir) / video_title
            video_work_dir.mkdir(parents=True, exist_ok=True)
            subtitle_language = info_dict.get("language", None)
            if subtitle_language:
                subtitle_language = subtitle_language.lower().split("-")[0]

            ydl.params.update(
                {
                    "paths": {
                        "home": str(video_work_dir),
                        "subtitle": str(video_work_dir / "subtitle"),
                        "thumbnail": str(video_work_dir),
                    }
                }
            )
            ydl.process_info(info_dict)
            self._cancel_check()

            video_file_path = self._resolve_video_path(
                video_work_dir, info_dict, ydl
            )
            if not video_file_path:
                raise RuntimeError("下载完成但未找到视频文件，请检查输出目录")
            subtitle_file_path = (
                self._resolve_subtitle_path(
                    video_work_dir, info_dict, subtitle_language, proxy
                )
                if self.need_subtitle
                else None
            )
            thumbnail_file_path = None
            if self.need_thumbnail:
                for file in video_work_dir.glob("thumbnail*"):
                    if file.is_file():
                        thumbnail_file_path = str(file)
                        break

            logger.info("视频下载完成: %s", video_file_path)
            logger.info("字幕文件路径: %s", subtitle_file_path)
            return (
                video_file_path,
                subtitle_file_path,
                thumbnail_file_path,
                info_dict,
            )

    # ----- B 站 API 回退 -----

    def _download_bilibili_fallback(self):
        self._on_progress(0, "检测到 B 站下载限制，正在切换备用接口...")
        info = fetch_video_info(self.url)
        safe_title = sanitize_filename(info.get("title") or "MyVideo")
        video_work_dir = Path(self.target_dir) / safe_title
        video_work_dir.mkdir(parents=True, exist_ok=True)
        filename = f"{sanitize_filename(safe_title)[:160]}.mp4"

        def cancel_requested() -> bool:
            try:
                self._cancel_check()
            except Exception:
                return True
            return False

        video_file_path = download_bilibili_via_api(
            self.url,
            str(video_work_dir),
            filename=filename,
            on_progress=self._on_progress,
            cancel_check=cancel_requested,
            info=info,
        )
        logger.info("B 站备用接口下载完成: %s", video_file_path)
        return video_file_path, None, None, info
