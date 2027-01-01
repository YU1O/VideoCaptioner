import openai


def test_openai(base_url, api_key, model):
    """
    这是一个测试OpenAI API的函数。
    它使用指定的API设置与OpenAI的GPT模型进行对话。

    参数:
    user_message (str): 用户输入的消息

    返回:
    bool: 是否成功
    str: 错误信息或者AI助手的回复
    """
    try:
        # 创建OpenAI客户端并发送请求到OpenAI API
        response = openai.OpenAI(
            base_url=base_url, api_key=api_key, timeout=10
        ).chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": "You are a helpful assistant."},
                {"role": "user", "content": "Hello!"},
            ],
            max_tokens=100,
            timeout=10,
        )
        # 返回AI的回复
        return True, str(response.choices[0].message.content)
    except Exception as e:
        return False, str(e)


def get_model_weight(model_name: str) -> int:
    """按优先级对不同大模型排序（回迁上游 9e6843f + 2eecfa4）。"""
    model_name = model_name.lower()
    if model_name.startswith(("gpt-5", "claude-4", "gemini-2", "gemini-3")):
        return 10
    if model_name.startswith("gpt-4"):
        return 5
    if model_name.startswith(("deepseek", "glm", "qwen", "doubao")):
        return 3
    return 0


def get_openai_models(base_url, api_key):
    try:
        # 创建OpenAI客户端并获取模型列表
        models = openai.OpenAI(
            base_url=base_url, api_key=api_key, timeout=5
        ).models.list()

        # 去除非文本模型
        non_text_models = (
            "tts",
            "transcribe",
            "realtime",
            "embedding",
            "vision",
            "audio",
            "search",
            "text-",
            "image",
            "whisper",
            "gpt-3.5",
            "gpt-4-",
        )
        model_ids = [
            model.id
            for model in models
            if not any(keyword in model.id.lower() for keyword in non_text_models)
        ]

        return sorted(model_ids, key=lambda x: (-get_model_weight(x), x))
    except Exception:
        return []
