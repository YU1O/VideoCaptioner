import io
import sys
import tempfile
import unittest
import wave
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.bk_asr.base import BaseASR
from app.core.bk_asr.whisper_api import WhisperAPI
from app.core.storage.cache_manager import CacheManager, set_cache_enabled
from app.core.storage.models import ASRCache, ASRRateLimitRecord


def make_wav_bytes(duration_seconds: float = 1.5, sample_rate: int = 1000) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(b"\x00\x00" * int(duration_seconds * sample_rate))
    return buffer.getvalue()


class CacheManagerTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.manager = CacheManager(self.temp_dir.name)
        set_cache_enabled(True)

    def tearDown(self):
        set_cache_enabled(True)
        self.manager.db_manager.close()
        self.temp_dir.cleanup()

    def test_asr_cache_roundtrip_and_expiry(self):
        self.manager.set_asr_result("key-1", "DummyASR", {"text": "hello"})
        self.assertEqual(
            self.manager.get_asr_result("key-1", "DummyASR"), {"text": "hello"}
        )

        expired_time = datetime.utcnow() - timedelta(days=3)
        with self.manager.db_manager.get_session() as session:
            session.query(ASRCache).filter_by(
                crc32_hex="key-1", asr_type="DummyASR"
            ).update(
                {
                    ASRCache.created_at: expired_time,
                    ASRCache.updated_at: expired_time,
                }
            )
            session.commit()

        self.assertIsNone(self.manager.get_asr_result("key-1", "DummyASR"))
        with self.manager.db_manager.get_session() as session:
            count = (
                session.query(ASRCache)
                .filter_by(crc32_hex="key-1", asr_type="DummyASR")
                .count()
            )
            self.assertEqual(count, 0)

    def test_global_cache_switch(self):
        set_cache_enabled(False)
        self.manager.set_asr_result("key-off", "DummyASR", {"text": "off"})
        self.manager.set_llm_result("prompt", "result", "model")
        self.manager.set_translation("hello", "你好", "google")

        self.assertIsNone(self.manager.get_asr_result("key-off", "DummyASR"))
        self.assertIsNone(self.manager.get_llm_result("prompt", "model"))
        self.assertIsNone(self.manager.get_translation("hello", "google"))

        set_cache_enabled(True)
        self.manager.set_asr_result("key-on", "DummyASR", {"text": "on"})
        self.assertEqual(
            self.manager.get_asr_result("key-on", "DummyASR"), {"text": "on"}
        )

    def test_rate_limit_calls_duration_and_expiry(self):
        allowed, reason = self.manager.check_and_record_asr_rate_limit(
            "BcutASR", 30, max_calls=2, max_duration=100, window_seconds=3600
        )
        self.assertTrue(allowed)
        self.assertEqual(reason, "")

        allowed, reason = self.manager.check_and_record_asr_rate_limit(
            "BcutASR", 30, max_calls=2, max_duration=100, window_seconds=3600
        )
        self.assertTrue(allowed)

        allowed, reason = self.manager.check_and_record_asr_rate_limit(
            "BcutASR", 30, max_calls=2, max_duration=100, window_seconds=3600
        )
        self.assertFalse(allowed)
        self.assertEqual(reason, "calls")

        allowed, reason = self.manager.check_and_record_asr_rate_limit(
            "JianYingASR", 60, max_calls=10, max_duration=100, window_seconds=3600
        )
        self.assertTrue(allowed)
        allowed, reason = self.manager.check_and_record_asr_rate_limit(
            "JianYingASR", 50, max_calls=10, max_duration=100, window_seconds=3600
        )
        self.assertFalse(allowed)
        self.assertEqual(reason, "duration")

        old_time = datetime.utcnow() - timedelta(hours=2)
        with self.manager.db_manager.get_session() as session:
            session.query(ASRRateLimitRecord).filter_by(
                service_name="BcutASR"
            ).update({ASRRateLimitRecord.created_at: old_time})
            session.commit()

        allowed, reason = self.manager.check_and_record_asr_rate_limit(
            "BcutASR", 30, max_calls=2, max_duration=100, window_seconds=3600
        )
        self.assertTrue(allowed)
        self.assertEqual(reason, "")


class ASRCacheKeyTest(unittest.TestCase):
    def test_default_key_includes_word_timestamp(self):
        asr = object.__new__(BaseASR)
        asr.crc32_hex = "deadbeef"
        asr.need_word_time_stamp = False
        key_without_words = asr._get_key()

        asr.need_word_time_stamp = True
        key_with_words = asr._get_key()

        self.assertIn("deadbeef", key_without_words)
        self.assertNotEqual(key_without_words, key_with_words)

    def test_whisper_api_key_includes_timestamp_and_base_url(self):
        asr = object.__new__(WhisperAPI)
        asr.crc32_hex = "deadbeef"
        asr.model = "whisper-1"
        asr.language = "zh"
        asr.prompt = "prompt"
        asr.base_url = "https://a.example/v1"
        asr.need_word_time_stamp = False
        base_key = asr._get_key()

        asr.need_word_time_stamp = True
        self.assertNotEqual(base_key, asr._get_key())

        asr.need_word_time_stamp = False
        asr.base_url = "https://b.example/v1"
        self.assertNotEqual(base_key, asr._get_key())

    def test_audio_duration_from_wav_bytes(self):
        asr = object.__new__(BaseASR)
        asr.file_binary = make_wav_bytes(1.5)
        self.assertAlmostEqual(asr._get_audio_duration(), 1.5, places=3)


if __name__ == "__main__":
    unittest.main()