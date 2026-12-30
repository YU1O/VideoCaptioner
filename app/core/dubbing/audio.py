"""配音音轨拼装：解码、限幅与响度归一、变速、合入视频。

不依赖 pydub：解码/编码都走 FFmpeg，时间轴累加用 NumPy。
"""

from __future__ import annotations

import math
import re
import subprocess
import sys
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

# 广播/播客口播标准响度：-16 dBFS 活动语音 RMS，-1.5 dBFS 软限幅峰值上限
_TARGET_SPEECH_DBFS = -16.0
_PEAK_CEILING_DBFS = -1.5
_SILENCE_GATE_DBFS = -45.0
_MAX_GAIN_DB = 20.0
_MIN_GAIN_DB = -12.0
_TIMELINE_SAMPLE_RATE = 48000
_TIMELINE_CHANNELS = 2
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0


def _tail(text: str, limit: int = 1000) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return "..." + text[-limit:]


def _run_ffmpeg(cmd: list[str], *, input_bytes: bytes | None = None) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(
            cmd,
            input=input_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_NO_WINDOW,
        )
    except FileNotFoundError as exc:
        raise RuntimeError("找不到 ffmpeg，请确认 FFmpeg 已安装") from exc
    if result.returncode != 0:
        detail = _tail(result.stderr.decode("utf-8", errors="replace"))
        raise RuntimeError(f"ffmpeg 执行失败：{detail}")
    return result


def _decode_audio_to_float32(
    path: str,
    *,
    sample_rate: int = _TIMELINE_SAMPLE_RATE,
    channels: int = _TIMELINE_CHANNELS,
) -> np.ndarray:
    """用 FFmpeg 解码为 (N, channels) float32；不支持读取的文件直接报错。"""
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(path),
        "-map",
        "0:a:0",
        "-f",
        "f32le",
        "-acodec",
        "pcm_f32le",
        "-ac",
        str(channels),
        "-ar",
        str(sample_rate),
        "-",
    ]
    result = _run_ffmpeg(cmd)
    raw = result.stdout or b""
    if not raw:
        return np.zeros((0, channels), dtype=np.float32)
    samples = np.frombuffer(raw, dtype="<f4").astype(np.float32, copy=False)
    usable = (samples.size // channels) * channels
    return samples[:usable].reshape(-1, channels)


def get_audio_duration_ms(path: str) -> int:
    # 合成/贴合产物基本都是 PCM WAV：直接读文件头，避免为拿时长整段解码。
    if Path(path).suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as wf:
                rate = wf.getframerate()
                frames = wf.getnframes()
            if rate > 0 and frames > 0:
                return int(round(frames * 1000.0 / rate))
        except (wave.Error, OSError, EOFError):
            pass
    samples = _decode_audio_to_float32(path)
    return int(round(samples.shape[0] * 1000.0 / _TIMELINE_SAMPLE_RATE))


def probe_audio_duration_ms(path: str) -> int:
    """只读 ffmpeg 头信息获取时长，不整段解码；适合检查任意长度的参考音频。"""
    try:
        result = subprocess.run(
            ["ffmpeg", "-hide_banner", "-i", str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_NO_WINDOW,
        )
        text = result.stderr.decode("utf-8", errors="replace")
        match = re.search(
            r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text
        )
        if match:
            hours, minutes, seconds = match.groups()
            total_ms = int(
                round(
                    (int(hours) * 3600 + int(minutes) * 60 + float(seconds))
                    * 1000.0
                )
            )
            if total_ms > 0:
                return total_ms
    except Exception:
        pass
    return get_audio_duration_ms(path)


def change_tempo(input_path: str, output_path: str, factor: float) -> None:
    """用 FFmpeg atempo 变速而不改变音高。"""
    factor = max(0.5, min(100.0, float(factor)))
    filters = _atempo_filters(factor)
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    _run_ffmpeg(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(input_path),
            "-filter:a",
            ",".join(filters),
            "-vn",
            str(output_path),
        ]
    )


def trim_audio_tail(
    input_path: str,
    output_path: str,
    duration_ms: int,
    *,
    fade_ms: float = 30.0,
) -> None:
    """截断到指定时长，并在尾部做淡出，避免下一句开始时叠音。"""
    duration_s = max(0.001, int(duration_ms) / 1000.0)
    fade_s = min(max(0.0, float(fade_ms) / 1000.0), duration_s)
    filters = [f"atrim=end={duration_s:.6f}", "asetpts=PTS-STARTPTS"]
    if fade_s > 0.001:
        filters.append(
            f"afade=t=out:st={duration_s - fade_s:.6f}:d={fade_s:.6f}"
        )
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    _run_ffmpeg(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(input_path),
            "-filter:a",
            ",".join(filters),
            "-vn",
            str(output_path),
        ]
    )


