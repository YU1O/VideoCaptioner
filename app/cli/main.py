import argparse
import contextlib
import io
import os
import sys
import tempfile
from pathlib import Path

AUDIO_EXTS = {
    ".mp3",
    ".wav",
    ".m4a",
    ".flac",
    ".aac",
    ".ogg",
    ".opus",
    ".wma",
}
VIDEO_OUTPUT_EXTS = {".mp4", ".mkv", ".mov", ".webm", ".avi", ".flv", ".ts", ".m4v"}
SUBTITLE_OUTPUT_EXTS = {".srt", ".ass", ".vtt", ".txt", ".json"}
ASR_CHOICES = [
    "bijian",
    "jianying",
    "faster-whisper",
    "whisper-cpp",
    "whisper-api",
    "qwen3",
    "moss",
]
TRANSLATOR_CHOICES = ["llm", "deeplx", "bing", "google"]
QUALITY_CHOICES = ["ultra", "high", "medium", "low"]
RENDER_MODE_CHOICES = ["ass", "rounded"]
FORMAT_CHOICES = ["srt", "ass", "vtt", "txt", "all"]
DUB_PROVIDER_CHOICES = ["edge", "index-tts", "siliconflow", "gemini", "openai"]
DUB_LANG_CHOICES = ["auto", "zh", "en", "ja", "es", "ar"]

_TARGET_LANG_CODES = {
    "zh": "CHINESE_SIMPLIFIED",
    "zh-cn": "CHINESE_SIMPLIFIED",
    "zh-hans": "CHINESE_SIMPLIFIED",
    "zh-tw": "CHINESE_TRADITIONAL",
    "zh-hant": "CHINESE_TRADITIONAL",
    "en": "ENGLISH",
    "en-us": "ENGLISH",
    "en-gb": "ENGLISH",
    "ja": "JAPANESE",
    "ko": "KOREAN",
    "yue": "YUE",
    "fr": "FRENCH",
    "de": "GERMAN",
    "es": "SPANISH",
    "ru": "RUSSIAN",
    "pt": "PORTUGUESE",
    "tr": "TURKISH",
    "pl": "POLISH",
    "nl": "DUTCH",
    "it": "ITALIAN",
    "id": "INDONESIAN",
    "hi": "HINDI",
    "fi": "FINNISH",
    "vi": "VIETNAMESE",
    "he": "HEBREW",
    "uk": "UKRAINIAN",
    "el": "GREEK",
    "ms": "MALAY",
    "cs": "CZECH",
    "ro": "ROMANIAN",
    "da": "DANISH",
    "hu": "HUNGARIAN",
    "ta": "TAMIL",
    "no": "NORWEGIAN",
    "th": "THAI",
    "ur": "URDU",
    "hr": "CROATIAN",
    "bg": "BULGARIAN",
    "lt": "LITHUANIAN",
    "la": "LATIN",
    "mi": "MAORI",
    "ml": "MALAYALAM",
    "cy": "WELSH",
    "sk": "SLOVAK",
    "te": "TELUGU",
    "fa": "PERSIAN",
    "lv": "LATVIAN",
    "bn": "BENGALI",
    "sr": "SERBIAN",
    "az": "AZERBAIJANI",
    "sl": "SLOVENIAN",
    "kn": "KANNADA",
    "et": "ESTONIAN",
    "mk": "MACEDONIAN",
    "br": "BRETON",
    "eu": "BASQUE",
    "is": "ICELANDIC",
    "hy": "ARMENIAN",
    "ne": "NEPALI",
    "mn": "MONGOLIAN",
    "bs": "BOSNIAN",
    "kk": "KAZAKH",
    "sq": "ALBANIAN",
    "sw": "SWAHILI",
    "gl": "GALICIAN",
    "mr": "MARATHI",
    "pa": "PUNJABI",
    "si": "SINHALA",
    "km": "KHMER",
    "sn": "SHONA",
    "yo": "YORUBA",
    "so": "SOMALI",
    "af": "AFRIKAANS",
    "oc": "OCCITAN",
    "ka": "GEORGIAN",
    "be": "BELARUSIAN",
    "tg": "TAJIK",
    "sd": "SINDHI",
    "gu": "GUJARATI",
    "am": "AMHARIC",
    "yi": "YIDDISH",
    "lo": "LAO",
    "uz": "UZBEK",
    "fo": "FAROESE",
    "ht": "HAITIAN_CREOLE",
    "ps": "PASHTO",
    "tk": "TURKMEN",
    "nn": "NYNORSK",
    "mt": "MALTESE",
    "sa": "SANSKRIT",
    "lb": "LUXEMBOURGISH",
    "my": "MYANMAR",
    "bo": "TIBETAN",
    "tl": "TAGALOG",
    "mg": "MALAGASY",
    "as": "ASSAMESE",
    "tt": "TATAR",
    "haw": "HAWAIIAN",
    "ln": "LINGALA",
    "ha": "HAUSA",
    "ba": "BASHKIR",
    "jw": "JAVANESE",
    "su": "SUNDANESE",
    "cantonese": "CANTONESE",
}


class CliError(Exception):
    """可预期的命令行错误。"""


@contextlib.contextmanager
def _quiet_stdout():
    with contextlib.redirect_stdout(io.StringIO()):
        yield


def _load_cfg():
    with _quiet_stdout():
        from app.common.config import cfg
    return cfg


def _load_core():
    with _quiet_stdout():
        from app.core import entities
        from app.core.task_factory import TaskFactory
    return entities, TaskFactory


def _load_thread(module_name: str, class_name: str):
    with _quiet_stdout():
        module = __import__(module_name, fromlist=[class_name])
    return getattr(module, class_name)


def _require_file(value: str) -> Path:
    path = Path(value).expanduser()
    if not path.exists():
        raise CliError(f"文件不存在: {path}")
    if not path.is_file():
        raise CliError(f"不是文件: {path}")
    return path.resolve()


def _resolve_output_path(
    value,
    default_path,
    allowed_exts=None,
) -> Path:
    default_path = Path(default_path)
    if not value:
        return default_path
    path = Path(value).expanduser()
    if path.exists() and path.is_dir():
        return (path / default_path.name).resolve()
    text = str(value)
    if text.endswith(("/", "\\")) or not path.suffix:
        return (path / default_path.name).resolve()
    path = path.resolve()
    if allowed_exts and path.suffix.lower() not in allowed_exts:
        allowed = ", ".join(sorted(allowed_exts))
        raise CliError(f"不支持的输出扩展名 {path.suffix}（可用: {allowed}）")
    return path


