import asyncio
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from pydantic import ValidationError

import app as api
from agent import NO_EVIDENCE_ANSWER, run_agent, search_subtitles
from config import SettingsError, load_settings
from llm_client import LLMServiceError
from models import AnalyzeRequest


ROOT = Path(__file__).parent
EXAMPLE = json.loads((ROOT / "example.json").read_text(encoding="utf-8"))


def make_request(payload=None):
    return AnalyzeRequest.model_validate(payload or EXAMPLE)


def offline_settings(**overrides):
    values = {
        "AGENT_MAX_TOOL_CALLS": "3",
        "LLM_TIMEOUT_SECONDS": "45",
    }
    values.update(overrides)
    return load_settings(values)


class SettingsTests(unittest.TestCase):
    def test_defaults_to_offline_without_a_secret(self):
        settings = load_settings({})
        self.assertEqual(settings.mode, "offline")
        self.assertFalse(settings.llm_configured)

    def test_reads_limits_and_ignores_shared_model_credentials(self):
        settings = load_settings({
            "LLM_MODE": "openai_compatible",
            "LLM_BASE_URL": "https://model.example/v1/",
            "LLM_API_KEY": "test-secret",
            "LLM_MODEL": "test-model",
            "LLM_TIMEOUT_SECONDS": "10",
            "AGENT_MAX_TOOL_CALLS": "4",
        })
        self.assertEqual(settings.mode, "offline")
        self.assertFalse(settings.llm_configured)
        self.assertEqual(settings.llm_api_key, "")
        self.assertEqual(settings.llm_timeout_seconds, 10)
        self.assertEqual(settings.agent_max_tool_calls, 4)

    def test_rejects_out_of_range_budgets(self):
        for values in (
            {"AGENT_MAX_TOOL_CALLS": "0"},
            {"AGENT_MAX_TOOL_CALLS": "9"},
            {"LLM_TIMEOUT_SECONDS": "0"},
        ):
            with self.subTest(values=values), self.assertRaises(SettingsError):
                load_settings(values)


class RequestValidationTests(unittest.TestCase):
    def test_rejects_invalid_time_ranges_blank_text_duplicate_ids_and_unknown_fields(self):
        mutations = (
            lambda data: data["segments"][0].update(end_seconds=0),
            lambda data: data["segments"][0].update(start_seconds=-1),
            lambda data: data["segments"][0].update(text="  "),
            lambda data: data["segments"][1].update(id=data["segments"][0]["id"]),
            lambda data: data.update(unexpected="value"),
        )
        for mutation in mutations:
            payload = json.loads(json.dumps(EXAMPLE, ensure_ascii=False))
            mutation(payload)
            with self.subTest(payload=payload), self.assertRaises(ValidationError):
                make_request(payload)

    def test_rejects_duplicate_segment_ids_and_missing_segments(self):
        duplicate = json.loads(json.dumps(EXAMPLE, ensure_ascii=False))
        duplicate["segments"][1]["id"] = duplicate["segments"][0]["id"]
        for payload in (duplicate, {"question": "一个问题？", "segments": []}):
            with self.subTest(payload=payload), self.assertRaises(ValidationError):
                make_request(payload)


class OfflineAgentTests(unittest.TestCase):
    def test_search_returns_relevant_source_segments_in_time_order(self):
        request = make_request()
        matches = search_subtitles(request.question, request.segments, request.top_k)
        self.assertEqual([segment.id for segment in matches], ["segment-2"])

    def test_offline_mode_quotes_original_text_and_records_the_search(self):
        result = run_agent(make_request(), offline_settings())
        self.assertEqual(result.mode, "offline_mock")
        self.assertFalse(result.llm_called)
        self.assertFalse(result.abstained)
        self.assertEqual(result.evidence[0].id, "segment-2")
        self.assertEqual(result.evidence[0].quote, result.evidence[0].text)
        self.assertEqual(result.trace.tool_call_count, 1)
        self.assertEqual(result.trace.tool_calls[0].tool, "search_subtitles")
        self.assertEqual(result.trace.tool_calls[0].result_segment_ids, ["segment-2"])

    def test_offline_mode_abstains_when_no_subtitle_matches(self):
        payload = json.loads(json.dumps(EXAMPLE, ensure_ascii=False))
        payload["question"] = "火星地表温度是多少？"
        result = run_agent(make_request(payload), offline_settings())
        self.assertTrue(result.abstained)
        self.assertEqual(result.answer, NO_EVIDENCE_ANSWER)
        self.assertEqual(result.evidence, [])
        self.assertEqual(result.trace.stop_reason, "no_evidence")

    def test_english_terms_match_whole_words_only(self):
        request = make_request({
            "question": "Python",
            "segments": [
                {"id": "s1", "start_seconds": 0, "end_seconds": 1, "text": "apython"},
                {"id": "s2", "start_seconds": 1, "end_seconds": 2, "text": "Python runs here."},
            ],
        })
        self.assertEqual([item.id for item in search_subtitles("Python", request.segments, 3)], ["s2"])


