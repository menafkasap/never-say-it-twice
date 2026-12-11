"""What Claude's memory tools do: remember, recall, end and broken.

Every write happens under the project lock, scrubs secrets first, refuses duplicates,
stops at possible conflicts until Claude says what the new line replaces, and puts
each line in exactly one home: CLAUDE.md, a rules file, or the ledger.
"""

from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import checks, ends, failures, globs, instructions, scrub, textsim
from .instructions import Line
from .ledger import Entry, Ledger, LedgerError
from .lock import project_lock
from .project import person, relpath, today, tracked_files

MAX_CHARS = 200        # text plus why
BLOCK_BUDGET = 30      # lines in the plugin's CLAUDE.md block
CLAUDE_MD_BUDGET = 200  # lines in CLAUDE.md as a whole
REVIEW_DAYS = 14
KINDS = ("decision", "rule", "lesson")


@dataclass
class Outcome:
    ok: bool
    text: str


class Refusal(Exception):
    """Keep nothing, and tell Claude why in words it can act on."""


@dataclass
class Target:
    """Something already kept or written: a ledger entry, a line in a file, or both."""

    entry: Optional[Entry]
    line: Optional[Line]

    @property
    def ref(self) -> str:
        if self.entry is not None:
            return str(self.entry["id"])
        assert self.line is not None
        return f"{self.line.file}:{self.line.lineno}"

    @property
    def text(self) -> str:
        if self.entry is not None:
            return str(self.entry.get("text") or "")
        assert self.line is not None
        return self.line.text


# ---------------------------------------------------------------- argument cleaning

def _one_line(value: Any) -> str:
    return " ".join(str(value).split()) if value not in (None, "") else ""


def _str_list(value: Any) -> List[str]:
    if value in (None, ""):
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list):
        raise Refusal("Not kept: list fields must be lists of strings.")
    return [_one_line(v) for v in value if _one_line(v)]


def _clean_where(root: Path, raw: Any) -> Dict[str, Any]:
    if isinstance(raw, str):
        raw = {"everywhere": True} if raw.strip().lower() in ("everywhere", "global", "all") else {"paths": [raw]}
    if not isinstance(raw, dict):
        raise Refusal("Not kept: say where it applies, with where.everywhere, where.paths, where.tasks, "
                      "where.before or where.at.")
    where: Dict[str, Any] = {}
    paths = [globs.normalize(root, p) for p in _str_list(raw.get("paths"))]
    if paths:
        where["paths"] = paths
    tasks = [t.lower() for t in _str_list(raw.get("tasks"))]
    if tasks:
        where["tasks"] = tasks
    before = _str_list(raw.get("before"))
    for pattern in before:
        try:
            re.compile(pattern)
        except re.error:
            raise Refusal(f"Not kept: where.before {pattern!r} isn't a valid regular expression.") from None
    if before:
        where["before"] = before
    if raw.get("at"):
        if raw["at"] != "stop":
            raise Refusal("Not kept: where.at can only be \"stop\" (before you finish a turn).")
        where["at"] = "stop"
    if not where:
        if raw.get("everywhere"):
            return {"everywhere": True}
        raise Refusal("Not kept: say where it applies, with where.everywhere, where.paths, where.tasks, "
                      "where.before or where.at.")
    return where


def _valid_date(value: str, field: str) -> str:
    try:
        _dt.date.fromisoformat(value)
    except ValueError:
        raise Refusal(f"Not kept: until.{field} must be a date like 2026-12-18.") from None
    return value


