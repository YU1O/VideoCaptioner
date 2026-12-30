"""Microsoft Edge 在线朗读配音（edge-tts，免费、无需 API Key）。"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

from .base import SpeechProviderConfig, SynthesisRequest, SynthesisResult

# 常用音色（label, voice_id）
EDGE_VOICES: list[tuple[str, str]] = [
    ("晓晓 · 女声 · 普通话", "zh-CN-XiaoxiaoNeural"),
    ("晓伊 · 女声 · 普通话", "zh-CN-XiaoyiNeural"),
    ("云希 · 男声 · 普通话", "zh-CN-YunxiNeural"),
    ("云健 · 男声 · 普通话", "zh-CN-YunjianNeural"),
    ("云扬 · 男声 · 普通话", "zh-CN-YunyangNeural"),
    ("云夏 · 男童 · 普通话", "zh-CN-YunxiaNeural"),
    ("晓佳 · 女声 · 粤语", "zh-HK-HiuGaaiNeural"),
    ("雲龍 · 男声 · 粤语", "zh-HK-WanLungNeural"),
    ("晓臻 · 女声 · 台湾", "zh-TW-HsiaoChenNeural"),
    ("云哲 · 男声 · 台湾", "zh-TW-YunJheNeural"),
    ("Jenny · 女声 · 英语（美）", "en-US-JennyNeural"),
    ("Aria · 女声 · 英语（美）", "en-US-AriaNeural"),
    ("Ava · 女声 · 英语（美）", "en-US-AvaNeural"),
    ("Guy · 男声 · 英语（美）", "en-US-GuyNeural"),
    ("Andrew · 男声 · 英语（美）", "en-US-AndrewNeural"),
    ("Sonia · 女声 · 英语（英）", "en-GB-SoniaNeural"),
    ("Ryan · 男声 · 英语（英）", "en-GB-RyanNeural"),
    ("Thomas · 男声 · 英语（英）", "en-GB-ThomasNeural"),
]
EDGE_VOICE_IDS = {voice for _, voice in EDGE_VOICES}


class EdgeTTSSynthesizer:
    """通过非官方 Edge 朗读接口合成，不需要 Key，也不支持克隆。"""

    DEFAULT_VOICE = "zh-CN-XiaoxiaoNeural"

    def __init__(self, config: SpeechProviderConfig):
        self.config = config

    def synthesize(self, request: SynthesisRequest) -> SynthesisResult:
        if request.clone_audio_path or request.clone_audio_text:
            raise ValueError("Edge TTS 不支持声音克隆，请改用本地 IndexTTS")
        text = (request.text or "").strip()
        if not text:
            raise ValueError("配音文本为空")
        voice = request.voice or self.config.voice or self.DEFAULT_VOICE
        path = Path(request.output_path).with_suffix(".mp3")
        path.parent.mkdir(parents=True, exist_ok=True)
        last_error: Exception | None = None
        for attempt in range(3):
            path.unlink(missing_ok=True)
            try:
                asyncio.run(self._save(text, voice, path))
                if path.exists() and path.stat().st_size > 0:
                    break
                last_error = RuntimeError("Edge TTS 返回了空音频")
            except Exception as exc:  # noqa: BLE001
                last_error = exc
        else:
            raise RuntimeError(f"Edge TTS 合成失败：{last_error}")
        return SynthesisResult(
            output_path=str(path),
            voice=voice,
            format="mp3",
            provider_metadata={
                "rate": self._edge_rate(),
                "volume": self._edge_volume(),
                "pitch": "+0Hz",
            },
        )

    async def _save(self, text: str, voice: str, path: Path) -> None:
        import edge_tts

        communicate = edge_tts.Communicate(
            text=text,
            voice=voice,
            rate=self._edge_rate(),
            volume=self._edge_volume(),
            pitch="+0Hz",
            connect_timeout=min(self.config.timeout, 30),
            receive_timeout=self.config.timeout,
        )
        await communicate.save(str(path))

    def _edge_rate(self) -> str:
        percent = round((self.config.speed - 1.0) * 100)
        percent = max(-50, min(100, percent))
        return f"{percent:+d}%"

    def _edge_volume(self) -> str:
        percent = round(self.config.gain)
        percent = max(-50, min(50, percent))
        return f"{percent:+d}%"
