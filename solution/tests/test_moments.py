"""Job 3, finished: rules shown at their moment (a task, a command, the end of a turn), and the Stop net."""

from helpers import ProjectCase, run_plugin
from test_enforce import HookCase

import json
import unittest

from nsit import memory, moments, textsim, tidy
from nsit.ledger import Ledger

LINT_RULE = {"text": "Run `pnpm lint` before committing", "why": "CI rejects lint errors", "kind": "rule",
             "where": {"before": ["^git commit"]}}
FILES = {"CLAUDE.md": "# Shop\n", "src/app.ts": "export const a = 1\n", "db/migrations/0001_init.sql": "create table t;\n",
         "package.json": json.dumps({"scripts": {"lint": "eslint .", "test": "vitest run"}}) + "\n"}


class Checkpoint(HookCase):
    files = FILES

    def keep(self, args):
        out = memory.remember(self.root, args)
        self.assertTrue(out.ok, out.text)
        return out

    def breaks(self, key):
        return len(self.entries()[key].get("breaks") or [])

    def test_the_first_commit_is_held_with_the_rule_and_is_not_a_break(self):
        out = self.keep(LINT_RULE)
        self.assertIn("Shown once per session: at the first command matching `^git commit`, which is held once as a "
                      "checkpoint.", out.text)
        key = next(iter(self.entries()))
        self.run_tool(*self.edit("src/app.ts", "a = 1", "a = 2"))
        before, _ = self.run_tool("Bash", {"command": "git commit -am 'wip'"})
        self.assertEqual(self.decision(before), "deny")
        reason = self.reason(before)
        self.assertTrue(reason.startswith(f"never-say-it-twice checkpoint, not a broken rule: before `git commit`, this "
                                          f"project keeps `{key}`: \"Run `pnpm lint` before committing: CI rejects lint "
                                          "errors. (Test Person, 2026-12-10)\""), reason)
        self.assertIn("Not done yet: `pnpm lint` must run before `git commit`, after the last edit.", reason)
        self.assertIn("From now on this counts as breaking the rule.", reason)
        self.assertEqual(self.breaks(key), 0)
        self.run_tool("Bash", {"command": "pnpm lint"})
        self.assertEqual(self.run_tool("Bash", {"command": "git commit -am 'wip'"})[0], None)
        self.run_tool(*self.edit("src/app.ts", "a = 2", "a = 3"))
        before, after = self.run_tool("Bash", {"command": "git commit -am 'more'"})
        self.assertIsNone(before, "seen now: the first break goes through with a reminder")
        self.assertIn("broke", self.context(after))
        self.assertEqual(self.breaks(key), 1)

    def test_a_gate_already_met_is_not_held(self):
        self.keep(LINT_RULE)
        self.run_tool(*self.edit("src/app.ts", "a = 1", "a = 2"))
        self.run_tool("Bash", {"command": "pnpm lint"})
        self.assertEqual(self.run_tool("Bash", {"command": "git commit -am 'wip'"}), (None, None))
        self.assertEqual(self.run_tool("Bash", {"command": "pnpm lint && git commit -am 'x'"}), (None, None))

    def test_a_rule_without_a_requirement_is_held_once_a_session(self):
        self.keep({"text": "Before deploying, tell the user which branch is live", "kind": "rule",
                   "where": {"before": ["^make deploy"]}})
        before, _ = self.run_tool("Bash", {"command": "make deploy"})
        self.assertIn("tell the user which branch is live", self.reason(before))
        self.assertIn("Take it into account, then run the command again: it is shown once per session.",
                      self.reason(before))
        self.assertEqual(self.run_tool("Bash", {"command": "make deploy"})[0], None)
        self.assertEqual(self.decision(self.run_tool("Bash", {"command": "make deploy"}, session_id="other")[0]), "deny")
        self.hook("SessionStart", source="compact")
        self.assertEqual(self.decision(self.run_tool("Bash", {"command": "make deploy"})[0]), "deny",
                         "shown again after /compact")

    def test_an_unseen_task_rule_is_shown_before_it_counts(self):
        self.keep({"text": "Never edit an old migration; add a new one", "kind": "rule",
                   "where": {"tasks": ["migration"]}, "check": {"deny": {"paths": ["db/migrations/0001_*.sql"]}}})
        key = next(iter(self.entries()))
        before, _ = self.run_tool(*self.edit("db/migrations/0001_init.sql", "table t", "table t2"))
        self.assertIn("checkpoint, not a broken rule: this project keeps", self.reason(before))
        self.assertIn("this would break it: editing `db/migrations/0001_init.sql`", self.reason(before))
        self.assertEqual(self.breaks(key), 0)
        before, after = self.run_tool(*self.edit("db/migrations/0001_init.sql", "table t", "table t2"))
        self.assertIsNone(before)
        self.assertEqual(self.breaks(key), 1)

    def test_a_rule_in_claude_md_is_not_held(self):
        self.write("CLAUDE.md", "# Shop\n\n- Run `pnpm lint` before committing.\n")
        self.run_tool(*self.edit("src/app.ts", "a = 1", "a = 2"))
        before, after = self.run_tool("Bash", {"command": "git commit -am 'wip'"})
        self.assertIsNone(before, "Claude has read it: a first break gets a reminder, as in job 6")
        self.assertIn("broke", self.context(after))


