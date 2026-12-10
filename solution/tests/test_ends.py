"""End conditions on throwaway git repos: real branches and merges, dates, paths, reviews."""

from helpers import TODAY, ProjectCase, git, run_plugin

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from nsit import ends, memory
from nsit.ledger import Ledger

LEDGER = ".claude/never-say-it-twice/ledger.json"
RULE = "Leave the checkout page alone"


class EndsCase(ProjectCase):
    files = {"CLAUDE.md": "# Shop\n", "src/checkout/page.tsx": "export const Page = 1\n", "src/app.ts": "export {}\n"}

    def commit(self, rel, text, message):
        self.write(rel, text)
        git(self.root, "add", "--", rel)
        git(self.root, "commit", "-q", "-m", message)

    def branch_with_work(self, name="redesign", commits=1):
        git(self.root, "checkout", "-q", "-b", name)
        for i in range(commits):
            self.commit(f"src/checkout/new{i}.tsx", f"export const New{i} = {i}\n", f"Redesign step {i}")
        git(self.root, "checkout", "-q", "main")

    def keep(self, until, text=RULE):
        return memory.remember(self.root, {"text": text, "why": "the redesign rewrites it", "new": True,
                                           "where": {"everywhere": True}, "until": until})

    def check(self, thorough=True):
        ledger = Ledger(self.root)
        report = ends.check(self.root, ledger, thorough=thorough)
        if report.changed:
            ledger.save()
        return report

    def entry(self, i=0):
        return json.loads(self.read(LEDGER))["entries"][i]

    def reasons(self, report):
        return sorted(why for _, why, _ in report.ended)


