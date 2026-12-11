"""Job 6 through the hooks: the first break is let through and counted, the next attempt is blocked,
and only the user lifts a block."""

from helpers import ProjectCase, git, run_plugin

import json
import os
import subprocess
import unittest
from pathlib import Path

from nsit import memory

LEDGER = ".claude/never-say-it-twice/ledger.json"
MEMORY = "mcp__plugin_never-say-it-twice_memory__"
HAND_LINE = "- Never edit `src/generated/`; run `make gen` instead.\n"


class HookCase(ProjectCase):
    calls = 0

    def setUp(self):
        super().setUp()
        self._after = os.environ.pop("NSIT_BLOCK_AFTER", None)

    def tearDown(self):
        os.environ.pop("NSIT_BLOCK_AFTER", None)
        if self._after is not None:
            os.environ["NSIT_BLOCK_AFTER"] = self._after
        super().tearDown()

    def hook(self, event, **data):
        data.setdefault("session_id", "test-session")
        data.setdefault("cwd", str(self.root))
        data["hook_event_name"] = event
        done = run_plugin("hook", event, stdin=json.dumps(data))
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return json.loads(done.stdout) if done.stdout.strip() else None

    def run_tool(self, tool, tin, ok=True, apply=None, **data):
        """PreToolUse, then (unless it was denied) the tool itself, then PostToolUse or PostToolUseFailure.
        Edit and Write are made for real; a Bash command only runs when apply is true. Returns both outputs."""
        HookCase.calls += 1
        call = f"toolu_01Kq9ZbX4mW7hT2rV8nL{HookCase.calls:04d}"  # shaped like a real id
        before = self.hook("PreToolUse", tool_name=tool, tool_input=tin, tool_use_id=call, **data)
        if self.decision(before) == "deny":
            return before, None
        if ok and (apply if apply is not None else tool in ("Edit", "Write")):
            self.apply(tool, tin)
        if ok:
            after = self.hook("PostToolUse", tool_name=tool, tool_input=tin, tool_use_id=call, tool_response={}, **data)
        else:
            after = self.hook("PostToolUseFailure", tool_name=tool, tool_input=tin, tool_use_id=call,
                              error="Exit code 1", **data)
        return before, after

    def apply(self, tool, tin):
        if tool == "Bash":
            subprocess.run(["sh", "-c", tin["command"]], cwd=self.root, capture_output=True, check=True)
            return
        path = Path(tin["file_path"])
        path = path if path.is_absolute() else self.root / path
        if tool == "Write":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(tin["content"])
        else:
            text = path.read_text()
            self.assertIn(tin["old_string"], text)
            path.write_text(text.replace(tin["old_string"], tin["new_string"], 1))

    def context(self, out):
        return out["hookSpecificOutput"]["additionalContext"]

    def decision(self, out):
        return out["hookSpecificOutput"].get("permissionDecision") if out else None

    def reason(self, out):
        return out["hookSpecificOutput"]["permissionDecisionReason"]

    def entries(self):
        return {e["id"]: e for e in json.loads(self.read(LEDGER))["entries"]} if self.exists(LEDGER) else {}

    def edit(self, rel, old, new):
        return "Edit", {"file_path": str(self.root / rel), "old_string": old, "new_string": new}

    def scratch(self, sid="test-session"):
        path = Path(os.environ["CLAUDE_PLUGIN_DATA"]) / "sessions" / f"{sid}.json"
        return json.loads(path.read_text()) if path.exists() else {}


