from functools import lru_cache
from pathlib import Path
import os

from models import VideoImportResponse
from video_import import _caption_data

CACHE = Path(__file__).with_name(".venv") / "whisper-models"
MAX_DURATION_SECONDS = 600


class TranscriptionError(ValueError):
    pass


def model_source() -> str:
    return os.environ.get("ASR_MODEL", "small")


@lru_cache(maxsize=1)
def load_whisper(source: str):
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:
        raise TranscriptionError("请先安装 requirements-asr.txt 中的转写依赖。") from exc
    try:
        return WhisperModel(source, device="cpu", compute_type="int8", cpu_threads=4,
                            download_root=str(CACHE), local_files_only=True)
    except Exception as exc:
        raise TranscriptionError("无法加载转写模型。请先运行 python transcription.py 后重试。") from exc


def _embedded_cues(media, language):
    supported = {"mov_text", "webvtt", "subrip", "ass", "ssa", "text"}
    chinese = {"chi", "zho", "zh", "zh-cn"}
    english = {"eng", "en", "en-us"}
    preferred = {"zh-cn": (chinese,), "en": (english,), "auto": (chinese, english)}[language]
    tracks = [track for track in media.streams.subtitles if track.codec_context.name in supported]
    ranks = {code: rank for rank, codes in enumerate(preferred) for code in codes}
    tracks.sort(key=lambda track: ranks.get(track.metadata.get("language", "").lower(), len(preferred)))
    captions = {track.index: [] for track in tracks}
    origin = (media.start_time or 0) / 1_000_000
    for packet in media.demux(*tracks) if tracks else ():
        if packet.pts is None or not packet.duration or packet.time_base is None:
            continue
        decoded = packet.stream.codec_context.decode2(packet)
        if decoded is None:
            continue
        parts = [getattr(rect, "text", b"") or getattr(rect, "dialogue", b"") for rect in decoded]
        text = b" ".join(part for part in parts if part).decode("utf-8", errors="replace")
        text = " ".join(text.replace("\\N", " ").split())[:1000]
        start = max(0.0, float(packet.pts * packet.time_base) - origin)
        end = float((packet.pts + packet.duration) * packet.time_base) - origin
        if text and start < end <= 86400:
            captions[packet.stream.index].append((start, end, text))
    for track in tracks:
        if captions[track.index]:
            return sorted(captions[track.index]), track.metadata.get("language", "und")
    return [], "und"


def transcribe_recording(path: Path, job_id: str, title: str, *, source_url: str | None = None,
                         platform="recording", caption_language="auto") -> VideoImportResponse:
    try:
        import av
    except ImportError as exc:
        raise TranscriptionError("请先安装 requirements-asr.txt 中的转写依赖。") from exc
    linked = source_url is not None
    source_url = source_url or f"/recordings/{job_id}/media"
    try:
        with path.open("rb") as raw, av.open(raw, options={
            "format_whitelist": "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,mp3,wav,ogg,flac,aac,mpegts",
            "protocol_whitelist": "",
        }) as media:
            if platform == "media":
                cues, language = _embedded_cues(media, caption_language)
                if cues:
                    return VideoImportResponse(platform=platform, title=title, source_url=source_url,
                                               language=language, **_caption_data(cues))
            if not media.streams.audio or (not linked and not media.streams.video):
                raise TranscriptionError("这个文件没有可转写的音轨。" if linked else "录屏必须包含视频和可转写的音轨。")
            if not media.duration or media.duration > MAX_DURATION_SECONDS * av.time_base:
                raise TranscriptionError("无法确认媒体时长，或媒体超过 10 分钟。")
            duration = media.duration / av.time_base
            # Whisper decodes from the first audio sample, which can start after the video.
            audio = media.streams.audio[0]
            audio_start = (audio.start_time or 0) * audio.time_base if audio.time_base else 0
            media_start = (media.start_time or 0) / av.time_base
            offset = max(0.0, float(audio_start) - media_start)
    except av.FFmpegError as exc:
        message = "无法解码链接中的媒体文件或字幕。请使用常见格式的音视频直链。" if linked else "视频无法解码，请重新导出 MP4 或 WebM 后上传。"
        raise TranscriptionError(message) from exc

    model = load_whisper(model_source())
    try:
        cues = []
        with path.open("rb") as raw:
            utterances, info = model.transcribe(raw, language=None if linked else "zh", beam_size=5, vad_filter=True,
                                               word_timestamps=True, condition_on_previous_text=False)
            for item in utterances:
                text = " ".join(item.text.split())
                start = round(item.start + offset, 3)
                end = round(min(duration, item.end + offset), 3)
                if text and end > start:
                    cues.append((start, end, text))
    except av.FFmpegError as exc:
        raise TranscriptionError("媒体中的音轨无法解码。") from exc
    if not cues:
        raise TranscriptionError("音轨中未识别到可转写的语音。")
    return VideoImportResponse(platform=platform, title=title, source_url=source_url, transcript_source="asr",
                               language=info.language, **_caption_data(cues))


if __name__ == "__main__":
    from faster_whisper.utils import download_model

    source = model_source()
    if not Path(source).is_dir():
        download_model(source, cache_dir=str(CACHE))
    load_whisper(source)
    print(f"Whisper ready: {source}")
