---
name: memory
description: Show what never-say-it-twice keeps for this project (decisions, rules and lessons) and where each line lives. Use when the user asks what is remembered, kept, agreed or enforced here, or why a rule exists.
allowed-tools: Bash(nsit status:*), mcp__plugin_never-say-it-twice_memory__recall
---

Show the user what this project keeps.

1. Run `nsit status` and show its output as it is. If `nsit` is not found, call the `recall` memory tool with no query instead.
2. If the user asked something more ($ARGUMENTS), answer it with the `recall` memory tool: pass their words as `query`, and `include_ended: true` when they ask about history or why something changed.
3. Change nothing here. A line changes with `remember` and `replaces`, and ends with `end`, only when the user asks.
