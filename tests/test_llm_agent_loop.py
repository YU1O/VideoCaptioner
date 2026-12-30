import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.subtitle_processor.optimize import (
    LLMFatalError,
    MAX_STEPS as OPTIMIZE_MAX_STEPS,
    SubtitleOptimizer,
)
from app.core.subtitle_processor.split import (
    MAX_SPLIT_STEPS,
    SubtitleSplitter,
    _validate_split_result,
)
from app.core.subtitle_processor.translate import OpenAITranslator


class FakeResponse:
    def __init__(self, content):
        self.choices = [SimpleNamespace(message=SimpleNamespace(content=content))]


class FakeCompletions:
    def __init__(self, contents):
        self.contents = list(contents)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if not self.contents:
            raise AssertionError("Fake client ran out of responses")
        return FakeResponse(self.contents.pop(0))


class FakeClient:
    def __init__(self, contents):
        self.chat = SimpleNamespace(completions=FakeCompletions(contents))


class FakeCacheManager:
    def __init__(self, cached_value=None):
        self.cached_value = cached_value
        self.stored = {}

    def get_llm_result(self, prompt, model_name=None, **kwargs):
        return self.cached_value

    def set_llm_result(self, prompt, result, model_name=None, **kwargs):
        self.stored[prompt] = result


def make_optimizer(client):
    optimizer = object.__new__(SubtitleOptimizer)
    optimizer.model = "test-model"
    optimizer.temperature = 0.2
    optimizer.timeout = 5
    optimizer.custom_prompt = ""
    optimizer.client = client
    optimizer.update_callback = None
    return optimizer


def make_splitter(client, max_word_count_cjk=6, max_word_count_english=4):
    splitter = object.__new__(SubtitleSplitter)
    splitter.model = "test-model"
    splitter.temperature = 0.4
    splitter.timeout = 5
    splitter.max_word_count_cjk = max_word_count_cjk
    splitter.max_word_count_english = max_word_count_english
    splitter.client = client
    return splitter


