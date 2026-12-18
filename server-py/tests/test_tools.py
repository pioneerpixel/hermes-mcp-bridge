"""Calls the tools through the real MCP client, connected in-process (no network)."""

import json
import unittest
from pathlib import Path
from datetime import date

from mcp import Client

from hermes_bridge.backend import FakeHermesBackend
from hermes_bridge.config import Config
from hermes_bridge.server import build_server

REPO = "repo-a"
DEVLOG = {REPO: [(date(2026, 12, 1), "set up CI"), (date(2026, 12, 10), "added parser")]}


class ToolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        config = Config(repos={REPO: "/tmp/repo-a"})
        self.server = build_server(config, FakeHermesBackend(devlog=DEVLOG))

    async def test_lists_tools_with_schemas(self):
        async with Client(self.server) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
        self.assertEqual(set(tools), {"start_task", "task_status", "wait_task", "read_devlog",
                                      "task_result", "list_tasks", "cancel_task"})
        self.assertEqual(tools["start_task"].input_schema["required"], ["repo", "prompt"])
        self.assertTrue(all(t.output_schema for t in tools.values()))
        self.assertTrue(tools["task_result"].annotations.read_only_hint)

    async def test_fake_backend_cancel_result_and_list(self):
        async with Client(self.server) as client:
            started = await client.call_tool("start_task", {"repo": REPO, "prompt": "x"})
            tid = started.structured_content["task_id"]
            cancelled = await client.call_tool("cancel_task", {"task_id": tid})
            result = await client.call_tool("task_result", {"task_id": tid})
            listed = await client.call_tool("list_tasks", {})
            unknown = await client.call_tool("cancel_task", {"task_id": "0" * 32})
        self.assertEqual(cancelled.structured_content["state"], "cancelled")
        self.assertEqual(result.structured_content["reason"], "cancelled")
        self.assertEqual(json.loads(result.content[0].text), result.structured_content)
        self.assertEqual(listed.structured_content["tasks"][0]["task_id"], tid)
        self.assertTrue(unknown.is_error)

    async def test_start_then_poll_to_success(self):
        async with Client(self.server) as client:
            started = await client.call_tool("start_task", {"repo": REPO, "prompt": "add a README"})
            self.assertFalse(started.is_error)
            task_id = started.structured_content["task_id"]
            states = []
            for _ in range(3):
                r = await client.call_tool("task_status", {"task_id": task_id})
                states.append(r.structured_content["state"])
        self.assertEqual(states, ["running", "succeeded", "succeeded"])

    async def test_failed_path(self):
        async with Client(self.server) as client:
            r = await client.call_tool("start_task", {"repo": REPO, "prompt": "FAIL please"})
            tid = r.structured_content["task_id"]
            await client.call_tool("task_status", {"task_id": tid})
            r = await client.call_tool("task_status", {"task_id": tid})
        self.assertEqual(r.structured_content["state"], "failed")

    async def test_repo_not_on_allowlist_is_refused(self):
        async with Client(self.server) as client:
            r = await client.call_tool("start_task", {"repo": "someone/else", "prompt": "x"})
        self.assertTrue(r.is_error)
        self.assertIn("allowlist", r.content[0].text)

    async def test_bad_inputs_are_refused(self):
        async with Client(self.server) as client:
            empty = await client.call_tool("start_task", {"repo": REPO, "prompt": ""})
            bad_id = await client.call_tool("task_status", {"task_id": "../etc/passwd"})
            unknown = await client.call_tool("task_status", {"task_id": "0" * 32})
            backwards = await client.call_tool(
                "read_devlog", {"repo": REPO, "since": "2026-12-10", "until": "2026-12-01"})
        for r in (empty, bad_id, unknown, backwards):
            self.assertTrue(r.is_error)

    async def test_read_devlog_date_range(self):
        async with Client(self.server) as client:
            r = await client.call_tool(
                "read_devlog", {"repo": REPO, "since": "2026-12-05", "until": "2026-12-31"})
        text = r.structured_content["text"]
        self.assertEqual(r.structured_content["status"], "ok")
        self.assertIn("added parser", text)
        self.assertNotIn("set up CI", text)

    async def test_read_devlog_without_dates_returns_latest_entries(self):
        async with Client(self.server) as client:
            both = await client.call_tool("read_devlog", {"repo": REPO})
            latest = await client.call_tool("read_devlog", {"repo": REPO, "limit": 1})
            too_many = await client.call_tool("read_devlog", {"repo": REPO, "limit": 101})
        self.assertIn("set up CI", both.structured_content["text"])
        self.assertIn("added parser", both.structured_content["text"])
        self.assertIn("added parser", latest.structured_content["text"])
        self.assertNotIn("set up CI", latest.structured_content["text"])
        self.assertTrue(too_many.is_error)

    async def test_read_devlog_range_ignores_limit(self):
        async with Client(self.server) as client:
            r = await client.call_tool(
                "read_devlog", {"repo": REPO, "since": "2026-11-01", "until": "2026-12-31", "limit": 1})
        self.assertIn("set up CI", r.structured_content["text"])
        self.assertIn("added parser", r.structured_content["text"])

    async def test_read_devlog_empty_results_say_why(self):
        config = Config(repos={REPO: "/tmp/repo-a", "repo-b": "/tmp/repo-b", "repo-c": "/tmp/repo-c"})
        backend = FakeHermesBackend(devlog={**DEVLOG, "repo-b": []})  # repo-c has no devlog at all
        async with Client(build_server(config, backend)) as client:
            missing = await client.call_tool("read_devlog", {"repo": "repo-c"})
            empty = await client.call_tool("read_devlog", {"repo": "repo-b", "since": "2000-01-01"})
            out_of_range = await client.call_tool(
                "read_devlog", {"repo": REPO, "since": "2025-01-01", "until": "2025-12-31"})
        self.assertEqual(missing.structured_content["status"], "missing")
        self.assertIn("won't help", missing.structured_content["message"])
        self.assertEqual(empty.structured_content["status"], "empty")
        self.assertIn("won't help", empty.structured_content["message"])
        r = out_of_range.structured_content
        self.assertEqual(r["status"], "none_in_range")
        self.assertEqual((r["first_date"], r["last_date"], r["text"]), ("2026-12-01", "2026-12-10", ""))

    async def test_repo_schema_lists_allowed_repos(self):
        async with Client(self.server) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
        self.assertIn(REPO, tools["read_devlog"].input_schema["properties"]["repo"]["description"])


