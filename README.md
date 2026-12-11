# never-say-it-twice

A Claude Code plugin that gives Claude a project memory, kept in the project's own files.

Say something once, in passing:

- "btw, Maria and I agreed dates are stored in UTC, the reports compare across time zones";
- "leave the checkout page alone until the redesign is merged";
- "`npm test` needs Docker here, run `npm run test:unit`".

Claude keeps it as one short line with who said it, when and why. The plugin brings the line back where it applies and nowhere else, ends it when its condition is met, and notices when the code has moved under it. A rule that keeps being broken gets its action blocked instead of another reminder.

The plugin makes no model calls and no network calls. Hooks decide *when* with cheap pattern checks; the Claude in your session decides *what* to keep, because it has the conversation.

## Install

You need Claude Code, git and `python3` (3.9 or later). It uses the standard library only, so there is nothing else to install. It runs on macOS and Linux.

In Claude Code:

```
/plugin install never-say-it-twice --marketplace menafkasap/never-say-it-twice
```

On a Claude Code version without `--marketplace`, add the marketplace first, then install from it:

```
/plugin marketplace add menafkasap/never-say-it-twice
/plugin install never-say-it-twice@never-say-it-twice
```

Or from a shell:

```bash
claude plugin install never-say-it-twice --marketplace menafkasap/never-say-it-twice
```

Then start a new session, so its hooks and memory tools load.

**One setting.** `block_after` (0 to 10, default 1) is how many times a kept rule may be broken, each time with a reminder, before the next attempt is blocked. With 0, a rule with a check blocks from the first attempt. Left unset, it is 1. Set it when you install, with `--config block_after=0`, or later with `/plugin configure never-say-it-twice@never-say-it-twice`.

**To try it without installing**, clone this repo and run `./try-plugin ~/some-project`. Claude then starts in that project with only this plugin, and none of your own setup.

## What it does

### 1. Remember what was agreed, and why

- When your message may hold something to keep, the prompt hook adds a one-line nudge. Signal words include *agreed, decided, from now on, always, never, until, for now, remember, instead of*, or *no, that's wrong*. Claude then keeps the line with the `remember` tool, or ignores the nudge.
- The plugin stamps the date and your git `user.name`, never your email. When you quote someone else, it is kept as "Maria via Alex".
- If Claude doesn't know why, it leaves the reason empty or asks you. The plugin never invents one.
- **A safety net:** a message can say outright that something should outlast the task: "from now on", "remember: …", "we decided", "that's not how we do it here". If nothing was kept that turn, the `Stop` hook sends Claude back once. With nothing to keep, Claude just finishes without mentioning it.

In the next session the line is already loaded:

```markdown
- Store and compare dates in UTC: reports compare data across time zones. (Maria via Alex, 2026-12-10)
```

### 2. Know when a rule stops applying

Claude turns "until …" into a condition the plugin can check, with git and the file system only:

| Said like | Kept as | Ends when |
|---|---|---|
| "until the redesign is merged" | `merged: redesign` (or a pull request, `"#12"`) | The branch's own commits reach the default branch. Squash and rebase merges count. |
| "this week", "until Friday" | `date: 2026-12-18` | The date has passed. |
| "until `legacy/` is deleted", "until the `newCheckout` flag is gone" | `gone:` or `exists:` a path, a glob or a word in the code | The path or word is gone, or there. |
| "for now", "until the client signs off" | `manual`, with a review date | You or Claude end it. After 14 days Claude asks you once whether it still holds. |

These are checked at session start, on every prompt, after git commands that move HEAD, and just before a rule would block something. When a condition is met, the line comes out of its file, the ledger keeps it as ended, and you and Claude are told once.

**Stale lines.** The plugin also checks what each instruction line points at: paths and globs, package scripts, make targets, dependencies and code names in backticks. It scans every `CLAUDE.md`, `.claude/rules/` and its own rules. When git shows a file was renamed, it fixes the line in place and tells you. When the new target isn't certain, it reports the line with an edit to propose. It never guesses.

### 3. Apply a rule only where it belongs

`remember` needs to know where a line applies, and that decides where the line lives:

