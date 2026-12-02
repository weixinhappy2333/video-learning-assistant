import hashlib
import logging
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path, PureWindowsPath
from threading import Event, Thread
from typing import BinaryIO
from uuid import uuid4

from models import RecordingJob, VideoImportResponse
from transcription import TranscriptionError
from video_import import VideoImportError

logger = logging.getLogger(__name__)
MAX_BYTES = 50 * 1024 * 1024
MEDIA_TYPES = {".mp4": "video/mp4", ".webm": "video/webm"}


class UploadError(ValueError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class RecordingJobs:
    def __init__(self, root: Path, transcribe):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.transcribe = transcribe
        self.wake = Event()
        self.stopping = Event()
        with closing(self._connect()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY, sha256 TEXT UNIQUE NOT NULL, filename TEXT NOT NULL,
                suffix TEXT NOT NULL, status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                result TEXT, error TEXT
            )""")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(jobs)")}
            for column in ("link_url", "link_platform", "link_language"):
                if column not in columns:
                    db.execute(f"ALTER TABLE jobs ADD COLUMN {column} TEXT")
            db.execute("UPDATE jobs SET status = 'queued' WHERE status = 'processing'")
        self.worker = Thread(target=self._work, name="recording-transcription", daemon=True)
        self.worker.start()

    def _connect(self):
        db = sqlite3.connect(self.root / "recordings.sqlite3", timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def close(self):
        self.stopping.set()
        self.wake.set()
        self.worker.join()

    @staticmethod
    def _view(row, *, reused=False) -> RecordingJob:
        return RecordingJob(id=row["id"], status=row["status"], attempts=row["attempts"],
                            reused=reused, input_type="link" if row["link_url"] else "upload", error=row["error"], result=(
                                VideoImportResponse.model_validate_json(row["result"]) if row["result"] else None
                            ))

    def submit(self, file: BinaryIO, filename: str) -> RecordingJob:
        name = PureWindowsPath(filename).name
        suffix = Path(name).suffix.lower()
        if suffix not in MEDIA_TYPES:
            raise UploadError(415, "请选择 MP4 或 WebM 录屏文件。")
        checksum = hashlib.sha256()
        size = 0
        staged = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.root, delete=False) as output:
                staged = Path(output.name)
                while chunk := file.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise UploadError(413, "录屏文件不能超过 50 MB。")
                    checksum.update(chunk)
                    output.write(chunk)
            if not size:
                raise UploadError(422, "录屏文件为空。")
            with closing(self._connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                sha256 = checksum.hexdigest()
                existing = db.execute("SELECT * FROM jobs WHERE sha256 = ?", (sha256,)).fetchone()
                if existing:
                    return self._view(existing, reused=existing["status"] == "succeeded")
                job_id = uuid4().hex
                db.execute("INSERT INTO jobs (id, sha256, filename, suffix, status) VALUES (?, ?, ?, ?, 'queued')",
                           (job_id, sha256, name[:160], suffix))
                staged.replace(self.root / f"{job_id}{suffix}")
            self.wake.set()
            return RecordingJob(id=job_id, status="queued", attempts=0)
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)

    def submit_link(self, url: str, platform: str, language: str) -> RecordingJob:
        key = "link:" + hashlib.sha256(f"{platform}\n{language}\n{url}".encode()).hexdigest()
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT * FROM jobs WHERE sha256 = ?", (key,)).fetchone()
            if existing:
                return self._view(existing, reused=existing["status"] == "succeeded")
            job_id = uuid4().hex
            db.execute("""INSERT INTO jobs (id, sha256, filename, suffix, status, link_url, link_platform, link_language)
                       VALUES (?, ?, '', '', 'queued', ?, ?, ?)""", (job_id, key, url, platform, language))
        self.wake.set()
        return RecordingJob(id=job_id, status="queued", attempts=0, input_type="link")

    def get(self, job_id: str) -> RecordingJob | None:
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._view(row) if row else None

    def media(self, job_id: str) -> tuple[Path, str] | None:
        with closing(self._connect()) as db:
            row = db.execute("SELECT suffix FROM jobs WHERE id = ? AND status = 'succeeded' AND link_url IS NULL",
                             (job_id,)).fetchone()
        if row:
            suffix = row["suffix"]
            path = self.root / f"{job_id}{suffix}"
            if path.is_file():
                return path, MEDIA_TYPES[suffix]
        return None

    def retry(self, job_id: str) -> bool:
        with closing(self._connect()) as db, db:
            changed = db.execute("UPDATE jobs SET status = 'queued', error = NULL WHERE id = ? AND status = 'failed'",
                                 (job_id,)).rowcount
        if changed:
            self.wake.set()
        return bool(changed)

    def _claim(self):
        with closing(self._connect()) as db, db:
            return db.execute("""UPDATE jobs SET status = 'processing', attempts = attempts + 1
                WHERE id = (SELECT id FROM jobs WHERE status = 'queued' ORDER BY rowid LIMIT 1)
                RETURNING id, filename, suffix, link_url, link_platform, link_language""").fetchone()

    def _work(self):
        while not self.stopping.is_set():
            self.wake.clear()
            row = self._claim()
            if row is None:
                if not self.stopping.is_set():
                    self.wake.wait()
                continue
            job_id = row["id"]
            result = error = None
            try:
                if row["link_url"]:
                    from linked_media import process_link

                    video = process_link(row["link_url"], row["link_platform"], row["link_language"], self.root)
                else:
                    video = self.transcribe(self.root / f"{job_id}{row['suffix']}", job_id, row["filename"])
                result = video.model_dump_json()
            except (TranscriptionError, VideoImportError) as exc:
                error = str(exc)
            except Exception:
                logger.exception("Transcription failed for %s", job_id)
                error = "处理音视频时发生错误，请查看服务日志后重试。"
            with closing(self._connect()) as db, db:
                db.execute("UPDATE jobs SET status = ?, result = ?, error = ? WHERE id = ?",
                           ("succeeded" if result else "failed", result, error, job_id))
