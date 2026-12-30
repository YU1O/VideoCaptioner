import json
import math
import re
from difflib import SequenceMatcher
from pathlib import Path
from typing import List, Tuple
import os
import platform


def handle_long_path(path: str) -> str:
    """处理Windows系统中的长路径问题

    Args:
        path: 原始路径

    Returns:
        处理后的路径
    """
    # 检查是否是Windows系统
    if platform.system() == "Windows":
        # 如果路径长度超过260个字符，添加\\?\前缀
        if len(path) > 260 and not path.startswith("\\\\?\\"):
            # 转换为绝对路径
            abs_path = os.path.abspath(path)
            return f"\\\\?\\{abs_path}"
    return path


# 轻量字幕语言判断：不引入 langdetect，按 Unicode 文字体系 + 常见拉丁语言停用词区分
_SCRIPT_PATTERNS = {
    "han": re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]"),
    "kana": re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]"),
    "hangul": re.compile(r"[\uac00-\ud7af\u1100-\u11ff\u3130-\u318f]"),
    "latin": re.compile(r"[A-Za-z\u00c0-\u024f\u1e00-\u1eff]"),
    "cyrillic": re.compile(r"[\u0400-\u052f]"),
    "arabic": re.compile(r"[\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff]"),
    "hebrew": re.compile(r"[\u0590-\u05ff]"),
    "devanagari": re.compile(r"[\u0900-\u097f]"),
    "thai": re.compile(r"[\u0e00-\u0e7f]"),
    "greek": re.compile(r"[\u0370-\u03ff]"),
}

_SCRIPT_LANGUAGE_MAP = {
    "cyrillic": "cyrillic",
    "arabic": "ar",
    "hebrew": "he",
    "devanagari": "hi",
    "thai": "th",
    "greek": "el",
}

# 只用来辅助区分拉丁字母语言；命中不足时回退为通用的 latin，避免误判
_LATIN_STOPWORDS = {
    "en": {
        "the", "and", "to", "of", "a", "in", "is", "you", "that", "it",
        "for", "on", "with", "as", "are", "this", "be", "not", "have", "i",
        "we", "they", "he", "she", "what", "how", "do", "does", "can", "will",
        "my", "your", "our", "me", "was", "were", "at", "by", "from", "but",
        "or", "an", "if", "so", "know", "just", "like", "don't", "it's",
        "i'm", "you're", "hello", "thank", "thanks", "please", "yes",
    },
    "fr": {
        "le", "la", "les", "un", "une", "des", "de", "du", "et", "est", "en",
        "que", "qui", "dans", "pour", "pas", "ce", "cette", "il", "elle",
        "vous", "nous", "je", "tu", "ne", "sur", "avec", "au", "aux", "se",
        "son", "sa", "ses", "mais", "ou", "où", "comme", "tout", "bien",
        "bonjour", "merci", "oui", "non", "s'il", "plaît",
    },
    "de": {
        "der", "die", "das", "und", "ist", "nicht", "ein", "eine", "ich",
        "du", "er", "sie", "es", "wir", "ihr", "zu", "mit", "auf", "für",
        "von", "den", "dem", "des", "sich", "auch", "wie", "was", "wer", "wo",
        "aber", "oder", "wenn", "noch", "schon", "hallo", "danke", "ja",
        "nein",
    },
    "es": {
        "el", "la", "los", "las", "un", "una", "y", "es", "en", "que", "de",
        "del", "por", "para", "con", "no", "se", "su", "sus", "me", "te", "lo",
        "como", "pero", "más", "hola", "gracias", "sí", "está", "son",
    },
    "pt": {
        "o", "a", "os", "as", "um", "uma", "e", "é", "em", "que", "de",
        "do", "da", "dos", "das", "para", "com", "não", "se", "por", "mais",
        "como", "mas", "você", "eu", "ele", "ela", "olá", "obrigado",
        "obrigada", "sim",
    },
    "it": {
        "il", "lo", "la", "i", "gli", "le", "un", "una", "e", "è", "in",
        "che", "di", "del", "della", "per", "con", "non", "si", "su", "come",
        "ma", "più", "ciao", "grazie", "sì", "sono",
    },
    "nl": {
        "de", "het", "een", "en", "is", "niet", "ik", "jij", "hij", "zij",
        "wij", "van", "op", "met", "voor", "dat", "die", "dit", "er", "maar",
        "of", "hoe", "wat", "hallo", "dank", "ja", "nee",
    },
}
_LATIN_LANGUAGE_LABELS = set(_LATIN_STOPWORDS) | {"latin"}


