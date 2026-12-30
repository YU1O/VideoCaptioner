"""字幕配音管线：字幕解析 → 可选改写 → 并行 TTS → 时间轴贴合 → 拼装/合入视频。"""

from __future__ import annotations

import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable, Literal, Optional

from app.config import CACHE_PATH
from app.core.tts import SpeechProviderConfig, SynthesisRequest, create_speech_synthesizer

from .audio import (
    change_tempo,
    create_timeline_audio,
    get_audio_duration_ms,
    mux_dubbed_audio,
    trim_audio_tail,
)
from .models import DubbingConfig, DubbingResult, DubbingSegment, SpeakerProfile
from .rewriter import rewrite_segments_if_needed
from .subtitle_parser import load_dubbing_segments

ProgressCallback = Callable[[int, str], None]

EDGE_TTS_WORKERS = 5
TTS_SEGMENT_CACHE_DIR = CACHE_PATH / "tts_segments"


class DubbingPipeline:
    """生成配音音轨，可选合入视频。"""

    def __init__(self, config: DubbingConfig):
        self.config = config
        speech_config = SpeechProviderConfig(
            provider=config.provider,
            voice=config.voice,
            api_key=config.api_key,
            base_url=config.base_url,
            model=config.model,
            response_format=self._provider_response_format(config),
            sample_rate=config.sample_rate,
            speed=config.speed,
            gain=config.gain,
            timeout=config.timeout,
            style_prompt=config.style_prompt,
            index_tts_home=config.index_tts_home,
            index_tts_model_version=config.index_tts_model_version,
            index_tts_language=config.index_tts_language,
            index_tts_device=config.index_tts_device,
        )
        self.synthesizer = create_speech_synthesizer(speech_config)
        self._cancel_event = threading.Event()

    def run(
        self,
        subtitle_path: str,
        output_audio_path: str,
        *,
        work_dir: str,
        video_path: Optional[str] = None,
        output_video_path: Optional[str] = None,
        text_track: str = "auto",
        callback: Optional[ProgressCallback] = None,
    ) -> DubbingResult:
        self._cancel_event.clear()
        cb = callback or (lambda _progress, _message: None)
        out_audio = Path(output_audio_path)
        out_audio.parent.mkdir(parents=True, exist_ok=True)
        work = Path(work_dir)
        work.mkdir(parents=True, exist_ok=True)

        cb(2, "正在读取字幕")
        segments = load_dubbing_segments(subtitle_path, text_track=text_track)
        if not segments:
            raise ValueError("字幕中没有可用于配音的台词")
        self._apply_speakers(segments)

        cb(8, "正在检查过长台词")
        rewrite_segments_if_needed(segments, self.config)

        warnings: list[str] = []
        total = len(segments)
        if self.config.provider == "index_tts":
            workers = 1
        elif self.config.provider == "edge":
            workers = EDGE_TTS_WORKERS
        else:
            workers = max(1, min(int(self.config.tts_workers or 4), total))
        workers = max(1, min(workers, total))

        completed = 0
        completed_lock = threading.Lock()
        if self.config.provider == "index_tts":
            cb(10, "正在加载 IndexTTS 模型（首次可能需要 1～3 分钟）")
        executor = ThreadPoolExecutor(max_workers=workers)
        future_to_pos = {
            executor.submit(self._process_segment, segment, work): pos
            for pos, segment in enumerate(segments)
        }
        ordered: list[DubbingSegment | None] = [None] * total
        try:
            for future in as_completed(future_to_pos):
                pos = future_to_pos[future]
                segment = future.result()
                ordered[pos] = segment
                with completed_lock:
                    completed += 1
                    progress = 10 + int(completed / total * 75)
                cb(progress, f"正在合成 {completed}/{total}")
        except BaseException:
            # 某句失败时取消尚未开始的句子，并等已开始的句子收尾后再释放临时目录
            self._cancel_event.set()
            for future in future_to_pos:
                future.cancel()
            executor.shutdown(wait=True, cancel_futures=True)
            raise
        else:
            executor.shutdown(wait=True)

        segments = [seg for seg in ordered if seg is not None]
        segments = self._merge_overlapping_duplicates(segments, work)
        self._trim_overlapping_tails(segments, work, warnings)
        timeline_items: list[tuple[str, int]] = []
        for segment in segments:
            timeline_items.append((segment.fitted_path, segment.start_ms))
            overflow_ms = segment.start_ms + segment.fitted_duration_ms - segment.end_ms
            if overflow_ms > 80:
                warning = f"第 {segment.index} 句超出目标时长 {overflow_ms} ms"
                segment.warning = warning
                warnings.append(warning)

        duration_ms = max(
            max(seg.end_ms for seg in segments),
            max(seg.start_ms + seg.fitted_duration_ms for seg in segments),
        )
        cb(88, "正在拼装配音音轨")
        create_timeline_audio(
            timeline_items,
            str(out_audio),
            duration_ms,
            volume=self.config.dubbed_audio_volume,
        )

        out_video: Optional[Path] = None
        if video_path:
            if not output_video_path:
                output_video_path = str(
                    Path(video_path).with_name(Path(video_path).stem + ".dubbed.mp4")
                )
            cb(94, "正在合入视频")
            mux_dubbed_audio(
                video_path,
                str(out_audio),
                output_video_path,
                mix_original_audio=self.config.mix_original_audio,
                duck_original_audio=self.config.duck_original_audio,
                original_audio_volume=self.config.original_audio_volume,
                dubbed_audio_volume=1.0,
            )
            out_video = Path(output_video_path)

        report_path = work / "dubbing_report.json"
        self._write_report(report_path, segments, warnings)
        cb(100, "配音完成")
        return DubbingResult(
            audio_path=out_audio,
            video_path=out_video,
            segments=segments,
            duration_ms=duration_ms,
            warnings=warnings,
            report_path=report_path,
        )

    def run_text(
        self,
        text: str,
        output_audio_path: str,
        *,
        work_dir: str,
        callback: Optional[ProgressCallback] = None,
    ) -> DubbingResult:
        """纯文本朗读：整段文本原样一次交给引擎，不拆句、不加段间停顿、不处理视频。"""
        self._cancel_event.clear()
        cb = callback or (lambda _progress, _message: None)
        content = (text or "").strip()
        if not content:
            raise ValueError("朗读文本为空")
        out_audio = Path(output_audio_path)
        if out_audio.suffix.lower() != ".wav":
            out_audio = out_audio.with_suffix(".wav")
        out_audio.parent.mkdir(parents=True, exist_ok=True)
        work = Path(work_dir)
        work.mkdir(parents=True, exist_ok=True)

        segment = DubbingSegment(
            index=1,
            start_ms=0,
            end_ms=0,
            text=content,
            speaker="default",
        )
        self._apply_speakers([segment])
        if self.config.provider == "index_tts":
            cb(10, "正在加载 IndexTTS 模型（首次可能需要 1～3 分钟）")
        else:
            cb(10, "正在合成朗读音频")
        segment = self._process_segment(segment, work)
        cb(88, "正在写入音频文件")
        create_timeline_audio(
            [(segment.fitted_path, 0)],
            str(out_audio),
            segment.fitted_duration_ms,
            volume=self.config.dubbed_audio_volume,
        )
        report_path = work / "dubbing_report.json"
        self._write_report(report_path, [segment], [])
        cb(100, "朗读音频生成完成")
        return DubbingResult(
            audio_path=out_audio,
            video_path=None,
            segments=[segment],
            duration_ms=segment.fitted_duration_ms,
            warnings=[],
            report_path=report_path,
        )

    def _apply_speakers(self, segments: list[DubbingSegment]) -> None:
        default_profile = self.config.speaker_profiles.get("default")
        for segment in segments:
            profile = self.config.speaker_profiles.get(segment.speaker) or default_profile
            if profile:
                self._apply_profile(segment, profile)
            if not segment.voice:
                segment.voice = self.config.voice or None
            if not segment.style_prompt:
                segment.style_prompt = self.config.style_prompt or None

    @staticmethod
    def _apply_profile(segment: DubbingSegment, profile: SpeakerProfile) -> None:
        if profile.voice:
            segment.voice = profile.voice
        if profile.clone_audio_path:
            segment.clone_audio_path = profile.clone_audio_path
        if profile.clone_audio_text:
            segment.clone_audio_text = profile.clone_audio_text
        if profile.style_prompt:
            segment.style_prompt = profile.style_prompt

    @staticmethod
    def _same_duplicate_cue(
        previous: DubbingSegment, current: DubbingSegment
    ) -> bool:
        previous_text = "".join(previous.text_for_tts.split())
        current_text = "".join(current.text_for_tts.split())
        if not previous_text or previous_text != current_text:
            return False
        return (
            previous.speaker == current.speaker
            and previous.voice == current.voice
            and previous.style_prompt == current.style_prompt
            and previous.clone_audio_path == current.clone_audio_path
            and previous.clone_audio_text == current.clone_audio_text
        )

    def _merge_overlapping_duplicates(
        self, segments: list[DubbingSegment], work_dir: Path
    ) -> list[DubbingSegment]:
        """相邻重复台词若会叠在一起，合并覆盖它们的整个时间段后只读一次。"""
        merged: list[DubbingSegment] = []
        for segment in segments:
            if merged:
                previous = merged[-1]
                overlaps = (
                    previous.start_ms + previous.fitted_duration_ms
                    > segment.start_ms
                )
                if overlaps and self._same_duplicate_cue(previous, segment):
                    previous.end_ms = max(previous.end_ms, segment.end_ms)
                    previous.fitted_path = self._fit_segment(previous, work_dir)
                    previous.fitted_duration_ms = get_audio_duration_ms(
                        previous.fitted_path
                    )
                    continue
            merged.append(segment)
        return merged

    def _trim_overlapping_tails(
        self,
        segments: list[DubbingSegment],
        work_dir: Path,
        warnings: list[str],
    ) -> None:
        """拼装前截断仍会压到下一句的尾巴，并淡出，确保同一时间只有一路配音。"""
        for position in range(len(segments) - 1):
            segment = segments[position]
            next_segment = segments[position + 1]
            limit_ms = next_segment.start_ms - segment.start_ms
            if limit_ms <= 0 or segment.fitted_duration_ms <= limit_ms:
                continue
            trim_ms = max(1, int(limit_ms))
            out_path = work_dir / f"{segment.index:04d}_trim.wav"
            fade_ms = min(30.0, max(5.0, trim_ms / 4.0))
            trim_audio_tail(
                segment.fitted_path,
                str(out_path),
                trim_ms,
                fade_ms=fade_ms,
            )
            cut_ms = max(0, segment.fitted_duration_ms - trim_ms)
            segment.fitted_path = str(out_path)
            segment.fitted_duration_ms = get_audio_duration_ms(str(out_path))
            warning = f"第 {segment.index} 句为避免叠音，已淡出截断约 {cut_ms} ms"
            segment.warning = warning
            warnings.append(warning)

    def _fit_segment(self, segment: DubbingSegment, work_dir: Path) -> str:
        source = segment.synthesized_path
        if self.config.fit_mode == "none" or not segment.target_duration_ms:
            return source
        target_ms = max(100, segment.target_duration_ms - self.config.target_padding_ms)
        synth_ms = segment.synthesized_duration_ms
        if synth_ms <= target_ms:
            segment.speed_factor = 1.0
            return source
        factor = synth_ms / target_ms
        # 超时只做有限加速；仍超出部分在拼装前通过合并重复句/淡出截断避免叠音。
        applied = min(factor, self.config.max_speed)
        if applied <= 1.0005:
            segment.speed_factor = 1.0
            return source
        segment.speed_factor = applied
        out_path = work_dir / f"{segment.index:04d}_fit.wav"
        change_tempo(source, str(out_path), applied)
        return str(out_path)

    def _raw_segment_path(self, segment: DubbingSegment, work: Path) -> Path:
        ext = self._provider_extension()
        if self.config.use_cache:
            TTS_SEGMENT_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            return TTS_SEGMENT_CACHE_DIR / f"{self._segment_hash(segment)}.{ext}"
        return work / f"{segment.index:04d}_raw.{ext}"

    def _process_segment(self, segment: DubbingSegment, work: Path) -> DubbingSegment:
        if self._cancel_event.is_set():
            return segment
        raw_path = self._raw_segment_path(segment, work)
        synth_path: Optional[str] = None
        duration_ms: Optional[int] = None
        if self.config.use_cache and raw_path.exists() and raw_path.stat().st_size > 0:
            try:
                cached_duration = get_audio_duration_ms(str(raw_path))
            except Exception:
                cached_duration = None
            if cached_duration is not None:
                if self._needs_duration_retry(segment, cached_duration):
                    raw_path.unlink(missing_ok=True)
                else:
                    synth_path = str(raw_path)
                    duration_ms = cached_duration
        if synth_path is None or duration_ms is None:
            synth_path, duration_ms = self._synthesize_with_duration_retry(
                segment, raw_path
            )
        if self._cancel_event.is_set():
            return segment
        segment.synthesized_path = synth_path
        segment.synthesized_duration_ms = duration_ms

        sped_path = self._apply_global_speed(segment, work)
        if sped_path != segment.synthesized_path:
            segment.synthesized_path = sped_path
            segment.synthesized_duration_ms = get_audio_duration_ms(sped_path)
        segment.fitted_path = self._fit_segment(segment, work)
        if segment.fitted_path != segment.synthesized_path:
            segment.fitted_duration_ms = get_audio_duration_ms(segment.fitted_path)
        else:
            segment.fitted_duration_ms = segment.synthesized_duration_ms
        return segment

    def _apply_global_speed(self, segment: DubbingSegment, work: Path) -> str:
        """IndexTTS / Gemini 不接收语速参数，用 atempo 在合成后统一应用。"""
        factor = float(self.config.speed or 1.0)
        if self.config.provider not in ("index_tts", "gemini"):
            return segment.synthesized_path
        if abs(factor - 1.0) < 0.0005:
            return segment.synthesized_path
        out_path = work / f"{segment.index:04d}_speed.wav"
        change_tempo(segment.synthesized_path, str(out_path), factor)
        return str(out_path)

    def _synthesize_with_duration_retry(
        self, segment: DubbingSegment, raw_path: Path
    ) -> tuple[str, int]:
        last_path = ""
        last_duration = 0
        original_style = segment.style_prompt
        for attempt in range(3):
            raw_path.unlink(missing_ok=True)
            style_prompt = original_style
            if attempt == 1 and original_style:
                style_prompt = "自然、清晰地朗读。"
            elif attempt == 2:
                style_prompt = None
            result = self.synthesizer.synthesize(
                SynthesisRequest(
                    text=segment.text_for_tts,
                    output_path=str(raw_path),
                    voice=segment.voice,
                    style_prompt=style_prompt,
                    clone_audio_path=segment.clone_audio_path,
                    clone_audio_text=segment.clone_audio_text,
                )
            )
            last_path = result.output_path
            last_duration = get_audio_duration_ms(last_path)
            if not self._needs_duration_retry(segment, last_duration):
                return last_path, last_duration
        return last_path, last_duration

    def _needs_duration_retry(self, segment: DubbingSegment, duration_ms: int) -> bool:
        # 本地 IndexTTS 与付费云端接口不做整句重试；超出部分交给时间轴贴合/截断。
        if self.config.provider != "edge":
            return False
        if self.config.fit_mode != "tempo" or not segment.target_duration_ms:
            return False
        target_ms = max(100, segment.target_duration_ms - self.config.target_padding_ms)
        if duration_ms <= target_ms * self.config.max_speed:
            return False
        return len(segment.text_for_tts.strip()) <= 40

    def _provider_extension(self) -> str:
        if self.config.provider in ("index_tts", "gemini"):
            return "wav"
        if self.config.provider == "edge":
            return "mp3"
        fmt = str(self.config.response_format or "mp3").lower()
        if self.config.provider == "openai":
            allowed = ("mp3", "opus", "wav", "flac", "aac")
        else:
            allowed = ("mp3", "opus", "wav", "pcm")
        return fmt if fmt in allowed else "mp3"

    @staticmethod
    def _provider_response_format(
        config: DubbingConfig,
    ) -> Literal["mp3", "opus", "aac", "flac", "wav", "pcm"]:
        if config.provider in ("index_tts", "gemini"):
            return "wav"
        if config.provider == "edge":
            return "mp3"
        fmt = str(config.response_format or "mp3").lower()
        if config.provider == "openai":
            if fmt in ("mp3", "opus", "aac", "flac", "wav"):
                return fmt  # type: ignore[return-value]
            return "mp3"
        if fmt in ("mp3", "opus", "wav", "pcm"):
            return fmt  # type: ignore[return-value]
        return "mp3"

    def _segment_hash(self, segment: DubbingSegment) -> str:
        cloud = self.config.provider in ("siliconflow", "gemini", "openai")
        raw = "|".join(
            [
                segment.text_for_tts,
                segment.voice or "",
                segment.style_prompt or "",
                segment.clone_audio_path or "",
                segment.clone_audio_text or "",
                str(self.config.provider),
                self.config.model if cloud else "",
                self.config.base_url if cloud else "",
                str(self.config.speed),
                str(self.config.gain),
                str(self.config.sample_rate),
                self.config.response_format,
                self.config.index_tts_model_version,
                self.config.index_tts_language,
                self.config.index_tts_home
                if self.config.provider == "index_tts"
                else "",
            ]
        )
        return hashlib.md5(raw.encode("utf-8")).hexdigest()[:16]

    @staticmethod
    def _valid_audio_path(path: Path) -> bool:
        if not path.exists() or path.stat().st_size <= 0:
            return False
        try:
            get_audio_duration_ms(str(path))
            return True
        except Exception:
            return False

    @staticmethod
    def _write_report(
        path: Path, segments: list[DubbingSegment], warnings: list[str]
    ) -> None:
        report = {
            "warnings": warnings,
            "segments": [
                {
                    "index": seg.index,
                    "speaker": seg.speaker,
                    "start_ms": seg.start_ms,
                    "end_ms": seg.end_ms,
                    "text": seg.text,
                    "rewritten_text": seg.rewritten_text,
                    "voice": seg.voice,
                    "synthesized_duration_ms": seg.synthesized_duration_ms,
                    "fitted_duration_ms": seg.fitted_duration_ms,
                    "speed_factor": round(seg.speed_factor, 4),
                    "warning": seg.warning,
                }
                for seg in segments
            ],
        }
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
