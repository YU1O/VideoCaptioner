"""硬字幕提取主流程：抽帧 → 变化检测 → 变化点 OCR → 去重合并 → 时间轴 → ASRData。

只在字幕变化点 OCR（靠 ROI 灰度差分跳过保持帧），把 OCR 次数压到字幕条数级。
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, Optional, Sequence

import numpy as np

from app.core.bk_asr.asr_data import ASRData, ASRDataSeg
from app.core.hardsub.config import HardsubConfig, HardsubProgress
from app.core.hardsub.frames import grab_frame, iter_roi_rgb, probe_dimensions
from app.core.hardsub.region import centered_segments
from app.core.ocr.base import OcrEngine, OcrLine
from app.core.utils.logger import setup_logger

logger = setup_logger("hardsub_pipeline")

OnCue = Callable[["HardsubCue"], None]
OnProgress = Callable[[HardsubProgress], None]
ShouldCancel = Callable[[], bool]

_STABLE_CONF = 0.85
_BOX_CENTER_TOL = 0.45
_LINE_CENTER_TOL = 0.25
_SECONDARY_LINE_RATIO = 0.8
_OCR_BATCH_MAX_CANDIDATES = 8
_OCR_BATCH_MAX_EVENTS = 24


@dataclass
class HardsubCue:
    """一条提取出的字幕：起止时间（秒）+ 多行文本。"""

    start: float
    end: float
    lines: list[str] = field(default_factory=list)
    score: float = 0.0
    stable_ocr: bool = False

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    def consider(self, cand_lines: list[str], score: float) -> None:
        cand_len = sum(len(x) for x in cand_lines)
        cur_len = sum(len(x) for x in self.lines)
        if (round(score, 2), cand_len) > (round(self.score, 2), cur_len):
            self.lines = cand_lines
            self.score = score


def default_bottom_roi(width: int, height: int) -> tuple[int, int, int, int]:
    """硬字幕先验默认带：底部 ~18% 高、左右各留 5%。"""
    x = int(width * 0.05)
    w = int(width * 0.90)
    y = int(height * 0.78)
    h = int(height * 0.18)
    return x, y, w, h


def extract_hardsub(
    config: HardsubConfig,
    engine: OcrEngine | Sequence[OcrEngine],
    on_cue: Optional[OnCue] = None,
    on_progress: Optional[OnProgress] = None,
    should_cancel: Optional[ShouldCancel] = None,
) -> ASRData:
    """跑完整提取，流式回调每条字幕，返回 ASRData。

    ``engine`` 可以是单个引擎或引擎列表；多个引擎时按顺序把 OCR 帧分批交给
    各自线程并发识别，合并阶段仍严格按原始帧顺序执行，保证字幕时间轴不变。
    """
    engines = list(engine) if isinstance(engine, (list, tuple)) else [engine]
    if not engines or any(item is None for item in engines):
        raise ValueError("需要至少一个 OCR 引擎")
    dims = probe_dimensions(config.video_path)
    if dims is None:
        raise ValueError(f"无法读取视频信息：{config.video_path}")
    width, height, _, duration = dims
    roi = config.roi or default_bottom_roi(width, height)
    _, _, roi_w, roi_h = roi
    area = max(1, roi_w * roi_h)
    change_pixels = max(80, int(area * config.change_area_ratio))
    blank_pixels = max(40, int(area * config.blank_area_ratio))
    if config.roi_is_manual:
        font_height: Optional[float] = None
        center_tol = float("inf")
    else:
        font_height = (
            config.font_height
            if config.font_height is not None
            else _dominant_font_height(
                engines[0], config.video_path, roi, config.center_tolerance
            )
        )
        center_tol = config.center_tolerance

    cues: list[HardsubCue] = []
    active: Optional[HardsubCue] = None
    ocr_calls = 0
    last_emit_pct = -1

    def finalize(next_start: Optional[float] = None) -> None:
        nonlocal active
        if active is None:
            return
        end = active.end + config.sample_interval
        if next_start is not None:
            end = min(end, next_start)
        active.end = end
        if active.lines and (active.end - active.start) >= config.min_duration:
            cues.append(active)
            if on_cue is not None:
                on_cue(active)
        active = None

    pool = (
        ThreadPoolExecutor(
            max_workers=len(engines), thread_name_prefix="hardsub-ocr"
        )
        if len(engines) > 1
        else None
    )
    batch_events: list[tuple[str, float, int, int]] = []
    batch_frames: list[np.ndarray] = []

    def flush_batch() -> None:
        nonlocal active, ocr_calls, last_emit_pct
        if not batch_events:
            return
        results = _ocr_batch(engines, pool, batch_frames)
        for kind, t, ocr_index, frame_width in batch_events:
            if kind == "blank":
                if active is not None:
                    finalize()
                _emit(on_progress, t, duration, len(cues), ocr_calls)
                continue
            if kind == "same":
                if active is not None:
                    active.end = t
                continue
            if kind == "same_candidate":
                if active is not None:
                    active.end = t
                    if not active.stable_ocr:
                        active.stable_ocr = True
                        ocr_calls += 1
                        slines = _lines_from_result(
                            results[ocr_index],
                            frame_width,
                            config.conf_threshold,
                            center_tol,
                            font_height,
                        )
                        if slines:
                            active.consider([s for s, _ in slines], _mean_score(slines))
                continue

            ocr_calls += 1
            lines = _lines_from_result(
                results[ocr_index],
                frame_width,
                config.conf_threshold,
                center_tol,
                font_height,
            )
            if not lines:
                if active is not None:
                    finalize()
                _emit(on_progress, t, duration, len(cues), ocr_calls)
                continue

            cand_lines = [line for line, _ in lines]
            text_norm = _norm("".join(cand_lines))
            score = sum(s for _, s in lines) / len(lines)

            same_block = active is not None and t - active.end <= config.merge_gap
            hard_cut = False
            if same_block:
                sim = _similar(text_norm, _norm("".join(active.lines)))
                hard_cut = (
                    sim < config.text_sim_threshold
                    and score >= _STABLE_CONF
                    and active.score >= _STABLE_CONF
                )

            if same_block and not hard_cut:
                active.end = t
                active.consider(cand_lines, score)
                active.stable_ocr = False
            else:
                finalize(next_start=t)
                active = HardsubCue(start=t, end=t, lines=cand_lines, score=score)

            pct = int(t / duration * 100) if duration > 0 else 0
            if pct != last_emit_pct or on_progress is None:
                last_emit_pct = pct
                _emit(on_progress, t, duration, len(cues), ocr_calls)
        batch_events.clear()
        batch_frames.clear()

    prev: Optional[np.ndarray] = None
    prev_kind: Optional[str] = None
    cancelled = False
    try:
        for t, frame in iter_roi_rgb(
            config.video_path, roi, config.sample_interval
        ):
            if should_cancel is not None and should_cancel():
                cancelled = True
                break
            gray = frame[:, :, 1]
            if _is_blank(gray, blank_pixels):
                kind = "blank"
                prev = gray
                prev_kind = kind
                batch_events.append((kind, float(t), -1, 0))
            elif prev is not None and not _changed(prev, gray, change_pixels):
                kind = "same_candidate" if prev_kind == "changed" else "same"
                prev = gray
                prev_kind = kind
                if kind == "same_candidate":
                    ocr_index = len(batch_frames)
                    batch_frames.append(frame)
                    batch_events.append((kind, float(t), ocr_index, frame.shape[1]))
                else:
                    batch_events.append((kind, float(t), -1, 0))
            else:
                kind = "changed"
                prev = gray
                prev_kind = kind
                ocr_index = len(batch_frames)
                batch_frames.append(frame)
                batch_events.append((kind, float(t), ocr_index, frame.shape[1]))

            if (
                len(batch_frames) >= _OCR_BATCH_MAX_CANDIDATES
                or len(batch_events) >= _OCR_BATCH_MAX_EVENTS
            ):
                flush_batch()

        if batch_events and not cancelled:
            flush_batch()
        finalize()
    finally:
        if pool is not None:
            pool.shutdown(wait=True, cancel_futures=True)

    logger.info("硬字幕提取完成：%d 条字幕，OCR %d 次", len(cues), ocr_calls)
    return cues_to_asrdata(cues)


def _ocr_batch(
    engines: list[OcrEngine],
    pool: Optional[ThreadPoolExecutor],
    frames: list[np.ndarray],
) -> list[list[OcrLine]]:
    """并发识别一批帧，返回值严格按输入顺序排列。"""
    if not frames:
        return []
    if len(engines) == 1 or pool is None:
        return [engines[0].recognize(frame) for frame in frames]

    results: list[list[OcrLine]] = [[] for _ in frames]
    worker_count = len(engines)

    def run_engine(engine: OcrEngine, items: list[tuple[int, np.ndarray]]) -> None:
        for index, frame in items:
            results[index] = engine.recognize(frame)

    futures = []
    for worker_idx, worker_engine in enumerate(engines):
        items = [
            (index, frames[index])
            for index in range(worker_idx, len(frames), worker_count)
        ]
        if items:
            futures.append(pool.submit(run_engine, worker_engine, items))
    for future in futures:
        future.result()
    return results


def cues_to_asrdata(cues: list[HardsubCue]) -> ASRData:
    segs = [
        ASRDataSeg(cue.text, int(round(cue.start * 1000)), int(round(cue.end * 1000)))
        for cue in cues
        if cue.text.strip()
    ]
    return ASRData(segs)


def _mean_score(lines: list[tuple[str, float]]) -> float:
    return sum(s for _, s in lines) / len(lines) if lines else 0.0


def _dominant_font_height(
    engine: OcrEngine,
    video_path: str,
    roi: tuple[int, int, int, int],
    center_tolerance: float,
    n: int = 12,
) -> Optional[float]:
    dims = probe_dimensions(video_path)
    if dims is None:
        return None
    duration = dims[3]
    x, y, w, h = roi
    half_w = max(1.0, w / 2.0)
    times = [duration * (i + 0.5) / n for i in range(n)] if duration > 0 else [0.0]
    heights: list[float] = []
    for t in times:
        frame = grab_frame(video_path, t)
        if frame is None:
            continue
        crop = frame[y : y + h, x : x + w]
        try:
            boxes = engine.detect(crop)
        except Exception:  # noqa: BLE001
            continue
        if not boxes:
            continue
        line_h = float(np.median([b[3] - b[1] for b in boxes])) or 1.0
        for seg in centered_segments(boxes, half_w, line_h, center_tolerance):
            heights.append(max(b[3] for b in seg) - min(b[1] for b in seg))
    if not heights:
        return None
    hs = sorted(heights)
    clusters: list[list[float]] = [[hs[0]]]
    for v in hs[1:]:
        if v > clusters[-1][-1] * 1.4:
            clusters.append([v])
        else:
            clusters[-1].append(v)
    best = max(clusters, key=lambda c: len(c) * float(np.median(c)))
    return float(np.median(best))


def _center_offset(seg: list[OcrLine], half_w: float) -> float:
    cx = (seg[0].bbox[0] + seg[-1].bbox[2]) / 2.0
    return abs(cx - half_w) / half_w


def _trim_offcenter_ends(seg: list[OcrLine], half_w: float, box_tol: float) -> list[OcrLine]:
    bs = list(seg)
    while len(bs) > 1:
        loff = abs((bs[0].bbox[0] + bs[0].bbox[2]) / 2.0 - half_w) / half_w
        roff = abs((bs[-1].bbox[0] + bs[-1].bbox[2]) / 2.0 - half_w) / half_w
        if loff >= roff and loff > box_tol:
            bs = bs[1:]
        elif roff > box_tol:
            bs = bs[:-1]
        else:
            break
    return bs


def _read_lines(
    engine: OcrEngine,
    image: np.ndarray,
    conf_threshold: float,
    center_tolerance: float = 1.0,
    font_height: Optional[float] = None,
) -> list[tuple[str, float]]:
    """OCR 一帧 → 居中的文字行 [(文本, 置信度)]，从上到下。"""
    return _lines_from_result(
        engine.recognize(image),
        image.shape[1],
        conf_threshold,
        center_tolerance,
        font_height,
    )


def _lines_from_result(
    result: list[OcrLine],
    image_width: int,
    conf_threshold: float,
    center_tolerance: float = 1.0,
    font_height: Optional[float] = None,
) -> list[tuple[str, float]]:
    """把 OCR 原始行结果过滤成居中的文字行 [(文本, 置信度)]，从上到下。"""
    kept: list[OcrLine] = [ln for ln in result if ln.score >= conf_threshold and ln.text.strip()]
    if not kept:
        return []
    line_h = float(np.median([ln.height for ln in kept])) or 20.0
    half_w = max(1.0, image_width / 2.0)
    kept.sort(key=lambda ln: ln.cy)
    rows: list[list[OcrLine]] = []
    for ln in kept:
        if rows and abs(ln.cy - rows[-1][-1].cy) <= line_h * 0.6:
            rows[-1].append(ln)
        else:
            rows.append([ln])

    out: list[tuple[float, str, float, float]] = []
    for row in rows:
        row.sort(key=lambda ln: ln.bbox[0])
        seg: list[OcrLine] = [row[0]]
        segments: list[list[OcrLine]] = []
        for ln in row[1:]:
            if ln.bbox[0] - seg[-1].bbox[2] > line_h * 2.0:
                segments.append(seg)
                seg = [ln]
            else:
                seg.append(ln)
        segments.append(seg)
        centering_on = center_tolerance < 1.0
        for s in segments:
            if centering_on:
                trimmed = _trim_offcenter_ends(s, half_w, _BOX_CENTER_TOL)
                cand = (
                    trimmed
                    if (trimmed and _center_offset(trimmed, half_w) <= center_tolerance)
                    else s
                )
                seg_tol = (
                    min(_LINE_CENTER_TOL, center_tolerance) if len(cand) == 1 else center_tolerance
                )
                if not cand or _center_offset(cand, half_w) > seg_tol:
                    continue
                s = cand
            seg_h = max(ln.bbox[3] for ln in s) - min(ln.bbox[1] for ln in s)
            if font_height and not (font_height * 0.75 <= seg_h <= font_height * 1.7):
                continue
            med_h = float(np.median([ln.height for ln in s])) or 1.0
            core = [ln for ln in s if 0.5 * med_h <= ln.height <= 1.8 * med_h] or s
            text = _normalize_spacing(" ".join(ln.text.strip() for ln in core))
            score = sum(ln.score for ln in core) / len(core)
            out.append((s[0].cy, text, score, seg_h))
    if font_height and out:
        max_h = max(h for *_, h in out)
        out = [c for c in out if c[3] >= max_h * _SECONDARY_LINE_RATIO]
    out.sort(key=lambda x: x[0])
    return [(text, score) for _, text, score, _h in out]


def _changed(prev: np.ndarray, cur: np.ndarray, area_thr: int) -> bool:
    diff = np.abs(cur.astype(np.int16) - prev.astype(np.int16))
    return int(np.count_nonzero(diff > 25)) >= area_thr


def _is_blank(gray: np.ndarray, blank_thr: int) -> bool:
    median = float(np.median(gray))
    fg = int(np.count_nonzero(np.abs(gray.astype(np.int16) - median) > 35))
    return fg < blank_thr


def _norm(text: str) -> str:
    return "".join(text.split())


_CJK_CLASS = r"\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_CJK_LETTER_RE = re.compile(rf"([{_CJK_CLASS}])([A-Za-z])")
_LETTER_CJK_RE = re.compile(rf"([A-Za-z])([{_CJK_CLASS}])")


def _normalize_spacing(text: str) -> str:
    """恢复中英混排边界空格：如 我们he这个项目 → 我们 he 这个项目。

    PP-OCR 在部分字体/描边/低分辨率画面中会吞掉中英文之间的空格；只补
    汉字与拉丁字母边界，不动数字（避免把“第2集”“2026年”强行拆开）。
    """
    text = _CJK_LETTER_RE.sub(r"\1 \2", text)
    text = _LETTER_CJK_RE.sub(r"\1 \2", text)
    return text


def _similar(a: str, b: str) -> int:
    if not a and not b:
        return 100
    try:
        from rapidfuzz import fuzz

        return int(fuzz.ratio(a, b))
    except Exception:  # noqa: BLE001
        from difflib import SequenceMatcher

        return int(SequenceMatcher(None, a, b).ratio() * 100)


def _emit(
    on_progress: Optional[OnProgress],
    t: float,
    duration: float,
    cue_count: int,
    ocr_calls: int,
) -> None:
    if on_progress is not None:
        on_progress(HardsubProgress(t, duration, cue_count, ocr_calls))
