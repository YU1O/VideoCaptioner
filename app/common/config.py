# coding:utf-8
from enum import Enum

from PyQt5.QtCore import QLocale
from PyQt5.QtGui import QColor
import openai
from qfluentwidgets import (
    qconfig,
    QConfig,
    ConfigItem,
    OptionsConfigItem,
    BoolValidator,
    OptionsValidator,
    RangeConfigItem,
    RangeValidator,
    Theme,
    FolderValidator,
    ConfigSerializer,
    EnumSerializer,
)

from app.config import WORK_PATH, SETTINGS_PATH
from app.core.utils.platform_utils import get_available_transcribe_models
from .local_paths import resolve_moss_asr_home, resolve_qwen3_asr_home
from ..core.entities import (
    LLMServiceEnum,
    SplitTypeEnum,
    SubtitleLayoutEnum,
    SubtitleRenderModeEnum,
    TargetLanguageEnum,
    TranscribeModelEnum,
    TranscribeLanguageEnum,
    TranscribeOutputFormatEnum,
    TranslatorServiceEnum,
    VideoQualityEnum,
    WhisperModelEnum,
    FasterWhisperModelEnum,
    VadMethodEnum,
)


class Language(Enum):
    """软件语言"""

    CHINESE_SIMPLIFIED = QLocale(QLocale.Chinese, QLocale.China)
    CHINESE_TRADITIONAL = QLocale(QLocale.Chinese, QLocale.HongKong)
    ENGLISH = QLocale(QLocale.English)
    AUTO = QLocale()


class LanguageSerializer(ConfigSerializer):
    """Language serializer"""

    def serialize(self, language):
        return language.value.name() if language != Language.AUTO else "Auto"

    def deserialize(self, value: str):
        return Language(QLocale(value)) if value != "Auto" else Language.AUTO


class PlatformAwareTranscribeModelValidator(OptionsValidator):
    """平台相关的转录模型验证器，在 macOS 上自动过滤掉 FasterWhisper"""

    def __init__(self):
        # 不调用父类的 __init__，因为我们要自定义 options
        self._options = get_available_transcribe_models()

    @property
    def options(self):
        return self._options

    def validate(self, value):
        return value in self._options

    def correct(self, value):
        return value if self.validate(value) else self._options[0]


