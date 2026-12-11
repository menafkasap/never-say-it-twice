"""Rules shown at their moment: a task the prompt names, a command they come before, the end of a turn.

These rules live in the ledger, so Claude can't know them before the moment comes. Each one is shown
then, at most once per session (again after /compact or /clear):

- a task rule, with the prompt that names one of its task words;
- a rule that comes before a command, as a checkpoint: the first matching command is held, with the
  rule, and that is not a break. A rule that needs something done first (a gate) is held only while
  that isn't done;
- a rule for the end of a turn, by Stop, which sends Claude back once.

A rule Claude has been shown and still breaks counts as a break, the way job 6 counts them.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import checks, gate, globs, instructions, shell, textsim
from .ledger import Entry, Ledger


def _active(ledger: Optional[Ledger]) -> List[Entry]:
    return ledger.active() if ledger is not None else []


def task_entries(ledger: Optional[Ledger]) -> List[Entry]:
    return [e for e in _active(ledger) if (e.get("where") or {}).get("tasks")]


def before_entries(ledger: Optional[Ledger]) -> List[Entry]:
    return [e for e in _active(ledger) if (e.get("where") or {}).get("before")]


def stop_entries(ledger: Optional[Ledger]) -> List[Entry]:
    return [e for e in _active(ledger) if (e.get("where") or {}).get("at") == "stop"]


def show(entry: Entry) -> str:
    """A kept rule as Claude is shown it: its line, with why, who and when, and its id."""
    return f"`{entry.get('id')}`: \"{instructions.render(entry)[2:]}\""


def _shown(state: Dict[str, Any]) -> List[str]:
    return list(state.get("shown") or [])


def mark_shown(state: Dict[str, Any], keys: Sequence[str]) -> None:
    state["shown"] = sorted(set(_shown(state)) | {str(k) for k in keys})


# ---------------------------------------------------------------- tasks

_WORDS = re.compile(r"[a-z0-9]+")
_ENDINGS = ("ations", "ation", "ions", "ion", "ments", "ment", "ings", "ing", "es", "ed", "e", "s")


def _base(word: str) -> str:
    """A word without its ending, if what is left is long enough to be telling: migration, migrate and
    migrating all give migrat."""
    for ending in _ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 5:
            return word[:-len(ending)]
    return word


def triggered(entry: Entry, prompt: str) -> List[str]:
    """The task words of a rule that the prompt names, in any of their forms."""
    words = _WORDS.findall(prompt.lower())
    stems = {textsim._stem(w) for w in words}
    flat = " " + " ".join(words) + " "
    found = []
    for task in (entry.get("where") or {}).get("tasks") or []:
        parts = _WORDS.findall(str(task).lower())
        if not parts:
            continue
        if len(parts) > 1:
            hit = f" {' '.join(parts)} " in flat
        else:
            base = _base(parts[0])
            hit = textsim._stem(parts[0]) in stems or (
                len(base) >= 5 and any(w.startswith(base) and len(w) - len(base) <= 5 for w in words))
        if hit:
            found.append(str(task))
    return found


def for_task(ledger: Optional[Ledger], prompt: str, state: Dict[str, Any]) -> Tuple[str, List[str]]:
    """What to tell Claude about the task rules this prompt names, and their ids."""
    shown = set(_shown(state))
    found = [(e, triggered(e, prompt)) for e in task_entries(ledger) if str(e.get("id")) not in shown]
    found = [(e, words) for e, words in found if words][:5]
    if not found:
        return "", []
    words = sorted({w for _, ws in found for w in ws})
    rules = "; ".join(show(e) for e, _ in found)
    note = (f"This prompt is about {', '.join(words)}, and the project keeps rules for that kind of task: {rules}. "
            "Follow them in this task.")
    return note, [str(e.get("id")) for e, _ in found]


# ---------------------------------------------------------------- before a command

def _before_rx(entry: Entry) -> List["re.Pattern[str]"]:
    out = []
    for pattern in (entry.get("where") or {}).get("before") or []:
        try:
            out.append(re.compile(str(pattern)))
        except re.error:
            continue
    return out


def held(root: Path, entries: Sequence[Entry], rules: Sequence[checks.Rule], action: checks.Action,
         state: Dict[str, Any]) -> List[Tuple[Entry, str, Optional[checks.Hit]]]:
    """Rules that come before a command this action runs and that Claude hasn't been shown this
    session: (entry, the command, what is missing). A rule whose gate is already met isn't held."""
    shown = set(_shown(state))
    out = []
    for entry in entries:
        key = str(entry.get("id"))
        if key in shown:
            continue
        patterns = _before_rx(entry)
        words = next((w for w in action.commands if any(checks._matches(rx, w) for rx in patterns)), None)
        if words is None:
            continue
        rule = next((r for r in rules if r.key == key), None)
        missing = None
        if rule is not None and (rule.check.get("gate") or {}).get("before"):
            missing = checks._hit(root, rule, action, state)
            if missing is None:
                continue  # what it asks for is done
        out.append((entry, shell.signature(words), missing))
    return out