def _resolve_output_dir(value, default_dir) -> Path:
    path = Path(value or default_dir).expanduser().resolve()
    if path.exists() and not path.is_dir():
        raise CliError(f"输出目录不是文件夹: {path}")
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise CliError(f"无法创建输出目录 {path}: {exc}") from exc
    return path


def _resolve_transcribe_language(value: str, entities) -> str:
    text = str(value).strip()
    if text.lower() in ("auto", "自动检测", ""):
        return ""
    languages = entities.LANGUAGES
    if text in languages:
        return languages[text]
    lower_keys = {key.lower(): code for key, code in languages.items()}
    if text.lower() in lower_keys:
        return lower_keys[text.lower()]
    codes = {code.lower(): code for code in languages.values() if code}
    if text.lower() in codes:
        return codes[text.lower()]
    raise CliError(f"无法识别的源语言: {value}（例如 auto、zh、en、ja）")


def _resolve_target_language(value: str, entities):
    enum_cls = entities.TargetLanguageEnum
    text = str(value).strip()
    for member in enum_cls:
        if text.lower() == member.name.lower() or text == member.value:
            return member
    member_name = _TARGET_LANG_CODES.get(text.lower())
    if member_name:
        return enum_cls[member_name]
    raise CliError(
        f"无法识别的目标语言: {value}（可用如 zh-Hans、zh-Hant、en、ja、ko 或中文语言名）"
    )


def _resolve_layout(value: str, entities):
    enum_cls = entities.SubtitleLayoutEnum
    text = str(value).strip()
    aliases = {
        "target-above": enum_cls.TRANSLATE_ON_TOP,
        "translate-on-top": enum_cls.TRANSLATE_ON_TOP,
        "译文在上": enum_cls.TRANSLATE_ON_TOP,
        "source-above": enum_cls.ORIGINAL_ON_TOP,
        "original-on-top": enum_cls.ORIGINAL_ON_TOP,
        "原文在上": enum_cls.ORIGINAL_ON_TOP,
        "target-only": enum_cls.ONLY_TRANSLATE,
        "only-translate": enum_cls.ONLY_TRANSLATE,
        "仅译文": enum_cls.ONLY_TRANSLATE,
        "source-only": enum_cls.ONLY_ORIGINAL,
        "only-original": enum_cls.ONLY_ORIGINAL,
        "仅原文": enum_cls.ONLY_ORIGINAL,
    }
    if text.lower() in aliases:
        return aliases[text.lower()]
    for member in enum_cls:
        if text.lower() == member.name.lower() or text == member.value:
            return member
    raise CliError(
        f"无法识别的字幕布局: {value}"
        "（可用 target-above / source-above / target-only / source-only）"
    )


def _make_progress_printer(base=0, span=100, prefix=""):
    last = [-1]

    def printer(progress, message):
        try:
            value = float(progress)
        except (TypeError, ValueError):
            value = 0
        scaled = int(base + max(0, min(100, value)) * span / 100)
        scaled = max(0, min(100, scaled))
        if scaled == last[0]:
            return
        last[0] = scaled
        print(f"[{scaled:3d}%] {prefix}{message}", flush=True)

    return printer


def _run_thread(thread, stage: str, base=0, span=100, prefix=""):
    errors = []
    finished = []

    thread.progress.connect(_make_progress_printer(base, span, prefix))
    thread.error.connect(lambda message: errors.append(str(message)))
    thread.finished.connect(lambda *args: finished.append(args))
    thread.run()

    if errors:
        raise CliError(f"{stage}失败: {errors[-1]}")
    if not finished:
        raise CliError(f"{stage}未完成（未收到完成信号）")
    return finished[-1]


def _apply_transcribe_args(task, args, entities):
    config = task.transcribe_config
    asr = getattr(args, "asr", None)
    if asr:
        model_map = {
            "bijian": entities.TranscribeModelEnum.BIJIAN,
            "jianying": entities.TranscribeModelEnum.JIANYING,
            "faster-whisper": entities.TranscribeModelEnum.FASTER_WHISPER,
            "whisper-cpp": entities.TranscribeModelEnum.WHISPER_CPP,
            "whisper-api": entities.TranscribeModelEnum.WHISPER_API,
            "qwen3": entities.TranscribeModelEnum.QWEN3_ASR,
            "moss": entities.TranscribeModelEnum.MOSS_ASR,
        }
        config.transcribe_model = model_map[asr]

    language = getattr(args, "language", None)
    if language is not None:
        config.transcribe_language = _resolve_transcribe_language(language, entities)

    output_format = getattr(args, "format", None)
    if output_format:
        config.output_format = entities.TranscribeOutputFormatEnum(output_format.upper())

    word_timestamps = getattr(args, "word_timestamps", None)
    if word_timestamps is not None:
        config.need_word_time_stamp = bool(word_timestamps)

    device = getattr(args, "device", None)
    if device:
        model = config.transcribe_model
        if model == entities.TranscribeModelEnum.FASTER_WHISPER:
            config.faster_whisper_device = device
        elif model == entities.TranscribeModelEnum.QWEN3_ASR:
            config.qwen3_device = device
        elif model == entities.TranscribeModelEnum.MOSS_ASR:
            config.moss_device = device
        else:
            raise CliError(
                "--device 仅适用于 faster-whisper / qwen3 / moss 本地模型"
            )


