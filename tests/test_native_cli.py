"""Native CLI stop/record contracts with a synthetic SDK; networking is blocked."""
from contextlib import ExitStack, redirect_stdout, redirect_stderr
import io
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from test_realweb_cli import cli, harness, CASE, SOURCES, REAL_RUN_CASE
from offline_test_support import blocked_network


class NativeCliTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.directory = Path(self.stack.enter_context(TemporaryDirectory()))
        self.stack.enter_context(blocked_network())
        self.stack.enter_context(patch.dict(cli.os.environ, {"DASHSCOPE_API_KEY": "offline-dummy"}))
        self.stack.enter_context(patch.object(cli, "dataset_report", return_value={"cases": 1, "sources": 1}))
        self.stack.enter_context(patch.object(cli, "load_dataset", return_value=({}, SOURCES, [CASE])))
        self.run_case = self.stack.enter_context(patch.object(harness, "run_case", wraps=REAL_RUN_CASE))

    def invoke(self, output, mode="smoke"):
        args = ["run_realweb_eval.py", "--output", str(output), "--mode", mode]
        if mode == "live":
            # Exercise paid-mode gates with an offline provider; this is NOT live inference.
            args += ["--execute-live", "--model", "synthetic-native", "--budget-cny", "5",
                     "--input-price-per-million", "0.8", "--output-price-per-million", "2.7",
                     "--price-source", "offline-price-fixture"]
        with patch.object(sys, "argv", args), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            cli.main()

    def test_default_native_cli_filters_tools_and_retains_every_response(self):
        output = self.directory / "native-smoke"
        self.invoke(output)
        summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
        self.assertTrue(all(summary["checks"].values()))
        self.assertEqual(summary["real_model_calls"], 0)
        self.assertEqual(summary["completed_trials"], 3)
        plan = json.loads((output / "plan.json").read_text(encoding="utf-8"))
        self.assertEqual(plan["tool_protocol"], "native")
        self.assertEqual(plan["citation_protocol"], "evidence_ids_v1")
        for run_dir in (output / "runs").iterdir():
            record = json.loads((run_dir / "record.json").read_text(encoding="utf-8"))
            self.assertEqual(record["tool_protocol"], "native")
            self.assertEqual(record["citation_protocol"], "evidence_ids_v1")
            for call in record["runtime"]["calls"]:
                response = json.loads(Path(call["response_path"]).read_text(encoding="utf-8"))
                self.assertEqual(response["status"], "received")
                self.assertIn(response["metadata"]["finish_reason"], {"stop", "tool_calls"})
                if call["purpose"] == "main":
                    expected = {"visit", "recall"} if record["arm"] == "chunk_recall" else {"visit"}
                    self.assertEqual({t["function"]["name"] for t in response["request"]["tools"]}, expected)
                    self.assertFalse(response["request"]["parallel_tool_calls"])
            native_returns = [json.loads(line) for line in Path(record["execution_audit"]["path"]).read_text(encoding="utf-8").splitlines()]
            self.assertTrue(all(e.get("tool_call_id") for e in native_returns if e["phase"] == "returned"))

    def test_truncated_reader_stops_before_next_trial(self):
        class TruncatedReader(cli.SmokeProvider):
            calls = 0
            def create(self, **kwargs):
                self.calls += 1
                response = super().create(**kwargs)
                if kwargs["messages"][0]["content"].startswith("Extract evidence relevant"):
                    response.choices[0].finish_reason = "length"
                return response
        provider = TruncatedReader(CASE, SOURCES, "chunk")
        output = self.directory / "truncated-reader"
        with patch.object(harness, "OpenAI", provider), self.assertRaises(SystemExit):
            self.invoke(output, "live")
        self.assertEqual(provider.calls, 2)
        self.assertEqual(self.run_case.call_count, 1)
        stop = json.loads((output / "batch_stop.json").read_text(encoding="utf-8"))
        self.assertEqual(stop["runtime_stop_reason"], "invalid_model_response_envelope")
        self.assertEqual(stop["reason"], "protocol_requires_review")
        self.assertTrue((output / "summary.json").is_file())

    def test_empty_choices_records_and_closes_batch_without_retry(self):
        class EmptyChoices(cli.SmokeProvider):
            calls = 0
            def create(self, **kwargs):
                self.calls += 1
                response = super().create(**kwargs)
                response.choices = []
                return response
        provider = EmptyChoices(CASE, SOURCES, "chunk")
        output = self.directory / "empty-choices"
        with patch.object(harness, "OpenAI", provider), self.assertRaises(SystemExit):
            self.invoke(output, "live")
        self.assertEqual(provider.calls, 1)
        self.assertEqual(self.run_case.call_count, 1)
        stop = json.loads((output / "batch_stop.json").read_text(encoding="utf-8"))
        self.assertEqual(stop["reason"], "provider_response_protocol_error")
        summary = json.loads((output / "summary.json").read_text(encoding="utf-8"))
        self.assertEqual(summary["completed_trials"], 0)
        self.assertEqual(summary["real_model_calls"], 1)  # CLI counter exercised with one synthetic response.
        response_path, = output.glob("runs/*/runtime/*/model_responses/*.json")
        response = json.loads(response_path.read_text(encoding="utf-8"))
        self.assertEqual(response["response"]["choices"], [])
        self.assertEqual(response["status"], "failed")


if __name__ == "__main__":
    unittest.main()
