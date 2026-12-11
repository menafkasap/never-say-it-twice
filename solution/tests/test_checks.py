"""Checks: reading them from a rule's words, keeping the ones Claude gives, and spotting a break."""

from helpers import ProjectCase, git

import os
import re
import unittest

from nsit import checks, instructions, memory
from nsit.ledger import Ledger

FILES = {
    "src/generated/api.ts": "export const api = 1;\n",
    "src/app.ts": "console.log('start');\n",
    "src/checkout/page.tsx": "export default 1;\n",
    "src/legacy/old.ts": "old\n",
    "vendor/lib.js": "lib\n",
    "dist/app.js": "built\n",
    ".github/workflows/ci.yml": "on: push\n",
    "docs/notes.md": "notes\n",
}


class CheckCase(ProjectCase):
    files = dict(FILES)

    def compiled(self, text, **kw):
        return checks.compile_text(self.root, text, **kw)

    def rule(self, check, key="r1", text="a rule", scope=()):
        return checks.Rule(key, text, "", check, False, None, "CLAUDE.md", list(scope))

    def hits(self, rule, tool, tin, state=None):
        action = checks.action_of(self.root, tool, tin, str(self.root))
        return checks.violations(self.root, [rule], action, state or {})

    def edit(self, rel, old="x", new="y"):
        return "Edit", {"file_path": str(self.root / rel), "old_string": old, "new_string": new}

    def bash(self, command):
        return "Bash", {"command": command}


class FromWords(CheckCase):
    def test_plain_rules_get_a_check(self):
        table = {
            "Never edit `src/generated/`, run `make gen` instead.":
                ({"paths": ["src/generated/**"]}, "run `make gen`"),
            "Don't hand-edit files in `src/generated/`.": ({"paths": ["src/generated/**"]}, None),
            "`src/generated/` is built by `make gen`; do not edit it.": ({"paths": ["src/generated/**"]}, None),
            "`vendor/` is read-only.": ({"paths": ["vendor/**"]}, None),
            "Treat `dist/` as read-only.": ({"paths": ["dist/**"]}, None),
            "Stay out of `.github/workflows/`.": ({"paths": [".github/workflows/**"]}, None),
            "Use `pnpm`, not `npm` or `yarn`.": (2, "use `pnpm`"),
            "Package manager: `pnpm`, not `npm`.": (1, "use `pnpm`"),
            "Use `pnpm test:unit` instead of `pnpm test`.": (1, "use `pnpm test:unit`"),
            "Use `rg` rather than `grep`.": (1, "use `rg`"),
            "Don't run `npm install`, use `pnpm install`.": (1, "use `pnpm install`"),
            "Never run `git push --force`.": (1, None),
        }
        for text, (want, instead) in table.items():
            check = self.compiled(text)
            self.assertIsNotNone(check, text)
            if isinstance(want, dict):
                self.assertEqual(check["deny"], want, text)
            else:
                self.assertEqual(len(check["deny"]["commands"]), want, text)
            if instead:
                self.assertEqual(check["instead"], instead, text)

    def test_gates(self):
        for text, before, ran in [
            ("Run `pnpm lint` before committing.", "git commit -m x", "pnpm lint"),
            ("Before you push, run `make test`.", "git push origin main", "make test"),
            ("`pnpm typecheck` must pass before opening a PR.", "gh pr create --fill", "pnpm run typecheck"),
        ]:
            gate = self.compiled(text)["gate"]
            self.assertRegex(before, gate["before"], text)
            self.assertTrue(any(re.search(gate["ran"], v) for v in checks.shell.views(ran.split())), text)

    def test_a_condition_or_vague_words_leave_a_reminder(self):
        for text in ("Don't edit `src/generated/` unless the schema changed.",
                     "Never push to main without a review.",
                     "Only use `pnpm` in CI.",
                     "Avoid `any` in TypeScript.",
                     "Prefer `vitest` over `jest`.",
                     "Don't use `date-fns`, use `moment`.",
                     "Don't run `npm install` in `packages/`.",
                     "Run `pnpm lint` before committing if you touched styles.",
                     "Write tests for new code.",
                     "Store dates in UTC.",
                     "Never edit `config/`.",
                     "Leave `src/checkout/` alone until the `redesign` branch is merged."):
            self.assertIsNone(self.compiled(text), text)

    def test_a_rule_the_ledger_ends_is_checked_until_then(self):
        text = "Leave `src/checkout/` alone until the `redesign` branch is merged."
        self.assertEqual(self.compiled(text, has_until=True)["deny"]["paths"], ["src/checkout/**"])

    def test_these_files_means_the_rules_own_paths(self):
        for text in ("Do not touch these files.", "Leave these files alone for now."):
            self.assertEqual(self.compiled(text, scope=["src/legacy/**"])["deny"]["paths"], ["src/legacy/**"], text)
        self.assertIsNone(self.compiled("Do not touch these files."))


