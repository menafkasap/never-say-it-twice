"""The hooks: one entry point for the events Claude Code sends the plugin.

Each hook reads one JSON object on stdin and prints at most one JSON object. A hook never
breaks the session: on any error it prints nothing and exits 0 (set NSIT_DEBUG=1 to see it).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import (audit, checks, ends, failures, gate, instructions, memory, moments, scratch, scrub, shell, stale, sync,
               textsim, tidy)
from .ledger import Entry, Ledger, LedgerError
from .lock import project_lock
from .project import LEDGER_REL, RULES_REL, busy, data_dir, find_root, git, project_path

MEMORY_TOOLS = "mcp__plugin_never-say-it-twice_memory__"
FILE_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
LEDGER_DENY = ("never-say-it-twice: the ledger is kept by the plugin and can't be changed directly. "
               "Use the memory tools instead: remember (with replaces to change a line), end, or recall to read it.")
DATA_DENY = ("never-say-it-twice: that folder holds the plugin's notes for this session, such as blocks the user "
             "lifted. It can't be changed directly.")
ALLOW_COMMAND = "/never-say-it-twice:allow"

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

    lint = tidy.lint(root, ledger) if ledger is not None else ""
    if lint:
        notes.append(lint)
    summary = _summary(root, ledger)
    if summary:
        notes.insert(0, summary)
    if not notes:
        return None
    return _context("SessionStart", "never-say-it-twice: " + " ".join(notes), _notice(notices))


def _summary(root: Path, ledger: Optional[Ledger]) -> str:
    if ledger is None:
        return ""
    active = [e for e in ledger.active() if e.get("source") != checks.HAND]
    hand = [e for e in ledger.active() if e.get("source") == checks.HAND]
    if not active and not hand:
        return ""
    in_claude = sum(1 for e in active if str(e.get("home", "")).endswith("CLAUDE.md"))
    in_rules = sum(1 for e in active if str(e.get("home", "")).startswith(RULES_REL + "/"))
    elsewhere = len(active) - in_claude - in_rules
    parts = [f"{in_claude} in CLAUDE.md"] if in_claude else []
    if in_rules:
        parts.append(f"{in_rules} in .claude/rules (shown with their files)")
    if elsewhere:
        parts.append(f"{elsewhere} for tasks, commands or moments, shown when theirs comes")
    after = max(1, checks.block_after())
    enforced = [str(e.get("id")) for e in active + hand if len(e.get("breaks") or []) >= after]
    blocks = (f" {len(enforced)} rule(s) are enforced, because they were broken before "
              f"({', '.join(f'`{i}`' for i in enforced[:5])}): an action that breaks one is blocked, and only the "
              "user can lift that." if enforced else "")
    kept = (f"This project keeps {len(active)} line(s) ({', '.join(parts)}). When one of them changes what you do, "
            "say so in one short line, so the user sees it at work." if active else "")
    return (kept + blocks).strip()


# ---------------------------------------------------------------- UserPromptSubmit

def user_prompt_submit(data: Dict[str, Any]) -> Output:
    prompt = str(data.get("prompt") or "")
    allow = re.match(r"\s*" + re.escape(ALLOW_COMMAND) + r"(?![\w-])(.*)", prompt, re.S)
    if allow:
        return _allow(data, allow.group(1))
    root = _root(data)
    notes, notices = _end_rules_now(root)
    nudge = ""
    if not prompt.lstrip().startswith("/"):
        sid = str(data.get("session_id") or "")
        found = gate.signals(prompt)
        tasks = _task_rules(root, prompt, sid)
        if tasks:
            notes.append(tasks)
        if gate.fires(found):
            with project_lock(root):
                state = scratch.load(sid)
                state["last_signals"] = {"prompt_id": data.get("prompt_id"), "signals": found,
                                         "strong": gate.strong(found)}
                scratch.save(sid, state)
            nudge = gate.NUDGE
    if not notes and not nudge:
        return None
    text = " ".join(part for part in (("never-say-it-twice: " + " ".join(notes)) if notes else "", nudge) if part)
    return _context("UserPromptSubmit", text, _notice(notices))


def _task_rules(root: Path, prompt: str, sid: str) -> str:
    """Job 3: the task rules this prompt names, once per session."""
    try:
        ledger = Ledger(root)
    except LedgerError:
        return ""
    if not moments.task_entries(ledger):
        return ""
    with project_lock(root):
        state = scratch.load(sid)
        note, keys = moments.for_task(ledger, prompt, state)
        if keys:
            moments.mark_shown(state, keys)
            scratch.save(sid, state)
    return note


def _allow(data: Dict[str, Any], args: str) -> Output:
    """The user typed /never-say-it-twice:allow: lift a block for this session. Only a prompt the user
    typed gets here; Claude has no way to send one."""
    root = _root(data)
    try:
        ledger = Ledger(root)
    except LedgerError as err:
        return _context("UserPromptSubmit", f"never-say-it-twice: {err}")
    rules = checks.collect(root, ledger)
    after = checks.block_after()
    enforced = [r for r in rules if r.blocked(after)]
    listing = "; ".join(f"`{r.key}`: {r.text}" for r in enforced) or "none right now"
    words = " ".join(args.replace(",", " ").split()).strip("`'\" ")
    if not words:
        return _context("UserPromptSubmit", f"never-say-it-twice: the user typed {ALLOW_COMMAND} without naming a "
                                            f"rule. Enforced rules: {listing}. Tell them to type {ALLOW_COMMAND} "
                                            "<id> to lift one for this session.")
    if words.lower() in ("all", "*", "everything"):
        keys, named = ["*"], "every enforced rule"
    else:
        keys = [w.strip("`") for w in words.split() if any(r.key == w.strip("`") for r in rules)]
        if not keys or len(keys) != len(words.split()):
            target = memory._resolve(root, ledger, words)
            entry = target.entry if target is not None else None
            if entry is None and target is not None and target.line is not None:
                entry = next((r.entry for r in rules if r.file == target.line.file
                              and textsim.normalize(r.text) == textsim.normalize(target.line.text)), None)
            keys = [str(entry.get("id"))] if entry is not None else []
        if not keys:
            return _context("UserPromptSubmit", f"never-say-it-twice: the user typed {ALLOW_COMMAND} {words}, but no "
                                                f"kept rule matches it. Enforced rules: {listing}. Tell the user.")
        named = ", ".join(f"`{k}`" for k in keys)
    sid = str(data.get("session_id") or "")
    with project_lock(root):
        state = scratch.load(sid)
        state["allowed"] = sorted(set(state.get("allowed") or []) | set(keys))
        scratch.save(sid, state)
    return _context("UserPromptSubmit",
                    f"never-say-it-twice: the user typed {ALLOW_COMMAND}, so {named} is allowed for the rest of "
                    "this session. The rule still stands and still applies; only its block is lifted. Tell the user "
                    "in one line, then go on with what was blocked if they asked for it.",
                    f"never-say-it-twice: {named} is allowed for this session.")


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


def _in_data(path: str, cwd: Optional[str]) -> bool:
    """Is the path in the plugin's own data folder (the session notes)?"""
    if not path:
        return False
    if "CLAUDE_PLUGIN_DATA" in path:
        return True
    p = os.path.expanduser(path)
    if not os.path.isabs(p):
        p = os.path.join(cwd or os.getcwd(), p)
    folder = os.path.realpath(str(data_dir()))
    real = os.path.realpath(p)
    return real == folder or real.startswith(folder + os.sep)