def _clean_until(raw: Any) -> Optional[Dict[str, str]]:
    if raw in (None, "", {}):
        return None
    if not isinstance(raw, dict):
        raise Refusal('Not kept: until must be an object, like {"merged": "redesign"} or {"date": "2026-12-18"}.')
    until = {k: _one_line(raw.get(k)) for k in ("merged", "into", "exists", "gone", "manual")}
    until = {k: v for k, v in until.items() if v}
    for field in ("date", "review"):
        value = _one_line(raw.get(field))
        if value:
            until[field] = _valid_date(value, field)
    if not set(until) - {"into", "review"}:
        raise Refusal("Not kept: until needs merged, date, exists, gone or manual.")
    if until.get("date", "9999") < today():
        raise Refusal(f"Not kept: until.date {until['date']} has already passed. Give a later date, or keep the "
                      "rule without an end.")
    if "manual" in until and "review" not in until:
        until["review"] = (_dt.date.fromisoformat(today()) + _dt.timedelta(days=REVIEW_DAYS)).isoformat()
    return until


def _clean_on(args: Dict[str, Any], kind: str, env: List[str]) -> Tuple[str, str]:
    """A lesson's command (as typed, or a regex starting with ^) and how it fails."""
    on = scrub.scrub(_one_line(args.get("on")).strip("`"), env)[0]
    fails = scrub.scrub(_one_line(args.get("fails")), env)[0][:80]
    if not on and not fails:
        return "", ""
    if kind != "lesson":
        raise Refusal("Not kept: `on` and `fails` are for lessons (kind: lesson).")
    if not on:
        raise Refusal("Not kept: `fails` needs `on`, the command that fails.")
    if on.startswith("^"):
        try:
            checks._regex(on, "on")
        except checks.CheckError as err:
            raise Refusal(f"Not kept: {str(err).replace('check.on', '`on`')}") from None
    elif not checks._command_words(on):
        raise Refusal("Not kept: `on` must be the command as you would type it, like `npm test`, or a regular "
                      "expression starting with ^.")
    return on, fails


def _clean(root: Path, args: Any, env: List[str]) -> Tuple[Dict[str, Any], List[str]]:
    if not isinstance(args, dict):
        raise Refusal("Not kept: the arguments must be an object.")
    text = re.sub(r"^[-*+]\s+", "", _one_line(args.get("text")))
    if not text:
        raise Refusal("Not kept: `text` is empty. Give the rule, decision or lesson as one line.")
    if scrub.mostly_secret(text, env):
        raise Refusal("Not kept: that line is mostly a secret. Keep the rule without the value.")
    kind = _one_line(args.get("kind") or "rule").lower()
    if kind not in KINDS:
        raise Refusal("Not kept: kind must be decision, rule or lesson.")
    clean, found = scrub.scrub_tree({
        "text": text,
        "why": _one_line(args.get("why")),
        "said_by": _one_line(args.get("said_by")),
        "replaces": _one_line(args.get("replaces")),
    }, env)
    size = len(clean["text"]) + len(clean["why"])
    if size > MAX_CHARS:
        raise Refusal(f"Not kept: text plus why is {size} characters; keep it under {MAX_CHARS}. Shorten it.")
    where, found_where = scrub.scrub_tree(_clean_where(root, args.get("where")), env)
    until, found_until = scrub.scrub_tree(_clean_until(args.get("until")), env)
    try:
        check = checks.clean(root, args.get("check"), at_stop=where.get("at") == "stop")
    except checks.CheckError as err:
        raise Refusal(f"Not kept: {err}") from None
    on, fails = _clean_on(args, kind, env)
    clean.update(kind=kind, where=where, until=until, check=check, on=on, fails=fails, new=bool(args.get("new")),
                 confirm_scope=bool(args.get("confirm_scope")))
    notes = []
    kinds = [k for k in found + found_where + found_until]
    if kinds:
        notes.append("Removed " + ", ".join(sorted(set(kinds))) + " before keeping it.")
    return clean, notes


# ---------------------------------------------------------------- finding what is already kept

@dataclass
class Candidate:
    ref: str
    text: str
    entry: Optional[Entry]
    line: Optional[Line]