class CommandRegex(unittest.TestCase):
    def test_words_in_order_and_flags_anywhere(self):
        npm_install = re.compile(checks.command_regex(["npm", "install"]))
        for command in ("npm install", "npm install lodash", "/usr/local/bin/npm install"):
            self.assertRegex(command, npm_install)
        for command in ("npm run install", "npm installer", "pnpm install", "echo npm install"):
            self.assertNotRegex(command, npm_install)
        force = re.compile(checks.command_regex(["git", "push", "--force"]))
        self.assertRegex("git push origin main --force", force)
        self.assertRegex("git push --force origin", force)
        self.assertNotRegex("git push --force-with-lease", force)
        self.assertNotRegex("git push origin", force)
        self.assertEqual(checks.command_regex(["pnpm", "run", "lint"]), checks.command_regex(["pnpm", "lint"]))


class Clean(CheckCase):
    def test_a_good_check_is_tidied(self):
        check = checks.clean(self.root, {"deny": {"paths": ["./src/generated"], "commands": "^npm (i|install)\\b"},
                                         "instead": "  run   make gen  "})
        self.assertEqual(check, {"deny": {"paths": ["src/generated/**"], "commands": ["^npm (i|install)\\b"]},
                                 "instead": "run make gen"})
        self.assertIsNone(checks.clean(self.root, None))
        self.assertEqual(checks.clean(self.root, {"gate": {"before": "^git commit\\b", "ran": "pnpm lint"}}),
                         {"gate": {"before": "^git commit\\b", "ran": "pnpm lint"}})

    def test_checks_that_catch_too_much_or_nothing_are_refused(self):
        for raw in ({"deny": {"commands": [".*"]}}, {"deny": {"commands": ["^git"]}}, {"deny": {"paths": ["**"]}},
                    {"deny": {"paths": ["./"]}}, {"deny": {"text": "e"}}, {"deny": {"commands": ["(unclosed"]}},
                    {"gate": {"before": "^git commit"}}, {"gate": {"before": "", "ran": "x"}}, {"instead": "x"},
                    "src/generated", {"deny": "src/generated"}):
            with self.assertRaises(checks.CheckError, msg=repr(raw)):
                checks.clean(self.root, raw)

    def test_describe(self):
        self.assertEqual(checks.describe({"deny": {"paths": ["src/generated/**"]}}), "no edits to `src/generated/**`")
        self.assertIn("`pnpm lint` must run after the last edit",
                      checks.describe({"gate": {"before": "^git commit", "ran": "pnpm lint"}}))


