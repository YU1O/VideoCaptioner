"""Google Gemini 云端 TTS（generateContent 音频输出，返回 24kHz PCM）。"""

from __future__ import annotations

import base64
import json
import time
import wave
from pathlib import Path
from typing import Any

import numpy as np
import requests

from .base import SpeechProviderConfig, SynthesisRequest, SynthesisResult

GEMINI_DEFAULT_BASE = "https://generativelanguage.googleapis.com/v1beta"
GEMINI_MODEL = "gemini-3.1-flash-tts-preview"
GEMINI_DEFAULT_VOICE = "Kore"

# (显示名, voiceName)
GEMINI_VOICES: list[tuple[str, str]] = [
    ("Kore · 沉稳清晰", "Kore"),
    ("Puck · 轻快活泼", "Puck"),
    ("Achird · 友好自然", "Achird"),
    ("Zephyr · 明亮清爽", "Zephyr"),
    ("Aoede · 轻快明亮", "Aoede"),
    ("Charon · 沉稳旁白", "Charon"),
    ("Fenrir · 低沉有力", "Fenrir"),
    ("Leda · 年轻明快", "Leda"),
    ("Orus · 坚定旁白", "Orus"),
    ("Sulafat · 温暖柔和", "Sulafat"),
    ("Callirrhoe · 轻松自然", "Callirrhoe"),
    ("Autonoe · 明亮均衡", "Autonoe"),
    ("Enceladus · 气声感", "Enceladus"),
    ("Iapetus · 清澈", "Iapetus"),
    ("Umbriel · 随和", "Umbriel"),
    ("Algieba · 平顺", "Algieba"),
    ("Despina · 柔和", "Despina"),
    ("Erinome · 清晰", "Erinome"),
    ("Algenib · 沙哑质感", "Algenib"),
    ("Rasalgethi · 信息感", "Rasalgethi"),
    ("Laomedeia · 活泼", "Laomedeia"),
    ("Achernar · 轻柔", "Achernar"),
    ("Alnilam · 坚定", "Alnilam"),
    ("Schedar · 平稳", "Schedar"),
    ("Gacrux · 成熟", "Gacrux"),
    ("Pulcherrima · 有冲劲", "Pulcherrima"),
    ("Zubenelgenubi · 休闲", "Zubenelgenubi"),
    ("Vindemiatrix · 温柔", "Vindemiatrix"),
    ("Sadachbia · 灵动", "Sadachbia"),
    ("Sadaltager · 知识感", "Sadaltager"),
]
GEMINI_VOICE_NAMES = {name for _, name in GEMINI_VOICES}


def normalize_gemini_voice(voice: str) -> str:
    text = (voice or "").strip()
    if not text:
        return ""
    for name in GEMINI_VOICE_NAMES:
        if text.lower() == name.lower():
            return name
    return text


class GeminiTTSSynthesizer:
    """Gemini TTS：无克隆能力，支持预置音色与自然语言风格提示。"""

    def __init__(self, config: SpeechProviderConfig):
        self.config = config

    def _url(self, model: str) -> str:
        base = (self.config.base_url or GEMINI_DEFAULT_BASE).strip().rstrip("/")
        model_name = (model or GEMINI_MODEL).strip()
        if model_name.startswith("models/"):
            model_name = model_name.split("/", 1)[1]
        return f"{base}/models/{model_name}:generateContent"

    def synthesize(self, request: SynthesisRequest) -> SynthesisResult:
        if request.clone_audio_path or request.clone_audio_text:
            raise ValueError("Gemini TTS 不支持声音克隆，请改用 IndexTTS 或 SiliconFlow")
        api_key = (self.config.api_key or "").strip()
        if not api_key:
            raise ValueError("Gemini TTS 需要 API Key，请先在配音页填写")
        text = (request.text or "").strip()
        if not text:
            raise ValueError("配音文本为空")
        model = (self.config.model or GEMINI_MODEL).strip()
        voice = normalize_gemini_voice(
            request.voice or self.config.voice or GEMINI_DEFAULT_VOICE
        )
        if voice not in GEMINI_VOICE_NAMES:
            raise ValueError(f"未知的 Gemini 音色：{voice}")

        style_prompt = (request.style_prompt or self.config.style_prompt or "").strip()
        prompt_text = (
            f"{style_prompt}\n\nTranscript:\n{text}" if style_prompt else text
        )
        payload: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": prompt_text}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "voiceConfig": {
                        "prebuiltVoiceConfig": {"voiceName": voice}
                    }
                },
            },
        }
        headers = {
            "x-goog-api-key": api_key,
            "Content-Type": "application/json",
        }
        url = self._url(model)
        timeout = max(15, int(self.config.timeout or 90))

        last_error = ""
        for attempt in range(3):
            try:
                response = requests.post(
                    url, headers=headers, json=payload, timeout=timeout
                )
            except requests.RequestException as exc:
                last_error = f"Gemini TTS 请求失败：{exc}"
                if attempt < 2:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise RuntimeError(last_error) from exc

            if response.status_code >= 400:
                detail = ""
                try:
                    body = response.json()
                    detail = str(
                        body.get("error", {}).get("message") or json.dumps(body, ensure_ascii=False)
                    )
                except Exception:
                    detail = (response.text or "").strip()
                detail = detail[:500]
                if response.status_code == 401:
                    raise ValueError("Gemini API Key 无效")
                if response.status_code in (403, 400, 404):
                    raise RuntimeError(
                        f"Gemini TTS 请求失败（HTTP {response.status_code}）：{detail}"
                    )
                last_error = f"Gemini TTS 请求失败（HTTP {response.status_code}）：{detail}"
                if attempt < 2:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise RuntimeError(last_error)

            try:
                body = response.json()
            except Exception:
                last_error = "Gemini TTS 返回了无法解析的响应"
                if attempt < 2:
                    continue
                raise RuntimeError(last_error)

            chunks, mime = _extract_audio_chunks(body)
            if not chunks:
                text_parts = _extract_text_parts(body)
                last_error = (
                    "Gemini TTS 未返回音频数据"
                    + (f"：{text_parts[:200]}" if text_parts else "")
                )
                if attempt < 2:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise RuntimeError(last_error)

            out_path = Path(request.output_path).with_suffix(".wav")
            out_path.parent.mkdir(parents=True, exist_ok=True)
            _write_audio_chunks(chunks, mime, out_path, gain=self.config.gain)
            return SynthesisResult(
                output_path=str(out_path),
                voice=voice,
                format="wav",
                provider_metadata={"model": model, "mime_type": mime},
            )

        raise RuntimeError(last_error or "Gemini TTS 合成失败")


