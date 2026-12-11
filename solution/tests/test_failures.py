"""Job 4: a failed command, the fix that follows, and the lesson kept from them."""

from helpers import ProjectCase, fake, run_plugin

import json
import os
import unittest
from pathlib import Path

from nsit import failures, memory
from nsit.ledger import Ledger

ROOT = Path("/work/shop")
HOME = os.path.expanduser("~")
NPM_MISSING = ('Exit code 1\nnpm error Missing script: "test"\nnpm error\nnpm error To see a list of scripts, run:\n'
               f'npm error   npm run\nnpm error A complete log of this run can be found in: {HOME}/.npm/_logs/x-0.log')
PACKAGE = json.dumps({"name": "shop", "scripts": {"test:unit": "vitest run", "lint": "eslint ."}}, indent=2) + "\n"
LESSON = {"text": "Run the tests with `npm run test:unit`: there is no `test` script", "kind": "lesson",
          "where": "everywhere", "on": "npm test", "fails": "missing script"}


def fail(state, command, output, code=1):
    return failures.note(state, command, f"Exit code {code}\n{output}", ROOT)


class Reading(unittest.TestCase):
    def test_kinds_of_error(self):
        table = {
            'npm error Missing script: "test"': ("missing script", "how"),
            "ERR_PNPM_NO_SCRIPT  Missing script: lint": ("missing script", "how"),
            "make: *** No rule to make target `tset'.  Stop.": ("no make target", "how"),
            "git: 'stauts' is not a git command. See 'git --help'.": ("unknown command", "how"),
            "error: unknown option '--wacth'": ("unknown option", "how"),
            "zsh: command not found: pnmp": ("command not found", "how"),
            "sh: 1: jest: not found": ("command not found", "how"),
            "ModuleNotFoundError: No module named 'requests'": ("module not found", "how"),
            "npm warn EBADENGINE Unsupported engine": ("wrong version", "how"),
            "npm error code ENOTFOUND\nnpm error network request failed": ("network", "flaky"),
            "Tests: 1 failed, 3 passed, 4 total": ("tests failed", "code"),
            "==== 2 failed, 10 passed in 1.20s ====": ("tests failed", "code"),
            "FAILED (failures=1)": ("tests failed", "code"),
            "src/a.ts(3,5): error TS2322: Type 'string' is not assignable": ("build error", "code"),
            'psql: error: connection to server at "db" (10.0.0.5), port 5432 failed: FATAL: no': ("failed", "other"),
        }
        for output, want in table.items():
            self.assertEqual(failures.classify(output), want, output)

    def test_the_line_kept_says_what_went_wrong_and_nothing_else(self):
        self.assertEqual(failures.error_line(failures._output(NPM_MISSING), "missing script", ROOT),
                         'Missing script: "test"')
        line = failures.error_line(f"Error: cannot open {ROOT}/config/app.yml\nError: also {HOME}/.cache/x", "failed",
                                   ROOT)
        self.assertEqual(line, "Error: cannot open ./config/app.yml")
        token = fake("github")
        self.assertNotIn(token, failures.error_line(f"Bad credentials for token {token}", "failed", ROOT))
        self.assertEqual(len(failures.error_line("x" * 500, "failed", ROOT)), failures.LINE_CHARS)

    def test_the_command_a_failure_is_about(self):
        self.assertEqual(failures.main_command("cd web && npm test"), ["npm", "test"])
        self.assertEqual(failures.main_command("npm test 2>&1 | tee test.log"), ["npm", "test"])
        self.assertEqual(failures.main_command("PGPASSWORD=x psql -h db app"), ["psql", "-h", "db", "app"])
        self.assertIsNone(failures.main_command("grep -rn TODO src"), "grep fails when it finds nothing")
        self.assertEqual(failures.main_command("make build && npm test", "npm error Missing script"), ["npm", "test"])


