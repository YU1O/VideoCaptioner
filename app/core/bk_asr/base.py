import hashlib
import os
import threading
import wave
import zlib
from io import BytesIO
from typing import Optional, Union

from app.config import CACHE_PATH
from app.core.storage.cache_manager import CacheManager, is_cache_enabled
from app.core.utils.logger import setup_logger

from .asr_data import ASRData, ASRDataSeg

logger = setup_logger("asr")


class BaseASR:
    SUPPORTED_SOUND_FORMAT = ["flac", "m4a", "mp3", "wav"]
    _lock = threading.Lock()

    # 公共 ASR 服务限流：12 小时内最多 100 次、累计音频时长不超过 360 分钟
    RATE_LIMIT_MAX_CALLS = 100
    RATE_LIMIT_MAX_DURATION = 360 * 60
    RATE_LIMIT_TIME_WINDOW = 12 * 3600

    def __init__(
        self,
        audio_path: Optional[Union[str, bytes]] = None,
        use_cache: bool = False,
        need_word_time_stamp: bool = False,
    ):
        self.audio_path = audio_path
        self.file_binary = None
        self.use_cache = use_cache
        self.need_word_time_stamp = need_word_time_stamp
        self._set_data()
        self.cache_manager = CacheManager(str(CACHE_PATH))
        self.audio_duration = self._get_audio_duration()

    def _set_data(self):
        if isinstance(self.audio_path, bytes):
            self.file_binary = self.audio_path
        else:
            ext = self.audio_path.split(".")[-1].lower()
            assert (
                ext in self.SUPPORTED_SOUND_FORMAT
            ), f"Unsupported sound format: {ext}"
            assert os.path.exists(self.audio_path), f"File not found: {self.audio_path}"
            with open(self.audio_path, "rb") as f:
                self.file_binary = f.read()
        crc32_value = zlib.crc32(self.file_binary) & 0xFFFFFFFF
        self.crc32_hex = format(crc32_value, "08x")

    def _get_audio_duration(self) -> float:
        """获取音频时长（秒）。优先解析 WAV，失败时按 10 分钟估算以保留限流余量。"""
        if not self.file_binary:
            return 600.0
        try:
            with wave.open(BytesIO(self.file_binary), "rb") as wav_file:
                frame_rate = wav_file.getframerate()
                frames = wav_file.getnframes()
                if frame_rate > 0:
                    return frames / float(frame_rate)
        except Exception:
            pass
        return 600.0

    def run(self, callback=None, **kwargs) -> ASRData:
        cache_key = None
        if self.use_cache and is_cache_enabled():
            cache_key = self._get_key()
            cached_result = self.cache_manager.get_asr_result(
                cache_key, self.__class__.__name__
            )
            if cached_result:
                segments = self._make_segments(cached_result)

                return ASRData(segments)

        resp_data = self._run(callback, **kwargs)

        if self.use_cache and is_cache_enabled():
            if cache_key is None:
                cache_key = self._get_key()
            self.cache_manager.set_asr_result(
                cache_key, self.__class__.__name__, resp_data
            )

        segments = self._make_segments(resp_data)
        return ASRData(segments)

    def _get_key(self):
        """获取缓存key（默认包含音频 CRC32 与词级时间戳设置）"""
        word_timestamp = int(bool(getattr(self, "need_word_time_stamp", False)))
        return f"{self.crc32_hex}-wordts-{word_timestamp}"

    def _get_param_hash(self, params: list) -> str:
        """将引擎参数列表序列化为短哈希，用于组合缓存键。"""
        serialized = "|".join(str(item) for item in params)
        return hashlib.md5(serialized.encode("utf-8")).hexdigest()

    def _check_rate_limit(self) -> None:
        """检查公共 ASR 服务限流并记录本次调用。"""
        service_name = self.__class__.__name__
        allowed, reason = self.cache_manager.check_and_record_asr_rate_limit(
            service_name=service_name,
            audio_duration=self.audio_duration,
            max_calls=self.RATE_LIMIT_MAX_CALLS,
            max_duration=self.RATE_LIMIT_MAX_DURATION,
            window_seconds=self.RATE_LIMIT_TIME_WINDOW,
        )
        if allowed:
            return

        if reason == "duration":
            message = (
                f"{service_name} 识别时长已达上限"
                f"（12 小时内最多 {self.RATE_LIMIT_MAX_DURATION // 60} 分钟），"
                "请稍后重试或改用本地模型"
            )
        else:
            message = (
                f"{service_name} 调用次数已达上限"
                f"（12 小时内最多 {self.RATE_LIMIT_MAX_CALLS} 次），"
                "请稍后重试或改用本地模型"
            )
        logger.warning(message)
        raise RuntimeError(message)

    def _make_segments(self, resp_data: dict) -> list[ASRDataSeg]:
        """将响应数据转换为ASRDataSeg列表"""
        raise NotImplementedError(
            "_make_segments method must be implemented in subclass"
        )

    def _run(self, callback=None, **kwargs) -> dict:
        """运行ASR服务并返回响应数据"""
        raise NotImplementedError("_run method must be implemented in subclass")
