import json
import unittest
from unittest.mock import patch

import httpx

from bili_auth import poll_login, start_login
from video_import import import_video, VideoImportError


TED_URL = "https://www.ted.com/talks/example"
BILI_URL = "https://www.bilibili.com/video/BV1kVM96kEt3"
CLIENT = httpx.Client


def mocked_requests(handler):
    return patch("video_import.httpx.Client", side_effect=lambda **kwargs: CLIENT(
        transport=httpx.MockTransport(handler), **kwargs,
    ))


def ted_page(language):
    transcript = {"language": {"internalLanguageCode": language}, "paragraphs": [
        {"cues": [{"time": 1000, "text": "First\ncaption"}, {"time": 4000, "text": "Second caption"}]},
    ]}
    data = {"props": {"pageProps": {"videoData": {"title": "Example", "duration": 6},
                                   "transcriptData": {"translation": transcript}}}}
    return f'<script type="application/json" id="__NEXT_DATA__">{json.dumps(data)}</script>'


class VideoImportTests(unittest.TestCase):
    def test_ted_auto_falls_back_only_when_the_returned_language_differs(self):
        urls = []

        def handler(request):
            urls.append(str(request.url))
            return httpx.Response(200, text=ted_page("en"))

        with mocked_requests(handler):
            video = import_video(TED_URL, "auto")
        self.assertEqual(urls, [TED_URL + "?language=zh-cn", TED_URL + "?language=en"])
        self.assertEqual(video.source_url, TED_URL + "?language=en")
        self.assertEqual(video.language, "en")
        self.assertEqual(video.segments[0].model_dump(), {
            "id": "segment-1", "start_seconds": 1.0, "end_seconds": 6.0, "text": "First caption Second caption",
        })
        self.assertEqual([(cue.start_seconds, cue.text, cue.segment_id) for cue in video.cues], [
            (1.0, "First caption", "segment-1"), (4.0, "Second caption", "segment-1"),
        ])

    def test_explicit_language_does_not_silently_return_another_track(self):
        with mocked_requests(lambda _: httpx.Response(200, text=ted_page("en"))):
            with self.assertRaises(VideoImportError) as error:
                import_video(TED_URL, "zh-cn")
        self.assertEqual(error.exception.status, 404)

    def test_public_platform_access_restriction_is_reported(self):
        attempts = []

        def handler(request):
            attempts.append(request.url.path)
            return httpx.Response(412)

        with mocked_requests(handler), self.assertRaises(VideoImportError) as error:
            import_video(BILI_URL, "auto")
        self.assertEqual(error.exception.status, 502)
        self.assertIn("限制了字幕访问", str(error.exception))
        self.assertIn("HTTP 412", str(error.exception))
        self.assertEqual(attempts, ["/x/web-interface/view"])

    def test_transient_read_timeout_can_recover(self):
        attempts = []

        def handler(request):
            attempts.append(request.url.path)
            if len(attempts) == 1:
                raise httpx.ReadTimeout("upstream details", request=request)
            return httpx.Response(200, text=ted_page("en"))

        with mocked_requests(handler):
            self.assertEqual(len(import_video(TED_URL, "en").cues), 2)
        self.assertEqual(len(attempts), 2)

    def test_repeated_timeout_names_the_failed_step(self):
        attempts = []

        def handler(request):
            attempts.append(request.url.path)
            if request.url.path == "/x/web-interface/view":
                return httpx.Response(200, json={"code": 0, "data": {"pages": [{"page": 1, "cid": 10}]}})
            raise httpx.ConnectTimeout("upstream details", request=request)

        with mocked_requests(handler), self.assertRaises(VideoImportError) as error:
            import_video(BILI_URL, "auto")
        self.assertEqual(error.exception.status, 504)
        self.assertIn("读取 B 站字幕列表时连接超时，已重试一次", str(error.exception))
        self.assertNotIn("upstream details", str(error.exception))
        self.assertEqual(attempts, ["/x/web-interface/view", "/x/player/wbi/v2", "/x/player/wbi/v2"])

    def test_does_not_fetch_unrecognized_hosts_or_redirects(self):
        for url in ("http://www.ted.com/talks/example", "https://ted.com@example.org/talks/example", "https://127.0.0.1/health"):
            with self.subTest(url=url), patch("video_import.httpx.Client") as client:
                with self.assertRaises(VideoImportError) as error:
                    import_video(url, "auto")
                self.assertEqual(error.exception.status, 422)
                client.assert_not_called()
        requests = []

        def redirect(request):
            requests.append(str(request.url))
            return httpx.Response(302, headers={"Location": "https://127.0.0.1/health"})

        with mocked_requests(redirect), self.assertRaises(VideoImportError):
            import_video(TED_URL, "en")
        self.assertEqual(requests, [TED_URL + "?language=en"])

    def test_bilibili_resolves_short_link_and_uses_selected_part(self):
        track = "https://aisubtitle.hdslb.com/example.json"

        def handler(request):
            if request.url.host == "b23.tv":
                self.assertNotIn("cookie", request.headers)
                return httpx.Response(302, headers={"Location": BILI_URL + "?p=2"})
            if request.url.path == "/x/web-interface/view":
                self.assertEqual(request.headers["cookie"], "SESSDATA=example%2Ccredential")
                return httpx.Response(200, json={"code": 0, "data": {"title": "Lesson", "subtitle": {"list": [
                    {"lan": "zh-CN", "subtitle_url": "//aisubtitle.hdslb.com/wrong-part.json"},
                ]}, "pages": [
                    {"page": 1, "cid": 10, "part": "Intro"}, {"page": 2, "cid": 20, "part": "Practice"},
                ]}})
            if request.url.path == "/x/player/wbi/v2":
                self.assertEqual(request.url.params["cid"], "20")
                self.assertEqual(request.headers["cookie"], "SESSDATA=example%2Ccredential")
                return httpx.Response(200, json={"code": 0, "data": {"subtitle": {"subtitles": [
                    {"lan": "ai-zh-cn", "subtitle_url": "//aisubtitle.hdslb.com/example.json"},
                ]}}})
            self.assertEqual(str(request.url), track)
            self.assertNotIn("cookie", request.headers)
            self.assertEqual(request.headers["origin"], "https://www.bilibili.com")
            return httpx.Response(200, json={"body": [{"from": 1.25, "to": 3.75, "content": "Practice example"}]})

        with mocked_requests(handler) as client:
            video = import_video("https://b23.tv/test", "auto", "example%2Ccredential")
            self.assertFalse(client.call_args.kwargs["trust_env"])
        self.assertEqual(video.title, "Lesson \u00b7 Practice")
        self.assertEqual(video.source_url, BILI_URL + "?p=2")
        self.assertEqual(video.segments[0].end_seconds, 3.75)
        self.assertEqual((video.cues[0].start_seconds, video.cues[0].end_seconds), (1.25, 3.75))

    def test_bilibili_imports_uppercase_chinese_track_from_player_or_single_part_metadata(self):
        cc_track = {"lan": "zh-CN", "subtitle_url": "//aisubtitle.hdslb.com/cc.json"}

        for use_view_metadata in (False, True):
            def handler(request):
                if request.url.path.endswith("/view"):
                    tracks = [cc_track] if use_view_metadata else []
                    return httpx.Response(200, json={"code": 0, "data": {
                        "title": "Video with CC", "pages": [{"page": 1, "cid": 10}], "subtitle": {"list": tracks},
                    }})
                if request.url.path == "/x/player/wbi/v2":
                    tracks = [{"lan": "ai-zh-cn", "subtitle_url": "//aisubtitle.hdslb.com/ai.json"}]
                    if not use_view_metadata:
                        tracks.append(cc_track)
                    return httpx.Response(200, json={"code": 0, "data": {"subtitle": {"subtitles": tracks}}})
                self.assertEqual(str(request.url), "https://aisubtitle.hdslb.com/cc.json")
                self.assertNotIn("cookie", request.headers)
                return httpx.Response(200, json={"body": [{"from": 2.5, "to": 5, "content": "马达"}]})

            with self.subTest(use_view_metadata=use_view_metadata), mocked_requests(handler):
                result = import_video(BILI_URL, "auto", "active-session")
                self.assertEqual(result.language, "zh-cn")
                self.assertEqual(result.cues[0].text, "马达")

    def test_short_link_does_not_follow_untrusted_destination(self):
        def handler(request):
            self.assertEqual(request.url.host, "b23.tv")
            return httpx.Response(302, headers={"Location": "https://127.0.0.1/health"})

        with mocked_requests(handler), self.assertRaises(VideoImportError) as error:
            import_video("https://b23.tv/test", "auto")
        self.assertEqual(error.exception.status, 422)

    def test_login_required_differs_from_missing_subtitles(self):
        def handler(request):
            data = {"pages": [{"page": 1, "cid": 10}]} if request.url.path.endswith("/view") else {
                "need_login_subtitle": True, "login_mid": 100 if request.headers.get("cookie") else 0,
            }
            return httpx.Response(200, json={"code": 0, "data": data})

        for session, status in ((None, 401), ("active-session", 404)):
            with mocked_requests(handler), self.assertRaises(VideoImportError) as error:
                import_video(BILI_URL, "auto", session)
            self.assertEqual(error.exception.status, status)

    def test_listed_track_without_download_distinguishes_login_from_missing_file(self):
        def handler(request):
            if request.url.path.endswith("/view"):
                data = {"pages": [{"page": 1, "cid": 10}], "subtitle": {"list": [{"lan": "zh-CN"}]}}
            else:
                active = request.headers.get("cookie") == "SESSDATA=active-session"
                data = {"need_login_subtitle": True, "login_mid": 100 if active else 0}
            return httpx.Response(200, json={"code": 0, "data": data})

        for session, status, message in ((None, 401, "请扫码"), ("expired", 401, "已失效"),
                                         ("active-session", 502, "未提供可下载的字幕文件")):
            with self.subTest(session=session), mocked_requests(handler), self.assertRaises(VideoImportError) as error:
                import_video(BILI_URL, "auto", session)
            self.assertEqual(error.exception.status, status)
            self.assertIn(message, str(error.exception))


class BilibiliLoginTests(unittest.TestCase):
    def test_qr_and_session_use_official_responses_without_following_redirects(self):
        key = "a" * 32

        def handler(request):
            self.assertEqual(request.url.host, "passport.bilibili.com")
            if request.url.path.endswith("/generate"):
                return httpx.Response(200, json={"code": 0, "data": {
                    "qrcode_key": key,
                    "url": "https://account.bilibili.com/h5/account-h5/auth/scan-web",
                }})
            self.assertEqual(request.url.params["qrcode_key"], key)
            return httpx.Response(200, json={"code": 0, "data": {"code": 0}}, headers={
                "Set-Cookie": "SESSDATA=example%2Csession; Domain=.bilibili.com; Path=/; Secure; HttpOnly",
            })

        with mocked_requests(handler):
            self.assertTrue(start_login()["image"].startswith("data:image/png;base64,"))
        with mocked_requests(handler):
            self.assertEqual(poll_login(key), ("ready", "example%2Csession"))