def pre_tool_use(data: Dict[str, Any]) -> Output:
    tool = str(data.get("tool_name") or "")
    tin = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    root = _root(data)
    if tool.startswith(MEMORY_TOOLS):
        _memory_used(data, root)
        return _memory_tool(root, tool[len(MEMORY_TOOLS):], tin)
    cwd = str(data.get("cwd") or "") or None
    if tool in FILE_TOOLS:
        path = str(tin.get("file_path") or tin.get("notebook_path") or "")
        if _in_data(path, cwd):
            return _decision("deny", DATA_DENY)
        rel = project_path(root, path, cwd)
        if rel is None:
            return None
        if rel == LEDGER_REL:
            return _decision("deny", LEDGER_DENY)
        if _guarded(rel):
            out = _secret_deny(root, _new_text(tool, tin), rel) or _touches_enforced(root, rel, tool, tin)
            if out:
                return out
        return _enforce(data, root, tool, tin, cwd)
    if tool == "Bash":
        command = str(tin.get("command") or "")
        paths, opaque = shell.written_paths(command, cwd or str(root))
        if any(_in_data(p, cwd) for p in paths):
            return _decision("deny", DATA_DENY)
        rels = [r for r in (project_path(root, p, cwd) for p in paths) if r]
        if LEDGER_REL in rels or (opaque and "never-say-it-twice/ledger.json" in command):
            return _decision("deny", LEDGER_DENY)
        guarded = [r for r in rels if _guarded(r)]
        if guarded or (opaque and ("CLAUDE.md" in command or RULES_REL in command)):
            out = _secret_deny(root, command, guarded[0] if guarded else "an instruction file")
            out = out or next((o for o in (_touches_enforced(root, r, tool, tin) for r in guarded) if o), None)
            if out:
                return out
        return _hold(root, command, cwd) or _enforce(data, root, tool, tin, cwd)
    return None