def _candidates(root: Path, ledger: Ledger) -> List[Candidate]:
    """Every rule-like line Claude already gets: instruction-file lines and the ledger's own rules."""
    cache: Dict[str, List[Line]] = {}
    owned: Dict[Tuple[str, int], Entry] = {}
    for entry in ledger.active():
        line = instructions.locate(root, entry, cache)
        if line is not None:
            owned[(line.file, line.lineno)] = entry
    found: List[Candidate] = []
    for line in instructions.scan(root):
        entry = owned.get((line.file, line.lineno))
        if entry is not None:
            found.append(Candidate(str(entry["id"]), str(entry.get("text") or ""), entry, line))
        else:
            found.append(Candidate(f"{line.file}:{line.lineno}", line.text, None, line))
    for entry in ledger.active():
        if entry.get("home") == "ledger":
            found.append(Candidate(str(entry["id"]), str(entry.get("text") or ""), entry, None))
    return found


def _resolve(root: Path, ledger: Ledger, ref: str) -> Optional[Target]:
    """Find what `ref` points at: an id, FILE:LINE, or (a close match of) a line's text."""
    ref = ref.strip().strip("`").strip()
    entry = ledger.get(ref)
    if entry is not None and entry.get("status") == "active":
        return Target(entry, instructions.locate(root, entry))
    at = re.fullmatch(r"(.+?):(\d+)", ref)
    if at and (root / at.group(1)).is_file():
        lines = instructions.scan_file(root, root / at.group(1))
        line = next((l for l in lines if l.lineno == int(at.group(2))), None)
        if line is None:
            return None
        owner = next((c.entry for c in _candidates(root, ledger)
                      if c.line is not None and c.entry is not None
                      and (c.line.file, c.line.lineno) == (line.file, line.lineno)), None)
        return Target(owner, line)
    want = textsim.normalize(ref)
    best: Optional[Candidate] = None
    score = 0.0
    for cand in _candidates(root, ledger):
        s = 1.0 if want and want in textsim.normalize(cand.text) else textsim.similarity(ref, cand.text)
        if s > score:
            best, score = cand, s
    if best is not None and score >= 0.6:
        return Target(best.entry, best.line)
    return None


# ---------------------------------------------------------------- remember

def remember(root: Path, args: Any) -> Outcome:
    try:
        with project_lock(root):
            return _remember(root, args)
    except (Refusal, LedgerError) as reason:
        return Outcome(False, str(reason))


def _home_kind(where: Dict[str, Any]) -> str:
    if where.get("paths"):
        return "rules"
    if where.get("everywhere") or not (where.get("tasks") or where.get("before") or where.get("at")):
        return "claude_md"
    return "ledger"


_NAME_OF = r"(?:script|target|task|command|job|step|hook)s?"


def _used_as_folder(text: str, anchor: str) -> bool:
    """Does the line use this word as a folder? Not when every mention of it says it names a script,
    a make target or a command, as in "there is no `test` script"."""
    spans = list(re.finditer(rf"`{re.escape(anchor.rstrip('/'))}/?`", text))
    if not spans:
        return True
    for span in spans:
        after, before = text[span.end():span.end() + 20], text[max(0, span.start() - 20):span.start()]
        if not (re.match(rf"\s+{_NAME_OF}\b", after, re.I) or re.search(rf"\b{_NAME_OF}\s+$", before, re.I)):
            return True
    return False


def named_folder(root: Path, text: str) -> str:
    """A folder of the project the line names as a folder ("" if none)."""
    for anchor in sorted(textsim.anchors(text, lower=False)):
        while anchor.startswith("./"):
            anchor = anchor[2:]
        anchor = anchor.rstrip("/")
        if not anchor or anchor.startswith(("/", "~", ".")) or ".." in anchor.split("/"):
            continue  # outside the project, or the project root itself
        if (root / anchor).is_dir() and _used_as_folder(text, anchor):
            return anchor
    return ""


