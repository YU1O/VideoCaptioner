"""Rounded background subtitle renderer"""

import os
import re
import subprocess
import tempfile
from collections import deque
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Callable, List, Optional, Tuple

from PIL import Image, ImageDraw

from app.core.entities import SubtitleLayoutEnum
from app.core.utils.logger import setup_logger

from .font_utils import FontType, get_font
from .preview_cache import preview_path
from .preview_cache import prune as prune_preview_cache
from .styles import RoundedBgStyle
from .text_utils import hex_to_rgba, wrap_text

if TYPE_CHECKING:
    from app.core.bk_asr.asr_data import ASRData

logger = setup_logger("subtitle.rounded")

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_TIME_RE = re.compile(r"time=(\d{2}):(\d{2}):(\d{2}\.\d{2})")


def _get_video_info(video_path: str) -> Tuple[int, int, float]:
    """获取视频分辨率和时长"""
    result = subprocess.run(
        ["ffmpeg", "-i", video_path],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_NO_WINDOW,
    )

    # 解析分辨率
    width, height = 0, 0
    if match := re.search(r"Stream.*Video:.* (\d{2,5})x(\d{2,5})", result.stderr):
        width, height = int(match.group(1)), int(match.group(2))
    else:
        raise ValueError(f"Cannot get video resolution: {video_path}")

    # 解析时长
    duration = 0.0
    if match := re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", result.stderr):
        h, m, s = match.groups()
        duration = int(h) * 3600 + int(m) * 60 + float(s)

    return width, height, duration


def render_text_block(
    draw: ImageDraw.ImageDraw,
    texts: List[str],
    font: FontType,
    usable_left: int,
    usable_right: int,
    top_y: float,
    style: RoundedBgStyle,
) -> float:
    """
    渲染多行文本块（共享圆角背景）

    Args:
        draw: PIL ImageDraw 对象
        texts: 文本行列表
        font: 字体对象
        usable_left: 可用区域左边界
        usable_right: 可用区域右边界
        top_y: 顶部 y 坐标
        style: 样式配置

    Returns:
        背景框高度
    """
    if not texts:
        return 0

    bg_color = hex_to_rgba(style.bg_color)
    text_color = hex_to_rgba(style.text_color)

    # 计算All行的尺寸和垂直偏移
    line_sizes = []
    line_offsets = []
    for text in texts:
        bbox = font.getbbox(text)
        text_width = bbox[2] - bbox[0]
        # 如果有字符间距，需要加上额外的宽度
        if style.letter_spacing > 0 and len(text) > 1:
            text_width += style.letter_spacing * (len(text) - 1)
        line_sizes.append((text_width, bbox[3] - bbox[1]))
        line_offsets.append(bbox[1])  # 记录垂直偏移，用于居中对齐

    max_width = max(w for w, h in line_sizes)
    # 行高用固定模板串，与 calc_block_height 的块高估算取同一值——
    # 按各行自身 bbox 取高会随内容（有无下伸部）抖动，背景框和文字错位
    template_bbox = font.getbbox("测试Ag")
    line_height = template_bbox[3] - template_bbox[1]
    total_height = line_height * len(texts) + style.line_spacing * (len(texts) - 1)

    # 绘制共享背景（按 align 在可用区域内对齐）
    bg_width = max_width + style.padding_h * 2
    bg_height = total_height + style.padding_v * 2
    if style.align == "left":
        bg_left = usable_left
    elif style.align == "right":
        bg_left = usable_right - bg_width
    else:
        bg_left = usable_left + (usable_right - usable_left - bg_width) // 2
    bg_top = top_y

    draw.rounded_rectangle(
        [bg_left, bg_top, bg_left + bg_width, bg_top + bg_height],
        radius=style.corner_radius,
        fill=bg_color,
    )

    # 绘制文本（补偿字体垂直偏移）
    y = bg_top + style.padding_v
    for i, text in enumerate(texts):
        w, h = line_sizes[i]
        if style.align == "left":
            x = bg_left + style.padding_h
        elif style.align == "right":
            x = bg_left + bg_width - style.padding_h - w
        else:
            x = bg_left + (bg_width - w) // 2
        y_offset = line_offsets[i]
        text_y = y - y_offset  # 补偿垂直偏移，使文本视觉居中

        # 如果有字符间距，逐字符绘制
        if style.letter_spacing > 0 and len(text) > 1:
            current_x = x
            for char in text:
                draw.text((current_x, text_y), char, font=font, fill=text_color)
                char_width = font.getbbox(char)[2] - font.getbbox(char)[0]
                current_x += char_width + style.letter_spacing
        else:
            # 无字符间距，一次性绘制（性能更好）
            draw.text((x, text_y), text, font=font, fill=text_color)

        y += line_height + style.line_spacing

    return bg_height