class Fixes(unittest.TestCase):
    def test_a_different_way_around_is_worth_a_lesson(self):
        state = {}
        failure = failures.note(state, "npm test", NPM_MISSING, ROOT)
        self.assertEqual({k: failure[k] for k in ("sig", "kind", "exit", "line")},
                         {"sig": "npm test", "kind": "missing script", "exit": 1, "line": 'Missing script: "test"'})
        failed, worked = failures.fixed(state, "npm run test:unit")
        self.assertEqual((failed[0]["sig"], worked), ("npm test", "npm run test:unit"))
        text = failures.nudge(failed, worked)
        self.assertIn("`npm test` failed (missing script), then `npm run test:unit` worked.", text)
        self.assertIn('kind "lesson", where "everywhere" (or the folder it is true for), on "npm test", fails '
                      '"missing script"', text)
        self.assertIn("Don't keep typos, flaky network errors or failures your own code caused.", text)
        self.assertIsNone(failures.fixed(state, "npm run test:unit"), "answered once")

    def test_other_programs_count(self):
        for failed, output, worked in (("python manage.py test", "zsh: command not found: python",
                                        "python3 manage.py test"),
                                       ("pytest -q", "ModuleNotFoundError: No module named 'django'", "uv run pytest -q"),
                                       ("npm install", "npm error code ERESOLVE could not resolve", "pnpm install"),
                                       ("make test", "make: *** No rule to make target `test'.", "npm run test:unit"),
                                       ("jest", "zsh: command not found: jest", "npx jest --ci"),
                                       ("npm install", "npm error code ERESOLVE could not resolve",
                                        "npm install --legacy-peer-deps")):
            state = {}
            fail(state, failed, output)
            self.assertIsNotNone(failures.fixed(state, worked), failed)

    def test_the_nudge_names_what_changed(self):
        state = {}
        fail(state, "npm install", "npm error code ERESOLVE\nnpm error ERESOLVE could not resolve")
        failed, worked = failures.fixed(state, "npm install --legacy-peer-deps")
        self.assertEqual(worked, "npm install --legacy-peer-deps")
        text = failures.nudge(failed, worked)
        self.assertTrue(text.startswith("`npm install` failed (code ERESOLVE), then `npm install --legacy-peer-deps` "
                                        "worked."), text)
        self.assertIn('on "npm install", and a line', text, "no kind to name")

    def test_retries_typos_broken_code_and_the_network_are_not(self):
        for failed, output, worked in (("npm test", "Tests: 1 failed, 3 passed", "npm test"),
                                       ("npm test", "Tests: 1 failed, 3 passed", "npm test -- -t cart"),
                                       ("npm run build", "error TS2322: Type", "npm run build -- --verbose"),
                                       ("pnmp install", "zsh: command not found: pnmp", "pnpm install"),
                                       ("git stauts", "git: 'stauts' is not a git command.", "git status"),
                                       ("npm run tset", 'npm error Missing script: "tset"', "npm run test"),
                                       ("jest --wacth", "error: unknown option '--wacth'", "jest --watch"),
                                       ("npm install", "npm error code ETIMEDOUT", "npm install --prefer-offline"),
                                       ("npm test", 'npm error Missing script: "test"', "ls -la"),
                                       ("npm test", 'npm error Missing script: "test"', "npm install"),
                                       ("psql -h db app", "psql: error: connection to server failed", "psql -h db2 app"),
                                       ("pytest", "ModuleNotFoundError: No module named 'django'", "pytest -x")):
            state = {}
            fail(state, failed, output)
            self.assertIsNone(failures.fixed(state, worked), f"{failed} -> {worked}")

    def test_only_soon_after(self):
        state = {}
        failures.note(state, "npm test", NPM_MISSING, ROOT)
        for _ in range(failures.WINDOW):
            failures.fixed(state, "git status")
        self.assertIsNone(failures.fixed(state, "npm run test:unit"))
        self.assertEqual(state["failures"], [])

    def test_typos_are_slips_of_the_keyboard(self):
        for a, b, typo in (("pnmp", "pnpm", True), ("stauts", "status", True), ("gti", "git", True),
                           ("--wacth", "--watch", True), ("npm", "pnpm", False), ("python", "python3", False),
                           ("make", "cmake", False), ("yarn", "npm", False), ("test", "test:unit", False)):
            self.assertEqual(failures._near_miss(a, b), typo, (a, b))

    def test_only_what_ran_and_failed_is_noted(self):
        state = {}
        self.assertIsNone(failures.note(state, "npm test", "never-say-it-twice held this: no", ROOT))
        self.assertIsNone(failures.note(state, "npm test", "Command timed out after 2m 0.0s", ROOT))
        self.assertEqual(state["failures"], [])

    def test_options_keep_their_names_only(self):
        state = {}
        secret = "Hunter" + "2024x"
        failure = fail(state, f"mysql -u root -p{secret} --password={secret} --ssl-mode=REQUIRED app",
                       "ERROR 1045 (28000): Access denied for user")
        self.assertEqual(failure["options"], ["--password", "--ssl-mode"])
        self.assertNotIn(secret, json.dumps(state))

    def test_the_same_failure_twice_is_noted_once(self):
        state = {}
        failures.note(state, "npm test", NPM_MISSING, ROOT)
        again = failures.note(state, "npm test", NPM_MISSING, ROOT)
        self.assertEqual((len(state["failures"]), again["n"]), (1, 2))