def _soft_limit(
    samples: np.ndarray, ceiling_dbfs: float = _PEAK_CEILING_DBFS
) -> np.ndarray:
    if samples.size == 0:
        return samples
    ceiling = 10.0 ** (ceiling_dbfs / 20.0)
    peak = float(np.max(np.abs(samples)))
    if peak <= ceiling:
        return samples
    knee = ceiling * 0.85
    headroom = ceiling - knee
    mag = np.abs(samples)
    over = mag > knee
    if not np.any(over):
        return samples
    out = samples.copy()
    excess = (mag[over] - knee) / headroom
    out[over] = np.sign(samples[over]) * (knee + headroom * np.tanh(excess))
    return out


def normalize_speech_samples(
    samples: np.ndarray,
    sample_rate: int,
    *,
    target_dbfs: float = _TARGET_SPEECH_DBFS,
    peak_ceiling_dbfs: float = _PEAK_CEILING_DBFS,
) -> np.ndarray:
    """按活动语音 RMS 归一化单条配音，忽略首尾静音，避免放大底噪。"""
    if samples.size == 0:
        return samples
    frame_len = max(1, sample_rate // 50)
    n_frames = len(samples) // frame_len
    if n_frames > 0:
        trimmed = samples[: n_frames * frame_len].reshape(n_frames, frame_len, -1)
        frame_power = np.mean(trimmed * trimmed, axis=(1, 2))
    else:
        frame_power = np.array([float(np.mean(samples * samples))], dtype=np.float64)

    gate_power = 10.0 ** (_SILENCE_GATE_DBFS / 10.0)
    active = frame_power[frame_power > gate_power]
    if active.size == 0:
        return samples

    active_rms = math.sqrt(float(np.mean(active)))
    current_dbfs = 20.0 * math.log10(max(active_rms, 1e-9))
    gain_db = max(_MIN_GAIN_DB, min(_MAX_GAIN_DB, target_dbfs - current_dbfs))
    gain = 10.0 ** (gain_db / 20.0)
    return _soft_limit(samples * gain, ceiling_dbfs=peak_ceiling_dbfs)


def _write_timeline_audio(timeline: np.ndarray, output_path: str) -> None:
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    pcm16 = np.clip(np.round(timeline * 32767.0), -32768, 32767).astype("<i2")
    suffix = Path(output_path).suffix.lower().lstrip(".") or "wav"
    if suffix == "wav":
        with wave.open(str(output_path), "wb") as wf:
            wf.setnchannels(_TIMELINE_CHANNELS)
            wf.setsampwidth(2)
            wf.setframerate(_TIMELINE_SAMPLE_RATE)
            wf.writeframes(pcm16.tobytes())
        return

    encoders = {
        "mp3": "libmp3lame",
        "flac": "flac",
        "m4a": "aac",
        "aac": "aac",
        "ogg": "libvorbis",
        "opus": "libopus",
    }
    codec = encoders.get(suffix)
    if not codec:
        raise ValueError(f"不支持的音频输出格式：.{suffix}")
    _run_ffmpeg(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-f",
            "s16le",
            "-ar",
            str(_TIMELINE_SAMPLE_RATE),
            "-ac",
            str(_TIMELINE_CHANNELS),
            "-i",
            "pipe:0",
            "-c:a",
            codec,
            str(output_path),
        ],
        input_bytes=pcm16.tobytes(),
    )