def _hold(root: Path, command: str, cwd: Optional[str]) -> Output:
    """Job 4: hold a command a kept lesson says can't work here, while the project still shows that."""
    try:
        lessons = failures.holding(Ledger(root))
    except LedgerError:
        return None
    if not lessons:
        return None
    here = Path(cwd) if cwd else root
    for words in shell.commands(command):
        for entry in lessons:
            why = failures.cannot_work(root, here, words, entry)
            if why:
                line = instructions.locate(root, entry)
                at = f"{line.file}:{line.lineno}" if line is not None else "the ledger"
                return _decision("deny", f"never-say-it-twice held this: `{shell.signature(words)}` can't work here: "
                                         f"{why}. The lesson `{entry.get('id')}` ({instructions.attribution(entry)}, "
                                         f"{at}) says: \"{str(entry.get('text')).rstrip('.')}.\" Do what it says "
                                         "instead. The hold lifts by itself once that changes.")
    return None


# ---------------------------------------------------------------- the ladder: remind, then block

def _call_key(data: Dict[str, Any]) -> str:
    """The same short key for a tool call in PreToolUse and PostToolUse: from its tool_use_id, else
    from the call itself."""
    blob = str(data.get("tool_use_id") or "") or json.dumps([data.get("tool_name"), data.get("tool_input")],
                                                            sort_keys=True, default=str)
    return "c" + hashlib.sha1(blob.encode("utf-8")).hexdigest()[:12]


def _enforce(data: Dict[str, Any], root: Path, tool: str, tin: Dict[str, Any], cwd: Optional[str]) -> Output:
    """Deny an action that breaks an enforced rule. A first break goes through: it is noted here and
    counted once the tool has run, when Claude is told."""
    try:
        ledger = Ledger(root)
    except LedgerError:
        return None
    rules = checks.collect(root, ledger)
    before = moments.before_entries(ledger)
    timed = moments.needs_edit_times(rules, ledger)
    if not rules and not before and not timed:
        return None
    sid = str(data.get("session_id") or "")
    state = scratch.load(sid)
    action = checks.action_of(root, tool, tin, cwd)
    action.restores = checks.restores(root, action, tin, state.get("undo") or {})
    allowed = set(state.get("allowed") or [])
    hits = [h for h in checks.violations(root, rules, action, state)
            if h.rule.key not in allowed and "*" not in allowed]
    after = checks.block_after()
    blocking = [h for h in hits if h.rule.blocked(after)]
    notes: List[str] = []
    if any((h.rule.entry or {}).get("until") for h in blocking):
        ended, notes = _end_rules_before_blocking(root)
        blocking = [h for h in blocking if h.rule.key not in ended]
        hits = [h for h in hits if h.rule.key not in ended]
    if blocking:
        _give_ids(root, blocking)
        _mark_shown(root, sid, [h.rule.key for h in blocking])
        return _decision("deny", checks.deny_reason(root, blocking))
    held = moments.held(root, before, rules, action, state)
    held_keys = {str(e.get("id")) for e, _, _ in held}
    unseen = [h for h in moments.unseen_hits(hits, state) if h.rule.key not in held_keys]
    if unseen or held:  # job 3: a rule Claude hasn't seen is shown at its moment, not counted as broken
        _mark_shown(root, sid, [h.rule.key for h in unseen] + [str(e.get("id")) for e, _, _ in held])
        return _decision("deny", moments.checkpoint_reason(held, unseen))
    ran = checks.gates_ran(rules, action)
    edited = action.changes_files and timed
    if hits or ran or edited:
        with project_lock(root):
            state = scratch.load(sid)
            if edited:
                state["edited"] = time.time()
                state["edited_in"] = str(data.get("prompt_id") or "")
            if hits or ran:
                pending = {k: v for k, v in (state.get("pending") or {}).items()
                           if isinstance(v, dict) and time.time() - float(v.get("at") or 0) < 3600}
                touched = [rel for rel, _, _ in action.edits] + [rel for rel, how in action.writes if how != "restore"]
                pending[_call_key(data)] = {"at": time.time(), "ran": ran,
                                            "breaks": [[h.rule.key, h.rule.text, h.what] for h in hits],
                                            "before": {rel: checks.file_fingerprint(root, rel)
                                                       for rel in touched} if hits else {}}
                state["pending"] = pending
            scratch.save(sid, state)
    if notes:
        return _context("PreToolUse", "never-say-it-twice: " + " ".join(notes))
    return None