class Config(QConfig):
    """应用配置"""

    # LLM配置
    llm_service = OptionsConfigItem(
        "LLM",
        "LLMService",
        LLMServiceEnum.PUBLIC,
        OptionsValidator(LLMServiceEnum),
        EnumSerializer(LLMServiceEnum),
    )

    openai_model = ConfigItem("LLM", "OpenAI_Model", "gpt-4o-mini")
    openai_api_key = ConfigItem("LLM", "OpenAI_API_Key", "")
    openai_api_base = ConfigItem("LLM", "OpenAI_API_Base", "https://api.openai.com/v1")

    silicon_cloud_model = ConfigItem("LLM", "SiliconCloud_Model", "gpt-4o-mini")
    silicon_cloud_api_key = ConfigItem("LLM", "SiliconCloud_API_Key", "")
    silicon_cloud_api_base = ConfigItem(
        "LLM", "SiliconCloud_API_Base", "https://api.siliconflow.cn/v1"
    )

    deepseek_model = ConfigItem("LLM", "DeepSeek_Model", "deepseek-chat")
    deepseek_api_key = ConfigItem("LLM", "DeepSeek_API_Key", "")
    deepseek_api_base = ConfigItem(
        "LLM", "DeepSeek_API_Base", "https://api.deepseek.com/v1"
    )

    ollama_model = ConfigItem("LLM", "Ollama_Model", "llama2")
    ollama_api_key = ConfigItem("LLM", "Ollama_API_Key", "ollama")
    ollama_api_base = ConfigItem("LLM", "Ollama_API_Base", "http://localhost:11434/v1")

    lm_studio_model = ConfigItem("LLM", "LmStudio_Model", "qwen2.5:7b")
    lm_studio_api_key = ConfigItem("LLM", "LmStudio_API_Key", "lmstudio")
    lm_studio_api_base = ConfigItem(
        "LLM", "LmStudio_API_Base", "http://localhost:1234/v1"
    )

    gemini_model = ConfigItem("LLM", "Gemini_Model", "gemini-pro")
    gemini_api_key = ConfigItem("LLM", "Gemini_API_Key", "")
    gemini_api_base = ConfigItem(
        "LLM",
        "Gemini_API_Base",
        "https://generativelanguage.googleapis.com/v1beta/openai/",
    )

    chatglm_model = ConfigItem("LLM", "ChatGLM_Model", "glm-4")
    chatglm_api_key = ConfigItem("LLM", "ChatGLM_API_Key", "")
    chatglm_api_base = ConfigItem(
        "LLM", "ChatGLM_API_Base", "https://open.bigmodel.cn/api/paas/v4"
    )

    # 公益模型
    public_model = ConfigItem("LLM", "Public_Model", "gpt-4o-mini")
    public_api_key = ConfigItem(
        "LLM", "Public_API_Key", "please-do-not-use-for-personal-purposes"
    )
    public_api_base = ConfigItem("LLM", "Public_API_Base", "https://ddg.bkfeng.top/v1")

    # ------------------- 翻译配置 -------------------
    translator_service = OptionsConfigItem(
        "Translate",
        "TranslatorServiceEnum",
        TranslatorServiceEnum.BING,
        OptionsValidator(TranslatorServiceEnum),
        EnumSerializer(TranslatorServiceEnum),
    )
    need_reflect_translate = ConfigItem(
        "Translate", "NeedReflectTranslate", False, BoolValidator()
    )
    deeplx_endpoint = ConfigItem("Translate", "DeeplxEndpoint", "")
    batch_size = RangeConfigItem("Translate", "BatchSize", 10, RangeValidator(5, 30))
    thread_num = RangeConfigItem("Translate", "ThreadNum", 10, RangeValidator(1, 100))

    # ------------------- 转录配置 -------------------
    transcribe_model = OptionsConfigItem(
        "Transcribe",
        "TranscribeModel",
        TranscribeModelEnum.BIJIAN,
        PlatformAwareTranscribeModelValidator(),
        EnumSerializer(TranscribeModelEnum),
    )
    transcribe_output_format = OptionsConfigItem(
        "Transcribe",
        "OutputFormat",
        TranscribeOutputFormatEnum.SRT,
        OptionsValidator(TranscribeOutputFormatEnum),
        EnumSerializer(TranscribeOutputFormatEnum),
    )
    transcribe_language = OptionsConfigItem(
        "Transcribe",
        "TranscribeLanguage",
        TranscribeLanguageEnum.AUTO,
        OptionsValidator(TranscribeLanguageEnum),
        EnumSerializer(TranscribeLanguageEnum),
    )

    # ------------------- Whisper Cpp 配置 -------------------
    whisper_model = OptionsConfigItem(
        "Whisper",
        "WhisperModel",
        WhisperModelEnum.TINY,
        OptionsValidator(WhisperModelEnum),
        EnumSerializer(WhisperModelEnum),
    )

    # ------------------- Faster Whisper 配置 -------------------
    faster_whisper_program = ConfigItem(
        "FasterWhisper",
        "Program",
        "faster-whisper-xxl.exe",
    )
    faster_whisper_model = OptionsConfigItem(
        "FasterWhisper",
        "Model",
        FasterWhisperModelEnum.TINY,
        OptionsValidator(FasterWhisperModelEnum),
        EnumSerializer(FasterWhisperModelEnum),
    )
    faster_whisper_model_dir = ConfigItem("FasterWhisper", "ModelDir", "")
    faster_whisper_device = OptionsConfigItem(
        "FasterWhisper", "Device", "cuda", OptionsValidator(["auto", "cuda", "cpu"])
    )
    # VAD 参数
    faster_whisper_vad_filter = ConfigItem(
        "FasterWhisper", "VadFilter", True, BoolValidator()
    )
    faster_whisper_vad_threshold = RangeConfigItem(
        "FasterWhisper", "VadThreshold", 0.4, RangeValidator(0, 1)
    )
    faster_whisper_vad_method = OptionsConfigItem(
        "FasterWhisper",
        "VadMethod",
        VadMethodEnum.SILERO_V4,
        OptionsValidator(VadMethodEnum),
        EnumSerializer(VadMethodEnum),
    )
    # 人声提取
    faster_whisper_ff_mdx_kim2 = ConfigItem(
        "FasterWhisper", "FfMdxKim2", False, BoolValidator()
    )
    # 文本处理参数
    faster_whisper_one_word = ConfigItem(
        "FasterWhisper", "OneWord", True, BoolValidator()
    )
    # 提示词
    faster_whisper_prompt = ConfigItem("FasterWhisper", "Prompt", "")

    # ------------------- Qwen3-ASR 配置 -------------------
    qwen3_asr_dir = ConfigItem(
        "Qwen3ASR",
        "AsrDir",
        str(resolve_qwen3_asr_home() / "models" / "Qwen3-ASR-1.7B"),
    )
    qwen3_aligner_dir = ConfigItem(
        "Qwen3ASR",
        "AlignerDir",
        str(resolve_qwen3_asr_home() / "models" / "Qwen3-ForcedAligner-0.6B"),
    )
    qwen3_device = OptionsConfigItem(
        "Qwen3ASR", "Device", "cuda", OptionsValidator(["auto", "cuda", "cpu"])
    )
    qwen3_prompt = ConfigItem("Qwen3ASR", "Prompt", "")
    qwen3_one_word = ConfigItem("Qwen3ASR", "OneWord", False, BoolValidator())
    qwen3_vad_filter = ConfigItem(
        "Qwen3ASR", "VadFilter", True, BoolValidator()
    )
    qwen3_vad_threshold = RangeConfigItem(
        "Qwen3ASR", "VadThreshold", 0.4, RangeValidator(0, 1)
    )
    qwen3_vad_method = OptionsConfigItem(
        "Qwen3ASR",
        "VadMethod",
        VadMethodEnum.SILERO_V4,
        OptionsValidator(VadMethodEnum),
        EnumSerializer(VadMethodEnum),
    )
    qwen3_ff_mdx_kim2 = ConfigItem(
        "Qwen3ASR", "FfMdxKim2", False, BoolValidator()
    )

    # ------------------- MOSS-Transcribe 配置 -------------------
    moss_model_dir = ConfigItem(
        "MOSS",
        "ModelDir",
        str(resolve_moss_asr_home() / "models" / "MOSS-Transcribe-Diarize"),
    )
    moss_device = OptionsConfigItem(
        "MOSS", "Device", "cuda", OptionsValidator(["auto", "cuda", "cpu"])
    )
    moss_prompt = ConfigItem("MOSS", "Prompt", "")
    moss_aligner_dir = ConfigItem(
        "MOSS",
        "AlignerDir",
        str(resolve_qwen3_asr_home() / "models" / "Qwen3-ForcedAligner-0.6B"),
    )
    moss_one_word = ConfigItem("MOSS", "OneWord", False, BoolValidator())
    moss_keep_speaker = ConfigItem("MOSS", "KeepSpeaker", False, BoolValidator())
    moss_vad_filter = ConfigItem("MOSS", "VadFilter", True, BoolValidator())
    moss_vad_threshold = RangeConfigItem(
        "MOSS", "VadThreshold", 0.4, RangeValidator(0, 1)
    )
    moss_vad_method = OptionsConfigItem(
        "MOSS",
        "VadMethod",
        VadMethodEnum.SILERO_V4,
        OptionsValidator(VadMethodEnum),
        EnumSerializer(VadMethodEnum),
    )
    moss_ff_mdx_kim2 = ConfigItem("MOSS", "FfMdxKim2", False, BoolValidator())

    # ------------------- Whisper API 配置 -------------------
    whisper_api_base = ConfigItem("WhisperAPI", "WhisperApiBase", "")
    whisper_api_key = ConfigItem("WhisperAPI", "WhisperApiKey", "")
    whisper_api_model = OptionsConfigItem("WhisperAPI", "WhisperApiModel", "")
    whisper_api_prompt = ConfigItem("WhisperAPI", "WhisperApiPrompt", "")

    # ------------------- 字幕配置 -------------------
    need_optimize = ConfigItem("Subtitle", "NeedOptimize", False, BoolValidator())
    need_translate = ConfigItem("Subtitle", "NeedTranslate", False, BoolValidator())
    need_split = ConfigItem("Subtitle", "NeedSplit", False, BoolValidator())
    split_type = OptionsConfigItem(
        "Subtitle",
        "SplitType",
        SplitTypeEnum.SENTENCE,
        OptionsValidator(SplitTypeEnum),
        EnumSerializer(SplitTypeEnum),
    )
    target_language = OptionsConfigItem(
        "Subtitle",
        "TargetLanguage",
        TargetLanguageEnum.CHINESE_SIMPLIFIED,
        OptionsValidator(TargetLanguageEnum),
        EnumSerializer(TargetLanguageEnum),
    )
    max_word_count_cjk = ConfigItem(
        "Subtitle", "MaxWordCountCJK", 25, RangeValidator(8, 100)
    )
    max_word_count_english = ConfigItem(
        "Subtitle", "MaxWordCountEnglish", 20, RangeValidator(8, 100)
    )
    needs_remove_punctuation = ConfigItem(
        "Subtitle", "NeedsRemovePunctuation", True, BoolValidator()
    )
    custom_prompt_text = ConfigItem("Subtitle", "CustomPromptText", "")

    # ------------------- 字幕合成配置 -------------------
    soft_subtitle = ConfigItem("Video", "SoftSubtitle", False, BoolValidator())
    use_subtitle_style = ConfigItem("Video", "UseSubtitleStyle", False, BoolValidator())
    need_video = ConfigItem("Video", "NeedVideo", True, BoolValidator())
    video_quality = OptionsConfigItem(
        "Video",
        "VideoQuality",
        VideoQualityEnum.MEDIUM,
        OptionsValidator(VideoQualityEnum),
        EnumSerializer(VideoQualityEnum),
    )

    # ------------------- 字幕样式配置 -------------------
    subtitle_style_name = ConfigItem("SubtitleStyle", "StyleName", "default")
    subtitle_layout = ConfigItem("SubtitleStyle", "Layout", "译文在上")
    subtitle_preview_image = ConfigItem("SubtitleStyle", "PreviewImage", "")
    subtitle_render_mode = OptionsConfigItem(
        "SubtitleStyle",
        "RenderMode",
        SubtitleRenderModeEnum.ROUNDED_BG,
        OptionsValidator(SubtitleRenderModeEnum),
        EnumSerializer(SubtitleRenderModeEnum),
    )
    rounded_bg_font_name = ConfigItem("RoundedBgStyle", "FontName", "Noto Sans SC")
    rounded_bg_font_size = RangeConfigItem(
        "RoundedBgStyle", "FontSize", 52, RangeValidator(16, 120)
    )
    rounded_bg_color = ConfigItem("RoundedBgStyle", "BgColor", "#191919C8")
    rounded_bg_text_color = ConfigItem("RoundedBgStyle", "TextColor", "#FFFFFF")
    rounded_bg_corner_radius = RangeConfigItem(
        "RoundedBgStyle", "CornerRadius", 12, RangeValidator(0, 50)
    )
    rounded_bg_padding_h = RangeConfigItem(
        "RoundedBgStyle", "PaddingH", 28, RangeValidator(4, 100)
    )
    rounded_bg_padding_v = RangeConfigItem(
        "RoundedBgStyle", "PaddingV", 14, RangeValidator(4, 50)
    )
    rounded_bg_margin_bottom = RangeConfigItem(
        "RoundedBgStyle", "MarginBottom", 60, RangeValidator(20, 300)
    )
    rounded_bg_line_spacing = RangeConfigItem(
        "RoundedBgStyle", "LineSpacing", 10, RangeValidator(0, 50)
    )
    rounded_bg_letter_spacing = RangeConfigItem(
        "RoundedBgStyle", "LetterSpacing", 0, RangeValidator(0, 20)
    )
    rounded_bg_max_width = RangeConfigItem(
        "RoundedBgStyle", "MaxWidth", 90, RangeValidator(30, 100)
    )
    rounded_bg_align = ConfigItem("RoundedBgStyle", "Align", "center")

    # ------------------- 保存配置 -------------------
    work_dir = ConfigItem("Save", "Work_Dir", WORK_PATH, FolderValidator())

    # ------------------- 缓存配置 -------------------
    cache_enabled = ConfigItem("Cache", "CacheEnabled", True, BoolValidator())

    # ------------------- 软件页面配置 -------------------
    micaEnabled = ConfigItem("MainWindow", "MicaEnabled", False, BoolValidator())
    dpiScale = OptionsConfigItem(
        "MainWindow",
        "DpiScale",
        "Auto",
        OptionsValidator([1, 1.25, 1.5, 1.75, 2, "Auto"]),
        restart=True,
    )
    language = OptionsConfigItem(
        "MainWindow",
        "Language",
        Language.AUTO,
        OptionsValidator(Language),
        LanguageSerializer(),
        restart=True,
    )

    # ------------------- 硬字幕 OCR 配置 -------------------
    paddleOcrDir = ConfigItem("Hardsub", "PaddleOcrDir", "")
    paddleOcrDevice = OptionsConfigItem(
        "Hardsub",
        "PaddleOcrDevice",
        "gpu:0",
        OptionsValidator(["gpu:0", "cpu"]),
    )
    paddleOcrLang = OptionsConfigItem(
        "Hardsub",
        "PaddleOcrLang",
        "ch",
        OptionsValidator(["ch", "korean"]),
    )
    paddleOcrWorkers = OptionsConfigItem(
        "Hardsub",
        "PaddleOcrWorkers",
        2,
        OptionsValidator([1, 2]),
    )

    # ------------------- 配音配置 -------------------
    dubbing_provider = OptionsConfigItem(
        "Dubbing",
        "Provider",
        "edge",
        OptionsValidator(["edge", "index_tts", "siliconflow", "gemini", "openai"]),
    )
    dubbing_edge_voice = ConfigItem(
        "Dubbing", "EdgeVoice", "zh-CN-XiaoxiaoNeural"
    )
    dubbing_index_tts_dir = ConfigItem(
        "Dubbing",
        "IndexTtsDir",
        "",
    )
    dubbing_index_tts_model = OptionsConfigItem(
        "Dubbing",
        "IndexTtsModel",
        "2.5",
        OptionsValidator(["2.5", "2"]),
    )
    dubbing_index_tts_ref_audio = ConfigItem(
        "Dubbing", "IndexTtsRefAudio", ""
    )
    dubbing_index_tts_lang = OptionsConfigItem(
        "Dubbing",
        "IndexTtsLang",
        "auto",
        OptionsValidator(["auto", "ZH", "EN", "JA", "ES", "AR"]),
    )
    dubbing_fit_timing = ConfigItem(
        "Dubbing", "FitTiming", True, BoolValidator()
    )
    dubbing_mix_original = ConfigItem(
        "Dubbing", "MixOriginal", False, BoolValidator()
    )
    dubbing_duck_original = ConfigItem(
        "Dubbing", "DuckOriginal", False, BoolValidator()
    )
    dubbing_original_volume = RangeConfigItem(
        "Dubbing", "OriginalVolume", 25, RangeValidator(0, 100)
    )
    dubbing_rewrite_too_long = ConfigItem(
        "Dubbing", "RewriteTooLong", False, BoolValidator()
    )
    dubbing_speed = ConfigItem("Dubbing", "Speed", 1.0)
    dubbing_gain = ConfigItem("Dubbing", "Gain", 0.0)
    dubbing_style_prompt = ConfigItem("Dubbing", "StylePrompt", "")
    dubbing_speaker_profiles = ConfigItem("Dubbing", "SpeakerProfiles", "{}")
    # SiliconFlow CosyVoice2
    dubbing_siliconflow_api_key = ConfigItem(
        "Dubbing", "SiliconFlowApiKey", ""
    )
    dubbing_siliconflow_api_base = ConfigItem(
        "Dubbing", "SiliconFlowApiBase", "https://api.siliconflow.cn/v1"
    )
    dubbing_siliconflow_model = ConfigItem(
        "Dubbing", "SiliconFlowModel", "FunAudioLLM/CosyVoice2-0.5B"
    )
    dubbing_siliconflow_voice = ConfigItem(
        "Dubbing", "SiliconFlowVoice", "FunAudioLLM/CosyVoice2-0.5B:anna"
    )
    dubbing_siliconflow_ref_audio = ConfigItem(
        "Dubbing", "SiliconFlowRefAudio", ""
    )
    dubbing_siliconflow_clone_text = ConfigItem(
        "Dubbing", "SiliconFlowCloneText", ""
    )
    # Google Gemini TTS
    dubbing_gemini_api_key = ConfigItem("Dubbing", "GeminiApiKey", "")
    dubbing_gemini_api_base = ConfigItem(
        "Dubbing",
        "GeminiApiBase",
        "https://generativelanguage.googleapis.com/v1beta",
    )
    dubbing_gemini_model = ConfigItem(
        "Dubbing", "GeminiModel", "gemini-3.1-flash-tts-preview"
    )
    dubbing_gemini_voice = ConfigItem("Dubbing", "GeminiVoice", "Kore")
    # OpenAI 兼容 TTS（/audio/speech）
    dubbing_openai_api_key = ConfigItem("Dubbing", "OpenAiApiKey", "")
    dubbing_openai_api_base = ConfigItem(
        "Dubbing", "OpenAiApiBase", "https://api.openai.com/v1"
    )
    dubbing_openai_model = ConfigItem("Dubbing", "OpenAiModel", "tts-1")
    dubbing_openai_voice = ConfigItem("Dubbing", "OpenAiVoice", "alloy")

    # ------------------- 更新配置 -------------------
    checkUpdateAtStartUp = ConfigItem(
        "Update", "CheckUpdateAtStartUp", True, BoolValidator()
    )


cfg = Config()
cfg.themeMode.value = Theme.DARK
cfg.themeColor.value = QColor("#ff28f08b")
qconfig.load(SETTINGS_PATH, cfg)