def _extract_audio_chunks(body: dict) -> tuple[list[bytes], str]:
    chunks: list[bytes] = []
    mime = "audio/L16;rate=24000"
    candidates = body.get("candidates") or []
    for candidate in candidates:
        content = (candidate or {}).get("content") or {}
        for part in content.get("parts") or []:
            inline = part.get("inlineData") or part.get("inline_data")
            if not isinstance(inline, dict):
                continue
            data = inline.get("data")
            if not data:
                continue
            try:
                chunks.append(base64.b64decode(data))
            except Exception:
                continue
            if inline.get("mimeType") or inline.get("mime_type"):
                mime = str(inline.get("mimeType") or inline.get("mime_type"))
    return chunks, mime


def _extract_text_parts(body: dict) -> str:
    texts: list[str] = []
    for candidate in body.get("candidates") or []:
        content = (candidate or {}).get("content") or {}
        for part in content.get("parts") or []:
            if isinstance(part, dict) and part.get("text"):
                texts.append(str(part["text"]))
    if not texts:
        prompt_feedback = body.get("promptFeedback") or {}
        if prompt_feedback:
            texts.append(json.dumps(prompt_feedback, ensure_ascii=False))
    return "\n".join(texts)


def _parse_pcm_rate(mime: str) -> int:
    lowered = (mime or "").lower()
    if "rate=" in lowered:
        try:
            return int(lowered.split("rate=", 1)[1].split(";", 1)[0].split(",", 1)[0])
        except Exception:
            pass
    return 24000


def _write_audio_chunks(
    chunks: list[bytes], mime: str, out_path: Path, *, gain: float = 0.0
) -> None:
    raw = b"".join(chunks)
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
        if abs(float(gain or 0.0)) < 1e-4:
            out_path.write_bytes(raw)
            return
        # RIFF 头需要按实际 PCM 缩放写回；简单重新封装 PCM。
        try:
            with wave.open(str(_bytes_io(raw)), "rb") as wf:
                params = wf.getparams()
                frames = wf.readframes(wf.getnframes())
        except Exception:
            out_path.write_bytes(raw)
            return
        _write_pcm_wav(
            _apply_gain_bytes(frames, gain),
            out_path,
            params.framerate,
            params.nchannels,
        )
        return
    _write_pcm_wav(
        _apply_gain_bytes(raw, gain),
        out_path,
        _parse_pcm_rate(mime),
        1,
    )


def _bytes_io(data: bytes):
    import io

    return io.BytesIO(data)


def _apply_gain_bytes(pcm: bytes, gain_db: float) -> bytes:
    gain = float(gain_db or 0.0)
    if abs(gain) < 1e-4:
        return pcm
    usable = len(pcm) - (len(pcm) % 2)
    if usable <= 0:
        return pcm
    samples = np.frombuffer(pcm[:usable], dtype="<i2").astype(np.float32)
    factor = 10.0 ** (gain / 20.0)
    scaled = np.clip(np.round(samples * factor), -32768, 32767).astype("<i2")
    return scaled.tobytes() + pcm[usable:]


def _write_pcm_wav(pcm: bytes, out_path: Path, sample_rate: int, channels: int) -> None:
    usable = len(pcm) - (len(pcm) % 2)
    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(max(1, int(channels)))
        wf.setsampwidth(2)
        wf.setframerate(max(8000, int(sample_rate)))
        wf.writeframes(pcm[:usable])


def list_gemini_voices() -> list[tuple[str, str]]:
    return list(GEMINI_VOICES)
