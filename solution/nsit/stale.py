"""Catch lines that point at something gone: a moved or deleted path, or a package script or
make target that no longer exists.

Lines are read from every CLAUDE.md and CLAUDE.local.md in the project, from .claude/rules
(their lines and their `paths:` globs) and from the ledger's own rules.

- A path git saw renamed (in a commit, or staged with git mv) is fixed in place, whoever wrote
  the line. A plugin line keeps its old text in the ledger's history. The user is told.
- A deleted path, a missing script or a missing make target: Claude gets the exact one-line
  edit to propose when one replacement is likely (the only file with the same name, the
  closest script or target), and a plain report when none is. It never guesses.
- A dependency or a name in the code (in backticks) that git history shows was removed, and
  is gone now: reported only. A line that says not to use it ("date-fns, not `moment`") is
  left alone: it guards against it coming back.
- A path git never had is left alone: it may be planned, generated or forbidden. So is one
  git ignores, a name that never was in the code, and anything in a fenced code block except
  commands.

Each run stops after about a second.
"""

from __future__ import annotations

import difflib
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Dict, Iterable, Iterator, List, Optional, Set, Tuple

from . import globs, instructions
from .ends import FILE_ENDINGS, short
from .ledger import Entry, Ledger
from .project import RULES_REL, busy, git, git_input, relpath, today, tracked_files

BUDGET = 1.0  # seconds a run may take
MAX_TOLD = 5  # findings of each sort told at once

_SPAN = re.compile(r"`([^`\n]+)`")
_BARE_PATH = re.compile(r"(?<![\w@:/.`~$-])((?:\./)?[\w.-]+(?:/[\w.-]+)+/?)")
_RUNNER = re.compile(r"(?<![\w./-])(npm|pnpm|yarn|bun)\s+(?:(run(?:-script)?)\s+)?([A-Za-z0-9](?:[\w:.-]*\w)?)")
_MAKE = re.compile(r"(?<![\w./-])make((?:\s+(?:-\S+|[A-Za-z_]\w*=\S*))*)\s+(\w(?:[\w./-]*\w)?)")
_FENCE = re.compile(r"^\s*(```|~~~)")
_MOVE = re.compile(r"^\s*(?:git\s+)?(?:mv|rm)\s")
_SHELL_COMMENT = re.compile(r"(?:^|\s)#.*$")
_NOT_A_PATH = re.compile(r"[*?\[{<>$|\\=@~`]|://")
_DEP_NAME = re.compile(r"^@?[a-z0-9][a-z0-9._-]*(?:/[a-z0-9._-]+)?$")
_CODE_NAME = re.compile(r"^(?:[A-Za-z_$][\w$]*\.)*[A-Za-z_$][\w$]*(?:\(\))?$")
_SAYS_NOT_BEFORE = re.compile(r"\b(?:not|never|no|no longer|instead of|rather than|avoid|don't|do not|over|from|"
                              r"replac\w*|migrat\w*|remov\w*|drop\w*|deprecat\w*|ban\w*|forbid\w*|without|"
                              r"stop\w*)\b[^`]*$", re.I)
_SAYS_NOT_AFTER = re.compile(r"^\s*(?:is|are|was|were|has been|have been)?\s*(?:banned|deprecated|removed|gone|"
                             r"forbidden|not allowed|no longer)\b", re.I)
# A line that says a command can't work here: "`npm test` fails", "there is no `make test`", "not `npm start`".
_CMD_NOT_BEFORE = re.compile(r"\b(?:not|never|no|no longer|instead of|rather than|avoid|don't|do not|without)\b[^`]*$",
                             re.I)
_CMD_FAILS_AFTER = re.compile(r"^\s*,?\s*(?:which\s+|that\s+|always\s+|still\s+)?(?:fails|failed|errors|breaks|"
                              r"is broken|doesn't work|does not work|won't work|will not work|can't work|cannot work|"
                              r"is missing|isn't there|doesn't exist|does not exist|has no|have no)\b", re.I)
_MANIFESTS = (":(glob)**/package.json", ":(glob)**/requirements*.txt", ":(glob)**/pyproject.toml",
              ":(glob)**/Pipfile", ":(glob)**/Gemfile", ":(glob)**/go.mod", ":(glob)**/Cargo.toml")