def _check_scope(root: Path, a: Dict[str, Any]) -> None:
    """A line that names a folder probably belongs to that folder, not to every session."""
    if a["confirm_scope"]:
        return
    anchor = named_folder(root, a["text"])
    if anchor:
        raise Refusal(
            f"Not kept yet: the line names `{anchor}/`. If it only applies there, call remember again "
            f'with where.paths ["{anchor}/**"]. If it really applies everywhere, call again with '
            "confirm_scope: true.")


def _check_paths(root: Path, paths: List[str]) -> None:
    files = tracked_files(root)
    for pattern in paths:
        if not globs.any_match(pattern, files):
            raise Refusal(f"Not kept: no file matches `{pattern}`. Check the path; globs are relative to the "
                          "project root, like src/legacy/**.")


def _where_words(where: Dict[str, Any]) -> str:
    parts = []
    if where.get("everywhere"):
        parts.append("everywhere")
    if where.get("paths"):
        parts.append("files matching " + ", ".join(f"`{p}`" for p in where["paths"]))
    if where.get("tasks"):
        parts.append("tasks mentioning " + ", ".join(where["tasks"]))
    if where.get("before"):
        parts.append("before commands matching " + ", ".join(f"`{p}`" for p in where["before"]))
    if where.get("at") == "stop":
        parts.append("before you finish a turn")
    return "; ".join(parts) or "everywhere"


def _until_words(until: Optional[Dict[str, str]]) -> str:
    if not until:
        return ""
    if "merged" in until:
        into = until.get("into") or "the default branch"
        return f"when `{until['merged']}` is merged into {into}"
    if "date" in until:
        return f"after {until['date']}"
    if "exists" in until:
        return f"when `{until['exists']}` exists"
    if "gone" in until:
        return f"when `{until['gone']}` is gone"
    return f"when {until['manual']} (you'll be asked on {until.get('review')})"


def _related_message(related: List[Candidate]) -> str:
    listed = "\n".join(f"- {c.ref}: {c.text}" for c in related)
    return ("Not kept yet: these lines look related:\n" + listed + "\n"
            "If the new line changes or replaces one of them, call remember again with replaces set to its "
            "ref (an id or FILE:LINE). If it is a separate rule, call again with new: true.")


def _lesson_words(entry: Entry) -> str:
    """How a lesson comes back, in one line."""
    on = str(entry.get("on") or "")
    if not on:
        if re.search(r"`[^`]+`", str(entry.get("text") or "")):
            return "It comes back when a command it names in backticks fails."
        return ""
    fails = str(entry.get("fails") or "")
    line = f"It comes back as soon as `{on}` fails" + (f" ({fails})" if fails else "") + "."
    hold = failures.hold_kind(entry)
    if hold:
        what = "script" if hold == "missing script" else "target"
        line += f" While the {what} is still missing, `{on}` is held before it runs."
    return line


def _check_words(root: Path, entry: Entry) -> str:
    """How a kept rule is checked, in one line, for remember and broken."""
    after = checks.block_after()
    ladder = ("an action that breaks it is blocked before it runs" if after == 0 else
              "the first break gets a reminder, and the next attempt is blocked" if after == 1 else
              f"each break gets a reminder; after {after} breaks the next attempt is blocked")
    where = entry.get("where") or {}
    moment = _moment_words(where)
    if entry.get("check"):
        return f"{moment}Checked: {checks.describe(entry['check'])}; {ladder}."
    compiled = checks.compile_text(root, str(entry.get("text") or ""), where.get("paths") or [],
                                   bool(entry.get("until")), where.get("at") == "stop")
    if compiled:
        return f"{moment}Checked, from its words: {checks.describe(compiled)}; {ladder}."
    if moment:
        return moment.strip()
    return ("No check: nothing an action does shows a break, so it stays a reminder. If one can (a path, a "
            "command, text an edit adds), call remember again with replaces and a check.")