class Lessons(ProjectCase):
    files = {"package.json": PACKAGE, "Makefile": "build:\n\techo building\n\nlint: build\n\techo lint\n",
             "CLAUDE.md": "# Shop\n"}

    def lesson(self):
        return next(e for e in Ledger(self.root).active() if e.get("kind") == "lesson")

    def test_remember_takes_on_and_fails_for_lessons_only(self):
        out = memory.remember(self.root, LESSON)
        self.assertTrue(out.ok, out.text)
        self.assertIn("How this project really works", self.read("CLAUDE.md"))
        self.assertIn("It comes back as soon as `npm test` fails (missing script). While the script is still "
                      "missing, `npm test` is held before it runs.", out.text)
        entry = self.lesson()
        self.assertEqual((entry["id"], entry["on"], entry["fails"]), ("run-tests-npm-run", "npm test", "missing script"))
        self.assertNotIn("check", entry)
        for args, words in (({"kind": "rule", "on": "npm test"}, "for lessons"),
                            ({"kind": "lesson", "fails": "missing script"}, "needs `on`"),
                            ({"kind": "lesson", "on": "^"}, "matches ordinary things"),
                            ({"kind": "lesson", "on": "--watch"}, "as you would type it")):
            out = memory.remember(self.root, dict({"text": "Something about tests here", "where": "everywhere",
                                                   "new": True}, **args))
            self.assertFalse(out.ok, args)
            self.assertIn(words, out.text)

    def test_a_script_named_like_a_folder_is_not_the_folder(self):
        self.write("test/cart.test.ts", "export {}\n")
        out = memory.remember(self.root, LESSON)
        self.assertTrue(out.ok, out.text)
        out = memory.remember(self.root, {"text": "New tests go in `test`, next to the others", "kind": "rule",
                                          "where": "everywhere"})
        self.assertIn("the line names `test/`", out.text)

    def test_npm_scripts(self):
        for command, script in (("npm test", "test"), ("npm t -- --watch", "test"), ("npm run lint", "lint"),
                                ("pnpm run build:prod", "build:prod"), ("yarn test", "test"), ("npm start", "start"),
                                ("bun run dev", "dev"), ("bun test", ""), ("bun run src/x.ts", ""), ("npm install", ""),
                                ("npm --prefix web test", ""), ("npm run", ""), ("npm test -w web", ""),
                                ("npm run lint --workspaces", ""), ("npm run lint --if-present", ""),
                                ("pnpm test -r", ""), ("npm test -- -w", "test")):
            self.assertEqual(failures.npm_script(command.split()), script, command)

    def test_a_missing_script_is_held_while_it_is_missing(self):
        memory.remember(self.root, LESSON)
        entry = self.lesson()
        self.assertEqual(failures.cannot_work(self.root, self.root, ["npm", "test"], entry),
                         "`package.json` has no `test` script; it has `test:unit`, `lint`")
        self.assertEqual(failures.cannot_work(self.root, self.root, ["npm", "run", "lint"], entry), "")
        (self.root / "web").mkdir()
        self.assertIn("has no `test` script", failures.cannot_work(self.root, self.root / "web", ["npm", "test"], entry))
        self.write("package.json", PACKAGE.replace('"lint"', '"test": "vitest", "lint"'))
        self.assertEqual(failures.cannot_work(self.root, self.root, ["npm", "test"], entry), "")

    def test_a_missing_make_target_too(self):
        memory.remember(self.root, {"text": "There is no `make test`; run `npm run test:unit`", "kind": "lesson",
                                    "where": "everywhere", "on": "make test", "fails": "no make target"})
        entry = self.lesson()
        self.assertEqual(failures.cannot_work(self.root, self.root, ["make", "test"], entry),
                         "the Makefile has no `test` target")
        self.assertEqual(failures.cannot_work(self.root, self.root, ["make", "--directory=web", "test"], entry), "")
        self.write("Makefile", self.read("Makefile") + "\ntest:\n\techo t\n")
        self.assertEqual(failures.cannot_work(self.root, self.root, ["make", "test"], entry), "")
        self.write("Makefile", "include common.mk\nbuild:\n\techo b\n")
        self.assertEqual(failures.cannot_work(self.root, self.root, ["make", "test"], entry), "", "can't see it all")


