import ipaddress
import re
import socket
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from urllib.parse import unquote, urljoin, urlsplit

import httpx

from transcription import MAX_DURATION_SECONDS, TranscriptionError, transcribe_recording
from video_import import (
    BILI_HEADERS, BILI_PATH, DOWNLOAD_TIMEOUT, _bili_data, _bili_part, _ted_page, bilibili_client,
)

MAX_MEDIA_BYTES = 120 * 1024 * 1024
MEDIA_MIME_TYPES = {"application/mp4", "application/octet-stream", "application/ogg"}
PLAYLIST_MIME_TYPES = {"application/vnd.apple.mpegurl", "application/x-mpegurl", "text/plain"}


def media_url(url: str) -> httpx.URL:
    try:
        parsed = httpx.URL(url)
        port = 443 if parsed.scheme == "https" else 80
        if (parsed.scheme not in {"http", "https"} or not parsed.host or parsed.userinfo
                or parsed.port not in {None, port} or "\\" in url
                or any(char.isspace() or ord(char) < 32 for char in url)):
            raise ValueError
        host = parsed.host.lower().rstrip(".")
        if "." not in host and ":" not in host or host.endswith((".localhost", ".local", ".internal")):
            raise ValueError
        try:
            literal = ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            if not _public(literal):
                raise ValueError
        return parsed.copy_with(fragment=None)
    except (ValueError, httpx.InvalidURL) as exc:
        raise TranscriptionError("请输入可公开访问的 HTTP(S) 音视频链接。") from exc


def _public(address):
    return (address.is_global and not address.is_multicast and not address.is_reserved
            and (address.version == 4 or address in ipaddress.ip_network("2000::/3")
                 and address.sixtofour is None and address.teredo is None))


def _addresses(url):
    try:
        records = socket.getaddrinfo(url.raw_host.decode("ascii"), url.port or (443 if url.scheme == "https" else 80),
                                     type=socket.SOCK_STREAM)
    except OSError as exc:
        raise TranscriptionError("无法解析音视频链接的域名。") from exc
    addresses = list(dict.fromkeys(ipaddress.ip_address(record[4][0]) for record in records))
    if not addresses or not all(_public(address) for address in addresses):
        raise TranscriptionError("音视频链接必须指向公网地址。")
    return sorted(addresses, key=lambda address: address.version)


@contextmanager
def _open_media(url, platform):
    addresses = _addresses(url)
    headers = {"Host": url.netloc.decode("ascii"), "Accept-Encoding": "identity"}
    if platform == "bilibili" and url.host.endswith(".bilivideo.com"):
        headers.update(BILI_HEADERS)
    for address in addresses[:4]:
        with httpx.Client(timeout=httpx.Timeout(10, connect=4), trust_env=False) as client:
            request = client.build_request("GET", url.copy_with(host=str(address)), headers=headers,
                                           extensions={"sni_hostname": url.raw_host.decode("ascii")})
            try:
                response = client.send(request, stream=True)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                continue
            try:
                yield response
            finally:
                response.close()
            return
    raise TranscriptionError("无法连接音视频来源，请检查链接和网络。")


def download_media(url: str, path: Path, *, platform: str, limit=MAX_MEDIA_BYTES,
                   deadline=None, playlist=False, append=False):
    deadline = deadline if deadline is not None else monotonic() + 90
    size_limit_error = "音视频文件超过 120 MB，无法获取音轨。" if not playlist else "TED 音轨清单超过大小限制。"
    try:
        for _ in range(5):
            if monotonic() >= deadline:
                raise TranscriptionError("下载音视频超时，请重试。")
            target = media_url(url)
            if platform == "ted" and not _ted_media_host(target.host):
                raise TranscriptionError("TED 返回了无法识别的音轨地址。")
            with _open_media(target, platform) as response:
                if response.is_redirect and response.headers.get("Location"):
                    url = urljoin(str(target), response.headers["Location"])
                    continue
                if response.status_code in (401, 403):
                    raise TranscriptionError(f"音视频来源需要登录、授权或更新链接（HTTP {response.status_code}）。")
                if not response.is_success:
                    raise TranscriptionError(f"读取音轨失败，音视频来源返回 HTTP {response.status_code}。")
                mime = response.headers.get("Content-Type", "").split(";", 1)[0].lower().strip()
                accepted = mime in PLAYLIST_MIME_TYPES if playlist else (
                    mime.startswith(("audio/", "video/")) or mime in MEDIA_MIME_TYPES
                )
                if mime and not accepted:
                    raise TranscriptionError("该链接没有返回音视频文件。请粘贴 B 站、TED 视频页或音视频直链。")
                length = response.headers.get("Content-Length", "")
                if length.isdecimal() and int(length) > limit:
                    raise TranscriptionError(size_limit_error)
                size = 0
                with path.open("ab" if append else "wb") as output:
                    for chunk in response.iter_bytes(chunk_size=65536):
                        size += len(chunk)
                        if size > limit:
                            raise TranscriptionError(size_limit_error)
                        if monotonic() > deadline:
                            raise TranscriptionError("下载音视频超时，请重试。")
                        output.write(chunk)
                if not size:
                    raise TranscriptionError("音视频链接返回了空文件。")
                return size
    except httpx.TimeoutException as exc:
        raise TranscriptionError("读取音视频来源超时，请重试。") from exc
    except httpx.HTTPError as exc:
        raise TranscriptionError("下载音视频时连接中断，请重试。") from exc
    raise TranscriptionError("音视频链接重定向次数过多。")