def _moment_words(where: Dict[str, Any]) -> str:
    """How a rule kept for a task, a command or the end of a turn is shown, in a sentence (or "")."""
    parts = []
    if where.get("tasks"):
        parts.append("with a prompt that names " + " or ".join(f"\"{t}\"" for t in where["tasks"]))
    if where.get("before"):
        parts.append("at the first command matching " + " or ".join(f"`{b}`" for b in where["before"])
                     + ", which is held once as a checkpoint")
    if where.get("at") == "stop":
        parts.append("before Claude finishes a turn that changed files")
    return ("Shown once per session: " + "; ".join(parts) + ". ") if parts else ""


def _remember(root: Path, args: Any) -> Outcome:
    env = sorted(scrub.env_values(root))
    a, notes = _clean(root, args, env)
    ledger = Ledger(root)
    me = person(root)
    home_kind = _home_kind(a["where"])
    if home_kind == "claude_md":
        _check_scope(root, a)
    if a["where"].get("paths"):
        _check_paths(root, a["where"]["paths"])
    if a["until"]:
        problem = ends.already_met(root, a["until"])
        if problem:
            raise Refusal("Not kept: " + problem)

    target: Optional[Target] = None
    if a["replaces"]:
        target = _resolve(root, ledger, a["replaces"])
        if target is None:
            raise Refusal(f"Not kept: I can't find {a['replaces']!r} to replace. Pass an id, FILE:LINE, "
                          "or the old line's text.")
    else:
        candidates = _candidates(root, ledger)
        for cand in candidates:
            if textsim.is_duplicate(a["text"], cand.text):
                note = ""
                if cand.entry is not None:
                    note = _said_again(root, cand.entry, cand.line)
                    ledger.save(env)
                where = f"{cand.line.file}:{cand.line.lineno}" if cand.line else "the ledger"
                return Outcome(True, f"Already kept as {cand.ref} in {where}: {cand.text}\nNothing was added.{note}")
        if not a["new"]:
            related = sorted((c for c in candidates if textsim.is_related(a["text"], c.text)),
                             key=lambda c: -textsim.similarity(a["text"], c.text))[:3]
            if related:
                return Outcome(False, _related_message(related))

    claude_md_rel = relpath(root, instructions.claude_md(root))
    if home_kind == "claude_md":
        replacing_here = target is not None and target.line is not None and target.line.file == claude_md_rel
        if not replacing_here and instructions.block_size(root) >= BLOCK_BUDGET:
            raise Refusal(f"Not kept: the plugin's part of {claude_md_rel} already has {BLOCK_BUDGET} lines. "
                          "Scope this line to a folder with where.paths, or merge it with a line it overlaps "
                          "(replaces).")

    entry: Entry = {
        "id": ledger.new_id(a["text"]),
        "kind": a["kind"],
        "status": "active",
        "home": "ledger",
        "text": a["text"],
        "why": a["why"],
        "said_by": a["said_by"] or me,
        "noted_by": me,
        "said_on": today(),
        "where": a["where"],
    }
    if a["until"]:
        entry["until"] = dict(a["until"], **ends.snapshot(root, a["until"]))
        branch = str(a["until"].get("merged") or "")
        if branch and not branch.startswith("#") and ends.branch_ref(root, branch) is None:
            notes.append(f"There is no branch `{branch}` yet: the rule ends once it exists, gets commits of its "
                         "own and they are merged.")
    if a["confirm_scope"] and entry["where"].get("everywhere") and named_folder(root, a["text"]):
        entry["scope_confirmed"] = True  # names a folder, but the user said it applies everywhere
    if a["check"]:
        entry["check"] = a["check"]
    if a["on"]:
        entry["on"] = a["on"]
    if a["fails"]:
        entry["fails"] = a["fails"]
    entry.update(breaks=[], stage="remind", history=[{"on": today(), "event": "kept"}])

    where_written = _write(root, ledger, entry, target, home_kind, claude_md_rel)
    ledger.add(entry)
    ledger.save(env)

    message = [f"Kept `{entry['id']}` in {where_written}, for {_where_words(entry['where'])}:",
               instructions.render(entry) if entry["home"] != "ledger" else entry["text"]]
    if entry.get("until"):
        message.append(f"It ends {_until_words(entry['until'])}.")
    words = _lesson_words(entry) if entry["kind"] == "lesson" and not entry.get("check") else _check_words(root, entry)
    if words:
        message.append(words)
    if target is not None:
        message.append(f"It replaces {target.ref}: {target.text}")
    message.extend(notes)
    total = len(instructions.read_lines(instructions.claude_md(root)))
    if total > CLAUDE_MD_BUDGET:
        message.append(f"Note: {claude_md_rel} has {total} lines; under {CLAUDE_MD_BUDGET} works best.")
    return Outcome(True, "\n".join(message))


