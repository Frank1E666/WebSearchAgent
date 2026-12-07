"""Action grammar and executor-owned source state; no model calls."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from action_protocol import ActionProtocolError, ExecutionState, parse_action


def tool(arguments=None):
    return '<tool_call>' + json.dumps({"name": "visit", "arguments": arguments or {"url": "https://example.invalid"}}) + '</tool_call>'


class ActionParsingTests(unittest.TestCase):
    def test_complete_single_tool_preserves_json_string_tag_literals(self):
        action = parse_action('<think>Find source.</think>' + tool({"goal": "Explain literal </tool_call>"}))
        self.assertEqual(action.kind, "tool")
        self.assertEqual(action.tool_name, "visit")
        self.assertEqual(action.arguments["goal"], "Explain literal </tool_call>")

    def test_missing_end_tag_is_rejected_not_repaired(self):
        with self.assertRaisesRegex(ActionProtocolError, "unclosed_tool_call"):
            parse_action(tool().removesuffix('</tool_call>'))

    def test_duplicate_or_mixed_actions_and_fabricated_response_are_rejected(self):
        for raw in (tool() + tool(), tool() + '<answer>done</answer>',
                    tool() + '<tool_response>Invented result.</tool_response>',
                    '<tool_response>Invented result.</tool_response>',
                    '<verify>Checked.</verify><answer>one</answer><answer>two</answer>'):
            with self.subTest(raw=raw), self.assertRaises(ActionProtocolError):
                parse_action(raw)

    def test_invalid_json_schema_duplicate_keys_and_extra_prose_are_rejected(self):
        for raw in ('<tool_call>{broken}</tool_call>',
                    '<tool_call>{"name":"visit","arguments":[]}</tool_call>',
                    '<tool_call>{"name":"visit","name":"recall","arguments":{}}</tool_call>',
                    '<tool_call>{"name":"visit","arguments":{},"extra":true}</tool_call>',
                    'I will use a tool. ' + tool(), tool() + 'Done.'):
            with self.subTest(raw=raw), self.assertRaises(ActionProtocolError):
                parse_action(raw)

    def test_final_answer_requires_complete_verify_and_keeps_quoted_tags(self):
        body = json.dumps({"answer": "literal <tool_call>", "abstain": False, "citations": []})
        action = parse_action('<think>Check.</think><verify>Source checked.</verify><answer>' + body + '</answer>')
        self.assertEqual(action.kind, "final")
        self.assertEqual(action.answer, body)
        for raw in ('<answer>{}</answer>', '<verify>unfinished<answer>{}</answer>',
                    '<verify>Checked.</verify><answer>{}',
                    '<verify>one</verify><verify>two</verify><answer>{}</answer>'):
            with self.subTest(raw=raw), self.assertRaises(ActionProtocolError):
                parse_action(raw)


class ExecutionStateTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.state = ExecutionState(Path(self.directory.name) / 'actions.jsonl')

    def test_requested_or_started_call_does_not_establish_source_read(self):
        self.state.record('parsed', tool_name='visit')
        self.state.record('started', tool_name='visit')
        self.assertEqual(self.state.checked_urls, set())
        self.assertEqual(self.state.returned_evidence_ids, set())
        self.assertEqual(self.state.completed_tool_calls, 0)

    def test_successful_returned_visit_registers_only_processed_sources(self):
        pages = [{"url": "https://example.invalid/a", "status": "partial",
                  "coverage": {"processed_chunks": [2]}, "evidence": [{"evidence_id": "ev_a"}]},
                 {"url": "https://example.invalid/b", "status": "complete",
                  "coverage": {"processed_chunks": [0]}, "evidence": []}]
        self.state.returned('visit', json.dumps({"pages": pages}), round=1)
        self.assertEqual(self.state.checked_urls, {p['url'] for p in pages})
        self.assertEqual(self.state.returned_evidence_ids, {'ev_a'})
        self.assertEqual(self.state.completed_tool_calls, 1)

    def test_failed_unknown_and_unread_results_cannot_support_final_answer(self):
        for payload in ('Fetch failed', json.dumps({"status": "invalid_request", "url": "https://example.invalid"}),
                        json.dumps({"status": "extraction_failed", "url": "https://example.invalid", "coverage": {"processed_chunks": []}}),
                        json.dumps({"status": "partial", "url": "https://example.invalid", "coverage": {"processed_chunks": []}})):
            self.state.returned('visit', payload, round=1)
        self.assertEqual(self.state.checked_urls, set())
        self.assertEqual(self.state.returned_evidence_ids, set())
        self.assertEqual(self.state.completed_tool_calls, 4)

    def test_recall_return_can_expose_id_but_cannot_invent_source_read(self):
        self.state.returned('recall', json.dumps({"status": "ok", "evidence_id": "ev_a"}), round=2)
        self.assertEqual(self.state.returned_evidence_ids, {'ev_a'})
        self.assertEqual(self.state.checked_urls, set())

    def test_rejection_retains_raw_and_reason(self):
        self.state.reject('invalid_action', 'unclosed_tool_call', round=1, raw='<tool_call>{}')
        event = json.loads(self.state.path.read_text())
        self.assertEqual(event['raw'], '<tool_call>{}')
        self.assertEqual(event['reason'], 'unclosed_tool_call')
        self.assertFalse(self.state.summary()['valid'])


if __name__ == '__main__':
    unittest.main()
