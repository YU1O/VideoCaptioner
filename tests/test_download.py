import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.download import bilibili, media, net
from app.core.download.media import (
    MediaDownloader,
    find_downloaded_subtitle,
    get_subtitle_download_link,
    is_bilibili_fallback_error,
    sanitize_filename,
)
from app.thread.video_download_thread import VideoDownloadThread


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
        self.proxies = {}
        self.trust_env = True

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

    def test_fallback_error_finds_wrapped_cause(self):
        wrapped = RuntimeError("站点拒绝了请求")
        wrapped.__cause__ = RuntimeError("HTTP Error 412: Precondition Failed")
        self.assertTrue(is_bilibili_fallback_error(wrapped))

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


class DownloadNetTest(unittest.TestCase):
    def test_friendly_errors_and_ansi(self):
        friendly = net.friendly_download_error(
            "https://example.com/v",
            "\x1b[0;31mERROR:\x1b[0m something exploded badly",
        )
        self.assertNotIn("\x1b", friendly)
        self.assertNotIn("[0;31m", friendly)
        self.assertEqual(net.strip_ansi("\x1b[0;31mERROR:\x1b[0m boom"), "ERROR: boom")
        self.assertIn(
            "不存在",
            net.friendly_download_error(
                "https://example.com/v", "HTTP Error 404: File not found"
            ),
        )
        self.assertIn(
            "登录验证",
            net.friendly_download_error(
                "https://youtube.com/watch?v=x", "Sign in to confirm you're not a bot"
            ),
        )

    def test_detect_browsers_and_promote_last_good(self):
        with tempfile.TemporaryDirectory() as tmp:
            profiles = {
                "chrome": (str(Path(tmp) / "chrome"),),
                "firefox": (str(Path(tmp) / "nope"),),
            }
            (Path(tmp) / "chrome").mkdir()
            with patch.object(net, "_BROWSER_PROFILES", profiles), patch.object(
                net, "_last_good_browser", None
            ):
                self.assertEqual(net.detect_cookie_browsers(), ["chrome"])
            with patch.object(
                net,
                "_BROWSER_PROFILES",
                {"chrome": (str(tmp),), "edge": (str(tmp),)},
            ), patch.object(net, "_last_good_browser", "edge"):
                self.assertEqual(net.detect_cookie_browsers(), ["edge", "chrome"])

    def test_cookie_error_detection(self):
        self.assertTrue(
            net.looks_like_cookie_error("HTTP Error 412 Precondition Failed")
        )
        self.assertTrue(net.looks_like_cookie_error("Sign in to confirm"))
        self.assertFalse(net.looks_like_cookie_error("HTTP Error 404: File not found"))

    def test_fallback_retries_browser_and_remembers_it(self):
        attempts = []
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            net, "detect_cookie_browsers", lambda: ["chrome"]
        ), patch.object(
            net, "cookies_file", lambda: Path(tmp) / "none.txt"
        ), patch.object(net, "_last_good_browser", None):
            def attempt(browser):
                attempts.append(browser)
                if browser is None:
                    raise RuntimeError("HTTP Error 412 Precondition Failed")
                return "title"

            result, used = net.run_with_browser_cookie_fallback(
                "https://www.bilibili.com/video/BVx", attempt
            )
            self.assertEqual(attempts, [None, "chrome"])
            self.assertEqual(result, "title")
            self.assertEqual(used, "Chrome")
            self.assertEqual(net._last_good_browser, "chrome")

    def test_all_browsers_fail_actionable_message(self):
        notified = []
        with tempfile.TemporaryDirectory() as tmp:
            cookies = Path(tmp) / "cookies.txt"
            cookies.write_text("# Netscape HTTP Cookie File\n")
            with patch.object(
                net, "detect_cookie_browsers", lambda: ["chrome", "edge"]
            ), patch.object(net, "cookies_file", lambda: cookies):
                def attempt(browser):
                    raise RuntimeError("HTTP Error 412 Precondition Failed")

                with self.assertRaises(RuntimeError) as ctx:
                    net.run_with_browser_cookie_fallback(
                        "https://www.bilibili.com/video/BVx",
                        attempt,
                        on_attempt=notified.append,
                    )
        message = str(ctx.exception)
        self.assertIn("已用 Chrome、Edge 登录态重试仍被拒绝", message)
        self.assertIn("已失效", message)
        self.assertEqual(notified, ["Chrome", "Edge"])

    def test_cookie_error_without_browsers_mentions_export(self):
        with patch.object(net, "detect_cookie_browsers", lambda: []):
            with self.assertRaises(RuntimeError) as ctx:
                net.run_with_browser_cookie_fallback(
                    "https://example.com/v",
                    lambda browser: (_ for _ in ()).throw(
                        RuntimeError("Sign in required")
                    ),
                )
        self.assertIn("导出 cookies.txt", str(ctx.exception))

    def test_cancel_exception_propagates(self):
        class Cancelled(Exception):
            pass

        def cancel_check():
            raise Cancelled

        with patch.object(net, "detect_cookie_browsers", lambda: ["chrome"]):
            with self.assertRaises(Cancelled):
                net.run_with_browser_cookie_fallback(
                    "https://example.com/v",
                    lambda browser: (_ for _ in ()).throw(RuntimeError("HTTP Error 412")),
                    cancel_check=cancel_check,
                )