def render_subtitle_image(
    primary_text: str,
    secondary_text: str,
    width: int,
    height: int,
    style: RoundedBgStyle,
) -> Image.Image:
    """
    渲染单帧字幕图像（透明背景）

    Args:
        primary_text: 主字幕文本
        secondary_text: 副字幕文本
        width: 图像宽度
        height: 图像高度
        style: 样式配置

    Returns:
        PIL Image 对象（RGBA 格式）
    """
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    font = get_font(style.font_size, style.font_name)

    max_pct = style.max_width if 0 < style.max_width <= 100 else 90
    usable_width = int(width * max_pct / 100)
    usable_left = (width - usable_width) // 2
    usable_right = usable_left + usable_width
    # 背景框宽度 = 文本宽度 + 左右 padding，必须一起限制在可用宽度内
    text_max_w = max(1, usable_width - style.padding_h * 2)

    # 换行处理（按最大宽度和字符间距精确测量）
    primary_lines = (
        wrap_text(primary_text, font, text_max_w, spacing=style.letter_spacing)
        if primary_text
        else []
    )
    secondary_lines = (
        wrap_text(secondary_text, font, text_max_w, spacing=style.letter_spacing)
        if secondary_text
        else []
    )

    # 计算总高度
    def calc_block_height(lines: List[str]) -> float:
        if not lines:
            return 0
        bbox = font.getbbox("测试Ag")
        line_h = bbox[3] - bbox[1]
        return line_h * len(lines) + style.line_spacing * (len(lines) - 1) + style.padding_v * 2

    primary_height = calc_block_height(primary_lines)
    secondary_height = calc_block_height(secondary_lines)
    gap = style.line_spacing if primary_lines and secondary_lines else 0
    total_height = primary_height + gap + secondary_height

    # 从底部计算起始位置
    bottom_y = height - style.margin_bottom
    start_y = bottom_y - total_height

    # 渲染文本块
    current_y = start_y
    if primary_lines:
        h = render_text_block(
            draw,
            primary_lines,
            font,
            usable_left,
            usable_right,
            current_y,
            style,
        )
        current_y += h + gap
    if secondary_lines:
        render_text_block(
            draw,
            secondary_lines,
            font,
            usable_left,
            usable_right,
            current_y,
            style,
        )

    return image


def _scale_rounded_style(
    style: RoundedBgStyle,
    width: int,
    height: int,
    reference_height: int = 720,
) -> RoundedBgStyle:
    """样式以 720p 短边为基准缩放；竖屏不再按高度过度放大字号。"""
    scale_factor = min(width, height) / reference_height
    if scale_factor == 1.0:
        return style
    return replace(
        style,
        font_size=max(1, int(style.font_size * scale_factor)),
        corner_radius=int(style.corner_radius * scale_factor),
        padding_h=int(style.padding_h * scale_factor),
        padding_v=int(style.padding_v * scale_factor),
        margin_bottom=int(style.margin_bottom * scale_factor),
        line_spacing=int(style.line_spacing * scale_factor),
        letter_spacing=int(style.letter_spacing * scale_factor),
    )


