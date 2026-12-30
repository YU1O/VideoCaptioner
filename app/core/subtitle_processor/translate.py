import hashlib
import atexit
from string import Template
from typing import Callable, Dict, Optional, List, Any, Tuple, Union
import logging
from pathlib import Path
import os
import retry
from concurrent.futures import ThreadPoolExecutor, as_completed
from abc import ABC, abstractmethod
from enum import Enum
from openai import OpenAI
import json
from dataclasses import dataclass
from functools import lru_cache
import signal
import threading
import time
import requests
import re
import html
from urllib.parse import quote

from app.core.bk_asr.asr_data import ASRData, ASRDataSeg
from app.core.utils import json_repair
from app.core.subtitle_processor.prompt import (
    TRANSLATE_PROMPT,
    REFLECT_TRANSLATE_PROMPT,
    SINGLE_TRANSLATE_PROMPT,
)
from app.core.storage.cache_manager import CacheManager
from app.config import CACHE_PATH
from app.core.llm.request_logger import (
    create_logging_http_client,
    log_llm_response,
)
from app.core.llm.base_url import normalize_base_url
from app.core.utils.logger import setup_logger


logger = setup_logger("subtitle_translator")


class TranslatorType(Enum):
    """翻译器类型"""

    OPENAI = "openai"
    GOOGLE = "google"
    BING = "bing"
    DEEPLX = "deeplx"