class Merged(EndsCase):
    def test_a_rule_ends_when_its_branch_is_merged(self):
        self.branch_with_work()
        out = self.keep({"merged": "redesign"})
        self.assertTrue(out.ok, out.text)
        self.assertEqual(self.entry()["until"]["own_commits_when_said"], 1)
        self.assertFalse(self.check().ended)
        self.assertIn(RULE, self.read("CLAUDE.md"))

        git(self.root, "merge", "-q", "--no-ff", "-m", "Merge branch 'redesign'", "redesign")
        report = self.check()
        self.assertEqual(len(report.ended), 1)
        self.assertNotIn(RULE, self.read("CLAUDE.md"))
        entry = self.entry()
        self.assertEqual(entry["status"], "ended")
        self.assertRegex(entry["ended_because"], r"^`redesign` was merged into main in [0-9a-f]{12}$")
        self.assertIn("Rule ended: `redesign` was merged into main", report.notes()[0])
        self.assertIn("Its line was removed from CLAUDE.md", report.notes()[0])
        self.assertIn("rule `leave-checkout-page-alone` ended", report.notice())
        ledger_text = self.read(LEDGER)
        self.assertNotRegex(ledger_text, r"[0-9a-f]{40}", "only short hashes are kept")
        self.assertNotIn("[secret removed]", ledger_text)
        self.assertFalse(self.check().ended, "an ended rule is told once")

    def test_a_fast_forward_merge_counts(self):
        self.branch_with_work(commits=2)
        self.keep({"merged": "redesign"})
        git(self.root, "merge", "-q", "--ff-only", "redesign")
        self.assertEqual(len(self.check().ended), 1)

    def test_a_branch_without_commits_of_its_own_is_not_merged(self):
        git(self.root, "branch", "redesign")
        self.assertTrue(self.keep({"merged": "redesign"}).ok)
        self.assertFalse(self.check().ended)
        self.commit("src/app.ts", "export const other = 1\n", "Unrelated work on main")
        git(self.root, "branch", "-f", "redesign", "main")
        self.assertFalse(self.check().ended, "catching up with main is not a merge")

        git(self.root, "checkout", "-q", "redesign")
        self.commit("src/checkout/new.tsx", "export const New = 1\n", "Start the redesign")
        git(self.root, "checkout", "-q", "main")
        self.assertFalse(self.check(thorough=False).ended)
        self.assertEqual(self.entry()["until"]["own_commits_seen"], 1)
        git(self.root, "merge", "-q", "redesign")
        self.assertEqual(len(self.check().ended), 1)

    def test_a_branch_that_does_not_exist_yet(self):
        out = self.keep({"merged": "redesign"})
        self.assertTrue(out.ok, out.text)
        self.assertIn("There is no branch `redesign` yet", out.text)
        self.assertFalse(self.check().ended)
        self.branch_with_work()
        self.check(thorough=False)
        git(self.root, "merge", "-q", "redesign")
        self.assertEqual(len(self.check().ended), 1)

    def test_merged_then_deleted(self):
        self.branch_with_work()
        self.keep({"merged": "redesign"})
        git(self.root, "merge", "-q", "--no-ff", "-m", "Merge branch 'redesign'", "redesign")
        git(self.root, "branch", "-q", "-d", "redesign")
        self.assertEqual(self.reasons(self.check()), ["`redesign` was merged into main and deleted"])

    def test_a_squash_merge_counts(self):
        self.branch_with_work(commits=2)
        self.keep({"merged": "redesign"})
        git(self.root, "merge", "-q", "--squash", "redesign")
        git(self.root, "commit", "-q", "-m", "Redesign the checkout")
        self.assertFalse(self.check(thorough=False).ended, "the quick check skips squash merges")
        self.assertRegex(self.reasons(self.check())[0], r"^`redesign` was squash-merged into main in [0-9a-f]{12}$")

    def test_a_rebase_merge_counts(self):
        self.branch_with_work(commits=2)
        self.keep({"merged": "redesign"})
        self.commit("src/app.ts", "export const other = 2\n", "Other work on main")
        git(self.root, "cherry-pick", "main..redesign")
        self.assertEqual(self.reasons(self.check()), ["`redesign` was rebased onto main"])

    def test_into_another_branch(self):
        git(self.root, "branch", "release")
        self.branch_with_work()
        self.keep({"merged": "redesign", "into": "release"})
        git(self.root, "merge", "-q", "redesign")
        self.assertFalse(self.check().ended, "merged into main, not release")
        git(self.root, "checkout", "-q", "release")
        git(self.root, "merge", "-q", "redesign")
        git(self.root, "checkout", "-q", "main")
        self.assertRegex(self.reasons(self.check())[0], r"^`redesign` was merged into release in ")

    def test_a_merge_on_the_remote_counts_once_fetched(self):
        self.branch_with_work()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        remote, other = Path(tmp.name) / "origin.git", Path(tmp.name) / "other"
        subprocess.run(["git", "clone", "-q", "--bare", str(self.root), str(remote)], check=True)
        git(self.root, "remote", "add", "origin", str(remote))
        git(self.root, "fetch", "-q", "origin")
        self.keep({"merged": "redesign"})

        subprocess.run(["git", "clone", "-q", str(remote), str(other)], check=True)
        git(other, "config", "user.name", "Teammate")
        git(other, "config", "user.email", "teammate@localhost")
        git(other, "merge", "-q", "--no-ff", "-m", "Merge pull request #7 from team/redesign", "origin/redesign")
        git(other, "push", "-q", "origin", "main")
        self.assertFalse(self.check().ended, "not fetched yet")
        git(self.root, "fetch", "-q", "origin")
        self.assertEqual(len(self.check().ended), 1)

    def test_a_pull_request_number(self):
        self.keep({"merged": "#12"})
        self.commit("src/app.ts", "export const a = 1\n", "Fix the cart, see #12")
        self.commit("src/app.ts", "export const a = 2\n", "Tidy the header (#123)")
        self.assertFalse(self.check().ended, "a mention is not a merge")
        self.commit("src/app.ts", "export const a = 3\n", "Redesign checkout (#12)")
        self.assertRegex(self.reasons(self.check())[0], r"^#12 was merged into main in [0-9a-f]{12}$")


