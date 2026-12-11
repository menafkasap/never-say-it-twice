**Their words:**

> Everything checks out on my side: 198 tests pass on Python 3.10, 3.9 and 3.14, `./check` says "All good", and the README's install command worked from GitHub in a throwaway config. One small addition to the README: under the install command, add the two-step form for Claude Code versions without `--marketplace`: `/plugin marketplace add menafkasap/never-say-it-twice`, then `/plugin install never-say-it-twice@never-say-it-twice`. Nothing else.

**What I did:**

- I added the two-step form to the README's install section, right under the `/plugin install … --marketplace …` command. It sits before the shell form, since both lines are typed in Claude Code too. One line says it is for a Claude Code version without `--marketplace`, then the two commands follow in one block, in the order they gave.
- I changed nothing else. The diff is 7 added lines in README.md.
- `./check` still says "All good". I committed and pushed `74f051b`.

**Files changed:**

- README.md
- .worklog/2026-12-11T105647Z-readme-two-step-install.md

**Where it stands:** Done and pushed. Submitting the entry in the hackathons app is still theirs to do.
