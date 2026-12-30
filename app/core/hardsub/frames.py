"""基于 ffmpeg 的抽帧（无 PyQt/OpenCV）：rawvideo 管道直出 numpy。

- grab_frame 单帧 / sample_frames 均匀 N 帧（区域检测）/ iter_roi_rgb 按间隔流式裁 ROI。
- 所有解码带 -noautorotate：probe 读编码宽高，避免自动转向导致竖屏画面错切。
"""

from __future__ import annotations

import os
import queue
import re
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path
from typing import Iterator, Optional

import numpy as np

from app import config as app_config
from app.core.utils.logger import setup_logger

logger = setup_logger("hardsub_frames")

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


def ffmpeg_executable() -> str:
    """优先仓库/安装目录自带的 ffmpeg，其次 PATH。"""
    candidates = [
        Path(app_config.BIN_PATH) / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return shutil.which("ffmpeg") or "ffmpeg"


@lru_cache(maxsize=32)
def _probe_cached(video_path: str, mtime_ns: int) -> Optional[tuple[int, int, float, float]]:
    from app.core.utils.video_utils import get_video_info

    info = get_video_info(video_path)
    if info is None or info.width <= 0 or info.height <= 0:
        return None
    fps = info.fps if info.fps > 0 else 25.0
    duration = info.duration_seconds if info.duration_seconds > 0 else 0.0
    return info.width, info.height, float(fps), float(duration)


def probe_dimensions(video_path: str) -> Optional[tuple[int, int, float, float]]:
    """返回 (width, height, fps, duration_seconds)；失败返回 None。"""
    try:
        mtime_ns = Path(video_path).stat().st_mtime_ns
    except OSError:
        return None
    return _probe_cached(str(Path(video_path).resolve()), mtime_ns)


def _read_exact(stream, size: int) -> Optional[bytes]:
    """从管道精确读满 size 字节（管道会分片返回）。"""
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = stream.read(remaining)
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def grab_frame(video_path: str, t_sec: float, max_width: int = 0) -> Optional[np.ndarray]:
    """取 t_sec 处单帧为 RGB ndarray (H,W,3)。max_width>0 时等比缩到该宽度。"""
    dims = probe_dimensions(video_path)
    if dims is None:
        return None
    width, height, _, _ = dims
    vf = []
    if max_width and width > max_width:
        new_w = max_width
        new_h = int(round(height * max_width / width))
        new_h -= new_h % 2
        vf.append(f"scale={new_w}:{new_h}")
        out_w, out_h = new_w, new_h
    else:
        out_w, out_h = width, height
    cmd = [
        ffmpeg_executable(),
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-noautorotate",
        "-ss",
        f"{max(0.0, t_sec):.3f}",
        "-i",
        video_path,
        "-frames:v",
        "1",
    ]
    if vf:
        cmd += ["-vf", ",".join(vf)]
    cmd += ["-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    try:
        out = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=_NO_WINDOW,
        ).stdout
    except Exception as exc:  # noqa: BLE001
        logger.warning("抽帧失败 t=%.2f: %s", t_sec, exc)
        return None
    expected = out_w * out_h * 3
    if len(out) < expected:
        return None
    return np.frombuffer(out[:expected], np.uint8).reshape(out_h, out_w, 3)


def _grab_scaled(video_path: str, t_sec: float, out_w: int, out_h: int) -> Optional[np.ndarray]:
    cmd = [
        ffmpeg_executable(),
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-noautorotate",
        "-ss",
        f"{max(0.0, t_sec):.3f}",
        "-i",
        video_path,
        "-frames:v",
        "1",
        "-vf",
        f"scale={out_w}:{out_h}",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-",
    ]
    try:
        out = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=_NO_WINDOW,
        ).stdout
    except Exception:  # noqa: BLE001
        return None
    expected = out_w * out_h * 3
    if len(out) < expected:
        return None
    return np.frombuffer(out[:expected], np.uint8).reshape(out_h, out_w, 3)


def sample_frames(
    video_path: str, count: int, max_width: int = 960
) -> list[tuple[float, np.ndarray]]:
    """均匀抽 count 帧（缩到 max_width 宽）为 RGB，用于字幕区域自动检测。"""
    dims = probe_dimensions(video_path)
    if dims is None or count <= 0:
        return []
    width, height, _, duration = dims
    out_w = min(width, max_width)
    out_h = int(round(height * out_w / width))
    out_h -= out_h % 2
    if out_h <= 0 or out_w <= 0:
        return []
    if duration <= 0:
        single = _grab_scaled(video_path, 0.0, out_w, out_h)
        return [(0.0, single)] if single is not None else []

    interval = duration / count
    timestamps = [min(max(0.0, duration - 0.05), (k + 0.5) * interval) for k in range(count)]
    workers = min(8, max(2, (os.cpu_count() or 4)))
    frames: list[tuple[float, Optional[np.ndarray]]] = [(t, None) for t in timestamps]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(_grab_scaled, video_path, t, out_w, out_h): i
            for i, t in enumerate(timestamps)
        }
        for fut in futures:
            i = futures[fut]
            try:
                frames[i] = (timestamps[i], fut.result())
            except Exception:  # noqa: BLE001
                pass
    return [(t, f) for t, f in frames if f is not None]