def _said_again(root: Path, entry: Entry, line: Optional[Line]) -> str:
    """Note it in history, and refresh the line's date unless the line was edited by hand."""
    entry.setdefault("history", []).append({"on": today(), "event": "said again"})
    if entry.get("said_on") == today() or line is None or line.raw.strip() != instructions.render(entry):
        return ""
    entry["said_on"] = today()
    instructions.replace_at(root, line.file, line.lineno, instructions.render(entry))
    return f" Its date is now {today()}."


def _write(root: Path, ledger: Ledger, entry: Entry, target: Optional[Target], home_kind: str,
           claude_md_rel: str) -> str:
    """Write the entry's line in its home (in place of the target's line when they share a file)."""
    old_line = None
    if target is not None:
        old_line = target.line or (instructions.locate(root, target.entry) if target.entry else None)
    if home_kind == "claude_md":
        home_file = claude_md_rel
    elif home_kind == "rules":
        home_file = relpath(root, instructions.rules_file_for(root, entry["where"]["paths"]))
    else:
        home_file = "ledger"

    if old_line is not None and old_line.file == home_file:
        instructions.replace_at(root, old_line.file, old_line.lineno, instructions.render(entry))
        entry["home"], where = home_file, f"{old_line.file}:{old_line.lineno}"
    else:
        if old_line is not None:
            instructions.remove_at(root, old_line.file, old_line.lineno)
        if home_kind == "claude_md":
            file, lineno = instructions.add_global(root, entry)
            entry["home"], where = file, f"{file}:{lineno}"
        elif home_kind == "rules":
            file, lineno = instructions.add_scoped(root, entry)
            entry["home"], where = file, f"{file}:{lineno}"
        else:
            entry["home"], where = "ledger", "the ledger (shown by the plugin's hooks)"

    if target is not None:
        _retire(ledger, target, entry)
    return where


def _retire(ledger: Ledger, target: Target, new: Entry) -> None:
    if target.entry is not None:
        old = target.entry
        old["status"] = "replaced"
        old["replaced_by"] = new["id"]
        old["replaced_on"] = today()
        old.setdefault("history", []).append({"on": today(), "event": f"replaced by {new['id']}"})
        new["replaces"] = old["id"]
        return
    assert target.line is not None
    old_id = ledger.new_id(target.line.text)
    ledger.add({
        "id": old_id,
        "kind": "rule",
        "status": "replaced",
        "home": target.line.file,
        "text": target.line.text,
        "source": "written by hand",
        "replaced_by": new["id"],
        "replaced_on": today(),
        "history": [{"on": today(), "event": f"replaced by {new['id']}"}],
    })
    new["replaces"] = old_id


# ---------------------------------------------------------------- recall

def _applies_to(entry: Entry, path: str) -> bool:
    where = entry.get("where") or {}
    if where.get("everywhere"):
        return True
    return any(globs.matches(p, path) for p in where.get("paths") or [])


