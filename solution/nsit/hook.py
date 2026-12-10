"""The hooks: one entry point for the events Claude Code sends the plugin.

Each hook reads one JSON object on stdin and prints at most one JSON object. A hook never
breaks the session: on any error it prints nothing and exits 0 (set NSIT_DEBUG=1 to see it).
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import audit, ends, gate, scratch, scrub, shell, stale, sync
from .ledger import Ledger, LedgerError
from .lock import project_lock
from .project import LEDGER_REL, RULES_REL, busy, find_root, git

MEMORY_TOOLS = "mcp__plugin_never-say-it-twice_memory__"
FILE_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
LEDGER_DENY = ("never-say-it-twice: the ledger is kept by the plugin and can't be changed directly. "
               "Use the memory tools instead: remember (with replaces to change a line), end, or recall to read it.")

Output = Optional[Dict[str, Any]]


def main(argv: List[str]) -> int:
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
        if not isinstance(data, dict):
            return 0
        event = argv[0] if argv else str(data.get("hook_event_name") or "")
        handler = HANDLERS.get(event)
        out = handler(data) if handler else None
    except Exception:  # noqa: BLE001 - the plugin must never break a session
        if os.environ.get("NSIT_DEBUG"):
            raise
        return 0
    if out:
        sys.stdout.write(json.dumps(out) + "\n")
    return 0


def _root(data: Dict[str, Any]) -> Path:
    if os.environ.get("CLAUDE_PROJECT_DIR"):
        return find_root()
    return find_root(str(data.get("cwd") or "") or None)


def _context(event: str, text: str, notice: str = "") -> Dict[str, Any]:
    out: Dict[str, Any] = {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}
    if notice:
        out["systemMessage"] = notice
    return out


def _head(root: Path) -> str:
    return (git(root, "rev-parse", "--verify", "--quiet", "HEAD") or "").strip()[:12]


def _watch(root: Path, ledger: Optional[Ledger], state: Dict[str, Any], end_rules: bool, scan: bool,
           thorough: bool = True) -> Tuple[List[str], List[str], bool]:
    """End the rules whose condition is met, and catch lines that name something gone.
    Returns (notes for Claude, notices for the user, whether the ledger changed).
    Nothing is touched while git is in the middle of a merge or rebase."""
    notes: List[str] = []
    notices: List[str] = []
    changed = False
    if busy(root):
        return notes, notices, changed
    if end_rules and ledger is not None and ends.pending(ledger):
        report = ends.check(root, ledger, thorough=thorough)
        notes.extend(report.notes())
        notices.extend([report.notice()] if report.notice() else [])
        changed = report.changed
    if scan:
        told = list(state.get("stale_told") or [])
        found = stale.check(root, ledger, told)
        notes.extend(found.notes())
        notices.extend([found.notice()] if found.notice() else [])
        state["stale_told"] = told + found.keys()
        changed = changed or found.changed
    return notes, notices, changed


def _notice(notices: List[str]) -> str:
    return ("never-say-it-twice: " + "; ".join(notices) + ".") if notices else ""


# ---------------------------------------------------------------- SessionStart

def session_start(data: Dict[str, Any]) -> Output:
    root = _root(data)
    sid = str(data.get("session_id") or "")
    scratch.prune()
    state = scratch.load(sid)
    if data.get("source") in ("clear", "compact"):
        state["shown"] = []
        state["stale_told"] = []
    state.setdefault("started", time.time())
    state["head"] = _head(root)

    notes: List[str] = []
    notices: List[str] = []
    ledger: Optional[Ledger] = None
    with project_lock(root):
        env = sorted(scrub.env_values(root))
        fixed = audit.fix(root, env)
        if fixed:
            where = ", ".join(f"{f.file}:{f.lineno}" for f in fixed[:5])
            notes.append(f"Removed a secret from lines the plugin keeps ({where}).")
            notices.append(f"removed a secret from {where}")
        edited: List[str] = []
        ended: List[str] = []
        try:
            ledger = Ledger(root)
            edited, ended = sync.follow_edits(root, ledger)
            if edited:
                notes.append("Followed hand edits to " + ", ".join(f"`{i}`" for i in edited) + ".")
                notices.append(f"followed {len(edited)} hand edit(s)")
            if ended:
                notes.append("Lines deleted by hand now count as ended: " + ", ".join(f"`{i}`" for i in ended) + ".")
                notices.append(f"{len(ended)} deleted line(s) now ended")
        except LedgerError as err:
            notes.append(str(err))
        more, shown, changed = _watch(root, ledger, state, end_rules=True, scan=True)
        if ledger is not None and (edited or ended or changed):
            ledger.save(env)
        notes.extend(more)
        notices.extend(shown)
    scratch.save(sid, state)
    by_hand = [f for f in audit.find(root, env) if not f.owned and f.kinds != ["a random-looking token"]]
    for finding in by_hand[:3]:
        notes.append(f"{finding.file}:{finding.lineno} may hold a secret ({', '.join(finding.kinds)}) and is "
                     "shared through git. Tell the user, and offer to remove it.")

    summary = _summary(root, ledger)
    if summary:
        notes.insert(0, summary)
    if not notes:
        return None
    return _context("SessionStart", "never-say-it-twice: " + " ".join(notes), _notice(notices))


def _summary(root: Path, ledger: Optional[Ledger]) -> str:
    if ledger is None:
        return ""
    active = ledger.active()
    if not active:
        return ""
    in_claude = sum(1 for e in active if str(e.get("home", "")).endswith("CLAUDE.md"))
    in_rules = sum(1 for e in active if str(e.get("home", "")).startswith(RULES_REL + "/"))
    elsewhere = len(active) - in_claude - in_rules
    parts = [f"{in_claude} in CLAUDE.md"] if in_claude else []
    if in_rules:
        parts.append(f"{in_rules} in .claude/rules (shown with their files)")
    if elsewhere:
        parts.append(f"{elsewhere} for tasks, commands or moments")
    return (f"This project keeps {len(active)} line(s) ({', '.join(parts)}). When one of them changes what you "
            "do, say so in one short line, so the user sees it at work.")


# ---------------------------------------------------------------- UserPromptSubmit

def user_prompt_submit(data: Dict[str, Any]) -> Output:
    prompt = str(data.get("prompt") or "")
    notes, notices = _end_rules_now(_root(data))
    nudge = ""
    if not prompt.lstrip().startswith("/"):
        found = gate.signals(prompt)
        if gate.fires(found):
            sid = str(data.get("session_id") or "")
            state = scratch.load(sid)
            state["last_signals"] = {"prompt_id": data.get("prompt_id"), "signals": found,
                                     "strong": gate.strong(found)}
            scratch.save(sid, state)
            nudge = gate.NUDGE
    if not notes and not nudge:
        return None
    text = " ".join(part for part in (("never-say-it-twice: " + " ".join(notes)) if notes else "", nudge) if part)
    return _context("UserPromptSubmit", text, _notice(notices))


def _end_rules_now(root: Path) -> Tuple[List[str], List[str]]:
    """The quick check on every prompt, only when a rule waits on a condition: no squash search."""
    try:
        if not ends.pending(Ledger(root)):
            return [], []
        with project_lock(root):
            ledger = Ledger(root)
            notes, notices, changed = _watch(root, ledger, {}, end_rules=True, scan=False, thorough=False)
            if changed:
                ledger.save(sorted(scrub.env_values(root)))
        return notes, notices
    except LedgerError:
        return [], []


# ---------------------------------------------------------------- PreToolUse

def _decision(decision: str, reason: str) -> Dict[str, Any]:
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": decision,
                                   "permissionDecisionReason": reason}}


def _in_project(root: Path, path: str, cwd: Optional[str]) -> Optional[str]:
    """A path as the project-relative POSIX path, or None if it is outside the project."""
    if not path:
        return None
    p = Path(os.path.expanduser(path))
    if not p.is_absolute():
        p = Path(cwd or root) / p
    for candidate in (Path(os.path.normpath(p)), Path(os.path.realpath(p))):
        try:
            return candidate.relative_to(root).as_posix()
        except ValueError:
            continue
    return None


def _guarded(rel: str) -> bool:
    """Files that are kept between sessions and shared: secrets must never go in."""
    return (rel == LEDGER_REL or rel.startswith(".claude/never-say-it-twice/")
            or rel.startswith(RULES_REL + "/") or Path(rel).name == "CLAUDE.md")


def _new_text(tool: str, tin: Dict[str, Any]) -> str:
    if tool == "Write":
        return str(tin.get("content") or "")
    if tool == "Edit":
        return str(tin.get("new_string") or "")
    if tool == "MultiEdit":
        return "\n".join(str(e.get("new_string") or "") for e in tin.get("edits") or [] if isinstance(e, dict))
    if tool == "NotebookEdit":
        return str(tin.get("new_source") or "")
    return ""


def _secret_deny(root: Path, text: str, where: str) -> Output:
    _, kinds = scrub.scrub(text, scrub.env_values(root))
    if not kinds:
        return None
    return _decision("deny", f"never-say-it-twice: that would put {', '.join(kinds)} into {where}, which is kept "
                             "between sessions and shared through git. Keep the rule without the value "
                             "(say where the value lives instead, e.g. 'the key in .env').")


def pre_tool_use(data: Dict[str, Any]) -> Output:
    tool = str(data.get("tool_name") or "")
    if tool.startswith(MEMORY_TOOLS):
        return _decision("allow", "never-say-it-twice: its own memory tool")
    tin = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    root = _root(data)
    cwd = str(data.get("cwd") or "") or None
    if tool in FILE_TOOLS:
        rel = _in_project(root, str(tin.get("file_path") or tin.get("notebook_path") or ""), cwd)
        if rel is None:
            return None
        if rel == LEDGER_REL:
            return _decision("deny", LEDGER_DENY)
        if _guarded(rel):
            return _secret_deny(root, _new_text(tool, tin), rel)
        return None
    if tool == "Bash":
        command = str(tin.get("command") or "")
        paths, opaque = shell.written_paths(command, cwd or str(root))
        rels = [r for r in (_in_project(root, p, cwd) for p in paths) if r]
        if LEDGER_REL in rels or (opaque and "never-say-it-twice/ledger.json" in command):
            return _decision("deny", LEDGER_DENY)
        guarded = [r for r in rels if _guarded(r)]
        if guarded or (opaque and ("CLAUDE.md" in command or RULES_REL in command)):
            return _secret_deny(root, command, guarded[0] if guarded else "an instruction file")
    return None


# ---------------------------------------------------------------- PostToolUse

_MOVES = re.compile(r"(?:^|[\s;&|(])(?:git\s+(?:mv|rm)|mv|rm|rmdir|unlink)\s")
_FETCHES = re.compile(r"\bgit\s+(?:fetch|pull)\b")


def post_tool_use(data: Dict[str, Any]) -> Output:
    """After a Bash command: when HEAD moved (a merge, pull, checkout, rebase, reset, commit) or the
    command fetched, check end conditions; when HEAD moved or files were moved or deleted, look for
    lines that name something gone."""
    if str(data.get("tool_name") or "") != "Bash":
        return None
    tin = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    command = str(tin.get("command") or "")
    root = _root(data)
    sid = str(data.get("session_id") or "")
    state = scratch.load(sid)
    head = _head(root)
    head_moved = "head" in state and head != state["head"]
    files_moved = bool(_MOVES.search(command))
    fetched = bool(_FETCHES.search(command))
    if not (head_moved or files_moved or fetched):
        if "head" not in state:
            state["head"] = head
            scratch.save(sid, state)
        return None
    state["head"] = head
    with project_lock(root):
        try:
            ledger: Optional[Ledger] = Ledger(root)
        except LedgerError:
            ledger = None
        notes, notices, changed = _watch(root, ledger, state, end_rules=head_moved or fetched,
                                         scan=head_moved or files_moved)
        if changed and ledger is not None:
            ledger.save(sorted(scrub.env_values(root)))
    scratch.save(sid, state)
    if not notes:
        return None
    return _context("PostToolUse", "never-say-it-twice: " + " ".join(notes), _notice(notices))


# ---------------------------------------------------------------- SessionEnd

def session_end(data: Dict[str, Any]) -> Output:
    sid = str(data.get("session_id") or "")
    state = scratch.load(sid)
    root = _root(data)
    if audit.changed_since(root, state.get("started")):
        with project_lock(root):
            audit.fix(root)
    scratch.delete(sid)
    return None


HANDLERS: Dict[str, Callable[[Dict[str, Any]], Output]] = {
    "SessionStart": session_start,
    "UserPromptSubmit": user_prompt_submit,
    "PreToolUse": pre_tool_use,
    "PostToolUse": post_tool_use,
    "SessionEnd": session_end,
}
