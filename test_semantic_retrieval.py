import unittest
from unittest.mock import patch

from agent import run_agent, search_subtitles
from config import load_settings
from models import AnalyzeRequest, Segment
from semantic_retrieval import HybridRetriever


SEGMENTS = [
    Segment(id="study", start_seconds=0, end_seconds=2, text="复习有助于记住知识。"),
    Segment(id="audio", start_seconds=2, end_seconds=4, text="音量过大时请调低。"),
    Segment(id="focus", start_seconds=4, end_seconds=6, text="这段是用户选中的上下文。"),
]
HYBRID = load_settings({"SUBTITLE_RETRIEVAL": "hybrid"})


class HybridRetrievalTests(unittest.TestCase):
    def test_rrf_prioritizes_a_candidate_found_by_both_rankings(self):
        lexical = lambda *_: [SEGMENTS[0], SEGMENTS[1]]
        retriever = HybridRetriever(SEGMENTS, lexical)
        with patch.object(retriever, "_dense", return_value=[SEGMENTS[2], SEGMENTS[1]]):
            result = retriever.search("测试排名", SEGMENTS, 2)
        self.assertEqual([segment.id for segment in result], ["audio", "study"])
        self.assertEqual(retriever.strategy, "hybrid")

    def test_missing_dependency_or_cache_falls_back_and_records_the_method(self):
        request = AnalyzeRequest(question="复习", segments=SEGMENTS)
        for error in (ModuleNotFoundError("fastembed"), FileNotFoundError("model cache")):
            with self.subTest(error=type(error)), patch("semantic_retrieval._local_model", side_effect=error):
                with self.assertLogs("semantic_retrieval", level="WARNING"):
                    result = run_agent(request, HYBRID)
                self.assertFalse(result.llm_called)
                self.assertEqual(result.trace.tool_calls[0].retrieval, "lexical_fallback")
                self.assertEqual([item.id for item in result.evidence], ["study"])

    def test_selected_segment_is_first_and_excluded_from_other_candidates(self):
        request = AnalyzeRequest(question="解释这段", segments=SEGMENTS, focus_segment_id="focus", top_k=2)
        with patch.object(HybridRetriever, "_dense", return_value=[SEGMENTS[1]]) as dense:
            result = run_agent(request, HYBRID)
        dense.assert_called_once_with("解释这段", SEGMENTS[:2], 3)
        self.assertEqual(result.trace.tool_calls[0].result_segment_ids, ["focus", "audio"])
        self.assertEqual(result.trace.tool_calls[0].retrieval, "hybrid")

    def test_selected_only_and_single_character_do_not_load_embeddings(self):
        selected = AnalyzeRequest(question="解释这段", segments=SEGMENTS, focus_segment_id="focus", top_k=1)
        literal = AnalyzeRequest(question="音", segments=SEGMENTS)
        with patch("semantic_retrieval._local_model") as model:
            for request, method, expected in ((selected, "selected", "focus"), (literal, "lexical", "audio")):
                result = run_agent(request, HYBRID)
                self.assertEqual(result.trace.tool_calls[0].retrieval, method)
                self.assertEqual(result.trace.tool_calls[0].result_segment_ids, [expected])
        model.assert_not_called()

    def test_unknown_retrieval_mode_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "SUBTITLE_RETRIEVAL"):
            load_settings({"SUBTITLE_RETRIEVAL": "vector"})