def _mark_shown(root: Path, sid: str, keys: List[str]) -> None:
    with project_lock(root):
        state = scratch.load(sid)
        moments.mark_shown(state, keys)
        scratch.save(sid, state)


def _end_rules_before_blocking(root: Path) -> Tuple[List[str], List[str]]:
    """Before blocking, check end conditions again: a rule that just ended blocks nothing.
    Returns (ids that ended, notes for Claude)."""
    with project_lock(root):
        try:
            ledger = Ledger(root)
        except LedgerError:
            return [], []
        report = ends.check(root, ledger, thorough=True)
        if report.changed:
            ledger.save(sorted(scrub.env_values(root)))
    return [str(entry.get("id")) for entry, _, _ in report.ended], report.notes()


def _give_ids(root: Path, hits: List[checks.Hit]) -> None:
    """A line a person wrote can be blocked before its first break (block_after 0): give it a ledger
    entry, so the user has an id to allow."""
    if not any(h.rule.entry is None for h in hits):
        return
    with project_lock(root):
        ledger = Ledger(root)
        for hit in hits:
            if hit.rule.entry is None:
                line = checks.line_of(root, hit.rule)
                if line is not None:
                    hit.rule.entry = checks.adopt(root, ledger, line, hit.rule.key)
                    hit.rule.key = str(hit.rule.entry["id"])
        ledger.save(sorted(scrub.env_values(root)))


def _settle(data: Dict[str, Any], ok: bool) -> Tuple[List[str], List[str]]:
    """After a tool call: count the breaks noted before it ran, and mark the commands gates wait for."""
    sid = str(data.get("session_id") or "")
    state = scratch.load(sid)
    if _call_key(data) not in (state.get("pending") or {}):
        return [], []
    root = _root(data)
    notes: List[str] = []
    notices: List[str] = []
    with project_lock(root):
        state = scratch.load(sid)
        item = (state.get("pending") or {}).pop(_call_key(data), None) or {}
        if ok:
            ran = state.setdefault("ran", {})
            for key in item.get("ran") or []:
                ran[key] = time.time()
        breaks = item.get("breaks") or []
        counted = bool(breaks) and (ok or str(data.get("tool_name")) == "Bash")  # a failed edit changed nothing
        if counted:  # remember how the files were, so putting them back is allowed
            undo = state.setdefault("undo", {})
            for rel, before in (item.get("before") or {}).items():
                if before:
                    undo[rel] = ([f for f in undo.get(rel, []) if f != before] + [before])[-5:]
        scratch.save(sid, state)
        if not counted:
            return notes, notices
        try:
            ledger = Ledger(root)
        except LedgerError:
            return notes, notices
        rules = checks.collect(root, ledger)
        for key, text, what in breaks:
            rule = next((r for r in rules if r.key == key), None) or next(
                (r for r in rules if textsim.normalize(r.text) == textsim.normalize(str(text))), None)
            if rule is None:
                continue
            if rule.entry is None:
                line = checks.line_of(root, rule)
                if line is None:
                    continue
                rule.entry = checks.adopt(root, ledger, line, rule.key)
                rule.key = str(rule.entry["id"])
            blocked_now = checks.add_break(root, rule.entry, str(what), by="check")
            notes.append(checks.break_note(root, rule, str(what), blocked_now, rule.breaks))
            notices.append(f"Claude broke `{rule.key}`" + (", so it is blocked from now on" if blocked_now else ""))
        ledger.save(sorted(scrub.env_values(root)))
    return notes, notices


