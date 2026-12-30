import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.download import bilibili
from app.thread.video_download_thread import (
    VideoDownloadThread,
    find_downloaded_subtitle,
    get_subtitle_download_link,
    is_bilibili_fallback_error,
)


class FakeHttpResponse:
    def __init__(
        self,
        *,
        payload=None,
        text="",
        url="https://www.bilibili.com/video/BV1xx411c7mD",
        status_code=200,
        headers=None,
        chunks=None,
    ):
        self._payload = payload
        self.text = text
        self.url = url
        self.status_code = status_code
        self.headers = headers or {}
        self._chunks = chunks or []
        self.closed = False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP Error {self.status_code}")

    def json(self):
        return self._payload

    def iter_content(self, chunk_size=1):
        for chunk in self._chunks:
            yield chunk

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.closed = True
        return False


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.closed = False

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(item, Exception):
            raise item
        return item

    def close(self):
        self.closed = True


class BilibiliHelperTest(unittest.TestCase):
    def test_url_detection_and_fallback_error(self):
        self.assertTrue(
            bilibili.is_bilibili_url("https://www.bilibili.com/video/BV1xx411c7mD")
        )
        self.assertTrue(bilibili.is_bilibili_url("https://b23.tv/abc123"))
        self.assertFalse(bilibili.is_bilibili_url("https://www.youtube.com/watch?v=x"))
        self.assertTrue(is_bilibili_fallback_error(RuntimeError("HTTP Error 412")))
        self.assertTrue(is_bilibili_fallback_error(RuntimeError("HTTP Error 403")))
        self.assertFalse(is_bilibili_fallback_error(RuntimeError("network timeout")))

    def test_resolve_video_ref_bv_av_and_page(self):
        session = FakeSession([FakeHttpResponse()])
        resolved, bvid, aid, page = bilibili._resolve_video_ref(
            "https://www.bilibili.com/video/BV1xx411c7mD?p=3", session
        )
        self.assertIn("BV1xx411c7mD", resolved)
        self.assertEqual(bvid, "BV1xx411c7mD")
        self.assertIsNone(aid)
        self.assertEqual(page, 3)

        resolved, bvid, aid, page = bilibili._resolve_video_ref(
            "https://www.bilibili.com/video/av170001", session
        )
        self.assertEqual(bvid, "")
        self.assertEqual(aid, "170001")

    def test_b23_short_link_uses_redirect_location(self):
        session = FakeSession(
            [
                FakeHttpResponse(
                    url="https://www.bilibili.com/video/BV1xx411c7mD?p=2"
                )
            ]
        )
        resolved, bvid, _, page = bilibili._resolve_video_ref(
            "https://b23.tv/abc", session
        )
        self.assertIn("BV1xx411c7mD", resolved)
        self.assertEqual(bvid, "BV1xx411c7mD")
        self.assertEqual(page, 2)

    def test_fetch_video_info_selects_page_cid(self):
        view_payload = {
            "code": 0,
            "data": {
                "title": "测试视频",
                "bvid": "BV1xx411c7mD",
                "aid": 123,
                "pages": [
                    {"cid": 111, "duration": 10},
                    {"cid": 222, "duration": 20},
                ],
            },
        }
        session = FakeSession([FakeHttpResponse(payload=view_payload)])
        info = bilibili.fetch_video_info(
            "https://www.bilibili.com/video/BV1xx411c7mD?p=2",
            session=session,
        )
        self.assertEqual(info["title"], "测试视频")
        self.assertEqual(info["cid"], 222)
        self.assertEqual(info["page"], 2)
        params = session.calls[0][1]["params"]
        self.assertEqual(params["bvid"], "BV1xx411c7mD")

    def test_fetch_play_info_includes_backup_urls(self):
        play_payload = {
            "code": 0,
            "data": {
                "durl": [
                    {
                        "url": "https://cdn1/video.mp4",
                        "backup_url": ["https://cdn2/video.mp4"],
                        "size": 1024,
                        "format": "mp4",
                    }
                ]
            },
        }
        session = FakeSession([FakeHttpResponse(payload=play_payload)])
        play = bilibili.fetch_play_info(
            {"bvid": "BV1xx411c7mD", "cid": 222}, session=session
        )
        self.assertEqual(
            play["urls"],
            ["https://cdn1/video.mp4", "https://cdn2/video.mp4"],
        )

    def test_download_falls_back_to_backup_cdn(self):
        info = {
            "title": "测试视频",
            "bvid": "BV1xx411c7mD",
            "cid": 222,
        }
        play_payload = {
            "code": 0,
            "data": {
                "durl": [
                    {
                        "url": "https://cdn1/video.mp4",
                        "backup_url": ["https://cdn2/video.mp4"],
                    }
                ]
            },
        }
        session = FakeSession(
            [
                FakeHttpResponse(payload=play_payload),
                RuntimeError("cdn1 failed"),
                FakeHttpResponse(
                    headers={"content-length": "5"},
                    chunks=[b"hello"],
                ),
            ]
        )
        progress = []
        with tempfile.TemporaryDirectory() as tmp:
            path = bilibili.download_bilibili_via_api(
                "https://www.bilibili.com/video/BV1xx411c7mD",
                tmp,
                filename="video.mp4",
                info=info,
                session=session,
                on_progress=lambda p, m: progress.append((p, m)),
            )
            self.assertEqual(Path(path).read_bytes(), b"hello")
            self.assertEqual(Path(path).name, "video.mp4")
            self.assertIn((100, "下载完成"), progress)
        self.assertTrue(any("cdn2/video.mp4" in call[0] for call in session.calls))

    def test_download_rejects_empty_and_cleans_partial_file(self):
        session = FakeSession(
            [
                FakeHttpResponse(
                    url="https://cdn1/video.mp4",
                    headers={"content-length": "0"},
                    chunks=[],
                )
            ]
        )
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(RuntimeError):
                bilibili._stream_to_file(
                    "https://cdn1/video.mp4",
                    Path(tmp) / "x.mp4",
                    session,
                )
            self.assertEqual(list(Path(tmp).glob("*")), [])