class OtherConditions(EndsCase):
    def test_a_date_ends_the_day_after(self):
        late = self.keep({"date": "2026-12-09"})
        self.assertFalse(late.ok)
        self.assertIn("already passed", late.text)
        self.assertTrue(self.keep({"date": TODAY}).ok)
        self.assertFalse(self.check().ended)
        os.environ["NSIT_TODAY"] = "2026-12-11"
        self.assertEqual(self.reasons(self.check()), [f"its end date, {TODAY}, has passed"])

    def test_paths_that_appear_or_go(self):
        refused = self.keep({"gone": "src/legacy/"})
        self.assertFalse(refused.ok)
        self.assertIn("already gone", refused.text)
        self.assertFalse(self.keep({"exists": "src/checkout/page.tsx"}).ok)

        self.commit("src/legacy/cart.js", "module.exports = {}\n", "Legacy cart")
        self.assertTrue(self.keep({"gone": "src/legacy/"}, text="Keep callbacks in the legacy cart").ok)
        self.assertTrue(self.keep({"exists": "src/checkout/v2/*.tsx"}, text="Fix checkout bugs in the old page").ok)
        self.assertFalse(self.check().ended)
        git(self.root, "rm", "-q", "-r", "src/legacy")
        self.write("src/checkout/v2/page.tsx", "export const Page = 2\n")
        self.assertEqual(self.reasons(self.check()), ["`src/checkout/v2/*.tsx` now exists", "`src/legacy/` is gone"])

    def test_text_in_a_file_and_a_word_in_the_code(self):
        self.commit("src/auth.ts", "export const legacyAuth = true\n", "Auth")
        self.assertTrue(self.keep({"gone": "legacyAuth"}, text="Call legacyAuth for admin logins").ok)
        self.assertTrue(self.keep({"exists": "src/auth.ts: newAuth"}, text="Keep sessions short for now").ok)
        self.assertFalse(self.check().ended, "the rule's own line names legacyAuth, and that doesn't count")
        self.write("src/auth.ts", "export const newAuth = true\n")
        self.assertEqual(self.reasons(self.check()), ["`legacyAuth` is gone", "`src/auth.ts: newAuth` now exists"])

    def test_manual_asks_once_on_its_review_date(self):
        self.keep({"manual": "the client signs off"})
        self.assertFalse(self.check().reviews)
        os.environ["NSIT_TODAY"] = "2026-12-24"
        first = self.check()
        self.assertEqual(len(first.reviews), 1)
        self.assertIn("Ask the user once whether it still holds", first.notes()[0])
        self.assertFalse(self.check().reviews, "asked once")
        self.assertEqual(self.entry()["status"], "active", "only a person ends it")


class Hooks(EndsCase):
    def hook(self, event, **data):
        data.setdefault("session_id", "ends-session")
        data.setdefault("cwd", str(self.root))
        data["hook_event_name"] = event
        done = run_plugin("hook", event, stdin=json.dumps(data))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stderr, "")
        return json.loads(done.stdout) if done.stdout.strip() else None

    def bash(self, command):
        return self.hook("PostToolUse", tool_name="Bash", tool_input={"command": command},
                         tool_response={"stdout": "", "stderr": "", "interrupted": False})

    def test_a_merge_in_bash_ends_the_rule_right_away(self):
        self.branch_with_work()
        self.keep({"merged": "redesign"})
        self.hook("SessionStart", source="startup")
        self.assertIsNone(self.bash("git status"))
        git(self.root, "merge", "-q", "--no-ff", "-m", "Merge branch 'redesign'", "redesign")
        out = self.bash("git merge --no-ff redesign")
        self.assertIn("Rule ended: `redesign` was merged into main", out["hookSpecificOutput"]["additionalContext"])
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        self.assertIn("rule `leave-checkout-page-alone` ended", out["systemMessage"])
        self.assertNotIn(RULE, self.read("CLAUDE.md"))
        self.assertIsNone(self.bash("git log -1"), "told once")

    def test_session_start_and_prompts_end_rules_too(self):
        self.keep({"date": TODAY})
        self.keep({"manual": "the client signs off"}, text="Show prices without tax for now")
        self.assertNotIn("Rule ended", json.dumps(self.hook("SessionStart", source="startup")))
        os.environ["NSIT_TODAY"] = "2026-12-11"
        out = self.hook("UserPromptSubmit", prompt="what's next?", prompt_id="p1")
        self.assertIn("its end date, 2026-12-10, has passed", out["hookSpecificOutput"]["additionalContext"])
        self.assertIn("systemMessage", out)
        os.environ["NSIT_TODAY"] = "2026-12-24"
        out = self.hook("SessionStart", source="startup")
        self.assertIn("Review due: `show-prices-without-tax`", out["hookSpecificOutput"]["additionalContext"])
        self.assertIsNone(self.hook("UserPromptSubmit", prompt="ok", prompt_id="p2"), "asked once")


if __name__ == "__main__":
    unittest.main()