def render_preview(
    primary_text: str,
    secondary_text: str = "",
    width: Optional[int] = None,
    height: Optional[int] = None,
    style: Optional[RoundedBgStyle] = None,
    bg_image_path: Optional[str] = None,
    reference_height: int = 720,
) -> str:
    """
    渲染圆角背景字幕预览图

    Args:
        primary_text: 主字幕文本
        secondary_text: 副字幕文本
        width: 图片宽度（None=从bg_image_path自动获取）
        height: 图片高度（None=从bg_image_path自动获取）
        style: 圆角背景样式（包含reference_height，会根据height自动缩放）
        bg_image_path: 背景图片路径
        reference_height: 参考高度（固定720P）
    Returns:
        生成的预览图路径
    """
    if style is None:
        style = RoundedBgStyle()

    # 加载或创建背景
    if bg_image_path and Path(bg_image_path).exists():
        with Image.open(bg_image_path) as opened:
            background = opened.convert("RGB")
        # 如果未提供尺寸，从图片获取
        if width is None or height is None:
            width, height = background.size
    else:
        # 没有背景图片，使用默认尺寸或提供的尺寸
        if width is None:
            width = 1920
        if height is None:
            height = 1080
        background = Image.new("RGB", (width, height), (20, 20, 20))

    # 确保 width 和 height 不为 None（类型收窄）
    assert width is not None and height is not None

    bg_signature = str(bg_image_path)
    try:
        bg_stat = Path(bg_image_path).stat()
        bg_signature = f"{bg_image_path}|{bg_stat.st_mtime_ns}|{bg_stat.st_size}"
    except OSError:
        pass
    output_path = preview_path(
        f"rounded|{primary_text}|{secondary_text}|{width}x{height}"
        f"|{reference_height}|{bg_signature}|{style!r}"
    )
    if output_path.exists():
        return str(output_path)

    # 按短边缩放样式，避免竖屏字号过大
    style = _scale_rounded_style(style, width, height, reference_height)

    # 渲染字幕并叠加
    subtitle_img = render_subtitle_image(primary_text, secondary_text, width, height, style)
    background.paste(subtitle_img, (0, 0), subtitle_img)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    background.save(output_path, "PNG")
    prune_preview_cache()
    return str(output_path)


def _escape_ffconcat_path(path: Path) -> str:
    """按 FFmpeg concat demuxer 规范转义文件路径（统一正斜杠并转义单引号）。"""
    return path.as_posix().replace("'", r"'\''")


def _build_subtitle_timeline(
    intervals: list[tuple[float, float, int]],
    video_duration: float,
) -> list[tuple[float, float, tuple[int, ...]]]:
    """将可能存在空档或重叠的字幕区间切片为连续、互不重叠的整段时间轴。

    返回 ``[(start_s, end_s, active_indices), ...]``，覆盖 ``[0, video_duration]``；
    空档处 ``active_indices == ()``，相邻相同激活集合会自动合并。
    """
    duration = max(0.0, float(video_duration))
    if duration <= 0.0:
        return []

    clamped: list[tuple[float, float, int]] = []
    points: set[float] = {0.0, duration}
    for start_s, end_s, idx in intervals:
        s = max(0.0, min(duration, float(start_s)))
        e = max(0.0, min(duration, float(end_s)))
        if e - s < 1e-4:
            continue
        clamped.append((s, e, idx))
        points.add(s)
        points.add(e)

    sorted_pts = sorted(points)
    merged: list[tuple[float, float, tuple[int, ...]]] = []
    for a, b in zip(sorted_pts, sorted_pts[1:]):
        if b - a < 1e-4:
            continue
        mid = (a + b) * 0.5
        active = tuple(idx for s, e, idx in clamped if s <= mid <= e)
        if merged and merged[-1][2] == active:
            merged[-1] = (merged[-1][0], b, active)
        else:
            merged.append((a, b, active))
    return merged


def _run_ffmpeg_overlay(
    cmd: list[str],
    video_duration: float,
    progress_callback: Optional[Callable],
) -> None:
    """运行单遍 FFmpeg overlay 合成，从 stderr 实时解析进度（30% → 100%）。"""
    logger.debug("FFmpeg cmd: %s", subprocess.list2cmdline(cmd))
    process = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=_NO_WINDOW,
    )
    stderr_tail: deque[str] = deque(maxlen=40)
    last_pct = 30
    try:
        assert process.stderr is not None
        while True:
            line = process.stderr.readline()
            if not line:
                break
            stripped = line.strip()
            if stripped:
                stderr_tail.append(stripped)
            if progress_callback and video_duration > 0:
                match = _TIME_RE.search(line)
                if match:
                    h, m, s = map(float, match.groups())
                    cur_s = h * 3600.0 + m * 60.0 + s
                    pct = 30 + int(min(1.0, max(0.0, cur_s / video_duration)) * 70)
                    if pct > last_pct:
                        last_pct = pct
                        progress_callback(min(pct, 99), "合成视频")

        return_code = process.wait()
        if return_code != 0:
            tail_text = "\n".join(stderr_tail)[-1000:]
            logger.error("Rounded 单遍合成失败 (code=%d)", return_code)
            raise RuntimeError(f"字幕合成失败（FFmpeg 退出码 {return_code}）：{tail_text}")

        if progress_callback:
            progress_callback(100, "合成完成")
    except BaseException:
        if process.poll() is None:
            process.kill()
            process.wait()
        raise


