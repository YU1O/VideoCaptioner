"""SiliconFlow CosyVoice2 云端配音，支持预设音色与参考音频克隆。"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path
from typing import Optional

import requests

from app.config import CACHE_PATH

from .base import SpeechProviderConfig, SynthesisRequest, SynthesisResult

SILICONFLOW_MODEL = "FunAudioLLM/CosyVoice2-0.5B"
SILICONFLOW_DEFAULT_BASE = "https://api.siliconflow.cn/v1"
SILICONFLOW_DEFAULT_VOICE = f"{SILICONFLOW_MODEL}:anna"

SILICONFLOW_VOICES: list[tuple[str, str]] = [
    ("Anna · 自然女声", f"{SILICONFLOW_MODEL}:anna"),
    ("Alex · 自然男声", f"{SILICONFLOW_MODEL}:alex"),
    ("Benjamin · 沉稳男声", f"{SILICONFLOW_MODEL}:benjamin"),
    ("Charles · 磁性男声", f"{SILICONFLOW_MODEL}:charles"),
    ("David · 欢快男声", f"{SILICONFLOW_MODEL}:david"),
    ("Bella · 热情女声", f"{SILICONFLOW_MODEL}:bella"),
    ("Claire · 温柔女声", f"{SILICONFLOW_MODEL}:claire"),
    ("Diana · 欢快女声", f"{SILICONFLOW_MODEL}:diana"),
]
SILICONFLOW_ALIASES = {
    "anna": "anna",
    "alex": "alex",
    "benjamin": "benjamin",
    "charles": "charles",
    "david": "david",
    "bella": "bella",
    "claire": "claire",
    "diana": "diana",
}
SILICONFLOW_VOICE_IDS = {voice for _, voice in SILICONFLOW_VOICES}


def normalize_siliconflow_voice(voice: str, model: str = SILICONFLOW_MODEL) -> str:
    """把 anna / FunAudioLLM/CosyVoice2-0.5B:anna 归一为完整音色 ID。"""
    text = (voice or "").strip()
    if not text:
        return ""
    lowered = text.lower()
    if lowered in SILICONFLOW_ALIASES:
        return f"{model or SILICONFLOW_MODEL}:{lowered}"
    if ":" not in text and "/" not in text:
        return f"{model or SILICONFLOW_MODEL}:{text}"
    return text


class VoiceCloneManager:
    """上传参考音频获得可复用的声音 URI（内存 + 本地 JSON 缓存）。"""

    _lock = threading.Lock()
    _memory: dict[str, str] = {}
    _loaded = False

    def __init__(self, api_key: str, base_url: str):
        self.api_key = (api_key or "").strip()
        self.base_url = (base_url or SILICONFLOW_DEFAULT_BASE).strip().rstrip("/")

    @classmethod
    def _cache_path(cls) -> Path:
        return Path(CACHE_PATH) / "tts_voice_uris.json"

    @classmethod
    def _load_cache(cls) -> None:
        if cls._loaded:
            return
        cls._loaded = True
        try:
            data = json.loads(cls._cache_path().read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cls._memory.update(
                    {str(key): str(value) for key, value in data.items() if value}
                )
        except Exception:
            pass

    @classmethod
    def _save_cache(cls) -> None:
        try:
            path = cls._cache_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(cls._memory, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def upload_voice(
        self,
        audio_path: str,
        text: str,
        model: str = SILICONFLOW_MODEL,
    ) -> str:
        audio_file = Path(audio_path)
        if not audio_file.is_file():
            raise FileNotFoundError(f"参考音频不存在：{audio_path}")
        transcript = (text or "").strip()
        if not transcript:
            raise ValueError("SiliconFlow 声音克隆需要提供参考音频对应的原文（参考文本）")
        if not self.api_key:
            raise ValueError("SiliconFlow 需要 API Key")

        file_hash = hashlib.md5(audio_file.read_bytes()).hexdigest()
        cache_key = hashlib.md5(
            f"{self.base_url}|{file_hash}|{transcript}|{model}".encode("utf-8")
        ).hexdigest()
        with self._lock:
            self._load_cache()
            cached = self._memory.get(cache_key)
        if cached:
            return cached

        url = f"{self.base_url}/uploads/audio/voice"
        headers = {"Authorization": f"Bearer {self.api_key}"}
        mime = {
            ".wav": "audio/wav",
            ".mp3": "audio/mpeg",
            ".flac": "audio/flac",
            ".opus": "audio/opus",
            ".ogg": "audio/ogg",
        }.get(audio_file.suffix.lower(), "application/octet-stream")
        data = {
            "model": model or SILICONFLOW_MODEL,
            "customName": "video_captioner",
            "text": transcript,
        }
        try:
            with audio_file.open("rb") as handle:
                response = requests.post(
                    url,
                    headers=headers,
                    files={"file": (audio_file.name, handle, mime)},
                    data=data,
                    timeout=60,
                )
        except requests.RequestException as exc:
            raise RuntimeError(f"SiliconFlow 上传参考音频失败：{exc}") from exc
        if response.status_code >= 400:
            detail = (response.text or "").strip()[:500]
            if response.status_code == 401:
                raise ValueError("SiliconFlow API Key 无效")
            raise RuntimeError(
                f"SiliconFlow 上传参考音频失败（HTTP {response.status_code}）：{detail}"
            )
        try:
            payload = response.json()
        except Exception as exc:
            raise RuntimeError("SiliconFlow 上传参考音频返回了无法解析的响应") from exc
        uri = str(payload.get("uri") or "").strip()
        if not uri:
            raise RuntimeError(f"SiliconFlow 未返回克隆音色 URI：{payload}")
        with self._lock:
            self._memory[cache_key] = uri
            self._save_cache()
        return uri


class SiliconFlowTTSSynthesizer:
    """通过 SiliconFlow /audio/speech 合成语音。"""

    def __init__(self, config: SpeechProviderConfig):
        self.config = config

    def _endpoint(self) -> str:
        base = (self.config.base_url or SILICONFLOW_DEFAULT_BASE).strip().rstrip("/")
        return f"{base}/audio/speech"

    def synthesize(self, request: SynthesisRequest) -> SynthesisResult:
        if not (self.config.api_key or "").strip():
            raise ValueError("SiliconFlow 需要 API Key，请先在配音页填写")
        text = (request.text or "").strip()
        if not text:
            raise ValueError("配音文本为空")

        model = (self.config.model or SILICONFLOW_MODEL).strip()
        voice = normalize_siliconflow_voice(
            request.voice or self.config.voice or SILICONFLOW_DEFAULT_VOICE,
            model,
        )

        if request.clone_audio_path:
            voice = VoiceCloneManager(
                self.config.api_key, self.config.base_url or SILICONFLOW_DEFAULT_BASE
            ).upload_voice(
                audio_path=request.clone_audio_path,
                text=request.clone_audio_text or "",
                model=model,
            )

        style_prompt = (request.style_prompt or self.config.style_prompt or "").strip()
        input_text = f"{style_prompt}<|endofprompt|>{text}" if style_prompt else text

        response_format = (self.config.response_format or "mp3").strip().lower()
        if response_format not in ("mp3", "opus", "wav", "pcm"):
            response_format = "mp3"
        sample_rate = int(self.config.sample_rate or 32000)
        if response_format == "mp3" and sample_rate not in (32000, 44100):
            sample_rate = 32000
        speed = max(0.25, min(4.0, float(self.config.speed or 1.0)))
        gain = max(-10.0, min(10.0, float(self.config.gain or 0.0)))

        payload = {
            "model": model,
            "input": input_text,
            "voice": voice,
            "response_format": response_format,
            "sample_rate": sample_rate,
            "speed": speed,
            "gain": gain,
            "stream": False,
        }
        headers = {
            "Authorization": f"Bearer {self.config.api_key.strip()}",
            "Content-Type": "application/json",
        }
        try:
            response = requests.post(
                self._endpoint(),
                headers=headers,
                json=payload,
                timeout=max(10, int(self.config.timeout or 90)),
            )
        except requests.RequestException as exc:
            raise RuntimeError(f"SiliconFlow 配音请求失败：{exc}") from exc
        if response.status_code >= 400:
            detail = (response.text or "").strip()[:500]
            if response.status_code == 401:
                raise ValueError("SiliconFlow API Key 无效")
            raise RuntimeError(
                f"SiliconFlow 配音失败（HTTP {response.status_code}）：{detail}"
            )
        content = response.content or b""
        if not content:
            raise RuntimeError("SiliconFlow 返回了空音频")

        suffix = f".{response_format}" if response_format != "pcm" else ".pcm"
        out_path = Path(request.output_path).with_suffix(suffix)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(content)
        return SynthesisResult(
            output_path=str(out_path),
            voice=voice,
            format=response_format,
            provider_metadata={
                "model": model,
                "voice_uri": voice if voice.startswith("speech:") else None,
            },
        )


def list_siliconflow_voices() -> list[tuple[str, str]]:
    return list(SILICONFLOW_VOICES)


def is_valid_siliconflow_voice(voice: str) -> bool:
    text = (voice or "").strip()
    if not text:
        return True
    if text in SILICONFLOW_VOICE_IDS or text.startswith("speech:"):
        return True
    if ":" in text:
        prefix, _, suffix = text.partition(":")
        return bool(prefix and suffix)
    return text.lower() in SILICONFLOW_ALIASES
