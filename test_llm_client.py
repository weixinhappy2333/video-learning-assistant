import unittest
from dataclasses import replace
from unittest.mock import patch

import httpx

from config import Settings
from llm_client import LLMConfigurationError, LLMServiceError, OpenAICompatibleClient


def settings(api_key="test-secret"):
    return Settings(
        mode="openai_compatible",
        llm_base_url="https://model.example/v1/",
        llm_api_key=api_key,
        llm_model="test-model",
        llm_timeout_seconds=7,
        agent_max_tool_calls=3,
    )


class LLMClientTests(unittest.TestCase):
    def test_final_round_omits_empty_tools_for_provider_compatibility(self):
        response = httpx.Response(
            200, json={"choices": [{"message": {"content": "ok"}}]},
            request=httpx.Request("POST", "https://model.example/v1/chat/completions"),
        )
        with patch("llm_client.httpx.post", return_value=response) as post:
            OpenAICompatibleClient(settings()).chat_completion([], [], "none")
        self.assertNotIn("tools", post.call_args.kwargs["json"])
        self.assertNotIn("tool_choice", post.call_args.kwargs["json"])

    def test_posts_openai_compatible_tool_request(self):
        response = httpx.Response(
            200,
            json={"choices": [{"message": {"content": "ok"}}]},
            request=httpx.Request("POST", "https://model.example/v1/chat/completions"),
        )
        with patch("llm_client.httpx.post", return_value=response) as post:
            message = OpenAICompatibleClient(settings()).chat_completion(
                [{"role": "user", "content": "题目"}],
                [{"type": "function", "function": {"name": "search_subtitles"}}],
                "auto",
            )
        self.assertEqual(message["content"], "ok")
        args, kwargs = post.call_args
        self.assertEqual(args[0], "https://model.example/v1/chat/completions")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer test-secret")
        self.assertEqual(kwargs["json"]["model"], "test-model")
        self.assertEqual(kwargs["json"]["tool_choice"], "auto")
        self.assertEqual(kwargs["timeout"], 7)
        self.assertNotIn("thinking", kwargs["json"])

    def test_deepseek_disables_thinking_across_tool_and_final_rounds(self):
        for base_url in ("https://api.deepseek.com", "https://api.deepseek.com/v1/"):
            with self.subTest(base_url=base_url):
                config = replace(settings(), llm_base_url=base_url, llm_model="deepseek-flash")
                endpoint = f"{base_url.rstrip('/')}/chat/completions"
                response = httpx.Response(
                    200, json={"choices": [{"message": {"content": "ok"}}]},
                    request=httpx.Request("POST", endpoint),
                )
                client = OpenAICompatibleClient(config)
                with patch("llm_client.httpx.post", return_value=response) as post:
                    client.chat_completion([], [{"type": "function"}], "auto")
                    client.chat_completion([], [], "none")
                for call in post.call_args_list:
                    self.assertEqual(call.args[0], endpoint)
                    self.assertEqual(call.kwargs["json"]["thinking"], {"type": "disabled"})

    def test_missing_model_configuration_is_a_clear_error(self):
        with patch("llm_client.httpx.post") as post:
            with self.assertRaises(LLMConfigurationError):
                OpenAICompatibleClient(settings(api_key="")).chat_completion([], [], "none")
        post.assert_not_called()

    def test_provider_status_does_not_leak_response_body_or_api_key(self):
        response = httpx.Response(
            401,
            text="private provider response",
            request=httpx.Request("POST", "https://model.example/v1/chat/completions"),
        )
        with patch("llm_client.httpx.post", return_value=response):
            with self.assertRaises(LLMServiceError) as raised:
                OpenAICompatibleClient(settings()).chat_completion([], [], "auto")
        self.assertEqual(str(raised.exception), "模型服务返回 HTTP 401")
        self.assertNotIn("private", str(raised.exception))
        self.assertNotIn("test-secret", str(raised.exception))

    def test_network_failures_are_sanitized(self):
        with patch("llm_client.httpx.post", side_effect=httpx.ConnectError("private network detail")):
            with self.assertRaises(LLMServiceError) as raised:
                OpenAICompatibleClient(settings()).chat_completion([], [], "auto")
        self.assertEqual(str(raised.exception), "无法连接模型服务，请检查接口地址和网络")

    def test_timeout_is_sanitized(self):
        with patch("llm_client.httpx.post", side_effect=httpx.TimeoutException("private detail")):
            with self.assertRaises(LLMServiceError) as raised:
                OpenAICompatibleClient(settings()).chat_completion([], [], "auto")
        self.assertEqual(str(raised.exception), "模型服务请求超时")

    def test_malformed_success_body_is_rejected(self):
        response = httpx.Response(
            200,
            json={"choices": []},
            request=httpx.Request("POST", "https://model.example/v1/chat/completions"),
        )
        with patch("llm_client.httpx.post", return_value=response):
            with self.assertRaises(LLMServiceError):
                OpenAICompatibleClient(settings()).chat_completion([], [], "auto")


if __name__ == "__main__":
    unittest.main()