class HandWrittenRule(HookCase):
    """Scenario 6: a rule a person wrote in CLAUDE.md."""

    files = {"CLAUDE.md": "# App\n\n" + HAND_LINE, "src/generated/api.ts": "export const api = 1;\n",
             "src/app.ts": "export {}\n"}

    def test_reminder_then_block_then_allow(self):
        _, after = self.run_tool(*self.edit("src/generated/api.ts", "= 1", "= 2"))
        note = self.context(after)
        self.assertIn('That broke the rule "Never edit `src/generated/`; run `make gen` instead." '
                      "(CLAUDE.md:3, written by hand): editing `src/generated/api.ts`.", note)
        self.assertIn("Instead: run `make gen`.", note)
        self.assertIn("From now on this is blocked before it runs.", note)
        self.assertIn("never-edit-src-generated", after["systemMessage"])
        self.assertEqual(self.read("CLAUDE.md"), "# App\n\n" + HAND_LINE, "a person's line is left as it is")
        entry = self.entries()["never-edit-src-generated"]
        self.assertEqual((entry["source"], entry["stage"]), ("written by hand", "block"))
        self.assertEqual([(b["what"], b["by"]) for b in entry["breaks"]],
                         [("editing `src/generated/api.ts`", "check")])

        for tool, tin in (self.edit("src/generated/api.ts", "api", "client"),
                          ("Write", {"file_path": "src/generated/new.ts", "content": "x"}),
                          ("Bash", {"command": "echo '// x' >> src/generated/api.ts"}),
                          ("Bash", {"command": "cd src/generated && sed -i '' 's/api/client/' api.ts"})):
            out, _ = self.run_tool(tool, tin)
            self.assertEqual(self.decision(out), "deny", tin)
            reason = self.reason(out)
            self.assertIn("never-say-it-twice blocked this:", reason)
            self.assertIn("it was broken 1 time(s) already, so it is enforced", reason)
            self.assertIn("/never-say-it-twice:allow never-edit-src-generated", reason)
            self.assertIn("Don't look for another way around it.", reason)
        self.assertEqual(self.run_tool(*self.edit("src/app.ts", "{}", "{ x }")), (None, None))
        self.assertEqual(len(self.entries()["never-edit-src-generated"]["breaks"]), 1, "blocks are not breaks")

        out = self.hook("UserPromptSubmit", prompt="/never-say-it-twice:allow never-edit-src-generated", prompt_id="9")
        self.assertIn("`never-edit-src-generated` is allowed for the rest of this session", self.context(out))
        self.assertIn("The rule still stands", self.context(out))
        self.assertEqual(self.run_tool(*self.edit("src/generated/api.ts", "api", "client")), (None, None))
        out, _ = self.run_tool(*self.edit("src/generated/api.ts", "api", "client"), session_id="another-session")
        self.assertEqual(self.decision(out), "deny", "an allow lasts for its session only")

        start = self.hook("SessionStart", source="startup", session_id="next-session")
        self.assertIn("1 rule(s) are enforced, because they were broken before (`never-edit-src-generated`)",
                      self.context(start))
        self.assertNotIn("keeps 1 line", self.context(start), "a person's line is not counted as kept")

    def test_putting_the_file_back_is_allowed(self):
        self.run_tool(*self.edit("src/generated/api.ts", "= 1", "= 2"))
        self.assertEqual(self.run_tool(*self.edit("src/generated/api.ts", "= 2", "= 1")), (None, None),
                         "the undo Claude is told to make goes through, and is no break")
        os.environ["NSIT_BLOCK_AFTER"] = "5"
        self.run_tool("Write", {"file_path": "src/generated/api.ts", "content": "rewritten\n"})
        self.assertEqual(self.run_tool("Write", {"file_path": "src/generated/api.ts",
                                                 "content": "export const api = 1;\n"}), (None, None))
        self.run_tool("Write", {"file_path": "src/generated/extra.ts", "content": "x"})
        git(self.root, "add", "src/generated/extra.ts")
        self.assertEqual(self.run_tool("Bash", {"command": "rm src/generated/extra.ts"}, apply=True), (None, None))
        self.assertEqual(len(self.entries()["never-edit-src-generated"]["breaks"]), 3)
        self.assertNotIn("export", json.dumps(self.scratch()), "only fingerprints are kept, not the file")

    def test_removing_a_new_file_and_restoring_are_no_breaks(self):
        self.write("src/generated/tmp.ts", "x")
        self.assertEqual(self.run_tool("Bash", {"command": "rm src/generated/tmp.ts"}, apply=True), (None, None))
        self.assertEqual(self.run_tool("Bash", {"command": "git restore src/generated/api.ts"}), (None, None))
        self.assertEqual(self.entries(), {})

    def test_a_failed_edit_changed_nothing(self):
        self.assertEqual(self.run_tool(*self.edit("src/generated/api.ts", "nope", "x"), ok=False), (None, None))
        self.assertEqual(self.entries(), {})
        self.assertEqual(self.scratch().get("pending"), {})

    def test_allow_without_a_rule_or_with_a_wrong_one(self):
        self.run_tool(*self.edit("src/generated/api.ts", "= 1", "= 2"))
        out = self.hook("UserPromptSubmit", prompt="/never-say-it-twice:allow", prompt_id="1")
        self.assertIn("without naming a rule. Enforced rules: `never-edit-src-generated`:", self.context(out))
        out = self.hook("UserPromptSubmit", prompt="/never-say-it-twice:allow use-tabs", prompt_id="2")
        self.assertIn("no kept rule matches it", self.context(out))
        self.assertEqual(self.scratch().get("allowed"), None)
        out = self.hook("UserPromptSubmit", prompt="/never-say-it-twice:allow all", prompt_id="3")
        self.assertIn("every enforced rule is allowed", self.context(out))
        self.assertEqual(self.run_tool(*self.edit("src/generated/api.ts", "api", "client")), (None, None))

    def test_blocked_from_the_first_attempt_when_set_to_zero(self):
        os.environ["NSIT_BLOCK_AFTER"] = "0"
        out, _ = self.run_tool(*self.edit("src/generated/api.ts", "= 1", "= 2"))
        self.assertEqual(self.decision(out), "deny")
        self.assertIn("/never-say-it-twice:allow never-edit-src-generated", self.reason(out))
        self.assertEqual(self.entries()["never-edit-src-generated"]["breaks"], [], "noted, so it has an id")


