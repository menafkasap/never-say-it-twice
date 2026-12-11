---
name: tidy
description: Clean up the project's instruction files (CLAUDE.md, .claude/rules and the rules never-say-it-twice keeps) - lines said twice, lines that may disagree, folder lines in CLAUDE.md, lines that point at nothing. Use when the user asks to tidy or clean up their instructions or kept rules.
---

1. Call the memory tool `tidy_report`. It changes nothing.
2. If it finds nothing, say so in one line and stop.
3. Otherwise propose one cleanup that covers every item, as a short before/after diff with FILE:LINE, and ask the user to agree. Don't change anything before they do. Leave out any item they say to keep.
4. Once they agree, make it:
   - A line the plugin keeps (the report gives its id): `remember` with `replaces` set to its id to merge, reword or rescope it (rescope with `where.paths`), or `end` with a reason to drop it.
   - A line written by hand: edit the file directly.
5. Say in one line what changed.
