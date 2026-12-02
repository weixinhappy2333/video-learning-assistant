"""Local HTTP provider stub: real client/tool/validation, scripted model output."""

import asyncio
import json
import os
import threading
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import httpx

import app as api
from config import Provider, load_settings
from semantic_retrieval import HybridRetriever
from test_agent import REQUEST, SEGMENT, final_message, tool_call


@contextmanager
def provider_stub(messages, status=200, retrieval="lexical"):
    requests = []
    scripted = list(messages)

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append({"path": self.path, "body": body, "authorization": self.headers.get("Authorization")})
            if status != 200:
                response = {"error": "private provider response"}
            elif scripted:
                response = {"choices": [{"message": scripted.pop(0)}]}
            else:
                response = {"choices": []}
            encoded = json.dumps(response, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        provider = Provider("Local stub", f"http://127.0.0.1:{server.server_port}/v1", "scripted-stub")
        settings = load_settings({
            "LLM_TIMEOUT_SECONDS": "3", "AGENT_MAX_TOOL_CALLS": "1", "SUBTITLE_RETRIEVAL": retrieval,
        })
        try:
            environment = {key: value for key, value in os.environ.items() if key.lower() not in {
                "http_proxy", "https_proxy", "all_proxy", "no_proxy",
            }}
            environment["NO_PROXY"] = "*"
            with patch.dict(os.environ, environment, clear=True), patch.object(api, "settings", settings), patch.dict(api.PROVIDERS, {"openai": provider}):
                yield requests
        finally:
            server.shutdown()
            thread.join(timeout=2)


class ModelHTTPIntegrationTests(unittest.TestCase):
    def post(self, path="/analyze", payload=None, key="local-stub-only"):
        if payload is None:
            payload = {**REQUEST.model_dump(), "model": {"provider": "openai"}}

        async def send():
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=api.app), base_url="http://testserver",
            ) as client:
                headers = {} if key is None else {"X-Model-API-Key": key}
                return await client.post(path, json=payload, headers=headers)
        return asyncio.run(send())

    def test_api_to_http_provider_to_real_search_and_citation(self):
        with provider_stub([{"tool_calls": [tool_call()]}, final_message()]) as requests:
            response = self.post()
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertFalse(body["abstained"])
            self.assertEqual(body["evidence"][0]["quote"], SEGMENT["text"])
            self.assertEqual(body["evidence"][0]["start_seconds"], 10)
            self.assertEqual(body["trace"]["tool_calls"][0]["result_segment_ids"], ["s1"])
            self.assertEqual(len(requests), 2)
            self.assertEqual(requests[0]["path"], "/v1/chat/completions")
            self.assertTrue(all(req["authorization"] == "Bearer local-stub-only" for req in requests))
            self.assertNotIn("tools", requests[1]["body"])
            result = json.loads(requests[1]["body"]["messages"][-1]["content"])
            self.assertEqual(result["segments"][0]["text"], SEGMENT["text"])

    def test_analyze_uses_each_requests_credential_and_model(self):
        scripts = [message for answer in ("First answer", "Second answer")
                   for message in ({"tool_calls": [tool_call()]}, final_message(answer=answer))]
        with provider_stub(scripts) as requests:
            for key, model_id, answer in (("first-key", "first-model", "First answer"), ("next-key", None, "Second answer")):
                payload = {**REQUEST.model_dump(), "model": {"provider": "openai", "model_id": model_id}}
                response = self.post(payload=payload, key=key)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["answer"], answer)
                self.assertNotIn(key, response.text)
            offline = self.post(payload={**REQUEST.model_dump(), "model": None}, key=None)
            self.assertFalse(offline.json()["llm_called"])
        self.assertEqual([req["authorization"] for req in requests], ["Bearer first-key"] * 2 + ["Bearer next-key"] * 2)
        self.assertEqual([req["body"]["model"] for req in requests], ["first-model"] * 2 + ["scripted-stub"] * 2)

    def test_bad_citation_is_rejected_after_real_http_round_trip(self):
        with provider_stub([{"tool_calls": [tool_call()]}, final_message(quote="不存在的引文")]):
            body = self.post().json()
        self.assertTrue(body["abstained"])
        self.assertEqual(body["trace"]["stop_reason"], "invalid_citation")
        self.assertNotIn("不存在的引文", body["answer"])

    def test_hybrid_candidate_is_sent_to_model_and_citation_is_checked_against_original(self):
        query = "把库放在互不干扰的地方"
        segment = REQUEST.segments[0]
        quote = "可以隔离不同项目使用的 Python 依赖"
        for candidate_quote, reason in ((quote, "answered"), ("让所有项目共享依赖", "invalid_citation")):
            scripted = [{"tool_calls": [tool_call(query=query)]}, final_message(quote=candidate_quote)]
            with self.subTest(reason=reason), provider_stub(scripted, retrieval="hybrid") as requests:
                with patch.object(HybridRetriever, "_dense", return_value=[segment]):
                    body = self.post().json()
                messages = requests[1]["body"]["messages"]
                self.assertEqual(json.loads(messages[-1]["content"])["segments"], [segment.model_dump()])
                self.assertEqual(body["trace"]["tool_calls"][0]["retrieval"], "hybrid")
                self.assertEqual(body["trace"]["stop_reason"], reason)
                self.assertEqual(body["abstained"], reason != "answered")
                if not body["abstained"]:
                    self.assertEqual(body["evidence"][0]["quote"], quote)
                    self.assertEqual(body["evidence"][0]["start_seconds"], segment.start_seconds)

    def test_empty_search_cannot_be_overridden_by_a_scripted_answer(self):
        with provider_stub([{"tool_calls": [tool_call(query="火星地表温度")]}, final_message()]):
            body = self.post().json()
        self.assertTrue(body["abstained"])
        self.assertEqual(body["trace"]["stop_reason"], "no_evidence")
        self.assertEqual(body["evidence"], [])

    def test_provider_failure_is_502_and_does_not_leak_private_body(self):
        with provider_stub([], status=401):
            response = self.post()
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["detail"], "模型服务返回 HTTP 401")
        self.assertNotIn("private", response.text)
        self.assertNotIn("local-stub-only", response.text)


if __name__ == "__main__":
    unittest.main()
