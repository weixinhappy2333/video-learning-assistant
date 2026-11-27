import json
import unittest

from agent import NO_EVIDENCE_ANSWER, run_agent
from config import Settings
from models import AnalyzeRequest


SEGMENT = {
    "id": "s1",
    "start_seconds": 10,
    "end_seconds": 18,
    "text": "虚拟环境可以隔离不同项目使用的 Python 依赖。",
}
REQUEST = AnalyzeRequest(question="虚拟环境有什么作用？", segments=[SEGMENT])


def openai_settings(max_calls=3, api_key="test-secret"):
    return Settings(
        mode="openai_compatible",
        llm_base_url="https://model.example/v1",
        llm_api_key=api_key,
        llm_model="test-model",
        llm_timeout_seconds=5,
        agent_max_tool_calls=max_calls,
    )


def tool_call(query="虚拟环境", call_id="call-1", name="search_subtitles", arguments=None):
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(arguments or {"query": query}, ensure_ascii=False),
        },
    }


def final_message(answer="字幕明确说明虚拟环境可以隔离 Python 依赖。", quote=SEGMENT["text"], segment_id="s1"):
    return {
        "content": json.dumps({
            "answer": answer,
            "abstained": False,
            "citations": [{"segment_id": segment_id, "quote": quote}],
        }, ensure_ascii=False)
    }


class ScriptedClient:
    def __init__(self, messages):
        self.messages = list(messages)
        self.requests = []

    def chat_completion(self, messages, tools, tool_choice):
        self.requests.append({"messages": messages, "tools": tools, "tool_choice": tool_choice})
        return self.messages.pop(0)


class AgentToolFlowTests(unittest.TestCase):
    def test_model_can_retrieve_evidence_with_a_single_character(self):
        client = ScriptedClient([
            {"tool_calls": [tool_call(query="境")]},
            final_message(),
        ])
        result = run_agent(REQUEST, openai_settings(), client)

        self.assertFalse(result.abstained)
        self.assertEqual(result.trace.tool_calls[0].result_segment_ids, ["s1"])
        self.assertEqual(result.evidence[0].quote, SEGMENT["text"])

    def test_tool_returns_selected_context_even_when_generic_query_does_not_match(self):
        other = {**SEGMENT, "id": "s2", "text": "另外一段字幕"}
        request = AnalyzeRequest(question="解释这段", segments=[other, SEGMENT], focus_segment_id="s1")
        client = ScriptedClient([
            {"tool_calls": [tool_call(query="解释这段")]},
            final_message(),
        ])
        result = run_agent(request, openai_settings(), client)

        self.assertFalse(result.abstained)
        self.assertEqual(result.trace.tool_calls[0].result_segment_ids, ["s1"])
        self.assertEqual(result.evidence[0].quote, SEGMENT["text"])
        self.assertIn("第一条结果是选中片段", client.requests[0]["messages"][0]["content"])

    def test_model_selects_search_tool_then_returns_an_exact_citation(self):
        client = ScriptedClient([
            {"tool_calls": [tool_call()]},
            final_message(),
        ])
        result = run_agent(REQUEST, openai_settings(), client)

        self.assertTrue(result.llm_called)
        self.assertFalse(result.abstained)
        self.assertEqual(result.evidence[0].quote, SEGMENT["text"])
        self.assertEqual(result.trace.tool_call_count, 1)
        self.assertEqual(result.trace.tool_calls[0].result_segment_ids, ["s1"])
        self.assertEqual(client.requests[0]["tool_choice"], "auto")
        self.assertEqual(client.requests[0]["tools"][0]["function"]["name"], "search_subtitles")
        self.assertEqual(client.requests[1]["messages"][-1]["role"], "tool")

    def test_search_tool_call_budget_rejects_extra_tool_calls(self):
        client = ScriptedClient([
            {"tool_calls": [tool_call(call_id="call-1")]},
            {"tool_calls": [tool_call(call_id="call-2")]},
            final_message(),
        ])
        result = run_agent(REQUEST, openai_settings(max_calls=1), client)

        self.assertEqual(result.trace.max_tool_calls, 1)
        self.assertEqual(result.trace.tool_call_count, 1)
        self.assertEqual(result.trace.tool_call_attempt_count, 2)
        self.assertEqual([call.status for call in result.trace.tool_calls], ["completed", "budget_exceeded"])
        self.assertEqual([item["tool_choice"] for item in client.requests], ["auto", "none", "none"])
        self.assertEqual(client.requests[1]["tools"], [])
        self.assertEqual(client.requests[2]["tools"], [])

    def test_parallel_model_tool_calls_cannot_exceed_the_budget(self):
        client = ScriptedClient([
            {"tool_calls": [tool_call(call_id="one"), tool_call(call_id="two")]},
            final_message(),
        ])
        result = run_agent(REQUEST, openai_settings(max_calls=1), client)
        self.assertEqual(result.trace.tool_call_count, 1)
        self.assertEqual(result.trace.tool_call_attempt_count, 2)
        self.assertEqual(result.trace.tool_calls[1].status, "budget_exceeded")

    def test_multiple_searches_are_unioned_and_both_are_visible_in_trace(self):
        second = {
            "id": "s2",
            "start_seconds": 20,
            "end_seconds": 30,
            "text": "依赖隔离让两个项目可以安装不同的库版本。",
        }
        request = AnalyzeRequest(question="虚拟环境依赖隔离", segments=[SEGMENT, second])
        client = ScriptedClient([
            {"tool_calls": [tool_call(query="虚拟环境", call_id="one")]},
            {"tool_calls": [tool_call(query="依赖隔离", call_id="two")]},
            {"content": json.dumps({
                "answer": "字幕说明了依赖隔离。",
                "abstained": False,
                "citations": [{"segment_id": "s2", "quote": "两个项目可以安装不同的库版本"}],
            }, ensure_ascii=False)},
        ])
        result = run_agent(request, openai_settings(), client)
        self.assertEqual(result.trace.tool_call_count, 2)
        self.assertEqual(
            [call.result_segment_ids for call in result.trace.tool_calls],
            [["s1"], ["s2", "s1"]],
        )
        self.assertEqual(result.evidence[0].id, "s2")

    def test_invalid_tool_arguments_are_recorded_and_fail_closed(self):
        client = ScriptedClient([
            {"tool_calls": [{
                "id": "bad",
                "type": "function",
                "function": {"name": "search_subtitles", "arguments": "{"},
            }]},
            {"content": json.dumps({"answer": "编造答案", "abstained": False, "citations": []})},
        ])
        result = run_agent(REQUEST, openai_settings(), client)
        self.assertTrue(result.abstained)
        self.assertEqual(result.answer, NO_EVIDENCE_ANSWER)
        self.assertEqual(result.trace.tool_calls[0].status, "invalid_arguments")

    def test_unknown_tools_are_never_executed(self):
        client = ScriptedClient([
            {"tool_calls": [tool_call(name="search_the_web")]},
            {"content": json.dumps({"answer": "编造答案", "abstained": False, "citations": []})},
        ])
        result = run_agent(REQUEST, openai_settings(), client)
        self.assertTrue(result.abstained)
        self.assertEqual(result.trace.tool_calls[0].status, "unsupported_tool")

    def test_extra_tool_arguments_are_rejected(self):
        client = ScriptedClient([
            {"tool_calls": [tool_call(arguments={"query": "虚拟环境", "url": "https://example.com"})]},
            final_message(),
        ])
        result = run_agent(REQUEST, openai_settings(), client)
        self.assertTrue(result.abstained)
        self.assertEqual(result.trace.tool_calls[0].status, "invalid_arguments")

    def test_loop_stops_even_if_model_ignores_tool_budget(self):
        client = ScriptedClient([{"tool_calls": [tool_call()]}] * 3)
        result = run_agent(REQUEST, openai_settings(max_calls=1), client)
        self.assertTrue(result.abstained)
        self.assertEqual(result.trace.stop_reason, "agent_loop_limit")
        self.assertEqual(result.trace.tool_call_count, 1)
        self.assertEqual(len(client.requests), 3)