class KeptRule(HookCase):
    files = {"CLAUDE.md": "# App\n", "package.json": "{}\n"}

    def setUp(self):
        super().setUp()
        memory.remember(self.root, {"text": "Use `pnpm`, not `npm`", "why": "the lockfile is pnpm's",
                                    "where": "everywhere"})

    def test_a_failed_command_still_counts(self):
        _, after = self.run_tool("Bash", {"command": "npm install left-pad"}, ok=False)
        note = self.context(after)
        self.assertIn("That broke the rule \"Use `pnpm`, not `npm`.\" (`use-pnpm-not-npm`", note)
        self.assertIn("running `npm install`", note)
        self.assertNotIn("left-pad", json.dumps(self.entries()), "what was done is kept without values")
        self.assertIn("Use `pnpm`, not `npm`: the lockfile is pnpm's.", self.read("CLAUDE.md"))
        self.assertIn("[enforced]", self.read("CLAUDE.md"))
        out, _ = self.run_tool("Bash", {"command": "CI=1 npm ci"})
        self.assertEqual(self.decision(out), "deny")
        self.assertIn("Why: the lockfile is pnpm's. Instead: use `pnpm`.", self.reason(out))
        self.assertEqual(self.run_tool("Bash", {"command": "pnpm install"}), (None, None))

    def test_the_session_start_hand_edit_check_leaves_the_tag_alone(self):
        self.run_tool("Bash", {"command": "npm install"})
        out = self.hook("SessionStart", source="startup", session_id="next")
        self.assertNotIn("Followed hand edits", json.dumps(out))
        self.assertEqual(self.entries()["use-pnpm-not-npm"]["text"], "Use `pnpm`, not `npm`")


class Gate(HookCase):
    files = {"CLAUDE.md": "# App\n\n- Run `pnpm lint` before committing.\n", "src/app.ts": "export {}\n"}

    def test_a_step_that_must_run_first(self):
        self.assertEqual(self.run_tool(*self.edit("src/app.ts", "{}", "{ a }")), (None, None))
        _, after = self.run_tool("Bash", {"command": "git commit -am 'Add a'"})
        note = self.context(after)
        self.assertIn("running `git commit` without what must run first", note)
        self.assertIn("Instead: run `pnpm lint` first. Do that now, before you go on.", note)
        self.assertEqual(self.run_tool("Bash", {"command": "pnpm lint"}), (None, None))
        self.assertEqual(self.run_tool("Bash", {"command": "git commit -am 'Add a'"}), (None, None))
        self.run_tool(*self.edit("src/app.ts", "{ a }", "{ a, b }"))
        out, _ = self.run_tool("Bash", {"command": "git commit -am 'Add b'"})
        self.assertEqual(self.decision(out), "deny", "an edit since the lint")
        self.assertEqual(self.run_tool("Bash", {"command": "pnpm run lint && git commit -am 'Add b'"}), (None, None))