class BaseTranslator(ABC):
    """翻译器基类"""

    def __init__(
        self,
        thread_num: int = 10,
        batch_num: int = 20,
        target_language: str = "Chinese",
        retry_times: int = 1,
        timeout: int = 60,
        update_callback: Optional[Callable] = None,
        custom_prompt: Optional[str] = None,
    ):
        self.thread_num = thread_num
        self.batch_num = batch_num
        self.target_language = target_language
        self.retry_times = retry_times
        self.timeout = timeout
        self.is_running = True
        self.update_callback = update_callback
        self.custom_prompt = custom_prompt
        self.last_error = ""
        self._init_thread_pool()
        self.cache_manager = CacheManager(CACHE_PATH)

    def _init_thread_pool(self):
        """初始化线程池"""
        self.executor = ThreadPoolExecutor(max_workers=self.thread_num)
        import atexit

        atexit.register(self.stop)

    def translate_subtitle(self, subtitle_data: Union[str, ASRData]) -> ASRData:
        """翻译字幕文件"""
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

            # 多线程翻译
            translated_dict = self._parallel_translate(chunks)

            # 创建新的ASRDataSeg列表
            new_segments = self._create_segments(asr_data.segments, translated_dict)

            return ASRData(new_segments)
        except Exception as e:
            message = str(e)
            logger.error(message if message.startswith("翻译失败：") else f"翻译失败：{message}")
            if message.startswith("翻译失败："):
                raise
            raise RuntimeError(f"翻译失败：{message}") from e

    def _split_chunks(self, subtitle_dict: Dict[str, str]) -> List[Dict[str, str]]:
        """将字幕分割成块"""
        items = list(subtitle_dict.items())
        return [
            dict(items[i : i + self.batch_num])
            for i in range(0, len(items), self.batch_num)
        ]

    def _parallel_translate(self, chunks: List[Dict[str, str]]) -> Dict[str, str]:
        """并行翻译所有块"""
        future_to_chunk = {}
        translated_dict = {}
        failed_count = 0
        total_segments = sum(len(chunk) for chunk in chunks)

        for chunk in chunks:
            future = self.executor.submit(self._safe_translate_chunk, chunk)
            future_to_chunk[future] = chunk

        for future in as_completed(future_to_chunk):
            if not self.is_running:
                logger.info("翻译器已停止运行，退出翻译")
                break
            try:
                result = future.result()
                translated_dict.update(result)
                # 逐条容错的翻译器可能对失败条目返回空译文而非抛异常，
                # 必须计入 failed_count，否则全部失败仍会静默产出空字幕。
                failed_count += sum(
                    1 for value in result.values() if not (value or "").strip()
                )
            except Exception as e:
                failed_chunk = future_to_chunk[future]
                failed_count += len(failed_chunk)
                logger.error(f"翻译块失败：{str(e)}")
                # 对于失败的块，保留原文并标记错误
                for k, v in failed_chunk.items():
                    translated_dict[k] = f"{v}||ERROR"

        # 失败率过高时直接报错，避免静默输出全是原文/错误标记的字幕
        if failed_count > 0 and total_segments > 0:
            fail_rate = failed_count / total_segments
            if fail_rate >= 0.5:
                detail = f"（{self.last_error}）" if self.last_error else ""
                raise RuntimeError(
                    f"翻译失败：{failed_count}/{total_segments} 段翻译失败（{fail_rate:.0%}）{detail}，"
                    "请检查 API Key、网络连接或模型配置"
                )
            logger.warning(
                f"部分翻译失败：{failed_count}/{total_segments} 段翻译失败"
            )

        return translated_dict

    def _safe_translate_chunk(self, chunk: Dict[str, str]) -> Dict[str, str]:
        """安全的翻译块，包含重试逻辑"""
        for i in range(self.retry_times):
            try:
                result = self._translate_chunk(chunk)
                if self.update_callback:
                    self.update_callback(result)
                return result
            except Exception as e:
                if i == self.retry_times - 1:
                    raise
                logger.warning(f"翻译重试 {i+1}/{self.retry_times}: {str(e)}")

    @staticmethod
    def _create_segments(
        original_segments: List[ASRDataSeg], translated_dict: Dict[str, str]
    ) -> List[ASRDataSeg]:
        """创建新的字幕段"""
        for i, seg in enumerate(original_segments, 1):
            try:
                seg.translated_text = translated_dict[str(i)]  # 设置翻译文本
            except Exception as e:
                logger.error(f"创建新的字幕段失败：{str(e)}")
                seg.translated_text = seg.text
        return original_segments

    @abstractmethod
    def _translate_chunk(self, subtitle_chunk: Dict[str, str]) -> Dict[str, str]:
        """翻译字幕块"""
        pass

    def _close_resources(self):
        """关闭请求客户端与会话，避免线程池/连接泄漏。"""
        client = getattr(self, "client", None)
        if client is not None:
            close = getattr(client, "close", None)
            if callable(close):
                try:
                    close()
                except Exception as e:
                    logger.debug(f"关闭翻译客户端失败：{e}")
            try:
                self.client = None
            except Exception:
                pass
        session = getattr(self, "session", None)
        if session is not None:
            try:
                session.close()
            except Exception as e:
                logger.debug(f"关闭翻译会话失败：{e}")

    def stop(self):
        """停止翻译器"""
        try:
            atexit.unregister(self.stop)
        except Exception:
            pass
        if not self.is_running:
            return

        logger.info("正在停止翻译器...")
        self.is_running = False
        if hasattr(self, "executor") and self.executor is not None:
            try:
                self.executor.shutdown(wait=False, cancel_futures=True)
            except Exception as e:
                logger.error(f"关闭线程池时出错：{str(e)}")
            finally:
                self.executor = None
        self._close_resources()