def _detect_latin_language(text: str) -> str:
    tokens = re.findall(
        r"[a-z\u00c0-\u024f\u1e00-\u1eff]+(?:'[a-z]+)?",
        text.lower().replace("’", "'"),
    )
    if not tokens:
        return "latin"

    scores = {
        lang: sum(1 for token in tokens if token in words)
        for lang, words in _LATIN_STOPWORDS.items()
    }
    best_lang, best_score = max(scores.items(), key=lambda item: item[1])
    if best_score == 0:
        return "latin"
    second_score = max(
        (score for lang, score in scores.items() if lang != best_lang), default=0
    )
    if best_score <= second_score:
        return "latin"
    return best_lang


def _detect_language_hint(text: str) -> str:
    """Return a lightweight language/script label for one subtitle line."""
    if not text:
        return ""
    # 去掉常见字幕标签，避免 HTML/ASS 标记干扰文字统计
    cleaned = re.sub(r"<[^>]+>|\{[^}]*\}", " ", text)
    counts = {
        name: len(pattern.findall(cleaned))
        for name, pattern in _SCRIPT_PATTERNS.items()
    }
    total = sum(counts.values())
    if total == 0:
        return ""

    han = counts["han"]
    kana = counts["kana"]
    hangul = counts["hangul"]
    if kana > 0 and han + kana >= total * 0.5:
        return "ja"
    if hangul > 0 and hangul >= total * 0.5:
        return "ko"

    dominant = max(counts, key=counts.get)
    if dominant == "han":
        return "zh"
    if dominant == "latin":
        return _detect_latin_language(cleaned)
    return _SCRIPT_LANGUAGE_MAP.get(dominant, dominant)


def _is_different_language(first: str, second: str) -> bool:
    first_lang = _detect_language_hint(first)
    second_lang = _detect_language_hint(second)
    if not first_lang or not second_lang or first_lang == second_lang:
        return False
    # 同属拉丁字母但其中一方无法确定具体语言时，不按不同语言处理
    if (
        first_lang in _LATIN_LANGUAGE_LABELS
        and second_lang in _LATIN_LANGUAGE_LABELS
    ):
        return first_lang != "latin" and second_lang != "latin"
    return True


def _is_same_language_revision(first: str, second: str) -> bool:
    """判断同语种的两行字幕是否像原文与校订稿的平行双轨。

    普通换行的两行字幕通常语义连续、差异较大；而同一句子的校订稿
    在忽略标点/空白后仍然高度相似。
    """
    first_clean = "".join(ch.casefold() for ch in first if ch.isalnum())
    second_clean = "".join(ch.casefold() for ch in second if ch.isalnum())
    if not first_clean or not second_clean:
        return False
    return (
        SequenceMatcher(None, first_clean, second_clean).ratio() >= 0.55
    )


class ASRDataSeg:
    def __init__(
        self, text: str, start_time: int, end_time: int, translated_text: str = ""
    ):
        self.text = text
        self.translated_text = translated_text
        self.start_time = start_time
        self.end_time = end_time

    def to_srt_ts(self) -> str:
        """Convert to SRT timestamp format"""
        return f"{self._ms_to_srt_time(self.start_time)} --> {self._ms_to_srt_time(self.end_time)}"

    def to_lrc_ts(self) -> str:
        """Convert to LRC timestamp format"""
        return f"[{self._ms_to_lrc_time(self.start_time)}]"

    def to_ass_ts(self) -> Tuple[str, str]:
        """Convert to ASS timestamp format"""
        return self._ms_to_ass_ts(self.start_time), self._ms_to_ass_ts(self.end_time)

    def _ms_to_lrc_time(self, ms: int) -> str:
        seconds = ms / 1000
        minutes, seconds = divmod(seconds, 60)
        return f"{int(minutes):02}:{seconds:.2f}"

    @staticmethod
    def _ms_to_srt_time(ms: int) -> str:
        """Convert milliseconds to SRT time format (HH:MM:SS,mmm)"""
        total_seconds, milliseconds = divmod(ms, 1000)
        minutes, seconds = divmod(total_seconds, 60)
        hours, minutes = divmod(minutes, 60)
        return f"{int(hours):02}:{int(minutes):02}:{int(seconds):02},{int(milliseconds):03}"

    @staticmethod
    def _ms_to_ass_ts(ms: int) -> str:
        """Convert milliseconds to ASS timestamp format (H:MM:SS.cc)"""
        total_seconds, milliseconds = divmod(ms, 1000)
        minutes, seconds = divmod(total_seconds, 60)
        hours, minutes = divmod(minutes, 60)
        centiseconds = int(milliseconds / 10)
        return f"{int(hours):01}:{int(minutes):02}:{int(seconds):02}.{centiseconds:02}"

    @property
    def transcript(self) -> str:
        """Return segment text"""
        return self.text

    def __str__(self) -> str:
        return f"ASRDataSeg({self.text}, {self.start_time}, {self.end_time})"


