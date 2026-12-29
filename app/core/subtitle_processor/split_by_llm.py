import difflib
import hashlib
import json
import os
import re
from string import Template
from typing import List, Optional, Tuple

import openai
import retry

from app.config import CACHE_PATH
from app.core.subtitle_processor.split import count_words, is_mainly_cjk

from ..utils.logger import setup_logger
from .prompt import SPLIT_PROMPT_SENTENCE

logger = setup_logger("split_by_llm")

MAX_WORD_COUNT = 20  # 英文单词或中文字符的最大数量
MAX_STEPS = 2  # Agent loop最大校验反馈次数


def _validate_split_result(
    original_text: str,
    split_result: List[str],
    max_word_count_cjk: int,
    max_word_count_english: int,
) -> Tuple[bool, str]:
    """验证断句结果：内容一致性、每段长度限制

    Returns: (is_valid, error_feedback)
    """
    if not split_result:
        return False, "No segments found. Split the text with <br> tags."

    original_cleaned = re.sub(r"\s+", " ", original_text)
    text_is_cjk = is_mainly_cjk(original_cleaned)

    merged_char = "" if text_is_cjk else " "
    merged = merged_char.join(split_result)
    merged_cleaned = re.sub(r"\s+", " ", merged)

    matcher = difflib.SequenceMatcher(None, original_cleaned, merged_cleaned)
    similarity_ratio = matcher.ratio()

    if similarity_ratio < 0.96:
        differences = []
        context_size = 5 if text_is_cjk else 20

        for opcode, a0, a1, b0, b1 in matcher.get_opcodes():
            if opcode == "replace":
                before = original_cleaned[max(0, a0 - context_size) : a0]
                orig_part = original_cleaned[a0:a1]
                after = original_cleaned[a1 : a1 + context_size]
                new_part = merged_cleaned[b0:b1]

                if orig_part.isspace() or new_part.isspace():
                    continue

                differences.append(
                    f"...{before}[{orig_part}]{after}... → changed to [{new_part}]"
                )
            elif opcode == "delete":
                before = original_cleaned[max(0, a0 - context_size) : a0]
                deleted_part = original_cleaned[a0:a1]
                after = original_cleaned[a1 : a1 + context_size]

                if deleted_part.isspace():
                    continue

                differences.append(f"...{before}[{deleted_part}]{after}... → deleted")
            elif opcode == "insert":
                before = merged_cleaned[max(0, b0 - context_size) : b0]
                inserted_part = merged_cleaned[b0:b1]
                after = merged_cleaned[b1 : b1 + context_size]

                if inserted_part.isspace():
                    continue

                differences.append(
                    f"Wrongly inserted [{inserted_part}] between '...{before}' and '{after}...'"
                )

        if differences:
            error_msg = f"Content modified (similarity: {similarity_ratio:.1%}):\n"
            error_msg += "\n".join(f"- {diff}" for diff in differences)
            error_msg += (
                "\nKeep original text unchanged, only insert <br> between words."
            )
            return False, error_msg

    violations = []
    for i, segment in enumerate(split_result, 1):
        word_count = count_words(segment)
        max_allowed = max_word_count_cjk if text_is_cjk else max_word_count_english
        if word_count > max_allowed:
            segment_preview = (
                segment[:40] + "..." if len(segment) > 40 else segment
            )
            violations.append(
                f"Segment {i} '{segment_preview}': {word_count} "
                f"{'chars' if text_is_cjk else 'words'} > {max_allowed} limit"
            )

    if violations:
        error_msg = "Length violations:\n" + "\n".join(f"- {v}" for v in violations)
        error_msg += (
            "\n\nSplit these long segments further with <br>, then output the COMPLETE "
            "text with ALL segments (not just the fixed ones)."
        )
        return False, error_msg

    return True, ""