def _need(rule: checks.Rule) -> str:
    """What a gate asks for, in the rule's own words when it was read from them."""
    if rule.check.get("says"):
        return str(rule.check["says"])
    gate_rule = rule.check.get("gate") or {}
    if gate_rule.get("ran"):
        return f"a command matching `{gate_rule['ran']}` must run after the last edit"
    return f"a file matching `{gate_rule.get('changed')}` must change first"


def checkpoint_reason(held_rules: Sequence[Tuple[Entry, str, Optional[checks.Hit]]],
                      unseen: Sequence[checks.Hit]) -> str:
    """The deny that shows rules at their moment. It says it is a checkpoint, not a broken rule."""
    parts = []
    gated = False
    for entry, command, missing in held_rules:
        part = f"before `{command}`, this project keeps {show(entry)}"
        if missing is not None:
            gated = True
            part += f" Not done yet: {_need(missing.rule)}."
        parts.append(part)
    for hit in unseen:
        gated = True
        entry = hit.rule.entry or {}
        part = f"this project keeps {show(entry)}, and this would break it: {hit.what}"
        if hit.hint:
            part += f" ({hit.hint})"
        parts.append(part + ".")
    then = ("Do what it asks, then run the command again. From now on this counts as breaking the rule."
            if gated else "Take it into account, then run the command again: it is shown once per session.")
    return "never-say-it-twice checkpoint, not a broken rule: " + " ".join(parts) + " " + then


def unseen_hits(hits: Sequence[checks.Hit], state: Dict[str, Any]) -> List[checks.Hit]:
    """Hits of rules that live only in the ledger and that Claude hasn't been shown this session."""
    shown = set(_shown(state))
    return [h for h in hits if h.rule.entry is not None and not h.rule.file and h.rule.key not in shown]


# ---------------------------------------------------------------- end of a turn

def stop_gates(rules: Sequence[checks.Rule]) -> List[checks.Rule]:
    """Rules that need something done before Claude finishes a turn: a gate without a command."""
    return [r for r in rules if (r.check.get("gate") or {}) and not r.check["gate"].get("before")]


def needs_edit_times(rules: Sequence[checks.Rule], ledger: Optional[Ledger]) -> bool:
    """Should edits be timed this session? Only when a gate or an end-of-turn rule waits on them."""
    return checks.has_ran_gates(list(rules)) or bool(stop_entries(ledger))


def at_stop(root: Path, ledger: Optional[Ledger], rules: Sequence[checks.Rule], state: Dict[str, Any],
            prompt_id: str) -> Tuple[List[str], List[str]]:
    """Reasons to send Claude back before it finishes, and the ids shown. Only after a turn that
    changed files."""
    edited_now = bool(state.get("edited")) and (not prompt_id or state.get("edited_in") == prompt_id)
    if not edited_now:
        return [], []
    reasons: List[str] = []
    keys: List[str] = []
    gated = {r.key for r in stop_gates(rules)}
    for rule in stop_gates(rules):
        gate_rule = rule.check["gate"]
        if gate_rule.get("ran"):
            ran_at = (state.get("ran") or {}).get(rule.key)
            if ran_at is not None and float(ran_at) >= float(state.get("edited") or 0):
                continue
        elif any(globs.matches(str(gate_rule["changed"]), p) for p in checks.changed_paths(root)):
            continue
        what = show(rule.entry) if rule.entry is not None else f"\"{rule.text}\" ({rule.file})"
        reasons.append(f"Before you finish: this project keeps {what}. Not done yet: {_need(rule)}. Do it now, or "
                       "tell the user why not.")
        keys.append(rule.key)
    shown = set(_shown(state))
    for entry in stop_entries(ledger):
        key = str(entry.get("id"))
        if key in gated or key in shown:
            continue
        reasons.append(f"Before you finish: this project keeps {show(entry)}. Check your work against it, then "
                       "finish.")
        keys.append(key)
    return reasons, keys


def capture_net(state: Dict[str, Any], prompt_id: str) -> str:
    """The safety net of job 1: the prompt had a clear signal and no memory tool ran this turn."""
    signals = state.get("last_signals") or {}
    if not prompt_id or signals.get("prompt_id") != prompt_id or not signals.get("net") or signals.get("netted"):
        return ""
    if state.get("kept_in") == prompt_id:
        return ""
    signals["netted"] = True
    state["last_signals"] = signals
    said = ", ".join(f"\"{s}\"" for s in signals.get("net") or [] if s in gate.CLEAR)
    return (f"The user's message had {said or 'a clear signal'} in it, and nothing was kept this turn. If it holds "
            "a decision, rule or correction that should outlast this task, keep it with `remember` now. If not, "
            "just end your turn: don't mention this check or say that there was nothing to keep.")
