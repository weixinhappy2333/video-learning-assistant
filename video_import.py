import json
import math
import re
from html.parser import HTMLParser
from urllib.parse import SplitResult, parse_qs, urlencode, urljoin, urlsplit

import httpx

from models import MAX_SEGMENTS, CaptionCue, Segment, VideoImportResponse


TED_HOME = "https://www.ted.com"
BILI_API = "https://api.bilibili.com"
BILI_HOME = "https://www.bilibili.com"
BILI_HOSTS = {"bilibili.com", "www.bilibili.com", "m.bilibili.com"}
BILI_PATH = re.compile(r"/video/(BV[0-9A-Za-z]{10}|av[1-9][0-9]{0,17})/?")
BILI_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36",
    "Referer": BILI_HOME + "/",
    "Origin": BILI_HOME,
}
BILI_LOGIN_REQUIRED = "这个视频的字幕需要登录 B 站。请扫码后重试。"
MAX_DOWNLOAD_BYTES = 4 * 1024 * 1024
DOWNLOAD_TIMEOUT = httpx.Timeout(8.0, connect=4.0)
NO_TRACK = "这个视频没有可读取的公开字幕，请尝试另一种语言或另一个视频。"


class VideoImportError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class NoReadableSubtitles(VideoImportError):
    def __init__(self, message: str, source_url: str, *, status: int = 404):
        super().__init__(status, message)
        self.source_url = source_url


class TedPageData(HTMLParser):
    def __init__(self):
        super().__init__()
        self.reading = False
        self.document = []

    def handle_starttag(self, tag, attrs):
        if tag == "script" and dict(attrs).get("id") == "__NEXT_DATA__":
            self.reading = True

    def handle_endtag(self, tag):
        if tag == "script":
            self.reading = False

    def handle_data(self, data):
        if self.reading:
            self.document.append(data)


def _download(client: httpx.Client, url: str, *, step: str, params: dict | None = None,
              headers: dict | None = None) -> bytes:
    for attempt in (1, 2):
        try:
            with client.stream("GET", url, params=params, headers=headers, follow_redirects=False) as response:
                response.raise_for_status()
                data = bytearray()
                for chunk in response.iter_bytes():
                    if len(data) + len(chunk) > MAX_DOWNLOAD_BYTES:
                        raise VideoImportError(422, "视频字幕数据超出导入大小上限。")
                    data.extend(chunk)
                return bytes(data)
        except (httpx.ConnectTimeout, httpx.ReadTimeout) as exc:
            if attempt == 2:
                action = "连接" if isinstance(exc, httpx.ConnectTimeout) else "等待响应"
                raise VideoImportError(504, f"{step}时{action}超时，已重试一次。请检查网络或代理后重试。") from exc
        except httpx.ProxyError as exc:
            raise VideoImportError(502, f"{step}时代理连接失败。请检查本机代理设置。") from exc
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status == 404:
                raise VideoImportError(404, f"{step}失败。找不到该视频或字幕已不可用。") from exc
            if status in (401, 403, 412, 429):
                message = f"{step}失败。视频平台限制了字幕访问（HTTP {status}）。"
                raise VideoImportError(502, message) from exc
            raise VideoImportError(502, f"{step}失败。上游返回 HTTP {status}。") from exc
        except httpx.RequestError as exc:
            raise VideoImportError(502, f"{step}时网络请求失败。请检查网络或代理。") from exc


def _caption_data(cues: list[tuple[float, float, str]]) -> dict:
    if not cues:
        raise VideoImportError(404, NO_TRACK)
    chunks: list[Segment] = []
    raw: list[CaptionCue] = []
    for index, (start, end, text) in enumerate(cues, 1):
        previous = chunks[-1] if chunks else None
        if (previous and start - previous.end_seconds <= 2
                and end - previous.start_seconds <= 18 and len(previous.text) + 1 + len(text) <= 600):
            previous.end_seconds = max(previous.end_seconds, end)
            previous.text += " " + text
        else:
            chunks.append(Segment(id=f"segment-{len(chunks) + 1}", start_seconds=start, end_seconds=end, text=text))
        raw.append(CaptionCue(id=f"cue-{index}", segment_id=chunks[-1].id,
                              start_seconds=start, end_seconds=end, text=text))
    if len(chunks) > MAX_SEGMENTS:
        raise VideoImportError(422, "字幕片段过多，请改用较短的视频。")
    return {"segments": chunks, "cues": raw}


