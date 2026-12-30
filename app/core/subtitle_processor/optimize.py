import atexit
import difflib
import json
import logging
import os
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple, Union

import retry
from openai import OpenAI

from app.config import CACHE_PATH
from app.core.bk_asr.asr_data import ASRData, ASRDataSeg
from app.core.storage.cache_manager import CacheManager
from app.core.llm.request_logger import (
    create_logging_http_client,
    log_llm_response,
)
from app.core.llm.base_url import normalize_base_url
from app.core.utils import json_repair
from app.core.subtitle_processor.alignment import SubtitleAligner
from app.core.subtitle_processor.prompt import OPTIMIZER_PROMPT
from app.core.subtitle_processor.split import count_words
from app.core.utils.logger import setup_logger

logger = setup_logger("subtitle_optimizer")

MAX_STEPS = 3  # Agent loop最大校验反馈次数
NOVELTY_LIMIT = 0.15  # 允许新增内容占原文内容词的上限
_TOKEN_RE = re.compile(r"[a-zA-Z0-9\u3400-\u9fff]+")


class LLMFatalError(RuntimeError):
    """LLM 鉴权/余额等硬错误：重试没有意义，应立即中止。"""


def _is_fatal_llm_error(exc: Exception) -> bool:
    status_code = getattr(exc, "status_code", None)
    if status_code in (401, 402, 403):
        return True
    msg = str(exc).lower()
    return any(
        kw in msg
        for kw in (
            "insufficient balance",
            "insufficient_quota",
            "quota exceeded",
            "invalid api key",
            "invalid_api_key",
            "authentication",
            "unauthorized",
            "payment required",
            "余额不足",
            "欠费",
            "鉴权失败",
        )
    )


def _content_tokens(text: str) -> List[str]:
    return _TOKEN_RE.findall(text.lower())


