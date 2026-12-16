"""The stream-json parser on odd input."""

import json
import tempfile
import unittest
from pathlib import Path

from hermes_bridge import stream_json


def parse(*lines, limit=1000, tail=""):
    path = Path(tempfile.mkdtemp()) / "events.jsonl"
    body = "".join((x if isinstance(x, str) else json.dumps(x)) + "\n" for x in lines)
    path.write_text(body + tail, encoding="utf-8")
    return stream_json.parse_events(path, max_chars=limit, scrub=lambda t: t.replace("/srv/x", "<repo>"))


class ParserTests(unittest.TestCase):
    def test_missing_file_is_empty(self):
        s = stream_json.parse_events(Path("nope.jsonl"), max_chars=10, scrub=str)
        self.assertEqual((s.result, s.session_id, s.tool_total), (None, None, 0))

    def test_tolerates_unknown_types_missing_fields_and_junk(self):
        s = parse({"type": "new_thing"}, "not json", "[1, 2]", {"type": "text"}, {"type": "tool_use"},
                  {"type": "tool_result", "is_error": True}, {"type": "tool_result", "name": "orphan"})
        self.assertEqual((s.bad_lines, s.tool_total, s.tool_errors), (2, 2, 1))
        self.assertEqual(dict(s.tools_by_name), {"unknown": 1, "orphan": 1})

    def test_tool_results_pair_by_call_id(self):
        def use(i):
            return {"type": "tool_use", "name": "t", "tool_call_id": i}

        def done(i, failed):
            return {"type": "tool_result", "name": "t", "tool_call_id": i, "is_error": failed}

        s = parse(use("a"), use("b"), done("b", True), done("a", False))
        self.assertEqual([c["ok"] for c in s.recent_tools], [True, False])
        self.assertEqual(s.tool_total, 2)

    def test_unfinished_last_line_is_not_counted_as_bad(self):
        self.assertEqual(parse({"type": "text", "text": "a"}, tail='{"type": "res').bad_lines, 0)

    def test_over_long_line_is_skipped(self):
        big = json.dumps({"type": "text", "text": "x" * (stream_json.MAX_LINE_BYTES + 10)})
        s = parse(big, {"type": "result", "text": "ok", "session_id": "s1"})
        self.assertEqual((s.long_lines, s.result["text"], s.session_id), (1, "ok", "s1"))

    def test_streamed_text_is_bounded_and_scrubbed_across_pieces(self):
        s = parse({"type": "text", "text": "in /sr"}, {"type": "text", "text": "v/x/a.py "},
                  *[{"type": "text", "text": "y" * 500}] * 100, {"type": "text", "text": "END"})
        text, cut = s.text.value(1000, lambda t: t.replace("/srv/x", "<repo>"))
        self.assertTrue(cut)
        self.assertTrue(text.startswith("in <repo>/a.py"))
        self.assertTrue(text.endswith("END"))
        self.assertLess(len(text), 1100)
        self.assertLessEqual(len(s.text.head) + len(s.text.tail), 2 * s.text.cap)

    def test_stderr_session_id(self):
        self.assertEqual(stream_json.stderr_session_id(["noise", "session_id: abc_1"]), "abc_1")
        self.assertIsNone(stream_json.stderr_session_id(["nothing"]))


if __name__ == "__main__":
    unittest.main()
