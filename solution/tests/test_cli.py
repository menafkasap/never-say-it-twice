"""bin/nsit: status and audit."""

from helpers import SOLUTION, ProjectCase, fake

import os
import subprocess
import unittest

from nsit import memory


class Cli(ProjectCase):
    files = {"CLAUDE.md": "# App\n", "src/legacy/a.js": "x\n"}

    def nsit(self, *args, cwd=None, env=None):
        return subprocess.run(["sh", str(SOLUTION / "bin" / "nsit"), *args], capture_output=True, text=True,
                              cwd=cwd or self.root, env=env, timeout=30)

    def test_status_groups_lines_by_where_they_live(self):
        memory.remember(self.root, {"text": "Store dates in UTC", "kind": "decision", "said_by": "Maria",
                                    "where": "everywhere"})
        memory.remember(self.root, {"text": "Use callbacks in legacy code", "where": {"paths": ["src/legacy/**"]}})
        memory.remember(self.root, {"text": "Add a down migration for each up migration",
                                    "where": {"tasks": ["migration"]}})
        memory.end(self.root, {"ref": "store-dates-utc", "reason": "we moved to zoned timestamps"})
        done = self.nsit("status")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("keeps 2 line(s)", done.stdout)
        self.assertIn(".claude/rules/src-legacy.md (for src/legacy/**)", done.stdout)
        self.assertIn("tasks: migration", done.stdout)
        self.assertIn("1 line(s) ended or replaced", done.stdout)
        self.assertIn("we moved to zoned timestamps", self.nsit("status", "--all").stdout)

    def test_status_shows_checks_and_breaks(self):
        self.write("CLAUDE.md", "# App\n\n- Never edit `src/legacy/` by hand.\n")
        memory.remember(self.root, {"text": "Use `pnpm`, not `npm`", "where": "everywhere"})
        memory.broken(self.root, {"ref": "use-pnpm-not-npm", "what": "ran npm install",
                                  "check": {"deny": {"commands": ["^npm\\b"]}}})
        memory.broken(self.root, {"ref": "CLAUDE.md:3", "what": "edited src/legacy/a.js"})
        out = self.nsit("status").stdout
        self.assertIn("keeps 1 line(s) for this project, and counts the breaks of 1 line(s) written by hand", out)
        self.assertIn("checked: no commands matching `^npm\\b`; broken 1 time(s); enforced", out)
        self.assertIn("written by hand; broken 1 time(s); enforced", out)

    def test_status_finds_the_project_from_a_subfolder(self):
        memory.remember(self.root, {"text": "Store dates in UTC", "where": "everywhere"})
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
        done = self.nsit("status", cwd=self.root / "src" / "legacy", env=env)
        self.assertIn("Store dates in UTC", done.stdout)

    def test_audit_finds_and_fixes_without_printing_the_secret(self):
        memory.remember(self.root, {"text": "Store dates in UTC", "where": "everywhere"})
        self.assertEqual(self.nsit("audit").returncode, 0)
        token = fake("github")
        self.write("CLAUDE.md", self.read("CLAUDE.md").replace("in UTC", "in UTC, token " + token))
        done = self.nsit("audit")
        self.assertEqual(done.returncode, 1)
        self.assertIn("CLAUDE.md:", done.stdout)
        self.assertNotIn(token, done.stdout)
        done = self.nsit("audit", "--fix")
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertNotIn(token, self.read("CLAUDE.md"))


if __name__ == "__main__":
    unittest.main()