class SubtitleOptimizer:
    """字幕优化器,支持缓存功能"""

    def __init__(
        self,
        thread_num: int = 5,
        batch_num: int = 10,
        model: str = "gpt-4o-mini",
        custom_prompt: str = "",
        temperature: float = 0.2,
        timeout: int = 60,
        retry_times: int = 1,
        update_callback: Optional[Callable] = None,
    ):
        self._init_client()
        self.thread_num = thread_num
        self.batch_num = batch_num
        self.model = model
        self.custom_prompt = custom_prompt
        self.temperature = temperature
        self.timeout = timeout
        self.retry_times = retry_times
        self.is_running = True
        self.update_callback = update_callback
        self._init_thread_pool()
        self.cache_manager = CacheManager(str(CACHE_PATH))

    def _init_client(self):
        """初始化OpenAI客户端"""
        raw_base_url = (os.getenv("OPENAI_BASE_URL") or "").strip()
        api_key = (os.getenv("OPENAI_API_KEY") or "").strip()
        if not (raw_base_url and api_key):
            raise ValueError("环境变量 OPENAI_BASE_URL 和 OPENAI_API_KEY 必须设置")

        self.client = OpenAI(
            base_url=normalize_base_url(raw_base_url),
            api_key=api_key,
            http_client=create_logging_http_client(),
        )

    def _init_thread_pool(self):
        """初始化线程池"""
        self.executor = ThreadPoolExecutor(max_workers=self.thread_num)
        import atexit

        atexit.register(self.stop)

    def optimize_subtitle(self, subtitle_data: Union[str, ASRData]) -> ASRData:
        """优化字幕文件"""
        try:
            # 读取字幕文件
            if isinstance(subtitle_data, str):
                asr_data = ASRData.from_subtitle_file(subtitle_data)
            else:
                asr_data = subtitle_data

            # 将ASRData转换为字典格式
            subtitle_dict = {
                str(i): seg.text for i, seg in enumerate(asr_data.segments, 1)
            }

            # 分批处理字幕
            chunks = self._split_chunks(subtitle_dict)

            # 多线程优化
            optimized_dict = self._parallel_optimize(chunks)

            # 创建新的ASRDataSeg列表
            new_segments = self._create_segments(asr_data.segments, optimized_dict)

            return ASRData(new_segments)
        except LLMFatalError as e:
            logger.error(f"优化中止：{str(e)}")
            raise
        except Exception as e:
            message = str(e)
            logger.error(message if message.startswith("优化失败：") else f"优化失败：{message}")
            if message.startswith("优化失败："):
                raise
            raise RuntimeError(f"优化失败：{message}") from e

    def _split_chunks(self, subtitle_dict: Dict[str, str]) -> List[Dict[str, str]]:
        """将字幕分割成块"""
        items = list(subtitle_dict.items())
        return [
            dict(items[i : i + self.batch_num])
            for i in range(0, len(items), self.batch_num)
        ]

    def _parallel_optimize(self, chunks: List[Dict[str, str]]) -> Dict[str, str]:
        """并行优化所有块"""
        futures = {}
        optimized_dict = {}

        for chunk in chunks:
            if not self.executor:
                raise ValueError("线程池未初始化")
            future = self.executor.submit(self._safe_optimize_chunk, chunk)
            futures[future] = chunk

        for future in as_completed(futures):
            chunk = futures[future]
            if not self.is_running:
                logger.info("优化器已停止运行，退出优化")
                break
            try:
                result = future.result()
                optimized_dict.update(result)
            except LLMFatalError:
                self.stop()
                raise
            except Exception as e:
                logger.error(f"优化块失败：{str(e)}")
                # 对于失败的块，保留原文
                optimized_dict.update(chunk)

        return optimized_dict

    def _safe_optimize_chunk(self, chunk: Dict[str, str]) -> Dict[str, str]:
        """安全的优化块，包含重试逻辑"""
        for i in range(self.retry_times):
            try:
                return self._optimize_chunk(chunk)
            except LLMFatalError:
                raise
            except Exception as e:
                if i == self.retry_times - 1:
                    raise
                logger.warning(f"优化重试 {i+1}/{self.retry_times}: {str(e)}")
        return chunk

    def _optimize_chunk(self, subtitle_chunk: Dict[str, str]) -> Dict[str, str]:
        """优化字幕块"""
        logger.info(
            f"[+]正在优化字幕：{next(iter(subtitle_chunk))} - {next(reversed(subtitle_chunk))}"
        )
        user_prompt = self._build_user_prompt(subtitle_chunk)

        # 检查缓存
        cache_params = {
            "temperature": self.temperature,
            "model": self.model,
        }
        # 构建缓存key（带上校验版本，避免复用旧版未校验结果）
        cache_key = f"agent_v1_{len(OPTIMIZER_PROMPT)}_{user_prompt}"
        cache_result = self.cache_manager.get_llm_result(
            cache_key, self.model, **cache_params
        )

        if cache_result:
            try:
                cached_dict = json.loads(cache_result)
                if isinstance(cached_dict, dict):
                    is_valid, error_message = self._validate_optimization_result(
                        subtitle_chunk, cached_dict
                    )
                    if is_valid:
                        logger.info("使用缓存的优化结果")
                        return cached_dict
                    logger.warning(
                        f"缓存优化结果未通过校验，忽略缓存: {error_message}"
                    )
            except (TypeError, json.JSONDecodeError) as e:
                logger.warning(f"缓存优化结果解析失败，忽略缓存: {str(e)}")

        result = self.agent_loop(subtitle_chunk)

        # 仅缓存通过校验的结果，避免把无效结果写回缓存
        is_valid, _ = self._validate_optimization_result(subtitle_chunk, result)
        if is_valid:
            self.cache_manager.set_llm_result(
                cache_key,
                json.dumps(result, ensure_ascii=False),
                self.model,
                **cache_params,
            )

        if self.update_callback:
            self.update_callback(result)

        return result

    def _build_user_prompt(self, subtitle_chunk: Dict[str, str]) -> str:
        """构建优化请求的用户提示词"""
        user_prompt = (
            "Correct the following subtitles. Keep the original language, do not translate:\n"
            f"<input_subtitle>{str(subtitle_chunk)}</input_subtitle>"
        )
        if self.custom_prompt:
            user_prompt += (
                f"\nReference content:\n<reference>{self.custom_prompt}</reference>"
            )
        return user_prompt

    def _request_optimization(
        self, subtitle_chunk: Dict[str, str], retry: bool = False
    ) -> Dict[str, str]:
        """向 LLM 请求一次优化结果，容错解析失败或返回非 dict。"""
        user_prompt = self._build_user_prompt(subtitle_chunk)
        if retry:
            user_prompt += (
                "\n\nThe previous attempt was flagged for changing the wording too "
                "much or adding new content. Keep the original wording, length and "
                "structure; this round only fixes the flagged lines, and you may leave "
                "already-correct lines unchanged."
            )
        messages = [
            {"role": "system", "content": OPTIMIZER_PROMPT},
            {"role": "user", "content": user_prompt},
        ]

        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,  # type: ignore
                temperature=self.temperature,
                timeout=self.timeout,
            )
        except Exception as e:
            if _is_fatal_llm_error(e):
                raise LLMFatalError(f"LLM 请求失败（不可重试）：{e}") from e
            raise

        log_llm_response(response)
        result_text = response.choices[0].message.content
        if not result_text:
            logger.warning("LLM返回内容为空")
            return {}

        try:
            parsed_result = json_repair.loads(result_text)
        except Exception as e:
            logger.warning(f"LLM返回内容无法解析为JSON: {str(e)}")
            return {}
        if not isinstance(parsed_result, dict):
            logger.warning(
                f"LLM返回结果类型错误，期望dict，实际{type(parsed_result)}"
            )
            return {}
        return {str(k): v for k, v in parsed_result.items()}

    def agent_loop(self, subtitle_chunk: Dict[str, str]) -> Dict[str, str]:
        """使用 agent loop 优化字幕：逐行校验，只重试未通过的行。"""
        accepted: Dict[str, str] = {}
        best_effort: Dict[str, str] = dict(subtitle_chunk)
        pending: Dict[str, str] = dict(subtitle_chunk)

        for step in range(MAX_STEPS):
            result_dict = self._request_optimization(pending, retry=step > 0)
            newly_valid: Dict[str, str] = {}
            still_pending: Dict[str, str] = {}
            for key, original_text in pending.items():
                optimized_text = result_dict.get(key)
                if not isinstance(optimized_text, str) or not optimized_text.strip():
                    still_pending[key] = original_text
                    continue
                best_effort[key] = optimized_text
                is_valid, _ = self._line_is_valid(original_text, optimized_text)
                if is_valid:
                    newly_valid[key] = optimized_text
                else:
                    still_pending[key] = original_text

            accepted.update(newly_valid)
            if not still_pending:
                break
            logger.warning(
                "优化验证有 %d/%d 行未通过，仅重试未通过行（第%d次尝试）",
                len(still_pending),
                len(pending),
                step + 1,
            )
            pending = still_pending

        for key, original_text in pending.items():
            accepted[key] = best_effort.get(key, original_text)
        ordered_result = {
            key: accepted.get(key, subtitle_chunk[key]) for key in subtitle_chunk
        }
        return self._repair_subtitle(subtitle_chunk, ordered_result)

    @staticmethod
    def _line_is_valid(original_text: str, optimized_text: str) -> Tuple[bool, str]:
        """校验单行优化结果，返回 (是否通过, 失败原因)。"""
        if not optimized_text.strip():
            return False, "empty optimization"

        longest = max(count_words(original_text), count_words(optimized_text))
        normalized = difflib.SequenceMatcher(
            None,
            re.sub(r"\s+", " ", original_text).strip(),
            re.sub(r"\s+", " ", optimized_text).strip(),
        ).ratio()
        similarity = max(
            normalized,
            1.0 - longest / max(len(original_text), len(optimized_text), 1),
        )
        if similarity < 0.3:
            return (
                False,
                f"Similarity {similarity:.0%} < 30%, rewritten instead of optimized",
            )

        orig_tokens = _content_tokens(original_text)
        opt_tokens = _content_tokens(optimized_text)
        removed = sum((Counter(orig_tokens) - Counter(opt_tokens)).values())
        added = sum((Counter(opt_tokens) - Counter(orig_tokens)).values())
        novelty = added / max(len(orig_tokens), 1)
        if novelty > NOVELTY_LIMIT:
            return False, (
                f"Similarity {similarity:.0%} is ok, but {novelty:.0%} new content "
                f"({added} added tokens vs {len(orig_tokens)} original) exceeds "
                f"the {NOVELTY_LIMIT:.0%} limit — filler removal must not add new wording"
            )
        if removed > max(2, len(orig_tokens) * 0.3) and similarity < 0.7:
            return False, (
                f"Similarity {similarity:.0%} < 70% after removing {removed} content "
                "tokens — too much of the meaning was dropped"
            )
        return True, ""

    @staticmethod
    def _validate_optimization_result(
        original_chunk: Dict[str, str], optimized_chunk: Dict[str, str]
    ) -> Tuple[bool, str]:
        """验证整批优化结果（用于缓存读写校验）。"""
        expected_keys = set(original_chunk.keys())
        actual_keys = set(optimized_chunk.keys())

        if expected_keys != actual_keys:
            missing = expected_keys - actual_keys
            extra = actual_keys - expected_keys

            error_parts = []
            if missing:
                error_parts.append(f"Missing keys: {sorted(missing)}")
            if extra:
                error_parts.append(f"Extra keys: {sorted(extra)}")

            error_msg = (
                "\n".join(error_parts)
                + f"\nRequired keys: {sorted(expected_keys)}\n"
                f"Please return the COMPLETE optimized dictionary with ALL {len(expected_keys)} keys."
            )
            return False, error_msg

        excessive_changes = []
        for key in expected_keys:
            optimized_text = optimized_chunk[key]
            if not isinstance(optimized_text, str):
                return False, (
                    f"Key '{key}': optimized text must be a string, "
                    f"got {type(optimized_text).__name__}. "
                    "Please return ONLY a valid JSON dictionary of strings."
                )
            is_valid, reason = SubtitleOptimizer._line_is_valid(
                original_chunk[key], optimized_text
            )
            if not is_valid:
                excessive_changes.append(f"Key '{key}': {reason}")

        if excessive_changes:
            return False, ";\n".join(excessive_changes)

        return True, ""

    @staticmethod
    def _repair_subtitle(
        original: Dict[str, str], optimized: Dict[str, str]
    ) -> Dict[str, str]:
        """修复字幕对齐问题"""
        try:
            aligner = SubtitleAligner()
            original_list = list(original.values())
            optimized_list = list(optimized.values())

            aligned_source, aligned_target = aligner.align_texts(
                original_list, optimized_list
            )

            if len(aligned_source) != len(aligned_target):
                logger.warning("对齐后字幕长度不一致，返回未对齐结果")
                return optimized

            # 构建对齐后的字典
            start_id = next(iter(original.keys()))
            return {
                str(int(start_id) + i): text for i, text in enumerate(aligned_target)
            }
        except Exception as e:
            logger.error(f"字幕对齐失败，返回未对齐结果: {str(e)}")
            return optimized

    @staticmethod
    def _create_segments(
        original_segments: List[ASRDataSeg],
        optimized_dict: Dict[str, str],
    ) -> List[ASRDataSeg]:
        """创建新的字幕段"""
        return [
            ASRDataSeg(
                text=optimized_dict.get(str(i), seg.text),
                start_time=seg.start_time,
                end_time=seg.end_time,
            )
            for i, seg in enumerate(original_segments, 1)
        ]

    def stop(self):
        """停止优化器"""
        try:
            atexit.unregister(self.stop)
        except Exception:
            pass
        if not self.is_running:
            return

        logger.info("正在停止优化器...")
        self.is_running = False
        if hasattr(self, "executor") and self.executor is not None:
            try:
                self.executor.shutdown(wait=False, cancel_futures=True)
            except Exception as e:
                logger.error(f"关闭线程池时出错：{str(e)}")
            finally:
                self.executor = None
        client = getattr(self, "client", None)
        if client is not None:
            close = getattr(client, "close", None)
            if callable(close):
                try:
                    close()
                except Exception as e:
                    logger.debug(f"关闭优化客户端失败：{e}")
            try:
                self.client = None
            except Exception:
                pass
