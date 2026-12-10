"""remember, recall and end on a throwaway project: what lands where, and what is refused."""

from helpers import TODAY, ProjectCase, fake, line_of

import json
import os
import unittest

from nsit import memory, sync
from nsit.ledger import Ledger
from nsit.instructions import BLOCK_END, BLOCK_START, RULES_MARK

HUMAN_CLAUDE_MD = """# Shop

Build with `npm run build`.

## Testing
- Tests use Jest (`npm test`).
- Keep fixtures small and readable.
"""


def ledger(case):
    return json.loads(case.read(".claude/never-say-it-twice/ledger.json"))


class Remember(ProjectCase):
    files = {
        "CLAUDE.md": HUMAN_CLAUDE_MD,
        "src/legacy/cart.js": "module.exports = {}\n",
        "src/app/index.ts": "export {}\n",
        "db/migrations/001_init.sql": "create table t();\n",
        "package.json": '{"scripts": {"test": "jest"}}\n',
    }

    def remember(self, **args):
        return memory.remember(self.root, args)

    def test_decision_said_in_passing_lands_in_claude_md_with_who_when_why(self):
        out = self.remember(text="Store and compare dates in UTC", why="reports compare data across time zones",
                            kind="decision", said_by="Maria", where={"everywhere": True})
        self.assertTrue(out.ok, out.text)
        text = self.read("CLAUDE.md")
        self.assertTrue(text.startswith(HUMAN_CLAUDE_MD.rstrip("\n")), "human part untouched")
        self.assertIn(BLOCK_START, text)
        self.assertIn(BLOCK_END, text)
        self.assertIn("## Agreed in this project", text)
        self.assertIn("- Store and compare dates in UTC: reports compare data across time zones. "
                      f"(Maria via Test Person, {TODAY})", text)
        entry = ledger(self)["entries"][0]
        self.assertEqual(entry["said_by"], "Maria")
        self.assertEqual(entry["noted_by"], "Test Person")
        self.assertEqual(entry["said_on"], TODAY)
        self.assertEqual(entry["home"], "CLAUDE.md")
        self.assertEqual(entry["status"], "active")

    def test_lessons_get_their_own_section(self):
        self.remember(text="Use pnpm, never npm", why="the lockfile is pnpm-lock.yaml", where="everywhere")
        # It overlaps the hand-written "Tests use Jest" line, so it is kept only once Claude says it is new.
        out = self.remember(text="Run unit tests with `pnpm test:unit`", why="`pnpm test` also needs Docker",
                            kind="lesson", where="everywhere")
        self.assertFalse(out.ok)
        self.assertIn("CLAUDE.md:6", out.text)
        self.remember(text="Run unit tests with `pnpm test:unit`", why="`pnpm test` also needs Docker",
                      kind="lesson", where="everywhere", new=True)
        text = self.read("CLAUDE.md")
        agreed = line_of(text, "## Agreed in this project")
        lessons = line_of(text, "## How this project really works")
        self.assertLess(agreed, lessons)
        self.assertIn(f"(learned {TODAY})", text)
        self.assertLess(line_of(text, "Use pnpm"), lessons)
        self.assertGreater(line_of(text, "pnpm test:unit"), lessons)

    def test_saying_it_twice_adds_nothing(self):
        self.remember(text="Use pnpm, never npm", where="everywhere")
        out = self.remember(text="Never use npm; use pnpm", where="everywhere")
        self.assertTrue(out.ok)
        self.assertIn("Already kept", out.text)
        self.assertEqual(self.read("CLAUDE.md").count("pnpm"), 1)
        self.assertEqual(len(ledger(self)["entries"]), 1)

    def test_saying_it_again_later_refreshes_the_date(self):
        self.remember(text="Use pnpm, never npm", where="everywhere")
        os.environ["NSIT_TODAY"] = "2026-12-12"
        out = self.remember(text="never use npm, use pnpm", where="everywhere")
        self.assertIn("Its date is now 2026-12-12", out.text)
        self.assertIn("(Test Person, 2026-12-12)", self.read("CLAUDE.md"))
        self.assertEqual(ledger(self)["entries"][0]["history"][-1]["event"], "said again")

    def test_a_line_a_person_wrote_counts_as_a_duplicate_too(self):
        out = self.remember(text="Keep fixtures small and readable", where="everywhere")
        self.assertIn("Already kept as CLAUDE.md:7", out.text)
        self.assertFalse(self.exists(".claude/never-say-it-twice/ledger.json"))

    def test_conflict_stops_until_claude_says_what_it_replaces(self):
        out = self.remember(text="Tests use Vitest now (`npx vitest`)", why="we moved off Jest", where="everywhere")
        self.assertFalse(out.ok)
        self.assertIn("CLAUDE.md:6", out.text)
        self.assertNotIn("Vitest", self.read("CLAUDE.md"))

        out = self.remember(text="Tests use Vitest now (`npx vitest`)", why="we moved off Jest",
                            where="everywhere", replaces="CLAUDE.md:6")
        self.assertTrue(out.ok, out.text)
        text = self.read("CLAUDE.md")
        self.assertEqual(line_of(text, "Vitest"), 6, "replaced in place")
        self.assertNotIn("Jest (`npm test`)", text)
        self.assertNotIn(BLOCK_START, text, "nothing added to the plugin block")
        entries = {e["id"]: e for e in ledger(self)["entries"]}
        old = next(e for e in entries.values() if e["status"] == "replaced")
        new = next(e for e in entries.values() if e["status"] == "active")
        self.assertEqual(old["source"], "written by hand")
        self.assertEqual(old["replaced_by"], new["id"])
        self.assertEqual(new["replaces"], old["id"])
        self.assertIn("Jest", old["text"])

    def test_new_true_keeps_a_separate_rule(self):
        out = self.remember(text="Tests that touch the network go in `tests/e2e`", where="everywhere", new=True,
                            confirm_scope=True)
        self.assertTrue(out.ok, out.text)

    def test_replacing_a_kept_entry_by_id(self):
        self.remember(text="Deploy on Fridays only", where="everywhere")
        first = ledger(self)["entries"][0]["id"]
        out = self.remember(text="Deploy on Thursdays only", why="Friday deploys broke weekends",
                            where="everywhere", replaces=first)
        self.assertTrue(out.ok, out.text)
        text = self.read("CLAUDE.md")
        self.assertIn("Thursdays", text)
        self.assertNotIn("Fridays only", text)
        statuses = sorted(e["status"] for e in ledger(self)["entries"])
        self.assertEqual(statuses, ["active", "replaced"])

    def test_folder_rule_goes_to_a_rules_file_with_paths(self):
        out = self.remember(text="Use callbacks, not async/await", why="the legacy bundler can't transpile it",
                            where={"paths": ["src/legacy"]})
        self.assertTrue(out.ok, out.text)
        rules = self.read(".claude/rules/src-legacy.md")
        self.assertTrue(rules.startswith('---\npaths:\n  - "src/legacy/**"\n---\n' + RULES_MARK + "\n"))
        self.assertIn("- Use callbacks, not async/await: the legacy bundler", rules)
        self.assertNotIn("callbacks", self.read("CLAUDE.md"), "kept out of CLAUDE.md")

        self.remember(text="Keep the jQuery plugins in vendor order", where={"paths": ["src/legacy/**"]})
        self.assertEqual(self.read(".claude/rules/src-legacy.md").count("\n- "), 2, "same scope, same file")

    def test_a_glob_that_matches_nothing_is_refused(self):
        out = self.remember(text="Use tabs here", where={"paths": ["src/nowhere/**"]})
        self.assertFalse(out.ok)
        self.assertIn("no file matches", out.text)

    def test_a_folder_named_in_an_everywhere_line_is_pushed_back(self):
        out = self.remember(text="Never edit `db/migrations/` files after they ship", where="everywhere")
        self.assertFalse(out.ok)
        self.assertIn('where.paths ["db/migrations/**"]', out.text)
        out = self.remember(text="Never edit `db/migrations/` files after they ship", where="everywhere",
                            confirm_scope=True)
        self.assertTrue(out.ok, out.text)

    def test_task_rule_lives_only_in_the_ledger(self):
        out = self.remember(text="Add a down migration for every up migration", kind="rule",
                            where={"tasks": ["migration", "migrate", "schema"]})
        self.assertTrue(out.ok, out.text)
        self.assertNotIn("down migration", self.read("CLAUDE.md"))
        self.assertFalse(self.exists(".claude/rules"))
        entry = ledger(self)["entries"][0]
        self.assertEqual(entry["home"], "ledger")
        self.assertEqual(entry["where"]["tasks"], ["migration", "migrate", "schema"])

    def test_until_is_kept_and_manual_gets_a_review_date(self):
        out = self.remember(text="Leave the checkout page alone", why="the redesign branch rewrites it",
                            where={"paths": ["src/app/**"]}, until={"merged": "redesign"})
        self.assertTrue(out.ok, out.text)
        self.assertIn("ends when `redesign` is merged", out.text)
        self.remember(text="Skip the e2e suite", why="it's flaky this week", where="everywhere",
                      until={"manual": "the e2e suite is fixed"})
        until = ledger(self)["entries"][1]["until"]
        self.assertEqual(until["review"], "2026-12-24")
        bad = self.remember(text="Freeze the API", where="everywhere", until={"date": "next friday"})
        self.assertFalse(bad.ok)

    def test_a_reason_the_text_already_gives_is_not_repeated(self):
        out = self.remember(text="Leave the checkout page alone until the `redesign` branch is merged: it rewrites "
                                 "this page.", why="the redesign branch rewrites this page", where="everywhere")
        self.assertTrue(out.ok, out.text)
        self.assertIn("\n- Leave the checkout page alone until the `redesign` branch is merged: it rewrites this page. "
                      "(Test Person, 2026-12-10)\n", self.read("CLAUDE.md"))
        out = self.remember(text="Use pnpm, never npm: the lockfile is pnpm's", new=True, where="everywhere",
                            why="mixing package managers corrupts the lockfile")
        self.assertTrue(out.ok, out.text)
        self.assertIn("\n- Use pnpm, never npm: the lockfile is pnpm's. (Test Person, 2026-12-10)\n", self.read("CLAUDE.md"))
        self.assertIn("why: mixing package managers corrupts the lockfile", memory.recall(self.root, {"query": "pnpm"}).text)
        self.assertEqual(sync.follow_edits(self.root, Ledger(self.root)), ([], []), "the lines are as written")

        self.write("CLAUDE.md", self.read("CLAUDE.md").replace("it rewrites this page", "it rewrites the whole page"))
        book = Ledger(self.root)
        self.assertEqual(sync.follow_edits(self.root, book), (["leave-checkout-page-alone"], []))
        entry = book.get("leave-checkout-page-alone")
        self.assertEqual(entry["text"], "Leave the checkout page alone until the `redesign` branch is merged: it "
                                        "rewrites the whole page")
        self.assertEqual(entry["why"], "the redesign branch rewrites this page", "the line never showed it")

    def test_too_long_is_refused(self):
        out = self.remember(text="x " * 120, where="everywhere")
        self.assertFalse(out.ok)
        self.assertIn("Shorten", out.text)

    def test_creating_claude_md_keeps_agents_md_loading(self):
        (self.root / "CLAUDE.md").unlink()
        self.write("AGENTS.md", "# Agents\n")
        self.remember(text="Store dates in UTC", where="everywhere")
        self.assertTrue(self.read("CLAUDE.md").startswith("@AGENTS.md\n"))


