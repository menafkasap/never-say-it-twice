**Their words:**

> Step 4 checks out: 180 tests pass on both Pythons. Through the real hooks, `npm test` failing and `npm run test:unit` working gave one nudge, a typo gave none, and the session notes kept neither a password from a failed command nor a home path. The lesson landed in CLAUDE.md, the next session held `npm test` and pointed to `test:unit`, and the hold lifted once a test script existed.
>
> Go ahead with step 5.

**What I did:**

- I read the design for step 5 and the current delivery code. Rules kept for a task, a command or the end of a turn were only stored, never shown.
- I wrote `moments.py` and wired it into the hooks:
  - **Your note from step 4:** the first command a moment rule comes before is now held as a checkpoint that shows the rule, and is not counted as a break. A gate holds the command only while it isn't met. Once Claude has seen the rule, a break counts the way job 6 counts it.
  - A task rule with a check that Claude hasn't been shown is held the same way, at the first action that would break it.
  - Task rules are shown with the prompt that names one of their words, in any form.
  - A new Stop hook sends Claude back once: for an end-of-turn rule whose command hasn't run since the last edit, and for a prompt with a strong signal where no memory tool ran.
- I added the `tidy_report` tool and the `tidy` skill. They list lines said twice, pairs that may disagree, folder lines in CLAUDE.md, stale lines and files over budget, and change nothing. A quiet one-line lint at session start says the same. I cached word sets so comparing every pair stays fast: 0.47 s went down to 0.16 s on a 190-line file.
- I wrote 15 new tests. All 195 pass on Python 3.10 and on Python 3.9.6.
- I ran five headless sessions with sonnet on a throwaway project in the scratchpad:
  - The rule was "Run `npm run lint` before committing", kept for `git commit`. Twice, Claude looked the rule up itself and ran lint before committing, so nothing was held. With "run this exact command now", the first `git commit -am 'wip'` was held as a checkpoint; Claude ran lint, then committed, with no break counted.
  - That run showed the checkpoint giving Claude the internal regex, so I changed it to use the rule's own words.
  - A task rule was shown with the prompt that named it. When Claude went to finish, the Stop hook sent it back to run `npm test` for an end-of-turn rule it had never seen.
  - One setup step of mine skipped remember's "looks related" answer, so I kept that rule again with `new: true` and reran.
- I updated the design doc (Job 3, Job 5 and the hook map) and committed and pushed `13ec040`.

**Files changed:**

- solution/nsit/moments.py (new)
- solution/nsit/tidy.py (new)
- solution/skills/tidy/SKILL.md (new)
- solution/nsit/hook.py
- solution/nsit/checks.py
- solution/nsit/memory.py
- solution/nsit/mcp_server.py
- solution/nsit/stale.py
- solution/nsit/textsim.py
- solution/hooks/hooks.json
- solution/tests/test_moments.py (new)
- solution/tests/test_mcp.py
- docs/design.md
- .worklog/2026-12-11T092715Z-step-5-moments-stop-tidy.md

**Where it stands:** Step 5 is done and pushed. It's waiting for your go-ahead on step 6, the hand-in: the README, and a LICENSE for the plugin directory check. The Stop capture net is tested through the hook, but no real session hit it: Claude kept things on its own every time.