def _apply_subtitle_args(config, args, entities):
    translator = getattr(args, "translator", None)
    target_language = getattr(args, "target_language", None)
    translate_flag = getattr(args, "translate", None)

    if translator and translate_flag is False:
        raise CliError("--translator 与 --no-translate 不能同时使用")
    if target_language and translate_flag is False:
        raise CliError("--target-language 与 --no-translate 不能同时使用")

    if translator:
        translator_map = {
            "llm": entities.TranslatorServiceEnum.OPENAI,
            "deeplx": entities.TranslatorServiceEnum.DEEPLX,
            "bing": entities.TranslatorServiceEnum.BING,
            "google": entities.TranslatorServiceEnum.GOOGLE,
        }
        config.translator_service = translator_map[translator]
    if target_language:
        config.target_language = _resolve_target_language(
            target_language, entities
        ).value
    if translator or target_language:
        config.need_translate = True
    if translate_flag is not None:
        config.need_translate = bool(translate_flag)

    optimize_flag = getattr(args, "optimize", None)
    if optimize_flag is not None:
        config.need_optimize = bool(optimize_flag)

    split_flag = getattr(args, "split", None)
    if split_flag is not None:
        config.need_split = bool(split_flag)

    if getattr(args, "reflect", False):
        config.need_reflect = True

    layout = getattr(args, "layout", None)
    if layout:
        config.subtitle_layout = _resolve_layout(layout, entities).value

    prompt = getattr(args, "prompt", None)
    if prompt is not None:
        config.custom_prompt_text = prompt

    api_key = getattr(args, "api_key", None)
    if api_key is not None:
        config.api_key = api_key
    api_base = getattr(args, "api_base", None)
    if api_base is not None:
        config.base_url = api_base
    model = getattr(args, "model", None)
    if model is not None:
        config.llm_model = model

    if not config.api_key:
        config.api_key = os.environ.get("OPENAI_API_KEY") or config.api_key
    if not config.base_url:
        config.base_url = os.environ.get("OPENAI_BASE_URL") or config.base_url


def _style_exists(style_name: str) -> bool:
    with _quiet_stdout():
        from app.core.subtitle.style_manager import load_style
    return (
        load_style(style_name, mode="ass") is not None
        or load_style(style_name, mode="rounded") is not None
    )


def _apply_style_name(config, style_name: str, TaskFactory):
    if not _style_exists(style_name):
        raise CliError(f"字幕样式不存在: {style_name}")
    config.ass_style = TaskFactory.get_subtitle_style(style_name) or ""
    config.rounded_style = TaskFactory.get_rounded_style(style_name)
    config.line_gap = TaskFactory.get_style_line_gap(style_name)


def _apply_synthesis_args(task, args, entities, TaskFactory):
    config = task.synthesis_config
    style_name = getattr(args, "style", None)
    no_style = getattr(args, "no_style", False)
    if style_name and no_style:
        raise CliError("--style 与 --no-style 不能同时使用")

    mode = getattr(args, "subtitle_mode", None)
    if mode == "soft":
        config.soft_subtitle = True
    elif mode == "hard":
        config.soft_subtitle = False

    quality = getattr(args, "quality", None)
    if quality:
        quality_map = {
            "ultra": entities.VideoQualityEnum.ULTRA_HIGH,
            "high": entities.VideoQualityEnum.HIGH,
            "medium": entities.VideoQualityEnum.MEDIUM,
            "low": entities.VideoQualityEnum.LOW,
        }
        config.video_quality = quality_map[quality]

    layout = getattr(args, "layout", None)
    if layout:
        config.subtitle_layout = _resolve_layout(layout, entities)

    style_enabled = None
    if style_name:
        _apply_style_name(config, style_name, TaskFactory)
        style_enabled = True
    elif no_style:
        style_enabled = False

    if mode == "hard" and style_enabled is None:
        cfg = _load_cfg()
        if cfg.use_subtitle_style.value:
            _apply_style_name(config, cfg.subtitle_style_name.value, TaskFactory)
            style_enabled = True

    render_mode = getattr(args, "render_mode", None)
    if render_mode:
        config.render_mode = (
            entities.SubtitleRenderModeEnum.ASS_STYLE
            if render_mode == "ass"
            else entities.SubtitleRenderModeEnum.ROUNDED_BG
        )
        if style_enabled is not False:
            if style_enabled is None:
                cfg = _load_cfg()
                _apply_style_name(config, cfg.subtitle_style_name.value, TaskFactory)
            style_enabled = True

    if style_enabled is not None:
        config.use_subtitle_style = bool(style_enabled)
    if config.soft_subtitle:
        config.use_subtitle_style = False


def _transcribe_output_paths(task) -> list[Path]:
    output_format = task.transcribe_config.output_format
    if output_format is None:
        formats = ["srt"]
    elif output_format.value == "All":
        formats = ["srt", "ass", "vtt", "txt"]
    else:
        formats = [output_format.value.lower()]
    if task.need_next_task:
        formats.append("srt")
    base = Path(task.output_path).with_suffix("")
    return [base.with_suffix(f".{fmt}") for fmt in dict.fromkeys(formats)]


def _cmd_transcribe(args) -> int:
    input_path = _require_file(args.input)
    entities, TaskFactory = _load_core()
    task = TaskFactory.create_transcribe_task(str(input_path), need_next_task=False)
    _apply_transcribe_args(task, args, entities)
    task.output_path = str(_resolve_output_path(args.output, task.output_path))
    if args.output and not getattr(args, "format", None):
        suffix = Path(task.output_path).suffix.lower().lstrip(".")
        if suffix in ("srt", "ass", "vtt", "txt"):
            task.transcribe_config.output_format = (
                entities.TranscribeOutputFormatEnum(suffix.upper())
            )

    thread_cls = _load_thread("app.thread.transcript_thread", "TranscriptThread")
    _run_thread(thread_cls(task), "转录")
    for output in _transcribe_output_paths(task):
        print(f"输出: {output}")
    return 0


def _cmd_subtitle(args) -> int:
    subtitle_path = _require_file(args.input)
    entities, TaskFactory = _load_core()
    task = TaskFactory.create_subtitle_task(
        str(subtitle_path), video_path=None, need_next_task=False
    )
    _apply_subtitle_args(task.subtitle_config, args, entities)
    task.output_path = str(
        _resolve_output_path(
            args.output,
            task.output_path,
            allowed_exts=SUBTITLE_OUTPUT_EXTS,
        )
    )

    thread_cls = _load_thread("app.thread.subtitle_thread", "SubtitleThread")
    _run_thread(thread_cls(task), "字幕处理")
    print(f"输出: {task.output_path}")
    return 0