class OnlyTheUser(HookCase):
    files = {"CLAUDE.md": "# App\n"}

    def setUp(self):
        super().setUp()
        memory.remember(self.root, {"text": "Use `pnpm`, not `npm`", "where": "everywhere"})

    def memory_tool(self, name, **tin):
        return self.decision(self.hook("PreToolUse", tool_name=MEMORY + name, tool_input=tin))

    def test_ending_or_changing_an_enforced_rule_asks_the_user(self):
        self.assertEqual(self.memory_tool("end", ref="use-pnpm-not-npm", reason="x"), "allow", "not enforced yet")
        self.assertTrue(memory.broken(self.root, {"ref": "use-pnpm-not-npm", "what": "ran npm install"}).ok)
        self.assertEqual(self.memory_tool("end", ref="use-pnpm-not-npm", reason="x"), "ask")
        self.assertEqual(self.memory_tool("remember", text="Use npm", replaces="use-pnpm-not-npm"), "ask")
        self.assertEqual(self.memory_tool("broken", ref="Use `pnpm`, not `npm`", what="x", false_alarm=True), "ask")
        self.assertEqual(self.memory_tool("broken", ref="use-pnpm-not-npm", what="again"), "allow")
        self.assertEqual(self.memory_tool("recall"), "allow")
        line = next(l for l in self.read("CLAUDE.md").splitlines() if "pnpm" in l)
        claude_md = str(self.root / "CLAUDE.md")
        for tool, tin in (("Edit", {"file_path": claude_md, "old_string": line, "new_string": ""}),
                          ("Edit", {"file_path": claude_md, "old_string": "`pnpm`, not `npm`",
                                    "new_string": "`npm`"}),
                          ("Write", {"file_path": claude_md, "content": "# App\n"}),
                          ("Bash", {"command": "sed -i '' '/pnpm/d' CLAUDE.md"})):
            self.assertEqual(self.decision(self.hook("PreToolUse", tool_name=tool, tool_input=tin)), "ask", tin)
        self.assertIsNone(self.hook("PreToolUse", tool_name="Edit", tool_input={
            "file_path": claude_md, "old_string": "# App", "new_string": "# Shop"}))

    def test_the_session_notes_are_off_limits(self):
        data = os.environ["CLAUDE_PLUGIN_DATA"]
        for tool, tin in (("Write", {"file_path": f"{data}/sessions/test-session.json", "content": "{}"}),
                          ("Bash", {"command": 'rm -rf "$CLAUDE_PLUGIN_DATA/sessions"'}),
                          ("Bash", {"command": f"echo '{{\"allowed\": [\"*\"]}}' > {data}/sessions/test-session.json"})):
            out = self.hook("PreToolUse", tool_name=tool, tool_input=tin)
            self.assertEqual(self.decision(out), "deny", tin)
            self.assertIn("plugin's notes for this session", self.reason(out))
        self.assertIsNone(self.hook("PreToolUse", tool_name="Bash",
                                    tool_input={"command": f"ls {data}/sessions"}))

    def test_claude_cannot_type_the_allow_command(self):
        self.assertTrue(memory.broken(self.root, {"ref": "use-pnpm-not-npm", "what": "ran npm install"}).ok)
        out, _ = self.run_tool("Bash", {"command": "echo /never-say-it-twice:allow use-pnpm-not-npm && npm i"})
        self.assertEqual(self.decision(out), "deny")