def iter_roi_rgb(
    video_path: str, roi: tuple[int, int, int, int], interval: float
) -> Iterator[tuple[float, np.ndarray]]:
    """按 interval 秒抽样，yield (时间秒, 裁过 ROI 的 RGB 帧 (h,w,3))。"""
    dims = probe_dimensions(video_path)
    if dims is None:
        return
    src_w, src_h, fps, _ = dims
    x, y, w, h = roi
    if x < 0 or y < 0 or w <= 0 or h <= 0 or x + w > src_w or y + h > src_h:
        logger.warning("ROI %s 超出视频尺寸 %sx%s", roi, src_w, src_h)
        return
    if interval <= 0 or fps <= 0:
        return
    step = max(1, round(fps * interval))
    out_interval = step / fps
    # 在 ffmpeg 内先裁 ROI 再通过管道输出，避免把整帧 1080p 都传进 Python。
    # showinfo 输出每帧真实 pts_time（VFR/非整数帧率下不会像 k*step/fps 那样累计漂移）。
    vf = (
        f"select=not(mod(n\\,{step})),"
        f"format=rgb24,crop={w}:{h}:{x}:{y},showinfo"
    )
    cmd = [
        ffmpeg_executable(),
        "-nostdin",
        "-hide_banner",
        "-nostats",
        "-loglevel",
        "info",
        "-noautorotate",
        "-i",
        video_path,
        "-vf",
        vf,
        "-fps_mode",
        "passthrough",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-",
    ]
    frame_bytes = w * h * 3
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=min(frame_bytes, 4 * 1024 * 1024),
            creationflags=_NO_WINDOW,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("ROI 抽帧启动失败: %s", exc)
        return
    assert proc.stdout is not None and proc.stderr is not None
    pts_queue: "queue.Queue[Optional[float]]" = queue.Queue()
    stderr_tail: list[str] = []

    def _drain_stderr() -> None:
        assert proc.stderr is not None
        try:
            for raw_line in proc.stderr:
                line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                if not line:
                    continue
                if len(stderr_tail) < 20:
                    stderr_tail.append(line)
                elif "Error" in line or "error" in line or "Invalid" in line:
                    stderr_tail.append(line)
                    if len(stderr_tail) > 40:
                        stderr_tail.pop(0)
                if "pts_time:" in line:
                    match = re.search(r"pts_time:(-?\d+(?:\.\d+)?)", line)
                    pts_queue.put(float(match.group(1)) if match else None)
        except Exception:  # noqa: BLE001
            pass

    stderr_thread = threading.Thread(
        target=_drain_stderr, name="hardsub-ffmpeg-stderr", daemon=True
    )
    stderr_thread.start()

    # 解码和 OCR 重叠：后台线程持续从 ffmpeg 管道读帧，交给有界队列；
    # 队列留出约一个 OCR 批次的预读量，双进程 OCR 时解码不会立刻被堵住。
    frame_queue: "queue.Queue[Optional[tuple[float, np.ndarray]]]" = queue.Queue(
        maxsize=16
    )
    stop_event = threading.Event()

    def _produce_frames() -> None:
        k = 0
        last_t: Optional[float] = None
        try:
            while not stop_event.is_set():
                raw = _read_exact(proc.stdout, frame_bytes)
                if raw is None:
                    break
                try:
                    pts = pts_queue.get(timeout=10.0)
                except queue.Empty:
                    pts = None
                    if k == 0:
                        detail = "\n".join(stderr_tail[-10:])
                        logger.warning(
                            "ffmpeg 未返回帧时间戳%s",
                            f"：{detail}" if detail else "",
                        )
                if pts is None:
                    pts = (
                        (last_t + out_interval)
                        if last_t is not None
                        else k * out_interval
                    )
                pts = max(0.0, float(pts))
                if last_t is not None and pts < last_t:
                    # 极少数损坏容器 PTS 回跳时保持单调，避免字幕时间轴倒退
                    pts = last_t
                last_t = pts
                frame = np.frombuffer(raw, np.uint8).reshape(h, w, 3)
                while not stop_event.is_set():
                    try:
                        frame_queue.put((pts, frame), timeout=0.2)
                        break
                    except queue.Full:
                        continue
                k += 1
        except Exception as exc:  # noqa: BLE001
            if not stop_event.is_set():
                logger.debug("抽帧后台线程结束：%s", exc)
        finally:
            while True:
                try:
                    frame_queue.put_nowait(None)
                    break
                except queue.Full:
                    try:
                        frame_queue.get_nowait()
                    except queue.Empty:
                        pass

    producer_thread = threading.Thread(
        target=_produce_frames, name="hardsub-ffmpeg-frames", daemon=True
    )
    producer_thread.start()
    try:
        while True:
            try:
                item = frame_queue.get(timeout=0.5)
            except queue.Empty:
                if not producer_thread.is_alive():
                    break
                continue
            if item is None:
                break
            yield item
    finally:
        stop_event.set()
        try:
            if proc.poll() is None:
                proc.terminate()
        except Exception:  # noqa: BLE001
            pass
        try:
            proc.stdout.close()
        except Exception:  # noqa: BLE001
            pass
        try:
            producer_thread.join(timeout=2.0)
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=2)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
        stderr_thread.join(timeout=1.0)
        try:
            proc.stderr.close()
        except Exception:  # noqa: BLE001
            pass