def _clean_cues(rows, *, start_key: str, text_key: str, scale: int):
    cues = []
    for row in rows:
        timestamp = float(row[start_key]) / scale
        text = " ".join(row[text_key].split())
        if not math.isfinite(timestamp) or not 0 <= timestamp < 86400 or len(text) > 1000:
            raise ValueError("Invalid caption timestamp or text length")
        if text:
            cues.append((timestamp, text, row))
    return sorted(cues, key=lambda cue: cue[0])


def _ted_page(client: httpx.Client, slug: str, language: str | None = None) -> dict:
    parser = TedPageData()
    data = _download(client, f"{TED_HOME}/talks/{slug}", step="读取 TED 视频页面",
                     params={"language": language} if language else None)
    parser.feed(data.decode("utf-8"))
    return json.loads("".join(parser.document))["props"]["pageProps"]


def _ted(client: httpx.Client, slug: str, language: str) -> VideoImportResponse:
    url = f"{TED_HOME}/talks/{slug}"
    languages = ["zh-cn", "en"] if language == "auto" else [language]
    for requested in languages:
        page = _ted_page(client, slug, requested)
        video = page["videoData"]
        original = video.get("internalLanguageCode") or ""
        if language == "auto" and re.fullmatch(r"[a-z]{2,3}(?:-[a-z]{2,8})?", original) and original not in languages:
            languages.append(original)
        translation = (page.get("transcriptData") or {}).get("translation") or {}
        actual = (translation.get("language") or {}).get("internalLanguageCode")
        if actual != requested or not translation.get("paragraphs"):
            continue
        rows = [cue for paragraph in translation["paragraphs"] for cue in paragraph["cues"]]
        transcript = _clean_cues(rows, start_key="time", text_key="text", scale=1000)
        if not transcript:
            continue
        cues = []
        for index, (start, text, _) in enumerate(transcript):
            next_start = transcript[index + 1][0] if index + 1 < len(transcript) else float(video["duration"])
            end = min(next_start, start + 8)
            cues.append((start, end if end > start else start + 0.001, text))
        return VideoImportResponse(
            platform="ted", title=video["title"], source_url=f"{url}?language={actual}",
            language=actual, **_caption_data(cues),
        )
    raise NoReadableSubtitles(NO_TRACK, url)


def bilibili_client() -> httpx.Client:
    return httpx.Client(timeout=DOWNLOAD_TIMEOUT, headers=BILI_HEADERS, trust_env=False)


def _bili_data(client: httpx.Client, path: str, *, step: str, session: str | None, **params) -> dict:
    headers = {"Cookie": f"SESSDATA={session}"} if session else None
    body = json.loads(_download(client, BILI_API + path, step=step, params=params, headers=headers))
    if body["code"] == -101:
        raise VideoImportError(401, BILI_LOGIN_REQUIRED)
    if body["code"] in (-400, -404, 62002, 62004):
        raise VideoImportError(404, "找不到该 B 站视频，或该视频不公开。")
    if body["code"] != 0:
        raise VideoImportError(502, f"{step}失败。B 站暂未提供该数据。")
    return body["data"]


def _bili_track_url(value: str) -> str:
    uri = urlsplit(f"https:{value}" if value.startswith("//") else value)
    host = uri.netloc.lower()
    if uri.scheme not in ("http", "https") or not re.fullmatch(r"[a-z0-9-]+\.hdslb\.com", host):
        raise VideoImportError(502, "B 站返回了未知的字幕文件地址。")
    return uri._replace(scheme="https", fragment="").geturl()


def _bili_part(client, video_id, part, session):
    ids = {"bvid": video_id} if video_id.startswith("BV") else {"aid": int(video_id[2:])}
    video = _bili_data(client, "/x/web-interface/view", step="读取 B 站视频信息", session=session, **ids)
    selected = next((page for page in video["pages"] if page["page"] == part), None)
    if selected is None:
        raise VideoImportError(404, "这个 B 站视频没有所选分 P。")
    return video, selected, ids