def _cmd_synthesize(args) -> int:
    video_path = _require_file(args.video)
    subtitle_path = _require_file(args.subtitle)
    entities, TaskFactory = _load_core()
    task = TaskFactory.create_synthesis_task(str(video_path), str(subtitle_path))
    _apply_synthesis_args(task, args, entities, TaskFactory)
    task.output_path = str(
        _resolve_output_path(
            args.output,
            task.output_path,
            allowed_exts=VIDEO_OUTPUT_EXTS,
        )
    )

    thread_cls = _load_thread("app.thread.video_synthesis_thread", "VideoSynthesisThread")
    _run_thread(thread_cls(task), "视频合成")
    print(f"输出: {task.output_path}")
    return 0


def _cmd_process(args) -> int:
    input_path = _require_file(args.input)
    entities, TaskFactory = _load_core()
    audio_only = input_path.suffix.lower() in AUDIO_EXTS
    do_synthesize = not getattr(args, "no_synthesize", False) and not audio_only

    work_dir = None
    if getattr(args, "work_dir", None):
        work_dir = Path(args.work_dir).expanduser().resolve()
        work_dir.mkdir(parents=True, exist_ok=True)

    # 1. 转录
    transcribe_task = TaskFactory.create_transcribe_task(
        str(input_path), need_next_task=True
    )
    if work_dir:
        transcribe_task.output_path = str(
            work_dir
            / input_path.stem
            / "subtitle"
            / f"【原始字幕】{input_path.stem}.srt"
        )
    _apply_transcribe_args(transcribe_task, args, entities)
    if getattr(args, "split", None) is not None:
        transcribe_task.transcribe_config.need_word_time_stamp = bool(args.split)
    transcript_cls = _load_thread("app.thread.transcript_thread", "TranscriptThread")
    _run_thread(
        transcript_cls(transcribe_task),
        "转录",
        base=0,
        span=30,
        prefix="转录 ",
    )
    subtitle_input = transcribe_task.output_path

    # 2. 字幕处理
    subtitle_task = TaskFactory.create_subtitle_task(
        subtitle_input, video_path=None, need_next_task=do_synthesize
    )
    _apply_subtitle_args(subtitle_task.subtitle_config, args, entities)
    if not do_synthesize and args.output:
        subtitle_task.output_path = str(
            _resolve_output_path(
                args.output,
                subtitle_task.output_path,
                allowed_exts=SUBTITLE_OUTPUT_EXTS,
            )
        )
    subtitle_cls = _load_thread("app.thread.subtitle_thread", "SubtitleThread")
    _run_thread(
        subtitle_cls(subtitle_task),
        "字幕处理",
        base=30,
        span=35,
        prefix="字幕 ",
    )
    subtitle_output = subtitle_task.output_path

    if not do_synthesize:
        if audio_only and not getattr(args, "no_synthesize", False):
            print("提示: 输入为音频文件，跳过视频合成", file=sys.stderr)
        print(f"输出: {subtitle_output}")
        return 0

    # 3. 视频合成
    synthesis_task = TaskFactory.create_synthesis_task(
        str(input_path), str(subtitle_output)
    )
    _apply_synthesis_args(synthesis_task, args, entities, TaskFactory)
    synthesis_task.output_path = str(
        _resolve_output_path(
            args.output,
            synthesis_task.output_path,
            allowed_exts=VIDEO_OUTPUT_EXTS,
        )
    )
    synthesis_cls = _load_thread(
        "app.thread.video_synthesis_thread", "VideoSynthesisThread"
    )
    _run_thread(
        synthesis_cls(synthesis_task),
        "视频合成",
        base=65,
        span=35,
        prefix="合成 ",
    )
    print(f"输出: {synthesis_task.output_path}")
    return 0


def _cmd_dub(args) -> int:
    subtitle_path = _require_file(args.subtitle)
    video_path = _require_file(args.video) if args.video else None
    cfg = _load_cfg()
    from app.core.dubbing import (
        DubbingPipeline,
        SpeakerProfile,
        build_dubbing_config,
    )
    from app.core.tts import (
        GEMINI_VOICE_NAMES,
        index_tts_ready,
        is_valid_siliconflow_voice,
    )

    language = None
    if args.lang:
        language = "auto" if args.lang == "auto" else args.lang.upper()
    fit_timing = None
    if args.timing:
        fit_timing = args.timing != "none"
    mix_original = args.mix_original
    try:
        speaker_profiles = _build_speaker_profiles(args, SpeakerProfile)
        config = build_dubbing_config(
            cfg,
            provider=args.provider,
            voice=args.voice,
            ref_audio=args.ref_audio,
            clone_text=args.clone_text,
            api_key=args.api_key,
            api_base=args.api_base,
            model=args.model,
            index_tts_dir=args.index_tts_dir,
            index_tts_version=args.index_tts_version,
            language=language,
            speed=args.speed,
            gain=args.gain,
            style_prompt=args.style_prompt,
            fit_timing=fit_timing,
            mix_original=mix_original,
            audio_mode=args.audio_mode,
            original_volume=args.original_volume,
            rewrite_too_long=args.rewrite,
            speaker_profiles=speaker_profiles,
        )
    except ValueError as exc:
        raise CliError(str(exc)) from exc
    if args.no_cache:
        config.use_cache = False
    if args.max_speed is not None:
        if args.max_speed <= 1.0:
            raise CliError("--max-speed 必须大于 1.0")
        config.max_speed = float(args.max_speed)

    def _check_audio_file(value: str, label: str) -> None:
        if not Path(value).is_file():
            raise CliError(f"{label}不存在: {value}")

    if config.provider == "index_tts":
        if not config.voice:
            raise CliError("本地 IndexTTS 需要 --ref-audio 指定参考音频，或先在设置中保存参考音频")
        _check_audio_file(config.voice, "IndexTTS 参考音频")
        missing = index_tts_ready(config.index_tts_home, config.index_tts_model_version)
        if missing:
            raise CliError(missing)
        for name, profile in config.speaker_profiles.items():
            ref = profile.clone_audio_path or profile.voice
            if ref:
                _check_audio_file(ref, f"说话人 {name} 的参考音频")
    elif config.provider == "siliconflow":
        if not config.api_key:
            raise CliError("SiliconFlow 需要 API Key，可传 --api-key 或设置环境变量 SILICONFLOW_API_KEY")
        if not is_valid_siliconflow_voice(config.voice):
            raise CliError(f"未知的 SiliconFlow 音色: {config.voice}")
        for name, profile in config.speaker_profiles.items():
            if profile.voice and not is_valid_siliconflow_voice(profile.voice):
                raise CliError(f"说话人 {name} 的 SiliconFlow 音色无效: {profile.voice}")
            if profile.clone_audio_path:
                _check_audio_file(
                    profile.clone_audio_path, f"说话人 {name} 的参考音频"
                )
    elif config.provider == "gemini":
        if not config.api_key:
            raise CliError("Gemini TTS 需要 API Key，可传 --api-key 或设置环境变量 GEMINI_API_KEY")
        if config.voice and config.voice not in GEMINI_VOICE_NAMES:
            raise CliError(f"未知的 Gemini 音色: {config.voice}")
        for name, profile in config.speaker_profiles.items():
            if profile.voice and profile.voice not in GEMINI_VOICE_NAMES:
                raise CliError(f"说话人 {name} 的 Gemini 音色无效: {profile.voice}")
    elif config.provider == "openai":
        if not config.base_url.startswith(("http://", "https://")):
            raise CliError("OpenAI 兼容 TTS 需要有效的 --api-base（需以 http:// 或 https:// 开头）")
        if not config.model:
            raise CliError("OpenAI 兼容 TTS 需要 --model 指定模型名")
        if not config.voice:
            raise CliError("OpenAI 兼容 TTS 需要 --voice 指定音色")

    if video_path:
        video_output = _resolve_output_path(
            args.output,
            Path(video_path).with_name(Path(video_path).stem + ".dubbed.mp4"),
            VIDEO_OUTPUT_EXTS,
        )
        audio_output = _resolve_output_path(
            args.audio_output,
            Path(video_path).with_name(Path(video_path).stem + ".dubbed.wav"),
            {".wav", ".mp3", ".flac", ".m4a"},
        )
    else:
        video_output = None
        chosen = args.audio_output or args.output
        audio_output = _resolve_output_path(
            chosen,
            Path(subtitle_path).with_name(Path(subtitle_path).stem + ".dubbed.wav"),
            {".wav", ".mp3", ".flac", ".m4a"},
        )

    callback = None if getattr(args, "quiet", False) else _make_progress_printer(prefix="配音 ")
    try:
        with tempfile.TemporaryDirectory(prefix="vc-dub-") as work_dir:
            result = DubbingPipeline(config).run(
                str(subtitle_path),
                str(audio_output),
                work_dir=work_dir,
                video_path=str(video_path) if video_path else None,
                output_video_path=str(video_output) if video_output else None,
                text_track=getattr(args, "text_track", None) or "auto",
                callback=callback,
            )
    except Exception as exc:
        raise CliError(f"配音失败: {exc}") from exc

    print(f"配音音轨: {result.audio_path}")
    if result.video_path:
        print(f"配音视频: {result.video_path}")
    if result.warnings:
        print(f"提示: {len(result.warnings)} 句超出目标时长，已尽量变速贴合", file=sys.stderr)
    return 0