def _score(entry: Entry, query: str) -> float:
    hay = f"{entry.get('text', '')} {entry.get('why', '')}"
    if textsim.normalize(query) and textsim.normalize(query) in textsim.normalize(hay):
        return 1.0
    return textsim.similarity(query, hay)


def describe(entry: Entry) -> str:
    who = instructions.attribution(entry) if entry.get("said_on") else "written by hand"
    parts = [f"`{entry.get('id')}` ({entry.get('kind', 'rule')}, {entry.get('status')}): {entry.get('text')}"]
    if entry.get("why"):
        parts.append(f"why: {entry['why']}")
    parts.append(who)
    parts.append(f"applies: {_where_words(entry.get('where') or {})}")
    if entry.get("until"):
        parts.append(f"ends {_until_words(entry['until'])}")
    if entry.get("on"):
        parts.append(f"on: `{entry['on']}`" + (f" ({entry['fails']})" if entry.get("fails") else ""))
    if entry.get("check"):
        parts.append(f"check: {checks.describe(entry['check'])}")
    breaks = len(entry.get("breaks") or [])
    if breaks:
        enforced = ", enforced" if breaks >= checks.block_after() and entry.get("status") == "active" else ""
        parts.append(f"broken {breaks} time(s){enforced}")
    parts.append(f"in: {entry.get('home')}")
    if entry.get("status") == "ended":
        parts.append(f"ended {entry.get('ended_on')}: {entry.get('ended_because')}")
    if entry.get("status") == "replaced":
        parts.append(f"replaced by `{entry.get('replaced_by')}` on {entry.get('replaced_on')}")
    return " | ".join(parts)


def recall(root: Path, args: Any) -> Outcome:
    args = args if isinstance(args, dict) else {}
    try:
        ledger = Ledger(root)
    except LedgerError as err:
        return Outcome(False, str(err))
    query = _one_line(args.get("query"))
    path = _one_line(args.get("path"))
    while path.startswith("./"):
        path = path[2:]
    include_ended = bool(args.get("include_ended"))
    pool = list(ledger.entries) if include_ended else ledger.active()
    if path:
        pool = [e for e in pool if _applies_to(e, path)]
    if query:
        scored = sorted(((_score(e, query), i, e) for i, e in enumerate(pool)), key=lambda t: (-t[0], t[1]))
        pool = [e for s, _, e in scored if s >= 0.15][:10]
    else:
        pool = pool[-30:]
    if not pool:
        hint = "" if include_ended else " Ended and replaced lines were left out; pass include_ended: true to see them."
        return Outcome(True, "Nothing kept matches." + hint)
    return Outcome(True, "\n".join(describe(e) for e in pool))


# ---------------------------------------------------------------- end

def end(root: Path, args: Any) -> Outcome:
    try:
        with project_lock(root):
            return _end(root, args if isinstance(args, dict) else {})
    except (Refusal, LedgerError) as reason:
        return Outcome(False, str(reason))


def _end(root: Path, args: Dict[str, Any]) -> Outcome:
    ref = _one_line(args.get("ref"))
    reason = _one_line(args.get("reason"))
    if not ref:
        raise Refusal("Say which rule ends: its id, FILE:LINE, or its text.")
    if not reason:
        raise Refusal("Say in one line why it ends.")
    env = sorted(scrub.env_values(root))
    reason, _ = scrub.scrub(reason, env)
    ledger = Ledger(root)
    target = _resolve(root, ledger, ref)
    if target is None:
        raise Refusal(f"Can't find {ref!r}. Pass an id, FILE:LINE, or the line's text; recall lists what is kept.")
    line = target.line or (instructions.locate(root, target.entry) if target.entry else None)
    if line is not None:
        instructions.remove_at(root, line.file, line.lineno)
    entry = target.entry
    if entry is None:
        assert target.line is not None
        entry = {"id": ledger.new_id(target.line.text), "kind": "rule", "home": target.line.file,
                 "text": target.line.text, "source": "written by hand", "history": []}
        ledger.add(entry)
    entry.update(status="ended", ended_on=today(), ended_because=reason)
    entry.setdefault("history", []).append({"on": today(), "event": "ended", "why": reason})
    ledger.save(env)
    where = f" Removed it from {line.file}:{line.lineno}." if line is not None else ""
    return Outcome(True, f"Ended `{entry['id']}`: {reason}.{where}")


