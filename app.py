import html
import hashlib
import json
import os
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Annotated

from fastapi import Body, Cookie, FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from agent import run_agent
from bili_auth import QR_KEY, poll_login, session_value, start_login
from config import PROVIDERS, Settings, load_settings
from llm_client import LLMServiceError
from linked_media import media_url
from local_models import LocalModels
from models import AnalyzeRequest, AnalyzeResponse, ModelSelection, RecordingJob, VideoImportRequest, VideoImportResponse
from qa_graph import GraphUnavailableError
from recordings import MAX_BYTES, RecordingJobs, UploadError
from transcription import TranscriptionError, transcribe_recording
from video_import import BILI_HOSTS, NoReadableSubtitles, VideoImportError, import_video


settings = load_settings()
ModelKey = Annotated[str | None, Header(alias="X-Model-API-Key", description="所选模型平台的 API Key，仅用于本次请求")]
BILI_COOKIE = "bili_session"
BILI_COOKIE_PATH = "/videos/import"
DOCS_TEMPLATE = Path(__file__).with_name("workbench.html").read_text(encoding="utf-8")
ANALYZE_EXAMPLES = {
    "subtitle_evidence": {
        "summary": "字幕证据离线演示样例",
        "value": json.loads(
            Path(__file__).with_name("example.json").read_text(encoding="utf-8")
        ),
    }
}
@asynccontextmanager
async def lifespan(application):
    data = Path(os.environ.get("RECORDING_DATA", Path(__file__).with_name(".local-data")))
    application.state.recordings = RecordingJobs(data, transcribe_recording)
    application.state.local_models = LocalModels()
    try:
        yield
    finally:
        await run_in_threadpool(application.state.recordings.close)


app = FastAPI(
    title="Vedio AI",
    description="检索时间戳字幕并返回引用证据。",
    version="1.8.0",
    docs_url=None,
    redoc_url=None,
    lifespan=lifespan,
)


@app.exception_handler(RequestValidationError)
async def invalid_request(_request, exc):
    labels = {
        "missing": "缺少必填字段",
        "string_too_short": "文字过短或为空",
        "string_too_long": "文字超出长度上限",
        "too_short": "数量不足",
        "too_long": "数量超出上限",
        "greater_than": "数值必须大于下限",
        "greater_than_equal": "数值不能小于下限",
        "less_than_equal": "数值超出上限",
        "extra_forbidden": "包含不支持的字段",
        "string_pattern_mismatch": "字幕 ID 只能包含字母、数字、下划线和短横线",
        "json_invalid": "请求内容不是有效 JSON",
    }
    errors = []
    for error in exc.errors():
        message = labels.get(error["type"], "字段类型或格式无效")
        if error["type"] == "value_error":
            message = error["msg"].removeprefix("Value error, ")
        errors.append({
            "field": ".".join(str(part) for part in error["loc"]),
            "message": message,
        })
    return JSONResponse(status_code=422, content={
        "detail": "请求未通过校验，请检查问题、字幕和时间范围。",
        "errors": errors,
    })


@app.get("/", include_in_schema=False)
def index():
    return RedirectResponse("/docs")


@app.get("/docs", response_class=HTMLResponse, include_in_schema=False)
def docs():
    sample = html.escape(
        json.dumps(ANALYZE_EXAMPLES["subtitle_evidence"]["value"], ensure_ascii=False),
        quote=True,
    )
    providers = html.escape(
        json.dumps({key: {"label": value.label, "model": value.default_model} for key, value in PROVIDERS.items()}, ensure_ascii=False),
        quote=True,
    )
    page = DOCS_TEMPLATE.replace("{{SAMPLE_REQUEST}}", sample)
    return HTMLResponse(page.replace("{{PROVIDERS}}", providers), headers={"Cache-Control": "no-cache"})


@app.get("/health")
def health():
    return {
        "status": "ok",
        "mode": "offline",
        "llm_configured": False,
        "subtitle_retrieval": settings.subtitle_retrieval,
        "qa_workflow": settings.qa_workflow,
        "version": app.version,
        "instance": hashlib.sha256(str(Path(__file__).resolve().parent).lower().encode()).hexdigest(),
        "max_tool_calls": settings.agent_max_tool_calls,
    }


@app.get("/local-models", summary="查看本机模型准备状态")
def local_model_status(request: Request):
    return {**request.app.state.local_models.inspect(), "retrieval": settings.subtitle_retrieval}


@app.post("/local-models/prepare", status_code=202, summary="在本机准备缺失的模型")
def prepare_local_models(request: Request):
    origin = request.headers.get("origin")
    if (request.url.hostname not in {"localhost", "127.0.0.1", "::1"}
            or request.headers.get("x-local-model-action") != "prepare"
            or (origin and origin != f"{request.url.scheme}://{request.url.netloc}")):
        raise HTTPException(403, "请从本机工作台准备模型。")
    return {**request.app.state.local_models.inspect(download=True), "retrieval": settings.subtitle_retrieval}


@app.post("/videos/import", response_model=VideoImportResponse | RecordingJob,
          responses={202: {"model": RecordingJob}}, summary="读取字幕或创建链接转写任务")
