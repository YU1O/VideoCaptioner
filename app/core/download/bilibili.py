"""Bilibili 匿名 API 直连下载回退。

当 yt-dlp 因缺少 buvid Cookie 或触发 412 风控无法下载 B 站视频时，
通过 web-interface/view + player/playurl 获取可直连的 MP4 地址，
并支持主 CDN 失败时切换 backup_url。
"""

from __future__ import annotations

import logging
import re
import time
from http.cookiejar import Cookie
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import parse_qs, urlparse

import requests

logger = logging.getLogger("bilibili_download")

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_BILIBILI_HOSTS = {
    "bilibili.com",
    "www.bilibili.com",
    "m.bilibili.com",
    "b23.tv",
    "www.b23.tv",
}
_VIDEO_PATH_RE = re.compile(r"/video/(BV[0-9A-Za-z]+|av\d+)", re.IGNORECASE)
_WINDOWS_RESERVED = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


class DownloadCancelled(RuntimeError):
    """用户主动取消下载（不应当作 CDN 故障继续重试）。"""


def _new_session() -> requests.Session:
    session = requests.Session()
    # B 站接口直连更稳定，避免系统代理导致 412/地区限制
    session.trust_env = False
    session.headers.update(
        {
            "User-Agent": _UA,
            "Referer": "https://www.bilibili.com/",
            "Accept": "application/json, text/plain, */*",
        }
    )
    return session


def is_bilibili_url(url: str) -> bool:
    if "://" not in url:
        url = "https://" + url
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return False
    return host in _BILIBILI_HOSTS


def _get_page(url: str) -> int:
    try:
        values = parse_qs(urlparse(url).query).get("p") or []
        if values:
            return max(1, int(values[0]))
    except Exception:
        pass
    return 1


def _resolve_video_ref(
    url: str, session: requests.Session, timeout: int = 15
) -> tuple[str, str, Optional[str], int]:
    """解析 URL（含 b23.tv 短链）为 (标准地址, BV号, av号, 页码)。"""
    resolved = url
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host in {"b23.tv", "www.b23.tv"}:
        response = session.get(url, allow_redirects=True, timeout=timeout)
        response.raise_for_status()
        resolved = response.url

    match = _VIDEO_PATH_RE.search(urlparse(resolved).path)
    if not match:
        # 某些短链可能把目标地址放在查询参数里
        match = _VIDEO_PATH_RE.search(resolved)
    if not match:
        raise RuntimeError("无法从链接中识别 B 站视频 BV/av 号")

    video_id = match.group(1)
    page = _get_page(resolved)
    if page == 1:
        page = _get_page(url)
    if video_id.lower().startswith("bv"):
        return resolved, video_id, None, page
    return resolved, "", video_id[2:], page


def fetch_bilibili_buvid(
    session: Optional[requests.Session] = None, timeout: int = 8
) -> Optional[dict[str, str]]:
    """匿名领取 buvid3/buvid4，降低请求被判定为机器人的概率。"""
    own_session = session is None
    session = session or _new_session()
    try:
        response = session.get(
            "https://api.bilibili.com/x/frontend/finger/spi", timeout=timeout
        )
        response.raise_for_status()
        data = response.json().get("data") or {}
        result = {}
        if data.get("b_3"):
            result["buvid3"] = str(data["b_3"])
        if data.get("b_4"):
            result["buvid4"] = str(data["b_4"])
        return result or None
    except Exception as exc:
        logger.debug("获取 B 站 buvid 失败: %s", exc)
        return None
    finally:
        if own_session:
            session.close()


def inject_bilibili_buvid(ydl, timeout: int = 8) -> bool:
    """把匿名 buvid Cookie 注入 yt-dlp，供首次下载 B 站视频时使用。"""
    cookiejar = getattr(ydl, "cookiejar", None)
    if cookiejar is None:
        return False
    buvid = fetch_bilibili_buvid(timeout=timeout)
    if not buvid:
        return False
    for name, value in buvid.items():
        cookiejar.set_cookie(
            Cookie(
                version=0,
                name=name,
                value=value,
                port=None,
                port_specified=False,
                domain=".bilibili.com",
                domain_specified=True,
                domain_initial_dot=True,
                path="/",
                path_specified=True,
                secure=False,
                expires=None,
                discard=True,
                comment=None,
                comment_url=None,
                rest={},
                rfc2109=False,
            )
        )
    return True