class OpenAITranslator(BaseTranslator):
    """OpenAI翻译器"""

    MAX_STEPS = 3  # Agent loop最大校验反馈次数

    def __init__(
        self,
        thread_num: int = 10,
        batch_num: int = 20,
        target_language: str = "Chinese",
        model: str = "gpt-4o-mini",
        custom_prompt: str = "",
        is_reflect: bool = False,
        temperature: float = 0.7,
        timeout: int = 60,
        retry_times: int = 1,
        update_callback: Optional[Callable] = None,
    ):
        super().__init__(
            thread_num=thread_num,
            batch_num=batch_num,
            target_language=target_language,
            retry_times=retry_times,
            timeout=timeout,
            update_callback=update_callback,
        )

        self._init_client()
        self.model = model
        self.custom_prompt = custom_prompt
        self.is_reflect = is_reflect
        self.temperature = temperature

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

    def _translate_chunk(self, subtitle_chunk: Dict[str, str]) -> Dict[str, str]:
        """翻译字幕块"""
        logger.info(
            f"[+]正在翻译字幕：{next(iter(subtitle_chunk))} - {next(reversed(subtitle_chunk))}"
        )

        # 获取提示词
        if self.is_reflect:
            prompt = REFLECT_TRANSLATE_PROMPT
        else:
            prompt = TRANSLATE_PROMPT
        prompt = Template(prompt).safe_substitute(
            target_language=self.target_language, custom_prompt=self.custom_prompt
        )
        prompt_hash = hashlib.md5(prompt.encode()).hexdigest()

        try:
            # 检查缓存
            cache_params = {
                "target_language": self.target_language,
                "is_reflect": self.is_reflect,
                "temperature": self.temperature,
                "prompt_hash": prompt_hash,
            }
            cache_key = f"agent_v1_{json.dumps(subtitle_chunk, ensure_ascii=False)}"
            cache_result = self.cache_manager.get_llm_result(
                cache_key,
                self.model,
                **cache_params,
            )

            result = None
            if cache_result:
                try:
                    cached_result = json.loads(cache_result)
                    if isinstance(cached_result, dict):
                        is_valid, error_message = self._validate_llm_response(
                            cached_result, subtitle_chunk
                        )
                        if is_valid:
                            result = cached_result
                        else:
                            logger.warning(
                                f"缓存翻译结果未通过校验，忽略缓存: {error_message}"
                            )
                except (TypeError, json.JSONDecodeError) as e:
                    logger.warning(f"缓存翻译结果解析失败，忽略缓存: {str(e)}")

            if result is None:
                # 使用agent loop进行翻译，自动验证和修正
                result = self._agent_loop(prompt, subtitle_chunk)
                # 校验最终结果，失败时退回单条翻译模式
                if not isinstance(result, dict) or set(result.keys()) != set(
                    subtitle_chunk.keys()
                ):
                    logger.warning("翻译结果数量或键不匹配，将使用单条翻译模式重试")
                    return self._translate_chunk_single(subtitle_chunk)
                # 保存到缓存
                self.cache_manager.set_llm_result(
                    cache_key,
                    json.dumps(result, ensure_ascii=False),
                    self.model,
                    **cache_params,
                )

            if self.is_reflect:
                result = {
                    k: str(
                        v.get("native_translation")
                        or v.get("revised_translation")
                        or v.get("translation", "")
                        if isinstance(v, dict)
                        else v
                    )
                    for k, v in result.items()
                }
            else:
                result = {k: f"{v}" for k, v in result.items()}

            return result
        except Exception as e:
            logger.error(f"翻译失败：{str(e)}")
            raise RuntimeError(f"OpenAI API调用失败：{str(e)}") from e

    def _agent_loop(
        self, system_prompt: str, subtitle_dict: Dict[str, str]
    ) -> Dict[str, str]:
        """Agent loop翻译字幕块：LLM → 验证 → 反馈 → 重试（最多MAX_STEPS次）"""
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(subtitle_dict, ensure_ascii=False)},
        ]
        last_response_dict: Any = None

        for step in range(self.MAX_STEPS):
            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                temperature=self.temperature,
                timeout=self.timeout,
            )
            log_llm_response(response)
            result_text = (response.choices[0].message.content or "").strip()
            response_dict = json_repair.loads(result_text)
            last_response_dict = response_dict

            is_valid, error_message = self._validate_llm_response(
                response_dict, subtitle_dict
            )
            if is_valid:
                return response_dict

            logger.warning(
                f"翻译验证失败，开始反馈循环 (第{step + 1}次尝试): {error_message}"
            )
            messages.append({"role": "assistant", "content": result_text})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        f"Error: {error_message}\n\nFix the errors above and output "
                        f"ONLY a valid JSON dictionary with ALL {len(subtitle_dict)} keys"
                    ),
                }
            )

        logger.warning(f"翻译达到最大尝试次数({self.MAX_STEPS})，返回最后一次结果")
        return last_response_dict

    def _validate_llm_response(
        self, response_dict: Any, subtitle_dict: Dict[str, str]
    ) -> Tuple[bool, str]:
        """验证LLM翻译结果（支持普通和反思模式）"""
        if not isinstance(response_dict, dict):
            return (
                False,
                f"Output must be a dict, got {type(response_dict).__name__}. "
                "Use format: {'0': 'text', '1': 'text'}",
            )

        expected_keys = set(subtitle_dict.keys())
        actual_keys = set(response_dict.keys())

        def sort_keys(keys):
            return sorted(keys, key=lambda x: int(x) if str(x).isdigit() else x)

        if expected_keys != actual_keys:
            missing = expected_keys - actual_keys
            extra = actual_keys - expected_keys
            error_parts = []
            if missing:
                error_parts.append(
                    f"Missing keys {sort_keys(missing)} - you must translate these items"
                )
            if extra:
                error_parts.append(
                    f"Extra keys {sort_keys(extra)} - these keys are not in input, remove them"
                )
            return False, "; ".join(error_parts)

        if self.is_reflect:
            for key, value in response_dict.items():
                if not isinstance(value, dict):
                    return (
                        False,
                        f"Key '{key}': value must be a dict with 'native_translation' field. "
                        f"Got {type(value).__name__}.",
                    )
                if "native_translation" not in value:
                    available_keys = list(value.keys())
                    return (
                        False,
                        f"Key '{key}': missing 'native_translation' field. "
                        f"Found keys: {available_keys}. Must include 'native_translation'.",
                    )

        return True, ""

    def _translate_chunk_single(self, subtitle_chunk: Dict[str, str]) -> Dict[str, str]:
        """单条翻译模式"""
        result = {}
        single_prompt = Template(SINGLE_TRANSLATE_PROMPT).safe_substitute(
            target_language=self.target_language
        )
        prompt_hash = hashlib.md5(single_prompt.encode()).hexdigest()
        for idx, text in subtitle_chunk.items():
            try:
                # 检查缓存
                cache_params = {
                    "target_language": self.target_language,
                    "is_reflect": self.is_reflect,
                    "temperature": self.temperature,
                    "prompt_hash": prompt_hash,
                }
                cache_result = self.cache_manager.get_llm_result(
                    f"{text}", self.model, **cache_params
                )

                if cache_result:
                    result[idx] = cache_result
                    continue

                response = self._call_api(single_prompt, text)
                translated_text = response.choices[0].message.content.strip()

                # 删除 DeepSeek-R1 等推理模型的思考过程 #300
                translated_text = re.sub(
                    r"<think>.*?</think>", "", translated_text, flags=re.DOTALL
                )
                translated_text = translated_text.strip()

                # 保存到缓存
                self.cache_manager.set_llm_result(
                    f"{text}",
                    translated_text,
                    self.model,
                    **cache_params,
                )

                result[idx] = translated_text
            except Exception as e:
                logger.error(f"单条翻译失败 {idx}: {str(e)}")
                raise RuntimeError(f"单条翻译失败 {idx}: {str(e)}") from e

        return result

    def _call_api(self, prompt: str, user_content: Dict[str, str]) -> Any:
        """调用OpenAI API"""
        messages = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": user_content},
        ]

        response = self.client.chat.completions.create(
            model=self.model,
            messages=messages,
            temperature=self.temperature,
            timeout=self.timeout,
        )
        log_llm_response(response)
        return response

    def _parse_response(self, response: Any) -> Dict[str, str]:
        """解析API响应"""
        try:
            result = json_repair.loads(response.choices[0].message.content)
            if self.is_reflect:
                return {
                    k: str(
                        v.get("native_translation")
                        or v.get("revised_translation")
                        or v.get("translation", "")
                    )
                    for k, v in result.items()
                }
            return result
        except Exception as e:
            raise ValueError(f"解析翻译结果失败：{str(e)}")


