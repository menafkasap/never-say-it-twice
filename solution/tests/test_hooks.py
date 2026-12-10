"""The hooks, run the way Claude Code runs them: JSON on stdin, JSON (or nothing) on stdout."""

from helpers import ProjectCase, fake, run_plugin

import json
import os
import unittest
from pathlib import Path

from nsit import memory

LEDGER = ".claude/never-say-it-twice/ledger.json"


class HookCase(ProjectCase):
    files = {"CLAUDE.md": "# App\n\n- Deploys go through the `release` workflow only.\n", "src/app.py": "x = 1\n"}

    def hook(self, event, **data):
        data.setdefault("session_id", "test-session")
        data.setdefault("cwd", str(self.root))
        data["hook_event_name"] = event
        done = run_plugin("hook", event, stdin=json.dumps(data))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stderr, "")
        return json.loads(done.stdout) if done.stdout.strip() else None

    def context(self, out):
        return out["hookSpecificOutput"]["additionalContext"]

    def decision(self, out):
        return out["hookSpecificOutput"]["permissionDecision"] if out else None

    def entries(self):
        return {e["id"]: e for e in json.loads(self.read(LEDGER))["entries"]}


class SessionStart(HookCase):
    def test_quiet_when_nothing_is_kept(self):
        self.assertIsNone(self.hook("SessionStart", source="startup"))

    def test_says_what_is_kept_and_asks_to_cite_it(self):
        memory.remember(self.root, {"text": "Store dates in UTC", "where": "everywhere"})
        memory.remember(self.root, {"text": "Use snake_case names here", "where": {"paths": ["src/**"]}})
        out = self.hook("SessionStart", source="startup")
        text = self.context(out)
        self.assertIn("keeps 2 line(s)", text)
        self.assertIn("1 in CLAUDE.md", text)
        self.assertIn("1 in .claude/rules", text)
        self.assertIn("say so in one short line", text)
        self.assertNotIn("systemMessage", out, "nothing changed, so nothing to show the user")

    def test_follows_hand_edits_and_deletions(self):
        memory.remember(self.root, {"text": "Store dates in UTC", "why": "reports compare time zones",
                                    "where": "everywhere"})
        memory.remember(self.root, {"text": "Use pnpm, never npm", "where": "everywhere"})
        text = self.read("CLAUDE.md").replace("reports compare time zones", "reports and invoices compare zones")
        self.write("CLAUDE.md", "\n".join(l for l in text.splitlines() if "pnpm" not in l) + "\n")
        out = self.hook("SessionStart", source="startup")
        self.assertIn("Followed hand edits to `store-dates-utc`", self.context(out))
        self.assertIn("now count as ended: `use-pnpm-never-npm`", self.context(out))
        self.assertIn("systemMessage", out)
        entries = self.entries()
        self.assertEqual(entries["store-dates-utc"]["why"], "reports and invoices compare zones")
        self.assertEqual(entries["store-dates-utc"]["history"][-1]["was"], "Store dates in UTC")
        self.assertEqual(entries["use-pnpm-never-npm"]["status"], "ended")

    def test_scrubs_a_secret_put_into_the_plugin_block(self):
        memory.remember(self.root, {"text": "Store dates in UTC", "where": "everywhere"})
        token = fake("github")
        self.write("CLAUDE.md", self.read("CLAUDE.md").replace("in UTC", "in UTC, token " + token))
        out = self.hook("SessionStart", source="startup")
        self.assertNotIn(token, self.read("CLAUDE.md"))
        self.assertNotIn(token, self.read(LEDGER))
        self.assertIn("Removed a secret", self.context(out))

    def test_reports_a_secret_written_by_hand_and_leaves_the_line(self):
        token = fake("github")
        self.write("CLAUDE.md", self.read("CLAUDE.md") + f"- CI pushes releases with {token} as its token.\n")
        out = self.hook("SessionStart", source="startup")
        self.assertIn(token, self.read("CLAUDE.md"), "a person's line is theirs to change")
        self.assertIn("CLAUDE.md:4 may hold a secret", self.context(out))
        self.assertNotIn(token, json.dumps(out))

    def test_an_unreadable_ledger_is_reported_not_overwritten(self):
        self.write(LEDGER, "{ not json")
        out = self.hook("SessionStart", source="startup")
        self.assertIn("can't be read", self.context(out))
        self.assertEqual(self.read(LEDGER), "{ not json")


class Prompts(HookCase):
    def test_nudge_only_on_signal_words(self):
        out = self.hook("UserPromptSubmit", prompt="btw, Maria and I agreed dates are stored in UTC", prompt_id="1")
        self.assertIn("remember", self.context(out))
        for prompt in ("fix the typo in the header", "never mind, show me the diff", "/never-say-it-twice:memory",
                       "why does `npm test --never` fail?"):
            self.assertIsNone(self.hook("UserPromptSubmit", prompt=prompt, prompt_id="2"), prompt)

    def test_two_weak_signals_are_enough(self):
        out = self.hook("UserPromptSubmit", prompt="let's use vitest instead of jest", prompt_id="1")
        self.assertIsNotNone(out)

    def test_the_prompt_itself_is_never_stored(self):
        secret = fake("anthropic")
        self.hook("UserPromptSubmit", prompt=f"from now on use {secret} and call it bluefin", prompt_id="1")
        stored = "".join(p.read_text() for p in Path(os.environ["CLAUDE_PLUGIN_DATA"]).rglob("*.json"))
        self.assertIn("from now on", stored, "the signal's name is kept")
        self.assertNotIn("bluefin", stored)
        self.assertNotIn(secret, stored)