def fetch_video_info(
    url: str,
    session: Optional[requests.Session] = None,
    timeout: int = 15,
) -> dict:
    """获取 B 站视频基础信息（标题、cid、分 P 等）。"""
    own_session = session is None
    session = session or _new_session()
    try:
        resolved, bvid, aid, page = _resolve_video_ref(url, session, timeout)
        params = {"bvid": bvid} if bvid else {"aid": aid}
        response = session.get(
            "https://api.bilibili.com/x/web-interface/view",
            params=params,
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("code") != 0:
            raise RuntimeError(
                f"B 站 view 接口错误: {payload.get('message') or payload.get('code')}"
            )
        data = payload.get("data") or {}
        pages = data.get("pages") or []
        page_index = page - 1
        if page_index < 0 or page_index >= len(pages):
            page_index = 0
        page_info = pages[page_index] if pages else {}
        cid = page_info.get("cid") or data.get("cid")
        if not cid:
            raise RuntimeError("B 站 view 接口未返回 cid")
        return {
            "title": data.get("title") or "bilibili",
            "bvid": data.get("bvid") or bvid,
            "aid": data.get("aid") or aid,
            "cid": cid,
            "page": page_index + 1,
            "page_count": len(pages) or 1,
            "duration": page_info.get("duration") or data.get("duration") or 0,
            "resolved_url": resolved,
        }
    finally:
        if own_session:
            session.close()


def fetch_play_info(
    info: dict,
    session: Optional[requests.Session] = None,
    timeout: int = 15,
) -> dict:
    """获取单 P 视频的 MP4 直链及备用 CDN 列表。"""
    own_session = session is None
    session = session or _new_session()
    try:
        params = {
            "bvid": info.get("bvid") or "",
            "cid": info["cid"],
            "qn": 80,
            "fnval": 1,
            "fnver": 0,
            "fourk": 0,
            "platform": "html5",
            "high_quality": 1,
        }
        if not params["bvid"] and info.get("aid"):
            params["aid"] = info["aid"]
        response = session.get(
            "https://api.bilibili.com/x/player/playurl",
            params=params,
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("code") != 0:
            raise RuntimeError(
                f"B 站 playurl 接口错误: {payload.get('message') or payload.get('code')}"
            )
        data = payload.get("data") or {}
        durl = data.get("durl") or []
        if not durl:
            raise RuntimeError("B 站 playurl 接口未返回可直连的 MP4 地址")
        primary = durl[0]
        urls = []
        if primary.get("url"):
            urls.append(primary["url"])
        urls.extend(url for url in (primary.get("backup_url") or []) if url)
        if not urls:
            raise RuntimeError("B 站 playurl 返回的直链为空")
        return {"urls": urls, "size": primary.get("size"), "format": primary.get("format")}
    finally:
        if own_session:
            session.close()


def sanitize_filename(name: str, replacement: str = "_") -> str:
    forbidden = r'<>:"/\\|?*'
    value = re.sub(f"[{re.escape(forbidden)}]", replacement, name or "")
    value = re.sub(r"[\0-\31]", "", value).rstrip(" .")
    if not value:
        value = "MyVideo"
    head, dot, rest = value.partition(".")
    if head.rstrip(" ").upper() in _WINDOWS_RESERVED:
        head = f"{head}_"
        value = f"{head}{dot}{rest}"
    if len(value) > 160:
        value = value[:160].rstrip(" .")
    if not value:
        value = "MyVideo"
    return value


def _format_speed(bytes_per_sec: float) -> str:
    if bytes_per_sec >= 1024 * 1024:
        return f"{bytes_per_sec / 1024 / 1024:.2f} MB/s"
    if bytes_per_sec >= 1024:
        return f"{bytes_per_sec / 1024:.1f} KB/s"
    return f"{bytes_per_sec:.0f} B/s"


def _stream_to_file(
    url: str,
    dest: Path,
    session: requests.Session,
    *,
    on_progress: Optional[Callable[[int, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    timeout: int = 60,
) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    headers = {
        "User-Agent": _UA,
        "Referer": "https://www.bilibili.com/",
        "Range": "bytes=0-",
    }
    try:
        with session.get(url, headers=headers, stream=True, timeout=timeout) as resp:
            resp.raise_for_status()
            total = int(resp.headers.get("content-length") or 0)
            downloaded = 0
            start_time = time.time()
            last_emit = 0.0
            with open(part, "wb") as f:
                for chunk in resp.iter_content(chunk_size=1024 * 1024):
                    if cancel_check and cancel_check():
                        raise DownloadCancelled("下载已取消")
                    if not chunk:
                        continue
                    f.write(chunk)
                    downloaded += len(chunk)
                    now = time.time()
                    if on_progress and (
                        now - last_emit >= 0.25 or downloaded == total
                    ):
                        last_emit = now
                        percent = (
                            min(100, int(downloaded / total * 100))
                            if total > 0
                            else 0
                        )
                        elapsed = max(now - start_time, 0.001)
                        speed = _format_speed(downloaded / elapsed)
                        on_progress(
                            percent,
                            f"下载进度: {percent}%  速度: {speed}",
                        )
        if not part.exists() or part.stat().st_size == 0:
            raise RuntimeError("下载结果为空文件")
        part.replace(dest)
        if on_progress:
            on_progress(100, "下载完成")
        return dest
    except Exception:
        part.unlink(missing_ok=True)
        raise


def download_bilibili_via_api(
    url: str,
    target_dir: str,
    *,
    filename: Optional[str] = None,
    on_progress: Optional[Callable[[int, str], None]] = None,
    cancel_check: Optional[Callable[[], bool]] = None,
    timeout: int = 15,
    session: Optional[requests.Session] = None,
    info: Optional[dict] = None,
) -> str:
    """通过 B 站 API 回退下载视频，返回最终视频路径。"""
    own_session = session is None
    session = session or _new_session()
    try:
        info = info or fetch_video_info(url, session=session, timeout=timeout)
        play_info = fetch_play_info(info, session=session, timeout=timeout)
        dest_name = filename or f"{sanitize_filename(info.get('title') or 'video')}.mp4"
        if not dest_name.lower().endswith(".mp4"):
            dest_name += ".mp4"
        dest = Path(target_dir) / dest_name
        errors = []
        for index, candidate in enumerate(play_info["urls"]):
            if cancel_check and cancel_check():
                raise DownloadCancelled("下载已取消")
            try:
                logger.info(
                    "B 站 API 回退下载（线路 %d/%d）: %s",
                    index + 1,
                    len(play_info["urls"]),
                    info.get("title"),
                )
                return str(
                    _stream_to_file(
                        candidate,
                        dest,
                        session,
                        on_progress=on_progress,
                        cancel_check=cancel_check,
                        timeout=max(60, timeout),
                    )
                )
            except DownloadCancelled:
                raise
            except Exception as exc:
                errors.append(str(exc))
                logger.warning("B 站线路 %d 下载失败: %s", index + 1, exc)
        raise RuntimeError("B 站所有 CDN 线路均下载失败: " + " | ".join(errors))
    finally:
        if own_session:
            session.close()
