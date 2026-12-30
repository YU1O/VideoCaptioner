import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.subtitle_processor.translate import (
    BingTranslator,
    GoogleTranslator,
    TranslatorType,
)


BING_PAGE = (
    '<script>IG:"IG123"; data-iid="translator.5023"; '
    'params_AbusePreventionHelper=[1700000000000,"TOKEN123",3600000];</script>'
)


class FakeResponse:
    def __init__(self, text="", payload=None):
        self.text = text
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        if self._payload is None:
            raise ValueError("no json payload")
        return self._payload


class FakeSession:
    def __init__(self, post_sequences_by_host=None):
        self.post_sequences_by_host = {
            host: list(sequence)
            for host, sequence in (post_sequences_by_host or {}).items()
        }
        self.get_urls = []
        self.post_urls = []

    def get(self, url, **kwargs):
        self.get_urls.append(url)
        return FakeResponse(text=BING_PAGE)

    def post(self, url, **kwargs):
        host = url.split("/")[2]
        self.post_urls.append(url)
        sequence = self.post_sequences_by_host[host]
        item = sequence.pop(0) if len(sequence) > 1 else sequence[0]
        if isinstance(item, Exception):
            raise item
        return item


class FakeCacheManager:
    def __init__(self):
        self.stored = []

    def get_translation(self, text, translator_type, **kwargs):
        return None

    def set_translation(self, text, translated_text, translator_type, **kwargs):
        self.stored.append((text, translated_text, translator_type, kwargs))


def success_payload(text):
    return FakeResponse(
        text="ok",
        payload=[{"translations": [{"text": text}]}],
    )


class BingSessionTest(unittest.TestCase):
    def test_refreshes_once_when_first_response_empty(self):
        session = FakeSession(
            {
                "www.bing.com": [
                    FakeResponse(text=""),
                    success_payload("你好"),
                ]
            }
        )
        bing = BingTranslator._BingSession(session, timeout=5, host="www.bing.com")

        self.assertEqual(bing.translate("hello", "zh-Hans"), "你好")
        self.assertEqual(len(session.get_urls), 2)
        self.assertEqual(len(session.post_urls), 2)
        self.assertEqual(session.post_urls[1].split("/")[2], "www.bing.com")

    def test_parse_credentials_and_send_token_key(self):
        captured = {}

        class CapturingSession(FakeSession):
            def post(self, url, **kwargs):
                captured["url"] = url
                captured.update(kwargs)
                return success_payload("你好")

        session = CapturingSession({"www.bing.com": []})
        bing = BingTranslator._BingSession(session, timeout=5, host="www.bing.com")

        self.assertEqual(bing.ig, "IG123")
        self.assertEqual(bing.iid, "translator.5023")
        self.assertEqual(bing.key, "1700000000000")
        self.assertEqual(bing.token, "TOKEN123")
        self.assertEqual(bing.translate("hello", "zh-Hans"), "你好")
        self.assertEqual(captured["data"]["to"], "zh-Hans")
        self.assertEqual(captured["data"]["token"], "TOKEN123")
        self.assertEqual(captured["data"]["key"], "1700000000000")
        self.assertIn("IG=IG123", captured["url"])


class BingTranslatorTest(unittest.TestCase):
    def make_translator(self, session):
        translator = object.__new__(BingTranslator)
        translator.session = session
        translator.timeout = 5
        translator.target_language = "简体中文"
        translator.lang_map = {"简体中文": "zh-Hans"}
        translator.last_error = ""
        translator.cache_manager = FakeCacheManager()
        return translator

    def test_host_fallback_to_cn_bing_when_www_returns_empty(self):
        session = FakeSession(
            {
                "www.bing.com": [FakeResponse(text="")],
                "cn.bing.com": [success_payload("你好")],
            }
        )
        translator = self.make_translator(session)

        translator._init_session()

        self.assertEqual(translator._bing.host, "cn.bing.com")
        self.assertTrue(any("www.bing.com" in url for url in session.get_urls))
        self.assertTrue(any("cn.bing.com" in url for url in session.get_urls))

    def test_translate_chunk_uses_cache_and_maps_language(self):
        session = FakeSession({"www.bing.com": [success_payload("你好")]})
        translator = self.make_translator(session)
        translator._init_session()
        post_count_before = len(session.post_urls)

        result = translator._translate_chunk({"1": "hello"})

        self.assertEqual(result, {"1": "你好"})
        self.assertEqual(len(translator.cache_manager.stored), 1)
        text, translated, translator_type, kwargs = translator.cache_manager.stored[0]
        self.assertEqual(text, "hello")
        self.assertEqual(translated, "你好")
        self.assertEqual(translator_type, TranslatorType.BING.value)
        self.assertEqual(kwargs["target_language"], "zh-Hans")
        self.assertEqual(len(session.post_urls), post_count_before + 1)

    def test_empty_translation_raises_and_is_not_cached(self):
        translator = self.make_translator(FakeSession({}))
        translator._bing = SimpleNamespace(
            translate=lambda text, target_lang: ""
        )

        with self.assertRaises(RuntimeError):
            translator._translate_chunk({"1": "hello"})
        self.assertEqual(translator.cache_manager.stored, [])