class GoogleTranslator(BaseTranslator):
    """谷歌翻译器"""

    def __init__(
        self,
        thread_num: int = 10,
        batch_num: int = 20,
        target_language: str = "Chinese",
        retry_times: int = 1,
        timeout: int = 20,
        update_callback: Optional[Callable] = None,
    ):
        super().__init__(
            thread_num=thread_num,
            batch_num=batch_num,
            target_language=target_language,
            retry_times=retry_times,
            timeout=timeout,
            update_callback=update_callback,
        )
        self.session = requests.Session()
        self.api_endpoint = "https://translate.googleapis.com/translate_a/single"
        self.endpoint = "https://translate.google.com/m"
        self.headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
            )
        }
        self.lang_map = {
            "简体中文": "zh-CN",
            "繁体中文": "zh-TW",
            "英语": "en",
            "日本語": "ja",
            "韩语": "ko",
            "粤语": "yue",
            "法语": "fr",
            "德语": "de",
            "西班牙语": "es",
            "俄语": "ru",
            "葡萄牙语": "pt",
            "土耳其语": "tr",
        }

    def _translate_via_gtx(
        self, text: str, target_lang: str
    ) -> Optional[str]:
        """优先走 translate_a/single JSON 接口（无 HTML 抓取、抗 /m 429）。"""
        response = self.session.get(
            self.api_endpoint,
            params={
                "client": "gtx",
                "sl": "auto",
                "tl": target_lang,
                "dt": "t",
                "q": text,
            },
            headers=self.headers,
            timeout=self.timeout,
        )
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, list) and payload and isinstance(payload[0], list):
            translated = "".join(
                str(part[0])
                for part in payload[0]
                if isinstance(part, list) and part and part[0]
            ).strip()
            if translated:
                return translated
        return None

    def _translate_via_mobile(
        self, text: str, target_lang: str
    ) -> Optional[str]:
        """回退到 /m 页面抓取；gtx 不可用或返回空时使用。"""
        response = self.session.get(
            self.endpoint,
            params={"tl": target_lang, "sl": "auto", "q": text},
            headers=self.headers,
            timeout=self.timeout,
        )
        if getattr(response, "status_code", 200) == 400:
            return None
        response.raise_for_status()
        re_result = re.findall(
            r'(?s)class="(?:t0|result-container)">(.*?)<', response.text
        )
        if re_result:
            translated = html.unescape(re_result[0]).strip()
            if translated:
                return translated
        return None

    def _translate_chunk(self, subtitle_chunk: Dict[str, str]) -> Dict[str, str]:
        """翻译字幕块"""
        result = {}
        if self.target_language in self.lang_map.values():
            target_lang = self.target_language
        else:
            target_lang = self.lang_map.get(self.target_language, "zh-CN")

        for idx, text in subtitle_chunk.items():
            try:
                if not text.strip():
                    result[idx] = text
                    continue

                # 检查缓存
                cache_params = {"target_language": target_lang}
                cache_result = self.cache_manager.get_translation(
                    text, TranslatorType.GOOGLE.value, **cache_params
                )

                if cache_result:
                    result[idx] = cache_result
                    logger.info(f"使用缓存的Google翻译结果：{idx}")
                    continue

                text = text[:5000]  # google translate max length
                translated_text = None

                try:
                    translated_text = self._translate_via_gtx(text, target_lang)
                except Exception as gtx_err:
                    self.last_error = str(gtx_err)
                    logger.debug(
                        f"Google gtx 接口失败 {idx}，回退 /m: {gtx_err}"
                    )

                if not translated_text:
                    try:
                        translated_text = self._translate_via_mobile(
                            text, target_lang
                        )
                    except Exception as mobile_err:
                        self.last_error = str(mobile_err)
                        logger.error(
                            f"Google /m 回退失败 {idx}: {mobile_err}"
                        )

                if translated_text:
                    # 保存到缓存（空译文/错误结果不写入缓存）
                    self.cache_manager.set_translation(
                        text,
                        translated_text,
                        TranslatorType.GOOGLE.value,
                        **cache_params,
                    )
                    result[idx] = translated_text
                else:
                    self.last_error = self.last_error or "Google 翻译返回空结果"
                    result[idx] = "ERROR"
                    logger.warning(f"Google翻译返回空结果或无法解析: {idx}")
            except Exception as e:
                self.last_error = str(e)
                logger.error(f"Google翻译失败 {idx}: {str(e)}")
                result[idx] = "ERROR"
        return result