class Secrets(ProjectCase):
    files = {"CLAUDE.md": "# App\n", "src/main.py": "print('hi')\n"}

    def test_no_secret_survives_into_any_file(self):
        self.write(".env", "PAYMENT_SECRET=pay-live-0042-zeta\n")
        token = fake("github")
        out = memory.remember(self.root, {
            "text": f"Call the staging API with {token}",
            "why": "the key pay-live-0042-zeta is the staging one, see " + fake("url"),
            "said_by": "Ops",
            "where": {"everywhere": True},
        })
        self.assertTrue(out.ok, out.text)
        self.assertIn("Removed", out.text)
        written = self.every_written_file()
        for secret in (token, "pay-live-0042-zeta", "hunter2pass"):
            self.assertNotIn(secret, written)

    def test_secrets_said_in_sentences_are_never_kept(self):
        lines = [("The staging DB password is hunter2, use it for the seed script.", "hunter2"),
                 ("Wifi password is CorrectHorseBatteryStaple", "CorrectHorseBatteryStaple"),
                 ("the AWS secret is wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY", "wJalrXUtnFEMI"),
                 ("API token for staging: 8f2k9x7q4m1n6b3v", "8f2k9x7q4m1n6b3v")]
        results = [memory.remember(self.root, {"text": line, "where": "everywhere"}).ok for line, _ in lines]
        self.assertEqual(results, [True, False, False, False])  # only the first says anything without its secret
        written = self.every_written_file()
        for _, secret in lines:
            self.assertNotIn(secret, written)
        self.assertIn("The staging DB password is [secret removed], use it for the seed script.", self.read("CLAUDE.md"))

    def test_a_line_that_is_mostly_secret_is_refused(self):
        out = memory.remember(self.root, {"text": fake("anthropic"), "where": "everywhere"})
        self.assertFalse(out.ok)
        self.assertFalse(self.exists(".claude/never-say-it-twice/ledger.json"))


