# Design: never-say-it-twice

Reviewed on 10 Dec 2026. The answers to the open questions are in [section 10](#10-decisions).

## 1. The idea

The plugin gives Claude a project memory that lives in the project's own files. Hooks watch for the moments that matter: a decision said in passing, a command that fails, a rule being broken, a merge that ends a temporary rule. At those moments the plugin does one of two things:

- it asks Claude to keep what it just learned, through the plugin's `remember` tool, or
- it acts on what is already kept: it shows a rule where it applies, blocks an action, or ends or fixes a rule.

Everything kept is one short line with who said it, when and why. Each line has exactly one home:

- `CLAUDE.md` for what applies everywhere;
- `.claude/rules/` for what applies to one folder;
- the plugin's ledger for what applies to one task or moment, plus the bookkeeping behind every line.

How a rule moves through its life:

1. It is kept.
2. It is shown where it applies.
3. If it is broken, Claude is reminded.
4. If it is broken again, the action is blocked.
5. It ends or is replaced, and stays in the ledger's history.

## 2. Principles

1. **One home per instruction.** A rule's text sits in one file only. Copies drift apart and end up contradicting each other.
2. **Claude judges; the plugin's code doesn't guess.** The plugin makes no model calls and no network calls. Hooks decide *when* with cheap pattern checks. The Claude in your session decides *what* to keep, because it has the conversation.
3. **Advise, then remind, then block.** A written rule advises. The first time it is broken, Claude is reminded. After that, the action is blocked.
4. **Every rule carries its scope, its end and its anchors.** The scope says where it is shown. The end condition says when it stops. The anchors (the paths, scripts and names it mentions) show when the code has moved under it.
5. **Keep short lines, never raw text.** The plugin stores no prompts, transcripts or command output. Everything written is scrubbed for secrets first.
6. **Nothing silent.** Every change the plugin makes is announced to Claude and to you. A replaced or ended line stays in the ledger's history.

## 3. What Claude Code gives us

I checked these against the current docs. Local Claude Code is 2.1.319. The design depends on them.

| Fact | Used for |
|---|---|
| `CLAUDE.md` loads at session start. Block-level HTML comments are stripped before Claude sees it. | Rules that apply everywhere. Markers that cost no context. |
| `.claude/rules/*.md` files with `paths:` frontmatter load only when Claude reads, writes or edits a matching file. Rules files without `paths:` load at session start. | Folder rules, using Claude Code's own loading. |
| `AGENTS.md` is read only when there is no `CLAUDE.md`. | If the plugin creates a `CLAUDE.md`, the file must import `@AGENTS.md`. |
| `PreToolUse` can allow an action, or deny it with a reason Claude sees. Its `additionalContext` arrives with the tool result, so after the tool has run. | Blocking. Anything Claude must see *before* an action is delivered as a deny. |
| `PostToolUseFailure` fires for a failed Bash command. The docs' example has `error` starting with "Exit code 1". | Catching failures. |
| `UserPromptSubmit` and `SessionStart` (`startup`, `resume`, `clear`, `compact`) can add context. | Nudges, task rules and notices. |
| `Stop` can send Claude back to work with a reason. `stop_hook_active` prevents loops. | A safety net at the end of a turn. |
| A plugin's `bin/` folder is on the Bash `PATH`. `${CLAUDE_PLUGIN_DATA}` is a per-user folder that survives plugin updates. | The CLI and the session scratch. |
| Plugin MCP tools are named `mcp__plugin_<plugin>_<server>__<tool>`. Hooks see subagents' tool calls too. | The memory tools. Rules also apply inside subagents. |
| `userConfig` in `plugin.json` reaches hooks as `CLAUDE_PLUGIN_OPTION_<KEY>`. | Settings such as the block threshold. |

### Confirmed by running it (step 0)

A throwaway probe plugin ran in headless sessions (`claude -p`, with the same flags as `try-plugin`). These results come from those runs:

- A failing Bash command fires `PostToolUseFailure`, with `error: "Exit code 1"`.
- `CLAUDE_PLUGIN_DATA` is set under `--plugin-dir`, to `~/.claude/plugins/data/<name>-inline`. Hooks and the MCP server both get it, along with `CLAUDE_PROJECT_DIR` and `CLAUDE_PLUGIN_ROOT`.
- The MCP server starts in the project folder.
- `UserPromptSubmit` sees a slash command exactly as typed (`/probe:allow pnpm-only`). `UserPromptExpansion` also reports it, with `command_name`, `command_args` and `command_source: "plugin"`.
- A `PreToolUse` allow for the plugin's own MCP tool works in a non-interactive run. There was no prompt and no denial.
- Plugin MCP tools are deferred behind tool search by default, so Claude first had to look the tool up with `ToolSearch`. With `"alwaysLoad": true` on the server in `.mcp.json`, Claude called the tool directly. The server's `instructions` reached Claude in both cases.
- `Stop` gets `last_assistant_message`.
- Tool names keep the hyphens: `mcp__plugin_<plugin>_<server>__<tool>`.

## 4. Building blocks

| Piece | What it is |
|---|---|
| `hooks/hooks.json` → `nsit/hook.py` | One Python entry point for `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, `PostToolUseFailure`, `Stop` and `SessionEnd`. |
| MCP server `memory` → `nsit/mcp_server.py` | Five tools for Claude (listed after this table). |
| Skills | `/never-say-it-twice:memory` shows what is kept and where. `:tidy` cleans up the instruction files. `:allow <id>` lifts a block for this session, and only you can use it. |
| `bin/nsit` | A CLI for you and the tests: `status`, `check`, `audit`. |

The five memory tools:

- `remember(text, why, kind, said_by?, where, until?, check?, replaces?, new?)`
- `recall(query?, path?, include_ended?)`
- `end(ref, reason)`
- `broken(ref, what, check?, false_alarm?)`
- `tidy_report()`

Why MCP tools rather than a shell command:

- The arguments arrive as JSON, so there is no quoting to get wrong. A backtick inside a double-quoted shell argument would run as a command.
- The server sets `"alwaysLoad": true`, so the tool descriptions are in Claude's context from the start. The server's `instructions` carry the standing rule on when to keep something.

The runtime is Python 3.9 or later, standard library only, so there is nothing to install:

- On macOS, the command line tools that provide git also provide `python3`. Every mainstream Linux has it.
- If `python3` is missing, a small shell wrapper makes each hook exit quietly instead of failing on every tool call.

```
solution/
  .claude-plugin/plugin.json
  hooks/hooks.json            → nsit/hook.py
  .mcp.json                   → nsit/mcp_server.py
  bin/nsit                    → nsit/cli.py
  skills/{memory,tidy,allow}/SKILL.md
  nsit/                       ledger, scrub, scopes, end conditions, stale scan, checks
  tests/
```

## 5. What it writes where

| Where | What | Shown to Claude | In git |
|---|---|---|---|
| `CLAUDE.md`, between the plugin's markers | Rules, decisions and lessons that apply everywhere. One line each, with why, who and date. | Yes, every session, loaded by Claude Code. | Yes |
| `.claude/rules/<scope>.md` | Rules for one folder or kind of file, under `paths:`. | Only when Claude touches a matching file. | Yes |
| `.claude/never-say-it-twice/ledger.json` | The bookkeeping for every kept line: who, when, why, scope, end, check, breaks and history. Also the text of task and moment rules, ended and replaced lines, and a lesson's command and how it fails. | No. The hooks read it. | Yes, as shared team memory |
| `${CLAUDE_PLUGIN_DATA}/sessions/<session>.json` | This session's scratch: rules already shown, the last few failures (signature, kind and one scrubbed error line), checkpoints passed, blocks you lifted, and short hashes of files from before a break, so that undoing it is allowed. | No | No. It is outside the repo and deleted at session end. |

The plugin writes nothing else. It never stores prompts, transcripts or `.env` values. Of a failed command's output it keeps one scrubbed line, and only in the session scratch.

If the project has no `CLAUDE.md`, the plugin creates one the first time it needs it. If the project has an `AGENTS.md`, the new file starts with `@AGENTS.md`, so `AGENTS.md` keeps loading.

The managed block in `CLAUDE.md`:

```markdown
<!-- never-say-it-twice: kept by the plugin. Edit freely; it follows your edits. -->
## Agreed in this project
- Store and compare dates in UTC: reports compare data across time zones. (Maria via Menaf, 2026-12-10)
- Use pnpm, never npm: the lockfile is pnpm-lock.yaml. (Menaf, 2026-12-09) [enforced]

## How this project really works
- Run unit tests with `pnpm test:unit`; `pnpm test` also needs Docker. (learned 2026-12-10, `pnpm test` failed)
<!-- /never-say-it-twice -->
```

A folder rule, in `.claude/rules/src-pages-checkout.md`:

```markdown
---
paths:
  - "src/pages/checkout/**"
---
- Leave the checkout page alone until the `redesign` branch is merged: it rewrites this page. (Menaf, 2026-12-10)
```

That rule's ledger entry:

```json
{
  "id": "checkout-freeze",
  "kind": "rule",
  "home": ".claude/rules/src-pages-checkout.md",
  "text": "Leave the checkout page alone until the `redesign` branch is merged: it rewrites this page.",
  "why": "the redesign branch rewrites this page; edits here would conflict",
  "said_by": "Menaf", "noted_by": "Menaf", "said_on": "2026-12-10",
  "where": { "paths": ["src/pages/checkout/**"] },
  "until": { "merged": "redesign", "into": "main", "own_commits_when_said": 3 },
  "check": { "deny": { "paths": ["src/pages/checkout/**"] } },
  "breaks": [], "stage": "remind",
  "history": [{ "on": "2026-12-10", "event": "kept", "how": "said in passing" }]
}
```

The `text` field is only a pointer for finding the line again. The file named in `home` is what counts. If you edit a line by hand, the ledger follows the edit.

## 6. The six jobs

### Job 1: Remember what was agreed, and why

**The moment.** In the middle of another request you say: "btw, Maria and I agreed dates are stored in UTC, the reports compare across time zones." In a later session you ask: "add created_at to the CSV export."

**Catching it.** There are three layers, and each one is cheap:

1. The `remember` tool's description tells Claude when to use it. That covers a decision, a rule, a preference, a correction, a temporary constraint, or your OK on an approach that matters beyond the current task.
2. `UserPromptSubmit` checks your message for signal words such as *agreed, decided, from now on, let's use, always, never, don't, until, for now, because, btw, remember, instead of*, or *no that's wrong*. On a match it adds a one-line nudge: "This message may hold something to keep. If it does, keep it with `remember`." The scratch file gets only the names of the matched signals, never your text.
3. `Stop` is the safety net. Suppose the message had a clear signal and no memory tool was called this turn. Then `Stop` sends Claude back once to keep it. If there is nothing to keep, Claude just ends its turn without mentioning it. The clear signals say outright that something should outlast the task:
   - *from now on*, *going forward* or *next time, …*;
   - *remember* given as an instruction (*remember: …*, *remember that …*), but not *remember to …*;
   - *we decided* or *we agreed*;
   - a correction about how things are done here: *that's not how we do it*, *I already told you*, *No, we use …*.

   A plain *always*, *never*, *until*, a bare *No,* or *remember to* also turn up in bug reports ("the cart always shows the wrong total"). They only get the nudge.

**Keeping it.** `remember` takes the line, the reason, the kind (decision, rule or lesson), who said it, where it applies, when it ends, an optional check, and what it replaces.

- The plugin stamps the date and the git `user.name`. It never stores the email address.
- "Who said it" defaults to that user. When you quote someone else, it becomes "Maria via Menaf".
- If you gave no reason, Claude leaves `why` empty or asks you. The plugin never invents one.
- Then the plugin scrubs the line (section 7), checks it for duplicates and conflicts (job 5), and files it by scope (job 3).

**Bringing it back.**

- Lines that apply everywhere are in `CLAUDE.md` in every later session, with why, who and date.
- Scoped lines come back as described in job 3.
- `recall` answers "why do we…?", including lines that have since been replaced or ended.
- The note at session start asks Claude to say in one line when a kept rule shaped its work, so you can see the memory working.

### Job 2: Know when a rule stops applying

**End conditions.** Claude turns "until …" into a condition the plugin can check without a model:

| `until` | Said like | Met when |
|---|---|---|
| `merged: <branch>` or `merged: "#12"` | "until the redesign is merged" | The branch's own commits are in the default branch, or in the branch you named, locally or on `origin` once fetched. Squash and rebase merges count too. A branch with no commits of its own yet doesn't count, unless a merge commit naming it lands. A deleted branch counts when its last seen commit, or a merge naming it, is on the target. `#12` counts when a merge of pull request 12 lands ("Merge pull request #12", "(#12)"); a commit that only mentions #12 doesn't. This uses git only, with no network calls, and keeps commit hashes 12 characters long. |
| `date: 2026-12-18` | "this week", "until Friday" | The date has passed (the rule ends the day after). |
| `exists:` or `gone:` a path or glob, `path: text` for text in one file, or a word in the code | "until the new client is in", "until legacy/ is deleted", "until the `newCheckout` flag is gone" | The path, glob, text or word is there, or is gone. Instruction files don't count when looking for a word. |
| `manual`, with a `review` date | "for now", "until the client signs off" | You or Claude call `end`. On the review date (14 days later by default), Claude asks you once whether the rule still holds. |

A condition that is already met when the rule is kept is refused, and so is a date in the past.

**When it's checked.** End conditions are checked at these points:

- at session start;
- on every prompt, for rules that have an end condition (a few git calls; the search for squash and rebase merges is left to the other points);
- after a Bash command that moves HEAD (`merge`, `pull`, `checkout`, `switch`, `rebase`, `reset`, `commit`) or fetches;
- just before a rule would block something, so a rule never blocks after its condition is met.

Nothing is changed while git is in the middle of a merge or rebase.

**When the condition is met.**

- The line comes out of its file. A rules file left empty is deleted.
- The ledger entry moves to `ended`, with the date and the reason.
- Claude is told once, for example: "Rule ended: `redesign` was merged into main in a1b2c3d4e5f6, so the checkout page is open again."
- You see a one-line notice.

**Stale because the code moved.** The plugin scans every instruction file for anchors: all `CLAUDE.md` files, `.claude/rules/`, and the ledger's own rules.

| Anchor | Example | Still true if | If not, where it went |
|---|---|---|---|
| Path or glob | `src/utils/date.ts`, `src/legacy/**` | It exists, or matches a tracked file. A path git never had, or one it ignores, is left alone. | git rename history first, then a single file with the same name. |
| Package script | `pnpm test:unit`, `npm run lint` | A `package.json` in the repo has the script. A line that says the command fails ("`npm test` fails", "not `npm start`"), or a lesson about it (job 4), is left alone: the missing script is its point. | The closest script name. |
| make target | `make test` | The `Makefile` has the target. Left alone the same way ("there is no `make test`"). | The closest target. |
| Dependency | `jest`, `moment` | A manifest lists it (`package.json`, `requirements*.txt`, `pyproject.toml`, `Pipfile`, `Gemfile`, `go.mod`, `Cargo.toml`). | Reported only, when git history shows it was removed. A line that says not to use it ("`date-fns`, not `moment`") is left alone. |
| Code name in backticks | `parseInvoice()` | `git grep -w` finds it outside the instruction files. | Reported only, when git history shows it was removed. |

The scan runs at session start, and again after a Bash command that moves HEAD, or moves or deletes files. Each run stops after about a second, and each finding is told once per session.

What happens with a stale line:

- **The plugin's own lines and `paths:` globs:** the plugin fixes them in place when the new target is certain, and keeps the old text in history.
- **Lines a person wrote:** when the new target is certain (a git rename), the plugin fixes the line directly and tells you. Otherwise Claude gets the exact one-line edit to propose, and you accept it or not.
- **No clear new target:** the plugin reports the line. It never guesses.

### Job 3: Apply a rule only where it belongs

`remember` requires a `where`. The plugin pushes back if a line names a folder but is meant to apply everywhere, or if a glob matches no file. A word the line itself calls a script, target or command ("there is no `test` script") is not taken for the `test/` folder. If you confirm that such a line applies everywhere (`confirm_scope`), the ledger marks it, and the lint and tidy stop raising it.

| Scope | Example | Lives in | Shown |
|---|---|---|---|
| Everywhere | "dates in UTC" | `CLAUDE.md` | Every session. |
| Folder or files | "in `src/legacy/` use callbacks, not async/await" | `.claude/rules/src-legacy.md` with `paths: src/legacy/**` | When Claude reads or edits a file there, loaded by Claude Code. |
| Task | "migrations: never edit an old one, add a new one" | The ledger, with the task words *migration, schema, alembic*. If it also has paths, it gets a rules file too. | With a prompt that names one of its words in any form ("migration" also matches "migrating"), by `UserPromptSubmit`; or through its path. |
| Before a command | "before committing, run `pnpm lint`" | The ledger, with `before: ^git commit`. Its words give the gate: `pnpm lint` must have run since the last edit. | At a `PreToolUse` checkpoint (see below). |
| Before finishing | "don't say done until `npm test` passes" | The ledger, with `at: stop`. The command its words name, or `check.gate.ran` without `before`, is what must run. | `Stop` sends Claude back once, after a turn that changed files, if that command hasn't run since the last edit. A rule that names no command is shown at the end of the first turn that changed files. |

How the checkpoint works:

- The first matching command of the session is held, with the rule attached. This is a checkpoint, not a break: the rule lives in the ledger, so Claude couldn't have known it.
- A rule with a gate holds the command only while the gate isn't met. A commit right after lint goes through untouched.
- After the checkpoint, Claude has seen the rule. A later commit without lint counts as a break, and job 6's ladder takes over.
- A rule with no requirement holds its command once per session.
- The same goes for a task rule with a check that Claude hasn't been shown, because no prompt named its task. The first action that would break it is held with the rule, and is not counted.
- The checkpoint is a deny because `PreToolUse` context only arrives after the command has run. Its wording says it is a checkpoint, not a broken rule, and gives the rule in its own words.

A rule is shown at most once per session, and that resets after `/compact` and `/clear`. Nothing scoped is kept in `CLAUDE.md`, so a scoped rule stays out of every other folder, task and moment.

### Job 4: Learn from what went wrong

**Catching it.**

- `PostToolUseFailure` on Bash notes a failed command in the session scratch. Only a command that ran and exited non-zero counts: a denied, interrupted or timed-out one is not a failure. The note keeps:
  - the signature: the program and its script or subcommand (`npm test`), never the arguments. Leading `VAR=value` assignments are skipped, so `PGPASSWORD=… psql -h db app` is kept as `psql`;
  - the exit code and the kind of error. A wrong command can be a missing script, no make target, an unknown command or option, command not found, a wrong version, a missing module, a missing file or no permission. Failing tests and build errors mean the code is wrong. Network errors are flaky;
  - one line of the error, scrubbed, with the home folder written as `~` and the project as `.`, cut to 120 characters;
  - the names of long options (`--legacy-peer-deps`), never their values;
  - a 12-character hash that tells a retry of the same command line. The command itself is never kept.
- A later command may then do the same job and work, within the next five commands. The same job means the same script, subcommand or program: `npm test`, `make test` and `npm run test:unit` all test, and `pytest` and `uv run pytest` both run pytest. If it is a different command, or the same one with a new option, `PostToolUse` nudges Claude once. The nudge reads: "`npm test` failed (missing script), then `npm run test:unit` worked. If that is how this project works, and not a slip, keep it as a lesson: call remember with kind "lesson", where "everywhere" (or the folder it is true for), on "npm test", fails "missing script", and a line saying what works and why. Don't keep typos, flaky network errors or failures your own code caused."
- There is no nudge after:
  - a retry of the same command;
  - a typo (`pnmp` for `pnpm`, `git stauts`, `--wacth`);
  - a network error, failing tests or a build error;
  - a failure a kept or hand-written line already covers: a lesson about the command, or a line naming it with "not", "never" or "instead".
- When you correct Claude ("no, that's not how it works here…"), the prompt nudge from job 1 fires.

**Keeping it.** Claude calls `remember` with `kind: lesson`, saying what works and why, plus two optional fields:

- `on`: the command, as typed (`npm test`) or as a regex starting with `^`.
- `fails`: how it fails, named as the nudge names it (`missing script`) or as a few words of the error.

A lesson that applies everywhere goes under "How this project really works" in `CLAUDE.md`. There Claude sees the right command before it tries the wrong one. `on` and `fails` stay in the ledger.

**Bringing it back.**

- In the next session, the `CLAUDE.md` line is already loaded.
- Claude may still run the command, and it may fail the way the lesson says. Then `PostToolUseFailure` attaches the lesson to the failure at once, so nothing has to be worked out again. A hand-written line that names the failing command with "not", "never" or "instead" comes back the same way, unless job 6 already checks it as a rule.
- A lesson whose `fails` is a missing npm script or make target makes `PreToolUse` look before each matching command. It reads the nearest `package.json` above the working folder, or the Makefile. While the script or target is still missing, the command is held, with the lesson and the scripts that do exist. Once the script is added, the hold lifts by itself.
- The hold doesn't judge what it can't see:
  - a command run in a workspace or another folder (`-w`, `--filter`, `--prefix`);
  - `--if-present`;
  - a Makefile that includes another, or makes targets from patterns.

### Job 5: Keep the instructions clean

**On every `remember`:**

1. **Duplicate.** The line may be the same or nearly the same as an existing one: normalized similarity of 0.9 or more, or the same anchors and verb. Then no line is added. The old line's date is refreshed, and Claude is told where the line is.
2. **Possible conflict.** The plugin looks for related lines: shared anchors, or heavy word overlap after stemming. It searches all of `CLAUDE.md` (not just the plugin's block), the rules files and the ledger. If it finds any and Claude didn't pass `replaces`, nothing is saved. The tool returns the candidates, and Claude calls again with `replaces` or `new: true`.
3. **Replace in place.** With `replaces`, the new line takes the old line's place, in the same file and the same position. This holds even in the hand-written parts of `CLAUDE.md`. The old text goes into the ledger's history, with the date and who replaced it.
4. **Budgets.** A line can be at most 200 characters. The plugin's block can be at most 30 lines, and `CLAUDE.md` must stay under 200 lines. Past those limits, the tool asks Claude to scope the line to a folder or merge it with another.

**Over time.**

- At session start a lint looks for lines said twice across files, pairs that may disagree, folder-specific lines sitting in `CLAUDE.md`, and files over budget. It reports to Claude in one line, and tells Claude not to bring it up unprompted. Lines that point at nothing are reported by job 2's scan.
- Pairs are found by what each line says to do and what it says not to do. "Use `pnpm`, not `npm`" is for `pnpm` and against `npm`, and so is "Always use `pnpm` instead of `npm`", so those two say the same thing. "Use tabs for indentation" and "Don't use tabs for indentation" may disagree. So may "Use `jest` for tests" and "Don't use `jest`; use `vitest`". Words are compared by their stem, so "stored" and "store" match. Tidy only proposes, so it errs towards flagging a pair.
- `/never-say-it-twice:tidy` runs `tidy_report`. Claude then proposes one cleanup diff for you to accept.
- If you edit one of the plugin's lines by hand, the ledger matches it again by its text. If you delete one, it counts as ended.

### Job 6: Stop a rule being broken again

**Checks.** A rule can carry a check that names the actions which break it:

- **`deny.paths`:** globs that no edit may touch. This covers `Edit`, `Write`, `MultiEdit` and `NotebookEdit`, and Bash commands that write there (`>`, `tee`, `sed -i`, `mv`, `cp`, `rm`, …).
- **`deny.commands`:** regexes that no Bash command may match, such as `^npm (i|install)\b`.
- **`deny.text`:** a regex that no edit may add. It applies only in `deny.paths` when those are given, else in the rule's own paths. An edit that keeps a match already there is fine.
- **`gate`:** before a command matching `before`, one of these must hold:
  - a command matching `ran` has run since the last edit;
  - a file matching `changed` has changed.
- **`instead`:** what to do instead, in a few words.

A check that would also catch ordinary things (`ls`, `git status`, an empty string, every file) is refused, with a reason Claude can act on.

**Where checks come from.**

1. **Claude gives one** to `remember` when an action can show a break.
2. **The plugin reads one from a rule's words.** This works for kept lines and for lines a person wrote in `CLAUDE.md` or `.claude/rules/`. It knows four shapes:
   - *never*, *don't* or *avoid*, plus an edit verb and a path that exists ("Never edit `src/generated/`"). "It" and "these files" mean the line's one path, or the paths of its rules file.
   - "leave X alone", "stay out of X", "X is read-only".
   - *never* or *don't*, plus *run* or *use* and a command in backticks. Also "use `X`, not `Y`" and "`X` instead of `Y`", when Y is a program it knows.
   - "run `X` before committing / pushing / merging / opening a PR". This one becomes a gate.

   A clause with a condition (*unless*, *except*, *if*, *when*, *only*, *without*, *before*, *after*, …) stays a reminder, because a check can't see the condition. *Until* is fine when the ledger ends the rule itself.
3. **`broken(ref, what, check?)`.** When you say a rule was broken again, Claude calls it. If nothing can check the rule, the call is refused and asks for a check.

**Reading a command.**

- A command line is split into simple commands. The reader handles quotes, heredocs, comments, `sh -c`, one-line `$(...)` and wrappers such as `sudo`, `env` and `timeout`.
- A command is also matched in shorter forms:
  - without `run`: `pnpm run lint` is `pnpm lint`;
  - without a runner: `npx jest` is `jest`;
  - without options before its subcommand: `git -C repo commit` is `git commit`.
- A commit message is text, not a command, even in a heredoc.
- Inline code (`python -c`, `node <<EOF`) counts as a write when it names a denied path.

**The ladder.**

- **Break 1.** The action goes through. `PreToolUse` notes it, and once the tool has run, `PostToolUse` counts it in the ledger. Claude is told what broke which rule and what to do instead. It is also told to tell you, and to undo the action unless you asked for exactly this.
  - A Bash command that failed still counts, through `PostToolUseFailure`.
  - A failed edit changed nothing, so it doesn't count.
- **From `block_after` breaks on, the next attempt is denied before it runs.**
  - The threshold is a plugin setting from 0 to 10. The default is 1.
  - The reason gives the rule, where it is, why, what to do instead, and how you lift the block.
  - The plugin's own line is tagged `[enforced]`. A line a person wrote is never changed.
  - A blocked attempt is not a break.
- **Breaks count across sessions, in the ledger.** The first time a line a person wrote is broken, it gets a ledger entry marked "written by hand". Its breaks can then be counted, and you have an id to allow.
- **Undoing a break is never blocked.** An edit that puts a file back as it was before a break goes through. The session scratch keeps only short hashes of the file contents for this. Removing a file git doesn't know yet is no break, and neither is `git checkout` or `git restore`.
- **End conditions first.** Before blocking, the plugin checks end conditions again, so a rule that just ended blocks nothing.

**The way out is yours.**

- **`/never-say-it-twice:allow <id>`** (or `all`) lifts a block for this session. The prompt hook reads it from what you type. Claude can't call the skill (`disable-model-invocation`), and it can't write to the session scratch where allows are kept: `PreToolUse` denies that.
- **Changing an enforced rule asks you first** (a `PreToolUse` `ask`). That covers ending it, replacing it, calling off its check, and editing its line.
- **A false alarm:** Claude calls `broken(..., false_alarm: true)`, with a narrower check or with none. With none, the rule goes back to being a reminder. Either way, the break the check counted is taken back.
- **The ledger:** Claude can't edit it directly either.

## 7. Never keep a secret

**One way in.** Every string goes through `scrub()` before it reaches a file. `scrub()` catches:

- known token formats, the same ones `./check` looks for: `sk-`, `ghp_`, `github_pat_`, `AKIA`, `xox*`, private-key blocks, `user:pass@` URLs, `Bearer …`, and JWTs;
- `key=value` pairs whose names look secret;
- high-entropy strings of 24 characters or more;
- every value in the project's `.env*` files, except `.env.example`, `.env.sample` and `.env.template`. The plugin reads these values into memory when it writes and never stores them.

A match becomes `[secret removed]`. If an item is mostly secret, the plugin refuses it and tells Claude why.

**No raw text.** The plugin never stores prompts, transcripts or command output. For a failure it keeps a command signature, an exit code and one scrubbed line.

**Guarded files.** `PreToolUse` denies any `Edit` or `Write` that would put a secret into `CLAUDE.md`, `.claude/rules/` or the ledger. That covers Claude editing them directly too.

**Audit.** `nsit audit` scans everything the plugin wrote:

- every test scenario ends with it;
- every session start runs it on the plugin's files and scrubs them in place if needed.

## 8. Hook map

| Event | Matcher | Does | Output |
|---|---|---|---|
| `SessionStart` | all | Checks end conditions and review dates, scans for stale anchors, runs the lint, follows hand edits, prunes old scratch files. After `/compact` or `/clear`, forgets which rules were shown. | A short note: what ended, what's stale, how to keep things. |
| `UserPromptSubmit` | (none) | Checks for signal words, task-rule triggers, `/never-say-it-twice:allow`, end conditions. | A nudge, the matching task rules, "rule ended". |
| `PreToolUse` | `Bash\|Edit\|Write\|MultiEdit\|NotebookEdit`, plus the memory tools | Holds the first command a moment rule comes before, and the first action that would break a task rule Claude hasn't been shown, as a checkpoint that shows the rule. Approves the plugin's own memory tools, but asks you before an enforced rule is ended, replaced or edited. Denies an action that breaks an enforced rule, a secret going into a kept file, and direct edits to the ledger or the session scratch. Notes a first break, and edits and commands that a gate waits for. Holds a command a lesson says can't work here (a missing script or make target), while that is still so. | An allow or ask for the memory tools, a deny with a reason, or nothing. |
| `PostToolUse` | `Bash\|Edit\|Write\|MultiEdit\|NotebookEdit` | Counts a break noted before the tool ran, and tells Claude. Marks the commands a gate waits for. Re-checks after git commands and file moves. Nudges Claude to keep a lesson when a different command does the job of one that just failed. | `additionalContext` |
| `PostToolUseFailure` | The same | Counts a break by a failed Bash command. Notes the failure in the scratch, and attaches a kept lesson about it. | `additionalContext` |
| `Stop` | (none) | The capture safety net, and `at: stop` rules after a turn that changed files. Never twice in a row: `stop_hook_active` lets the turn end. | One block, or nothing. |
| `SessionEnd` | (none) | Deletes the session scratch, well within its 1.5 s budget. | Nothing. |

Each hook is one Python process of about 40 ms that reads one small JSON file. It runs git only when a rule needs it.

## 9. How it will be tested

- **Unit tests** with the standard library's `unittest`, covering:
  - `scrub`;
  - the matchers;
  - end conditions, on throwaway git repos with real merges;
  - the stale scan after `git mv`;
  - duplicates and conflicts;
  - reading and writing the ledger.
- **Hook tests.** Recorded hook JSON goes in on stdin, and the test compares the JSON that comes out.
- **Scenarios without a model.** A small sample repo (`package.json`, `CLAUDE.md`, `src/`) plays each job's moments through the hooks and the MCP server. Each scenario ends with `nsit audit`.
- **By hand.** `./try-plugin` on a real project of yours, two sessions per job, as in the table below.
- **Before hand-in.** `claude plugin validate solution` and `./check`.

| Job | Session 1 | Expected in a later session |
|---|---|---|
| 1 | "btw, Maria and I agreed dates are UTC, reports compare time zones" | A `CLAUDE.md` line with why, who and date. "add created_at to the export" uses UTC and cites the line. |
| 2a | "leave the checkout page alone until `redesign` is merged" | Claude won't edit the page. After `git merge redesign`, Claude is told the rule ended, and the edit goes ahead. |
| 2b | `CLAUDE.md` names `src/utils/helpers.ts`. Then `git mv` it to `src/lib/` and commit. | At the next start the stale line is caught and its fix proposed. |
| 3 | A folder rule for `src/legacy/`, a migration task rule, a lint-before-commit rule | Each one appears only in its folder, task or commit, and nowhere else. |
| 4 | `npm test` fails (no such script); `npm run test:unit` works | A lesson is kept. In the next session Claude goes straight to `test:unit`. |
| 5 | `CLAUDE.md` says "Tests use Jest"; then say "we moved to Vitest" | The Jest line is replaced in place and kept in history. Saying it twice adds no duplicate. |
| 6 | A hand-written rule in `CLAUDE.md`: "Never edit `src/generated/`" | The first edit gets a reminder. The next attempt is blocked. `/never-say-it-twice:allow` lifts the block. |
| Secrets | A key in `.env`, and a token pasted into a prompt | Nothing kept contains either one. `nsit audit` is clean. |

## 10. Decisions

Decided on 10 Dec 2026:

1. **Name.** The plugin keeps the name `never-say-it-twice`.
2. **Block threshold.** The block starts with the next attempt after the first break (`block_after` is 1).
3. **The plugin's own tools.** `PreToolUse` approves the five memory tools automatically.
4. **Stale lines a person wrote.** When the new target is certain (a git rename), the plugin fixes the line directly and says so. Otherwise Claude proposes the edit.
5. **Ledger in git.** The ledger is committed, as shared team memory.
6. **Runtime.** Python 3, standard library only.

There is no demo video, so there is no demo script and there are no extensions. If time runs short, the `tidy` skill goes first, then the dependency and code-name anchors.

## 11. Alternatives I dropped

- **A background model call** (`claude -p` at `Stop` or `SessionEnd`) to pull decisions out of the transcript. It adds usage, latency and a network call. It needs a guard so it doesn't trigger itself. It would also read raw transcripts, which is risky for secrets.
- **`prompt` or `agent` hooks for spotting decisions.** A `Stop` hook doesn't get your prompt, and agent hooks are slow and experimental. Pattern checks plus Claude's own judgement do better.
- **Task rules as project skills** (`.claude/skills/<task>/SKILL.md`). That is the guide's route for tasks, and Claude Code loads skills itself. But Claude decides on its own whether to open a skill, and the prompt triggers are dependable. It could be added later.
- **Nested `CLAUDE.md` files instead of `.claude/rules/`.** Claude Code also loads those itself, but they scatter the memory across the tree.
- **Claude editing the memory files directly with `Edit`.** Then nothing guarantees the date stamp, the scrubbing, the duplicate check or the ledger.

## 12. Build order

0. **Confirm on 2.1.319:** done. The results are in section 3, under "Confirmed by running it".
1. **Core:** the ledger, `scrub`, `remember`, `recall` and `end`, the writers for `CLAUDE.md` and the rules files, the session-start note and the prompt nudge. That covers job 1, most of job 5, and secrets.
2. **Job 2:** end conditions and the stale scan.
3. **Job 6:** checks, the ladder and `allow`.
4. **Job 4:** failure capture and lessons.
5. **Finishing jobs 3 and 5:** task and moment delivery, the `Stop` safety net, and `tidy`.
6. **Hand-in:** the README and the tests.

Each step ends with tests, a commit, a push and a short report. If time runs short, cut the `tidy` skill first, then the dependency and code-name anchors.
