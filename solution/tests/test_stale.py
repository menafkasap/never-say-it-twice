"""Lines that name something gone, on throwaway git repos: moved and deleted paths, globs,
missing package scripts and make targets, and the many lines that must be left alone."""

from helpers import ProjectCase, git, run_plugin

import json
import unittest

from nsit import memory, stale, sync
from nsit.ledger import Ledger

LEDGER = ".claude/never-say-it-twice/ledger.json"


class StaleCase(ProjectCase):
    files = {
        "src/utils/helpers.ts": "export const helper = (x: number) => x + 1\n",
        "src/utils/dates.ts": "export const today = () => new Date().toISOString()\n",
        "src/checkout/page.tsx": "export const Page = () => null\n",
        "src/config/old.ts": "export const config = { retries: 3 }\n",
        "scripts/seed.sh": "#!/bin/sh\necho seeding\n",
        "package.json": json.dumps({"scripts": {"test:unit": "vitest", "test:e2e:ci": "playwright test",
                                                "lint": "eslint ."}, "devDependencies": {"eslint": "9"}}) + "\n",
        "Makefile": "build:\n\tgo build ./...\n\ntest-all: build\n\tgo test ./...\n",
        ".gitignore": "dist/\n",
    }

    def commit(self, message):
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", message)

    def claude_md(self, *lines):
        self.write("CLAUDE.md", "# Shop\n\n" + "".join(line + "\n" for line in lines))
        self.commit("Rules")

    def check(self, told=()):
        ledger = Ledger(self.root)
        result = stale.check(self.root, ledger, told)
        if result.changed:
            ledger.save()
        return result

    def all_findings(self, result):
        return result.fixed + result.proposals + result.reports


