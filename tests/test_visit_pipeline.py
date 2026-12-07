"""Real registered Visit and Agent message loop; only external replies are scripted."""
from contextlib import ExitStack, redirect_stdout
from copy import deepcopy
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from offline_test_support import blocked_network
with blocked_network():
    import tool_visit
    import react_agent


class VisitPipelineTests(unittest.TestCase):
    def test_real_visit_result_reaches_next_main_model_message(self):
        with blocked_network(), TemporaryDirectory() as directory, ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, {"VISIT_ARTIFACT_DIR": directory}))
            stack.enter_context(redirect_stdout(io.StringIO()))
            agent = object.__new__(react_agent.MultiTurnReactAgent)
            agent.tool_protocol = "legacy"  # Archived XML protocol fixtures.
            agent.system_message = "Offline system"
            agent.function_map = {}
            agent._init_tool("visit")
            visit = agent.function_map["visit"]
            source = "A synthetic source.\n\nThe sample has seven parts."
            stack.enter_context(patch.object(visit, "jina_readpage", return_value=source))
            stack.enter_context(patch.object(visit, "call_server", return_value=json.dumps({
                "evidence": [{"quote": "The sample has seven parts."}], "summary": "Seven parts."
            })))
            replies = iter([
                '<tool_call>{"name":"visit","arguments":{"url":"https://example.invalid/page","goal":"Find the number of parts"}}</tool_call>',
                '<verify>Checked fixture.</verify><answer>seven</answer>',
            ])
            inputs = []
            def main_reply(messages, **kwargs):
                inputs.append(deepcopy(messages))
                raw = next(replies)
                if "<answer>" in raw:
                    wrapped = messages[-1]["content"]
                    page = json.loads(wrapped.split("<tool_response>\n")[1].split("\n</tool_response>")[0])
                    evidence = page["evidence"][0]
                    value = {"answer": "seven", "abstain": False, "citations": [
                        {"evidence_id": evidence["evidence_id"], "quote": evidence["quote"]}]}
                    return '<verify>Checked fixture.</verify><answer>' + json.dumps(value) + '</answer>'
                return raw
            stack.enter_context(patch.object(agent, "call_server", side_effect=main_reply))
            stack.enter_context(patch.object(agent, "decompose_question", return_value=""))
            stack.enter_context(patch.object(agent, "count_tokens", return_value=1))
            result = agent._run({"item": {"question": "How many parts?", "answer": ""}, "rollout_id": 1}, "offline", "Question: ")
            self.assertEqual(json.loads(result["prediction"])["answer"], "seven")
            self.assertTrue(result["final_answer_validation"]["passed"])
            wrapped = inputs[1][-1]["content"]
            payload = json.loads(wrapped.split("<tool_response>\n", 1)[1].split("\n</tool_response>", 1)[0])
            self.assertEqual(payload["status"], "complete")
            self.assertNotIn("requests", payload)
            self.assertNotIn("chunks", payload)
            self.assertNotIn("A synthetic source.", wrapped)
            evidence = payload["evidence"][0]
            self.assertEqual(source[evidence["start"]:evidence["end"]], evidence["quote"])
            self.assertEqual(Path(payload["snapshot_path"]).read_text(encoding="utf-8"), source)

    def test_fetch_failure_never_calls_extractor(self):
        with blocked_network():
            visit = tool_visit.Visit()
            with patch.object(visit, "jina_readpage", return_value="[visit] Failed to read page."), patch.object(visit, "call_server") as call:
                result = json.loads(visit.call({"url": "https://example.invalid/page", "goal": "Find fact"}))
            self.assertEqual(result["status"], "fetch_failed")
            call.assert_not_called()

    def test_multiple_pages_keep_request_order_and_separate_artifacts(self):
        with blocked_network(), TemporaryDirectory() as directory, patch.dict(os.environ, {"VISIT_ARTIFACT_DIR": directory}):
            visit = tool_visit.Visit()
            def extract(messages):
                content = json.loads(messages[1]["content"])["webpage_content"]
                return json.dumps({"evidence": [{"quote": content}], "summary": "Fixture."})
            urls = ["https://example.invalid/one", "https://example.invalid/two"]
            with patch.object(visit, "jina_readpage", side_effect=lambda url: url), patch.object(visit, "call_server", side_effect=extract):
                result = json.loads(visit.call(json.dumps({"url": urls, "goal": "Get URLs"})))
            self.assertEqual([p["url"] for p in result["pages"]], urls)
            self.assertNotEqual(result["pages"][0]["snapshot_path"], result["pages"][1]["snapshot_path"])
            self.assertEqual(result["budget_scope"], "per_page")


if __name__ == "__main__":
    unittest.main()