def _cmd_download(args) -> int:
    cfg = _load_cfg()
    output_dir = _resolve_output_dir(args.output, cfg.work_dir.value)
    from app.core.download.media import MediaDownloader

    downloader = MediaDownloader(
        args.url,
        str(output_dir),
        need_subtitle=not args.no_subtitle,
        need_thumbnail=args.thumbnail,
        on_progress=_make_progress_printer(),
    )
    try:
        video_path, subtitle_path, thumbnail_path, _ = downloader.run()
    except Exception as exc:
        raise CliError(f"下载失败: {exc}") from exc
    if not video_path:
        raise CliError("下载完成但未找到视频文件")
    print(f"视频: {video_path}")
    if subtitle_path:
        print(f"字幕: {subtitle_path}")
    if thumbnail_path:
        print(f"缩略图: {thumbnail_path}")
    return 0


def _parse_roi_arg(text: str):
    parts = [part.strip() for part in str(text).split(",")]
    if len(parts) != 4:
        raise CliError("--roi 格式应为 x,y,w,h（像素，原始分辨率），例如 96,612,1728,120")
    try:
        x, y, w, h = (int(part) for part in parts)
    except ValueError as exc:
        raise CliError("--roi 四个值都必须是整数") from exc
    if w <= 0 or h <= 0:
        raise CliError("--roi 的宽高必须大于 0")
    return x, y, w, h


def _resolve_hardsub_device(value: str) -> str:
    text = str(value or "").strip().lower()
    aliases = {
        "gpu": "gpu:0",
        "gpu:0": "gpu:0",
        "cuda": "gpu:0",
        "auto": "gpu:0",
        "cpu": "cpu",
    }
    if text not in aliases:
        raise CliError("OCR 设备仅支持 gpu:0 / cpu")
    return aliases[text]