class Violations(CheckCase):
    def test_edits_and_shell_writes_to_denied_paths(self):
        rule = self.rule({"deny": {"paths": ["src/generated/**"]}, "instead": "run `make gen`"})
        for tool, tin in (self.edit("src/generated/api.ts"),
                          ("Write", {"file_path": "src/generated/new.ts", "content": "x"}),
                          ("MultiEdit", {"file_path": str(self.root / "src/generated/api.ts"), "edits": []}),
                          self.bash("echo x > src/generated/api.ts"),
                          self.bash("cd src && sed -i '' 's/1/2/' generated/api.ts"),
                          self.bash("rm src/generated/api.ts"),
                          self.bash("python3 -c \"open('src/generated/api.ts', 'w')\"")):
            hits = self.hits(rule, tool, tin)
            self.assertEqual(len(hits), 1, tin)
            self.assertEqual(hits[0].hint, "run `make gen`")
        for tool, tin in (self.edit("src/app.ts"), self.bash("cat src/generated/api.ts"),
                          self.bash("git checkout -- src/generated/api.ts"),
                          self.bash("git diff src/generated/ > /tmp/gen.diff")):
            self.assertEqual(self.hits(rule, tool, tin), [], tin)

    def test_removing_a_file_git_does_not_know_yet_is_no_break(self):
        rule = self.rule({"deny": {"paths": ["src/generated/**"]}})
        self.write("src/generated/scratch.ts", "x")
        self.assertEqual(self.hits(rule, *self.bash("rm src/generated/scratch.ts")), [])
        self.assertEqual(len(self.hits(rule, *self.bash("rm src/generated/api.ts"))), 1)

    def test_text_an_edit_adds(self):
        rule = self.rule({"deny": {"text": "console\\.log\\(", "paths": ["src/**"]}})
        self.assertEqual(len(self.hits(rule, *self.edit("src/app.ts", "x", "console.log(x)"))), 1)
        self.assertEqual(self.hits(rule, *self.edit("src/app.ts", "console.log(a)", "console.log(b)")), [],
                         "the edit keeps one that was there")
        self.assertEqual(self.hits(rule, *self.edit("docs/notes.md", "x", "console.log(x)")), [])
        scoped = self.rule({"deny": {"text": "console\\.log\\("}}, scope=["src/legacy/**"])
        self.assertEqual(self.hits(scoped, *self.edit("src/app.ts", "x", "console.log(x)")), [])
        self.assertEqual(len(self.hits(scoped, *self.edit("src/legacy/old.ts", "x", "console.log(x)"))), 1)

    def test_commands(self):
        rule = self.rule(self.compiled("Use `pnpm`, not `npm` or `yarn`."))
        for command in ("npm install lodash", "CI=1 npm ci", "cd web && yarn add x", "sudo npm i -g x",
                        "bash -c 'npm test'"):
            hits = self.hits(rule, *self.bash(command))
            self.assertEqual(len(hits), 1, command)
            self.assertNotIn("lodash", hits[0].what, "what is said holds no values")
        for command in ("pnpm install", "echo npm install", "npx jest", "git commit -m 'drop npm'"):
            self.assertEqual(self.hits(rule, *self.bash(command)), [], command)

    def test_a_gate_waits_for_its_command_since_the_last_edit(self):
        rule = self.rule(self.compiled("Run `pnpm lint` before committing."))
        commit = self.bash("git commit -m x")
        self.assertEqual(len(self.hits(rule, *commit)), 1)
        self.assertEqual(self.hits(rule, *self.bash("pnpm lint && git commit -m x")), [])
        self.assertEqual(self.hits(rule, *self.bash("pnpm run lint; git -C . commit -m x")), [])
        self.assertEqual(self.hits(rule, *commit, state={"ran": {"r1": 20.0}, "edited": 10.0}), [])
        self.assertEqual(len(self.hits(rule, *commit, state={"ran": {"r1": 10.0}, "edited": 20.0})), 1)
        self.assertEqual(self.hits(rule, *self.bash("git status")), [])
        action = checks.action_of(self.root, "Bash", {"command": "pnpm lint --fix"}, None)
        self.assertEqual(checks.gates_ran([rule], action), ["r1"])

    def test_a_gate_on_a_changed_file(self):
        rule = self.rule({"gate": {"before": "^git\\s+push\\b", "changed": "CHANGELOG.md"}})
        self.assertEqual(len(self.hits(rule, *self.bash("git push"))), 1)
        self.write("CHANGELOG.md", "- a change\n")
        self.assertEqual(self.hits(rule, *self.bash("git push")), [])


class Collect(CheckCase):
    files = dict(FILES, **{"CLAUDE.md": "# App\n\n- Never edit `src/generated/`; run `make gen` instead.\n"
                                        "- Store dates in UTC.\n"})

    def test_lines_a_person_wrote_and_kept_lines(self):
        self.assertTrue(memory.remember(self.root, {"text": "Use `pnpm`, not `npm`", "where": "everywhere"}).ok)
        kept = memory.remember(self.root, {"text": "Say what changed in the changelog before pushing",
                                           "where": "everywhere",
                                           "check": {"gate": {"before": "^git\\s+push\\b", "changed": "CHANGELOG.md"}}})
        self.assertTrue(kept.ok, kept.text)
        self.assertIn("Checked: before `^git\\s+push\\b`, a file matching `CHANGELOG.md` must change", kept.text)
        rules = {r.text: r for r in checks.collect(self.root, Ledger(self.root))}
        hand = rules["Never edit `src/generated/`; run `make gen` instead."]
        self.assertIsNone(hand.entry)
        self.assertEqual(hand.key, "never-edit-src-generated")
        self.assertTrue(hand.compiled)
        kept = rules["Use `pnpm`, not `npm`"]
        self.assertEqual(kept.key, "use-pnpm-not-npm")
        self.assertTrue(kept.compiled)
        self.assertFalse(rules["Say what changed in the changelog before pushing"].compiled)
        self.assertNotIn("Store dates in UTC.", rules)

    def test_a_check_called_off_or_broken_by_hand(self):
        memory.remember(self.root, {"text": "Use `pnpm`, not `npm`", "where": "everywhere"})
        ledger = Ledger(self.root)
        ledger.get("use-pnpm-not-npm")["check_off"] = True
        self.assertNotIn("use-pnpm-not-npm", [r.key for r in checks.collect(self.root, ledger)])
        ledger.get("use-pnpm-not-npm").pop("check_off")
        ledger.get("use-pnpm-not-npm")["check"] = {"deny": {"commands": ["(broken"]}}
        rule = next(r for r in checks.collect(self.root, ledger) if r.key == "use-pnpm-not-npm")
        self.assertTrue(rule.compiled, "a stored check that no longer compiles falls back to the words")