class Paths(StaleCase):
    def test_a_moved_file_or_folder_is_fixed_in_a_line_a_person_wrote(self):
        self.claude_md("- Shared helpers live in `src/utils/helpers.ts`; add new ones there.",
                       "- Put date code in src/utils/ (see ./src/utils/dates.ts:3).",
                       "- We ran `git mv src/utils src/lib` once before.")
        self.assertFalse(self.all_findings(self.check()), "nothing is stale yet")
        git(self.root, "mv", "src/utils", "src/lib")
        self.commit("Move utils to lib")

        result = self.check()
        self.assertEqual(self.read("CLAUDE.md"), "# Shop\n\n"
                         "- Shared helpers live in `src/lib/helpers.ts`; add new ones there.\n"
                         "- Put date code in src/lib/ (see ./src/lib/dates.ts:3).\n"
                         "- We ran `git mv src/utils src/lib` once before.\n")
        self.assertEqual(len(result.fixed), 3)
        self.assertRegex(result.fixed[0].how, r"^renamed in [0-9a-f]{12}$")
        self.assertIn("CLAUDE.md:3 now names `src/lib/helpers.ts` (was `src/utils/helpers.ts`, renamed in ",
                      result.notes()[0])
        self.assertIn("updated `src/utils/helpers.ts` to `src/lib/helpers.ts` in CLAUDE.md:3", result.notice())
        self.assertFalse(self.all_findings(self.check()), "fixed once")

    def test_a_git_mv_counts_before_it_is_committed(self):
        self.claude_md("- Shared helpers live in `src/utils/helpers.ts`.")
        git(self.root, "mv", "src/utils/helpers.ts", "src/helpers.ts")
        result = self.check()
        self.assertEqual(result.fixed[0].how, "renamed with git mv, not committed yet")
        self.assertIn("`src/helpers.ts`", self.read("CLAUDE.md"))

    def test_a_plugin_line_keeps_its_old_text_in_history(self):
        out = memory.remember(self.root, {"text": "Keep date helpers in src/utils/dates.ts", "why": "one place",
                                          "where": "everywhere", "confirm_scope": True})
        self.assertTrue(out.ok, out.text)
        git(self.root, "mv", "src/utils", "src/lib")
        self.commit("Move utils to lib")
        self.assertEqual(len(self.check().fixed), 1)
        self.assertIn("- Keep date helpers in src/lib/dates.ts: one place.", self.read("CLAUDE.md"))
        ledger = Ledger(self.root)
        entry = ledger.active()[0]
        self.assertEqual(entry["text"], "Keep date helpers in src/lib/dates.ts")
        self.assertEqual(entry["history"][-1]["was"], "Keep date helpers in src/utils/dates.ts")
        self.assertEqual(sync.follow_edits(self.root, ledger), ([], []), "the ledger and the file still agree")

    def test_a_deleted_file_with_one_namesake_gets_a_proposal(self):
        self.claude_md("- App settings live in src/config/old.ts.")
        git(self.root, "rm", "-q", "src/config/old.ts")
        self.write("src/settings/old.ts", "export function load() {\n  return { theme: 'dark', locale: 'en' }\n}\n")
        self.commit("New settings")
        result = self.check()
        self.assertFalse(result.fixed, "not certain, so not changed")
        self.assertIn("src/config/old.ts", self.read("CLAUDE.md"))
        finding = result.proposals[0]
        self.assertEqual((finding.old, finding.new), ("src/config/old.ts", "src/settings/old.ts"))
        self.assertRegex(finding.problem, r"^it was deleted in [0-9a-f]{12}$")
        note = result.notes()[0]
        self.assertIn("Propose this one-line edit to the user", note)
        self.assertIn("before: - App settings live in src/config/old.ts.", note)
        self.assertIn("after:  - App settings live in src/settings/old.ts.", note)

    def test_a_deleted_path_without_a_replacement_is_reported_once(self):
        self.claude_md("- The checkout lives in `src/checkout/`; keep it small.")
        git(self.root, "rm", "-q", "-r", "src/checkout")
        self.commit("Drop the checkout")
        result = self.check()
        self.assertEqual([f.old for f in result.reports], ["src/checkout/"])
        self.assertIn("don't guess a replacement", result.notes()[0])
        self.assertFalse(self.all_findings(self.check(told=result.keys())), "told once")

    def test_a_deletion_not_committed_yet(self):
        self.claude_md("- Seed the database with `scripts/seed.sh`.")
        (self.root / "scripts" / "seed.sh").unlink()
        self.assertEqual(self.check().reports[0].problem, "it was deleted (not committed yet)")

    def test_what_git_never_had_is_left_alone(self):
        self.write("dist/bundle.js", "x\n")
        self.claude_md(
            "- New pages will go in `src/pages/`; never create `src/legacy/` again.",
            "- Don't edit `dist/bundle.js`, it is built. Generated types go to src/@types/api.d.ts.",
            "- Push to `origin/main`, fork from `owner/repo`, see https://example.com/docs/setup.md.",
            "- Use TCP/IP and/or HTTP; dates look like 2024/12/10; Node.js/TypeScript only.",
            "- Call `TotpService.v2` and read `~/.config/app.json` or `/usr/local/bin/tool`.",
            "- Version `1.2.x` of `next.config.js` is fine.",
            "```",
            "cat src/missing.ts",
            "```")
        git(self.root, "rm", "-q", "-r", "src/checkout")
        self.commit("Unrelated deletion")
        self.assertEqual(self.all_findings(self.check()), [])

    def test_clean_path(self):
        cases = {("`src/a.ts`", True): None, ("src/a.ts", True): "src/a.ts", ("src/a", True): "src/a",
                 ("src/a", False): None, ("src/a/", False): "src/a/", ("./src/a.ts:12", False): "src/a.ts",
                 ("package.json", True): "package.json", ("package.json", False): None, (".env", True): ".env",
                 ("...", True): None, ("v1.2", True): None, ("src/**", True): None, ("@scope/pkg", True): None,
                 ("../other/a.ts", True): None, ("Makefile", True): "Makefile", ("x.ts)", True): "x.ts"}
        for (word, in_span), want in cases.items():
            self.assertEqual(stale.clean_path(word, in_span), want, word)