_NOT_CODE = (":(exclude,glob)**/*.md", ":(exclude,glob)**/*.mdx", ":(exclude,glob).claude/**")
_BARE_FILES = {"Makefile", "GNUmakefile", "Dockerfile", "Gemfile", "Procfile", "Rakefile", "Justfile", "justfile",
               "Brewfile", "Jenkinsfile", "Vagrantfile", "CODEOWNERS", "LICENSE"}

# `pnpm X` and `yarn X` run script X unless X is one of their own commands.
_PNPM = set("add audit bin c config create dedupe deploy dlx doctor env exec fetch help i import init install "
            "install-test it licenses link list ln ls outdated pack patch patch-commit patch-remove prune publish "
            "rb rebuild recursive remove rm root run server setup store un uninstall unlink up update upgrade "
            "why".split())
_YARN = set("add audit autoclean bin cache check config constraints create dedupe dlx exec explain global help "
            "import info init install licenses link list login logout node npm outdated owner pack patch plugin "
            "policies publish rebuild remove run search set stage tag team unlink unplug up upgrade "
            "upgrade-interactive version versions why workspace workspaces".split())
_SCRIPT_ALIASES = {"t": "test", "tst": "test", "test": "test", "start": "start", "stop": "stop", "restart": "restart"}


# ---------------------------------------------------------------- findings

@dataclass
class Finding:
    file: str           # the file of the line, or "ledger" for the ledger's own rules
    lineno: int         # 0 in the ledger
    kind: str           # path, glob, script, target
    old: str            # what the line names
    new: str = ""       # the replacement, if there is one
    certain: bool = False
    how: str = ""       # "renamed in a1b2c3d4e5f6", "the only file with that name", ...
    problem: str = ""   # what is wrong, for findings that aren't fixed
    before: str = ""
    after: str = ""
    entry_id: str = ""
    fixed: bool = False

    @property
    def key(self) -> str:
        return f"{self.file}|{self.kind}|{self.old}"

    @property
    def where(self) -> str:
        if self.file == "ledger":
            return f"the ledger rule `{self.entry_id}`"
        return f"{self.file}:{self.lineno}"


@dataclass
class Result:
    fixed: List[Finding] = field(default_factory=list)
    proposals: List[Finding] = field(default_factory=list)
    reports: List[Finding] = field(default_factory=list)
    changed: bool = False  # the ledger needs saving

    def keys(self) -> List[str]:
        return [f.key for f in self.proposals + self.reports]

    def notes(self) -> List[str]:
        notes = []
        if self.fixed:
            items = "; ".join(f"{f.where} now names `{f.new}` (was `{f.old}`, {f.how})" for f in self.fixed[:MAX_TOLD])
            notes.append(f"Updated lines that named a moved path: {items}. Tell the user in one line.")
        for f in self.proposals[:MAX_TOLD]:
            how = ("replace the rule with remember (replaces: its id)" if f.file == "ledger"
                   else "make it only if they agree")
            notes.append(f"{f.where} names `{f.old}`, but {f.problem}; the likely replacement is `{f.new}` "
                         f"({f.how}). Propose this one-line edit to the user, and {how}:\n"
                         f"  before: {f.before}\n  after:  {f.after}")
        for f in self.reports[:MAX_TOLD]:
            notes.append(f"{f.where} names `{f.old}`, but {f.problem}, and nothing clearly replaces it. "
                         "Tell the user; don't guess a replacement.")
        return notes

    def notice(self) -> str:
        return "; ".join(f"updated `{f.old}` to `{f.new}` in {f.where}" for f in self.fixed[:MAX_TOLD])


def _swap(text: str, old: str, new: str) -> str:
    """Replace the path `old` in text, as a whole path (or the folder at the start of a longer one)."""
    old, new = old.rstrip("/"), new.rstrip("/")
    return re.sub(r"(?<![\w.-])(?<![\w-]/)" + re.escape(old) + r"(?![\w-]|\.\w)", lambda _: new, text)


# ---------------------------------------------------------------- reading the lines

def _instruction_files(root: Path, tracked: List[str]) -> List[str]:
    files = [relpath(root, p) for p in instructions.instruction_files(root)]
    if (root / "CLAUDE.local.md").is_file():
        files.append("CLAUDE.local.md")
    for rel in tracked:
        name = rel.rsplit("/", 1)[-1]
        if "/" in rel and name in ("CLAUDE.md", "CLAUDE.local.md") and not rel.startswith(".claude/") \
                and "node_modules/" not in rel and (root / rel).is_file():
            files.append(rel)
    return list(dict.fromkeys(files))