class Tasks(HookCase):
    files = FILES

    def test_a_prompt_naming_the_task_gets_its_rules_once(self):
        memory.remember(self.root, {"text": "Never edit an old migration; add a new one", "why": "they ran in prod",
                                    "kind": "rule", "where": {"tasks": ["migration", "schema"]}})
        key = next(iter(self.entries()))
        out = self.hook("UserPromptSubmit", prompt="Write a migration that adds created_at", prompt_id="p1")
        text = self.context(out)
        self.assertIn(f"This prompt is about migration, and the project keeps rules for that kind of task: `{key}`: "
                      "\"Never edit an old migration; add a new one: they ran in prod. (Test Person, 2026-12-10)\"", text)
        self.assertIsNone(self.hook("UserPromptSubmit", prompt="and another migration", prompt_id="p2"))
        self.assertIsNone(self.hook("UserPromptSubmit", prompt="fix the login page", session_id="other"))
        self.assertIn(key, self.context(self.hook("UserPromptSubmit", prompt="we are migrating the users table",
                                                  session_id="third")))

    def test_task_words_in_their_forms(self):
        entry = {"where": {"tasks": ["migration", "test", "database schema"]}}
        for prompt, words in (("write a migration", ["migration"]), ("we are migrating users", ["migration"]),
                              ("run the tests", ["test"]), ("testimony", []), ("the database schema", ["database schema"]),
                              ("the schema", []), ("fix the login page", [])):
            self.assertEqual(moments.triggered(entry, prompt), words, prompt)