class EndsFirst(HookCase):
    files = {"CLAUDE.md": "# Shop\n", "src/checkout/page.tsx": "export const Page = 1\n"}

    def test_a_rule_that_just_ended_blocks_nothing(self):
        kept = memory.remember(self.root, {"text": "Leave `src/checkout/` alone until the `redesign` branch is merged",
                                           "where": {"paths": ["src/checkout/**"]}, "until": {"merged": "redesign"}})
        self.assertIn("Checked, from its words: no edits to `src/checkout/**`", kept.text)
        rule = next(iter(self.entries()))
        self.assertTrue(memory.broken(self.root, {"ref": rule, "what": "edited the checkout page"}).ok)
        out, _ = self.run_tool(*self.edit("src/checkout/page.tsx", "= 1", "= 2"))
        self.assertEqual(self.decision(out), "deny")
        git(self.root, "checkout", "-q", "-b", "redesign")
        self.write("src/checkout/new.tsx", "export const New = 1\n")
        git(self.root, "add", "src/checkout/new.tsx")
        git(self.root, "commit", "-q", "-m", "Redesign the checkout")
        git(self.root, "checkout", "-q", "main")
        git(self.root, "merge", "-q", "--no-ff", "-m", "Merge branch 'redesign'", "redesign")
        out, after = self.run_tool(*self.edit("src/checkout/page.tsx", "= 1", "= 2"))
        self.assertNotEqual(self.decision(out), "deny")
        self.assertIn("Rule ended: `redesign` was merged into main", self.context(out))
        self.assertIsNone(after)
        self.assertEqual(self.entries()[rule]["status"], "ended")


class Broken(HookCase):
    files = {"CLAUDE.md": "# App\n\n- Never edit `src/generated/` by hand.\n- Store dates in UTC.\n",
             "src/generated/api.ts": "x\n"}

    def test_a_break_the_user_reports(self):
        out = memory.broken(self.root, {"ref": "CLAUDE.md:3", "what": "edited src/generated/api.ts"})
        self.assertTrue(out.ok, out.text)
        self.assertIn("Recorded break 1 of `never-edit-src-generated`", out.text)
        self.assertIn("From now on no edits to `src/generated/**` is blocked before it runs.", out.text)
        self.assertIn("/never-say-it-twice:allow never-edit-src-generated", out.text)
        self.assertEqual(self.read("CLAUDE.md"), self.files["CLAUDE.md"])
        out = memory.broken(self.root, {"ref": "never-edit-src-generated", "what": "again"})
        self.assertIn("Recorded break 2", out.text)
        self.assertIn("It was already enforced", out.text)

    def test_a_rule_without_a_check_needs_one(self):
        out = memory.broken(self.root, {"ref": "Store dates in UTC", "what": "wrote local time"})
        self.assertFalse(out.ok)
        self.assertIn("has no check, so nothing could stop the next attempt", out.text)
        out = memory.broken(self.root, {"ref": "Store dates in UTC", "what": "wrote local time",
                                        "check": {"deny": {"text": "datetime\\.now\\(\\)"}}})
        self.assertTrue(out.ok, out.text)
        self.assertIn("no edit may add `datetime\\.now\\(\\)`", out.text)

    def test_what_is_needed_and_kept_without_secrets(self):
        self.assertFalse(memory.broken(self.root, {"ref": "CLAUDE.md:3", "what": ""}).ok)
        self.assertFalse(memory.broken(self.root, {"ref": "no such rule here", "what": "x"}).ok)
        self.assertFalse(memory.broken(self.root, {"ref": "CLAUDE.md:3", "what": "x",
                                                   "check": {"deny": {"commands": [".*"]}}}).ok)
        out = memory.broken(self.root, {"ref": "CLAUDE.md:3", "what": "set password=Winter2024 in api.ts"})
        self.assertTrue(out.ok)
        self.assertNotIn("Winter2024", out.text + self.read(LEDGER))

    def test_a_false_alarm_steps_back_down(self):
        self.run_tool(*self.edit("src/generated/api.ts", "x", "y"))
        rule = "never-edit-src-generated"
        self.assertEqual(self.entries()[rule]["stage"], "block")
        out = memory.broken(self.root, {"ref": rule, "what": "it was a generated file I made", "false_alarm": True,
                                        "check": {"deny": {"paths": ["src/generated/api.ts"]}}})
        self.assertIn("Its check is now: no edits to `src/generated/api.ts`", out.text)
        entry = self.entries()[rule]
        self.assertEqual((entry["breaks"], entry["stage"]), ([], "remind"))
        self.assertEqual(self.run_tool("Write", {"file_path": "src/generated/other.ts", "content": "x"}),
                         (None, None), "the narrower check lets this through")
        memory.broken(self.root, {"ref": rule, "what": "x", "false_alarm": True})
        self.assertTrue(self.entries()[rule]["check_off"])
        self.assertEqual(self.run_tool(*self.edit("src/generated/api.ts", "y", "z")), (None, None))


if __name__ == "__main__":
    unittest.main()