class ConfigTests(unittest.TestCase):
    def load(self, text):
        import tempfile
        from hermes_bridge.config import load_config
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write(text)
        self.addCleanup(lambda: Path(f.name).unlink())
        return load_config(f.name)

    def test_old_config_gets_safe_defaults(self):
        cfg = self.load('[repos]\nrepo-a = "/srv/a"\n[hermes]\nruns_dir = "runs"\n')
        self.assertEqual((cfg.run.max_concurrent_tasks, cfg.run.daily_task_cap,
                          cfg.run.task_timeout_minutes, cfg.run.output_format), (1, 20, 60, "auto"))
        self.assertFalse(cfg.auth.enabled)
        self.assertEqual(cfg.workspaces, {})

    def test_new_keys_load(self):
        cfg = self.load('[workspaces]\nkb = "/srv/kb"\n[hermes]\nprofiles = ["research"]\n'
                        'max_turns = 30\n[auth]\nbearer_token_env = "X"\n')
        self.assertEqual((cfg.run.profiles, cfg.run.max_turns), (("research",), 30))
        self.assertTrue(cfg.auth.enabled)
        self.assertEqual(cfg.allowed_targets, {"kb"})

    def test_bad_values_are_refused(self):
        for text in ('[repos]\na = "/x"\n[workspaces]\na = "/y"\n',
                     '[workspaces]\n"-x" = "/y"\n',
                     '[hermes]\nprofiles = ["--yolo"]\n',
                     '[hermes]\ndefault_profile = "x"\n',
                     '[hermes]\nmax_concurrent_tasks = 0\n',
                     '[hermes]\ndaily_task_cap = true\n',
                     '[hermes]\noutput_format = "json"\n',
                     '[auth]\nbearer_token = "oops"\n'):
            with self.assertRaises(ValueError, msg=text):
                self.load(text)

    def test_example_config_allows_only_two_repos(self):
        from pathlib import Path
        from hermes_bridge.config import load_config
        cfg = load_config(Path(__file__).resolve().parent.parent / "config.example.toml")
        self.assertEqual(cfg.allowed_repos, {"repo-a", "repo-b"})
        self.assertEqual((cfg.host, cfg.port), ("127.0.0.1", 8000))
        self.assertEqual(cfg.shutdown_timeout, 5)

    def test_repo_paths_expand_tilde_and_vars(self):
        import os
        import tempfile
        from hermes_bridge.config import load_config
        os.environ["HERMES_BRIDGE_TEST_DIR"] = "/srv/code"
        self.addCleanup(lambda: os.environ.pop("HERMES_BRIDGE_TEST_DIR"))
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write('[repos]\nrepo-a = "~/repo-a"\nrepo-b = "$HERMES_BRIDGE_TEST_DIR/repo-b"\n')
        self.addCleanup(lambda: Path(f.name).unlink())
        cfg = load_config(f.name)
        self.assertEqual(cfg.repos["repo-a"], os.path.expanduser("~/repo-a"))
        self.assertFalse(cfg.repos["repo-a"].startswith("~"))
        self.assertEqual(cfg.repos["repo-b"], "/srv/code/repo-b")

    def test_shutdown_timeout_must_be_positive(self):
        import tempfile
        from hermes_bridge.config import load_config
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as f:
            f.write("[server]\nshutdown_timeout = 0\n")
        self.addCleanup(lambda: Path(f.name).unlink())
        with self.assertRaises(ValueError):
            load_config(f.name)


if __name__ == "__main__":
    unittest.main()