def _cmd_extract_hardsub(args) -> int:
    input_path = _require_file(args.input)
    cfg = _load_cfg()
    from app.core.hardsub.config import HardsubConfig, RecognizeMode
    from app.core.hardsub.pipeline import extract_hardsub
    from app.core.hardsub.region import detect_subtitle_region
    from app.core.ocr.paddle_bridge import create_paddle_ocr_engine, paddle_ocr_ready

    roi = _parse_roi_arg(args.roi) if args.roi else None
    if args.no_auto_region and args.roi:
        raise CliError("--roi 与 --no-auto-region 不能同时使用")

    mode = RecognizeMode(args.mode)
    video_path = str(input_path)
    hardsub_cfg = HardsubConfig.from_mode(
        video_path,
        mode=mode,
        roi=roi,
        roi_is_manual=bool(roi),
    )
    if getattr(args, "interval", None):
        if args.interval <= 0:
            raise CliError("--interval 必须大于 0")
        hardsub_cfg.sample_interval = float(args.interval)

    explicit_dir = (
        getattr(args, "paddle_ocr_dir", None)
        or str(getattr(cfg, "paddleOcrDir", None).value or "").strip()
        or None
    )
    if explicit_dir and not Path(explicit_dir).is_dir():
        raise CliError(f"Paddle-OCR 项目目录不存在: {explicit_dir}")
    missing = paddle_ocr_ready(explicit_dir)
    if missing:
        raise CliError(missing)

    device_value = (
        getattr(args, "ocr_device", None)
        or str(getattr(cfg, "paddleOcrDevice", None).value or "gpu:0")
    )
    device = _resolve_hardsub_device(device_value)
    from app.core.ocr.paddle_bridge import OCR_LANGUAGES

    lang = str(
        getattr(args, "ocr_lang", None)
        or getattr(cfg, "paddleOcrLang", None).value
        or "ch"
    ).strip()
    if lang not in OCR_LANGUAGES:
        raise CliError(f"OCR 语言仅支持：{', '.join(OCR_LANGUAGES)}")
    workers_value = getattr(args, "ocr_workers", None)
    if workers_value is None:
        workers_value = getattr(cfg, "paddleOcrWorkers", None)
        workers_value = getattr(workers_value, "value", workers_value) or 2
    workers = int(workers_value)
    if workers not in (1, 2):
        raise CliError("--ocr-workers 仅支持 1 或 2")
    engines = [
        create_paddle_ocr_engine(home=explicit_dir, device=device, lang=lang)
        for _ in range(workers)
    ]
    engine = engines[0]
    try:
        if not getattr(args, "quiet", False):
            engines[0].warmup()
        if roi is None and not args.no_auto_region:
            printer = _make_progress_printer(prefix="检测字幕区域 ")
            print("检测字幕区域...", flush=True)
            try:
                detected = detect_subtitle_region(
                    video_path,
                    engine,
                    hardsub_cfg.region_sample_count,
                    on_progress=lambda pct: printer(pct, ""),
                )
            except Exception as exc:  # noqa: BLE001
                detected = None
                print(f"提示: 自动检测字幕区域失败，改用底部默认区域：{exc}", file=sys.stderr)
            if detected is not None:
                hardsub_cfg.roi = detected.roi
                hardsub_cfg.font_height = detected.font_height
                print(f"字幕区域: {detected.roi}", flush=True)
            else:
                print("未自动识别字幕区域，使用底部默认区域", flush=True)

        if getattr(args, "verbose", False):
            print(
                f"引擎: {engine.name}  模式: {mode.value}  抽帧间隔: "
                f"{hardsub_cfg.sample_interval:.2f}s  并发: {workers}  ROI: "
                f"{hardsub_cfg.roi or '底部默认带'}",
                flush=True,
            )

        printer = _make_progress_printer(prefix="识别硬字幕 ")

        def on_progress(progress) -> None:
            printer(progress.percent, f"{progress.cue_count} 条")

        data = extract_hardsub(hardsub_cfg, engines, on_progress=on_progress)
    finally:
        for item in engines:
            item.close()

    if not data.has_data():
        raise CliError(
            "未识别到字幕；可能是字幕区域不对，试试 --roi x,y,w,h 手动指定"
        )

    default_output = input_path.with_name(f"{input_path.stem}.hardsub.srt")
    out_path = _resolve_output_path(
        args.output, default_output, allowed_exts=SUBTITLE_OUTPUT_EXTS
    )
    data.save(str(out_path))
    print(f"字幕: {len(data)} 条")
    print(f"输出: {out_path}")
    return 0


def _add_transcribe_options(parser):
    parser.add_argument(
        "--asr",
        choices=ASR_CHOICES,
        help="ASR 引擎（默认沿用应用设置）",
    )
    parser.add_argument(
        "--language",
        help="源语言，如 zh、en、ja 或 auto（默认沿用应用设置）",
    )
    parser.add_argument(
        "--format",
        choices=FORMAT_CHOICES,
        help="字幕输出格式（默认沿用应用设置）",
    )
    parser.add_argument(
        "--word-timestamps",
        action="store_true",
        default=None,
        help="输出词级时间戳",
    )
    parser.add_argument(
        "--device",
        choices=["auto", "cuda", "cpu"],
        help="本地 ASR 设备（faster-whisper / qwen3 / moss）",
    )


def _add_subtitle_options(parser):
    parser.add_argument(
        "--translator",
        choices=TRANSLATOR_CHOICES,
        help="翻译服务：llm / deeplx / bing / google（指定后自动开启翻译）",
    )
    parser.add_argument(
        "--target-language",
        help="目标语言：zh-Hans、zh-Hant、en、ja、ko 或中文语言名（指定后自动开启翻译）",
    )
    translate_group = parser.add_mutually_exclusive_group()
    translate_group.add_argument(
        "--translate",
        dest="translate",
        action="store_const",
        const=True,
        default=None,
        help="开启翻译（默认沿用应用设置）",
    )
    translate_group.add_argument(
        "--no-translate",
        dest="translate",
        action="store_const",
        const=False,
        help="关闭翻译",
    )
    optimize_group = parser.add_mutually_exclusive_group()
    optimize_group.add_argument(
        "--optimize",
        dest="optimize",
        action="store_const",
        const=True,
        default=None,
        help="开启字幕优化（默认沿用应用设置）",
    )
    optimize_group.add_argument(
        "--no-optimize",
        dest="optimize",
        action="store_const",
        const=False,
        help="关闭字幕优化",
    )
    split_group = parser.add_mutually_exclusive_group()
    split_group.add_argument(
        "--split",
        dest="split",
        action="store_const",
        const=True,
        default=None,
        help="开启字幕断句（默认沿用应用设置）",
    )
    split_group.add_argument(
        "--no-split",
        dest="split",
        action="store_const",
        const=False,
        help="关闭字幕断句",
    )
    parser.add_argument(
        "--reflect",
        action="store_true",
        help="反思式翻译（仅 LLM 翻译）",
    )
    parser.add_argument("--prompt", help="自定义提示词")
    parser.add_argument("--api-key", help="LLM API Key（覆盖应用设置）")
    parser.add_argument("--api-base", help="LLM API Base（覆盖应用设置）")
    parser.add_argument("--model", help="LLM 模型名（覆盖应用设置）")


def _add_synthesis_options(parser):
    parser.add_argument(
        "--subtitle-mode",
        choices=["soft", "hard"],
        help="字幕模式：soft 软字幕 / hard 烧录（默认沿用应用设置）",
    )
    parser.add_argument(
        "--quality",
        choices=QUALITY_CHOICES,
        help="视频质量：ultra / high / medium / low",
    )
    parser.add_argument(
        "--style",
        help="字幕样式预设名称（自动启用样式字幕）",
    )
    parser.add_argument(
        "--no-style",
        action="store_true",
        help="关闭样式字幕",
    )
    parser.add_argument(
        "--render-mode",
        choices=RENDER_MODE_CHOICES,
        help="渲染模式：ass（描边样式）/ rounded（圆角背景）",
    )


