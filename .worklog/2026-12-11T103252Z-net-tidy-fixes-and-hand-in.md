**Their words:**

> Step 5 checks out: 195 tests pass on Python 3.10, 3.9 and 3.14. Through the real hooks, the first `git commit` was held with the lint rule in its own words and not counted, a commit after lint went through, and later a commit without lint got a reminder, then a block. Task rules came with the prompts that named them, the end-of-turn rule sent Claude back until `npm test` ran (also after an edit made with sed), and a token in a prompt was saved nowhere.
>
> Two things to fix before the README:
>
> 1. The Stop net fires on ordinary requests. Of 16 I wrote (bug reports, questions), 8 have "always", "never", "until", "No," or "Remember to" in them, such as "The cart always shows the wrong total, can you look?". Claude rightly keeps nothing, then gets sent back and has to say there was nothing to keep. Let the net count only the clearest signals ("from now on", "remember", "we decided", a correction), so a plain "always", "never" or "until" gets only the quiet nudge at the prompt. And when there is nothing to keep, let Claude finish without saying so.
>
> 2. tidy misses common pairs. It flagged none of these:
>    - "Use tabs for indentation." / "Don't use tabs for indentation."
>    - "Use `jest` for tests." / "Don't use `jest`; use `vitest`."
>    - "Use `pnpm`, not `npm`." / "Always use `pnpm` instead of `npm`."
>    - "Dates are stored in UTC." / "Store all dates in UTC."
>    It did catch near-identical lines and "Commit straight to `main`." / "Never commit straight to `main`.", and it flagged no unrelated pairs. A wrong flag costs little, since tidy only proposes. Also, a line kept with `confirm_scope: true` is still reported as a folder line, at every session start and in tidy.
>
> Then go ahead with step 6. Use the MIT license.

**What I did:**

- **The Stop net.** I added a stricter set of signals, and now only those arm the net:
  - "from now on" and "next time, …";
  - "remember" given as an instruction, but not "remember to" or "do you remember";
  - "we decided" or "we agreed";
  - a correction about how things are done: "that's not how we do it", "I already told you", "No, we use …".
  - A plain "always", "never" or "until", a bare "No," and "Remember to" still get the nudge at the prompt.
  - The net's text now tells Claude to just end its turn when there is nothing to keep.
  - I checked 12 plain prompts and 14 clear ones; then fixed two gaps found along the way ("We've decided" didn't arm the net, and "No, never mind" would have).
- **Tidy's pairs.** Tidy now compares what each line says to do and not to do, with "instead of", "rather than" and "prefer X over" read as not to do. Word stems are now the same in every form, so "stored" matches "store".
  - All four of your pairs are caught: the tabs and jest pairs as "may disagree", the pnpm and dates pairs as "said twice".
  - Eight related but separate pairs are not flagged.
- **Confirmed scopes.** A line kept with `confirm_scope: true` is now marked in the ledger, and neither the lint nor tidy reports it again.
- I wrote 3 new tests. All 198 pass on Python 3.10 and on 3.9.6. I committed and pushed the fixes as `a2f7290`.
- **Real runs (sonnet, headless, throwaway project in the scratchpad):**
  - With "I already told you…", Claude kept the line at the nudge, so the net wasn't needed.
  - With "Remember, the demo is in an hour…", the net fired. Claude kept nothing and finished with one plain line, without mentioning the check.
- **Step 6.**
  - I read the brief's hand-in rules and replaced README.md with ours: the six jobs, install, what it writes where, no network or model calls, secrets, commands and hooks, and how to uninstall.
  - I checked the code first: the only program it runs is `git`, and only to read.
  - I added the MIT license, at the repository root and in `solution/`, and gave both manifests a real description.
  - `./check` says "All good", and both manifests validate. Only the missing-icon warning is left.
  - I confirmed with `gh` that the repo is public. I installed the plugin from GitHub with the README's command into a throwaway config folder, so the real setup wasn't touched, and it installed.
  - I committed and pushed `b3ac37d` and `116a26e`.

**Files changed:**

- solution/nsit/gate.py
- solution/nsit/hook.py
- solution/nsit/moments.py
- solution/nsit/textsim.py
- solution/nsit/tidy.py
- solution/nsit/memory.py
- solution/tests/test_moments.py
- docs/design.md
- README.md
- LICENSE (new)
- solution/LICENSE (new)
- solution/.claude-plugin/plugin.json
- .claude-plugin/marketplace.json
- .worklog/2026-12-11T103252Z-net-tidy-fixes-and-hand-in.md

**Where it stands:** Both fixes and step 6 are done and pushed, and `./check` passes. The plugin has no icon; the directory check warns about it, but nothing requires one. Submitting the entry in the hackathons app is for them to do.