class BingTranslator(BaseTranslator):
    """必应免费翻译器。"""

    _HOSTS = ("www.bing.com", "cn.bing.com")
    _USER_AGENT = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
    )
    _MAX_TEXT_LEN = 1000
    _IG_RE = re.compile(r'IG:"([^"]+)"')
    _IID_RE = re.compile(r'data-iid="([^"]+)"')
    _ABUSE_RE = re.compile(
        r"params_AbusePreventionHelper\s*=\s*(\[.*?\]);", re.DOTALL
    )

    class _BingSession:
        """某个 Bing 站点的免费翻译会话（抓取并缓存凭证，过期自动刷新，线程安全）。"""

        def __init__(self, session: requests.Session, timeout: int, host: str):
            self.session = session
            self.timeout = timeout
            self.host = host
            self.page = f"https://{host}/translator"
            self.api = f"https://{host}/ttranslatev3?isVertical=1"
            self._lock = threading.Lock()
            self.ig = ""
            self.iid = ""
            self.key = ""
            self.token = ""
            self._expires_at = 0.0
            self.refresh(force=True)

        def refresh(self, force: bool = False) -> None:
            with self._lock:
                if not force and time.time() < self._expires_at - 5:
                    return
                resp = self.session.get(
                    self.page,
                    headers={"User-Agent": BingTranslator._USER_AGENT},
                    timeout=self.timeout,
                )
                resp.raise_for_status()
                html = resp.text
                ig, iid, abuse = (
                    BingTranslator._IG_RE.search(html),
                    BingTranslator._IID_RE.search(html),
                    BingTranslator._ABUSE_RE.search(html),
                )
                if not (ig and iid and abuse):
                    raise RuntimeError(
                        "无法从 Bing 翻译页解析会话凭证（页面结构可能已变或被风控）"
                    )
                key, token, expiry_ms = json.loads(abuse.group(1))[:3]
                self.ig, self.iid = ig.group(1), iid.group(1)
                self.key, self.token = str(key), str(token)
                self._expires_at = time.time() + int(expiry_ms) / 1000.0

        def translate_once(self, text: str, target_lang: str) -> Optional[str]:
            """翻译单条文本；被风控/凭证失效时返回 None。"""
            url = f"{self.api}&IG={self.ig}&IID={self.iid}"
            resp = self.session.post(
                url,
                data={
                    "fromLang": "auto-detect",
                    "to": target_lang,
                    "text": text[: BingTranslator._MAX_TEXT_LEN],
                    "token": self.token,
                    "key": self.key,
                },
                headers={
                    "User-Agent": BingTranslator._USER_AGENT,
                    "Referer": self.page,
                },
                timeout=self.timeout,
            )
            resp.raise_for_status()
            if not resp.text.strip():
                return None
            payload = resp.json()
            if isinstance(payload, list) and payload:
                return payload[0]["translations"][0]["text"]
            return None

        def translate(self, text: str, target_lang: str) -> str:
            """翻译单条文本，token 过期或被拒时刷新一次后重试。"""
            for attempt in range(2):
                self._ensure_fresh()
                out = self.translate_once(text, target_lang)
                if out is not None:
                    return out
                if attempt == 0:
                    self.refresh(force=True)
            raise RuntimeError("Bing 返回空响应（可能被风控或凭证失效）")

        def _ensure_fresh(self) -> None:
            if time.time() >= self._expires_at - 5:
                self.refresh()

    def __init__(
        self,
        thread_num: int = 10,
        batch_num: int = 20,
        target_language: str = "Chinese",
        retry_times: int = 1,
        timeout: int = 20,
        update_callback: Optional[Callable] = None,
    ):
        super().__init__(
            thread_num=thread_num,
            batch_num=batch_num,
            target_language=target_language,
            retry_times=retry_times,
            timeout=timeout,
            update_callback=update_callback,
        )
        self.session = requests.Session()
        self.lang_map = {
            "简体中文": "zh-Hans",
            "繁体中文": "zh-Hant",
            "英语": "en",
            "日本語": "ja",
            "韩语": "ko",
            "粤语": "yue",
            "法语": "fr",
            "德语": "de",
            "西班牙语": "es",
            "俄语": "ru",
            "葡萄牙语": "pt",
            "土耳其语": "tr",
            "Chinese": "zh-Hans",
            "English": "en",
            "Japanese": "ja",
            "Korean": "ko",
            "French": "fr",
            "German": "de",
            "Russian": "ru",
            "Spanish": "es",
        }
        self._init_session()

    def _target_lang(self) -> str:
        if self.target_language in self.lang_map.values():
            return self.target_language
        return self.lang_map.get(self.target_language, "zh-Hans")

    def _init_session(self):
        """按候选站点各探一次，锁定第一个能返回有效结果的站点。"""
        target_lang = self._target_lang()
        last_error: Optional[str] = None
        for host in self._HOSTS:
            try:
                candidate = self._BingSession(self.session, self.timeout, host)
                if candidate.translate_once("hello", target_lang):
                    self._bing = candidate
                    logger.debug(f"Bing translator using host: {host}")
                    return
                last_error = f"{host} 返回空响应"
            except Exception as e:
                last_error = f"{host}: {e}"
                logger.debug(f"Bing host {host} unavailable: {e}")
        logger.error(f"初始化必应翻译会话失败: {last_error}")
        raise RuntimeError(f"初始化必应翻译会话失败: {last_error}")

    def _translate_chunk(self, subtitle_chunk: Dict[str, str]) -> Dict[str, str]:
        """逐条翻译一个批次（并发由基类在 chunk 层提供）。"""
        result = {}
        target_lang = self._target_lang()
        for idx, text in subtitle_chunk.items():
            cache_params = {"target_language": target_lang}
            cache_result = self.cache_manager.get_translation(
                text, TranslatorType.BING.value, **cache_params
            )
            if cache_result:
                result[idx] = cache_result
                logger.debug(f"使用缓存的Bing翻译结果：{idx}")
                continue
            try:
                translated_text = self._bing.translate(text, target_lang)
                if not translated_text or not translated_text.strip():
                    raise RuntimeError("Bing 返回空翻译")
                self.cache_manager.set_translation(
                    text,
                    translated_text,
                    TranslatorType.BING.value,
                    **cache_params,
                )
                result[idx] = translated_text
            except Exception as e:
                self.last_error = str(e)
                logger.error(f"必应翻译失败: {str(e)}")
                raise RuntimeError(f"必应翻译失败: {str(e)}") from e
        return result