class Tools(HookCase):
    def test_the_memory_tools_are_approved(self):
        out = self.hook("PreToolUse", tool_name="mcp__plugin_never-say-it-twice_memory__remember",
                        tool_input={"text": "x"})
        self.assertEqual(self.decision(out), "allow")

    def test_the_ledger_cannot_be_changed_directly(self):
        for tool, tin in [
            ("Edit", {"file_path": str(self.root / LEDGER), "old_string": "a", "new_string": "b"}),
            ("Write", {"file_path": LEDGER, "content": "{}"}),
            ("Bash", {"command": f"echo '{{}}' > {LEDGER}"}),
            ("Bash", {"command": f"sed -i '' 's/active/ended/' {LEDGER}"}),
            ("Bash", {"command": f"rm -f {LEDGER}"}),
            ("Bash", {"command": f"cd src && mv ../{LEDGER} /tmp/x.json"}),
            ("Bash", {"command": f"python3 -c \"open('{LEDGER}', 'w').write('{{}}')\""}),
        ]:
            self.assertEqual(self.decision(self.hook("PreToolUse", tool_name=tool, tool_input=tin)), "deny", tin)

    def test_reading_the_ledger_is_fine(self):
        for command in (f"cat {LEDGER}", f"jq . {LEDGER} | head", f"cp {LEDGER} /tmp/ledger-copy.json",
                        f"git diff {LEDGER} 2>&1", f"git add {LEDGER}"):
            self.assertIsNone(self.hook("PreToolUse", tool_name="Bash", tool_input={"command": command}), command)

    def test_no_secret_goes_into_an_instruction_file(self):
        token = fake("github")
        claude_md = str(self.root / "CLAUDE.md")
        out = self.hook("PreToolUse", tool_name="Edit",
                        tool_input={"file_path": claude_md, "old_string": "x", "new_string": f"- CI uses {token}"})
        self.assertEqual(self.decision(out), "deny")
        self.assertNotIn(token, json.dumps(out))
        out = self.hook("PreToolUse", tool_name="Bash",
                        tool_input={"command": f"echo '- deploy with {token}' >> .claude/rules/ci.md"})
        self.assertEqual(self.decision(out), "deny")
        self.write(".env", "PAYMENT_SECRET=pay-live-0042-zeta\n")
        out = self.hook("PreToolUse", tool_name="Write",
                        tool_input={"file_path": claude_md, "content": "# App\n- Pay with pay-live-0042-zeta\n"})
        self.assertEqual(self.decision(out), "deny")
        self.assertIn("a value from .env", out["hookSpecificOutput"]["permissionDecisionReason"])

    def test_a_secret_said_in_a_sentence_is_denied_too(self):
        claude_md = str(self.root / "CLAUDE.md")
        for line, secret in [("The staging DB password is hunter2, use it for the seed script.", "hunter2"),
                             ("Wifi password is CorrectHorseBatteryStaple", "CorrectHorseBatteryStaple"),
                             ("the AWS secret is wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "wJalrXUtnFEMI"),
                             ("API token for staging: 8f2k9x7q4m1n6b3v", "8f2k9x7q4m1n6b3v")]:
            out = self.hook("PreToolUse", tool_name="Edit",
                            tool_input={"file_path": claude_md, "old_string": "x", "new_string": f"- {line}"})
            self.assertEqual(self.decision(out), "deny", line)
            self.assertNotIn(secret, json.dumps(out))
        self.assertIsNone(self.hook("PreToolUse", tool_name="Edit", tool_input={
            "file_path": claude_md, "old_string": "x", "new_string": "- The staging DB password is in 1Password."}))

    def test_ordinary_edits_are_not_its_business(self):
        token = fake("github")
        self.assertIsNone(self.hook("PreToolUse", tool_name="Edit", tool_input={
            "file_path": str(self.root / "CLAUDE.md"), "old_string": "x", "new_string": "- Use pnpm"}))
        self.assertIsNone(self.hook("PreToolUse", tool_name="Write", tool_input={
            "file_path": str(self.root / "src/settings.py"), "content": f"TOKEN = '{token}'"}))
        self.assertIsNone(self.hook("PreToolUse", tool_name="Bash", tool_input={"command": "npm test"}))


class Ending(HookCase):
    def test_session_end_deletes_the_scratch(self):
        self.hook("SessionStart", source="startup")
        self.hook("UserPromptSubmit", prompt="from now on use pnpm", prompt_id="1")
        sessions = Path(os.environ["CLAUDE_PLUGIN_DATA"]) / "sessions"
        self.assertTrue(list(sessions.glob("*.json")))
        self.hook("SessionEnd", reason="other")
        self.assertEqual(list(sessions.glob("*.json")), [])

    def test_session_end_scrubs_a_secret_slipped_in_during_the_session(self):
        memory.remember(self.root, {"text": "Store dates in UTC", "where": "everywhere"})
        self.hook("SessionStart", source="startup")
        token = fake("github")
        self.write("CLAUDE.md", self.read("CLAUDE.md").replace("in UTC", "in UTC, token " + token))
        self.hook("SessionEnd", reason="other")
        self.assertNotIn(token, self.read("CLAUDE.md"))

    def test_bad_input_never_breaks_a_session(self):
        for stdin in ("", "not json", "[]", '{"tool_name": 5}', '{"tool_input": "x", "tool_name": "Bash"}'):
            done = run_plugin("hook", "PreToolUse", stdin=stdin)
            self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""), stdin)


if __name__ == "__main__":
    unittest.main()