def _check_duration(value):
    if value and float(value) > MAX_DURATION_SECONDS:
        raise TranscriptionError("视频超过 10 分钟的链接转写上限。")


def _bili_audio(source_url):
    uri = urlsplit(source_url)
    identifier = BILI_PATH.fullmatch(uri.path)[1]
    part = int(httpx.URL(source_url).params.get("p", "1"))
    with bilibili_client() as client:
        video, selected, ids = _bili_part(client, identifier, part, None)
        _check_duration(selected.get("duration"))
        playback = _bili_data(client, "/x/player/playurl", step="读取 B 站公开音轨", session=None,
                              cid=selected["cid"], fnval=16, qn=16, **ids)
    dash = playback.get("dash") or {}
    audio = sorted(dash.get("audio") or [], key=lambda track: track.get("bandwidth") or 0)
    tracks = [url for track in audio for url in (
        track.get("baseUrl") or track.get("base_url"), *(track.get("backupUrl") or track.get("backup_url") or []),
    )]
    files = playback.get("durl") or []
    if len(files) == 1:
        tracks.append(files[0].get("url"))
    urls = [url for url in dict.fromkeys(tracks) if url and (urlsplit(url).hostname or "").endswith(".bilivideo.com")]
    if not urls:
        raise TranscriptionError("B 站未提供可读取的公开音轨，视频可能需要登录或播放权限。")
    title = video["title"] if len(video["pages"]) == 1 else f"{video['title']} · {selected.get('part', part)}"
    return title, urls[:3]


def _ted_media_host(host):
    return host == "hls.ted.com" or host.endswith(".tedcdn.com")


def _ted_audio(source_url):
    slug = urlsplit(source_url).path.rstrip("/").rsplit("/", 1)[1]
    with httpx.Client(timeout=DOWNLOAD_TIMEOUT) as client:
        video = _ted_page(client, slug)["videoData"]
    _check_duration(video.get("duration"))
    resources = (video.get("videoPlayerData") or {}).get("resources") or {}
    tracks = sorted(resources.get("h264") or [], key=lambda track: track.get("bitrate", 0))
    urls = [track["file"] for track in tracks if track.get("file")
            and _ted_media_host(urlsplit(track["file"]).hostname or "")]
    stream = (resources.get("hls") or {}).get("stream") or video.get("hlsUrl")
    return video["title"], urls[:2], stream


def _download_ted_audio(stream, media):
    # TED exposes an audio-only rendition alongside its video renditions.
    scratch = media.with_name("audio.m3u8")
    deadline = monotonic() + 90

    def playlist(url):
        download_media(url, scratch, platform="ted", limit=256 * 1024, deadline=deadline, playlist=True)
        return scratch.read_text(encoding="utf-8-sig", errors="replace").splitlines()

    master = playlist(stream)
    audio = [line for line in master if line.startswith("#EXT-X-MEDIA:TYPE=AUDIO,")]
    for line in sorted(audio, key=lambda value: 'NAME="low"' not in value):
        match = re.search(r'\bURI="([^"]+)"', line)
        if match:
            rendition = httpx.URL(urljoin(stream, match[1]))
            # TED's optional player intro is separate from the talk timeline.
            rendition = rendition.copy_remove_param("intro_master_id")
            break
    else:
        raise TranscriptionError("TED 的播放清单没有可读取的独立音轨。")
    tracks = playlist(str(rendition))
    segments = [urljoin(str(rendition), line) for line in tracks if line and not line.startswith("#")]
    if (not 0 < len(segments) <= 160 or "#EXT-X-ENDLIST" not in tracks
            or any(line.startswith(("#EXT-X-KEY", "#EXT-X-MAP", "#EXT-X-BYTERANGE", "#EXT-X-DISCONTINUITY")) for line in tracks)
            or any(not urlsplit(url).path.endswith(".ts") for url in segments)):
        raise TranscriptionError("TED 的独立音轨格式暂不支持。")
    size = 0
    for index, url in enumerate(segments):
        size += download_media(url, media, platform="ted", deadline=deadline,
                               limit=MAX_MEDIA_BYTES - size, append=index > 0)


def process_link(source_url: str, platform: str, language: str, directory: Path):
    stream = None
    if platform == "bilibili":
        title, urls = _bili_audio(source_url)
    elif platform == "ted":
        title, urls, stream = _ted_audio(source_url)
    else:
        parsed = media_url(source_url)
        title = unquote(parsed.path.rsplit("/", 1)[-1])[:160] or parsed.host
        urls = [source_url]
    with TemporaryDirectory(dir=directory) as temporary:
        media = Path(temporary) / "source.media"
        last_error = None
        for url in urls:
            try:
                download_media(url, media, platform=platform)
                break
            except TranscriptionError as exc:
                last_error = exc
        else:
            if stream:
                _download_ted_audio(stream, media)
            elif last_error:
                raise last_error
            else:
                raise TranscriptionError("TED 未提供可读取的媒体文件或独立音轨。")
        return transcribe_recording(media, "", title, source_url=source_url, platform=platform,
                                    caption_language=language)
