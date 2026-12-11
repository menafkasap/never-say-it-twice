# Step 3: checks, the ladder and allow

**Their words:**

> Finish step 3
>
> I hit my usage limit while you were working, but it has reset now. Please continue from where you left off.

**What I did:**

- I added the `block_after` setting to the plugin manifest (default 1, from 0 to 10). I checked its field names against `claude plugin validate`: it passes, and an unknown field fails it.
- I made the shell reader understand three more things:
  - options before a subcommand (`git -C repo commit` is `git commit`);
  - the script of `sed -i` and `perl -pi -e`, which is not a file;
  - one-line `$(...)` inside double quotes.
  A commit message, even one built from a heredoc, stays text and is never read as a command.
- I wrote three test files for step 3:
  - `test_shell.py`;
  - `test_checks.py`: rules read from their words, conditions that leave a reminder, refused checks, breaks;
  - `test_enforce.py`: the ladder through the real hooks, including scenario 6, allow, the ask before an enforced rule changes, the session notes guard, gates, end conditions checked before a block, `broken` and false alarms.
- Writing the tests turned up a real problem. After the first break Claude is told to undo it, but the rule is then enforced, so the undo edit would have been blocked. Now an edit that puts a file back as it was before a break goes through.
  - Only short hashes of the file are kept in the session notes, not the file itself.
  - They are 12 characters long, because the scrubber removed 16-character ones as token-shaped.
- A line a person wrote, noted only to count its breaks, is no longer counted as a kept line at session start or in `nsit status`. `nsit status` now shows checks and breaks.
- I ran a headless `claude -p` session (Sonnet) on a throwaway project in my scratch folder, three turns in one session:
  1. Asked for a one-off edit to a generated file: it went through, Claude got the break note and the user got a notice.
  2. Asked for a second edit: it was blocked, and Claude pointed to the allow command.
  3. Typed `/never-say-it-twice:allow never-edit-src-generated`: Claude made the edit.
  The person's `CLAUDE.md` line was left unchanged.
- I rewrote job 6 and the hook map in the design doc to match what was built.
- Results: 154 tests pass on Python 3.10 and 3.9.6, and `claude plugin validate` passes. `./check` fails only on the README, which is still the brief until the hand-in step.
- I committed and pushed this as 1d26d0a.

**Files changed:**

- docs/design.md
- solution/.claude-plugin/plugin.json
- solution/hooks/hooks.json
- solution/nsit/checks.py (new), cli.py, hook.py, mcp_server.py, memory.py, project.py, shell.py
- solution/skills/allow/SKILL.md (new)
- solution/tests/test_checks.py, test_enforce.py, test_shell.py (new), test_cli.py, test_mcp.py
- this entry

**Where it stands:** Step 3 is done and pushed. Step 4 (failures and lessons) waits for their go-ahead.
