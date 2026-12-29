import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.bk_asr.asr_data import ASRData, ASRDataSeg


def make_srt(*cues):
    blocks = []
    for index, (start, end, lines) in enumerate(cues, 1):
        text = "\n".join(lines)
        blocks.append(f"{index}\n{start} --> {end}\n{text}")
    return "\n\n".join(blocks)


class FromSrtBilingualTest(unittest.TestCase):
    def test_short_bilingual_chinese_english(self):
        srt = make_srt(
            ("00:00:01,000", "00:00:03,000", ["你好，世界", "Hello, world"]),
            ("00:00:04,000", "00:00:06,500", ["今天天气很好", "The weather is nice today"]),
        )

        data = ASRData.from_srt(srt)

        self.assertEqual(len(data), 2)
        self.assertEqual(data.segments[0].text, "你好，世界")
        self.assertEqual(data.segments[0].translated_text, "Hello, world")
        self.assertEqual(data.segments[1].translated_text, "The weather is nice today")

    def test_bilingual_english_first(self):
        srt = make_srt(
            ("00:00:01,000", "00:00:02,500", ["Hello, world", "你好，世界"]),
        )

        data = ASRData.from_srt(srt)

        self.assertEqual(len(data), 1)
        self.assertEqual(data.segments[0].text, "Hello, world")
        self.assertEqual(data.segments[0].translated_text, "你好，世界")

    def test_bilingual_with_mixed_block_sizes(self):
        srt = make_srt(
            ("00:00:01,000", "00:00:02,000", ["你好", "Hello"]),
            ("00:00:03,000", "00:00:04,000", ["只有原文"]),
            ("00:00:05,000", "00:00:06,000", ["早上好", "Good morning"]),
            ("00:00:07,000", "00:00:08,000", ["第一行", "第二行", "第三行"]),
        )

        data = ASRData.from_srt(srt)

        self.assertEqual(len(data), 4)
        self.assertEqual(data.segments[0].translated_text, "Hello")
        self.assertEqual(data.segments[1].text, "只有原文")
        self.assertEqual(data.segments[1].translated_text, "")
        self.assertEqual(data.segments[2].translated_text, "Good morning")
        self.assertEqual(data.segments[3].text, "第一行\n第二行\n第三行")
        self.assertEqual(data.segments[3].translated_text, "")

    def test_bilingual_other_scripts(self):
        srt = make_srt(
            ("00:00:01,000", "00:00:02,000", ["你好", "こんにちは"]),
            ("00:00:03,000", "00:00:04,000", ["谢谢", "감사합니다"]),
            ("00:00:05,000", "00:00:06,000", ["Hello", "Bonjour, merci"]),
        )

        data = ASRData.from_srt(srt)

        self.assertEqual(data.segments[0].translated_text, "こんにちは")
        self.assertEqual(data.segments[1].translated_text, "감사합니다")
        self.assertEqual(data.segments[2].translated_text, "Bonjour, merci")

    def test_bilingual_with_inline_tags(self):
        srt = make_srt(
            (
                "00:00:01,000",
                "00:00:02,000",
                ["<i>你好</i>", "<font color=\"#fff\">Hello</font>"],
            ),
        )

        data = ASRData.from_srt(srt)

        self.assertEqual(data.segments[0].text, "<i>你好</i>")
        self.assertEqual(
            data.segments[0].translated_text,
            '<font color="#fff">Hello</font>',
        )

    def test_monolingual_multiline_chinese_preserved(self):
        srt = make_srt(
            ("00:00:01,000", "00:00:02,000", ["这是第一行", "这是第二行"]),
            ("00:00:03,000", "00:00:04,000", ["字幕继续", "仍然是中文"]),
        )

        data = ASRData.from_srt(srt)

        self.assertEqual(len(data), 2)
        self.assertEqual(data.segments[0].text, "这是第一行\n这是第二行")
        self.assertEqual(data.segments[0].translated_text, "")
        self.assertEqual(data.segments[1].text, "字幕继续\n仍然是中文")

    def test_monolingual_multiline_english_preserved(self):
        srt = make_srt(
            ("00:00:01,000", "00:00:02,000", ["This is the first line", "and this is the second"]),
            ("00:00:03,000", "00:00:04,000", ["We are still speaking", "in the same language"]),
        )

        data = ASRData.from_srt(srt)

        self.assertEqual(len(data), 2)
        self.assertEqual(
            data.segments[0].text,
            "This is the first line\nand this is the second",
        )
        self.assertEqual(data.segments[0].translated_text, "")
        self.assertEqual(
            data.segments[1].text,
            "We are still speaking\nin the same language",
        )

    def test_ambiguous_latin_lines_not_treated_as_bilingual(self):
        srt = make_srt(
            ("00:00:01,000", "00:00:02,000", ["Taylor Swift", "Live in London"]),
            ("00:00:03,000", "00:00:04,000", ["Another line", "Without known words"]),
        )

        data = ASRData.from_srt(srt)

        self.assertEqual(len(data), 2)
        self.assertEqual(data.segments[0].text, "Taylor Swift\nLive in London")
        self.assertEqual(data.segments[0].translated_text, "")

    def test_to_srt_roundtrip_bilingual(self):
        original = ASRData(
            [
                ASRDataSeg("你好", 1000, 2000, "Hello"),
                ASRDataSeg("再见", 3000, 4000, "Goodbye"),
            ]
        )

        data = ASRData.from_srt(original.to_srt())

        self.assertEqual(len(data), 2)
        self.assertEqual(data.segments[0].text, "你好")
        self.assertEqual(data.segments[0].translated_text, "Hello")
        self.assertEqual(data.segments[1].text, "再见")
        self.assertEqual(data.segments[1].translated_text, "Goodbye")


if __name__ == "__main__":
    unittest.main()