class Commands(StaleCase):
    def test_package_scripts(self):
        self.claude_md(
            "- Run unit tests with `pnpm test:unit` and e2e tests with `pnpm test:e2e`.",
            "- Lint with npm run lint, then format with npm run format.",
            "- Install with `pnpm install`; run one file with `pnpm vitest path` or `yarn eslint .`.",
            "```sh",
            "npm test  # all of them",
            "```")
        result = self.check()
        by_old = {f.old: f for f in self.all_findings(result)}
        self.assertEqual(sorted(by_old), ["npm run format", "npm test", "pnpm test:e2e"])
        self.assertEqual(by_old["pnpm test:e2e"].new, "pnpm test:e2e:ci")
        self.assertEqual(by_old["npm test"].new, "npm run test:unit")
        self.assertEqual(by_old["npm run format"].new, "")
        self.assertIn("no package.json has a script `format`", " ".join(result.notes()))
        self.assertFalse(result.fixed, "scripts are only ever proposed")

    def test_a_line_saying_a_command_fails_is_not_stale(self):
        self.claude_md("- `npm test` fails here: run the tests with `npm run test:unit`.",
                       "- There is no `make test`; use `make test-all`.",
                       "- Run `pnpm test:unit`, not `pnpm test:all`.",
                       "- Start it with `npm start`.")
        self.assertEqual([f.old for f in self.all_findings(self.check())], ["npm start"])

    def test_a_lesson_about_a_missing_script_is_not_stale(self):
        out = memory.remember(self.root, {"text": "Run the unit tests with `npm run test:unit`, since `npm test` "
                                                  "has nothing to run", "kind": "lesson", "where": "everywhere",
                                          "on": "npm test", "fails": "missing script"})
        self.assertTrue(out.ok, out.text)
        self.commit("Lesson")
        self.assertEqual(self.all_findings(self.check()), [])

    def test_make_targets(self):
        self.claude_md("- Build with `make build`, test with `make test`, ship with `make deploy`.",
                       "- Make sure the database is up first; make it quick.",
                       "```",
                       "make test-all",
                       "make -C web lint",
                       "# make sure to run this twice",
                       "```")
        by_old = {f.old: f.new for f in self.all_findings(self.check())}
        self.assertEqual(by_old, {"make test": "make test-all", "make deploy": ""})

    def test_a_makefile_that_includes_another_is_not_judged(self):
        self.write("Makefile", "include common.mk\n\nbuild:\n\tgo build\n")
        self.claude_md("- Ship with `make deploy`.")
        self.assertEqual(self.all_findings(self.check()), [])


class Names(StaleCase):
    def test_a_dependency_that_was_removed(self):
        self.write("package.json", json.dumps({"dependencies": {"zod": "3", "moment": "2"},
                                               "devDependencies": {"jest": "29", "vitest": "2"}}) + "\n")
        self.claude_md("- Tests use `jest`; validate input with `zod`.",
                       "- Use `date-fns`, not `moment`.",
                       "- Prefer `vitest` over `jest` for new suites.",
                       "- Use `lodash` sparingly and keep `main` green.")
        self.assertEqual(self.all_findings(self.check()), [])
        self.write("package.json", json.dumps({"dependencies": {"zod": "3"}, "devDependencies": {"vitest": "2"}}) + "\n")
        self.commit("Drop jest and moment")
        result = self.check()
        self.assertEqual([(f.lineno, f.old) for f in result.reports], [(3, "jest")])
        self.assertRegex(result.reports[0].problem, r"^no dependency manifest lists it now \(it was removed in [0-9a-f]{12}\)$")

    def test_a_name_that_left_the_code(self):
        self.write("src/invoice.ts", "export function parseInvoice(text: string) {\n  return text\n}\n"
                                     "export function legacyFetch() {}\n")
        self.commit("Invoices")
        self.claude_md("- Parse invoices with `parseInvoice()` from src/invoice.ts.",
                       "- Don't call `legacyFetch()` in new code.",
                       "- Name hooks like `useUserQuery()`; keep `MAX_RETRIES` at 3.")
        self.assertEqual(self.all_findings(self.check()), [])
        self.write("src/invoice.ts", "export function readInvoice(text: string) {\n  return text\n}\n")
        self.commit("Rename parseInvoice, drop legacyFetch")
        result = self.check()
        self.assertEqual([(f.lineno, f.old) for f in result.reports], [(3, "parseInvoice()")])
        self.assertRegex(result.reports[0].problem, r"^it is no longer in the code \(removed in [0-9a-f]{12}\)$")
        self.assertIn("don't guess a replacement", result.notes()[0])


