# A reason said once, glued secret names, and step 3 started

**Their words:**

> [pasted message, about 10 lines:]
> Checked step 2: 102 tests pass on both Pythons. A throwaway shop project run through the MCP server and hooks behaved as designed: the moved helper path was fixed at session start, the checkout rule ended right after the merge and its empty rules file went, a line about a planned folder was left alone, and nothing was left in the scratch. The scrubber caught 22 of 23 sample secrets and left all ordinary lines alone, apart from a full 40-character hash, as you chose.
>
> Two small things, then step 3:
>
> 1. A kept line repeats its reason when the text already gives one. remember with text "Leave the checkout page alone until the `redesign` branch is merged: it rewrites this page." and why "the redesign branch rewrites this page" wrote "...is merged: it rewrites this page: the redesign branch rewrites this page. (...)". Don't append why when the text already says it.
>
> 2. For step 4: "PGPASSWORD=[removed] psql -h db.internal app" still gets through scrub.scrub() unchanged, because the secret's name is glued to a prefix. Catch names like PGPASSWORD and MYSQL_PWD, and make sure a failure's command signature skips leading VAR=value assignments.
>
> Then commit, push, and start step 3.

**What I did:**

- I stopped a kept line from adding its why when the text already says it or gives a reason of its own. The why stays in the ledger, and following hand edits still works. I added a test with your example.
- I made the scrubber read names like PGPASSWORD, MYSQL_PWD and GHTOKEN as secret names, and leave PWD and OLDPWD alone. I added your line and three more as tests, plus ordinary lines that must not change.
- I noted in the design that a failure's command signature skips leading VAR=value assignments. I committed and pushed both fixes as 138789d (103 tests passed on both Pythons).
- I started step 3:
  - a new shell reader (quotes, heredocs, sudo/env, sh -c) with a short command signature that drops VAR=value;
  - checks.py (checks Claude gives, checks read from plain rule lines, the ladder, the messages);
  - remember now takes a check, and there is a new broken tool;
  - hooks that block at the second break, count breaks after a tool runs, ask the user before an enforced rule is ended or edited, and guard the plugin's session folder;
  - /never-say-it-twice:allow handling and its skill.
  The 103 existing tests still pass.
- The usage limit was reached, so I stopped before writing step 3's own tests.

**Files changed:**

- Pushed in 138789d: docs/design.md, solution/nsit/instructions.py, solution/nsit/sync.py, solution/nsit/scrub.py, solution/tests/test_memory.py, solution/tests/test_scrub.py.
- Not committed yet (step 3 in progress):
  - solution/nsit/shell.py, solution/nsit/hook.py, solution/nsit/memory.py, solution/nsit/mcp_server.py, solution/nsit/project.py, solution/hooks/hooks.json, solution/tests/test_mcp.py;
  - new: solution/nsit/checks.py, solution/skills/allow/SKILL.md.
- This entry.

**Where it stands:** Step 3 is not finished. Its code is written but uncommitted. Still to do:
- step 3's own tests, and a headless check of the ladder;
- the block_after setting in plugin.json (the field names aren't confirmed yet);
- the design doc's job 6 section;
- then commit, push and a report.
