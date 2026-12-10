# Marketplace owner and design draft

**Their words:**

> Read README.md, it's the spec. First set the owner in .claude-plugin/marketplace.json to menafkasap and commit. Then write a design for the six jobs to docs/design.md and wait for my review before writing any plugin code.

**What I did:**

- I read the spec in README.md, along with CLAUDE.md, `check`, `try-plugin` and the two plugin manifests.
- The repo was on `main`, so I created a branch called `build-plugin`. On it I set the owner in `.claude-plugin/marketplace.json` to `menafkasap` and committed the change (77e23a6).
- Three web-fetch helper agents read the current Claude Code docs and Proxify's Agentic Engineering guides, and each sent back a summary. I used the summaries to check the design against what the platform supports. The Claude Code pages were hooks, memory and plugins; the Proxify pages were hooks playbook, distribution, CLAUDE.md, secrets and make-it-yours.
- I wrote the design for the six jobs in `docs/design.md`. It ends with six decisions for them to make. I wrote no plugin code, and I did not commit the design.
- I pointed out that by the system clock it is 10 Dec, which is after the deadline in the README (Wed 9 Dec, 09:00 CET).

**Files changed:**

- `.claude-plugin/marketplace.json`: committed on `build-plugin`.
- `docs/design.md`: new, not committed.

**Where it stands:** Waiting for them. Before any plugin code, they need to review `docs/design.md` and answer the decisions in its section 10. The owner commit is on `build-plugin`, not on `main`.