def _body(lines: List[str], start: int) -> Iterator[Tuple[int, str, bool]]:
    """(line number, line, inside a code block) for the lines worth reading: no HTML comments."""
    in_code = in_comment = False
    for i in range(start, len(lines)):
        raw = lines[i]
        if _FENCE.match(raw):
            in_code = not in_code
            continue
        s = raw.strip()
        if not in_code:
            if in_comment:
                in_comment = "-->" not in s
                continue
            if s.startswith("<!--"):
                in_comment = "-->" not in s
                continue
        if s:
            yield i + 1, raw, in_code


def _names(raw: str) -> List[str]:
    """Single words in backticks that may name a dependency or code, unless the line says not to use them."""
    found = []
    for span in _SPAN.finditer(raw):
        word = span.group(1).strip()
        if not word or " " in word or _SAYS_NOT_BEFORE.search(raw[max(0, span.start() - 40):span.start()]) \
                or _SAYS_NOT_AFTER.match(raw[span.end():]):
            continue
        found.append(word)
    return found


def _is_code_name(word: str) -> bool:
    bare = word[:-2] if word.endswith("()") else word
    return bool(_CODE_NAME.match(word)) and len(bare) >= 4 and (
        word.endswith("()") or re.search(r"[a-z][A-Z]", bare) is not None
        or re.search(r"[A-Za-z]_[A-Za-z]", bare) is not None)


def _word_in(word: str, text: str) -> bool:
    return re.search(r"(?<![\w$@/.-])" + re.escape(word) + r"(?![\w$/-]|\.\w)", text) is not None


def _prose(raw: str) -> Tuple[List[Tuple[str, bool]], List[str]]:
    """Words that may be paths (with whether they sat in backticks), and command texts."""
    words: List[Tuple[str, bool]] = []
    commands: List[str] = []
    for span in _SPAN.finditer(raw):
        commands.append(span.group(1))
        if not _MOVE.match(span.group(1)):  # `git mv a b` names the old path on purpose
            words.extend((w, True) for w in span.group(1).split())
    rest = _SPAN.sub(" ", raw)
    words.extend((m.group(1), False) for m in _BARE_PATH.finditer(rest))
    commands.extend(m.group(0) for m in _RUNNER.finditer(rest) if m.group(2))  # bare text: only "npm run x"
    return words, commands


def _says_it_fails(raw: str, command: str, entry: Optional[Entry] = None) -> bool:
    """Does the line say this command can't work here? A lesson about a missing script names that
    script on purpose: that is what it is about, not a sign the line went stale."""
    if entry is not None and entry.get("kind") == "lesson" and str(entry.get("on") or "").strip() == command.strip():
        return True
    at, size = raw.find(f"`{command}`"), len(command) + 2
    if at < 0:
        at, size = raw.find(command), len(command)
    if at < 0:
        return False
    return bool(_CMD_NOT_BEFORE.search(raw[max(0, at - 40):at]) or _CMD_FAILS_AFTER.match(raw[at + size:]))


def _is_file_name(name: str) -> bool:
    if name in _BARE_FILES:
        return True
    if "." in name.strip("."):
        return name.rsplit(".", 1)[-1].lower() in FILE_ENDINGS
    return name.startswith(".") and len(name) > 2  # .env, .nvmrc


def clean_path(word: str, in_span: bool) -> Optional[str]:
    """The project path a word names, or None. Bare words count only with a folder in them."""
    if not word or _NOT_A_PATH.search(word):
        return None
    path = word.strip("\"'(),;!").rstrip(".:")
    path = re.sub(r":\d+(?::\d+)?$", "", path)  # file.ts:42
    while path.startswith("./"):
        path = path[2:]
    if not path or path.startswith(("/", "../", "-")):
        return None
    name = path.rstrip("/").rsplit("/", 1)[-1]
    if not name.strip("."):
        return None
    if "/" in path:
        return path if (path.endswith("/") or _is_file_name(name) or in_span) else None
    return path if in_span and _is_file_name(name) else None


def _static_prefix(glob: str) -> str:
    parts = []
    for part in glob.strip("/").split("/"):
        if globs.has_glob(part):
            break
        parts.append(part)
    return "/".join(parts)


# ---------------------------------------------------------------- git history

