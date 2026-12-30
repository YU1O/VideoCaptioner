"""像素宽度断行与 ASS 自动换行回归测试。"""

import sys
import tempfile
import unittest
from pathlib import Path

from fontTools.ttLib import TTFont

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.subtitle.ass_utils import (
    auto_wrap_ass_file,
    parse_ass_info,
    wrap_ass_text,
)
from app.core.subtitle.font_utils import get_ass_to_pil_ratio, get_font
from app.core.subtitle.text_utils import wrap_text
from app.core.utils.ass_auto_wrap import auto_wrap_ass_file as legacy_auto_wrap

FONT = get_font(40, "Noto Sans SC")

CN_LONG = (
    "数学，是书写宇宙规律的语言，也是人类理性思维最璀璨的结晶，它贯穿了整个科学发展的历史进程。"
)
EN_LONG = (
    "Mathematics is the language in which the laws of the universe are written, "
    "the finest crystallization of human reason."
)
MIXED = "我们使用 Transformer 架构进行 self-attention 计算，效率提升了大约 300% 左右。"
URL = "https://github.com/WEIFENG2333/VideoCaptioner/releases/download/v2.3.0/app.zip"


def line_width(line: str, spacing: float = 0.0) -> float:
    bbox = FONT.getbbox(line)
    width = bbox[2] - bbox[0]
    if spacing > 0 and len(line) > 1:
        width += spacing * (len(line) - 1)
    return width


class TextWrapTest(unittest.TestCase):
    def test_no_line_exceeds_max_width(self):
        for text in (CN_LONG, EN_LONG, MIXED, URL):
            for max_width in (400, 700, 1200):
                with self.subTest(text=text[:8], max_width=max_width):
                    lines = wrap_text(text, FONT, max_width)
                    self.assertTrue(lines)
                    for line in lines:
                        self.assertLessEqual(line_width(line), max_width, line)

    def test_spacing_participates_in_measurement(self):
        lines = wrap_text(CN_LONG, FONT, 700, spacing=6.0)
        for line in lines:
            self.assertLessEqual(line_width(line, 6.0), 700)

    def test_short_text_stays_single_line(self):
        self.assertEqual(wrap_text("短文本", FONT, 1000), ["短文本"])

    def test_balanced_lines_are_similar_width(self):
        lines = wrap_text(CN_LONG, FONT, 900)
        self.assertGreaterEqual(len(lines), 2)
        widths = [line_width(line) for line in lines]
        self.assertGreater(min(widths) / max(widths), 0.55)

    def test_no_line_starts_with_closing_punctuation(self):
        for max_width in (300, 500, 800, 1100):
            for line in wrap_text(CN_LONG, FONT, max_width):
                self.assertNotIn(line[0], "。，、！？；：）」』", line)

    def test_english_words_not_split_when_avoidable(self):
        lines = wrap_text(EN_LONG, FONT, 700)
        self.assertGreaterEqual(len(lines), 2)
        for line in lines:
            for word in line.split():
                self.assertIn(word, EN_LONG)

    def test_oversized_token_is_hard_split(self):
        lines = wrap_text(URL, FONT, 400)
        self.assertGreaterEqual(len(lines), 2)
        for line in lines:
            self.assertLessEqual(line_width(line), 400)

    def test_font_ratio_uses_loaded_font_metrics(self):
        font_path = getattr(FONT, "path", None)
        self.assertTrue(font_path)
        tt = TTFont(font_path, fontNumber=0)
        expected = (tt["OS/2"].usWinAscent + tt["OS/2"].usWinDescent) / tt["head"].unitsPerEm
        self.assertAlmostEqual(get_ass_to_pil_ratio("Noto Sans SC"), expected, places=5)


ASS_DOC = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV,Encoding
Style: Default,Noto Sans SC,60,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,-1,0,0,0,100,100,0.2,0,1,2.0,0,2,54,54,28,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:00.00,0:00:02.00,Default,,0,0,0,,{cn}
Dialogue: 0,0:00:02.00,0:00:04.00,Default,,200,200,0,,{cn}
Dialogue: 0,0:00:04.00,0:00:06.00,Default,,0,0,0,,已有换行的\\N保持不动
Dialogue: 0,0:00:06.00,0:00:08.00,Default,,0,0,0,,{{\\pos(100,100)}}带标签的不动
"""


class AssWrapTest(unittest.TestCase):
    def test_auto_wrap_respects_style_and_dialogue_margins(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "in.ass"
            src.write_text(ASS_DOC.format(cn=CN_LONG), encoding="utf-8")
            auto_wrap_ass_file(str(src))
            content = src.read_text(encoding="utf-8")
        dialogues = [ln for ln in content.splitlines() if ln.startswith("Dialogue:")]

        info = parse_ass_info(content)
        style = info.get_style("Default")
        ratio = get_ass_to_pil_ratio(style.font_name)
        font = get_font(int(round(style.font_size / ratio)), style.font_name)

        def widths(dialogue_line: str, spacing: float):
            text = dialogue_line.split(",", 9)[9]
            for line in text.split("\\N"):
                bbox = font.getbbox(line)
                yield bbox[2] - bbox[0] + spacing * max(0, len(line) - 1)

        for width in widths(dialogues[0], style.spacing):
            self.assertLessEqual(width, 1080 - 54 * 2)
        for width in widths(dialogues[1], style.spacing):
            self.assertLessEqual(width, 1080 - 200 * 2)
        self.assertIn("\\N", dialogues[1])
        self.assertTrue(dialogues[2].endswith("已有换行的\\N保持不动"))
        self.assertTrue(dialogues[3].endswith("带标签的不动"))

    def test_english_text_now_wraps_in_ass(self):
        wrapped = wrap_ass_text(EN_LONG, 300, "Noto Sans SC", 48)
        self.assertIn("\\N", wrapped)

    def test_manual_break_and_override_tags_untouched(self):
        self.assertEqual(
            wrap_ass_text("已有\\N换行", 100, "Noto Sans SC", 48), "已有\\N换行"
        )
        self.assertEqual(
            wrap_ass_text("{\\pos(10,10)}带标签", 100, "Noto Sans SC", 48),
            "{\\pos(10,10)}带标签",
        )

    def test_legacy_entry_delegates_to_pixel_wrapping(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "legacy.ass"
            src.write_text(ASS_DOC.format(cn=CN_LONG), encoding="utf-8")
            result = legacy_auto_wrap(str(src))
            content = Path(result).read_text(encoding="utf-8")
        dialogues = [ln for ln in content.splitlines() if ln.startswith("Dialogue:")]
        self.assertIn("\\N", dialogues[1])
        self.assertTrue(dialogues[3].endswith("带标签的不动"))


if __name__ == "__main__":
    unittest.main()
