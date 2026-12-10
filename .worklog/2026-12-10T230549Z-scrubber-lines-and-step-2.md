# Scrubber lines, short commit hashes, and step 2

## Their words

> Checked the fix: all 68 tests pass on both Pythons, and 21 of 22 sample rule lines stay as written. Removing "changeme" is fine. Keep tests inside this repo, though; don't read my other projects.
>
> Three more lines still get through scrub.scrub() unchanged:
>
> - admin login: root / [removed]
> - The SMTP password, by the way, is [removed]
> - Staging basic auth is demo/[removed]
>
> When a line names a secret (password, pw, login, auth, token, key), remove every password-shaped word in it, not only the word right after the name. Add these three as tests, next to the ordinary lines.
>
> One thing to know before step 2: Ledger.save scrubs every string, and a full 40-character commit hash now counts as a secret. scrub_tree turns {"base": "<40-char hash>"} into "[secret removed]", while a 7-character hash survives. So either store short hashes in the ledger, or let the scrubber keep hex strings that git confirms are commits in this repo.
>
> Then commit, push, and go on with step 2.

## What I did

- I changed the scrubber: a line that names a secret (password, pw, login, auth, token, key and similar words) now loses every password-shaped word in it. The three lines are tests now, next to 15 new ordinary lines that name a secret and must stay as written. My first version changed five of those ordinary lines, and I fixed that. Pushed as 7505f08.
- For commit hashes I chose short ones: the plugin keeps 12-character hashes, in their own fields. A test shows that a full 40-character hash is still removed.
- I saved "keep tests in this repo, don't read my other projects" as a memory for later sessions. I didn't read any other project; my extra probes ran in throwaway folders I made.
- I built step 2:
  - End conditions (`merged`, `date`, `exists` / `gone`, and `manual` with one review) in `solution/nsit/ends.py`. When one is met, the rule's line is removed, its ledger entry ends with the reason, Claude is told once, and you see a one-line notice. `merged` also catches squash and rebase merges, a merge on the remote once fetched, and deleted branches.
  - The stale scan in `solution/nsit/stale.py`: paths and globs, package scripts, make targets, dependencies and code names. A git rename is fixed in place. Anything less certain becomes a one-line edit for Claude to propose, or a plain report.
  - Both run from SessionStart, UserPromptSubmit and a new PostToolUse hook on Bash.
- You said to cut the tidy skill first, then the dependency and code-name anchors, if time runs short. Time isn't short yet, so I built the anchors (report only).
- I added 33 tests (102 in all). They pass on Python 3.10 and 3.9.6. A probe on a realistic throwaway project flagged exactly its 3 planted problems and none of about 40 ordinary lines.
- I ran three headless Claude Code sessions with the plugin on a throwaway project. Claude kept "leave the checkout page alone until redesign is merged". The rule ended right after Claude ran the merge, and the notice showed. At the next start, a CLAUDE.md line naming a moved file was fixed.
- `claude plugin validate` passes. `./check` passes except README.md, which stays the brief until step 6.
- I updated the Job 2 part of docs/design.md to match what I built. Pushed as 14883f9.
- No helper agents were used.

## Files changed

- `solution/nsit/scrub.py`, `solution/tests/test_scrub.py` (7505f08)
- `solution/nsit/ends.py` (new), `solution/nsit/stale.py` (new), `solution/nsit/hook.py`, `solution/nsit/memory.py`, `solution/nsit/mcp_server.py`, `solution/nsit/project.py`, `solution/hooks/hooks.json`, `solution/tests/test_ends.py` (new), `solution/tests/test_stale.py` (new), `docs/design.md` (14883f9)
- This work log entry
- Outside the repo: one memory note

## Where it stands

Step 2 is done and pushed. Step 3 (checks, the ladder and `allow`) is next, waiting for your go-ahead.