| Applies | Example | Lives in | Shown |
|---|---|---|---|
| Everywhere | "dates in UTC" | `CLAUDE.md` | Every session. |
| To a folder or files | "in `src/legacy/` use callbacks, not async/await" | `.claude/rules/<name>.md`, under `paths:` | When Claude reads or edits a matching file. |
| To a task | "migrations: never edit an old one, add a new one" | The ledger | With a prompt that names the task, once per session. |
| Before a command | "run `pnpm lint` before committing" | The ledger | The first matching command is held once as a checkpoint that shows the rule. It goes through right away when lint has already run. |
| Before finishing | "don't say done until `npm test` passes" | The ledger | At the end of a turn that changed files, if the command hasn't run since the last edit. |

The plugin pushes back when a line names a folder but is kept for everywhere. A rule for one folder stays out of every other folder, task and moment.

### 4. Learn from what went wrong

- When a command fails, the plugin notes it in the session scratch. It keeps the program and its script or subcommand (never the arguments), the kind of error and one scrubbed line of it.
- Suppose another command then does the same job and works: `npm test` failed with a missing script, then `npm run test:unit` passed. Claude is nudged once to keep that as a lesson.
- There is no nudge after a typo, a retry, a network error or failing tests.
- A lesson goes under "How this project really works" in `CLAUDE.md`, so Claude sees the right command before it tries the wrong one.
- If the old command fails the same way again, the lesson comes back with the failure.
- A lesson about a missing npm script or make target holds the command before it runs, for as long as the script is still missing.

### 5. Keep the instructions clean

- **No duplicates.** `remember` doesn't add a line that is already kept. It refreshes the old line's date instead.
- **Replace, don't contradict.** When related lines exist, `remember` lists them and asks Claude to replace one or say the new line is separate. A replacement takes the old line's place in the same file, also in the parts of `CLAUDE.md` you wrote by hand, and the old text stays in the ledger's history.
- **Short files.** A line plus its reason can be at most 200 characters. The plugin's block can have at most 30 lines, and `CLAUDE.md` should stay under 200 lines.
- **A quiet lint** at session start finds lines said twice, pairs that may disagree, folder lines sitting in `CLAUDE.md` and files over budget. Claude doesn't bring it up unprompted.
- **`/never-say-it-twice:tidy`** lists all of that, plus lines that point at nothing. Claude proposes one cleanup as a before/after diff and changes nothing until you agree.

### 6. Stop a rule being broken again

- A rule can carry a check that names the actions which break it. Paths no edit may touch, commands that may not run and text no edit may add are three kinds. The fourth is a gate: "run `pnpm lint` before committing".
- Claude can give the check to `remember`. The plugin also reads checks from the words of a line, kept or written by hand: "never edit `src/generated/`", "leave X alone", "use `pnpm`, not `npm`", "run `X` before committing".
- **The first break** goes through, and is counted in the ledger. Claude is told which rule it broke, what to do instead, to tell you, and to undo it.
- **The next attempt** is blocked before it runs. The reason says which rule, why, what to do instead, and how you lift the block. Breaks count across sessions.
- **The way out is yours.** `/never-say-it-twice:allow <id>` lifts a block for this session, and only you can type it. Before Claude ends, replaces or calls off an enforced rule, you are asked. Undoing a break is never blocked.

## What it writes, and where

| Where | What | Shown to Claude | In git |
|---|---|---|---|
| `CLAUDE.md`, between the plugin's markers | Rules, decisions and lessons that apply everywhere. One line each, with why, who and the date. | Every session, loaded by Claude Code. | Yes |
| `.claude/rules/<name>.md` | Rules for one folder or kind of file, under `paths:`. | When Claude touches a matching file. | Yes |
| `.claude/never-say-it-twice/ledger.json` | The bookkeeping for every kept line: who, when, why, scope, end, check, breaks and history. Also the text of task and moment rules, ended and replaced lines, and a lesson's command. | No, the hooks read it. | Yes, as shared team memory |
| `${CLAUDE_PLUGIN_DATA}/sessions/<session>.json`, in Claude Code's own data folder for the plugin | This session's scratch: rules already shown, the last few failures (signature, kind and one scrubbed line), checkpoints passed, blocks you lifted, and short hashes of files from before a break. | No | No. It is deleted when the session ends. |

