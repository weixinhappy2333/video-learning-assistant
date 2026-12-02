import os
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Mapping

from dotenv import dotenv_values


class SettingsError(ValueError):
    pass


ProviderId = Literal["deepseek", "openai", "qwen"]


@dataclass(frozen=True)
class Provider:
    label: str
    base_url: str
    default_model: str


PROVIDERS: dict[ProviderId, Provider] = {
    "deepseek": Provider("DeepSeek", "https://api.deepseek.com", "deepseek-flash"),
    "openai": Provider("OpenAI", "https://api.openai.com/v1", "gpt-4.1-mini"),
    "qwen": Provider("通义千问（中国内地）", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen-plus"),
}


@dataclass(frozen=True)
class Settings:
    mode: str
    llm_base_url: str
    llm_api_key: str
    llm_model: str
    llm_timeout_seconds: float
    agent_max_tool_calls: int
    subtitle_retrieval: Literal["lexical", "hybrid"] = "lexical"
    qa_workflow: Literal["tool", "graph"] = "tool"

    @property
    def llm_configured(self) -> bool:
        return all((self.llm_base_url, self.llm_api_key, self.llm_model))


def load_settings(environ: Mapping[str, str] | None = None) -> Settings:
    if environ is None:
        values = {**dotenv_values(Path(__file__).with_name(".env")), **os.environ}
    else:
        values = environ

    try:
        timeout = float(values.get("LLM_TIMEOUT_SECONDS", "45"))
        max_tool_calls = int(values.get("AGENT_MAX_TOOL_CALLS", "3"))
    except ValueError as exc:
        raise SettingsError("LLM_TIMEOUT_SECONDS and AGENT_MAX_TOOL_CALLS must be numeric") from exc
    if not 1 <= timeout <= 120:
        raise SettingsError("LLM_TIMEOUT_SECONDS must be between 1 and 120")
    if not 1 <= max_tool_calls <= 8:
        raise SettingsError("AGENT_MAX_TOOL_CALLS must be between 1 and 8")

    retrieval = values.get("SUBTITLE_RETRIEVAL", "lexical")
    if retrieval not in ("lexical", "hybrid"):
        raise SettingsError("SUBTITLE_RETRIEVAL must be lexical or hybrid")
    workflow = values.get("QA_WORKFLOW", "tool")
    if workflow not in ("tool", "graph"):
        raise SettingsError("QA_WORKFLOW must be tool or graph")

    return Settings(
        mode="offline",
        llm_base_url="",
        llm_api_key="",
        llm_model="",
        llm_timeout_seconds=timeout,
        agent_max_tool_calls=max_tool_calls,
        subtitle_retrieval=retrieval,
        qa_workflow=workflow,
    )