# ---------------------------------------------------------------- broken

def broken(root: Path, args: Any) -> Outcome:
    try:
        with project_lock(root):
            return _broken(root, args if isinstance(args, dict) else {})
    except (Refusal, LedgerError) as reason:
        return Outcome(False, str(reason))


def _broken(root: Path, args: Dict[str, Any]) -> Outcome:
    ref = _one_line(args.get("ref"))
    if not ref:
        raise Refusal("Say which rule was broken: its id, FILE:LINE, or its text.")
    env = sorted(scrub.env_values(root))
    what = scrub.scrub(_one_line(args.get("what")), env)[0][:120]
    ledger = Ledger(root)
    target = _resolve(root, ledger, ref)
    if target is None:
        raise Refusal(f"Can't find {ref!r}. Pass an id, FILE:LINE, or the line's text; recall lists what is kept.")
    entry = target.entry
    try:
        check = checks.clean(root, args.get("check"),
                             at_stop=((entry or {}).get("where") or {}).get("at") == "stop")
    except checks.CheckError as err:
        raise Refusal(f"Not recorded: {err}") from None
    if entry is None:
        assert target.line is not None
        entry = checks.adopt(root, ledger, target.line)
    if args.get("false_alarm"):
        return _false_alarm(root, ledger, entry, check, what, env)
    if not what:
        raise Refusal("Say in a few words what was done, like \"edited src/generated/api.ts\", without secret values.")
    current = check or checks._usable(entry.get("check")) or (
        None if entry.get("check_off") else checks.compile_text(
            root, str(entry.get("text") or ""), (entry.get("where") or {}).get("paths") or [], bool(entry.get("until"))))
    if not current:
        raise Refusal(f"Not recorded: `{entry['id']}` has no check, so nothing could stop the next attempt. Call "
                      "broken again with a check: deny.paths, deny.commands or deny.text for what was done, or a "
                      "gate. If no action can show a break of this rule, it can only stay a reminder: tell the user.")
    if check:
        entry["check"] = check
        entry.pop("check_off", None)
    blocked_now = checks.add_break(root, entry, what, by="user")
    ledger.save(env)
    count = len(entry.get("breaks") or [])
    after = checks.block_after()
    if count >= after:
        state = (f"From now on {checks.describe(current)} is blocked before it runs. " if blocked_now else
                 f"It was already enforced: {checks.describe(current)} is blocked. ")
        state += f"Only the user can lift it, by typing /never-say-it-twice:allow {entry['id']} (for this session)."
    else:
        state = f"{after - count} more break(s) and {checks.describe(current)} is blocked."
    return Outcome(True, f"Recorded break {count} of `{entry['id']}`: {what}. {state}")


def _false_alarm(root: Path, ledger: Ledger, entry: Entry, check: Optional[Dict[str, Any]], what: str,
                 env: List[str]) -> Outcome:
    """A check stopped something that doesn't break its rule: narrow it, or let the rule be a reminder."""
    if check:
        entry["check"] = check
        entry.pop("check_off", None)
        result = f"Its check is now: {checks.describe(check)}."
    else:
        entry.pop("check", None)
        entry["check_off"] = True
        result = "It has no check now and stays a reminder; give a narrower check with broken if one fits."
    checks.take_back(root, entry)
    entry.setdefault("history", []).append({"on": today(), "event": "false alarm", "what": what})
    ledger.save(env)
    return Outcome(True, f"Noted a false alarm on `{entry['id']}`. {result}")