class OptimizeAgentLoopTest(unittest.TestCase):
    def test_missing_keys_feedback_then_succeeds(self):
        client = FakeClient(
            [
                '{"1": "hello world"}',
                '{"1": "hello world", "2": "this is a test"}',
            ]
        )
        optimizer = make_optimizer(client)

        with patch("app.core.subtitle_processor.optimize.log_llm_response"):
            result = optimizer.agent_loop(
                {"1": "hello world", "2": "this is a test"}
            )

        self.assertEqual(result, {"1": "hello world", "2": "this is a test"})
        calls = client.chat.completions.calls
        self.assertEqual(len(calls), 2)
        feedback = calls[1]["messages"][-1]["content"]
        self.assertIn("only fixes the flagged lines", feedback)
        self.assertIn("'2'", feedback)
        self.assertNotIn("'1'", feedback)

    def test_excessive_change_feedback_then_succeeds(self):
        original = (
            "This is a long original sentence that should remain almost the same "
            "after optimization."
        )
        client = FakeClient(
            [
                '{"1": "Completely unrelated rewritten content with nothing in common."}',
                '{"1": "This is a long original sentence that should remain almost the same after optimization."}',
            ]
        )
        optimizer = make_optimizer(client)

        with patch("app.core.subtitle_processor.optimize.log_llm_response"):
            result = optimizer.agent_loop({"1": original})

        self.assertEqual(result["1"], original)
        calls = client.chat.completions.calls
        self.assertEqual(len(calls), 2)
        feedback = calls[1]["messages"][-1]["content"]
        self.assertIn("previous attempt was flagged", feedback)
        self.assertIn("'1'", feedback)

    def test_only_failed_lines_are_retried(self):
        client = FakeClient(
            [
                '{"1": "hello world", "2": "not related at all"}',
                '{"2": "this is a test"}',
            ]
        )
        optimizer = make_optimizer(client)

        with patch("app.core.subtitle_processor.optimize.log_llm_response"):
            result = optimizer.agent_loop(
                {"1": "hello world", "2": "this is a test"}
            )

        self.assertEqual(result, {"1": "hello world", "2": "this is a test"})
        second_prompt = client.chat.completions.calls[1]["messages"][-1]["content"]
        self.assertIn("'2'", second_prompt)
        self.assertNotIn("'1'", second_prompt)

    def test_filler_removal_is_valid(self):
        valid, _ = SubtitleOptimizer._line_is_valid(
            "This is a very long original sentence.",
            "This is a long original sentence.",
        )
        self.assertTrue(valid)

    def test_new_content_is_rejected(self):
        valid, reason = SubtitleOptimizer._line_is_valid(
            "hello world", "hello world this is new content"
        )
        self.assertFalse(valid)
        self.assertIn("new content", reason)

    def test_fatal_llm_error_aborts(self):
        class FatalCompletions:
            def create(self, **kwargs):
                raise RuntimeError("402 Insufficient balance")

        fatal_client = SimpleNamespace(
            chat=SimpleNamespace(completions=FatalCompletions())
        )
        optimizer = make_optimizer(fatal_client)
        with self.assertRaises(LLMFatalError):
            optimizer._request_optimization({"1": "hello world"})

    def test_max_steps_returns_last_result(self):
        client = FakeClient(['{"1": "zzzzzzzzzzzz"}'] * OPTIMIZE_MAX_STEPS)
        optimizer = make_optimizer(client)

        with patch("app.core.subtitle_processor.optimize.log_llm_response"):
            result = optimizer.agent_loop({"1": "hello world"})

        self.assertEqual(len(client.chat.completions.calls), OPTIMIZE_MAX_STEPS)
        self.assertIn("1", result)

    def test_invalid_cached_result_is_ignored(self):
        client = FakeClient(['{"1": "hello world"}'])
        optimizer = make_optimizer(client)
        optimizer.cache_manager = FakeCacheManager(cached_value='{"1": "zzzzzzzzzzzz"}')

        with patch("app.core.subtitle_processor.optimize.log_llm_response"):
            result = optimizer._optimize_chunk({"1": "hello world"})

        self.assertEqual(result, {"1": "hello world"})
        self.assertEqual(len(client.chat.completions.calls), 1)
        self.assertTrue(optimizer.cache_manager.stored)


class SplitValidationTest(unittest.TestCase):
    def test_valid_split(self):
        valid, error = _validate_split_result(
            "今天天气很好我们一起出去玩",
            ["今天天气很好", "我们一起出去玩"],
            max_word_count_cjk=7,
            max_word_count_english=4,
        )
        self.assertTrue(valid)
        self.assertEqual(error, "")

    def test_content_modified(self):
        valid, error = _validate_split_result(
            "今天天气很好我们一起出去玩",
            ["今天天气不错", "我们一起出去玩"],
            max_word_count_cjk=7,
            max_word_count_english=4,
        )
        self.assertFalse(valid)
        self.assertIn("Content modified", error)

    def test_length_violation(self):
        valid, error = _validate_split_result(
            "今天天气很好我们一起出去玩",
            ["今天天气很好我们一起出去玩"],
            max_word_count_cjk=7,
            max_word_count_english=4,
        )
        self.assertFalse(valid)
        self.assertIn("Length violations", error)
        self.assertIn("7 limit", error)

    def test_empty_result(self):
        valid, error = _validate_split_result("hello", [], 7, 4)
        self.assertFalse(valid)
        self.assertIn("No segments found", error)