class Ladder(CheckCase):
    def setUp(self):
        super().setUp()
        self._after = os.environ.pop("NSIT_BLOCK_AFTER", None)

    def tearDown(self):
        os.environ.pop("NSIT_BLOCK_AFTER", None)
        if self._after is not None:
            os.environ["NSIT_BLOCK_AFTER"] = self._after
        super().tearDown()

    def test_block_after_reads_the_option(self):
        for raw, want in (("", 1), ("2", 2), ("0", 0), ("abc", 1), ("-3", 0), ("99", 10), ("2.0", 2)):
            os.environ["NSIT_BLOCK_AFTER"] = raw
            self.assertEqual(checks.block_after(), want, raw)

    def test_the_first_break_enforces_and_the_line_says_so(self):
        memory.remember(self.root, {"text": "Use `pnpm`, not `npm`", "where": "everywhere"})
        ledger = Ledger(self.root)
        entry = ledger.get("use-pnpm-not-npm")
        self.assertTrue(checks.add_break(self.root, entry, "running `npm install`", by="check"))
        ledger.save()
        self.assertIn("Use `pnpm`, not `npm`.", self.read("CLAUDE.md"))
        self.assertIn("[enforced]", self.read("CLAUDE.md"))
        self.assertEqual(entry["stage"], "block")
        self.assertFalse(checks.add_break(self.root, entry, "again", by="user"), "already enforced")
        checks.take_back(self.root, entry)
        self.assertEqual([b["by"] for b in entry["breaks"]], ["user"], "a false alarm takes back the check's break")
        self.assertEqual(entry["stage"], "block", "the user's own report still counts")

    def test_with_two_breaks_allowed(self):
        os.environ["NSIT_BLOCK_AFTER"] = "2"
        memory.remember(self.root, {"text": "Use `pnpm`, not `npm`", "where": "everywhere"})
        ledger = Ledger(self.root)
        entry = ledger.get("use-pnpm-not-npm")
        self.assertFalse(checks.add_break(self.root, entry, "one", by="check"))
        self.assertTrue(checks.add_break(self.root, entry, "two", by="check"))
        checks.take_back(self.root, entry)
        self.assertEqual(entry["stage"], "remind")
        self.assertNotIn("[enforced]", self.read("CLAUDE.md"))

    def test_a_line_a_person_wrote_is_adopted_unchanged(self):
        self.write("CLAUDE.md", "# App\n\n- Never edit `src/generated/` by hand.\n")
        git(self.root, "add", "-A")
        line = next(l for l in instructions.scan(self.root) if "generated" in l.text)
        ledger = Ledger(self.root)
        entry = checks.adopt(self.root, ledger, line, "never-edit-src-generated-by-hand")
        checks.add_break(self.root, entry, "editing `src/generated/api.ts`", by="check")
        ledger.save()
        self.assertEqual(self.read("CLAUDE.md"), "# App\n\n- Never edit `src/generated/` by hand.\n")
        self.assertEqual(entry["source"], checks.HAND)
        rule = next(r for r in checks.collect(self.root, Ledger(self.root)) if "generated" in r.text)
        self.assertEqual(rule.key, "never-edit-src-generated-by-hand")
        self.assertTrue(rule.blocked(1))
        self.assertEqual(len([r for r in checks.collect(self.root, Ledger(self.root))]), 1, "counted once")


if __name__ == "__main__":
    unittest.main()
