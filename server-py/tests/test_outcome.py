"""The STATUS line of a task's reply, as opposed to how its process ended."""

import json
import unittest

from mcp import Client

from hermes_bridge.backend import FakeHermesBackend, ResultInfo
from hermes_bridge.config import Config
from hermes_bridge.outcome import MISSING_NOTE, outcome_note, parse_outcome
from hermes_bridge.server import build_server

LOOP_GUARD = ("I stopped retrying because I kept running web_search 50 times without making "
              "progress, so there is no report.")


class ParseTests(unittest.TestCase):
    def test_each_status_parses(self):
        for word in ("DONE", "PARTIAL", "BLOCKED"):
            self.assertEqual(parse_outcome(f"Notes.\nSTATUS: {word}"), word.lower())
        self.assertEqual(parse_outcome("  status:   partial  \n"), "partial")
        self.assertEqual(parse_outcome("STATUS: DONE | files changed: none"), "done")

    def test_last_status_line_wins(self):
        self.assertEqual(parse_outcome("STATUS: DONE\nlater I found a problem\nSTATUS: PARTIAL"), "partial")

    def test_missing(self):
        for text in (LOOP_GUARD, "", None, "The STATUS: DONE is in the middle of a line",
                     "STATUS: FINISHED", "STATUS: DONEISH"):
            self.assertEqual(parse_outcome(text), "missing", text)

    def test_note_only_for_succeeded_and_missing(self):
        self.assertEqual(outcome_note("succeeded", "missing"), MISSING_NOTE)
        for state, outcome in (("succeeded", "done"), ("failed", "missing"), ("running", None)):
            self.assertIsNone(outcome_note(state, outcome))


class ReplyBackend(FakeHermesBackend):
    """The fake backend, but with a chosen final reply."""
    reply = ""

    def get_result(self, task_id):
        r = super().get_result(task_id)
        if r is not None and r.state == "succeeded":
            r.result_text = self.reply
        return r


class ToolTests(unittest.IsolatedAsyncioTestCase):
    async def check(self, reply):
        backend = ReplyBackend()
        backend.reply = reply
        server = build_server(Config(repos={"repo-a": "/tmp/repo-a"}), backend)
        async with Client(server) as client:
            tid = (await client.call_tool("start_task", {"repo": "repo-a", "prompt": "x"})).structured_content["task_id"]
            early = (await client.call_tool("task_status", {"task_id": tid})).structured_content  # running
            done = (await client.call_tool("wait_task", {"task_id": tid, "timeout_seconds": 5})).structured_content
            status = (await client.call_tool("task_status", {"task_id": tid})).structured_content
            result = (await client.call_tool("task_result", {"task_id": tid})).structured_content
            listed = (await client.call_tool("list_tasks", {})).structured_content["tasks"][0]
        return early, done, status, result, listed

    async def test_missing_status_is_flagged_on_every_surface(self):
        early, done, status, result, listed = await self.check(LOOP_GUARD)
        self.assertIsNone(early["outcome"])
        for seen in (done, status, result, listed):
            self.assertEqual((seen["state"], seen["outcome"]), ("succeeded", "missing"))
        for seen in (done, status, result):
            self.assertEqual(seen["note"], MISSING_NOTE)

    async def test_done_has_no_note(self):
        _, done, status, result, listed = await self.check("All good.\nSTATUS: DONE")
        for seen in (done, status, result, listed):
            self.assertEqual(seen["outcome"], "done")
        self.assertIsNone(result["note"])


if __name__ == "__main__":
    unittest.main()
