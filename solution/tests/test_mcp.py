"""The memory MCP server over stdio, the way Claude Code talks to it."""

from helpers import ProjectCase, run_plugin

import json
import unittest


def call(msg_id, name, arguments):
    return {"jsonrpc": "2.0", "id": msg_id, "method": "tools/call", "params": {"name": name, "arguments": arguments}}


class Server(ProjectCase):
    files = {"CLAUDE.md": "# App\n", "src/legacy/a.js": "x\n"}

    def talk(self, *messages):
        stdin = "".join(json.dumps(m) + "\n" for m in messages)
        done = run_plugin("mcp", stdin=stdin)
        self.assertEqual(done.returncode, 0, done.stderr)
        return [json.loads(line) for line in done.stdout.splitlines() if line.strip()]

    def test_handshake_and_tool_list(self):
        replies = self.talk(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "ping"},
            {"jsonrpc": "2.0", "id": 4, "method": "resources/list"},
        )
        self.assertEqual([r["id"] for r in replies], [1, 2, 3, 4], "no reply to the notification")
        init = replies[0]["result"]
        self.assertEqual(init["protocolVersion"], "2025-11-25")
        self.assertIn("tools", init["capabilities"])
        self.assertIn("`remember`", init["instructions"])
        tools = replies[1]["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["remember", "recall", "end", "broken", "tidy_report"])
        self.assertEqual(tools[0]["inputSchema"]["required"], ["text", "kind", "where"])
        self.assertEqual(replies[2]["result"], {})
        self.assertEqual(replies[3]["error"]["code"], -32601)

    def test_remember_recall_end(self):
        replies = self.talk(
            call(1, "remember", {"text": "Store and compare dates in UTC", "why": "reports compare time zones",
                                 "kind": "decision", "said_by": "Maria", "where": {"everywhere": True}}),
            call(2, "recall", {"query": "dates"}),
            call(3, "end", {"ref": "store-compare-dates-utc", "reason": "we store zoned timestamps now"}),
            call(4, "remember", {"text": "", "kind": "rule", "where": {"everywhere": True}}),
            call(5, "no_such_tool", {}),
        )
        texts = [r["result"]["content"][0]["text"] for r in replies]
        self.assertIn("Kept `store-compare-dates-utc` in CLAUDE.md:", texts[0])
        self.assertIn("Maria via Test Person", texts[1])
        self.assertIn("Ended `store-compare-dates-utc`", texts[2])
        self.assertEqual([r["result"]["isError"] for r in replies], [False, False, False, True, True])
        self.assertNotIn("UTC", self.read("CLAUDE.md"))

    def test_a_bad_line_gets_an_error_and_the_server_carries_on(self):
        stdin = "this is not json\n" + json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}) + "\n"
        done = run_plugin("mcp", stdin=stdin)
        replies = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual(replies[0]["error"]["code"], -32700)
        self.assertEqual(replies[1], {"jsonrpc": "2.0", "id": 7, "result": {}})


if __name__ == "__main__":
    unittest.main()
