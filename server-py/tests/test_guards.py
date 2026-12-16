"""The server won't start with a command that turns approvals off."""

import os
import tempfile
import unittest
from pathlib import Path

from hermes_bridge import guards
from hermes_bridge.config import Config, RunSettings
from hermes_bridge.hermes_oneshot import HermesOneshotBackend, child_env
from hermes_bridge.server import make_backend

BASE = ["hermes", "chat", "--oneshot", "-Q", "--query-file", "{prompt_file}"]


class GuardTests(unittest.TestCase):
    def test_default_command_passes(self):
        self.assertEqual(guards.problems(BASE, {}), [])
        self.assertEqual(guards.problems(BASE + ["-p", "coder"], {}), [])

    def test_approval_bypasses_are_refused(self):
        for extra in (["--yolo"], ["--YOLO"], ["--auto-approve"], ["--approve-all"],
                      ["--dangerously-skip-permissions"], ["--approvals", "off"],
                      ["--approvals=off"], ["--set", "approvals.mode=off"],
                      ["-c", "approvals.single_query_mode: approve"]):
            self.assertTrue(guards.problems(BASE + extra, {}), extra)

    def test_scripted_oneshot_is_refused(self):
        for bad in (["hermes", "-z", "{prompt_file}"], ["hermes", "--oneshot", "p"],
                    ["/opt/bin/hermes", "--oneshot=p"], ["hermes", "--oneshot", "p", "chat"],
                    BASE + ["--yol"], BASE + ["--accept-h"], BASE + ["--accept-hooks"]):
            self.assertTrue(guards.problems(bad, {}), bad)
        self.assertEqual(guards.problems(["hermes", "-p", "x", "chat", "--oneshot"], {}), [])
        self.assertTrue(guards.problems(BASE, {"HERMES_ACCEPT_HOOKS": "1"}))

    def test_env_var(self):
        self.assertTrue(guards.problems(BASE, {"HERMES_YOLO_MODE": "1"}))
        self.assertFalse(guards.problems(BASE, {"HERMES_YOLO_MODE": "0"}))

    def test_profile_in_command_clashes_with_profile_allowlist(self):
        for extra in (["-p", "x"], ["--profile=x"], ["-px"]):
            self.assertTrue(guards.problems(BASE + extra, {}, ("coder",)), extra)

    def test_backend_refuses_and_logs(self):
        for backend in ("fake", "hermes-oneshot"):
            config = Config(backend=backend, hermes={"command": BASE + ["--yolo"],
                                                     "runs_dir": tempfile.mkdtemp()})
            with self.assertLogs("hermes_bridge", "ERROR") as logs, self.assertRaises(ValueError):
                make_backend(config)
            self.assertIn("refusing to start", logs.output[0])

    def test_max_turns_in_two_places_is_refused(self):
        with self.assertRaises(ValueError):
            HermesOneshotBackend({}, Path(tempfile.mkdtemp()), BASE + ["--max-turns", "3"],
                                 settings=RunSettings(max_turns=5))

    def test_default_command_names_the_folder(self):
        from hermes_bridge.hermes_oneshot import DEFAULT_COMMAND
        self.assertEqual(DEFAULT_COMMAND[DEFAULT_COMMAND.index("--in") + 1], "{repo_path}")
        self.assertEqual(guards.problems(DEFAULT_COMMAND, {}), [])

    def test_unknown_source_is_warned_about(self):
        for command, warned in ((BASE + ["--source", "claude-bridge"], True),
                                (BASE + ["--source=claude-bridge"], True),
                                (BASE + ["--source", "tool"], False)):
            with self.assertLogs("hermes_bridge", "WARNING") as logs:
                HermesOneshotBackend({}, Path(tempfile.mkdtemp()), command)
            self.assertEqual("use --source tool" in "".join(logs.output), warned, command)

    def test_example_config_uses_an_accepted_source(self):
        from hermes_bridge.config import load_config
        from hermes_bridge.hermes_oneshot import GATEWAY_SOURCES
        command = load_config(Path(__file__).resolve().parent.parent / "config.example.toml").hermes["command"]
        self.assertIn(command[command.index("--source") + 1], GATEWAY_SOURCES)

    def test_command_without_repo_path_is_warned_about(self):
        with self.assertLogs("hermes_bridge", "WARNING") as logs:
            HermesOneshotBackend({}, Path(tempfile.mkdtemp()), BASE)
        self.assertIn("{repo_path}", "".join(logs.output))

    def test_child_never_gets_the_yolo_variable(self):
        os.environ["HERMES_YOLO_MODE"] = "0"
        self.addCleanup(lambda: os.environ.pop("HERMES_YOLO_MODE"))
        self.assertNotIn("HERMES_YOLO_MODE", child_env())


if __name__ == "__main__":
    unittest.main()