def _add_layout_option(parser):
    parser.add_argument(
        "--layout",
        help="双语布局：target-above / source-above / target-only / source-only",
    )


def _split_speaker_mapping(raw: str, flag: str) -> tuple[str, str]:
    text = str(raw or "")
    if "=" not in text:
        raise CliError(f"{flag} 格式应为 NAME=VALUE")
    name, value = text.split("=", 1)
    name = name.strip()
    value = value.strip()
    if not name or not value:
        raise CliError(f"{flag} 的 NAME 和 VALUE 都不能为空")
    return name, value


def _build_speaker_profiles(args, profile_cls):
    profiles = {}
    for item in getattr(args, "speaker_voice", None) or []:
        name, value = _split_speaker_mapping(item, "--speaker-voice")
        profile = profiles.setdefault(name, profile_cls(name=name))
        profile.voice = value
    for item in getattr(args, "speaker_style", None) or []:
        name, value = _split_speaker_mapping(item, "--speaker-style")
        profile = profiles.setdefault(name, profile_cls(name=name))
        profile.style_prompt = value
    for item in getattr(args, "speaker_clone", None) or []:
        name, value = _split_speaker_mapping(item, "--speaker-clone")
        if "|" not in value:
            raise CliError("--speaker-clone 格式应为 NAME=AUDIO|TEXT")
        audio_path, transcript = value.split("|", 1)
        audio_path = audio_path.strip()
        transcript = transcript.strip()
        if not audio_path or not transcript:
            raise CliError("--speaker-clone 的 AUDIO 和 TEXT 都不能为空")
        profile = profiles.setdefault(name, profile_cls(name=name))
        profile.clone_audio_path = audio_path
        profile.clone_audio_text = transcript
    return profiles


def _add_dub_options(parser):
    parser.add_argument("subtitle", help="字幕文件（SRT / ASS / VTT / JSON）")
    parser.add_argument("--video", help="可选：把配音合入该视频，生成 .dubbed.mp4")
    parser.add_argument(
        "--provider",
        choices=DUB_PROVIDER_CHOICES,
        help="配音提供商：edge / index-tts（本地克隆）/ siliconflow / gemini / openai（OpenAI 兼容 TTS）",
    )
    parser.add_argument(
        "--voice",
        help="Edge/Gemini/SiliconFlow/OpenAI 兼容 TTS 音色；本地 IndexTTS 也可填参考音频路径",
    )
    parser.add_argument(
        "--ref-audio",
        help="参考音频：IndexTTS 克隆必填；SiliconFlow 克隆可选（配合 --clone-text）",
    )
    parser.add_argument(
        "--clone-text",
        help="SiliconFlow 参考音频对应的原文（使用参考音频克隆时必填）",
    )
    parser.add_argument(
        "--api-key",
        help="云端 TTS 的 API Key（SiliconFlow / Gemini / OpenAI 兼容 TTS，也可用对应环境变量）",
    )
    parser.add_argument("--api-base", help="云端 TTS 的 API 地址（OpenAI 兼容接口填到 /v1 或完整 /audio/speech）")
    parser.add_argument("--model", help="云端 TTS 的模型名（OpenAI 兼容接口默认 tts-1）")
    parser.add_argument("--index-tts-dir", help="Index-TTS 项目目录（默认 C:\\AI\\Index-TTS）")
    parser.add_argument(
        "--index-tts-version",
        choices=["2.5", "2"],
        help="IndexTTS 模型版本（默认 2.5，对应 checkpoints/）",
    )
    parser.add_argument(
        "--lang",
        choices=DUB_LANG_CHOICES,
        help="IndexTTS 朗读语言（默认自动判断）",
    )
    parser.add_argument(
        "--text-track",
        choices=["auto", "source", "target"],
        help="使用字幕原文还是译文配音（默认自动，优先译文）",
    )
    parser.add_argument(
        "--timing",
        choices=["balanced", "none"],
        help="时长贴合：balanced=短句保持自然语速，超时小幅加速；none=不调整速度",
    )
    parser.add_argument(
        "--max-speed",
        type=float,
        help="超时贴合的最大加速倍率（默认 1.4；仍超出时会淡出截断并提示，避免叠音）",
    )
    parser.add_argument(
        "--speed",
        type=float,
        help="全局语速倍率 0.5～2.0（默认 1.0）",
    )
    parser.add_argument(
        "--gain",
        type=float,
        help="音量增益 dB，-10～10（默认 0）",
    )
    parser.add_argument(
        "--style-prompt",
        help="风格提示（SiliconFlow / Gemini 生效）",
    )
    parser.add_argument(
        "--speaker-voice",
        action="append",
        metavar="NAME=VOICE",
        help="按说话人指定音色；可重复。IndexTTS 可填该角色的参考音频路径",
    )
    parser.add_argument(
        "--speaker-style",
        action="append",
        metavar="NAME=PROMPT",
        help="按说话人指定风格提示；可重复（SiliconFlow / Gemini 生效）",
    )
    parser.add_argument(
        "--speaker-clone",
        action="append",
        metavar="NAME=AUDIO|TEXT",
        help="按说话人指定克隆参考音频与原文；可重复（SiliconFlow 克隆必填原文）",
    )
    mix_group = parser.add_mutually_exclusive_group()
    mix_group.add_argument(
        "--mix-original",
        dest="mix_original",
        action="store_true",
        default=None,
        help="配音与原视频声音混合，不替换原声",
    )
    mix_group.add_argument(
        "--no-mix-original",
        dest="mix_original",
        action="store_false",
        help="替换原视频声音",
    )
    parser.add_argument(
        "--audio-mode",
        choices=["replace", "mix", "duck"],
        help="原声处理：replace=替换 / mix=固定音量混合 / duck=配音时自动压低原声",
    )
    parser.add_argument(
        "--original-volume",
        type=float,
        help="混合时原声音量（0～1，默认沿用应用设置 0.25）",
    )
    rewrite_group = parser.add_mutually_exclusive_group()
    rewrite_group.add_argument(
        "--rewrite",
        dest="rewrite",
        action="store_const",
        const=True,
        default=None,
        help="用当前 LLM 压缩过长的台词（仅用于配音）",
    )
    rewrite_group.add_argument(
        "--no-rewrite",
        dest="rewrite",
        action="store_const",
        const=False,
        help="不压缩过长台词",
    )
    parser.add_argument("--no-cache", action="store_true", help="不使用分段配音缓存")
    parser.add_argument("--quiet", action="store_true", help="不显示进度")
    parser.add_argument("--audio-output", help="配音音轨输出文件（默认源文件旁 .dubbed.wav）")
    parser.add_argument("-o", "--output", help="输出视频（有 --video 时）或音轨文件/目录")