# ---------------------------------------------------------------- only the user changes an enforced rule

def _enforced_entries(root: Path) -> List[Entry]:
    try:
        ledger = Ledger(root)
    except LedgerError:
        return []
    after = max(1, checks.block_after())
    return [e for e in ledger.active() if len(e.get("breaks") or []) >= after]


def _ask(entry: Entry, doing: str) -> Dict[str, Any]:
    return _decision("ask", f"never-say-it-twice: Claude wants to {doing} the enforced rule `{entry.get('id')}` "
                            f"(\"{entry.get('text')}\"). Only you can change or end an enforced rule: allow this "
                            "only if you asked for it.")


def _touches_enforced(root: Path, rel: str, tool: str, tin: Dict[str, Any]) -> Output:
    """Ask the user before an edit changes or removes the line of an enforced rule."""
    for entry in _enforced_entries(root):
        if entry.get("home") != rel:
            continue
        line = instructions.locate(root, entry)
        if line is None:
            continue
        kept = textsim.normalize(line.text)
        if tool == "Bash":
            return _ask(entry, "rewrite the file that holds")
        if tool == "Write" and kept not in textsim.normalize(str(tin.get("content") or "")):
            return _ask(entry, "remove")
        edits = [tin] if tool == "Edit" else [e for e in tin.get("edits") or [] if isinstance(e, dict)]
        for edit in edits if tool in ("Edit", "MultiEdit") else []:
            old = str(edit.get("old_string") or "").strip()
            raw = line.raw.strip()
            if old and (old in raw or raw in old) and kept not in textsim.normalize(str(edit.get("new_string") or "")):
                return _ask(entry, "change")
    return None


def _memory_used(data: Dict[str, Any], root: Path) -> None:
    """Note that a memory tool ran for this prompt, so the Stop net knows it was dealt with."""
    sid, prompt_id = str(data.get("session_id") or ""), str(data.get("prompt_id") or "")
    if not prompt_id or (scratch.load(sid).get("last_signals") or {}).get("prompt_id") != prompt_id:
        return
    with project_lock(root):
        state = scratch.load(sid)
        state["kept_in"] = prompt_id
        scratch.save(sid, state)


def _memory_tool(root: Path, name: str, tin: Dict[str, Any]) -> Dict[str, Any]:
    """The plugin's own tools are approved, except ending, replacing or calling off an enforced rule:
    that is the user's call."""
    ref, doing = "", ""
    if name == "end":
        ref, doing = str(tin.get("ref") or ""), "end"
    elif name == "remember" and tin.get("replaces"):
        ref, doing = str(tin.get("replaces") or ""), "replace"
    elif name == "broken" and tin.get("false_alarm"):
        ref, doing = str(tin.get("ref") or ""), "call off the check of"
    if ref:
        enforced = {str(e.get("id")) for e in _enforced_entries(root)}
        if enforced:
            try:
                target = memory._resolve(root, Ledger(root), ref)
            except LedgerError:
                target = None
            if target is not None and target.entry is not None and str(target.entry.get("id")) in enforced:
                return _ask(target.entry, doing)
    return _decision("allow", "never-say-it-twice: its own memory tool")


# ---------------------------------------------------------------- PostToolUse

_MOVES = re.compile(r"(?:^|[\s;&|(])(?:git\s+(?:mv|rm)|mv|rm|rmdir|unlink)\s")
_FETCHES = re.compile(r"\bgit\s+(?:fetch|pull)\b")


