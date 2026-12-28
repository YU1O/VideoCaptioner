import os

from openai import OpenAI

from app.core.llm.request_logger import (
    create_logging_http_client,
    log_llm_response,
)
from app.core.llm.base_url import normalize_base_url
from ..utils import json_repair
from ..utils.logger import setup_logger
from .prompt import SUMMARIZER_PROMPT

logger = setup_logger("subtitle_summarizer")


class SubtitleSummarizer:
    def __init__(self, model) -> None:
        raw_base_url = (os.getenv("OPENAI_BASE_URL") or "").strip()
        api_key = (os.getenv("OPENAI_API_KEY") or "").strip()

        if not (raw_base_url and api_key):
            raise ValueError("环境变量 OPENAI_BASE_URL 和 OPENAI_API_KEY 必须设置")

        self.model = model
        self.client = OpenAI(
            base_url=normalize_base_url(raw_base_url),
            api_key=api_key,
            http_client=create_logging_http_client(),
        )

    def summarize(self, subtitle_content: str) -> str:
        logger.info(f"开始摘要化字幕内容")
        try:
            subtitle_content = subtitle_content[:3000]
            response = self.client.chat.completions.create(
                model=self.model,
                stream=False,
                messages=[
                    {"role": "system", "content": SUMMARIZER_PROMPT},
                    {
                        "role": "user",
                        "content": f"summarize the video content:\n{subtitle_content}",
                    },
                ],
            )
            log_llm_response(response)
            return str(json_repair.loads(response.choices[0].message.content))
        except Exception as e:
            logger.exception(f"摘要化字幕内容失败: {e}")
            return ""


if __name__ == "__main__":
    summarizer = SubtitleSummarizer()
    example_subtitles = {
        0: "既然是想做并发编程",
        1: "比如说肯定是想干嘛",
        2: "开启多条线程来同时执行任务",
    }
    example_subtitles = dict(list(example_subtitles.items())[:5])

    content = "".join(example_subtitles.values())
    result = summarizer.summarize(content)
    print(result)
