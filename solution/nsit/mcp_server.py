"""The `memory` MCP server: Claude's tools for keeping, finding and ending what was agreed.

A small JSON-RPC 2.0 server over stdio (one JSON message per line), standard library only.
It makes no network calls. Each tool call works on the project in CLAUDE_PROJECT_DIR.
"""

from __future__ import annotations

import json
import sys
from typing import Any, Callable, Dict, Optional

from . import __version__, memory, scrub, tidy
from .project import find_root

INSTRUCTIONS = """\
never-say-it-twice keeps this project's memory: what was agreed, why, who said it, where it applies and when it ends. \
It files each line where Claude Code shows it: CLAUDE.md for the whole project, .claude/rules for some files only.

Keep something with `remember` as soon as the user, or a teammate they quote, decides or agrees something, says how \
things are done here, corrects you, sets a constraint for a while ("until ...", "for now"), or approves an approach \
that matters beyond this task, even when it is said in passing. Then carry on with the request. Keep a lesson when a \
command fails and another way works. Don't keep what only matters to this task, what the code or git already \
records, or any secret value.

Use the user's words in one short line. Give why only if a reason was given; never invent one. Say where it applies. \
If `remember` lists related lines, call it again with `replaces` (the new line changes one of them) or `new: true`. \
Use `recall` to answer "why do we ...?" and before going against something agreed. Use `end` when a rule no longer \
holds. Use these tools rather than editing the plugin's lines yourself: they stamp, scrub and file each line.

When a rule can be broken by an action (editing some files, running a command, adding some text, skipping a step \
before a commit), give `remember` a check. Rules that keep getting broken are then blocked instead of reminded. When \
the user says a rule was broken again, call `broken`. A block is only lifted by the user, never by you.

When a command fails and a different one works, and that is how this project works (not a typo, a flaky network \
or a bug in your own code), keep a lesson: `remember` with kind "lesson", where "everywhere" (or its folder), `on` \
(the command that failed) and `fails` (how it failed, as the plugin's note names it). It goes into CLAUDE.md, and \
`on` brings it back the moment that command fails again, so it needs no where.before.

When a kept line changes what you do, say so in one short line, so the user sees it at work."""

_WHERE = {
    "type": "object",
    "description": ("Where it applies. Use everywhere: true for the whole project; paths for some files or folders "
                    "(globs from the project root, like src/legacy/** or **/*.sql); tasks for words that mark a "
                    "kind of task (like migration, schema), shown with a prompt that names one; before for regexes "
                    "of Bash commands it comes before (like ^git commit), shown by holding the first matching "
                    "command once; at: \"stop\" for before you finish a turn that changed files."),
    "properties": {
        "everywhere": {"type": "boolean"},
        "paths": {"type": "array", "items": {"type": "string"}},
        "tasks": {"type": "array", "items": {"type": "string"}},
        "before": {"type": "array", "items": {"type": "string"}},
        "at": {"type": "string", "enum": ["stop"]},
    },
}

_CHECK = {
    "type": "object",
    "description": ("How to spot an action that breaks the rule, when one can: its first break gets a reminder, and "
                    "the next attempt is blocked. deny.paths: globs no edit may touch (like src/generated/**). "
                    "deny.commands: regexes no Bash command may match (like ^npm (i|install)\\b). deny.text: a regex "
                    "no edit may add (like console\\.log\\(), only in deny.paths if given, else in where.paths. "
                    "gate: before a command matching before (like ^git commit\\b), a command matching ran must have "
                    "run since the last edit, or a file matching changed must have changed; with where.at stop, "
                    "leave before out (like {\"gate\": {\"ran\": \"pytest\"}}). instead: what to do "
                    "instead, in a few words. Leave it out when no action shows a break (wording, naming, design)."),
    "properties": {
        "deny": {"type": "object", "properties": {
            "paths": {"type": "array", "items": {"type": "string"}},
            "commands": {"type": "array", "items": {"type": "string"}},
            "text": {"type": "string"}}},
        "gate": {"type": "object", "properties": {
            "before": {"type": "string"}, "ran": {"type": "string"}, "changed": {"type": "string"}}},
        "instead": {"type": "string"},
    },
}

_UNTIL = {
    "type": "object",
    "description": ("When it stops applying, only if the user said so. merged: a branch name or \"#12\" "
                    "(into: the branch it merges into, if not the default one). date: YYYY-MM-DD (turn \"until "
                    "Friday\" into the date; it ends the day after). exists / gone: a path or glob, \"path: text\" for "
                    "text in one file, or a word in the code. "
                    "manual: the condition in words, for \"for now\" or \"until the client signs off\"; the user "
                    "is asked about it on a review date."),
    "properties": {
        "merged": {"type": "string"},
        "into": {"type": "string"},
        "date": {"type": "string"},
        "exists": {"type": "string"},
        "gone": {"type": "string"},
        "manual": {"type": "string"},
        "review": {"type": "string"},
    },
}