def render_rounded_video(
    video_path: str,
    asr_data: "ASRData",
    output_path: str,
    rounded_style: Optional[dict] = None,
    layout: SubtitleLayoutEnum = SubtitleLayoutEnum.ONLY_ORIGINAL,
    crf: int = 23,
    preset: str = "medium",
    progress_callback: Optional[Callable] = None,
    reference_height: int = 720,
) -> None:
    """把字幕以圆角气泡样式单遍烧录进视频。

    将全部字幕先渲染为裁剪到字幕垂直带的透明 PNG，再用 FFmpeg ``concat``
    demuxer 按时间轴串成一路带透明通道的叠层流，通过单个 ``overlay`` 滤镜
    一次编码完成（无论多少条字幕都仅单遍编码，无多批无损重编码与磁盘膨胀）。
    progress_callback(percent, message)。
    """
    if not asr_data or not asr_data.segments:
        raise ValueError("Empty subtitle data, cannot render video")

    # 无译文时双语/仅译文布局都退回仅原文
    needs_translation = layout in (
        SubtitleLayoutEnum.ONLY_TRANSLATE,
        SubtitleLayoutEnum.TRANSLATE_ON_TOP,
        SubtitleLayoutEnum.ORIGINAL_ON_TOP,
    )
    if needs_translation and not any(
        seg.translated_text and seg.translated_text.strip() for seg in asr_data.segments
    ):
        layout = SubtitleLayoutEnum.ONLY_ORIGINAL

    width, height, video_duration = _get_video_info(video_path)

    # 构建并缩放样式（复制字典，避免把 layout 写回调用方配置）
    style_config = dict(rounded_style or {})
    style_config["layout"] = layout
    style = _scale_rounded_style(
        RoundedBgStyle(**style_config), width, height, reference_height
    )

    with tempfile.TemporaryDirectory(prefix="rounded_subtitle_") as temp_dir:
        temp_path = Path(temp_dir)

        # 步骤1: 先测量所有字幕共用的紧致垂直带，再直接生成裁剪后的透明 PNG
        # （进度 0-30%）。第一遍只渲染到内存取包围盒、不落盘，避免长字幕
        # 列表产生大量全分辨率 PNG 的写盘/回读；第二遍直接按共同字幕带裁剪保存。
        total_segs = len(asr_data.segments)
        logger.debug("Generating %d subtitle PNGs (layout: %s)", total_segs, layout.value)
        raw_intervals: list[tuple[float, float, int]] = []
        min_top = height
        max_bot = 0

        def _segment_texts(seg) -> tuple[str, str]:
            if layout == SubtitleLayoutEnum.ONLY_ORIGINAL:
                return seg.text, ""
            if layout == SubtitleLayoutEnum.ONLY_TRANSLATE:
                return seg.translated_text or "", ""
            if layout == SubtitleLayoutEnum.ORIGINAL_ON_TOP:
                return seg.text, seg.translated_text or ""
            return seg.translated_text or "", seg.text

        def _render_in_memory(seg) -> Image.Image:
            primary, secondary = _segment_texts(seg)
            return render_subtitle_image(primary, secondary, width, height, style)

        for i, seg in enumerate(asr_data.segments):
            img = _render_in_memory(seg)
            try:
                bbox = img.getbbox()
            finally:
                img.close()
            if bbox:
                min_top = min(min_top, bbox[1])
                max_bot = max(max_bot, bbox[3])
            raw_intervals.append((seg.start_time / 1000.0, seg.end_time / 1000.0, i))

            if progress_callback:
                progress = int(i / total_segs * 15)
                progress_callback(progress, f"测量字幕范围 {i + 1}/{total_segs}")

        # 对齐到偶数像素，避免 yuv420p 色度抽样在 overlay 边界出现错位
        if max_bot > min_top:
            band_top = max(0, (min_top // 2) * 2)
            band_bot = min(height, ((max_bot + 1) // 2) * 2)
        else:
            band_top, band_bot = 0, min(height, 2)
        if band_bot - band_top < 2 and height >= 2:
            band_top = max(0, ((height - 2) // 2) * 2)
            band_bot = min(height, band_top + 2)
        band_h = band_bot - band_top

        blank_path = temp_path / "blank.png"
        blank = Image.new("RGBA", (width, band_h), (0, 0, 0, 0))
        try:
            blank.save(blank_path, "PNG", compress_level=1)
        finally:
            blank.close()

        cropped_paths: dict[int, Path] = {}
        for i, seg in enumerate(asr_data.segments):
            img = _render_in_memory(seg)
            try:
                cropped = img.crop((0, band_top, width, band_bot))
            finally:
                img.close()
            png_path = temp_path / f"sub_{i:06d}.png"
            try:
                cropped.save(png_path, "PNG", compress_level=1)
            finally:
                cropped.close()
            cropped_paths[i] = png_path

            if progress_callback:
                progress = 15 + int((i + 1) / total_segs * 15)
                progress_callback(progress, f"生成字幕图片 {i + 1}/{total_segs}")

        has_known_duration = video_duration > 0
        if has_known_duration:
            timeline = _build_subtitle_timeline(raw_intervals, video_duration)
            timeline_end = video_duration
        else:
            # 探测不到时长时给时间轴一个覆盖全部字幕的保守上界，
            # 但不向 FFmpeg 传 -t，让输出自然跟随原视频结束。
            timeline_end = max((end for _, end, _ in raw_intervals), default=0.0) + 1.0
            timeline = _build_subtitle_timeline(raw_intervals, timeline_end)
        if not timeline:
            timeline = [(0.0, max(timeline_end, 0.1), ())]

        composite_cache: dict[tuple[int, ...], Path] = {}
        manifest_lines = ["ffconcat version 1.0"]
        last_file = blank_path
        for start_s, end_s, active in timeline:
            dur = end_s - start_s
            if not active:
                frame_path = blank_path
            elif len(active) == 1:
                frame_path = cropped_paths[active[0]]
            else:
                frame_path = composite_cache.get(active)  # type: ignore[assignment]
                if frame_path is None:
                    comp = Image.new("RGBA", (width, band_h), (0, 0, 0, 0))
                    for idx in active:
                        with Image.open(cropped_paths[idx]) as layer:
                            comp.alpha_composite(layer.convert("RGBA"))
                    frame_path = temp_path / f"comp_{len(composite_cache):06d}.png"
                    comp.save(frame_path, "PNG", compress_level=1)
                    composite_cache[active] = frame_path
            manifest_lines.append(f"file '{_escape_ffconcat_path(frame_path)}'")
            manifest_lines.append(f"duration {dur:.6f}")
            last_file = frame_path

        # FFmpeg concat demuxer 规范：末尾重复最后一帧确保尾段时长完整生效
        manifest_lines.append(f"file '{_escape_ffconcat_path(last_file)}'")
        manifest_path = temp_path / "subtitles.ffconcat"
        manifest_path.write_text("\n".join(manifest_lines) + "\n", encoding="utf-8")

        # 步骤2: 单遍 overlay 编码（30-100%，实时进度）
        logger.debug(
            "Single-pass rounded overlay: %d cues, %d intervals, band=[%d..%d]/%d",
            total_segs,
            len(timeline),
            band_top,
            band_bot,
            height,
        )
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            video_path,
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(manifest_path),
            "-filter_complex",
            f"[0:v][1:v]overlay=0:{band_top}:eof_action=pass:shortest=0[v]",
            "-map",
            "[v]",
            "-map",
            "0:a?",
        ]
        if has_known_duration:
            cmd.extend(["-t", f"{video_duration:.6f}"])
        suffix = Path(output_path).suffix.lower()
        if suffix == ".webm":
            cmd.extend(
                [
                    "-c:v",
                    "libvpx-vp9",
                    "-preset",
                    preset,
                    "-crf",
                    str(crf),
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "copy",
                ]
            )
        else:
            cmd.extend(
                [
                    "-c:v",
                    "libx264",
                    "-preset",
                    preset,
                    "-crf",
                    str(crf),
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "copy",
                ]
            )
        if suffix in {".mp4", ".mov", ".m4v"}:
            cmd.extend(["-movflags", "+faststart"])
        cmd.append(output_path)

        _run_ffmpeg_overlay(
            cmd,
            video_duration if has_known_duration else 0.0,
            progress_callback,
        )
        logger.debug("Video synthesis complete")