class DeepLXTranslator(BaseTranslator):
    """DeepLX翻译器"""

    def __init__(
        self,
        thread_num: int = 10,
        batch_num: int = 20,
        target_language: str = "Chinese",
        retry_times: int = 1,
        timeout: int = 20,
        update_callback: Optional[Callable] = None,
    ):
        super().__init__(
            thread_num=thread_num,
            batch_num=batch_num,
            target_language=target_language,
            retry_times=retry_times,
            timeout=timeout,
            update_callback=update_callback,
        )
        self.session = requests.Session()
        self.endpoint = os.getenv("DEEPLX_ENDPOINT", "https://api.deeplx.org/translate")
        self.lang_map = {
            "简体中文": "zh",
            "繁体中文": "zh-TW",
            "英语": "en",
            "日本語": "ja",
            "韩语": "ko",
            "法语": "fr",
            "德语": "de",
            "西班牙语": "es",
            "俄语": "ru",
            "葡萄牙语": "pt",
            "土耳其语": "tr",
            "Chinese": "zh",
            "English": "en",
            "Japanese": "ja",
            "Korean": "ko",
            "French": "fr",
            "German": "de",
            "Spanish": "es",
            "Russian": "ru",
        }

    def _translate_chunk(self, subtitle_chunk: Dict[str, str]) -> Dict[str, str]:
        """翻译字幕块"""
        result = {}
        if self.target_language in self.lang_map.values():
            target_lang = self.target_language
        else:
            target_lang = self.lang_map.get(self.target_language, "zh").lower()

        for idx, text in subtitle_chunk.items():
            try:
                # 检查缓存
                cache_params = {
                    "target_language": target_lang,
                    "endpoint": self.endpoint,
                }
                cache_result = self.cache_manager.get_translation(
                    text, TranslatorType.DEEPLX.value, **cache_params
                )

                if cache_result:
                    result[idx] = cache_result
                    logger.info(f"使用缓存的DeepLX翻译结果：{idx}")
                    continue

                response = self.session.post(
                    self.endpoint,
                    json={
                        "text": text,
                        "source_lang": "auto",
                        "target_lang": target_lang,
                    },
                    timeout=self.timeout,
                )
                response.raise_for_status()
                translated_text = response.json()["data"]
                if not isinstance(translated_text, str) or not translated_text.strip():
                    raise RuntimeError("DeepLX 返回空翻译")

                # 保存到缓存（空译文/错误结果不写入缓存）
                self.cache_manager.set_translation(
                    text, translated_text, TranslatorType.DEEPLX.value, **cache_params
                )

                result[idx] = translated_text
            except Exception as e:
                self.last_error = str(e)
                logger.error(f"DeepLX翻译失败 {idx}: {str(e)}")
                result[idx] = "ERROR"
        return result