def fetch_video_subtitles(data: VideoImportRequest, request: Request, response: Response,
                          bili_session: Annotated[str | None, Cookie()] = None):
    try:
        validated = media_url(data.url)
        host = validated.host.lower().rstrip(".")
        url = str(validated)
        platform = "media"
        if host in BILI_HOSTS | {"b23.tv", "ted.com", "www.ted.com"}:
            platform = "ted" if host in {"ted.com", "www.ted.com"} else "bilibili"
            try:
                page_url = str(validated.copy_with(scheme="https", host=host, port=None))
                return import_video(page_url, data.language, session_value(bili_session))
            except NoReadableSubtitles as exc:
                url = exc.source_url
        job = request.app.state.recordings.submit_link(url, platform, data.language)
        response.status_code = 202 if job.status in {"queued", "processing"} else 200
        return job
    except TranscriptionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except VideoImportError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@app.post("/recordings", response_model=RecordingJob, status_code=202,
          summary="上传录屏并创建转写任务", responses={200: {"model": RecordingJob}},
          openapi_extra={"requestBody": {"required": True, "content": {"multipart/form-data": {
              "schema": {"type": "object", "required": ["file"],
                         "properties": {"file": {"type": "string", "format": "binary"}}}
          }}}})
async def upload_recording(request: Request, response: Response):
    content_length = request.headers.get("content-length", "")
    if content_length.isdecimal() and int(content_length) > MAX_BYTES + 65536:
        raise HTTPException(413, "录屏文件不能超过 50 MB。")
    async with request.form(max_files=1, max_fields=0) as form:
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise HTTPException(422, "请选择要上传的录屏。")
        try:
            job = await run_in_threadpool(request.app.state.recordings.submit, upload.file, upload.filename or "")
        except UploadError as exc:
            raise HTTPException(exc.status, str(exc)) from exc
    response.status_code = 202 if job.status in {"queued", "processing"} else 200
    return job


@app.get("/recordings/{job_id}", response_model=RecordingJob)
def recording_status(request: Request, job_id: str):
    job = request.app.state.recordings.get(job_id)
    if job is None:
        raise HTTPException(404, "未找到录屏任务。")
    return job


@app.post("/recordings/{job_id}/retry", response_model=RecordingJob, status_code=202)
def retry_recording(request: Request, job_id: str):
    jobs = request.app.state.recordings
    if jobs.get(job_id) is None:
        raise HTTPException(404, "未找到录屏任务。")
    if not jobs.retry(job_id):
        raise HTTPException(409, "仅失败的任务可以重试。")
    return jobs.get(job_id)


@app.get("/recordings/{job_id}/media")
def recording_media(request: Request, job_id: str):
    media = request.app.state.recordings.media(job_id)
    if media is None:
        raise HTTPException(404, "录屏文件不可用。")
    path, media_type = media
    return FileResponse(path, media_type=media_type, headers={"X-Content-Type-Options": "nosniff"})


@app.get("/videos/import/bilibili/session", summary="查看本工作台保存的 B 站登录")
def saved_bili_login(response: Response, bili_session: Annotated[str | None, Cookie()] = None):
    response.headers["Cache-Control"] = "no-store"
    return {"saved": session_value(bili_session) is not None}


@app.post("/videos/bilibili/login", summary="生成 B 站登录二维码")
def begin_bili_login(response: Response):
    response.headers["Cache-Control"] = "no-store"
    try:
        return start_login()
    except VideoImportError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


@app.post("/videos/bilibili/login/poll", summary="查询 B 站扫码状态")
def check_bili_login(response: Response, key: Annotated[str, Body(embed=True, pattern=QR_KEY.pattern)]):
    response.headers["Cache-Control"] = "no-store"
    try:
        status, session = poll_login(key)
    except VideoImportError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    if session is not None:
        response.set_cookie(BILI_COOKIE, session, httponly=True, samesite="strict", path=BILI_COOKIE_PATH)
    return {"status": status}


@app.delete("/videos/bilibili/login", status_code=204, summary="清除本工作台的 B 站登录")
def clear_bili_login():
    response = Response(status_code=204)
    response.delete_cookie(BILI_COOKIE, path=BILI_COOKIE_PATH)
    return response


def request_settings(selection: ModelSelection | None, key: str | None) -> Settings:
    if selection is None:
        if key is not None:
            raise HTTPException(status_code=422, detail="请先选择 API Key 对应的模型平台。")
        return settings

    key = (key or "").strip()
    if not key:
        raise HTTPException(status_code=422, detail="请输入所选平台的 API Key。")
    if len(key) > 1024 or any(not "!" <= char <= "~" for char in key):
        raise HTTPException(status_code=422, detail="API Key 格式无效。")
    provider = PROVIDERS[selection.provider]
    return replace(
        settings,
        mode="openai_compatible",
        llm_base_url=provider.base_url,
        llm_model=selection.model_id or provider.default_model,
        llm_api_key=key,
    )


@app.post(
    "/analyze",
    response_model=AnalyzeResponse,
    summary="检索字幕并回答",
    description="在提交的字幕中查找证据，返回原文引用、时间范围和检索轨迹。",
)
def analyze(request: AnalyzeRequest = Body(openapi_examples=ANALYZE_EXAMPLES), api_key: ModelKey = None):
    active_settings = request_settings(request.model, api_key)
    try:
        return run_agent(request, active_settings)
    except GraphUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except LLMServiceError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
