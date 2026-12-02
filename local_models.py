import logging
from pathlib import Path
from threading import Lock, Thread

from semantic_retrieval import MODEL_CACHE, MODEL_NAME, _local_model
from transcription import CACHE, load_whisper, model_source


logger = logging.getLogger(__name__)
MODELS = {
    "whisper": ("Whisper", "仍可导入现有字幕、搜索和问答。"),
    "bge": ("BGE", "问答仍可使用词法检索。"),
}


def verify_model(key):
    if key == "whisper":
        import av  # noqa: F401

        load_whisper(model_source())
    else:
        next(iter(_local_model().embed(["字幕检索"])))


def download_model(key):
    if key == "whisper":
        from faster_whisper.utils import download_model as download_whisper

        source = model_source()
        if not Path(source).is_dir():
            download_whisper(source, cache_dir=str(CACHE))
    else:
        from fastembed import TextEmbedding

        TextEmbedding(model_name=MODEL_NAME, cache_dir=str(MODEL_CACHE), threads=2)


def prepare_model(key, publish, *, download):
    name, fallback = MODELS[key]
    publish("checking", "正在检查本机缓存")
    try:
        verify_model(key)
    except Exception:
        if not download:
            publish("missing", f"{name} 不可用。{fallback}")
            return
        try:
            publish("downloading", "正在下载缺失的模型文件")
            download_model(key)
            publish("verifying", "正在验证模型")
            verify_model(key)
        except Exception as error:
            logger.warning("%s preparation failed (%s)", name, type(error).__name__)
            publish("failed", f"{name} 准备失败。{fallback} 请检查网络、磁盘或依赖后重试。")
            return
    publish("ready", "已就绪")


class LocalModels:
    def __init__(self):
        self.lock = Lock()
        self.busy = False
        self.models = {key: {"state": "pending", "detail": "等待检查"} for key in MODELS}

    def inspect(self, *, download=False):
        with self.lock:
            states = {"pending", "missing", "failed"} if download else {"pending"}
            targets = [key for key, model in self.models.items() if model["state"] in states]
            if targets and not self.busy:
                self.busy = True
                Thread(target=self._run, args=(targets, download), daemon=True, name="local-models").start()
            return {"busy": self.busy, "models": dict(self.models)}

    def _run(self, targets, download):
        try:
            for key in targets:
                def update(state, detail):
                    with self.lock:
                        self.models[key] = {"state": state, "detail": detail}

                prepare_model(key, update, download=download)
        finally:
            with self.lock:
                self.busy = False


if __name__ == "__main__":
    for key, (name, _) in MODELS.items():
        prepare_model(key, lambda state, detail: print(f"  {name} | {detail}", flush=True), download=True)