def _split_with_agent_loop(
    client: openai.OpenAI,
    text: str,
    model: str,
    system_prompt: str,
    user_prompt: str,
    max_word_count_cjk: int,
    max_word_count_english: int,
) -> List[str]:
    """使用agent loop断句：LLM → 验证 → 反馈 → 重试（最多MAX_STEPS次）"""
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    last_result: Optional[List[str]] = None

    for step in range(MAX_STEPS):
        response = client.chat.completions.create(
            model=model,
            messages=messages,  # type: ignore
            temperature=0.2,
            timeout=80,
        )
        result_text = response.choices[0].message.content
        if result_text is None:
            raise ValueError("API返回的内容为空")

        result_text_cleaned = re.sub(r"\n+", "", result_text)
        split_result = [
            segment.strip()
            for segment in result_text_cleaned.split("<br>")
            if segment.strip()
        ]
        last_result = split_result

        is_valid, error_message = _validate_split_result(
            original_text=text,
            split_result=split_result,
            max_word_count_cjk=max_word_count_cjk,
            max_word_count_english=max_word_count_english,
        )
        if is_valid:
            return split_result

        logger.warning(
            f"模型输出错误，断句验证失败，频繁出现建议更换更智能的模型。开始反馈循环 (第{step + 1}次尝试):\n {error_message}\n\n"
        )
        messages.append({"role": "assistant", "content": result_text})
        messages.append(
            {
                "role": "user",
                "content": (
                    f"Error: {error_message}\n"
                    "Fix the errors above and output the COMPLETE corrected text "
                    "with <br> tags (include ALL segments, not just the fixed ones), "
                    "no explanation."
                ),
            }
        )

    logger.warning(f"断句达到最大尝试次数({MAX_STEPS})，返回最后一次结果")
    return last_result if last_result else [text]


def get_cache_key(text: str, model: str) -> str:
    """
    生成缓存键值
    """
    return hashlib.md5(f"{text}_{model}".encode()).hexdigest()


def get_cache(text: str, model: str) -> Optional[List[str]]:
    """
    从缓存中获取断句结果
    """
    cache_key = get_cache_key(text, model)
    cache_file = CACHE_PATH / f"{cache_key}.json"
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    if cache_file.exists():
        try:
            with open(cache_file, 'r', encoding='utf-8') as f:
                return json.load(f)
        except (IOError, json.JSONDecodeError):
            return None
    return None


def set_cache(text: str, model: str, result: List[str]) -> None:
    """
    将断句结果设置到缓存中
    """
    cache_key = get_cache_key(text, model)
    cache_file = CACHE_PATH / f"{cache_key}.json"
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    try:
        with open(cache_file, 'w', encoding='utf-8') as f:
            json.dump(result, f, ensure_ascii=False)
    except IOError:
        pass


def split_by_llm(text: str,
                 model: str = "gpt-4o-mini",
                 use_cache: bool = False,
                 max_word_count_cjk: int = 18,
                 max_word_count_english: int = 12) -> List[str]:
    """
    包装 split_by_llm_retry 函数，确保在重试全部失败后返回原文
    """
    try:
        return split_by_llm_retry(text, model, use_cache, max_word_count_cjk, max_word_count_english)
    except Exception as e:
        logger.error(f"断句失败: {e}")
        return [text]


@retry.retry(tries=2)
def split_by_llm_retry(text: str,
                       model: str = "gpt-4o-mini",
                       use_cache: bool = False,
                       max_word_count_cjk: int = 18,
                       max_word_count_english: int = 12) -> List[str]:
    """
    使用LLM进行文本断句
    """
    system_prompt = Template(SPLIT_PROMPT_SENTENCE).safe_substitute(
        max_word_count_cjk=max_word_count_cjk,
        max_word_count_english=max_word_count_english,
    )
    user_prompt = f"Please use multiple <br> tags to separate the following sentence:\n{text}"

    cache_text = system_prompt + user_prompt
    if use_cache:
        cached_result = get_cache(cache_text, model)
        if cached_result:
            is_valid, error_message = _validate_split_result(
                original_text=text,
                split_result=cached_result,
                max_word_count_cjk=max_word_count_cjk,
                max_word_count_english=max_word_count_english,
            )
            if is_valid:
                logger.info("从缓存中获取断句结果")
                return cached_result
            logger.warning(f"缓存断句结果未通过校验，忽略缓存: {error_message}")

    logger.info("未命中缓存，开始断句")
    client = openai.OpenAI()
    split_result = _split_with_agent_loop(
        client=client,
        text=text,
        model=model,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        max_word_count_cjk=max_word_count_cjk,
        max_word_count_english=max_word_count_english,
    )

    is_valid, _ = _validate_split_result(
        original_text=text,
        split_result=split_result,
        max_word_count_cjk=max_word_count_cjk,
        max_word_count_english=max_word_count_english,
    )
    if is_valid:
        set_cache(cache_text, model, split_result)
    return split_result


if __name__ == "__main__":
    sample_text = (
        "大家好我叫杨玉溪来自有着良好音乐氛围的福建厦门自记事起我眼中的世界就是朦胧的童话书是各色杂乱的线条电视机是颜色各异的雪花小伙伴是只听其声不便骑行的马赛克后来我才知道这是一种眼底黄斑疾病虽不至于失明但终身无法治愈"
    )
    sentences = split_by_llm(sample_text, use_cache=True)
    print(sentences)