class SplitAgentLoopTest(unittest.TestCase):
    def test_feedback_then_succeeds(self):
        text = "今天天气很好我们一起出去玩"
        client = FakeClient(
            [
                "今天天气不错<br>我们一起出去玩",
                "今天天气很好<br>我们一起出去玩",
            ]
        )
        splitter = make_splitter(client, max_word_count_cjk=7)

        with patch("app.core.subtitle_processor.split.log_llm_response"):
            result = splitter._split_with_agent_loop(text, "sys", "user")

        self.assertEqual(result, ["今天天气很好", "我们一起出去玩"])
        calls = client.chat.completions.calls
        self.assertEqual(len(calls), 2)
        feedback = calls[1]["messages"][-1]["content"]
        self.assertIn("Error:", feedback)
        self.assertIn("Content modified", feedback)
        self.assertIn("COMPLETE corrected text", feedback)
        self.assertEqual(calls[1]["messages"][-2]["role"], "assistant")
        self.assertEqual(calls[1]["messages"][-2]["content"], "今天天气不错<br>我们一起出去玩")

    def test_length_violation_feedback(self):
        text = "今天天气很好我们一起出去玩"
        client = FakeClient(
            [
                "今天天气很好我们一起出去玩",
                "今天天气很好<br>我们一起出去玩",
            ]
        )
        splitter = make_splitter(client, max_word_count_cjk=7)

        with patch("app.core.subtitle_processor.split.log_llm_response"):
            result = splitter._split_with_agent_loop(text, "sys", "user")

        self.assertEqual(result, ["今天天气很好", "我们一起出去玩"])
        feedback = client.chat.completions.calls[1]["messages"][-1]["content"]
        self.assertIn("Length violations", feedback)

    def test_max_steps_returns_last_result(self):
        text = "今天天气很好我们一起出去玩"
        client = FakeClient(["今天天气不错<br>我们一起出去玩"] * MAX_SPLIT_STEPS)
        splitter = make_splitter(client, max_word_count_cjk=7)

        with patch("app.core.subtitle_processor.split.log_llm_response"):
            result = splitter._split_with_agent_loop(text, "sys", "user")

        self.assertEqual(len(client.chat.completions.calls), MAX_SPLIT_STEPS)
        self.assertEqual(result, ["今天天气不错", "我们一起出去玩"])


class TranslateAgentLoopTest(unittest.TestCase):
    def make_translator(self, client, is_reflect=False):
        translator = object.__new__(OpenAITranslator)
        translator.model = "test-model"
        translator.temperature = 0.7
        translator.timeout = 5
        translator.is_reflect = is_reflect
        translator.client = client
        return translator

    def test_missing_keys_feedback_then_succeeds(self):
        client = FakeClient(
            [
                '{"1": "你好"}',
                '{"1": "你好", "2": "世界"}',
            ]
        )
        translator = self.make_translator(client)

        with patch("app.core.subtitle_processor.translate.log_llm_response"):
            result = translator._agent_loop(
                "sys", {"1": "hello", "2": "world"}
            )

        self.assertEqual(result, {"1": "你好", "2": "世界"})
        calls = client.chat.completions.calls
        self.assertEqual(len(calls), 2)
        feedback = calls[1]["messages"][-1]["content"]
        self.assertIn("Missing keys", feedback)
        self.assertIn("ALL 2 keys", feedback)
        self.assertEqual(calls[1]["messages"][-2]["role"], "assistant")

    def test_reflect_requires_native_translation(self):
        client = FakeClient(
            [
                '{"1": "你好"}',
                '{"1": {"native_translation": "你好"}}',
            ]
        )
        translator = self.make_translator(client, is_reflect=True)

        with patch("app.core.subtitle_processor.translate.log_llm_response"):
            result = translator._agent_loop("sys", {"1": "hello"})

        self.assertEqual(result, {"1": {"native_translation": "你好"}})
        feedback = client.chat.completions.calls[1]["messages"][-1]["content"]
        self.assertIn("native_translation", feedback)
        self.assertIn("must be a dict", feedback)

    def test_non_dict_output_feedback(self):
        valid, error = self.make_translator(FakeClient([]))._validate_llm_response(
            ["not", "a", "dict"], {"1": "hello"}
        )
        self.assertFalse(valid)
        self.assertIn("Output must be a dict", error)

    def test_extra_keys_feedback(self):
        valid, error = self.make_translator(FakeClient([]))._validate_llm_response(
            {"1": "你好", "2": "多出来的"}, {"1": "hello"}
        )
        self.assertFalse(valid)
        self.assertIn("Extra keys", error)
        self.assertIn("2", error)


if __name__ == "__main__":
    unittest.main()