class ASRData:
    def __init__(self, segments: List[ASRDataSeg]):
        # 去除 segments.text 为空的
        filtered_segments = [seg for seg in segments if seg.text and seg.text.strip()]
        filtered_segments.sort(key=lambda x: x.start_time)
        self.segments = filtered_segments

    def __iter__(self):
        return iter(self.segments)

    def __len__(self) -> int:
        return len(self.segments)

    def has_data(self) -> bool:
        """Check if there are any utterances"""
        return len(self.segments) > 0

    def is_word_timestamp(self) -> bool:
        """
        判断是否是字级时间戳
        规则：
        1. 对于英文，每个segment应该只包含一个单词
        2. 对于中文，每个segment应该只包含一个汉字
        3. 允许20%的误差率
        """
        if not self.segments:
            return False

        valid_segments = 0
        total_segments = len(self.segments)

        for seg in self.segments:
            text = seg.text.strip()
            # 检查是否只包含一个英文单词或一个汉字
            if (len(text.split()) == 1 and text.isascii()) or len(text.strip()) <= 2:
                valid_segments += 1
        return (valid_segments / total_segments) >= 0.8

    def split_to_word_segments(self) -> "ASRData":
        """
        将当前ASRData中的每个segment按字词分割，并按音素计算时间戳
        每4个字符视为一个音素单位进行时间分配

        Returns:
            ASRData: 包含分割后字词级别segments的新ASRData实例
        """
        CHARS_PER_PHONEME = 4  # 每个音素包含的字符数
        new_segments = []

        for seg in self.segments:
            text = seg.text
            duration = seg.end_time - seg.start_time

            # 匹配所有有效字符（包括数字和各种语言）
            pattern = (
                # 以单词形式出现的语言(连续提取)
                r"[a-zA-Z\u00c0-\u00ff\u0100-\u017f']+(?:-[a-zA-Z0-9\u00c0-\u00ff\u0100-\u017f']+)*"  # 拉丁词(含连字符复合词如 GPT-4 / well-known)
                r"|[\u0400-\u04ff]+"  # 西里尔字母(俄语等)
                r"|[\u0370-\u03ff]+"  # 希腊语
                r"|[\u0600-\u06ff]+"  # 阿拉伯语
                r"|[\u0590-\u05ff]+"  # 希伯来语
                r"|\d+(?:-\d+)+"  # 数值范围(如 20-50，保留连字符不拆开)
                r"|\d+"  # 数字
                # 以单字形式出现的语言(单字提取)
                r"|[\u4e00-\u9fff]"  # 中文
                r"|[\u3040-\u309f]"  # 日文平假名
                r"|[\u30a0-\u30ff]"  # 日文片假名
                r"|[\uac00-\ud7af]"  # 韩文
                r"|[\u0e00-\u0e7f][\u0e30-\u0e3a\u0e47-\u0e4e]*"  # 泰文基字符及其音标组合
                r"|[\u0900-\u097f]"  # 天城文(印地语等)
                r"|[\u0980-\u09ff]"  # 孟加拉语
                r"|[\u0e80-\u0eff]"  # 老挝文
                r"|[\u1000-\u109f]"  # 缅甸文
            )
            words = re.finditer(pattern, text)
            words_list = list(words)

            if not words_list:
                continue

            # 计算总音素数
            total_phonemes = sum(
                math.ceil(len(w.group()) / CHARS_PER_PHONEME) for w in words_list
            )
            time_per_phoneme = duration / max(total_phonemes, 1)  # 防止除零

            current_time = seg.start_time
            for word_match in words_list:
                word = word_match.group()
                # 计算当前词的音素数
                word_phonemes = math.ceil(len(word) / CHARS_PER_PHONEME)
                word_duration = int(time_per_phoneme * word_phonemes)

                # 创建新的字词级segment
                word_end_time = min(current_time + word_duration, seg.end_time)
                new_segments.append(
                    ASRDataSeg(
                        text=word, start_time=current_time, end_time=word_end_time
                    )
                )

                current_time = word_end_time

        self.segments = new_segments
        return self

    def remove_punctuation(self) -> "ASRData":
        """
        移除字幕中的标点符号(中文逗号、句号)
        """
        punctuation = r"[，。]"
        for seg in self.segments:

            seg.text = re.sub(f"{punctuation}+$", "", seg.text.strip())
            seg.translated_text = re.sub(
                f"{punctuation}+$", "", seg.translated_text.strip()
            )
        return self

    def save(
        self, save_path: str, ass_style: str = None, layout: str = "原文在上"
    ) -> None:
        """
        Save the ASRData to a file

        Args:
            save_path: 保存路径
            ass_style: ASS样式字符串,为空则使用默认样式
            layout: 字幕布局,可选值["原文在上", "译文在上", "仅原文", "仅译文"]
        """
        # 处理Windows长路径问题
        save_path = handle_long_path(save_path)

        # 创建目录
        Path(save_path).parent.mkdir(parents=True, exist_ok=True)

        if save_path.endswith(".srt"):
            self.to_srt(save_path=save_path, layout=layout)
        elif save_path.endswith(".vtt"):
            self.to_vtt(save_path=save_path, layout=layout)
        elif save_path.endswith(".txt"):
            self.to_txt(save_path=save_path, layout=layout)
        elif save_path.endswith(".json"):
            with open(save_path, "w", encoding="utf-8") as f:
                json.dump(self.to_json(), f, ensure_ascii=False, indent=2)
        elif save_path.endswith(".ass"):
            self.to_ass(save_path=save_path, style_str=ass_style, layout=layout)
        else:
            raise ValueError(f"Unsupported file extension: {save_path}")

    def to_txt(self, save_path=None, layout: str = "原文在上") -> str:
        """Convert to plain text subtitle format (without timestamps)"""
        result = []
        for seg in self.segments:
            # 检查是否有换行符
            original = seg.text
            translated = seg.translated_text

            # 根据字幕类型组织文本
            if layout == "原文在上":
                text = f"{original}\n{translated}" if translated else original
            elif layout == "译文在上":
                text = f"{translated}\n{original}" if translated else original
            elif layout == "仅原文":
                text = original
            elif layout == "仅译文":
                text = translated if translated else original
            else:
                text = seg.transcript
            result.append(text)
        text = "\n".join(result)
        if save_path:
            # 处理Windows长路径问题
            save_path = handle_long_path(save_path)

            with open(save_path, "w", encoding="utf-8") as f:
                f.write("\n".join(result))
        return text

    def to_srt(self, layout: str = "原文在上", save_path=None) -> str:
        """Convert to SRT subtitle format"""
        srt_lines = []
        for n, seg in enumerate(self.segments, 1):
            # 检查是否有换行符
            original = seg.text
            translated = seg.translated_text

            # 根据字幕类型组织文本
            if layout == "原文在上":
                text = f"{original}\n{translated}" if translated else original
            elif layout == "译文在上":
                text = f"{translated}\n{original}" if translated else original
            elif layout == "仅原文":
                text = original
            elif layout == "仅译文":
                text = translated if translated else original
            else:
                text = seg.transcript

            srt_lines.append(f"{n}\n{seg.to_srt_ts()}\n{text}\n")

        srt_text = "\n".join(srt_lines)
        if save_path:
            # 处理Windows长路径问题
            save_path = handle_long_path(save_path)

            with open(save_path, "w", encoding="utf-8") as f:
                f.write(srt_text)
        return srt_text

    def to_lrc(self, save_path=None) -> str:
        """Convert to LRC subtitle format"""
        raise NotImplementedError("LRC format is not supported")

    def to_json(self) -> dict:
        result_json = {}
        for i, segment in enumerate(self.segments, 1):
            # 检查是否有换行符
            original = segment.text
            translated = segment.translated_text

            result_json[str(i)] = {
                "start_time": segment.start_time,
                "end_time": segment.end_time,
                "original_subtitle": original,
                "translated_subtitle": translated,
            }
        return result_json

    def to_ass(
        self,
        style_str: str = None,
        layout: str = "原文在上",
        save_path: str = None,
        video_width: int = 1280,
        video_height: int = 720,
        line_gap: int = 0,
    ) -> str:
        """转换为ASS字幕格式

        Args:
            style_str: ASS样式字符串,为空则使用默认样式
            layout: 字幕布局,可选值["译文在上", "原文在上", "仅原文", "仅译文"]

        Returns:
            ASS格式字幕内容
        """
        if hasattr(layout, "value"):
            layout = layout.value
        if not style_str:
            style_str = (
                "[V4+ Styles]\n"
                "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,"
                "Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,"
                "Alignment,MarginL,MarginR,MarginV,Encoding\n"
                "Style: Default,MicrosoftYaHei-Bold,40,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,-1,0,0,0,100,100,"
                "0,0,1,2,0,2,10,10,15,1\n"
                "Style: Secondary,MicrosoftYaHei-Bold,30,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,-1,0,0,0,100,100,"
                "0,0,1,2,0,2,10,10,15,1"
            )

        ass_content = (
            "[Script Info]\n"
            "; Script generated by VideoCaptioner\n"
            "; https://github.com/weifeng2333\n"
            "ScriptType: v4.00+\n"
            f"PlayResX: {video_width}\n"
            f"PlayResY: {video_height}\n\n"
            f"{style_str}\n\n"
            "[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        )

        # 双语时给上行（Default）一个绝对 MarginV，制造可控的主副间距。
        # line_gap<=0 时沿用 libass 默认紧贴堆叠（存量零回归）。
        from app.core.subtitle.ass_renderer import top_line_margin_v

        top_mv = top_line_margin_v(style_str, line_gap)
        top_mv = top_mv if top_mv is not None else 0

        def _dlg(start, end, style, text, marginv=0):
            return (
                f"Dialogue: 0,{start},{end},{style},,0,0,{marginv},,{text}\n"
            )

        for seg in self.segments:
            start_time, end_time = seg.to_ass_ts()
            # ASS 对话文本内换行需要用 \N
            original = seg.text.replace("\n", "\\N") if seg.text else ""
            translated = (
                seg.translated_text.replace("\n", "\\N")
                if seg.translated_text
                else ""
            )

            # 检查是否有译文
            has_translation = bool(translated and translated.strip())

            if layout == "译文在上":
                if has_translation:
                    # Secondary(原文)先写（渲染在下），Default(译文)后写（渲染在上）
                    ass_content += _dlg(start_time, end_time, "Secondary", original)
                    ass_content += _dlg(
                        start_time, end_time, "Default", translated, top_mv
                    )
                else:
                    ass_content += _dlg(start_time, end_time, "Default", original)
            elif layout == "原文在上":
                if has_translation:
                    # Secondary(译文)先写（渲染在下），Default(原文)后写（渲染在上）
                    ass_content += _dlg(start_time, end_time, "Secondary", translated)
                    ass_content += _dlg(
                        start_time, end_time, "Default", original, top_mv
                    )
                else:
                    ass_content += _dlg(start_time, end_time, "Default", original)
            elif layout == "仅原文":
                ass_content += _dlg(start_time, end_time, "Default", original)
            elif layout == "仅译文":
                text = translated if has_translation else original
                ass_content += _dlg(start_time, end_time, "Default", text)

        if save_path:
            # 处理Windows长路径问题
            save_path = handle_long_path(save_path)

            with open(save_path, "w", encoding="utf-8") as f:
                f.write(ass_content)
        return ass_content

    def to_vtt(self, save_path=None, layout: str = "原文在上") -> str:
        """转换为WebVTT字幕格式

        Args:
            save_path: 可选的保存路径
            layout: 字幕布局,可选值["译文在上", "原文在上", "仅原文", "仅译文"]

        Returns:
            str: WebVTT格式的字幕内容
        """
        vtt_lines = ["WEBVTT"]
        for n, seg in enumerate(self.segments, 1):
            original = seg.text
            translated = seg.translated_text

            if layout == "原文在上":
                text = f"{original}\n{translated}" if translated else original
            elif layout == "译文在上":
                text = f"{translated}\n{original}" if translated else original
            elif layout == "仅原文":
                text = original
            elif layout == "仅译文":
                text = translated if translated else original
            else:
                text = seg.transcript

            timestamp = seg.to_srt_ts().replace(",", ".")
            vtt_lines.append(f"{n}\n{timestamp}\n{text}")

        vtt_text = "\n\n".join(vtt_lines) + "\n"

        if save_path:
            save_path = handle_long_path(save_path)
            with open(save_path, "w", encoding="utf-8") as f:
                f.write(vtt_text)

        return vtt_text

    def resolve_layout_from_file(self, layout):
        """把来自字幕文件的平行双轨数据按文件行序渲染。

        SRT/VTT/ASS 文件的双语行序已经在字幕导出时确定（第 1 行在上）。
        从文件读回后，``text`` / ``translated_text`` 退化为“第 1 行 / 第 2 行”
        的位置语义；如果合成阶段再套用“译文在上”，会把已排好的双语行
        二次翻转。因此有译文且布局为“译文在上”时，归一为“原文在上”
        （即保持文件第 1 行在上）。
        """
        layout_value = getattr(layout, "value", layout)
        has_translation = any(
            seg.translated_text and seg.translated_text.strip()
            for seg in self.segments
        )
        if has_translation and layout_value == "译文在上":
            if hasattr(layout, "value"):
                return type(layout)("原文在上")
            return "原文在上"
        return layout

    def merge_segments(self, start_index: int, end_index: int, merged_text: str = None):
        """合并从 start_index 到 end_index 的段（包含）。"""
        if (
            start_index < 0
            or end_index >= len(self.segments)
            or start_index > end_index
        ):
            raise IndexError("无效的段索引。")
        merged_start_time = self.segments[start_index].start_time
        merged_end_time = self.segments[end_index].end_time
        if merged_text is None:
            merged_text = "".join(
                seg.text for seg in self.segments[start_index : end_index + 1]
            )
        merged_seg = ASRDataSeg(merged_text, merged_start_time, merged_end_time)
        # 替换 segments[start_index:end_index+1] 为 merged_seg
        self.segments[start_index : end_index + 1] = [merged_seg]

    def merge_with_next_segment(self, index: int) -> None:
        """合并指定索引的段与下一个段。"""
        if index < 0 or index >= len(self.segments) - 1:
            raise IndexError("索引超出范围或没有下一个段可合并。")
        current_seg = self.segments[index]
        next_seg = self.segments[index + 1]
        merged_text = f"{current_seg.text} {next_seg.text}"
        merged_seg = ASRDataSeg(merged_text, current_seg.start_time, next_seg.end_time)
        self.segments[index] = merged_seg
        # 删除下一个段
        del self.segments[index + 1]

    def optimize_timing(self, threshold_ms: int = 1000) -> "ASRData":
        """优化字幕显示时间，如果相邻字幕段之间的时间间隔小于阈值，
        则将交界点设置为两段字幕的中间时间点

        Args:
            threshold_ms: 时间间隔阈值(毫秒)，默认800ms

        Returns:
            返回自身以支持链式调用
        """
        if self.is_word_timestamp():
            return self

        if not self.segments:
            return self

        for i in range(len(self.segments) - 1):
            current_seg = self.segments[i]
            next_seg = self.segments[i + 1]

            # 计算时间间隔
            time_gap = next_seg.start_time - current_seg.end_time

            # 如果间隔小于阈值，将交界点设置为 3/4 时间点
            if time_gap < threshold_ms:
                mid_time = (
                    current_seg.end_time + next_seg.start_time
                ) // 2 + time_gap // 4
                current_seg.end_time = mid_time
                next_seg.start_time = mid_time

        return self

    def __str__(self):
        return self.to_txt()

    @staticmethod
    def from_subtitle_file(file_path: str) -> "ASRData":
        """从文件路径加载ASRData实例

        Args:
            file_path: 字幕文件路径，支持.srt、.vtt、.ass、.json格式

        Returns:
            ASRData: 解析后的ASRData实例

        Raises:
            ValueError: 不支持的文件格式或文件读取错误
        """
        file_path = Path(file_path)
        if not file_path.exists():
            raise FileNotFoundError(f"文件不存在: {file_path}")

        try:
            content = file_path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            content = file_path.read_text(encoding="gbk")

        suffix = file_path.suffix.lower()

        if suffix == ".srt":
            return ASRData.from_srt(content)
        elif suffix == ".vtt":
            if "<c>" in content:  # YouTube VTT格式包含字级时间戳
                return ASRData.from_youtube_vtt(content)
            return ASRData.from_vtt(content)
        elif suffix == ".ass":
            return ASRData.from_ass(content)
        elif suffix == ".json":
            return ASRData.from_json(json.loads(content))
        else:
            raise ValueError(f"不支持的文件格式: {suffix}")

    @staticmethod
    def from_json(json_data: dict) -> "ASRData":
        """从JSON数据创建ASRData实例"""
        segments = []
        for i in sorted(json_data.keys(), key=int):
            segment_data = json_data[i]
            segment = ASRDataSeg(
                text=segment_data["original_subtitle"],
                translated_text=segment_data["translated_subtitle"],
                start_time=segment_data["start_time"],
                end_time=segment_data["end_time"],
            )
            segments.append(segment)
        return ASRData(segments)

    @staticmethod
    def from_srt(srt_str: str) -> "ASRData":
        """
        从SRT格式的字符串创建ASRData实例。

        通过轻量语言特征区分双语字幕（原文 + 译文）和多行单语字幕，
        不依赖外部语言检测库。

        :param srt_str: 包含SRT格式字幕的字符串。
        :return: 解析后的ASRData实例。
        """
        srt_time_pattern = re.compile(
            r"(\d{2}):(\d{2}):(\d{1,2})[.,](\d{3})\s-->\s(\d{2}):(\d{2}):(\d{1,2})[.,](\d{3})"
        )
        blocks = re.split(r"\n\s*\n", srt_str.strip())

        parsed_blocks = []
        for block in blocks:
            lines = block.splitlines()
            if len(lines) < 3:  # 至少需要3行：序号、时间戳和文本
                continue

            match = srt_time_pattern.match(lines[1].strip())
            if not match:
                continue

            time_parts = list(map(int, match.groups()))
            start_time = sum(
                [
                    time_parts[0] * 3600000,
                    time_parts[1] * 60000,
                    time_parts[2] * 1000,
                    time_parts[3],
                ]
            )
            end_time = sum(
                [
                    time_parts[4] * 3600000,
                    time_parts[5] * 60000,
                    time_parts[6] * 1000,
                    time_parts[7],
                ]
            )
            text_lines = lines[2:]
            if text_lines:
                parsed_blocks.append((start_time, end_time, text_lines))

        # 双语字幕通常每个字幕块有 2 行文本；允许少量单行/多行块混入，
        # 只要可判断的 2 行块中至少 70% 是不同语言或同语种校订稿，
        # 就按平行双轨字幕处理。
        pair_votes = []
        for _, _, text_lines in parsed_blocks:
            if len(text_lines) != 2:
                continue
            first_lang = _detect_language_hint(text_lines[0])
            second_lang = _detect_language_hint(text_lines[1])
            if not (first_lang and second_lang):
                continue
            pair_votes.append(
                _is_different_language(text_lines[0], text_lines[1])
                or _is_same_language_revision(text_lines[0], text_lines[1])
            )

        has_translated_subtitle = (
            len(pair_votes) > 0 and sum(pair_votes) / len(pair_votes) >= 0.7
        )

        segments = []
        for start_time, end_time, text_lines in parsed_blocks:
            if has_translated_subtitle and len(text_lines) == 2:
                text = text_lines[0]
                translated_text = text_lines[1]
                segments.append(
                    ASRDataSeg(
                        text, start_time, end_time, translated_text=translated_text
                    )
                )
            elif len(text_lines) == 1:
                text = text_lines[0]
                segments.append(ASRDataSeg(text, start_time, end_time))
            else:
                # 保留多行字幕的换行，不要丢弃第 3 行之后的文本
                text = "\n".join(text_lines)
                segments.append(ASRDataSeg(text, start_time, end_time))

        return ASRData(segments)

    @staticmethod
    def from_vtt(vtt_str: str) -> "ASRData":
        """
        从 VTT 格式的字符串创建ASRData实例。

        :param vtt_str: VTT格式的字幕字符串
        :return: ASRData实例
        """
        segments = []
        # 按空行分块，先跳过 WEBVTT 头部以及 NOTE/STYLE 块
        blocks = vtt_str.strip().split("\n\n")
        content = []
        header_done = False
        for block in blocks:
            stripped = block.strip()
            if not header_done:
                if stripped.startswith(("WEBVTT", "NOTE", "STYLE")):
                    continue
                header_done = True
            if stripped:
                content.append(stripped)

        # 同时支持 HH:MM:SS.mmm 和 VTT 允许的 MM:SS.mmm
        timestamp_pattern = re.compile(
            r"(?:(\d{2}):)?(\d{2}):(\d{2})\.(\d{3})\s*-->\s*(?:(\d{2}):)?(\d{2}):(\d{2})\.(\d{3})"
        )

        for block in content:
            lines = block.split("\n")
            if not lines:
                continue

            # 时间戳行可能是第一行，也可能带有 cue id 而在第二行
            timestamp_line = None
            text_start = 0
            for i, line in enumerate(lines):
                if "-->" in line:
                    timestamp_line = line
                    text_start = i + 1
                    break

            if not timestamp_line:
                continue

            match = timestamp_pattern.match(timestamp_line.strip())
            if not match:
                continue

            groups = match.groups()
            time_parts = [int(g) if g is not None else 0 for g in groups]
            start_time = (
                time_parts[0] * 3600000
                + time_parts[1] * 60000
                + time_parts[2] * 1000
                + time_parts[3]
            )
            end_time = (
                time_parts[4] * 3600000
                + time_parts[5] * 60000
                + time_parts[6] * 1000
                + time_parts[7]
            )

            text_line = "\n".join(lines[text_start:])
            # 移除 VTT 内联时间戳（支持 HH:MM:SS.mmm 与 MM:SS.mmm）与 <c>/<b>/<i>/<u>/<ruby> 等标签
            cleaned_text = re.sub(r"<\d{2}(?::\d{2})?:\d{2}\.\d{3}>", "", text_line)
            cleaned_text = re.sub(r"</?[a-zA-Z][^>]*>", "", cleaned_text)
            cleaned_text = cleaned_text.strip()

            if cleaned_text and cleaned_text != " ":
                segments.append(ASRDataSeg(cleaned_text, start_time, end_time))

        return ASRData(segments)

    @staticmethod
    def from_youtube_vtt(vtt_str: str) -> "ASRData":
        """
        从YouTube VTT格式的字符串创建ASRData实例，提取字级时间戳。

        :param vtt_str: 包含VTT格式字幕的字符串
        :return: 解析后的ASRData实例
        """

        def parse_timestamp(ts: str) -> int:
            """将时间戳字符串转换为毫秒"""
            h, m, s = ts.split(":")
            return int(float(h) * 3600000 + float(m) * 60000 + float(s) * 1000)

        def split_timestamped_text(text: str) -> List[ASRDataSeg]:
            """分离带时间戳的文本为单词段"""
            pattern = re.compile(r"<(\d{2}:\d{2}:\d{2}\.\d{3})>([^<]*)")
            matches = list(pattern.finditer(text))
            word_segments = []

            for i in range(len(matches) - 1):
                current_match = matches[i]
                next_match = matches[i + 1]

                start_time = parse_timestamp(current_match.group(1))
                end_time = parse_timestamp(next_match.group(1))
                word = current_match.group(2).strip()

                if word:
                    word_segments.append(ASRDataSeg(word, start_time, end_time))

            return word_segments

        segments = []
        blocks = re.split(r"\n\n+", vtt_str.strip())

        timestamp_pattern = re.compile(
            r"(\d{2}):(\d{2}):(\d{2}\.\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2}\.\d{3})"
        )
        for block in blocks:
            lines = block.strip().split("\n")
            if not lines:
                continue

            match = timestamp_pattern.match(lines[0])
            if not match:
                continue

            block_start_time = (
                int(match.group(1)) * 3600000
                + int(match.group(2)) * 60000
                + float(match.group(3)) * 1000
            )
            block_end_time = (
                int(match.group(4)) * 3600000
                + int(match.group(5)) * 60000
                + float(match.group(6)) * 1000
            )

            # 获取文本内容
            text = "\n".join(lines)

            timestamp_row = re.search(r"\n(.*?<c>.*?</c>.*)", block)
            if timestamp_row:
                text = re.sub(r"<c>|</c>", "", timestamp_row.group(1))
                block_start_time_string = (
                    f"{match.group(1)}:{match.group(2)}:{match.group(3)}"
                )
                block_end_time_string = (
                    f"{match.group(4)}:{match.group(5)}:{match.group(6)}"
                )
                text = f"<{block_start_time_string}>{text}<{block_end_time_string}>"

                # 分离每个带时间戳的单词
                word_segments = split_timestamped_text(text)
                segments.extend(word_segments)

        return ASRData(segments)

    @staticmethod
    def from_ass(ass_str: str) -> "ASRData":
        """
        从ASS格式的字符串创建ASRData实例。

        :param ass_str: 包含ASS格式字幕的字符串
        :return: ASRData实例
        """
        segments = []
        ass_time_pattern = re.compile(
            r"Dialogue: \d+,(\d+:\d{2}:\d{2}\.\d{2}),(\d+:\d{2}:\d{2}\.\d{2}),(.*?),.*?,\d+,\d+,\d+,.*?,(.*?)$"
        )

        def parse_ass_time(time_str: str) -> int:
            """将ASS时间戳转换为毫秒"""
            hours, minutes, seconds = time_str.split(":")
            seconds, centiseconds = seconds.split(".")
            return (
                int(hours) * 3600000
                + int(minutes) * 60000
                + int(seconds) * 1000
                + int(centiseconds) * 10
            )

        # 检查是否有翻译：同时存在 Default 和 Secondary 样式
        has_default = "Dialogue:" in ass_str and ",Default," in ass_str
        has_secondary = ",Secondary," in ass_str
        has_translation = has_default and has_secondary

        # 用于临时存储相同时间戳的字幕
        temp_segments = {}

        # 按行处理ASS文件
        for line in ass_str.splitlines():
            if line.startswith("Dialogue:"):
                match = ass_time_pattern.match(line)
                if match:
                    start_time = parse_ass_time(match.group(1))
                    end_time = parse_ass_time(match.group(2))
                    style = match.group(3).strip()
                    text = match.group(4)

                    text = re.sub(r"\{[^}]*\}", "", text)
                    text = text.replace("\\N", "\n")
                    text = text.strip()

                    if not text:
                        continue

                    if has_translation:
                        # 使用时间戳作为键
                        time_key = f"{start_time}-{end_time}"
                        if time_key in temp_segments:
                            # 如果已存在相同时间戳的字幕，合并原文和译文
                            # Default 样式 = 原文，Secondary 样式 = 译文
                            if style == "Default":
                                temp_segments[time_key].text = text
                            else:
                                temp_segments[time_key].translated_text = text
                            # 创建新的字幕段并清除临时存储
                            segments.append(temp_segments[time_key])
                            del temp_segments[time_key]
                        else:
                            # 创建新的字幕段并存储
                            segment = ASRDataSeg(
                                text="", start_time=start_time, end_time=end_time
                            )
                            if style == "Default":
                                segment.text = text
                            else:
                                segment.translated_text = text
                            temp_segments[time_key] = segment
                    else:
                        segments.append(ASRDataSeg(text, start_time, end_time))

        # 处理剩余的未配对字幕
        for segment in temp_segments.values():
            segments.append(segment)

        return ASRData(segments)


if __name__ == "__main__":
    from pathlib import Path

    # 示例：从SRT文件创建ASRData并转换为ASS格式
    srt_file_path = "示例路径/字幕文件.srt"
    asr_data = ASRData.from_srt(Path(srt_file_path).read_text(encoding="utf-8"))
    print(
        asr_data.to_ass(
            style_str="示例样式字符串", save_path=srt_file_path.replace(".srt", ".ass")
        )
    )
