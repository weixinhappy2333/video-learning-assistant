from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from config import ProviderId

MAX_SEGMENTS = 1200
RetrievalMethod = Literal["lexical", "hybrid", "lexical_fallback", "selected"]


class ModelSelection(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    provider: ProviderId
    model_id: str | None = Field(default=None, max_length=120, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/-]*$")


class Segment(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    id: str = Field(min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")
    start_seconds: float = Field(ge=0, le=86400, allow_inf_nan=False)
    end_seconds: float = Field(gt=0, le=86400, allow_inf_nan=False)
    text: str = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def check_time_range(self):
        if self.end_seconds <= self.start_seconds:
            raise ValueError("结束时间必须大于开始时间")
        return self


class VideoImportRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    url: str = Field(min_length=1, max_length=2048)
    language: Literal["auto", "zh-cn", "en"] = "auto"


class CaptionCue(Segment):
    segment_id: str


class VideoImportResponse(BaseModel):
    platform: Literal["ted", "bilibili", "recording", "media"]
    transcript_source: Literal["subtitles", "asr"] = "subtitles"
    title: str
    source_url: str
    language: str
    segments: list[Segment]
    cues: list[CaptionCue]


class RecordingJob(BaseModel):
    id: str
    status: Literal["queued", "processing", "succeeded", "failed"]
    attempts: int
    reused: bool = False
    input_type: Literal["upload", "link"] = "upload"
    error: str | None = None
    result: VideoImportResponse | None = None


class AnalyzeRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    question: str = Field(min_length=1, max_length=300)
    segments: list[Segment] = Field(min_length=1, max_length=MAX_SEGMENTS)
    top_k: int = Field(default=3, ge=1, le=5)
    model: ModelSelection | None = None
    focus_segment_id: str | None = Field(default=None, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")

    @model_validator(mode="after")
    def check_unique_ids(self):
        ids = [segment.id for segment in self.segments]
        if len(ids) != len(set(ids)):
            raise ValueError("字幕 ID 不能重复")
        if self.focus_segment_id is not None and self.focus_segment_id not in ids:
            raise ValueError("所选字幕不在当前片段中")
        return self


class EvidenceItem(BaseModel):
    id: str
    start_seconds: float
    end_seconds: float
    text: str
    quote: str


class ToolCallTrace(BaseModel):
    index: int
    tool: str
    arguments: dict[str, Any]
    status: Literal["completed", "invalid_arguments", "unsupported_tool", "budget_exceeded"]
    result_segment_ids: list[str] = Field(default_factory=list)
    retrieval: RetrievalMethod | None = None


class AgentTrace(BaseModel):
    max_tool_calls: int
    tool_call_count: int
    tool_call_attempt_count: int
    tool_calls: list[ToolCallTrace]
    workflow_steps: list[Literal["retrieve", "judge", "rewrite", "answer", "refuse"]] = Field(default_factory=list)
    stop_reason: Literal[
        "answered",
        "no_evidence",
        "model_abstained",
        "invalid_model_output",
        "invalid_citation",
        "agent_loop_limit",
    ]


class AnalyzeResponse(BaseModel):
    mode: Literal["offline_mock", "openai_compatible"]
    llm_called: bool
    matched: bool
    abstained: bool
    answer: str
    evidence: list[EvidenceItem]
    trace: AgentTrace
    notice: str
