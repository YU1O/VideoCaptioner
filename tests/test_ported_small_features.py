import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.bk_asr.whisper_cpp import WhisperCppASR
from app.core.storage.cache_manager import KeyValueCacheStore
from app.core.storage.database import DatabaseManager
from app.core.utils.openai_utils import get_model_weight, get_openai_models
from app.thread.subtitle_thread import build_custom_prompt


class ModelListTest(unittest.TestCase):
    def test_model_weights(self):
        self.assertEqual(get_model_weight("gpt-5-mini"), 10)
        self.assertEqual(get_model_weight("claude-4-sonnet"), 10)
        self.assertEqual(get_model_weight("gemini-3-pro"), 10)
        self.assertEqual(get_model_weight("gpt-4o-mini"), 5)
        self.assertEqual(get_model_weight("deepseek-chat"), 3)
        self.assertEqual(get_model_weight("doubao-pro"), 3)
        self.assertEqual(get_model_weight("qwen2.5:7b"), 3)
        self.assertEqual(get_model_weight("llama3"), 0)

    def test_model_filter_and_sort(self):
        model_ids = [
            "llama3",
            "qwen2.5:7b",
            "deepseek-chat",
            "doubao-pro",
            "gpt-4o-mini",
            "gpt-4-turbo",
            "gemini-3-pro",
            "claude-4-sonnet",
            "gpt-5",
            "text-embedding-3-small",
            "whisper-1",
            "gpt-3.5-turbo",
        ]
        client = SimpleNamespace(
            models=SimpleNamespace(
                list=lambda: [SimpleNamespace(id=item) for item in model_ids]
            )
        )
        with patch(
            "app.core.utils.openai_utils.openai.OpenAI", return_value=client
        ):
            result = get_openai_models("https://example/v1", "key")

        self.assertEqual(
            result,
            [
                "claude-4-sonnet",
                "gemini-3-pro",
                "gpt-5",
                "gpt-4o-mini",
                "deepseek-chat",
                "doubao-pro",
                "qwen2.5:7b",
                "llama3",
            ],
        )


class KeyValueCacheStoreTest(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = KeyValueCacheStore(DatabaseManager(self.temp_dir.name))

    def tearDown(self):
        self.store.db_manager.close()
        self.temp_dir.cleanup()

    def test_roundtrip_and_expiry(self):
        self.store.set("flag", True)
        self.assertTrue(self.store.get("flag", default=False))

        self.store.set("expired", True, expire=-5)
        self.assertFalse(self.store.get("expired", default=False))
        self.store.set("alive", {"a": 1}, expire=60)
        self.assertEqual(self.store.get("alive"), {"a": 1})


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class FakeCache:
    def __init__(self):
        self.data = {}
        self.expires = {}

    def get(self, key, default=False):
        return self.data.get(key, default)

    def set(self, key, value, expire=None):
        self.data[key] = value
        self.expires[key] = expire


class VersionCheckerTest(unittest.TestCase):
    def setUp(self):
        import app.thread.version_checker_thread as vc_module

        self.vc_module = vc_module
        self.cache = FakeCache()
        self.patcher = patch.object(
            vc_module, "get_version_state_cache", return_value=self.cache
        )
        self.patcher.start()
        self.checker = vc_module.VersionChecker()

    def tearDown(self):
        self.patcher.stop()

    def test_legacy_api_schema_and_no_remote_code(self):
        payload = {
            "version": "v1.3.3",
            "force_update": False,
            "update_info": "old",
            "update_code": "import os; os._exit(0)",
            "download_url": "https://example/download",
            "announcement": {},
        }
        with patch.object(
            self.vc_module.requests,
            "get",
            return_value=FakeResponse(payload),
        ):
            data = self.checker.get_latest_version_info()

        self.assertTrue(data)
        self.assertEqual(self.checker.latest_version, "v1.3.3")
        self.assertFalse(self.checker.update_required)
        self.assertFalse(hasattr(self.checker, "execute_update_code"))
        self.assertFalse(hasattr(self.checker, "update_code"))

    def test_new_api_schema_emits_update_required(self):
        payload = {
            "latest_version": "v1.4.0",
            "update_required": True,
            "update_info": "new",
            "download_url": "https://example/new",
            "announcement": {},
        }
        received = []
        self.checker.newVersionAvailable.connect(
            lambda *args: received.append(args)
        )
        with patch.object(
            self.vc_module.requests,
            "get",
            return_value=FakeResponse(payload),
        ):
            self.checker.perform_check()

        self.assertEqual(
            received,
            [("v1.4.0", True, "new", "https://example/new")],
        )

    def test_legacy_history_unavailable_forces_update(self):
        payload = {
            "version": "v1.3.3",
            "force_update": False,
            "update_info": "",
            "download_url": "",
            "announcement": {},
            "history": [
                {"version": "v1.3.3", "available": False, "update_code": "x"}
            ],
        }
        with patch.object(
            self.vc_module.requests,
            "get",
            return_value=FakeResponse(payload),
        ):
            self.checker.get_latest_version_info()
        self.assertTrue(self.checker.update_required)

    def test_announcement_is_cached(self):
        today = datetime.today().strftime("%Y-%m-%d")
        self.checker.announcement = {
            "enabled": True,
            "content": "hello",
            "start_date": today,
            "end_date": today,
        }
        received = []
        self.checker.announcementAvailable.connect(received.append)
        self.checker.check_announcement()
        self.checker.check_announcement()
        self.assertEqual(received, ["hello"])
        self.assertTrue(any(key.startswith("announcement/shown_") for key in self.cache.data))


class SubtitlePromptTest(unittest.TestCase):
    def test_filename_context_prepended(self):
        prompt = build_custom_prompt(Path("D:/videos/demo.mp4"), "不要改语气")
        self.assertIn('file named "D:\\videos\\demo.mp4"', prompt.replace("/", "\\"))
        self.assertTrue(prompt.endswith("不要改语气\n"))


class WhisperCppPlatformTest(unittest.TestCase):
    def _build_command(self, platform_name):
        asr = object.__new__(WhisperCppASR)
        asr.whisper_cpp_path = "whisper-cli"
        asr.model_path = "ggml.bin"
        asr.language = "en"
        with patch(
            "app.core.bk_asr.whisper_cpp.sys.platform", platform_name
        ):
            return asr._build_command(
                Path("audio.wav"), Path("output.srt"), is_const_me_version=False
            )

    def test_darwin_keeps_gpu_enabled(self):
        self.assertNotIn("--no-gpu", self._build_command("darwin"))

    def test_non_darwin_disables_gpu(self):
        self.assertIn("--no-gpu", self._build_command("linux"))


if __name__ == "__main__":
    unittest.main()