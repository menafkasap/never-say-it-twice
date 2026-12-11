**Their words:**

> Step 3 checks out: 154 tests pass on both Pythons, and the ladder works through the real hooks: the first edit to src/generated/ went through with a note, the next one was blocked, also through Bash, the undo went through, the allow lifted it for that session only, and a new session was blocked again. "Use `pnpm`, not `npm`" worked the same way, and the line with "unless" was never blocked.
>
> One thing for step 5: a moment rule kept with where.before only lives in the ledger, so Claude never sees it before the moment. Kept as "Run `pnpm lint` before committing" with a gate, the first `git commit -am 'wip'` after an edit went through, and Claude only heard about it afterwards. As the design says, the first matching command should be held as a checkpoint that shows the rule.
>
> Go ahead with step 4.

**What I did:**

- I read the design's Job 4. I ran a probe plugin in a throwaway project to see what the PostToolUseFailure hook really receives. The error holds the real output, with the home folder in it, so the plugin shortens paths as well as scrubbing.
- I wrote `failures.py`:
  - It notes a failed command in the session scratch: signature, kind of error, one scrubbed line, and long option names. It never keeps the command or its values.
  - It notices when a different command that does the same job works soon after, and nudges Claude to keep a lesson.
  - It skips retries, typos, network errors, failing tests and build errors.
- I added `on` and `fails` to `remember`. A kept lesson comes back as soon as its command fails that way again. A lesson about a missing npm script or make target holds the command before it runs, while the project still shows it is missing.
- I wrote 26 new tests. All 180 pass on Python 3.10 and on Python 3.9.6.
- I ran four headless sessions with sonnet on a throwaway project in the scratchpad:
  - Pair 1: `npm test` failed, `npm run test:unit` worked, and Claude kept the lesson, but only in the ledger (where.before). The next session had `npm test` held and ran `npm run test:unit`.
  - That session also showed a bug: the stale check called the lesson stale and proposed a nonsense rewrite.
  - I fixed the stale check. I made the nudge say where "everywhere". I fixed the scope check, which read "the `test` script" as the `test/` folder.
  - Pair 2: the lesson landed in CLAUDE.md, and the next session went straight to `npm run test:unit`.
- The throwaway project's allow list was ignored because that folder isn't trusted. I didn't accept the trust for you. I passed the npm commands with `--allowedTools` on those headless runs instead.
- I updated the design doc: Job 4, the anchor table, the scope note, the storage table and the hook map.
- I committed and pushed `b663432`.
- I left your step 5 note for step 5, as you asked.

**Files changed:**

- solution/nsit/failures.py (new)
- solution/nsit/hook.py
- solution/nsit/memory.py
- solution/nsit/mcp_server.py
- solution/nsit/checks.py
- solution/nsit/stale.py
- solution/tests/test_failures.py (new)
- solution/tests/test_stale.py
- docs/design.md
- .worklog/2026-12-11T081907Z-step-4-failures-and-lessons.md

**Where it stands:** Step 4 is done and pushed. It's waiting for your go-ahead on step 5, which will include holding the first matching command as a checkpoint for a where.before rule. The README and a LICENSE are still to do at hand-in (step 6).
