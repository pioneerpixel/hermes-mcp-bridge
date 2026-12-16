"""The handoff template, as an MCP prompt and in the server instructions."""

import unittest

from mcp import Client

from hermes_bridge import handoff
from hermes_bridge.config import Config
from hermes_bridge.server import INSTRUCTIONS, build_server


class HandoffTests(unittest.IsolatedAsyncioTestCase):
    async def test_prompt_is_listed_and_renders(self):
        server = build_server(Config(repos={"repo-a": "x"}, workspaces={"kb": "y"}))
        async with Client(server) as client:
            names = [p.name for p in (await client.list_prompts()).prompts]
            got = await client.get_prompt("hermes_handoff", {
                "goal": "compare two parsers", "acceptance_criteria": "- a table", "target": "kb",
                "output_path": "notes/parsers.md", "kind": "research"})
        self.assertEqual(names, ["hermes_handoff"])
        text = got.messages[0].content.text
        for part in ("compare two parsers", "- a table", "notes/parsers.md",
                     'claim | "verbatim quote" | URL', "INFERRED", "UNREADABLE", "NOT FOUND", "task_result"):
            self.assertIn(part, text)

    def test_output_path_must_be_relative(self):
        for bad in ("/etc/x", "~/x", "a/../../x", "C:\\x"):
            with self.assertRaises(ValueError):
                handoff.render("g", "c", "repo-a", bad)

    def test_instructions_carry_the_rules(self):
        for part in ("ACCEPTANCE CRITERIA", "UNREADABLE", "task_result"):
            self.assertIn(part, INSTRUCTIONS)


if __name__ == "__main__":
    unittest.main()
