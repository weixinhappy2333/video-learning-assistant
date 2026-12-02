import os
import tempfile
import threading
import time
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

import app
from linked_media import process_link
from models import VideoImportResponse
from transcription import TranscriptionError
from video_import import NoReadableSubtitles, VideoImportError, _caption_data


def transcript(path, job_id, title):
    return VideoImportResponse(platform="recording", title=title, source_url=f"/recordings/{job_id}/media",
                               language="zh", **_caption_data([(2.0, 4.0, "打开菜单，选择导出记录。")]))


class RecordingTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, {"RECORDING_DATA": folder}))

    def upload(self, client, content=b"test mp4", name="training.mp4"):
        return client.post("/recordings", files={"file": (name, content, "video/mp4")})

    def wait(self, client, job_id, status):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = client.get(f"/recordings/{job_id}").json()
            if job["status"] == status:
                return job
            time.sleep(0.02)
        self.fail(f"Expected {status}, got {job['status']}")

    def test_single_worker_dedup_persistence_and_media_range(self):
        release = threading.Event()

        def slow_transcript(*args):
            if not release.wait(5):
                raise TimeoutError("test did not release the worker")
            return transcript(*args)

        with patch.object(app, "transcribe_recording", side_effect=slow_transcript) as transcriber:
            with TestClient(app.app) as client:
                first = self.upload(client)
                self.assertEqual(first.status_code, 202)
                self.assertEqual(first.json()["status"], "queued")
                job_id = first.json()["id"]
                try:
                    self.wait(client, job_id, "processing")
                    duplicate = self.upload(client, name="same-bytes.mp4").json()
                    self.assertEqual(duplicate["id"], job_id)
                    self.assertFalse(duplicate["reused"])
                    self.assertEqual(client.post(f"/recordings/{job_id}/retry").status_code, 409)
                finally:
                    release.set()
                completed = self.wait(client, job_id, "succeeded")
                self.assertEqual(completed["attempts"], 1)
                self.assertEqual(completed["result"]["cues"][0]["segment_id"], "segment-1")
            with TestClient(app.app) as client:
                duplicate = self.upload(client)
                self.assertEqual(duplicate.status_code, 200)
                self.assertTrue(duplicate.json()["reused"])
                self.assertEqual(duplicate.json()["id"], job_id)
                replay = client.get(completed["result"]["source_url"], headers={"Range": "bytes=0-3"})
                self.assertEqual((replay.status_code, replay.content), (206, b"test"))
            transcriber.assert_called_once()

    def test_failure_reason_then_retry_same_job(self):
        def fail_once(path: Path, *args):
            if not attempted:
                attempted.append(path)
                raise TranscriptionError("临时失败")
            self.assertEqual(path, attempted[0])
            return transcript(path, *args)

        attempted = []
        with patch.object(app, "transcribe_recording", side_effect=fail_once):
            with TestClient(app.app) as client:
                job_id = self.upload(client).json()["id"]
                self.assertEqual(self.wait(client, job_id, "failed")["error"], "临时失败")
                self.assertEqual(client.get(f"/recordings/{job_id}/media").status_code, 404)
                self.assertEqual(client.post(f"/recordings/{job_id}/retry").status_code, 202)
                completed = self.wait(client, job_id, "succeeded")
                self.assertEqual(completed["attempts"], 2)
                self.assertIsNone(completed["error"])

    def test_upload_validation(self):
        with TestClient(app.app) as client:
            self.assertEqual(self.upload(client, name="file.txt").status_code, 415)
            self.assertEqual(self.upload(client, content=b"").status_code, 422)
            with patch("recordings.MAX_BYTES", 4):
                self.assertEqual(self.upload(client).status_code, 413)
            self.assertEqual(client.get("/recordings/unknown").status_code, 404)

    def test_platform_caption_priority_and_explicit_login_failure(self):
        url = "https://www.bilibili.com/video/BV1fQ4y1M7U7"
        result = transcript(None, "sample", "字幕视频").model_copy(update={"platform": "bilibili", "source_url": url})
        with TestClient(app.app) as client, patch.object(app, "import_video", return_value=result) as fetch:
            with patch("linked_media.process_link") as worker:
                response = client.post("/videos/import", json={"url": url})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["transcript_source"], "subtitles")
                fetch.side_effect = VideoImportError(401, "请扫码登录 B 站。")
                response = client.post("/videos/import", json={"url": url})
                self.assertEqual(response.status_code, 401)
                self.assertIn("扫码", response.json()["detail"])
                worker.assert_not_called()

    def test_platform_fallback_polls_retries_and_reuses_link_job(self):
        source = "https://www.ted.com/talks/example"
        import_error = NoReadableSubtitles("没有字幕", source)
        result = transcript(None, "sample", "TED 转写").model_copy(update={
            "platform": "ted", "source_url": source, "transcript_source": "asr",
        })
        with (patch.object(app, "import_video", side_effect=import_error),
              patch("linked_media.process_link", side_effect=[TranscriptionError("音轨暂时不可用"), result]) as worker,
              TestClient(app.app) as client):
            data = {"url": source + "?utm_source=sample", "language": "en"}
            response = client.post("/videos/import", json=data)
            self.assertEqual(response.status_code, 202)
            job = response.json()
            job_id = job["id"]
            self.assertEqual((job["status"], job["input_type"]), ("queued", "link"))
            self.assertEqual(self.wait(client, job_id, "failed")["error"], "音轨暂时不可用")
            self.assertEqual(client.post(f"/recordings/{job_id}/retry").status_code, 202)
            completed = self.wait(client, job_id, "succeeded")
            self.assertEqual(completed["attempts"], 2)
            self.assertEqual(completed["result"]["transcript_source"], "asr")
            duplicate = client.post("/videos/import", json={"url": source, "language": "en"})
            self.assertEqual(duplicate.status_code, 200)
            self.assertEqual(duplicate.json()["id"], job_id)
            self.assertTrue(duplicate.json()["reused"])
            self.assertEqual(worker.call_count, 2)
            self.assertEqual(worker.call_args.args[:3], (source, "ted", "en"))

    def test_direct_link_serving_html_reports_its_failure_in_the_job(self):
        url = "https://example.org/lesson"
        response = httpx.Response(200, headers={"Content-Type": "text/html"}, text="<html></html>")
        with patch("linked_media._open_media", return_value=nullcontext(response)), TestClient(app.app) as client:
            response = client.post("/videos/import", json={"url": url})
            self.assertEqual(response.status_code, 202)
            job = self.wait(client, response.json()["id"], "failed")
            self.assertIn("没有返回音视频文件", job["error"])

    def test_direct_link_rejects_private_addresses_and_redirects(self):
        response = httpx.Response(302, headers={"Location": "http://127.0.0.1/clip.mp4"})
        with patch("linked_media._open_media", return_value=nullcontext(response)) as fetch, TestClient(app.app) as client:
            blocked = client.post("/videos/import", json={"url": "http://127.0.0.1/clip.mp4"})
            self.assertEqual(blocked.status_code, 422)
            queued = client.post("/videos/import", json={"url": "https://example.org/clip.mp4"})
            job = self.wait(client, queued.json()["id"], "failed")
            self.assertIn("公开访问", job["error"])
            fetch.assert_called_once()

    def test_ted_denied_mp4_falls_back_to_official_audio_rendition(self):
        source = "https://www.ted.com/talks/example"
        mp4 = "https://py.tedcdn.com/fallback.mp4"
        master = "https://hls.ted.com/project_masters/123/manifest.m3u8"
        manifest = "https://hls.ted.com/project_masters/123/audio.m3u8"
        segment = "https://pu.tedcdn.com/segment.ts"
        responses = {
            mp4: httpx.Response(403),
            master: httpx.Response(200, headers={"Content-Type": "application/vnd.apple.mpegurl"}, text=(
                '#EXTM3U\n#EXT-X-MEDIA:TYPE=AUDIO,NAME="low",URI="audio.m3u8?intro_master_id=456"\n'
            )),
            manifest: httpx.Response(200, text=f"#EXTM3U\n#EXTINF:1.0,\n{segment}\n#EXT-X-ENDLIST"),
            segment: httpx.Response(200, headers={"Content-Type": "video/mp2t"}, content=b"test-audio"),
        }

        def open_media(url, platform):
            self.assertEqual(platform, "ted")
            return nullcontext(responses[str(url)])

        def transcribe(path, job_id, title, **kwargs):
            self.assertEqual(path.read_bytes(), b"test-audio")
            self.assertEqual(kwargs["source_url"], source)
            return transcript(path, job_id, title)

        with (patch("linked_media._ted_audio", return_value=("Talk", [mp4], master)),
              patch("linked_media._open_media", side_effect=open_media),
              patch("linked_media.transcribe_recording", side_effect=transcribe),
              tempfile.TemporaryDirectory() as directory):
            self.assertEqual(process_link(source, "ted", "zh-cn", Path(directory)).title, "Talk")