class SubtitleResolutionTest(unittest.TestCase):
    def test_find_subtitle_ignores_danmaku_and_prefers_language(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "subtitle").mkdir()
            (root / "subtitle" / "【下载字幕】.en.vtt").write_text("en")
            (root / "subtitle" / "【下载字幕】.zh.vtt").write_text("zh")
            (root / "subtitle" / "【下载字幕】.danmaku.xml").write_text("xml")
            found = find_downloaded_subtitle(root, "zh")
            self.assertEqual(found.name, "【下载字幕】.zh.vtt")
            only = root / "only"
            only.mkdir()
            (only / "【下载字幕】.danmaku.xml").write_text("xml")
            self.assertIsNone(find_downloaded_subtitle(only, "zh"))

    def test_get_subtitle_link_prefers_manual_then_language(self):
        info = {
            "automatic_captions": {
                "en": [{"url": "https://auto/en.vtt"}],
                "zh-Hans": [{"url": "https://auto/zh.vtt"}],
            },
            "subtitles": {
                "zh-CN": [{"url": "https://manual/zh.vtt"}],
            },
        }
        self.assertEqual(
            get_subtitle_download_link(info, "zh"),
            "https://manual/zh.vtt",
        )
        self.assertEqual(
            get_subtitle_download_link(info, "en"),
            "https://auto/en.vtt",
        )
        self.assertIsNone(get_subtitle_download_link(info, None))

    def test_ytdlp_options_include_stability_and_subtitle_flags(self):
        thread = VideoDownloadThread(
            "https://example.com/video", tempfile.gettempdir()
        )
        opts = thread._build_ydl_opts(True, True)
        self.assertTrue(opts["noplaylist"])
        self.assertEqual(opts["socket_timeout"], 30)
        self.assertEqual(opts["retries"], 5)
        self.assertEqual(opts["fragment_retries"], 5)
        self.assertTrue(opts["writesubtitles"])
        self.assertTrue(opts["writeautomaticsub"])
        self.assertTrue(opts["postprocessor_hooks"])

    def test_bilibili_412_error_triggers_api_fallback(self):
        thread = VideoDownloadThread(
            "https://www.bilibili.com/video/BV1xx411c7mD",
            tempfile.gettempdir(),
        )
        fallback_result = ("video.mp4", None, None, {"title": "fallback"})
        with (
            patch.object(
                thread,
                "_download_ytdlp",
                side_effect=RuntimeError("HTTP Error 412: Precondition Failed"),
            ),
            patch.object(
                thread,
                "_download_bilibili_fallback",
                return_value=fallback_result,
            ) as fallback,
        ):
            result = thread.download()
        self.assertEqual(result, fallback_result)
        fallback.assert_called_once()

    def test_non_bilibili_error_does_not_fallback(self):
        thread = VideoDownloadThread(
            "https://example.com/video", tempfile.gettempdir()
        )
        with (
            patch.object(
                thread,
                "_download_ytdlp",
                side_effect=RuntimeError("HTTP Error 412"),
            ),
            patch.object(thread, "_download_bilibili_fallback") as fallback,
        ):
            with self.assertRaises(RuntimeError):
                thread.download()
        fallback.assert_not_called()


if __name__ == "__main__":
    unittest.main()