class StopNet(HookCase):
    files = FILES

    def stop(self, prompt_id, active=False, sid="test-session"):
        return self.hook("Stop", prompt_id=prompt_id, stop_hook_active=active, last_assistant_message="done",
                         session_id=sid)

    def test_a_clear_signal_and_nothing_kept_sends_claude_back_once(self):
        self.hook("UserPromptSubmit", prompt="From now on, always use tabs in this repo.", prompt_id="p1")
        out = self.stop("p1")
        self.assertEqual(out["decision"], "block")
        self.assertIn("The user's message had \"from now on\" in it, and nothing was kept this turn.", out["reason"])
        self.assertIn("If not, just end your turn: don't mention this check or say that there was nothing to keep.",
                      out["reason"])
        self.assertIsNone(self.stop("p1", active=True))
        self.assertIsNone(self.stop("p1"), "once")

    def test_plain_requests_get_the_nudge_at_most_never_the_net(self):
        plain = ("The cart always shows the wrong total, can you look?", "Checkout never loads on Safari. Any idea why?",
                 "The spinner keeps going until I refresh the page.", "No, the total is still wrong after your change.",
                 "Remember to update the changelog when you fix the cart.", "Do you remember when this test broke?",
                 "No, we still see the bug on staging.", "How many times does the retry loop run?",
                 "Wait until the deploy finishes, then check the logs.", "The next time I run it, it fails.",
                 "No, never mind the header, fix the footer.")
        for n, prompt in enumerate(plain):
            self.hook("UserPromptSubmit", prompt=prompt, prompt_id=f"plain{n}")
            self.assertIsNone(self.stop(f"plain{n}"), prompt)
        nudged = self.hook("UserPromptSubmit", prompt=plain[0], prompt_id="again")
        self.assertIn("this message may hold something to keep", self.context(nudged), "the quiet nudge stays")
        clear = ("Remember: we deploy on Fridays only.", "We've decided to drop Node 16.", "No, we use pnpm in this repo.",
                 "That's not how we do it here.", "I already told you not to edit generated files.",
                 "Next time, ask before deleting files.", "Please don't do that again.")
        for n, prompt in enumerate(clear):
            self.hook("UserPromptSubmit", prompt=prompt, prompt_id=f"clear{n}")
            self.assertEqual((self.stop(f"clear{n}") or {}).get("decision"), "block", prompt)

    def test_no_net_when_a_memory_tool_ran_or_the_signal_was_weak(self):
        self.hook("UserPromptSubmit", prompt="Never commit straight to main.", prompt_id="p1")
        self.hook("PreToolUse", tool_name="mcp__plugin_never-say-it-twice_memory__remember", prompt_id="p1",
                  tool_input={"text": "x"})
        self.assertIsNone(self.stop("p1"))
        self.hook("UserPromptSubmit", prompt="btw, let's use the new client because it retries", prompt_id="p2")
        self.assertIsNone(self.stop("p2"))
        self.hook("UserPromptSubmit", prompt="always add a test", prompt_id="p3")
        self.assertIsNone(self.stop("p4"), "another turn")

    def test_a_rule_for_the_end_of_a_turn_needs_its_command(self):
        out = memory.remember(self.root, {"text": "Run `npm test` before you finish", "kind": "rule",
                                          "where": {"at": "stop"}})
        self.assertIn("before Claude finishes a turn that changed files", out.text)
        key = next(iter(self.entries()))
        self.assertIsNone(self.stop("p0"), "no files changed")
        self.run_tool(*self.edit("src/app.ts", "a = 1", "a = 2"), prompt_id="p1")
        out = self.stop("p1")
        self.assertIn(f"Before you finish: this project keeps `{key}`", out["reason"])
        self.assertIn("Not done yet: `npm test` must run before Claude finishes a turn that changed files, after the "
                      "last edit. Do it now, or tell the user why not.", out["reason"])
        self.assertIsNone(self.stop("p1", active=True))
        self.run_tool("Bash", {"command": "npm test"}, prompt_id="p1")
        self.assertIsNone(self.stop("p1"))
        self.assertIsNone(self.stop("p2"), "a turn that changed nothing")

    def test_a_rule_for_the_end_of_a_turn_without_a_command_is_shown_once(self):
        memory.remember(self.root, {"text": "Before you finish, list the files you changed", "kind": "rule",
                                    "where": {"at": "stop"}})
        self.run_tool(*self.edit("src/app.ts", "a = 1", "a = 2"), prompt_id="p1")
        out = self.stop("p1")
        self.assertIn("list the files you changed", out["reason"])
        self.assertIn("Check your work against it, then finish.", out["reason"])
        self.run_tool(*self.edit("src/app.ts", "a = 2", "a = 3"), prompt_id="p2")
        self.assertIsNone(self.stop("p2"))

    def test_a_gate_without_before_is_only_for_the_end_of_a_turn(self):
        out = memory.remember(self.root, {"text": "Tests pass before you say done", "kind": "rule",
                                          "where": {"at": "stop"}, "check": {"gate": {"ran": "pytest"}}})
        self.assertTrue(out.ok, out.text)
        self.assertIn("before Claude finishes a turn that changed files, `pytest` must run after the last edit", out.text)
        out = memory.remember(self.root, {"text": "Lint before you push", "kind": "rule", "where": "everywhere",
                                          "check": {"gate": {"ran": "make lint"}}, "new": True})
        self.assertFalse(out.ok)
        self.assertIn("gate.before", out.text)