class _History:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._renames: Optional[Dict[str, Tuple[str, str]]] = None

    def renames(self) -> Dict[str, Tuple[str, str]]:
        """old path -> (new path, short commit; "" when only staged), newest rename first."""
        if self._renames is None:
            self._renames = {}
            self._read(git(self.root, "-c", "core.quotePath=false", "diff", "--cached", "-M", "--name-status",
                           "--diff-filter=R") or "")
            self._read(git(self.root, "-c", "core.quotePath=false", "log", "-M", "--diff-filter=R",
                           "--name-status", "--format=%x01%H", "-n", "300", "HEAD") or "")
        return self._renames

    def _read(self, out: str) -> None:
        assert self._renames is not None
        commit = ""
        for line in out.splitlines():
            if line.startswith("\x01"):
                commit = short(line[1:])
                continue
            parts = line.split("\t")
            if len(parts) == 3 and parts[0].startswith("R") and parts[1] not in self._renames:
                self._renames[parts[1]] = (parts[2], commit)

    def renamed(self, path: str) -> Optional[Tuple[str, str]]:
        """Where a missing file or folder went, if git saw it renamed: (new path, commit)."""
        renames = self.renames()
        if path in renames:
            return renames[path]
        prefix = path + "/"
        targets: Dict[str, str] = {}
        for old, (new, commit) in renames.items():
            rest = old[len(prefix):] if old.startswith(prefix) else ""
            if rest and new.endswith("/" + rest):
                targets.setdefault(new[: -len(rest) - 1], commit)
        return next(iter(targets.items())) if len(targets) == 1 else None

    def removed(self, words: Set[str], pathspecs: Tuple[str, ...], timeout: float,
                regex: str = "") -> Dict[str, str]:
        """Which words a recent commit took out of the given files: word -> short commit (the newest)."""
        args = ["log", "-n", "300", "--no-color", "--no-ext-diff", "--format=%x01%H", "-p"]
        if regex:
            args.append(f"-G{regex}")
        out = git(self.root, *args, "HEAD", "--", *pathspecs, timeout=max(timeout, 0.1)) or ""
        found: Dict[str, str] = {}
        commit = ""
        for line in out.splitlines():
            if line.startswith("\x01"):
                commit = short(line[1:])
            elif line.startswith("-") and not line.startswith("---"):
                for word in words:
                    if word not in found and word in line and _word_in(word, line):
                        found[word] = commit
        return found

    def gone(self, path: str) -> str:
        """How a path that git had went away ("deleted in ..."), or "" if git never had it."""
        out = (git(self.root, "log", "-1", "--no-renames", "--diff-filter=D", "--format=%H", "HEAD", "--", path)
               or "").strip()
        if out:
            return f"it was deleted in {short(out)}"
        if git(self.root, "cat-file", "-e", f"HEAD:{path}") is not None:
            return "it was deleted (not committed yet)"
        return ""


# ---------------------------------------------------------------- the scan

