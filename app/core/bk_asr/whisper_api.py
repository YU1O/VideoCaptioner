import os
from typing import Optional

from openai import OpenAI

from app.core.llm.base_url import normalize_base_url
from ..utils.logger import setup_logger
from .asr_data import ASRData, ASRDataSeg
from .base import BaseASR

logger = setup_logger("whisper_api")


class WhisperAPI(BaseASR):
    def __init__(
        self,
        audio_path: str,
        whisper_model: str,
        need_word_time_stamp: bool = False,
        language: str = "zh",
        prompt: str = "",
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        use_cache: bool = False,
    ):
        """
        初始化 Whisper API

        Args:
            audio_path: 音频文件路径
            model: 模型名称
            language: 语言代码,默认中文
            prompt: 提示词
            base_url: API基础URL,可选
            api_key: API密钥,可选
            use_cache: 是否使用缓存
        """
        super().__init__(audio_path, use_cache)

        # 优先使用传入的参数,否则使用环境变量
        self.base_url = normalize_base_url(base_url) if base_url else base_url
        self.api_key = (api_key or "").strip()

        if not self.base_url or not self.api_key:
            raise ValueError("必须设置 OPENAI_BASE_URL 和 OPENAI_API_KEY")

        self.model = whisper_model
        self.language = language
        self.prompt = prompt
        self.need_word_time_stamp = need_word_time_stamp

        logger.info(
            f"初始化 WhisperCppASR: model={whisper_model}, language={language}, prompt={prompt}"
        )
        self.client = OpenAI(base_url=self.base_url, api_key=self.api_key)

    def _run(self, callback=None) -> dict:
        """执行语音识别"""
        return self._submit()

    def _make_segments(self, resp_data: dict) -> list[ASRDataSeg]:
        """从响应数据构建语音片段"""
        words = resp_data.get("words") or []
        segments = resp_data.get("segments") or []
        if self.need_word_time_stamp and words:
            return [
                ASRDataSeg(
                    text=word["word"],
                    start_time=int(float(word["start"]) * 1000),
                    end_time=int(float(word["end"]) * 1000),
                )
                for word in words
            ]
        if segments:
            return [
                ASRDataSeg(
                    text=seg["text"].strip(),
                    start_time=int(float(seg["start"]) * 1000),
                    end_time=int(float(seg["end"]) * 1000),
                )
                for seg in segments
            ]
        if words:
            return [
                ASRDataSeg(
                    text=word["word"],
                    start_time=int(float(word["start"]) * 1000),
                    end_time=int(float(word["end"]) * 1000),
                )
                for word in words
            ]
        # 部分 OpenAI 兼容端点（如 SiliconFlow SenseVoiceSmall / gpt-4o-transcribe）
        # 只返回顶层 text（不含 segments）；用上报时长兜底为单段，避免 KeyError。
        text = str(resp_data.get("text") or "").strip()
        if not text:
            return []
        duration_sec = resp_data.get("duration")
        if duration_sec is None and isinstance(resp_data.get("usage"), dict):
            duration_sec = resp_data["usage"].get("seconds")
        try:
            end_ms = max(1000, int(float(duration_sec) * 1000)) if duration_sec else 3000
        except (TypeError, ValueError):
            end_ms = 3000
        return [ASRDataSeg(text=text, start_time=0, end_time=end_ms)]

    def _get_key(self) -> str:
        """获取缓存键值（包含影响识别结果的全部参数）"""
        return (
            f"{self.crc32_hex}-"
            f"{self._get_param_hash([self.model, self.language, self.prompt, self.base_url, int(bool(self.need_word_time_stamp))])}"
        )

    def _submit(self) -> dict:
        """提交音频进行识别"""
        try:
            if self.language == "zh" and not self.prompt:
                self.prompt = "你好，我们需要使用简体中文，以下是普通话的句子。"
            args = {}
            if self.need_word_time_stamp and "groq" not in self.base_url:
                args["timestamp_granularities"] = ["word", "segment"]
            # 空字符串表示自动检测，不传 language 参数让 API 自行判断
            if self.language:
                args["language"] = self.language
            logger.info("开始识别音频...")
            raw = self.file_binary or b""
            if raw[:4] == b"RIFF" and raw[8:12] == b"WAVE":
                file_tuple = ("audio.wav", raw, "audio/wav")
            else:
                file_tuple = ("audio.mp3", raw, "audio/mpeg")
            completion = self.client.audio.transcriptions.create(
                model=self.model,
                temperature=0,
                response_format="verbose_json",
                file=file_tuple,
                prompt=self.prompt,
                **args,
            )
            logger.info("音频识别完成")
            if isinstance(completion, str):
                raise ValueError(
                    "WhisperAPI returned type error, please check your base URL."
                )
            return completion.to_dict()
        except Exception as e:
            logger.exception(f"音频识别失败: {str(e)}")
            raise e
