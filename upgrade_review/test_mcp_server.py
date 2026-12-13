"""Offline MCP smoke tests. Run with python -B upgrade_review/test_mcp_server.py -v."""
import asyncio
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from mcp.client import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

import mcp_server as review


PRIVATE = "DO_NOT_ECHO_SUBMITTED_CODE"
SAMPLE = {
    "before": "httpx==0.27.2",
    "after": "httpx==0.28.1",
    "files": [{"name": "src/app.py", "source": f"import httpx\nhttpx.Client(proxies=None)  # {PRIVATE}"}],
}


class TestUpgradeMCP(unittest.TestCase):
    def test_real_sdk_stdio_handshake_and_review(self):
        asyncio.run(self.roundtrip())

    async def roundtrip(self):
        server = StdioServerParameters(
            command=sys.executable, args=["-B", str(Path(review.__file__).resolve())],
        )
        with tempfile.TemporaryFile("w+", encoding="utf-8") as stderr:
            async with stdio_client(server, errlog=stderr) as (reader, writer):
                async with ClientSession(reader, writer, read_timeout_seconds=20) as session:
                    init = await session.initialize()
                    self.assertEqual(init.server_info.name, "upgrade-review")
                    tools = (await session.list_tools()).tools
                    self.assertEqual([t.name for t in tools], ["review_upgrade"])
                    self.assertEqual(set(tools[0].input_schema["required"]), set(SAMPLE))
                    result = await session.call_tool("review_upgrade", SAMPLE)
                    self.assertFalse(result.is_error, result.content)
                    self.assertNotIn(PRIVATE, result.model_dump_json())
                    report = result.structured_content
                    self.assertEqual(json.loads(result.content[0].text), report)
                    self.assertEqual(report["decision"], "block")
                    hit = report["findings"][0]
                    self.assertEqual((hit["id"], hit["line"]), ("httpx-proxies", 2))
                    self.assertTrue(hit["sources"][0]["evidence_id"])
                    rejected = await session.call_tool("review_upgrade", {**SAMPLE, "path": PRIVATE})
                    self.assertTrue(rejected.is_error)
                    self.assertNotIn(PRIVATE, rejected.model_dump_json())
            stderr.seek(0)
            self.assertNotIn(PRIVATE, stderr.read())

    @patch("mcp_server.subprocess.run")
    def test_refuse_paths_and_limits_before_invoking_node(self, run):
        bad = [
            {"before": "-r /path/to/requirements.txt"}, {"after": "C:/tmp/requirements.txt"},
            {"files": SAMPLE["files"] * 41},
            {"files": [{"name": "src.py", "source": "汉" * 180000}]},
            {"files": [{"name": "src.py", "source": PRIVATE, "path": "src.py"}]},
        ]
        for name in ["../app.py", "src/../app.py", "/opt/a.py", r"C:\a.py", "file:///tmp/x.py"]:
            bad.append({"files": [{"name": name, "source": PRIVATE}]})
        for change in bad:
            result = review.review_upgrade({**SAMPLE, **change})
            self.assertTrue(result.is_error)
            self.assertNotIn(PRIVATE, result.model_dump_json())
        run.assert_not_called()

    @patch("mcp_server.subprocess.run")
    def test_failure_and_timeout_do_not_echo_code(self, run):
        run.return_value = subprocess.CompletedProcess([], 2, PRIVATE.encode(), PRIVATE.encode())
        failed = review.review_upgrade(SAMPLE)
        self.assertTrue(failed.is_error)
        self.assertNotIn(PRIVATE, failed.model_dump_json())
        run.side_effect = subprocess.TimeoutExpired([], 15, output=PRIVATE.encode())
        timed_out = review.review_upgrade(SAMPLE)
        self.assertTrue(timed_out.is_error)
        self.assertNotIn(PRIVATE, timed_out.model_dump_json())


if __name__ == "__main__":
    unittest.main()