class GoogleTranslatorTest(unittest.TestCase):
    def make_translator(self, session):
        translator = object.__new__(GoogleTranslator)
        translator.session = session
        translator.api_endpoint = (
            "https://translate.googleapis.com/translate_a/single"
        )
        translator.endpoint = "https://translate.google.com/m"
        translator.headers = {"User-Agent": "test"}
        translator.timeout = 5
        translator.target_language = "简体中文"
        translator.lang_map = {"简体中文": "zh-CN"}
        translator.last_error = ""
        translator.cache_manager = FakeCacheManager()
        return translator

    def test_gtx_success_skips_mobile_fallback(self):
        class Session:
            def __init__(self):
                self.urls = []

            def get(self, url, **kwargs):
                self.urls.append(url)
                return FakeResponse(
                    text="ok",
                    payload=[
                        [
                            ["你好", "hello", None, None, 10],
                            ["世界", "world", None, None, 10],
                        ]
                    ],
                )

        session = Session()
        translator = self.make_translator(session)
        result = translator._translate_chunk({"1": "hello world"})
        self.assertEqual(result, {"1": "你好世界"})
        self.assertEqual(len(session.urls), 1)
        self.assertIn("translate_a/single", session.urls[0])
        self.assertEqual(len(translator.cache_manager.stored), 1)
        self.assertEqual(
            translator.cache_manager.stored[0][2], TranslatorType.GOOGLE.value
        )

    def test_gtx_failure_falls_back_to_mobile_html(self):
        class Session:
            def __init__(self):
                self.urls = []

            def get(self, url, **kwargs):
                self.urls.append(url)
                if "translate_a/single" in url:
                    raise RuntimeError("gtx blocked")
                return FakeResponse(
                    text='<div class="t0">你好 &amp; 世界</div>'
                )

        session = Session()
        translator = self.make_translator(session)
        result = translator._translate_chunk({"1": "hello"})
        self.assertEqual(result, {"1": "你好 & 世界"})
        self.assertEqual(len(session.urls), 2)
        self.assertTrue(session.urls[1].startswith(translator.endpoint))

    def test_empty_result_returns_error_and_is_not_cached(self):
        class Session:
            def get(self, url, **kwargs):
                if "translate_a/single" in url:
                    return FakeResponse(text="ok", payload=[[["", "", None, None, 10]]])
                return FakeResponse(text="")

        translator = self.make_translator(Session())
        result = translator._translate_chunk({"1": "hello"})
        self.assertEqual(result, {"1": "ERROR"})
        self.assertEqual(translator.cache_manager.stored, [])
        self.assertTrue(translator.last_error)


class TranslationFailureAccountingTest(unittest.TestCase):
    def test_empty_translations_count_as_failures_and_include_last_error(self):
        from concurrent.futures import ThreadPoolExecutor

        from app.core.subtitle_processor.translate import BaseTranslator

        class EmptyTranslator(BaseTranslator):
            def _translate_chunk(self, subtitle_chunk):
                return {key: "" for key in subtitle_chunk}

        translator = object.__new__(EmptyTranslator)
        translator.executor = ThreadPoolExecutor(max_workers=1)
        translator.is_running = True
        translator.retry_times = 1
        translator.update_callback = None
        translator.last_error = "上游返回空结果"
        try:
            with self.assertRaisesRegex(RuntimeError, "上游返回空结果"):
                translator._parallel_translate([{"1": "hello", "2": "world"}])
        finally:
            translator.executor.shutdown()


if __name__ == "__main__":
    unittest.main()
