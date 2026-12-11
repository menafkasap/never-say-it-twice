"""Reading a Bash command: its simple commands, what it writes, and its signature."""

from helpers import SOLUTION  # noqa: F401 - puts the plugin on the path

import unittest

from nsit import shell


def sigs(command):
    return [shell.signature(words) for words in shell.commands(command)]


class Commands(unittest.TestCase):
    def test_splits_on_operators_but_not_inside_quotes(self):
        self.assertEqual(shell.commands('echo "a; b | c" && npm test; git status'),
                         [["echo", "a; b | c"], ["npm", "test"], ["git", "status"]])

    def test_drops_assignments_and_wrappers(self):
        self.assertEqual(shell.commands("PGPASSWORD=x psql -h db.internal app"), [["psql", "-h", "db.internal", "app"]])
        self.assertEqual(shell.commands("sudo -u deploy env CI=1 nohup npm ci"), [["npm", "ci"]])
        self.assertEqual(shell.commands("timeout 30 npm test"), [["npm", "test"]])

    def test_reads_what_a_shell_or_a_substitution_runs(self):
        found = shell.commands("bash -lc 'npm install && git push'")
        self.assertIn(["npm", "install"], found)
        self.assertIn(["git", "push"], found)
        self.assertIn(["npm", "run", "build"], shell.commands('echo "$(npm run build)"'))
        self.assertIn(["npm", "test"], shell.commands("echo `npm test`"))

    def test_a_commit_message_is_not_a_command(self):
        heredoc = ("git commit -m \"$(cat <<'EOF'\nStop `npm install` (all of it)\nRun \"`npm install`\" never\n"
                   "EOF\n)\" && git push")
        for command in (heredoc, "git commit -m 'Use `npm install` no more'",
                        'git commit -m "first line\nthen `npm install` here"',
                        'git commit -m "Stop \\`npm install\\` now"'):
            found = shell.commands(command)
            self.assertNotIn(["npm", "install"], found, command)
            self.assertEqual(found[0][:2], ["git", "commit"], command)
        self.assertEqual(shell.commands(heredoc)[-1], ["git", "push"])
        self.assertIn(["npm", "test"], shell.commands('X="$(npm test)"'), "a one-line substitution runs")

    def test_skips_comments_and_heredoc_bodies(self):
        self.assertEqual(shell.commands("npm test # && rm -rf src"), [["npm", "test"]])
        found = shell.commands("cat > notes.md <<'EOF'\nrm -rf src\nEOF\nnpm test")
        self.assertEqual(found, [["cat"], ["npm", "test"]])


class Views(unittest.TestCase):
    def test_a_command_is_also_matched_without_run_runners_and_options(self):
        self.assertEqual(shell.views(["pnpm", "run", "lint"]), ["pnpm run lint", "pnpm lint"])
        self.assertIn("jest --watch", shell.views(["npx", "jest", "--watch"]))
        self.assertIn("pytest -q", shell.views(["python3", "-m", "pytest", "-q"]))
        self.assertIn("pytest", shell.views(["uv", "run", "pytest"]))
        self.assertIn("git commit -m x", shell.views(["git", "-C", "repo", "commit", "-m", "x"]))
        self.assertIn("pnpm lint", shell.views(["pnpm", "--filter", "web", "run", "lint"]))
        self.assertEqual(shell.views(["ls", "-la"]), ["ls -la"])


class Signature(unittest.TestCase):
    def test_a_signature_names_the_command_without_values(self):
        cases = {
            "PGPASSWORD=Winter2024 psql -h db.internal app": ["psql"],
            "MYSQL_PWD=x mysql -u root app": ["mysql"],
            "npm run test:unit -- --watch": ["npm run test:unit"],
            "git commit -m 'fix the thing'": ["git commit"],
            "git -C repo status": ["git status"],
            "make -C sub build": ["make build"],
            "python3 -m pytest tests/ -k slow": ["python3 -m pytest"],
            "./node_modules/.bin/jest src": ["jest"],
            "cd web && pnpm --filter shop install": ["cd", "pnpm install"],
            "curl -H 'Authorization: x' https://example.test/api": ["curl"],
        }
        for command, want in cases.items():
            self.assertEqual(sigs(command), want, command)


class Writes(unittest.TestCase):
    def check(self, command, want, opaque=False):
        found, is_opaque = shell.writes(command, "/p")
        self.assertEqual((found, is_opaque), (want, opaque), command)

    def test_redirections_and_programs_that_write(self):
        self.check("echo x > src/a.txt", [("/p/src/a.txt", "write")])
        self.check("npm test > /dev/null 2>&1", [])
        self.check("npm test 2> err.log >&2", [("/p/err.log", "write")])
        self.check("cat <<EOF > out.md\nhello\nEOF", [("/p/out.md", "write")])
        self.check("tee -a log.txt < in.txt", [("/p/log.txt", "write")])
        self.check("cp a.txt b.txt", [("/p/b.txt", "write")])
        self.check("cd src && touch new.ts", [("/p/src/new.ts", "write")])

    def test_deletes_and_restores_are_told_apart(self):
        self.check("rm -f build/x.js", [("/p/build/x.js", "delete")])
        self.check("git rm -q old.ts", [("/p/old.ts", "delete")])
        self.check("git checkout -- src/a.ts", [("/p/src/a.ts", "restore")])
        self.check("git restore src/a.ts", [("/p/src/a.ts", "restore")])

    def test_in_place_edits_name_their_files_not_their_script(self):
        self.check("sed -i '' 's/a/b/' src/x.ts", [("/p/src/x.ts", "write")])
        self.check("sed -i 's/a/b/' src/x.ts", [("/p/src/x.ts", "write")])
        self.check("sed -i.bak -e 's/a/b/' -e 's/c/d/' a.txt b.txt", [("/p/a.txt", "write"), ("/p/b.txt", "write")])
        self.check("sed -n 1,5p a.txt", [])

    def test_inline_code_is_opaque(self):
        self.check("python3 -c \"open('x', 'w').write('y')\"", [], opaque=True)
        self.check("node <<'EOF'\nrequire('fs').writeFileSync('x', 'y')\nEOF", [], opaque=True)
        self.check("perl -pi -e 's/a/b/' src/y.ts", [("/p/src/y.ts", "write")], opaque=True)
        self.check("sh -c 'echo x > inner.txt'", [("/p/inner.txt", "write")])

    def test_written_paths_keeps_its_old_shape(self):
        self.assertEqual(shell.written_paths("echo x > a.txt && rm b.txt", "/p"), (["/p/a.txt", "/p/b.txt"], False))


if __name__ == "__main__":
    unittest.main()
