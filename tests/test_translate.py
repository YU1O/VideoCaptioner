import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.subtitle_processor.translate import BingTranslator, TranslatorType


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


if __name__ == "__main__":
    unittest.main()
