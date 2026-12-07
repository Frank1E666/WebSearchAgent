"""Offline tests for the configurable Visit summary model and Qwen3.5 mode."""
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tool_visit
from run_context import Completion


class VisitSummaryModelTests(unittest.TestCase):
    def request_for(self, model):
        client = MagicMock()
        client.chat.completions.create.return_value = MagicMock(choices=[
            MagicMock(message=MagicMock(content='{"evidence": "text", "summary": "summary"}'))
        ])
        client.__enter__.return_value = client
        env = {'DASHSCOPE_API_KEY': 'unit-test-key', 'DASHSCOPE_SUMMARY_MODEL': model,
               'DASHSCOPE_MAIN_MODEL': 'qwen3-max', 'CHECKER_MODEL': 'qwen3.5-flash'}
        messages = [{'role': 'user', 'content': 'Extract evidence and summary as JSON.'}]
        with patch.dict(os.environ, env), patch.object(tool_visit, 'OpenAI', return_value=client) as factory:
            before = dict(os.environ)
            visit = object.__new__(tool_visit.Visit)
            result = visit.call_server(messages)
            self.assertIsInstance(result, Completion)
            self.assertIsNone(result.usage)
            self.assertEqual(json.loads(result.content), {'evidence': 'text', 'summary': 'summary'})
            self.assertEqual(dict(os.environ), before)
            factory.assert_called_once_with(api_key='unit-test-key',
                                           base_url='https://dashscope.aliyuncs.com/compatible-mode/v1', max_retries=0)
            client.chat.completions.create.assert_called_once()
            kwargs = client.chat.completions.create.call_args.kwargs
            self.assertEqual(kwargs['max_tokens'], tool_visit.reading_config().max_output_tokens)
            self.assertEqual(kwargs['model'], model)
            self.assertEqual(kwargs['messages'], messages)
            return kwargs

    def test_flash_disables_thinking(self):
        self.assertEqual(self.request_for('qwen3.5-flash')['extra_body'], {'enable_thinking': False})

    def test_qwen35_snapshot_disables_thinking(self):
        self.assertEqual(self.request_for('qwen3.5-flash-2026-02-23')['extra_body'], {'enable_thinking': False})

    def test_other_models_keep_existing_thinking_behavior(self):
        for model in ('qwen-plus', 'qwen3-max'):
            with self.subTest(model=model):
                self.assertEqual(self.request_for(model)['extra_body'], {})

    def test_provider_usage_is_returned_to_page_reader(self):
        client = MagicMock()
        client.__enter__.return_value = client
        client.chat.completions.create.return_value = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content='{"evidence": [], "summary": ""}'))],
            usage=SimpleNamespace(prompt_tokens=2322, completion_tokens=295, total_tokens=2617))
        with patch.object(tool_visit, 'OpenAI', return_value=client):
            reply = object.__new__(tool_visit.Visit).call_server([{'role': 'user', 'content': 'page'}])
        self.assertEqual(reply.usage, {'prompt_tokens': 2322, 'completion_tokens': 295, 'total_tokens': 2617})

    def test_reading_units_and_output_limits_are_independent(self):
        with patch.dict(os.environ, {'VISIT_MAX_INPUT_UNITS': '9000',
                                     'VISIT_MAX_TOTAL_INPUT_UNITS': '50000',
                                     'VISIT_MAX_OUTPUT_TOKENS': '1024',
                                     'VISIT_MAX_OUTPUT_BYTES': '16384'}, clear=True):
            config = tool_visit.reading_config()
        self.assertEqual(config.max_input_units, 9000)
        self.assertEqual(config.max_total_input_units, 50000)
        self.assertEqual(config.max_output_tokens, 1024)
        self.assertEqual(config.max_output_bytes, 16384)

    def test_old_misleading_environment_names_require_explicit_migration(self):
        for old in ('VISIT_MAX_INPUT_TOKENS', 'VISIT_MAX_TOTAL_TOKENS'):
            with self.subTest(old=old), patch.dict(os.environ, {old: '8192'}, clear=True):
                with self.assertRaisesRegex(ValueError, 'input-size estimate, not provider tokens'):
                    tool_visit.reading_config()


if __name__ == '__main__':
    unittest.main()