class Hooks(ProjectCase):
    files = {"package.json": PACKAGE, "CLAUDE.md": "# Shop\n", "src/app.ts": "export {}\n"}

    def hook(self, event, **data):
        data.setdefault("session_id", "learn-session")
        data.setdefault("cwd", str(self.root))
        data["hook_event_name"] = event
        done = run_plugin("hook", event, stdin=json.dumps(data))
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return json.loads(done.stdout) if done.stdout.strip() else None

    def failed(self, command, error, call="toolu_01Fail"):
        self.assertIsNone(self.hook("PreToolUse", tool_name="Bash", tool_input={"command": command}, tool_use_id=call))
        return self.hook("PostToolUseFailure", tool_name="Bash", tool_input={"command": command}, tool_use_id=call,
                         error=error, is_interrupt=False)

    def worked(self, command, call="toolu_01Works"):
        return self.hook("PostToolUse", tool_name="Bash", tool_input={"command": command}, tool_use_id=call,
                         tool_response={"stdout": "ok", "stderr": "", "interrupted": False})

    def context(self, out):
        return out["hookSpecificOutput"]["additionalContext"]

    def scratch(self):
        path = Path(os.environ["CLAUDE_PLUGIN_DATA"]) / "sessions" / "learn-session.json"
        return path.read_text() if path.exists() else ""

    def test_a_failure_then_a_fix_nudges_once(self):
        self.assertIsNone(self.failed("npm test", NPM_MISSING))
        out = self.worked("npm run test:unit")
        self.assertIn("never-say-it-twice: `npm test` failed (missing script), then `npm run test:unit` worked.",
                      self.context(out))
        self.assertIsNone(self.worked("npm run test:unit", call="toolu_01Again"))
        self.assertNotIn(HOME, self.scratch())

    def test_the_lesson_comes_back_and_holds_the_command(self):
        memory.remember(self.root, LESSON)
        out = self.hook("PreToolUse", tool_name="Bash", tool_input={"command": "npm test"}, tool_use_id="toolu_01H")
        reason = out["hookSpecificOutput"]["permissionDecisionReason"]
        self.assertEqual(out["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertIn("held this: `npm test` can't work here: `package.json` has no `test` script; it has "
                      "`test:unit`, `lint`.", reason)
        self.assertIn("The lesson `run-tests-npm-run` (learned 2026-12-10, CLAUDE.md:5) says: \"Run the tests with "
                      "`npm run test:unit`: there is no `test` script.\"", reason)
        self.assertIsNone(self.hook("PreToolUse", tool_name="Bash", tool_input={"command": "npm run test:unit"}))
        self.write("package.json", PACKAGE.replace('"lint"', '"test": "vitest", "lint"'))
        out = self.failed("npm test", NPM_MISSING)
        self.assertIn("This failed before, and a lesson was kept (`run-tests-npm-run`, learned 2026-12-10, in "
                      "CLAUDE.md:5)", self.context(out))
        self.assertIsNone(self.failed("npm test", "Exit code 1\nTests: 1 failed, 3 passed", call="toolu_01T"),
                          "a different failure is not what the lesson is about")
        self.assertIsNone(self.worked("npm run test:unit"), "no nudge: the lesson is kept already")

    def test_a_warning_a_person_wrote_comes_back_too(self):
        self.write("CLAUDE.md", "# Shop\n\n- `pytest` alone doesn't work here; use `uv run pytest`.\n")
        out = self.failed("pytest -q", "Exit code 1\nModuleNotFoundError: No module named 'django'")
        self.assertIn("CLAUDE.md:3, written by hand, is about this", self.context(out))

    def test_no_nudge_when_a_line_already_says_it(self):
        self.failed("npm install", "Exit code 1\nnpm error code ERESOLVE could not resolve")
        self.assertIn("then `pnpm install` worked", self.context(self.worked("pnpm install")))
        out = memory.remember(self.root, {"text": "Use `pnpm`, not `npm`", "kind": "rule", "where": "everywhere"})
        self.assertTrue(out.ok, out.text)
        self.failed("npm install", "Exit code 1\nnpm error code ERESOLVE could not resolve", call="toolu_01Again")
        self.assertIsNone(self.worked("pnpm install", call="toolu_01Works2"))

    def test_a_rule_job_6_checks_is_not_brought_back_twice(self):
        self.write("CLAUDE.md", "# Shop\n\n- Use `pnpm`, not `npm`.\n")
        out = self.failed("npm install left-pad", "Exit code 1\nnpm error code ERESOLVE could not resolve")
        self.assertNotIn("written by hand, is about this", json.dumps(out))
        self.assertIn("That broke the rule", self.context(out))

    def test_no_secret_or_raw_command_reaches_the_scratch(self):
        token = fake("github")
        self.failed("PGPASSWORD=Winter2024 psql -h db.internal app",
                    'Exit code 2\npsql: error: connection to server failed: FATAL: password authentication failed')
        self.failed(f"curl -H 'Authorization: token {token}' https://api.test/x",
                    f"Exit code 22\ncurl: (22) The requested URL returned error: 401 for token {token}",
                    call="toolu_01Curl")
        kept = self.scratch()
        self.assertIn('"sig": "psql"', kept)
        for value in ("Winter2024", token, "Authorization"):
            self.assertNotIn(value, kept)

    def test_an_interrupted_command_is_not_a_failure(self):
        self.hook("PostToolUseFailure", tool_name="Bash", tool_input={"command": "npm test"}, tool_use_id="toolu_01I",
                  error=NPM_MISSING, is_interrupt=True)
        self.assertNotIn("npm test", self.scratch())


if __name__ == "__main__":
    unittest.main()