class CitationSafetyTests(unittest.TestCase):
    def test_cannot_cite_an_existing_but_unretrieved_segment(self):
        other = {**SEGMENT, "id": "s2", "text": "火星地表温度没有在此处说明。"}
        request = AnalyzeRequest(question=REQUEST.question, segments=[SEGMENT, other])
        client = ScriptedClient([
            {"tool_calls": [tool_call()]},
            final_message(segment_id="s2", quote=other["text"]),
        ])
        result = run_agent(request, openai_settings(), client)
        self.assertTrue(result.abstained)
        self.assertEqual(result.trace.stop_reason, "invalid_citation")

    def test_final_citations_cannot_exceed_requested_top_k(self):
        second = {**SEGMENT, "id": "s2"}
        request = AnalyzeRequest(question=REQUEST.question, segments=[SEGMENT, second], top_k=1)
        client = ScriptedClient([
            {"tool_calls": [tool_call()]},
            {"content": json.dumps({"answer": "隔离依赖。", "abstained": False, "citations": [
                {"segment_id": "s1", "quote": SEGMENT["text"]},
                {"segment_id": "s2", "quote": SEGMENT["text"]},
            ]})},
        ])
        result = run_agent(request, openai_settings(), client)
        self.assertTrue(result.abstained)
        self.assertLessEqual(len(result.evidence), 1)

    def test_unknown_segment_id_and_nonverbatim_quote_are_rejected(self):
        responses = (
            final_message(segment_id="fabricated-id"),
            final_message(quote="字幕没有写出的内容"),
        )
        for final in responses:
            with self.subTest(final=final):
                result = run_agent(REQUEST, openai_settings(), ScriptedClient([
                    {"tool_calls": [tool_call()]}, final,
                ]))
                self.assertTrue(result.abstained)
                self.assertEqual(result.answer, "模型回答或引用无法通过校验，因此未采纳该回答。")
                self.assertEqual(result.trace.stop_reason, "invalid_citation")

    def test_model_cannot_answer_when_search_returned_no_evidence(self):
        empty_request = AnalyzeRequest(question="火星地表温度是多少？", segments=[SEGMENT])
        client = ScriptedClient([
            {"tool_calls": [tool_call(query="火星地表温度")]},
            final_message(answer="火星地表温度是负六十摄氏度。"),
        ])
        result = run_agent(empty_request, openai_settings(), client)
        self.assertTrue(result.abstained)
        self.assertEqual(result.answer, NO_EVIDENCE_ANSWER)
        self.assertEqual(result.trace.stop_reason, "no_evidence")

    def test_model_abstention_is_preserved(self):
        client = ScriptedClient([
            {"tool_calls": [tool_call()]},
            {"content": json.dumps({"answer": "", "abstained": True, "citations": []})},
        ])
        result = run_agent(REQUEST, openai_settings(), client)
        self.assertTrue(result.abstained)
        self.assertEqual(result.answer, NO_EVIDENCE_ANSWER)
        self.assertEqual(result.trace.stop_reason, "model_abstained")

    def test_invalid_model_json_is_rejected(self):
        client = ScriptedClient([{"content": "not JSON"}])
        result = run_agent(REQUEST, openai_settings(), client)
        self.assertTrue(result.abstained)
        self.assertEqual(result.trace.stop_reason, "invalid_model_output")


if __name__ == "__main__":
    unittest.main()