class RecallAndEnd(ProjectCase):
    files = {"CLAUDE.md": "# App\n\n- Deploys go through the `release` workflow only.\n",
             "src/legacy/a.js": "x\n"}

    def test_recall_finds_with_why_who_when(self):
        memory.remember(self.root, {"text": "Store and compare dates in UTC", "why": "reports compare time zones",
                                    "said_by": "Maria", "kind": "decision", "where": "everywhere"})
        out = memory.recall(self.root, {"query": "why UTC dates"})
        self.assertIn("reports compare time zones", out.text)
        self.assertIn(f"Maria via Test Person, {TODAY}", out.text)

    def test_recall_by_path(self):
        memory.remember(self.root, {"text": "Use callbacks in legacy code", "where": {"paths": ["src/legacy/**"]}})
        memory.remember(self.root, {"text": "Store dates in UTC", "where": "everywhere"})
        out = memory.recall(self.root, {"path": "src/legacy/a.js"})
        self.assertIn("callbacks", out.text)
        self.assertIn("UTC", out.text)
        out = memory.recall(self.root, {"path": "src/other.js"})
        self.assertNotIn("callbacks", out.text)

    def test_end_removes_the_line_and_keeps_history(self):
        memory.remember(self.root, {"text": "Store dates in UTC", "where": "everywhere"})
        memory.remember(self.root, {"text": "Use callbacks in legacy code", "where": {"paths": ["src/legacy/**"]}})
        out = memory.end(self.root, {"ref": "store-dates-utc", "reason": "we moved to zoned timestamps"})
        self.assertTrue(out.ok, out.text)
        self.assertNotIn("UTC", self.read("CLAUDE.md"))
        self.assertNotIn(BLOCK_START, self.read("CLAUDE.md"), "an empty block is removed")
        out = memory.end(self.root, {"ref": "callbacks in legacy", "reason": "legacy is gone"})
        self.assertTrue(out.ok, out.text)
        self.assertFalse(self.exists(".claude/rules/src-legacy.md"), "an emptied rules file is removed")
        ended = memory.recall(self.root, {"query": "UTC", "include_ended": True})
        self.assertIn("ended 2026-12-10: we moved to zoned timestamps", ended.text)
        self.assertIn("Nothing kept matches", memory.recall(self.root, {"query": "UTC"}).text)

    def test_end_works_on_a_line_a_person_wrote(self):
        out = memory.end(self.root, {"ref": "CLAUDE.md:3", "reason": "we deploy from CI now"})
        self.assertTrue(out.ok, out.text)
        self.assertNotIn("release", self.read("CLAUDE.md"))
        entry = json.loads(self.read(".claude/never-say-it-twice/ledger.json"))["entries"][0]
        self.assertEqual(entry["status"], "ended")
        self.assertEqual(entry["source"], "written by hand")

    def test_end_needs_a_reason_and_a_real_target(self):
        self.assertFalse(memory.end(self.root, {"ref": "CLAUDE.md:3"}).ok)
        self.assertFalse(memory.end(self.root, {"ref": "nothing like this", "reason": "x"}).ok)


if __name__ == "__main__":
    unittest.main()
