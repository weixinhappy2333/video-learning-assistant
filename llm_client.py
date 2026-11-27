import httpx

from config import Settings


class LLMConfigurationError(RuntimeError):
    pass


class LLMServiceError(RuntimeError):
    pass


class OpenAICompatibleClient:
    def __init__(self, settings: Settings):
        self.settings = settings

    def chat_completion(self, messages, tools, tool_choice):
        if not self.settings.llm_configured:
            raise LLMConfigurationError(
                "模型模式已启用，但 LLM_BASE_URL、LLM_API_KEY 或 LLM_MODEL 未配置完整"
            )

        payload = {
            "model": self.settings.llm_model,
            "messages": messages,
        }
        base_url = self.settings.llm_base_url.rstrip("/")
        if base_url.lower() in ("https://api.deepseek.com", "https://api.deepseek.com/v1"):
            # DeepSeek thinking mode requires reasoning_content in tool-call history.
            payload["thinking"] = {"type": "disabled"}
        if base_url == "https://dashscope.aliyuncs.com/compatible-mode/v1" and self.settings.llm_model.startswith("qwen-plus"):
            payload["enable_thinking"] = False
        if tools:
            payload.update(tools=tools, tool_choice=tool_choice)

        try:
            response = httpx.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.settings.llm_api_key}"},
                json=payload,
                timeout=self.settings.llm_timeout_seconds,
            )
            response.raise_for_status()
            payload = response.json()
        except httpx.TimeoutException as exc:
            raise LLMServiceError("模型服务请求超时") from exc
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            raise LLMServiceError(f"模型服务返回 HTTP {status}") from exc
        except httpx.RequestError as exc:
            raise LLMServiceError("无法连接模型服务，请检查接口地址和网络") from exc
        except ValueError as exc:
            raise LLMServiceError("模型服务返回的内容不是有效 JSON") from exc

        try:
            message = payload["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMServiceError("模型服务响应缺少 assistant message") from exc
        if not isinstance(message, dict):
            raise LLMServiceError("模型服务返回了无效的 assistant message")
        return message