class TranslatorFactory:
    """翻译器工厂类"""

    @staticmethod
    def create_translator(
        translator_type: TranslatorType,
        thread_num: int = 5,
        batch_num: int = 10,
        target_language: str = "Chinese",
        model: str = "gpt-4o-mini",
        custom_prompt: str = "",
        temperature: float = 0.7,
        is_reflect: bool = False,
        update_callback: Optional[Callable] = None,
    ) -> BaseTranslator:
        """创建翻译器实例"""
        try:
            if translator_type == TranslatorType.OPENAI:
                return OpenAITranslator(
                    thread_num=thread_num,
                    batch_num=batch_num,
                    target_language=target_language,
                    model=model,
                    custom_prompt=custom_prompt,
                    is_reflect=is_reflect,
                    temperature=temperature,
                    update_callback=update_callback,
                )
            elif translator_type == TranslatorType.GOOGLE:
                batch_num = 5
                return GoogleTranslator(
                    thread_num=thread_num,
                    batch_num=batch_num,
                    target_language=target_language,
                    update_callback=update_callback,
                )
            elif translator_type == TranslatorType.BING:
                batch_num = 10
                return BingTranslator(
                    thread_num=thread_num,
                    batch_num=batch_num,
                    target_language=target_language,
                    update_callback=update_callback,
                )
            elif translator_type == TranslatorType.DEEPLX:
                batch_num = 5
                return DeepLXTranslator(
                    thread_num=thread_num,
                    batch_num=batch_num,
                    target_language=target_language,
                    update_callback=update_callback,
                )
            else:
                raise ValueError(f"不支持的翻译器类型：{translator_type}")
        except Exception as e:
            logger.error(f"创建翻译器失败：{str(e)}")
            raise
