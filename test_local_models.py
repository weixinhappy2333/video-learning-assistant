import tempfile
import unittest
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import app


class LocalModelTests(unittest.TestCase):
    def test_prepare_only_missing_model_and_retry_failure(self):
        ready = {"whisper"}
        release = Event()

        def verify(key):
            if key not in ready:
                raise FileNotFoundError(key)

        def download(key):
            if not release.wait(5):
                raise TimeoutError
            if fetch.call_count == 1:
                raise OSError("upstream details")
            ready.add(key)

        def settled(client):
            deadline = monotonic() + 5
            while monotonic() < deadline:
                result = client.get("/local-models").json()
                if not result["busy"]:
                    return result["models"]
                sleep(0.01)
            self.fail("Local model worker did not finish")

        with (tempfile.TemporaryDirectory() as folder,
              patch.dict("os.environ", {"RECORDING_DATA": folder}),
              patch("local_models.verify_model", side_effect=verify),
              patch("local_models.download_model", side_effect=download) as fetch,
              TestClient(app, base_url="http://127.0.0.1:8002") as client):
            path = "/local-models/prepare"
            headers = {"X-Local-Model-Action": "prepare"}
            self.assertEqual(client.post(path).status_code, 403)
            self.assertEqual(client.post(path, headers={**headers, "Origin": "https://example.org"}).status_code, 403)
            self.assertEqual(settled(client)["bge"]["state"], "missing")
            self.assertEqual(client.post(path, headers=headers).status_code, 202)
            self.assertTrue(client.post(path, headers=headers).json()["busy"])
            release.set()
            failed = settled(client)
            self.assertEqual(failed["whisper"]["state"], "ready")
            self.assertEqual(failed["bge"]["state"], "failed")
            self.assertIn("词法", failed["bge"]["detail"])
            self.assertNotIn("upstream details", failed["bge"]["detail"])
            self.assertEqual(client.post(path, headers=headers).status_code, 202)
            self.assertEqual(settled(client)["bge"]["state"], "ready")
            self.assertEqual([call.args for call in fetch.call_args_list], [("bge",), ("bge",)])