class _Scan:
    def __init__(self, root: Path, tracked: List[str], deadline: float) -> None:
        self.root = root
        self.tracked = tracked
        self.deadline = deadline
        self.history = _History(root)
        self.findings: List[Finding] = []
        self._seen: Set[Tuple[str, int, str]] = set()
        self._dirs: Optional[Set[str]] = None
        self._scripts: Optional[Tuple[Set[str], List[str], Set[str]]] = None
        self._scripts_read = False
        self._targets: Dict[str, Optional[Tuple[Set[str], bool]]] = {}

    def late(self) -> bool:
        return time.monotonic() > self.deadline

    def add(self, finding: Finding) -> None:
        mark = (finding.file, finding.lineno, finding.entry_id + "|" + finding.old)
        if mark not in self._seen:
            self._seen.add(mark)
            self.findings.append(finding)

    def exists(self, path: str) -> bool:
        return (self.root / path.rstrip("/")).exists()

    def dirs(self) -> Set[str]:
        if self._dirs is None:
            self._dirs = {str(p) for t in self.tracked for p in PurePosixPath(t).parents if str(p) != "."}
        return self._dirs

    # -------------------------------------------------- paths

    def follow(self, path: str) -> Optional[Tuple[str, str]]:
        """Where git says a missing path went, if it still exists there: (new path, how)."""
        current, how = path.rstrip("/"), ""
        for _ in range(5):
            hop = self.history.renamed(current)
            if hop is None:
                return None
            current, commit = hop
            how = how or (f"renamed in {commit}" if commit else "renamed with git mv, not committed yet")
            if self.exists(current):
                return current + ("/" if path.endswith("/") else ""), how
        return None

    def same_name(self, path: str) -> Optional[str]:
        """The only file (or folder) in the project with the same name, if there is exactly one."""
        name = path.rstrip("/").rsplit("/", 1)[-1]
        if _is_file_name(name) and not path.endswith("/"):
            hits = [t for t in self.tracked if t.rsplit("/", 1)[-1] == name]
        else:
            hits = [d + "/" for d in self.dirs() if d.rsplit("/", 1)[-1] == name]
        return hits[0] if len(hits) == 1 else None

    def missing_path(self, file: str, lineno: int, raw: str, path: str, options: List[str], base: str,
                     entry_id: str = "") -> None:
        def as_written(new: str, option: str) -> str:
            if base and option != path and new.startswith(base + "/"):
                return new[len(base) + 1:]
            return new

        for option in options:
            moved = self.follow(option)
            if moved:
                new = as_written(moved[0], option)
                self.add(Finding(file, lineno, "path", path, new, certain=True, how=moved[1], before=raw,
                                 after=_swap(raw, path, new), entry_id=entry_id))
                return
        for option in options:
            problem = self.history.gone(option.rstrip("/"))
            if not problem:
                continue
            other = self.same_name(option)
            if other:
                new = as_written(other, option)
                self.add(Finding(file, lineno, "path", path, new, how="the only one with that name in the project",
                                 problem=problem, before=raw, after=_swap(raw, path, new), entry_id=entry_id))
            else:
                self.add(Finding(file, lineno, "path", path, problem=problem, entry_id=entry_id))
            return

    def glob(self, file: str, lineno: int, raw: str, pattern: str, entry_id: str = "") -> None:
        pattern = pattern.strip().strip("'\"")
        rel = pattern.lstrip("/")
        if not rel or (globs.any_match(pattern, self.tracked) if globs.has_glob(rel) else self.exists(rel)):
            return
        prefix = _static_prefix(rel)
        if not prefix or self.exists(prefix) or self.late():
            return
        moved = self.follow(prefix)
        if moved:
            new = pattern.replace(prefix, moved[0].rstrip("/"), 1)
            if globs.any_match(new, self.tracked) or self.exists(new.lstrip("/")):
                self.add(Finding(file, lineno, "glob", pattern, new, certain=True, how=moved[1], before=raw,
                                 after=raw.replace(pattern, new, 1), entry_id=entry_id))
                return
        gone = self.history.gone(prefix)
        if gone:
            problem = f"it matches no file: `{prefix}` " + gone[len("it "):]
            self.add(Finding(file, lineno, "glob", pattern, problem=problem, entry_id=entry_id))

    # -------------------------------------------------- scripts and make targets

    def scripts(self) -> Optional[Tuple[Set[str], List[str], Set[str]]]:
        """(every package.json script, the root package.json's scripts, names that may be commands),
        or None when the project has no package.json."""
        if not self._scripts_read:
            self._scripts_read = True
            names: Set[str] = set()
            top: List[str] = []
            bins: Set[str] = set()
            files = [t for t in self.tracked if t.rsplit("/", 1)[-1] == "package.json" and "node_modules/" not in t]
            for rel in files[:200]:
                try:
                    data = json.loads((self.root / rel).read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(data, dict):
                    continue
                scripts = data.get("scripts") if isinstance(data.get("scripts"), dict) else {}
                names.update(scripts)
                if rel == "package.json":
                    top = list(scripts)
                for key in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
                    if isinstance(data.get(key), dict):
                        bins.update(name.rsplit("/", 1)[-1] for name in data[key])
            bin_dir = self.root / "node_modules" / ".bin"
            if bin_dir.is_dir():
                bins.update(p.name for p in bin_dir.iterdir())
            self._scripts = (names, top, bins) if files else None
        return self._scripts

    def command(self, file: str, lineno: int, raw: str, text: str, base: str, entry_id: str = "") -> None:
        for m in _RUNNER.finditer(text):
            tool, run, name = m.group(1), m.group(2), m.group(3)
            if not run:
                if tool == "bun" or (tool == "npm" and name not in _SCRIPT_ALIASES):
                    continue
                if tool in ("pnpm", "yarn") and name in (_PNPM if tool == "pnpm" else _YARN):
                    continue
                name = _SCRIPT_ALIASES.get(name, name)
            known = self.scripts()
            if known is None or name in known[0]:
                continue
            names, top, bins = known
            closest = difflib.get_close_matches(name, top or sorted(names), n=1, cutoff=0.6)
            if not run and tool != "npm" and (name in bins or not (":" in name or closest)):
                continue  # `pnpm eslint` runs a package's command
            problem = f"no package.json has a script `{name}`"
            if closest:
                old_cmd = m.group(0)
                if tool == "npm" and not run:  # `npm test:unit` isn't a command; `npm run test:unit` is
                    new_cmd = f"npm run {closest[0]}"
                else:
                    new_cmd = old_cmd[: m.start(3) - m.start(0)] + closest[0] + old_cmd[m.end(3) - m.start(0):]
                self.add(Finding(file, lineno, "script", old_cmd, new_cmd, how="the closest script", problem=problem,
                                 before=raw, after=raw.replace(old_cmd, new_cmd, 1), entry_id=entry_id))
            else:
                self.add(Finding(file, lineno, "script", m.group(0), problem=problem, entry_id=entry_id))
        for m in _MAKE.finditer(text):
            if any(w.startswith("-") for w in m.group(1).split()):
                continue  # -C, -f: another folder or makefile
            target = m.group(2)
            known = self.make_targets(base)
            if known is None or target in known[0] or not known[1]:
                continue
            closest = difflib.get_close_matches(target, sorted(known[0]), n=1, cutoff=0.6)
            problem = f"the Makefile has no target `{target}`"
            if closest:
                old_cmd = m.group(0).strip()
                new_cmd = old_cmd[: len(old_cmd) - len(target)] + closest[0]
                self.add(Finding(file, lineno, "target", old_cmd, new_cmd, how="the closest target", problem=problem,
                                 before=raw, after=raw.replace(old_cmd, new_cmd, 1), entry_id=entry_id))
            else:
                self.add(Finding(file, lineno, "target", m.group(0).strip(), problem=problem, entry_id=entry_id))

    def names(self, items: List[Tuple[str, int, str, str, str]]) -> None:
        """Dependencies and code names: (file, line number, line, word, entry id). Reported only."""
        deps = [i for i in items if _DEP_NAME.match(i[3]) and not _is_file_name(i[3])]
        if deps and not self.late():
            current = self.manifests()
            if current is not None:
                gone = {i[3] for i in deps if not _word_in(i[3], current)}
                removed = self.history.removed(gone, _MANIFESTS, self.deadline - time.monotonic()) if gone else {}
                for file, lineno, raw, word, entry_id in deps:
                    if word in removed:
                        self.add(Finding(file, lineno, "dependency", word, entry_id=entry_id,
                                         problem=f"no dependency manifest lists it now (it was removed in {removed[word]})"))
        code = [i for i in items if _is_code_name(i[3])][:20]
        if not code or self.late() or git(self.root, "rev-parse", "--git-dir") is None:
            return
        names = {i[3][:-2] if i[3].endswith("()") else i[3] for i in code}
        args = ["grep", "-I", "-h", "-o", "-w", "-F"]
        for name in sorted(names):
            args += ["-e", name]
        present = set((git(self.root, *args, "--", ".", *_NOT_CODE) or "").split())
        gone = names - present
        if not gone or self.late():
            return
        pattern = "(^|[^A-Za-z0-9_$])(" + "|".join(re.escape(n).replace("\\_", "_") for n in sorted(gone)) + ")"
        removed = self.history.removed(gone, (".",) + _NOT_CODE, self.deadline - time.monotonic(), regex=pattern)
        for file, lineno, raw, word, entry_id in code:
            name = word[:-2] if word.endswith("()") else word
            if name in removed:
                self.add(Finding(file, lineno, "name", word, entry_id=entry_id,
                                 problem=f"it is no longer in the code (removed in {removed[name]})"))

    def manifests(self) -> Optional[str]:
        """The text of every dependency manifest in the project, or None when there is none."""
        names = ("package.json", "pyproject.toml", "Pipfile", "Gemfile", "go.mod", "Cargo.toml")
        files = [t for t in self.tracked if "node_modules/" not in t and (
            t.rsplit("/", 1)[-1] in names or re.match(r"^requirements[\w.-]*\.txt$", t.rsplit("/", 1)[-1]))]
        texts = []
        for rel in files[:200]:
            try:
                texts.append((self.root / rel).read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
        return "\n".join(texts) if files else None

    def make_targets(self, folder: str) -> Optional[Tuple[Set[str], bool]]:
        """(the targets of the folder's Makefile, whether that list is complete), or None without one."""
        if folder not in self._targets:
            found = next((self.root / folder / n for n in ("GNUmakefile", "makefile", "Makefile")
                          if (self.root / folder / n).is_file()), None)
            self._targets[folder] = _parse_makefile(instructions.read_lines(found)) if found else None
        return self._targets[folder]

    # -------------------------------------------------- everything

    def run(self, ledger: Optional[Ledger]) -> List[Finding]:
        paths: List[Tuple[str, int, str, str, List[str], str]] = []
        names: List[Tuple[str, int, str, str, str]] = []
        for file in _instruction_files(self.root, self.tracked):
            lines = instructions.read_lines(self.root / file)
            nested = file.rsplit("/", 1)[0] if "/" in file and not file.startswith(".claude/") else ""
            start = 0
            owners = _owners(self.root, ledger, file)
            if file.startswith(RULES_REL + "/"):
                patterns, start = instructions.frontmatter_paths(lines)
                for pattern in patterns or []:
                    lineno = next((i + 1 for i in range(1, max(start - 1, 1)) if pattern in lines[i]), 0)
                    if lineno:
                        self.glob(file, lineno, lines[lineno - 1], pattern)
            for lineno, raw, code in _body(lines, start):
                if code:
                    self.command(file, lineno, raw, _SHELL_COMMENT.sub("", raw), nested)
                    continue
                words, commands = _prose(raw)
                names.extend((file, lineno, raw, word, "") for word in _names(raw))
                for command in commands:
                    if not _says_it_fails(raw, command, owners.get(lineno)):
                        self.command(file, lineno, raw, command, nested)
                for word, in_span in words:
                    path = clean_path(word, in_span)
                    if path:
                        options = [f"{nested}/{path}", path] if nested else [path]
                        paths.append((file, lineno, raw, path, options, nested))
        for entry in (ledger.active() if ledger is not None else []):
            if entry.get("home") != "ledger":
                continue
            text = str(entry.get("text") or "")
            for pattern in (entry.get("where") or {}).get("paths") or []:
                self.glob("ledger", 0, text, str(pattern), entry_id=str(entry.get("id")))
            words, commands = _prose(text)
            names.extend(("ledger", 0, text, word, str(entry.get("id"))) for word in _names(text))
            for command in commands:
                if not _says_it_fails(text, command, entry):
                    self.command("ledger", 0, text, command, "", str(entry.get("id")))
            for word, in_span in words:
                path = clean_path(word, in_span)
                if path:
                    paths.append(("ledger:" + str(entry.get("id")), 0, text, path, [path], ""))

        missing = [p for p in paths if not any(self.exists(o) for o in p[4])]
        ignored = self.ignored({o.rstrip("/") for p in missing for o in p[4]})
        for file, lineno, raw, path, options, nested in missing:
            if self.late():
                break
            if any(o.rstrip("/") in ignored for o in options):
                continue
            entry_id = file[len("ledger:"):] if file.startswith("ledger:") else ""
            self.missing_path("ledger" if entry_id else file, lineno, raw, path, options, nested, entry_id)
        self.names(names)
        return self.findings

    def ignored(self, paths: Set[str]) -> Set[str]:
        if not paths:
            return set()
        out = git_input(self.root, "\n".join(sorted(paths)) + "\n", "check-ignore", "--stdin") or ""
        return {line.strip() for line in out.splitlines() if line.strip()}


def _parse_makefile(lines: List[str]) -> Tuple[Set[str], bool]:
    targets: Set[str] = set()
    complete = True
    in_define = False
    for line in lines:
        if line.startswith("\t"):
            continue
        s = line.split("#", 1)[0].strip()
        if in_define:
            in_define = not s.startswith("endef")
            continue
        if s.startswith("define ") or s == "define":
            in_define = True
            continue
        if re.match(r"^-?s?include\s", s):
            complete = False
            continue
        if re.match(r"^(?:export\s+|override\s+)?[\w.-]+\s*(?::{1,3}=|[?+!]?=)", s):
            continue
        m = re.match(r"^([^:=]+?)\s*::?(?!=)", s)
        if not m:
            continue
        for target in m.group(1).split():
            if "$" in target or "%" in target:
                complete = False
            elif not target.startswith("."):
                targets.add(target)
    return targets, complete


# ---------------------------------------------------------------- fixing

def _owners(root: Path, ledger: Optional[Ledger], file: str) -> Dict[int, Entry]:
    """The ledger entry behind each plugin line of a file, by line number."""
    owners: Dict[int, Entry] = {}
    if ledger is None:
        return owners
    cache: Dict[str, list] = {}
    for entry in ledger.active():
        if entry.get("home") == file:
            line = instructions.locate(root, entry, cache)
            if line is not None:
                owners[line.lineno] = entry
    return owners


def _note_fix(entry: Entry, finding: Finding, was: object) -> None:
    entry.setdefault("history", []).append(
        {"on": today(), "event": f"followed a moved path: `{finding.old}` is now `{finding.new}`", "was": was})


def _fix_entry_text(entry: Entry, finding: Finding) -> bool:
    was = entry.get("text")
    text = _swap(str(entry.get("text") or ""), finding.old, finding.new)
    why = _swap(str(entry.get("why") or ""), finding.old, finding.new)
    if (text, why) == (entry.get("text"), entry.get("why") or ""):
        return False
    entry["text"], entry["why"] = text, why
    _note_fix(entry, finding, was)
    return True


def _fix_entry_paths(ledger: Optional[Ledger], finding: Finding) -> bool:
    changed = False
    for entry in (ledger.active() if ledger is not None else []):
        paths = (entry.get("where") or {}).get("paths")
        if isinstance(paths, list) and finding.old in paths:
            was = list(paths)
            entry["where"]["paths"] = [finding.new if p == finding.old else p for p in paths]
            _note_fix(entry, finding, was)
            changed = True
    return changed


def _apply(root: Path, ledger: Optional[Ledger], fixes: List[Finding]) -> bool:
    """Make the certain fixes. Returns whether the ledger changed."""
    changed = False
    by_file: Dict[str, List[Finding]] = {}
    for finding in sorted(fixes, key=lambda f: -len(f.old)):  # a file before the folder it is in
        by_file.setdefault(finding.file, []).append(finding)
    for file, items in by_file.items():
        if file == "ledger":
            for finding in items:
                entry = ledger.get(finding.entry_id) if ledger is not None else None
                if entry is None:
                    continue
                done = _fix_entry_paths(ledger, finding) if finding.kind == "glob" else _fix_entry_text(entry, finding)
                finding.fixed = done
                changed = changed or done
            continue
        owners = _owners(root, ledger, file)
        lines = instructions.read_lines(root / file)
        for finding in items:
            i = finding.lineno - 1
            if not 0 <= i < len(lines):
                continue
            new_line = (lines[i].replace(finding.old, finding.new, 1) if finding.kind == "glob"
                        else _swap(lines[i], finding.old, finding.new))
            if new_line == lines[i]:
                continue
            lines[i] = new_line
            finding.fixed = True
            if finding.kind == "glob":
                changed = _fix_entry_paths(ledger, finding) or changed
            elif finding.lineno in owners:
                changed = _fix_entry_text(owners[finding.lineno], finding) or changed
        if any(f.fixed for f in items):
            instructions.write_lines(root / file, lines)
    return changed


def findings(root: Path, ledger: Optional[Ledger]) -> List[Finding]:
    """Every stale anchor, fixing nothing: for the tidy report."""
    if busy(root):
        return []
    return _Scan(root, tracked_files(root), time.monotonic() + BUDGET).run(ledger)


def check(root: Path, ledger: Optional[Ledger], told: Iterable[str] = ()) -> Result:
    """Scan, fix what is certain, and return what to tell (leaving out findings already told)."""
    result = Result()
    if busy(root):
        return result
    scan = _Scan(root, tracked_files(root), time.monotonic() + BUDGET)
    findings = scan.run(ledger)
    certain = [f for f in findings if f.certain]
    result.changed = _apply(root, ledger, certain)
    result.fixed = [f for f in certain if f.fixed]
    told = set(told)
    for finding in findings:
        if not finding.certain and finding.key not in told:
            (result.proposals if finding.new else result.reports).append(finding)
    return result
