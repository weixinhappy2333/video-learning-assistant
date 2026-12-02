import importlib.util
import json
import unittest
from dataclasses import replace

from agent import run_agent
from models import AnalyzeRequest, Segment
from test_agent import ScriptedClient, final_message, openai_settings


@unittest.skipUnless(importlib.util.find_spec("langgraph"), "optional LangGraph dependency")
class QAGraphTests(unittest.TestCase):
    def setUp(self):
        self.settings = replace(openai_settings(), qa_workflow="graph")
        self.segment = Segment(id="export", start_seconds=17.62, end_seconds=22.8,
                               text="在菜单中选择导出记录，然后保存文件。")

    def graph(self, question, judgments, *, focus=None, top_k=3):
        request = AnalyzeRequest(question=question, segments=[self.segment], focus_segment_id=focus, top_k=top_k)
        client = ScriptedClient(judgments)
        response = run_agent(request, self.settings, client)
        return response, [json.loads(call["messages"][-1]["content"]) for call in client.requests]

    @staticmethod
    def judge(sufficient, query=None):
        return {"content": json.dumps({"sufficient": sufficient, "query": query})}

    def answer(self, quote="选择导出记录"):
        return final_message(answer="选择导出记录。", segment_id=self.segment.id, quote=quote)

    def test_first_pass_can_use_selected_id_and_accept_verbatim_quote(self):
        response, inputs = self.graph("解释这段", [self.judge(True), self.answer()], focus="export", top_k=1)
        self.assertEqual(response.trace.workflow_steps, ["retrieve", "judge", "answer"])
        self.assertEqual(response.trace.tool_calls[0].retrieval, "selected")
        self.assertEqual(response.evidence[0].start_seconds, 17.62)
        self.assertEqual(response.evidence[0].quote, "选择导出记录")
        self.assertEqual(inputs[1]["segments"], [self.segment.model_dump()])

    def test_rewrite_and_retrieve_once(self):
        messages = [self.judge(False, "导出记录"), self.judge(True), self.answer()]
        response, inputs = self.graph("怎么带走结果？", messages)
        self.assertEqual(response.trace.workflow_steps, ["retrieve", "judge", "rewrite", "retrieve", "judge", "answer"])
        self.assertEqual([call.result_segment_ids for call in response.trace.tool_calls], [[], ["export"]])
        self.assertEqual(inputs[0]["segments"], [])
        self.assertEqual(inputs[1]["segments"], [self.segment.model_dump()])
        self.assertFalse(response.abstained)

    def test_second_miss_refuses_even_with_another_suggested_query(self):
        messages = [self.judge(False, "气压"), self.judge(False, "火星大气")]
        response, inputs = self.graph("火星地表温度？", messages)
        self.assertEqual(response.trace.workflow_steps[-3:], ["retrieve", "judge", "refuse"])
        self.assertEqual(response.trace.tool_call_count, 2)
        self.assertEqual(response.trace.stop_reason, "no_evidence")
        self.assertFalse(inputs[-1]["can_retry"])

    def test_semantically_similar_but_modified_quote_is_rejected(self):
        response, _ = self.graph("导出记录", [self.judge(True), self.answer("点选导出记录")])
        self.assertTrue(response.abstained)
        self.assertEqual(response.trace.stop_reason, "invalid_citation")

    def test_budget_one_refuses_without_retrieving_twice(self):
        self.settings = replace(self.settings, agent_max_tool_calls=1)
        response, _ = self.graph("火星地表温度？", [self.judge(False, "导出记录")])
        self.assertEqual(response.trace.workflow_steps, ["retrieve", "judge", "refuse"])
        self.assertEqual(response.trace.tool_call_count, 1)