def build_parser():
    parser = argparse.ArgumentParser(
        prog="cli.py",
        description=(
            "VideoCaptioner 命令行薄适配层：复用本地应用设置和现有任务线程。\n"
            "未显式传入的选项默认沿用本地应用设置（settings.json）。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            "  cli.py transcribe video.mp4 --format srt -o out.srt\n"
            "  cli.py subtitle in.srt --translator bing --target-language en -o out.srt\n"
            "  cli.py synthesize video.mp4 -s sub.srt --subtitle-mode hard -o out.mp4\n"
            "  cli.py process video.mp4 --translator bing --target-language zh-Hans\n"
            "  cli.py dub sub.srt --video video.mp4 --provider edge\n"
            "  cli.py dub sub.srt --provider index-tts --ref-audio voice.wav\n"
            "  cli.py dub sub.srt --provider siliconflow --api-key KEY --ref-audio ref.wav --clone-text 原文\n"
            "  cli.py dub sub.srt --provider gemini --api-key KEY --voice Kore\n"
            "  cli.py dub sub.srt --provider openai --api-base http://127.0.0.1:8000/v1 --model tts-1 --voice alloy\n"
            "  cli.py download <url> -o downloads\n"
            "  cli.py extract-hardsub video.mp4 -o out.srt\n"
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    p = subparsers.add_parser("transcribe", help="语音转字幕")
    p.add_argument("input", help="音频或视频文件")
    _add_transcribe_options(p)
    p.add_argument("-o", "--output", help="输出文件或目录")
    p.set_defaults(func=_cmd_transcribe)

    p = subparsers.add_parser("subtitle", help="字幕断句 / 优化 / 翻译")
    p.add_argument("input", help="字幕文件")
    _add_subtitle_options(p)
    _add_layout_option(p)
    p.add_argument("-o", "--output", help="输出字幕文件或目录")
    p.set_defaults(func=_cmd_subtitle)

    p = subparsers.add_parser("synthesize", help="将字幕合成到视频")
    p.add_argument("video", help="视频文件")
    p.add_argument("-s", "--subtitle", required=True, help="字幕文件")
    _add_synthesis_options(p)
    _add_layout_option(p)
    p.add_argument("-o", "--output", help="输出视频文件或目录")
    p.set_defaults(func=_cmd_synthesize)

    p = subparsers.add_parser("process", help="全流程：转录 → 字幕处理 → 合成")
    p.add_argument("input", help="音频或视频文件")
    _add_transcribe_options(p)
    _add_subtitle_options(p)
    _add_synthesis_options(p)
    _add_layout_option(p)
    p.add_argument("--no-synthesize", action="store_true", help="只输出字幕，跳过视频合成")
    p.add_argument("--work-dir", help="中间文件目录（默认沿用应用设置的工作目录）")
    p.add_argument("-o", "--output", help="输出视频/字幕文件或目录")
    p.set_defaults(func=_cmd_process)

    p = subparsers.add_parser("dub", help="根据字幕生成配音音轨，可选合入视频")
    _add_dub_options(p)
    p.set_defaults(func=_cmd_dub)

    p = subparsers.add_parser("download", help="从 URL 下载视频与字幕")
    p.add_argument("url", help="视频 URL")
    p.add_argument("-o", "--output", help="下载目录（默认沿用应用设置的工作目录）")
    p.add_argument("--no-subtitle", action="store_true", help="不下载字幕")
    p.add_argument("--thumbnail", action="store_true", help="下载缩略图")
    p.set_defaults(func=_cmd_download)

    p = subparsers.add_parser(
        "extract-hardsub", help="从视频画面 OCR 提取硬字幕（本地 PaddleOCR PP-OCRv6）"
    )
    p.add_argument("input", help="视频文件")
    p.add_argument(
        "--mode",
        choices=["fast", "standard", "accurate"],
        default="standard",
        help="抽帧密度档位：fast 0.5s / standard 0.3s / accurate 0.2s",
    )
    p.add_argument(
        "--interval",
        type=float,
        help="自定义抽帧间隔（秒），覆盖 --mode 的预设",
    )
    p.add_argument(
        "--roi",
        help="手动字幕区 x,y,w,h（原始分辨率像素）；指定后所见即所得，不套居中/字号过滤",
    )
    p.add_argument(
        "--no-auto-region",
        action="store_true",
        help="跳过自动检测字幕区域，直接使用底部默认区域",
    )
    p.add_argument(
        "--ocr-device",
        "--device",
        dest="ocr_device",
        choices=["gpu:0", "cpu", "cuda", "auto"],
        help="Paddle-OCR 设备（默认沿用应用设置，一般为 gpu:0）",
    )
    p.add_argument(
        "--ocr-lang",
        choices=["ch", "korean"],
        help="OCR 语言模型（默认沿用应用设置，ch=PP-OCRv6 中/英/日文，korean=PP-OCRv5 韩文）",
    )
    p.add_argument(
        "--ocr-workers",
        type=int,
        choices=[1, 2],
        help="OCR 并发进程数（1 或 2；默认沿用应用设置，通常为 2）",
    )
    p.add_argument(
        "--paddle-ocr-dir",
        help="Paddle-OCR 项目目录（含 bridge.py 与 .venv）",
    )
    p.add_argument("-o", "--output", help="输出字幕文件（默认视频旁 {stem}.hardsub.srt）")
    p.set_defaults(func=_cmd_extract_hardsub)

    return parser


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except CliError as exc:
        print(f"错误: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("已取消", file=sys.stderr)
        return 130
    except Exception as exc:
        if os.environ.get("VIDEOCAPTIONER_CLI_DEBUG"):
            raise
        print(f"错误: {exc}", file=sys.stderr)
        return 1