def post_tool_use(data: Dict[str, Any]) -> Output:
    """After a tool call: count a break noted before it ran. After a Bash command, also: when HEAD
    moved (a merge, pull, checkout, rebase, reset, commit) or the command fetched, check end
    conditions; when HEAD moved or files were moved or deleted, look for lines that name something gone."""
    tool = str(data.get("tool_name") or "")
    notes, notices = _settle(data, ok=True) if tool in FILE_TOOLS or tool == "Bash" else ([], [])
    if tool == "Bash":
        more, shown = _after_bash(data)
        notes, notices = notes + more + _learn(data, ok=True), notices + shown
    if not notes:
        return None
    return _context("PostToolUse", "never-say-it-twice: " + " ".join(notes), _notice(notices))


def post_tool_use_failure(data: Dict[str, Any]) -> Output:
    """A failed Bash command that broke a rule still counts as a break; a failed edit changed nothing.
    A failed Bash command is also noted, and a kept lesson about it comes back at once."""
    notes, notices = _settle(data, ok=False)
    if str(data.get("tool_name")) == "Bash" and not data.get("is_interrupt"):
        notes += _learn(data, ok=False)
    if not notes:
        return None
    return _context("PostToolUseFailure", "never-say-it-twice: " + " ".join(notes), _notice(notices))


def _learn(data: Dict[str, Any], ok: bool) -> List[str]:
    """Job 4. After a failed command: note it, and bring back a kept lesson about it. After one that
    worked: if it is a different way around a recent failure, nudge Claude to keep a lesson."""
    tin = data.get("tool_input") if isinstance(data.get("tool_input"), dict) else {}
    command = str(tin.get("command") or "")
    sid = str(data.get("session_id") or "")
    if not command or (ok and not scratch.load(sid).get("failures")):
        return []
    root = _root(data)
    try:
        ledger: Optional[Ledger] = Ledger(root)
    except LedgerError:
        ledger = None
    error = str(data.get("error") or "")
    with project_lock(root):
        state = scratch.load(sid)
        if ok:
            found = failures.fixed(state, command)
        else:
            failure = failures.note(state, command, error, root, sorted(scrub.env_values(root)))
        scratch.save(sid, state)
    if ok:
        if found is None:
            return []
        failed, worked = found
        if failures.known(root, ledger, [f["sig"].split() for f in failed], failed[0]["kind"]):
            return []
        return [failures.nudge(failed, worked)]
    if failure is None:
        return []
    found_lessons = failures.lessons_for(root, ledger, shell.commands(command), failure["kind"],
                                         failures._output(error))
    return failures.lesson_note(root, found_lessons)


def _after_bash(data: Dict[str, Any]) -> Tuple[List[str], List[str]]:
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
            with project_lock(root):
                fresh = scratch.load(sid)
                fresh["head"] = head
                scratch.save(sid, fresh)
        return [], []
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
        fresh = scratch.load(sid)  # _settle may have written it meanwhile
        fresh.update(head=state["head"], stale_told=state.get("stale_told") or [])
        scratch.save(sid, fresh)
    return notes, notices


# ---------------------------------------------------------------- SessionEnd

# ---------------------------------------------------------------- Stop

def stop(data: Dict[str, Any]) -> Output:
    """Before Claude finishes a turn: rules for the end of a turn, and the capture net of job 1. Sends
    Claude back once; never again while it is already continuing because of a Stop hook."""
    if data.get("stop_hook_active"):
        return None
    sid, prompt_id = str(data.get("session_id") or ""), str(data.get("prompt_id") or "")
    state = scratch.load(sid)
    if not state.get("edited") and not (state.get("last_signals") or {}).get("strong"):
        return None
    root = _root(data)
    try:
        ledger: Optional[Ledger] = Ledger(root)
    except LedgerError:
        ledger = None
    rules = checks.collect(root, ledger) if ledger is not None else []
    with project_lock(root):
        state = scratch.load(sid)
        reasons, keys = moments.at_stop(root, ledger, rules, state, prompt_id)
        moments.mark_shown(state, keys)
        net = moments.capture_net(state, prompt_id)
        scratch.save(sid, state)
    if net:
        reasons.append(net)
    if not reasons:
        return None
    return {"decision": "block", "reason": "never-say-it-twice: " + " ".join(reasons)}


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
    "PostToolUseFailure": post_tool_use_failure,
    "Stop": stop,
    "SessionEnd": session_end,
}