TOOLS = [
    {
        "name": "remember",
        "description": (
            "Keep a decision, rule, preference, correction or lesson for this project, so no one has to say it "
            "again. Call it as soon as one is said, even in passing, then carry on. The plugin stamps who and "
            "when, removes secrets, refuses duplicates, and files the line: CLAUDE.md for everywhere, "
            ".claude/rules for paths, its ledger for tasks, commands and moments. If it answers with related "
            "lines, call again with replaces or new: true."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string",
                         "description": "One short line in the user's words, as an instruction, like "
                                        "\"Store and compare dates in UTC\". No secret values."},
                "why": {"type": "string",
                        "description": "The reason given, in a few words, like \"reports compare data across "
                                       "time zones\". Empty if none was given: never invent one."},
                "kind": {"type": "string", "enum": ["decision", "rule", "lesson"],
                         "description": "decision: something agreed. rule: how things must be done. lesson: "
                                        "how the project really works, learned from something that went wrong."},
                "said_by": {"type": "string",
                            "description": "Who said or agreed it, when it is not the user at the keyboard, like "
                                           "\"Maria\". Empty for the user."},
                "where": _WHERE,
                "until": _UNTIL,
                "check": _CHECK,
                "on": {"type": "string",
                       "description": "Lessons only: the command the lesson is about, as typed (like `npm test`), "
                                      "or a regex starting with ^. When it fails again, the lesson comes back at "
                                      "once."},
                "fails": {"type": "string",
                          "description": "Lessons only, with on: how that command fails, as the plugin's note names "
                                         "it (like `missing script`) or a few words of the error. With a missing "
                                         "script or make target, the command is held before it runs while that is "
                                         "still so."},
                "replaces": {"type": "string",
                             "description": "The id, FILE:LINE or text of the line this one changes or replaces."},
                "new": {"type": "boolean",
                        "description": "true when remember listed related lines and this one is separate."},
                "confirm_scope": {"type": "boolean",
                                  "description": "true when remember asked about the scope and the line really "
                                                 "applies everywhere."},
            },
            "required": ["text", "kind", "where"],
        },
    },
    {
        "name": "recall",
        "description": (
            "Look up what this project keeps: each line with why, who said it and when, where it applies, and "
            "when it ends. Use it to answer \"why do we ...?\", to check before going against something agreed, "
            "and (include_ended) to see lines that ended or were replaced."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Words to look for. Empty lists the latest lines."},
                "path": {"type": "string", "description": "A file path: only lines that apply to it."},
                "include_ended": {"type": "boolean", "description": "Also show ended and replaced lines."},
            },
        },
    },
    {
        "name": "end",
        "description": (
            "End a kept rule when the user says it no longer holds, or it is done. It takes the line out of its "
            "file and keeps it, with the reason, in the ledger's history. Works on lines a person wrote in "
            "CLAUDE.md too."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "The line's id, FILE:LINE, or its text."},
                "reason": {"type": "string", "description": "Why it ends, in one line."},
            },
            "required": ["ref", "reason"],
        },
    },
    {
        "name": "broken",
        "description": (
            "Record that a kept rule was broken, when the user says so (\"you did it again\") or you see it. "
            "Breaks count across sessions; after the first, the next attempt is blocked before it runs, so give "
            "a check if the rule has none. Works on lines a person wrote in CLAUDE.md too. With false_alarm: "
            "true, report that a check stopped or flagged something that doesn't break the rule, with a narrower "
            "check if one fits."),
        "inputSchema": {
            "type": "object",
            "properties": {
                "ref": {"type": "string", "description": "The rule's id, FILE:LINE, or its text."},
                "what": {"type": "string",
                         "description": "What was done, in a few words, like \"edited src/generated/api.ts\". "
                                        "No secret values."},
                "check": _CHECK,
                "false_alarm": {"type": "boolean",
                                "description": "true when the check fired on something that doesn't break it."},
            },
            "required": ["ref", "what"],
        },
    },
    {
        "name": "tidy_report",
        "description": (
            "What could be cleaner in the project's instructions: lines said twice, pairs that may disagree, "
            "lines in CLAUDE.md that name one folder, lines that point at nothing, files over budget. Changes "
            "nothing. Use it for /never-say-it-twice:tidy, or when the user asks to clean up the instructions."),
        "inputSchema": {"type": "object", "properties": {}},
    },
]

_CALLS: Dict[str, Callable[..., memory.Outcome]] = {
    "remember": memory.remember,
    "recall": memory.recall,
    "end": memory.end,
    "broken": memory.broken,
    "tidy_report": tidy.tidy_report,
}


def call_tool(name: str, arguments: Any) -> Dict[str, Any]:
    func = _CALLS.get(name)
    if func is None:
        return {"content": [{"type": "text", "text": f"Unknown tool {name!r}."}], "isError": True}
    try:
        outcome = func(find_root(), arguments if isinstance(arguments, dict) else {})
    except Exception as exc:  # noqa: BLE001 - report it to Claude instead of dropping the connection
        text = scrub.scrub(f"never-say-it-twice hit an error: {exc.__class__.__name__}: {exc}")[0]
        return {"content": [{"type": "text", "text": text}], "isError": True}
    return {"content": [{"type": "text", "text": outcome.text}], "isError": not outcome.ok}


def handle(message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The reply to one JSON-RPC message, or None for a notification."""
    method = message.get("method")
    msg_id = message.get("id")
    params = message.get("params") if isinstance(message.get("params"), dict) else {}
    if msg_id is None:
        return None  # notifications (initialized, cancelled, ...) need no reply
    if method == "initialize":
        result: Dict[str, Any] = {
            "protocolVersion": params.get("protocolVersion") or "2025-06-18",
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "never-say-it-twice", "version": __version__},
            "instructions": INSTRUCTIONS,
        }
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        result = call_tool(str(params.get("name") or ""), params.get("arguments"))
    elif method == "ping":
        result = {}
    else:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def main() -> int:
    for raw in sys.stdin.buffer:
        line = raw.decode("utf-8", errors="replace").strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            reply: Optional[Dict[str, Any]] = {"jsonrpc": "2.0", "id": None,
                                                "error": {"code": -32700, "message": "Parse error"}}
        else:
            reply = handle(message) if isinstance(message, dict) else {
                "jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}}
        if reply is not None:
            sys.stdout.write(json.dumps(reply) + "\n")
            sys.stdout.flush()
    return 0