The plugin writes nothing else. If the project has no `CLAUDE.md`, it creates one the first time it needs it. When the project has an `AGENTS.md`, the new file starts with `@AGENTS.md`, so that file keeps loading.

Its block in `CLAUDE.md` looks like this. You can edit it by hand: the ledger follows your edits, and a line you delete counts as ended.

```markdown
<!-- never-say-it-twice: kept by the plugin. Edit freely; it follows your edits. -->
## Agreed in this project
- Store and compare dates in UTC: reports compare data across time zones. (Maria via Alex, 2026-12-10)
- Use pnpm, never npm: the lockfile is pnpm-lock.yaml. (Alex, 2026-12-09) [enforced]

## How this project really works
- Run unit tests with `npm run test:unit`; `npm test` also needs Docker. (learned 2026-12-10, `npm test` failed)
<!-- /never-say-it-twice -->
```

`/never-say-it-twice:memory` shows everything kept and where each line lives. So does `nsit status`, which Claude Code puts on the `PATH` of its Bash tool while the plugin is enabled.

## Never a secret, never raw text

- **Everything is scrubbed before it is written.** This catches known token formats (the ones `./check` looks for, plus JWTs), `key=value` pairs whose names look secret, long random-looking strings, and every value in the project's `.env*` files. A match becomes `[secret removed]`. The `.env` values are read into memory for this and never stored.
- **No raw text.** The plugin never stores prompts, transcripts or command output. For a failed command it keeps a signature, an exit code and one scrubbed line, and only in the session scratch.
- **Guarded files.** An edit that would put a secret into `CLAUDE.md`, `.claude/rules/` or the ledger is denied, including one Claude makes directly.
- **Audit.** Each session start scans everything the plugin wrote and scrubs it in place if needed. `nsit audit` runs the same scan for you.

**No network.** The only program the plugin runs is `git`, and only to read the repository: history, branches, tracked files and your `user.name`. It never fetches, pushes or changes anything in git.

## Commands, tools and hooks

| You type | It does |
|---|---|
| `/never-say-it-twice:memory` | Shows what this project keeps, and where each line lives. |
| `/never-say-it-twice:tidy` | Proposes one cleanup of the instruction files. |
| `/never-say-it-twice:allow <id>` or `all` | Lifts a block for this session. Claude can't run it. |

Claude gets five memory tools: `remember`, `recall`, `end`, `broken` and `tidy_report`. They are approved without asking you, except a change to an enforced rule.

| Hook | Does |
|---|---|
| `SessionStart` | Ends rules whose condition is met, reports stale lines, runs the lint and the secret audit. |
| `UserPromptSubmit` | Adds the nudge, shows task rules, reads `/never-say-it-twice:allow`. |
| `PreToolUse` | Holds checkpoints and commands a lesson says can't work, blocks a rule that was already broken, guards the kept files. |
| `PostToolUse`, `PostToolUseFailure` | Counts breaks, notes failures and nudges for a lesson. |
| `Stop` | The safety net, and rules for the end of a turn. Never twice in a row. |
| `SessionEnd` | Deletes the session scratch. |

## Uninstall

```bash
claude plugin uninstall never-say-it-twice
```

What it kept stays in your project, as plain files you own. To remove that too, delete the block between the plugin's markers in `CLAUDE.md`, the `.claude/rules/` files it made (`nsit status` lists them, before you uninstall), and `.claude/never-say-it-twice/`.

## In this repo

| Path | What |
|---|---|
| `solution/` | The plugin: `hooks/`, the memory MCP server, `skills/`, `bin/nsit` and the Python package `nsit/`. |
| `solution/tests/` | The tests. Run `cd solution/tests && python3 -m unittest discover -s .` |
| `docs/design.md` | The design: how each job works, and why. |
| `try-plugin`, `check` | Try the plugin on another project; check the repo before hand-in. |
| `.worklog/` | The work log Claude kept while building this. |

## License

MIT. See [LICENSE](LICENSE).