class Globs(StaleCase):
    def test_a_rules_file_follows_its_moved_folder(self):
        out = memory.remember(self.root, {"text": "Keep checkout components small",
                                          "where": {"paths": ["src/checkout/**"]}})
        self.assertTrue(out.ok, out.text)
        self.commit("Rule")
        git(self.root, "mv", "src/checkout", "src/pages")
        self.commit("Move checkout")
        result = self.check()
        self.assertEqual([(f.kind, f.old, f.new) for f in result.fixed], [("glob", "src/checkout/**", "src/pages/**")])
        rules = self.read(".claude/rules/src-checkout.md")
        self.assertIn('  - "src/pages/**"', rules)
        self.assertNotIn("src/checkout/**", rules)
        self.assertEqual(Ledger(self.root).active()[0]["where"]["paths"], ["src/pages/**"])

    def test_the_ledger_own_rules_follow_too(self):
        out = memory.remember(self.root, {"text": "Run scripts/seed.sh after a migration",
                                          "where": {"tasks": ["migration"]}})
        self.assertTrue(out.ok, out.text)
        git(self.root, "mv", "scripts/seed.sh", "scripts/db-seed.sh")
        self.commit("Rename the seed script")
        result = self.check()
        self.assertEqual(result.fixed[0].where, f"the ledger rule `{Ledger(self.root).active()[0]['id']}`")
        self.assertEqual(Ledger(self.root).active()[0]["text"], "Run scripts/db-seed.sh after a migration")


class Hooks(StaleCase):
    def hook(self, event, **data):
        data.setdefault("session_id", "stale-session")
        data.setdefault("cwd", str(self.root))
        data["hook_event_name"] = event
        done = run_plugin("hook", event, stdin=json.dumps(data))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stderr, "")
        return json.loads(done.stdout) if done.stdout.strip() else None

    def test_caught_at_the_next_start_and_after_a_move_told_once(self):
        self.claude_md("- Helpers live in `src/utils/helpers.ts`.", "- The checkout lives in `src/checkout/`.")
        git(self.root, "rm", "-q", "-r", "src/checkout")
        self.commit("Drop the checkout")
        start = self.hook("SessionStart", source="startup")
        self.assertIn("`src/checkout/`, but it was deleted in", start["hookSpecificOutput"]["additionalContext"])

        git(self.root, "mv", "src/utils", "src/lib")
        out = self.hook("PostToolUse", tool_name="Bash", tool_input={"command": "git mv src/utils src/lib"},
                        tool_response={"stdout": "", "stderr": ""})
        context = out["hookSpecificOutput"]["additionalContext"]
        self.assertIn("Updated lines that named a moved path: CLAUDE.md:3 now names `src/lib/helpers.ts`", context)
        self.assertNotIn("src/checkout", context, "told once per session")
        self.assertIn("updated `src/utils/helpers.ts` to `src/lib/helpers.ts`", out["systemMessage"])
        self.assertIn("`src/lib/helpers.ts`", self.read("CLAUDE.md"))
        self.assertIsNone(self.hook("PostToolUse", tool_name="Bash", tool_input={"command": "ls src"},
                                    tool_response={"stdout": "", "stderr": ""}))

    def test_nothing_is_touched_during_a_merge(self):
        self.claude_md("- Helpers live in `src/utils/helpers.ts`.")
        git(self.root, "mv", "src/utils", "src/lib")
        (self.root / ".git" / "MERGE_HEAD").write_text("0" * 40 + "\n")
        self.assertIsNone(self.hook("SessionStart", source="startup"))
        self.assertIn("`src/utils/helpers.ts`", self.read("CLAUDE.md"))


if __name__ == "__main__":
    unittest.main()