class APIContractTests(unittest.TestCase):
    def setUp(self):
        original = api.settings
        self.addCleanup(setattr, api, "settings", original)
        api.settings = offline_settings()

    def test_root_opens_the_workbench(self):
        response = self.request("GET", "/")
        self.assertEqual(response.status_code, 307)
        self.assertEqual(response.headers["location"], "/docs")

    def test_video_import_rejects_unsupported_links(self):
        response = self.request("POST", "/videos/import", json={"url": "https://example.org/video"})
        self.assertEqual(response.status_code, 422)
        self.assertIn("视频", response.json()["detail"])

    def test_bili_poll_sets_only_a_scoped_http_only_cookie_and_clear_removes_it(self):
        with patch("app.poll_login", return_value=("ready", "encoded-test-session")) as poll:
            response = self.request("POST", "/videos/bilibili/login/poll", json={"key": "a" * 32})
            invalid = self.request("POST", "/videos/bilibili/login/poll", json={"key": "../../bad"})
        poll.assert_called_once_with("a" * 32)
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(response.json(), {"status": "ready"})
        self.assertNotIn("encoded-test-session", response.text)
        cookie = response.headers["set-cookie"].lower()
        for value in ("httponly", "samesite=strict", "path=/videos/import"):
            self.assertIn(value, cookie)
        cleared = self.request("DELETE", "/videos/bilibili/login")
        self.assertEqual(cleared.status_code, 204)
        self.assertIn("Max-Age=0", cleared.headers["set-cookie"])

    def test_saved_bili_login_reports_presence_without_returning_cookie(self):
        path = "/videos/import/bilibili/session"
        self.assertEqual(self.request("GET", path).json(), {"saved": False})
        saved = self.request("GET", path, headers={"Cookie": "bili_session=encoded-test-session"})
        self.assertEqual(saved.json(), {"saved": True})
        self.assertEqual(saved.headers["cache-control"], "no-store")

    def request(self, method, path, **kwargs):
        async def send():
            transport = httpx.ASGITransport(app=api.app)
            async with httpx.AsyncClient(
                transport=transport, base_url="http://testserver"
            ) as client:
                return await client.request(method, path, **kwargs)

        return asyncio.run(send())

    def test_health_and_openapi_example(self):
        health = self.request("GET", "/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json()["mode"], "offline")
        self.assertFalse(health.json()["llm_configured"])

        schema = self.request("GET", "/openapi.json").json()
        example = schema["paths"]["/analyze"]["post"]["requestBody"]["content"]["application/json"]["examples"]["subtitle_evidence"]["value"]
        self.assertEqual(example["question"], EXAMPLE["question"])
        self.assertEqual(schema["paths"]["/analyze"]["post"]["summary"], "检索字幕并回答")

    def test_docs_page_is_concise_chinese_and_contains_the_sample(self):
        response = self.request("GET", "/docs")
        self.assertEqual(response.status_code, 200)
        self.assertIn("<title>视频学习助手</title>", response.text)
        self.assertIn("时间戳结果", response.text)
        self.assertIn("恢复样例", response.text)
        self.assertIn("字幕搜索 · 无需模型", response.text)
        self.assertIn("问题", response.text)
        self.assertIn("字幕原文", response.text)
        self.assertNotIn("textarea id=\"request-body\"", response.text)
        self.assertIn("虚拟环境有什么作用？", response.text)
        self.assertNotIn("Try it out", response.text)
        self.assertNotIn("Schemas", response.text)

    def test_docs_page_lists_provider_presets_and_workbench_views(self):
        response = self.request("GET", "/docs")
        for label in ("DeepSeek", "OpenAI", "通义千问", "字幕搜索", "学习问答"):
            self.assertIn(label, response.text)
        self.assertNotIn("普通问答", response.text)
        self.assertEqual(self.request("POST", "/chat", json={}).status_code, 404)

    def test_analyze_response_contains_answer_citations_and_trace(self):
        response = self.request("POST", "/analyze", json=EXAMPLE)
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["mode"], "offline_mock")
        self.assertFalse(body["llm_called"])
        self.assertEqual(body["evidence"][0]["id"], "segment-2")
        self.assertEqual(body["evidence"][0]["start_seconds"], 12)
        self.assertEqual(body["trace"]["tool_calls"][0]["tool"], "search_subtitles")

    def test_analyze_accepts_single_character_keywords_and_rejects_blank_input(self):
        hit = self.request("POST", "/analyze", json={**EXAMPLE, "question": " 境 "})
        self.assertEqual(hit.status_code, 200)
        self.assertEqual([item["id"] for item in hit.json()["evidence"]], ["segment-2"])

        miss = self.request("POST", "/analyze", json={**EXAMPLE, "question": "龙"})
        self.assertEqual(miss.status_code, 200)
        self.assertTrue(miss.json()["abstained"])
        self.assertEqual(miss.json()["evidence"], [])
        self.assertEqual(self.request("POST", "/analyze", json={**EXAMPLE, "question": " "}).status_code, 422)

    def test_focus_selection_handles_a_generic_question_and_rejects_missing_id(self):
        payload = {**EXAMPLE, "question": "解释这段", "focus_segment_id": "segment-2"}
        response = self.request("POST", "/analyze", json=payload)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["llm_called"])
        self.assertEqual(response.json()["evidence"][0]["id"], "segment-2")
        payload["focus_segment_id"] = "missing"
        self.assertEqual(self.request("POST", "/analyze", json=payload).status_code, 422)

    def test_invalid_request_is_422(self):
        payload = json.loads(json.dumps(EXAMPLE, ensure_ascii=False))
        payload["segments"][0]["end_seconds"] = 0
        response = self.request("POST", "/analyze", json=payload)
        self.assertEqual(response.status_code, 422)
        self.assertIn("请求未通过校验", response.json()["detail"])
        self.assertEqual(response.json()["errors"][0]["field"], "body.segments.0.end_seconds")
        self.assertNotIn("input", response.text)

    def test_malformed_json_and_reversed_times_return_readable_errors(self):
        response = self.request("POST", "/analyze", content="{", headers={"Content-Type": "application/json"})
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["errors"][0]["message"], "请求内容不是有效 JSON")
        payload = json.loads(json.dumps(EXAMPLE))
        payload["segments"][1]["end_seconds"] = 1
        response = self.request("POST", "/analyze", json=payload)
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["errors"][0]["message"], "结束时间必须大于开始时间")

    def test_learning_question_requires_a_request_key_when_using_a_model(self):
        response = self.request("POST", "/analyze", json={**EXAMPLE, "model": {"provider": "openai"}})
        self.assertEqual(response.status_code, 422)
        self.assertIn("API Key", response.json()["detail"])

    def test_rejects_unknown_providers_and_any_user_supplied_endpoint(self):
        for selection in ({"provider": "unknown"}, {"provider": "openai", "base_url": "https://example.org"}):
            with patch("app.run_agent") as run:
                response = self.request("POST", "/analyze", json={**EXAMPLE, "model": selection},
                                        headers={"X-Model-API-Key": "test-secret"})
                self.assertEqual(response.status_code, 422)
                self.assertNotIn("test-secret", response.text)
                run.assert_not_called()

    def test_model_service_errors_are_502_without_exposing_a_key(self):
        with patch("app.run_agent", side_effect=LLMServiceError("模型服务返回 HTTP 401")):
            response = self.request("POST", "/analyze", json={**EXAMPLE, "model": {"provider": "qwen"}},
                                    headers={"X-Model-API-Key": "test-secret"})
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("test-secret", response.text)


if __name__ == "__main__":
    unittest.main()
