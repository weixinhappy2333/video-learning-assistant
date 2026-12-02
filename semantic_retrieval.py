"""Optional local semantic ranking for the current video."""

import logging
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from models import RetrievalMethod, Segment

if TYPE_CHECKING:
    from collections.abc import Callable

MODEL_NAME = "BAAI/bge-small-zh-v1.5"
MODEL_CACHE = Path(__file__).with_name(".venv") / "subtitle-embeddings"
MIN_SIMILARITY = 0.56
RRF_CONSTANT = 60
logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _local_model():
    from fastembed import TextEmbedding

    return TextEmbedding(
        model_name=MODEL_NAME,
        cache_dir=str(MODEL_CACHE),
        threads=2,
        local_files_only=True,
    )


class HybridRetriever:
    def __init__(
        self, segments: list[Segment], lexical_search: "Callable[[str, list[Segment], int], list[Segment]]",
        *, min_similarity: float = MIN_SIMILARITY,
    ):
        self.segments = segments
        self.lexical_search = lexical_search
        self.min_similarity = min_similarity
        self.strategy: RetrievalMethod = "hybrid"
        self.vectors = None

    def search(self, query: str, segments: list[Segment], top_k: int) -> list[Segment]:
        if not segments:
            return []
        # A literal single-character lookup has a clear meaning and stays lexical.
        if self.strategy == "lexical_fallback" or len(query.strip()) == 1:
            return self.lexical_search(query, segments, top_k)
        lexical = self.lexical_search(query, segments, min(len(segments), top_k * 3))
        try:
            dense = self._dense(query, segments, top_k * 3)
        except Exception as exc:
            # The optional dependency or cached model may be unavailable on another machine.
            logger.warning("Local semantic retrieval unavailable (%s); using lexical ranking", type(exc).__name__)
            self.strategy = "lexical_fallback"
            return lexical[:top_k]

        scores: dict[str, float] = {}
        by_id: dict[str, Segment] = {}
        for ranking in (lexical, dense):
            for rank, segment in enumerate(ranking, start=1):
                scores[segment.id] = scores.get(segment.id, 0.0) + 1.0 / (RRF_CONSTANT + rank)
                by_id[segment.id] = segment
        ranked = sorted(by_id.values(), key=lambda item: (-scores[item.id], item.start_seconds, item.id))
        return ranked[:top_k]

    def _dense(self, query: str, eligible: list[Segment], limit: int) -> list[Segment]:
        model = _local_model()
        if self.vectors is None:
            vectors = model.embed([segment.text for segment in self.segments])
            self.vectors = dict(zip((segment.id for segment in self.segments), vectors, strict=True))
        query_vector = next(iter(model.query_embed(query)))
        matches = []
        for segment in eligible:
            # FastEmbed's BGE vectors are normalized, so dot product is cosine similarity.
            similarity = float(self.vectors[segment.id] @ query_vector)
            if similarity >= self.min_similarity:
                matches.append((similarity, segment))
        matches.sort(key=lambda item: (-item[0], item[1].start_seconds, item[1].id))
        return [segment for _, segment in matches[:limit]]


if __name__ == "__main__":
    from fastembed import TextEmbedding

    model = TextEmbedding(model_name=MODEL_NAME, cache_dir=str(MODEL_CACHE), threads=2)
    next(iter(model.embed(["字幕检索模型初始化"])))
    print(f"Cached {MODEL_NAME} at {MODEL_CACHE}")