class Tidy(ProjectCase):
    files = {"package.json": json.dumps({"scripts": {"lint": "eslint ."}}) + "\n", "src/legacy/old.js": "x\n",
             "src/app.ts": "export {}\n",
             "CLAUDE.md": "# Shop\n\n- Dates are stored in UTC.\n- In `src/legacy/` use callbacks, not async/await.\n"
                          "- Format with `npm run format`.\n- dates are stored in utc\n"}

    def test_the_report_names_what_could_be_cleaner(self):
        rep = tidy.report(self.root, Ledger(self.root))
        self.assertEqual([(a.where, b.where) for a, b in rep.duplicates], [("CLAUDE.md:3", "CLAUDE.md:6")])
        self.assertEqual([(i.where, f) for i, f in rep.folder_lines], [("CLAUDE.md:4", "src/legacy")])
        self.assertEqual([f.old for f in rep.stale], ["npm run format"])
        text = tidy.tidy_report(self.root).text
        self.assertIn("1. Said twice: CLAUDE.md:3 \"Dates are stored in UTC.\", written by hand and CLAUDE.md:6", text)
        self.assertIn("Names a folder but applies everywhere: CLAUDE.md:4", text)
        self.assertIn("Points at nothing: CLAUDE.md:5 names `npm run format`", text)
        self.assertIn("change nothing until they agree", text)
        self.assertEqual(self.read("CLAUDE.md"), self.files["CLAUDE.md"], "the report changes nothing")

    def test_the_lint_at_session_start_is_one_quiet_line(self):
        line = tidy.lint(self.root, Ledger(self.root))
        self.assertEqual(line, "The instruction files could be cleaner (1 line(s) said twice; 1 folder line(s) in "
                               "CLAUDE.md). Don't bring it up unprompted; if the user works on the instructions or "
                               "asks, offer /never-say-it-twice:tidy.")
        done = run_plugin("hook", "SessionStart", stdin=json.dumps({"session_id": "s", "cwd": str(self.root),
                                                                     "source": "startup"}))
        self.assertIn("could be cleaner", done.stdout)

    def test_pairs_that_say_the_same_or_the_opposite(self):
        same = (("Use `pnpm`, not `npm`.", "Always use `pnpm` instead of `npm`."),
                ("Dates are stored in UTC.", "Store all dates in UTC."),
                ("Always run `pnpm lint` before committing.", "Run `pnpm lint` before you commit."))
        opposed = (("Use tabs for indentation.", "Don't use tabs for indentation."),
                   ("Use `jest` for tests.", "Don't use `jest`; use `vitest`."),
                   ("Commit straight to `main`.", "Never commit straight to `main`."),
                   ("Use spaces, not tabs.", "Use tabs for indentation."),
                   ("Prefer `vitest` over `jest`.", "Use `jest` for tests."))
        apart = (("Run `npm test` before committing.", "Run `npm run lint` before committing."),
                 ("Never use `any` in TypeScript.", "Use TypeScript strict mode."),
                 ("Use `jest` for unit tests, not for e2e tests.", "Write e2e tests with `playwright`."),
                 ("Don't commit secrets.", "Commit the lockfile."), ("Never push to `main`.", "Push feature branches often."),
                 ("Use `pnpm`, not `npm`.", "Use tabs for indentation."), ("Run tests before committing.", "Run lint first."),
                 ("Never edit files in `db/migrations/`.", "Add new migrations in `db/migrations/`."))
        for pairs, want in ((same, "same"), (opposed, "opposed"), (apart, "")):
            for a, b in pairs:
                self.assertEqual((textsim.relation(a, b), textsim.relation(b, a)), (want, want), (a, b))
        self.write("CLAUDE.md", "# Shop\n\n" + "".join(f"- {a}\n- {b}\n" for a, b in same + opposed[:2]))
        rep = tidy.report(self.root, Ledger(self.root))
        self.assertEqual((len(rep.duplicates), len(rep.overlaps)), (3, 2))
        self.assertIn("May disagree: CLAUDE.md:9 \"Use tabs for indentation.\", written by hand and CLAUDE.md:10",
                      tidy.text(rep))

    def test_a_folder_line_the_user_confirmed_is_not_reported_again(self):
        self.write("CLAUDE.md", "# Shop\n")
        refused = memory.remember(self.root, {"text": "Never import from `src/legacy/` in new code", "kind": "rule",
                                              "where": {"everywhere": True}})
        self.assertIn("confirm_scope: true", refused.text)
        out = memory.remember(self.root, {"text": "Never import from `src/legacy/` in new code", "kind": "rule",
                                          "where": {"everywhere": True}, "confirm_scope": True})
        self.assertTrue(out.ok, out.text)
        self.assertEqual(tidy.report(self.root, Ledger(self.root)).folder_lines, [])
        self.assertEqual(tidy.lint(self.root, Ledger(self.root)), "")

    def test_a_clean_project_has_nothing_to_tidy(self):
        self.write("CLAUDE.md", "# Shop\n\n- Dates are stored in UTC.\n")
        self.assertTrue(tidy.tidy_report(self.root).text.startswith("Nothing to tidy"))
        self.assertEqual(tidy.lint(self.root, Ledger(self.root)), "")


if __name__ == "__main__":
    unittest.main()