def _bilibili(client: httpx.Client, video_id: str, part: int, language: str, session: str | None) -> VideoImportResponse:
    video, selected, ids = _bili_part(client, video_id, part, session)
    query = f"?{urlencode({'p': part})}" if part != 1 else ""
    source_url = f"{BILI_HOME}/video/{video_id}{query}"
    player = _bili_data(client, "/x/player/wbi/v2", step="读取 B 站字幕列表",
                        session=session, cid=selected["cid"], **ids)
    tracks = (player.get("subtitle") or {}).get("subtitles") or []
    if len(video["pages"]) == 1:
        tracks = tracks + ((video.get("subtitle") or {}).get("list") or [])
    tracks = [(str(track.get("lan") or "").lower(), track.get("subtitle_url")) for track in tracks]
    languages = ("zh-cn", "en") if language == "auto" else (language,)
    if language == "auto":
        languages += tuple(dict.fromkeys(code.removeprefix("ai-") for code, _ in tracks if code))
    listed = False
    for requested in languages:
        codes = {requested, f"ai-{requested}"}
        if requested == "en":
            codes.update(("en-us", "ai-en-us"))
        matching = [(code, url) for code, url in tracks if code in codes]
        listed = listed or bool(matching)
        candidates = [(code, url) for code, url in matching if url]
        if candidates:
            track_language, track_url = min(candidates, key=lambda item: item[0].startswith("ai-"))
            break
    else:
        if session and player.get("login_mid") in (0, "0"):
            raise VideoImportError(401, "本工作台的 B 站登录已失效，请重新扫码。")
        if not session and player.get("need_login_subtitle"):
            if listed:
                raise VideoImportError(401, BILI_LOGIN_REQUIRED)
            raise NoReadableSubtitles(BILI_LOGIN_REQUIRED, source_url, status=401)
        if listed:
            raise VideoImportError(502, "B 站列出了所选语言的字幕，但未提供可下载的字幕文件。")
        if tracks:
            raise NoReadableSubtitles("当前分 P 没有所选语言的字幕。", source_url)
        raise NoReadableSubtitles("B 站未为当前分 P 返回字幕。", source_url)

    body = json.loads(_download(client, _bili_track_url(track_url), step="下载 B 站字幕文件"))
    rows = _clean_cues(body["body"], start_key="from", text_key="content", scale=1)
    cues = []
    for start, text, row in rows:
        end = float(row["to"])
        if not start < end <= 86400:
            raise ValueError("Invalid caption end time")
        cues.append((start, end, text))
    title = video["title"] if len(video["pages"]) == 1 else f'{video["title"]} · {selected["part"]}'
    if not cues:
        raise NoReadableSubtitles("B 站返回的字幕文件没有可用内容。", source_url)
    return VideoImportResponse(
        platform="bilibili", title=title, source_url=source_url,
        language=track_language, **_caption_data(cues),
    )


def _resolve_bili_link(client: httpx.Client, uri: SplitResult) -> SplitResult:
    for hop in range(4):
        if uri.scheme == "https" and uri.netloc.lower() in BILI_HOSTS and BILI_PATH.fullmatch(uri.path):
            return uri
        if hop == 3 or uri.scheme != "https" or uri.netloc.lower() != "b23.tv" or not re.fullmatch(r"/[A-Za-z0-9]+/?", uri.path):
            break
        try:
            with client.stream("GET", uri.geturl(), follow_redirects=False) as response:
                if not response.is_redirect or "location" not in response.headers:
                    break
                uri = urlsplit(urljoin(uri.geturl(), response.headers["location"]))
        except httpx.TimeoutException as exc:
            raise VideoImportError(504, "展开 B 站短链接时超时。请使用视频页完整链接重试。") from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise VideoImportError(502, "B 站短链接暂时无法访问。请使用视频页完整链接重试。") from exc
    raise VideoImportError(422, "短链接未指向可读取的 B 站视频，请使用视频页完整链接。")


def import_video(url: str, language: str, bili_session: str | None = None) -> VideoImportResponse:
    try:
        uri = urlsplit(url)
    except ValueError as exc:
        raise VideoImportError(422, "视频链接格式无效。") from exc
    if uri.scheme != "https":
        raise VideoImportError(422, "请输入 HTTPS 视频链接。")
    host = uri.netloc.lower()
    ted = re.fullmatch(r"/talks/([a-z0-9_]+)/?", uri.path) if host in ("ted.com", "www.ted.com") else None
    bili = host == "b23.tv" or (host in BILI_HOSTS and BILI_PATH.fullmatch(uri.path))
    if not ted and not bili:
        raise VideoImportError(422, "该页面类型不受支持，请使用 TED 演讲页或 B 站普通视频页。")
    try:
        if ted:
            with httpx.Client(timeout=DOWNLOAD_TIMEOUT) as client:
                return _ted(client, ted[1], language)
        with bilibili_client() as client:
            uri = _resolve_bili_link(client, uri)
            part = parse_qs(uri.query, keep_blank_values=True).get("p", ["1"])[0]
            if not re.fullmatch(r"[1-9][0-9]{0,3}", part):
                raise VideoImportError(422, "B 站分 P 参数无效。")
            return _bilibili(client, BILI_PATH.fullmatch(uri.path)[1], int(part), language, bili_session)
    except (ValueError, AttributeError, KeyError, TypeError) as exc:
        raise VideoImportError(502, "视频平台返回的字幕格式无法读取。") from exc
