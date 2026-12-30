"""OpenAI 兼容 TTS（/audio/speech），支持 OpenAI 及第三方兼容服务。"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import requests

from .base import SpeechProviderConfig, SynthesisRequest, SynthesisResult

OPENAI_TTS_DEFAULT_BASE = "https://api.openai.com/v1"
OPENAI_TTS_DEFAULT_MODEL = "tts-1"
OPENAI_TTS_DEFAULT_VOICE = "alloy"

# (显示名, voice)
OPENAI_TTS_VOICES: list[tuple[str, str]] = [
    ("Alloy · 中性均衡", "alloy"),
    ("Ash · 清晰男声", "ash"),
    ("Ballad · 柔和叙事", "ballad"),
    ("Coral · 热情女声", "coral"),
    ("Echo · 温和男声", "echo"),
    ("Fable · 讲故事", "fable"),
    ("Nova · 明亮女声", "nova"),
    ("Onyx · 低沉男声", "onyx"),
    ("Sage · 沉稳", "sage"),
    ("Shimmer · 轻柔女声", "shimmer"),
    ("Verse · 表现力", "verse"),
]
OPENAI_TTS_VOICE_IDS = {voice for _, voice in OPENAI_TTS_VOICES}
_OPENAI_TTS_FORMATS = ("mp3", "opus", "aac", "flac", "wav")


def _speech_url(base_url: str) -> str:
    base = (base_url or OPENAI_TTS_DEFAULT_BASE).strip().rstrip("/")
    if base.endswith("/audio/speech"):
        return base
    return f"{base}/audio/speech"


def _detail_from_payload(body) -> str:
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or "").strip()
            if message:
                return message[:500]
        if body.get("message"):
            return str(body["message"])[:500]
        try:
            return json.dumps(body, ensure_ascii=False)[:500]
        except Exception:
            return str(body)[:500]
    return str(body).strip()[:500] if body is not None else ""


def _error_detail(response) -> str:
    try:
        body = response.json()
    except Exception:
        return (response.text or "").strip()[:500]
    return _detail_from_payload(body) or (response.text or "").strip()[:500]


class OpenAITTSSynthesizer:
    """通过 OpenAI 兼容的 ``/audio/speech`` 接口合成语音。"""

    def __init__(self, config: SpeechProviderConfig):
        self.config = config

    def synthesize(self, request: SynthesisRequest) -> SynthesisResult:
        if request.clone_audio_path or request.clone_audio_text:
            raise ValueError("OpenAI 兼容 TTS 不支持声音克隆，请改用 IndexTTS 或 SiliconFlow")
        text = (request.text or "").strip()
        if not text:
            raise ValueError("配音文本为空")

        model = (self.config.model or OPENAI_TTS_DEFAULT_MODEL).strip()
        voice = (
            request.voice or self.config.voice or OPENAI_TTS_DEFAULT_VOICE
        ).strip()
        response_format = (self.config.response_format or "mp3").strip().lower()
        if response_format not in _OPENAI_TTS_FORMATS:
            response_format = "mp3"
        speed = max(0.25, min(4.0, float(self.config.speed or 1.0)))
        payload: dict[str, Any] = {
            "model": model,
            "input": text,
            "voice": voice,
            "response_format": response_format,
            "speed": speed,
        }
        api_key = (self.config.api_key or "").strip()
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        url = _speech_url(self.config.base_url)
        timeout = max(10, int(self.config.timeout or 90))

        last_error = ""
        response = None
        for attempt in range(2):
            try:
                response = requests.post(
                    url, headers=headers, json=payload, timeout=timeout
                )
            except requests.RequestException as exc:
                last_error = (
                    f"{last_error}；重试失败：{exc}" if last_error else f"OpenAI 兼容 TTS 请求失败：{exc}"
                )
                if attempt < 1:
                    time.sleep(1.0)
                    continue
                raise RuntimeError(last_error) from exc

            if response.status_code < 400:
                break
            detail = _error_detail(response)
            if response.status_code in (400, 401, 403, 404):
                if response.status_code in (401, 403):
                    raise ValueError(
                        f"OpenAI 兼容 TTS API Key 无效或无权限（HTTP {response.status_code}）：{detail}"
                    )
                raise RuntimeError(
                    f"OpenAI 兼容 TTS 请求失败（HTTP {response.status_code}）：{detail}"
                )
            last_error = (
                f"OpenAI 兼容 TTS 请求失败（HTTP {response.status_code}）：{detail}"
            )
            if attempt < 1:
                time.sleep(1.0)
                continue
            raise RuntimeError(last_error)

        if response is None:
            raise RuntimeError(last_error or "OpenAI 兼容 TTS 合成失败")
        content = response.content or b""
        content_type = (
            (response.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        )
        stripped = content.lstrip()
        # 代理/网关出错时常以 HTTP 200 返回 HTML 或 JSON 错误页，不能当音频写盘。
        if (
            "json" in content_type
            or content_type.startswith("text/")
            or content_type in ("application/xhtml+xml", "application/xml")
            or stripped.startswith((b"{", b"[", b"<"))
        ):
            detail = ""
            if stripped.startswith((b"{", b"[")):
                try:
                    body = json.loads(content.decode("utf-8", errors="replace"))
                    detail = _detail_from_payload(body)
                except Exception:
                    detail = ""
            if not detail:
                detail = content[:500].decode("utf-8", errors="replace").strip()
            raise RuntimeError(
                f"OpenAI 兼容 TTS 未返回音频：{detail or content[:500].decode('utf-8', errors='replace')}"
            )
        if not content:
            raise RuntimeError("OpenAI 兼容 TTS 返回了空音频")

        out_path = Path(request.output_path).with_suffix(f".{response_format}")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(content)
        return SynthesisResult(
            output_path=str(out_path),
            voice=voice,
            format=response_format,
            provider_metadata={"model": model, "url": url},
        )


__all__ = [
    "OPENAI_TTS_DEFAULT_BASE",
    "OPENAI_TTS_DEFAULT_MODEL",
    "OPENAI_TTS_DEFAULT_VOICE",
    "OPENAI_TTS_VOICE_IDS",
    "OPENAI_TTS_VOICES",
    "OpenAITTSSynthesizer",
]
