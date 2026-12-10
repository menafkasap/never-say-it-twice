"""Know when a rule stops applying: check each `until` condition, and end the rule when it is met.

The conditions need no model, only the files and git (never the network):

- merged: a branch's own commits are in the default branch (or in `into`). A branch that has
  never had commits of its own doesn't count, unless a merge commit naming it has landed.
  Squash and rebase merges count when the branch's change is on the target. A deleted
  branch counts when its last seen commit, or a merge naming it, is on the target.
  "#12" counts when a merge of pull request #12 has landed ("Merge pull request #12", "(#12)").
- date: the date has passed.
- exists / gone: a path or glob, "path: text" for text in one file, or a word anywhere in
  the code (instruction files and the plugin's own files don't count).
- manual: only a person ends it. On its review date Claude asks the user once whether it holds.

Commit hashes are kept short (12 characters): the ledger is scrubbed on every save, and a
full 40-character hash reads as a random-looking token.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import globs, instructions
from .instructions import Line
from .ledger import Entry, Ledger
from .project import git, git_input, today, tracked_files

SHORT = 12  # characters of a commit hash worth keeping

# A name with one of these endings is a file, not a word in the code.
FILE_ENDINGS = set(
    "md mdx txt rst ts tsx js jsx mjs cjs json jsonc py pyi rb go rs java kt kts swift c h cc cpp hpp cs php "
    "sh bash zsh fish ps1 yml yaml toml ini cfg conf env lock html htm css scss sass less vue svelte astro sql "
    "graphql gql proto xml gradle mk tf tfvars hcl lua dart ex exs erl hs ml scala clj r jl nix csv tsv ipynb "
    "png jpg jpeg gif svg webp ico pdf".split())


def short(sha: str) -> str:
    return sha.strip()[:SHORT]


# ---------------------------------------------------------------- git

def _exists(root: Path, ref: str) -> bool:
    return git(root, "rev-parse", "--verify", "--quiet", ref + "^{commit}") is not None


def _is_ancestor(root: Path, commit: str, ref: str) -> bool:
    return git(root, "merge-base", "--is-ancestor", commit, ref) is not None


def default_branch(root: Path) -> Optional[str]:
    """origin's HEAD branch, else main, master, trunk or develop, whichever exists."""
    head = (git(root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD") or "").strip()
    if "/" in head:
        return head.split("/", 1)[1]
    return next((name for name in ("main", "master", "trunk", "develop") if _exists(root, f"refs/heads/{name}")), None)


def _targets(root: Path, into: str) -> Tuple[str, List[str]]:
    """The branch to merge into, and the refs to look in: the local branch and origin's copy."""
    name = into or default_branch(root) or ""
    refs = [ref for ref in (f"refs/heads/{name}", f"refs/remotes/origin/{name}") if name and _exists(root, ref)]
    return name, refs


def branch_ref(root: Path, name: str) -> Optional[str]:
    """The ref of a branch: local, else origin's, else any remote's."""
    for ref in (f"refs/heads/{name}", f"refs/remotes/origin/{name}"):
        if _exists(root, ref):
            return ref
    out = (git(root, "for-each-ref", "--format=%(refname)", f"refs/remotes/*/{name}") or "").split()
    return out[0] if out else None


def _own_commits(root: Path, branch: str, targets: List[str]) -> Optional[int]:
    """How many of the branch's commits a target lacks (the fewest, over the targets)."""
    counts = []
    for target in targets:
        out = (git(root, "rev-list", "--count", f"{target}..{branch}") or "").strip()
        if out.isdigit():
            counts.append(int(out))
    return min(counts) if counts else None


def _tip(root: Path, ref: str) -> str:
    return short(git(root, "rev-parse", ref) or "")


def _literal(text: str) -> str:
    """text as a POSIX extended regex that matches it literally."""
    return re.sub(r"([.\[\]()*+?{}|^$\\])", r"\\\1", text)


def _naming(name: str) -> str:
    """A regex for a branch name as a whole word ("owner/redesign" counts, "redesign-2" doesn't)."""
    return f"(^|[^A-Za-z0-9_.-]){_literal(name)}([^A-Za-z0-9_./-]|$)"


def _landed(root: Path, targets: List[str], since: str, pattern: str, merges_only: bool) -> Optional[str]:
    """The newest commit on a target since `since` whose message matches the extended regex."""
    for target in targets:
        args = ["log", target, f"--since={since} 00:00", "-E", "-i", f"--grep={pattern}", "--format=%H", "-n", "1"]
        if merges_only:
            args.insert(2, "--merges")
        out = (git(root, *args) or "").split()
        if out:
            return short(out[0])
    return None


def _merge_commit(root: Path, branch: str, target: str) -> str:
    """The commit that brought the branch into the target: the first merge after it, or its tip."""
    out = (git(root, "rev-list", "--ancestry-path", "--merges", "--reverse", f"{branch}..{target}") or "").split()
    return short(out[0]) if out else _tip(root, branch)


def _squashed(root: Path, commit: str, targets: List[str], since: str) -> Optional[str]:
    """A commit on a target that carries the branch's whole change, as a squash merge makes."""
    for target in targets:
        base = (git(root, "merge-base", target, commit) or "").strip()
        diff = git(root, "diff", "--no-color", "--no-ext-diff", base, commit) if base else None
        if not diff or len(diff) > 2_000_000:
            continue
        want = (git_input(root, diff, "patch-id", "--stable") or "").split()
        log = git(root, "log", "-p", "--no-color", "--no-ext-diff", "--no-merges", f"--since={since} 00:00",
                  "-n", "100", f"{base}..{target}")
        if not want or not log or len(log) > 10_000_000:
            continue
        for line in (git_input(root, log, "patch-id", "--stable") or "").splitlines():
            parts = line.split()
            if len(parts) == 2 and parts[0] == want[0]:
                return short(parts[1])
    return None


def _rebased(root: Path, branch: str, targets: List[str]) -> bool:
    """Every commit of the branch has an equal one on a target, as a rebase merge makes."""
    for target in targets:
        marks = [line[:1] for line in (git(root, "cherry", target, branch) or "").splitlines() if line.strip()]
        if marks and all(m == "-" for m in marks):
            return True
    return False


# ---------------------------------------------------------------- when a rule is kept

def snapshot(root: Path, until: Dict[str, object]) -> Dict[str, object]:
    """What a merged condition records when the rule is kept: the branch's own commits and tip."""
    name = str(until.get("merged") or "")
    if not name or name.startswith("#"):
        return {}
    _, targets = _targets(root, str(until.get("into") or ""))
    branch = branch_ref(root, name)
    own = _own_commits(root, branch, targets) if branch and targets else None
    if not own or branch is None:
        return {"own_commits_when_said": 0}
    return {"own_commits_when_said": own, "tip_seen": _tip(root, branch)}


def present(root: Path, spec: str) -> Optional[bool]:
    """Is the path, glob or text there now? None when it can't be told."""
    spec = spec.strip().strip("`").strip()
    path, sep, text = spec.partition(": ")
    text = text.strip().strip("`").strip()
    if sep and text and ("/" in path or "." in path or (root / path).exists()):
        file = root / path.strip().strip("`").lstrip("/")
        if not file.is_file():
            return False
        return text in file.read_text(encoding="utf-8", errors="replace")
    rel = spec.lstrip("/")
    while rel.startswith("./"):
        rel = rel[2:]
    if not rel:
        return None
    if globs.has_glob(rel):
        return globs.any_match(rel, tracked_files(root))
    if (root / rel).exists():
        return True
    name = rel.rstrip("/").rsplit("/", 1)[-1]
    if "/" in rel or name.rsplit(".", 1)[-1].lower() in FILE_ENDINGS:
        return False
    if git(root, "rev-parse", "--git-dir") is None:
        return None
    out = git(root, "grep", "--untracked", "-I", "-F", "-w", "-l", "-e", rel, "--", ".",
              ":(exclude,glob)**/CLAUDE.md", ":(exclude,glob)**/CLAUDE.local.md", ":(exclude,glob)**/AGENTS.md",
              ":(exclude,glob).claude/**")
    return bool(out and out.strip())


def already_met(root: Path, until: Dict[str, object]) -> str:
    """Why a new condition would end its rule at once (empty when it wouldn't)."""
    for key, want in (("exists", True), ("gone", False)):
        if until.get(key) and present(root, str(until[key])) == want:
            state = "already exists" if want else "is already gone (nothing in the project matches it)"
            hint = "" if want else " For text inside one file, write \"path: text\"."
            return f"`{until[key]}` {state}, so the rule would end at once. Check the path or the text.{hint}"
    return ""


# ---------------------------------------------------------------- the conditions

def _merged(root: Path, entry: Entry, until: Dict[str, object], thorough: bool) -> Tuple[Optional[str], bool]:
    """(why it ended, or None; whether the condition's own bookkeeping changed)."""
    name = str(until["merged"]).strip()
    since = str(entry.get("said_on") or today())
    target_name, targets = _targets(root, str(until.get("into") or ""))
    if not targets:
        return None, False
    pr = re.fullmatch(r"#(\d+)", name)
    if pr:
        number = pr.group(1)
        sha = _landed(root, targets, since, f"(pull request #{number}([^0-9]|$)|\\(#{number}\\))", merges_only=False)
        return (f"{name} was merged into {target_name} in {sha}" if sha else None), False

    branch = branch_ref(root, name)
    tip_seen = str(until.get("tip_seen") or "")
    if branch is None:  # deleted
        if tip_seen and any(_is_ancestor(root, tip_seen, t) for t in targets):
            return f"`{name}` was merged into {target_name} and deleted", False
        sha = _landed(root, targets, since, _naming(name), merges_only=True)
        if sha is None and thorough and tip_seen and _exists(root, tip_seen):
            sha = _squashed(root, tip_seen, targets, since)
        return (f"`{name}` was merged into {target_name} in {sha}" if sha else None), False

    own = _own_commits(root, branch, targets)
    if own is None:
        return None, False
    if own > 0:
        changed = False
        if not until.get("own_commits_seen") or not (tip_seen and _is_ancestor(root, tip_seen, branch)):
            until["own_commits_seen"] = max(own, int(until.get("own_commits_seen") or 0))
            until["tip_seen"] = _tip(root, branch)  # first seen, or the branch was rewritten since
            changed = True
        if not thorough:
            return None, changed
        if _rebased(root, branch, targets):
            return f"`{name}` was rebased onto {target_name}", changed
        sha = _squashed(root, branch, targets, since)
        return (f"`{name}` was squash-merged into {target_name} in {sha}" if sha else None), changed
    if int(until.get("own_commits_when_said") or 0) or int(until.get("own_commits_seen") or 0):
        return f"`{name}` was merged into {target_name} in {_merge_commit(root, branch, targets[0])}", False
    sha = _landed(root, targets, since, _naming(name), merges_only=True)
    return (f"`{name}` was merged into {target_name} in {sha}" if sha else None), False


def _met(root: Path, entry: Entry, until: Dict[str, object], now: str, thorough: bool) -> Tuple[Optional[str], bool]:
    if until.get("date") and now > str(until["date"]):
        return f"its end date, {until['date']}, has passed", False
    changed = False
    if until.get("merged"):
        reason, changed = _merged(root, entry, until, thorough)
        if reason:
            return reason, changed
    for key, want in (("exists", True), ("gone", False)):
        if until.get(key) and present(root, str(until[key])) == want:
            return (f"`{until[key]}` now exists" if want else f"`{until[key]}` is gone"), changed
    return None, changed


# ---------------------------------------------------------------- ending

@dataclass
class Report:
    ended: List[Tuple[Entry, str, str]] = field(default_factory=list)  # (entry, why, file its line left)
    reviews: List[Entry] = field(default_factory=list)                # manual conditions due for a review
    changed: bool = False                                              # the ledger needs saving

    def notes(self) -> List[str]:
        notes = []
        for entry, why, where in self.ended:
            removed = f" Its line was removed from {where}." if where else ""
            notes.append(f"Rule ended: {why}, so \"{entry.get('text')}\" no longer applies.{removed} "
                         "Tell the user in one line.")
        for entry in self.reviews:
            until = entry.get("until") or {}
            notes.append(f"Review due: `{entry.get('id')}` (\"{entry.get('text')}\") was kept on {entry.get('said_on')} "
                         f"until {until.get('manual')}. Ask the user once whether it still holds; if it doesn't, "
                         "end it with the end tool.")
        return notes

    def notice(self) -> str:
        return "; ".join(f"rule `{entry.get('id')}` ended: {why}" for entry, why, _ in self.ended)


def _close(root: Path, entry: Entry, why: str, cache: Dict[str, List[Line]]) -> str:
    line = instructions.locate(root, entry, cache)
    where = ""
    if line is not None:
        instructions.remove_at(root, line.file, line.lineno)
        cache.pop(line.file, None)  # its line numbers moved
        where = line.file
    entry.update(status="ended", ended_on=today(), ended_because=why)
    entry.setdefault("history", []).append({"on": today(), "event": "ended", "why": why})
    return where


def check(root: Path, ledger: Ledger, thorough: bool = True) -> Report:
    """Check every active rule that has an end condition, and end the ones that are met.

    thorough also looks for squash and rebase merges (a few more git calls); the check that
    runs on every prompt skips it."""
    report = Report()
    now = today()
    cache: Dict[str, List[Line]] = {}
    for entry in ledger.active():
        until = entry.get("until")
        if not isinstance(until, dict):
            continue
        why, changed = _met(root, entry, until, now, thorough)
        report.changed = report.changed or changed
        if why:
            report.ended.append((entry, why, _close(root, entry, why, cache)))
            report.changed = True
        elif until.get("manual") and str(until.get("review") or "9999") <= now and not until.get("review_asked"):
            until["review_asked"] = now
            report.reviews.append(entry)
            report.changed = True
    return report


def pending(ledger: Ledger) -> bool:
    """Is any active rule waiting on an end condition?"""
    return any(isinstance(e.get("until"), dict) for e in ledger.active())