def _fake_ydl(behaviors: dict):
    class FakeYoutubeDL:
        instances: list = []

        def __init__(self, params):
            self.params = params
            FakeYoutubeDL.instances.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def extract_info(self, url, download=False):
            return behaviors["extract_info"](self, url)

        def process_info(self, info):
            home = Path(self.params["paths"]["home"])
            home.mkdir(parents=True, exist_ok=True)
            (home / f"{info['title']}.mp4").write_bytes(b"video")
            if self.params.get("writethumbnail"):
                (home / "thumbnail.jpg").write_bytes(b"thumb")

        def prepare_filename(self, info):
            return str(Path(self.params["paths"]["home"]) / f"{info['title']}.mp4")

    return FakeYoutubeDL


class MediaDownloaderTest(unittest.TestCase):
    def test_sanitize_filename(self):
        self.assertEqual(sanitize_filename('a<b>:c"/d'), "a_b__c__d")
        self.assertEqual(sanitize_filename("CON.mp4"), "CON_.mp4")
        self.assertEqual(bilibili.sanitize_filename("CON.mp4"), "CON_.mp4")
        self.assertEqual(sanitize_filename("a\x00b\x19c\x1ad\x1fe"), "abcde")
        self.assertEqual(sanitize_filename("  .."), "default_filename")

    def test_options_and_site_proxy(self):
        captured = []

        def extract_info(ydl, url):
            captured.append(dict(ydl.params))
            return {"title": "T", "ext": "mp4"}

        fake = _fake_ydl({"extract_info": extract_info})
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            media.yt_dlp, "YoutubeDL", fake
        ), patch.object(
            media.net, "system_proxy", lambda: "http://127.0.0.1:7890"
        ), patch.object(
            media.net, "cookies_file", lambda: Path(tmp) / "none.txt"
        ), patch.object(media.net, "inject_bilibili_buvid", lambda ydl: None):
            video, subtitle, thumb, info = MediaDownloader(
                "https://www.youtube.com/watch?v=x", tmp, need_thumbnail=True
            ).run()
            self.assertTrue(Path(video).exists())
            self.assertEqual(Path(video).name, "T.mp4")
            self.assertTrue(thumb and Path(thumb).exists())
            self.assertIsNone(subtitle)
            opts = captured[0]
            self.assertEqual(opts["proxy"], "http://127.0.0.1:7890")
            self.assertTrue(opts["noplaylist"])
            self.assertEqual(opts["socket_timeout"], 30)
            self.assertEqual(opts["retries"], 5)
            self.assertEqual(opts["fragment_retries"], 5)
            self.assertTrue(opts["writesubtitles"])
            self.assertTrue(opts["writeautomaticsub"])
            self.assertTrue(opts["postprocessor_hooks"])

    def test_bilibili_forces_direct_proxy(self):
        captured = []

        def extract_info(ydl, url):
            captured.append(dict(ydl.params))
            return {"title": "BV Test", "ext": "mp4"}

        fake = _fake_ydl({"extract_info": extract_info})
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            media.yt_dlp, "YoutubeDL", fake
        ), patch.object(
            media.net, "system_proxy", lambda: "http://127.0.0.1:7890"
        ), patch.object(
            media.net, "cookies_file", lambda: Path(tmp) / "none.txt"
        ), patch.object(media.net, "inject_bilibili_buvid", lambda ydl: None):
            MediaDownloader("https://www.bilibili.com/video/BVx", tmp).run()
            self.assertEqual(captured[0]["proxy"], "")

    def test_ted_403_retries_with_hls(self):
        used_formats = []

        def extract_info(ydl, url):
            used_formats.append(ydl.params["format"])
            if "[ext=mp4]" in ydl.params["format"]:
                raise Exception("HTTP Error 403: Forbidden")
            return {"title": "TED Test", "ext": "mp4"}

        fake = _fake_ydl({"extract_info": extract_info})
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            media.yt_dlp, "YoutubeDL", fake
        ), patch.object(media.net, "cookies_file", lambda: Path(tmp) / "none.txt"):
            video, _, _, _ = MediaDownloader(
                "https://www.ted.com/talks/example", tmp
            ).run()
            self.assertTrue(Path(video).exists())
            self.assertEqual(used_formats, [media._DEFAULT_FORMAT, media._HLS_FORMAT])

    def test_youtube_403_falls_back_to_android_client(self):
        clients = []

        def extract_info(ydl, url):
            clients.append(
                (ydl.params.get("extractor_args") or {})
                .get("youtube", {})
                .get("player_client")
            )
            if ydl.params.get("extractor_args") is None:
                raise Exception(
                    "unable to download video data: HTTP Error 403: Forbidden"
                )
            return {"title": "YT", "ext": "mp4"}

        fake = _fake_ydl({"extract_info": extract_info})
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            media.yt_dlp, "YoutubeDL", fake
        ), patch.object(media.net, "cookies_file", lambda: Path(tmp) / "none.txt"):
            video, _, _, _ = MediaDownloader(
                "https://www.youtube.com/watch?v=x", tmp
            ).run()
            self.assertTrue(Path(video).exists())
            self.assertEqual(clients, [None, ["android", "web_safari"]])

    def test_412_falls_back_to_browser_cookies(self):
        attempts = []

        def extract_info(ydl, url):
            attempts.append(ydl.params.get("cookiesfrombrowser"))
            if ydl.params.get("cookiesfrombrowser") is None:
                raise Exception("BiliBili: HTTP Error 412 Precondition Failed")
            return {"title": "BV Test", "ext": "mp4"}

        fake = _fake_ydl({"extract_info": extract_info})
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            media.yt_dlp, "YoutubeDL", fake
        ), patch.object(
            media.net, "detect_cookie_browsers", lambda: ["chrome"]
        ), patch.object(
            media.net, "cookies_file", lambda: Path(tmp) / "no.txt"
        ), patch.object(net, "_last_good_browser", None), patch.object(
            media.net, "inject_bilibili_buvid", lambda ydl: None
        ):
            video, _, _, _ = MediaDownloader(
                "https://www.bilibili.com/video/BVx", tmp
            ).run()
            self.assertTrue(Path(video).exists())
            self.assertEqual(attempts, [None, ("chrome",)])

    def test_bilibili_412_triggers_api_fallback(self):
        inner = RuntimeError("HTTP Error 412: Precondition Failed")
        wrapped = RuntimeError("站点拒绝了请求")
        wrapped.__cause__ = inner
        downloader = MediaDownloader(
            "https://www.bilibili.com/video/BV1xx411c7mD",
            tempfile.gettempdir(),
        )
        fallback_result = ("video.mp4", None, None, {"title": "fallback"})
        with patch.object(
            media.net, "run_with_browser_cookie_fallback", side_effect=wrapped
        ), patch.object(
            downloader,
            "_download_bilibili_fallback",
            return_value=fallback_result,
        ) as fallback:
            self.assertEqual(downloader.run(), fallback_result)
            fallback.assert_called_once()

    def test_non_bilibili_error_does_not_fallback(self):
        downloader = MediaDownloader("https://example.com/video", tempfile.gettempdir())
        with patch.object(
            media.net,
            "run_with_browser_cookie_fallback",
            side_effect=RuntimeError("HTTP Error 412"),
        ), patch.object(downloader, "_download_bilibili_fallback") as fallback:
            with self.assertRaises(RuntimeError):
                downloader.run()
            fallback.assert_not_called()

    def test_playlist_first_entry_and_live_rejected(self):
        fake = _fake_ydl(
            {
                "extract_info": lambda ydl, url: (
                    {"_type": "playlist", "entries": [{"title": "One", "ext": "mp4"}]}
                    if "list" in url
                    else {"title": "Live", "is_live": True}
                )
            }
        )
        with tempfile.TemporaryDirectory() as tmp, patch.object(
            media.yt_dlp, "YoutubeDL", fake
        ), patch.object(media.net, "cookies_file", lambda: Path(tmp) / "none.txt"):
            video, _, _, _ = MediaDownloader(
                "https://example.com/list", tmp
            ).run()
            self.assertTrue(video.endswith("One.mp4"))
            with self.assertRaises(RuntimeError):
                MediaDownloader("https://example.com/live", tmp).run()

    def test_thread_delegates_to_core_engine(self):
        fake_result = ("video.mp4", "sub.srt", None, {"title": "x"})
        thread = VideoDownloadThread("https://example.com/v", tempfile.gettempdir())
        with patch("app.thread.video_download_thread.MediaDownloader") as cls:
            cls.return_value.run.return_value = fake_result
            self.assertEqual(thread.download(need_subtitle=False), fake_result)
            cls.assert_called_once()
            args, kwargs = cls.call_args
            self.assertEqual(args[0], "https://example.com/v")
            self.assertFalse(kwargs["need_subtitle"])

    def test_bilibili_api_cancellation_is_not_retried_on_next_cdn(self):
        calls = []

        def fake_stream(*args, **kwargs):
            calls.append(args[0])
            raise bilibili.DownloadCancelled("下载已取消")

        with tempfile.TemporaryDirectory() as tmp, patch.object(
            bilibili, "_stream_to_file", side_effect=fake_stream
        ), patch.object(
            bilibili,
            "fetch_play_info",
            return_value={"urls": ["https://cdn1/v.mp4", "https://cdn2/v.mp4"]},
        ):
            with self.assertRaises(bilibili.DownloadCancelled):
                bilibili.download_bilibili_via_api(
                    "https://www.bilibili.com/video/BVx",
                    tmp,
                    info={"title": "取消测试"},
                    session=FakeSession([]),
                )
        self.assertEqual(calls, ["https://cdn1/v.mp4"])

    def test_batch_stop_task_only_removes_target_from_queue(self):
        from app.core.entities import BatchTaskType
        from app.thread.batch_process_thread import BatchProcessThread, BatchTask

        thread = BatchProcessThread()
        first = BatchTask("a.mp4", BatchTaskType.SUBTITLE)
        second = BatchTask("b.mp4", BatchTaskType.SUBTITLE)
        thread.current_tasks[first.file_path] = first
        thread.current_tasks[second.file_path] = second
        thread.task_queue.put(first)
        thread.task_queue.put(second)

        thread.stop_task("a.mp4")

        self.assertTrue(first.cancel_requested)
        self.assertFalse(second.cancel_requested)
        self.assertNotIn("a.mp4", thread.current_tasks)
        self.assertIn("b.mp4", thread.current_tasks)
        self.assertEqual(
            [task.file_path for task in list(thread.task_queue.queue)], ["b.mp4"]
        )

        thread.stop_all()
        self.assertTrue(second.cancel_requested)
        self.assertEqual(thread.current_tasks, {})
        self.assertEqual(list(thread.task_queue.queue), [])


if __name__ == "__main__":
    unittest.main()