def create_timeline_audio(
    segments: list[tuple[str, int]],
    output_path: str,
    duration_ms: int,
    volume: float = 1.0,
    *,
    normalize_loudness: bool = True,
) -> None:
    """把各条配音按起始时间叠加到整条配音轨。"""
    sr = _TIMELINE_SAMPLE_RATE
    ch = _TIMELINE_CHANNELS
    total_samples = max(1, int(round(max(duration_ms, 1) * sr / 1000.0)))
    timeline = np.zeros((total_samples, ch), dtype=np.float32)
    vol = max(0.0, float(volume))

    for audio_path, start_ms in segments:
        samples = _decode_audio_to_float32(audio_path, sample_rate=sr, channels=ch)
        if samples.shape[0] == 0:
            continue
        if normalize_loudness:
            samples = normalize_speech_samples(samples, sr)
        if vol != 1.0:
            samples = samples * vol
        start_idx = max(0, int(round(max(0, start_ms) * sr / 1000.0)))
        end_idx = start_idx + samples.shape[0]
        if end_idx > timeline.shape[0]:
            grown = np.zeros((end_idx, ch), dtype=np.float32)
            grown[: timeline.shape[0]] = timeline
            timeline = grown
        timeline[start_idx:end_idx] += samples

    timeline = _soft_limit(timeline, ceiling_dbfs=_PEAK_CEILING_DBFS)
    _write_timeline_audio(timeline, output_path)


@dataclass(frozen=True)
class MediaInfo:
    has_video: bool
    has_audio: bool


def probe_media(path: str) -> MediaInfo | None:
    """用 ffmpeg -i 的输出判断是否含视频/音频流（安装版只带 ffmpeg，无 ffprobe）。"""
    try:
        result = subprocess.run(
            ["ffmpeg", "-hide_banner", "-i", str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_NO_WINDOW,
        )
    except Exception:
        return None
    text = result.stderr.decode("utf-8", errors="replace")
    if not text:
        return None
    return MediaInfo(has_video="Video:" in text, has_audio="Audio:" in text)


def mux_dubbed_audio(
    video_path: str,
    audio_path: str,
    output_path: str,
    *,
    mix_original_audio: bool = False,
    duck_original_audio: bool = False,
    original_audio_volume: float = 0.25,
    dubbed_audio_volume: float = 1.0,
) -> None:
    """替换、混音或侧链闪避原声，把配音合入视频容器。"""
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    info = probe_media(video_path)
    has_video = info is not None and info.has_video
    mix = mix_original_audio and info is not None and info.has_audio

    cmd = ["ffmpeg", "-y", "-v", "error", "-i", video_path, "-i", audio_path]
    if mix and duck_original_audio:
        cmd += [
            "-filter_complex",
            f"[0:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={original_audio_volume}[orig];"
            f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={dubbed_audio_volume},asplit=2[dub][sc];"
            "[orig][sc]sidechaincompress=threshold=0.02:ratio=8:attack=20:release=300:makeup=1[ducked];"
            "[ducked][dub]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0,"
            "alimiter=limit=0.95:attack=5:release=50:level=false[a]",
        ]
        audio_map = "[a]"
    elif mix:
        cmd += [
            "-filter_complex",
            f"[0:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={original_audio_volume}[a0];"
            f"[1:a]aformat=sample_rates=48000:channel_layouts=stereo,volume={dubbed_audio_volume}[a1];"
            "[a0][a1]amix=inputs=2:duration=longest:dropout_transition=0:normalize=0,"
            "alimiter=limit=0.95:attack=5:release=50:level=false[a]",
        ]
        audio_map = "[a]"
    elif abs(dubbed_audio_volume - 1.0) > 1e-4:
        cmd += [
            "-filter_complex",
            f"[1:a]volume={dubbed_audio_volume},alimiter=limit=0.95:attack=5:release=50:level=false[a]",
        ]
        audio_map = "[a]"
    else:
        audio_map = "1:a:0"

    if has_video:
        cmd += [
            "-map",
            "0:v:0",
            "-map",
            audio_map,
            "-c:v",
            "copy",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-strict",
            "-2",
            "-movflags",
            "+faststart",
        ]
    else:
        cmd += ["-map", audio_map]
    cmd.append(output_path)
    _run_ffmpeg(cmd)


def _atempo_filters(factor: float) -> list[str]:
    filters: list[str] = []
    remaining = factor
    while remaining > 2.0:
        filters.append("atempo=2.0")
        remaining /= 2.0
    while remaining < 0.5:
        filters.append("atempo=0.5")
        remaining /= 0.5
    filters.append(f"atempo={remaining:.6f}")
    return filters
