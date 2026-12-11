"""Learning from what went wrong: a failed command, the fix that follows, and the lesson kept from them.

A failed Bash command is noted in the session scratch: its signature (`npm test`, without values), its
exit code, what kind of error it was (`missing script`) and one scrubbed line of the error. The raw
command is never kept, and of its output only that line. When a different command that does the same
job works soon after, Claude is nudged to keep a lesson. Typos, flaky network errors and failures of
the code itself are left alone.

A kept lesson comes back as soon as its command fails again. A lesson about a command that can't work
here (a missing npm script or make target) holds that command before it runs, but only while that is
still true: package.json or the Makefile is read again each time.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

from . import checks, instructions, scrub, shell
from .instructions import Line
from .ledger import Entry, Ledger

WINDOW = 5         # later Bash commands in which a fix still counts
KEEP = 10          # failures kept in the scratch
LINE_CHARS = 120
HOLDING = ("missing script", "no make target")  # kinds a hold can check again before each run

_FLAGS = re.I | re.M
# (kind, family, pattern), tried in order. Families: "how" is how this project runs things, worth a
# lesson; "code" means the code itself is wrong; "flaky" is the network. Anything else is "other": worth
# a lesson only when a different command then works.
_KINDS: List[Tuple[str, str, "re.Pattern[str]"]] = [(kind, family, re.compile(pattern, _FLAGS)) for kind, family, pattern in [
    ("network", "flaky",
     r"\b(?:ECONNREFUSED|ECONNRESET|ETIMEDOUT|ENOTFOUND|EAI_AGAIN|ENETUNREACH)\b|could not resolve host"
     r"|connection (?:refused|reset|timed out)|operation timed out|temporary failure in name resolution"
     r"|getaddrinfo|network is unreachable|tls handshake timeout|\b50[234] (?:bad gateway|service unavailable"
     r"|gateway time-?out)|rate limit"),
    ("missing script", "how",
     r"missing script|ERR_PNPM_NO_SCRIPT|error command \"[^\"]+\" not found|couldn'?t find a script|script not found"
     r"|no script named"),
    ("no make target", "how", r"no rule to make target"),
    ("unknown command", "how",
     r"unknown (?:command|subcommand)|is not a [\w.-]+ command|no such (?:command|subcommand)|invalid choice"
     r"|unrecognized (?:command|subcommand)"),
    ("unknown option", "how",
     r"unknown (?:option|flag|argument)s?\b|unrecognized (?:option|arguments?)|invalid option|no such option"
     r"|unexpected argument|illegal option"),
    ("command not found", "how",
     r"command not found|^\S*sh: (?:line )?\d*:? ?\S+: not found|is not recognized as an internal or external"),
    ("wrong version", "how",
     r"\bEBADENGINE\b|unsupported engine|requires (?:node|python|ruby|go|java)\b|requires-python|python_requires"
     r"|not compatible with (?:this|your) (?:python|node)"),
    ("tests failed", "code",
     r"\b\d+ failed\b(?=,|\s+in\s|\s*\(|\s*$)|\b\d+ failing\b|\bFAILED \((?:failures|errors)=|\btests? failed\b"
     r"|\bAssertionError\b|(?-i:^FAILED\b)|^\s*[✕✗×] "),
    ("build error", "code",
     r"\berror TS\d{3,5}\b|\b(?:SyntaxError|TypeError|ReferenceError|NameError|IndentationError)\b"
     r"|\bcompil(?:e|ation|er) (?:error|failed)\b|\berror\[E\d{4}\]|cannot find symbol|undefined reference to"
     r"|\bbuild failed\b|\d+ problems? \(\d+ errors?"),
    ("module not found", "how",
     r"ModuleNotFoundError|No module named|Cannot find module|ERR_MODULE_NOT_FOUND|Cannot find package"),
    ("missing file", "how",
     r"No such file or directory|\bENOENT\b|cannot find the (?:path|file)|does not exist|could not find"
     r"|not a git repository"),
    ("permission denied", "how", r"permission denied|\bEACCES\b|operation not permitted"),
]]
KINDS = tuple(kind for kind, _, _ in _KINDS)

# Commands that say nothing about how a project runs things, or that fail as part of their job.
_TRIVIAL = {
    "cd", "pushd", "popd", "echo", "printf", "export", "set", "unset", "source", ".", "true", "false", ":",
    "sleep", "ls", "pwd", "which", "type", "command", "clear", "exit", "read", "wait", "head", "tail", "tee",
    "grep", "egrep", "fgrep", "rg", "wc", "sort", "uniq", "cat", "less", "more", "test", "[", "[[", "diff",
    "cmp", "find", "kill", "pkill",
}
_NOISE = re.compile(r"^\s*(?:npm (?:error|ERR!)\s*(?:A complete log|To see a list|npm run\b|Did you mean|$)"
                    r"|[\W_]*$)", re.I)
_PREFIX = re.compile(r"^\s*(?:npm (?:error|ERR!)|ERR_PNPM_\w+)\s*", re.I)
_EXIT = re.compile(r"\A\s*(?:Error:\s*)?Exit code (\d+)[^\n]*\n?")
_LONG_OPTION = re.compile(r"--[a-z][a-z0-9-]{1,30}(?==|$)")
_ADVICE = re.compile(r"(?i)\b(?:not|never|don['’]?t|doesn['’]?t|won['’]?t|can['’]?t|cannot|fails?|broken|"
                     r"instead|rather|no longer)\b")


# ---------------------------------------------------------------- reading a failure

def classify(output: str) -> Tuple[str, str]:
    """(kind, family) of an error: ("missing script", "how"), or ("failed", "other") when unsure."""
    for kind, family, rx in _KINDS:
        if rx.search(output):
            return kind, family
    return "failed", "other"


def exit_code(error: str) -> Optional[int]:
    """The exit code a PostToolUseFailure error starts with. None when the command never ran or was
    stopped: denied, interrupted or timed out."""
    match = _EXIT.match(error)
    return int(match.group(1)) if match else None


def _output(error: str) -> str:
    """The command's output in a PostToolUseFailure error: everything after its "Exit code N" line."""
    return _EXIT.sub("", error, count=1)


def error_line(output: str, kind: str, root: Path, env: Sequence[str] = ()) -> str:
    """One line that says what went wrong, without paths of this machine or secrets."""
    lines = [l for l in output.splitlines() if l.strip() and not _NOISE.match(l)]
    rx = next((pattern for name, _, pattern in _KINDS if name == kind), None)
    line = next((l for l in lines if rx is not None and rx.search(l)), lines[0] if lines else "")
    line = _PREFIX.sub("", line)
    for path, short in ((str(root), "."), (os.path.expanduser("~"), "~")):
        if len(path) > 1:
            line = line.replace(path, short)
    line = scrub.scrub(" ".join(line.split()), env)[0]
    return line if len(line) <= LINE_CHARS else line[:LINE_CHARS - 1].rstrip() + "…"


def _names(signature: str) -> List[str]:
    """The program and the script or subcommand in a signature: `npm run test:unit` gives npm, test:unit."""
    parts = signature.split()
    if not parts:
        return []
    script = parts[2] if len(parts) == 3 and parts[1] == "-m" else (parts[-1] if len(parts) > 1 else "")
    return [parts[0]] + ([script] if script else [])


def _base(name: str) -> str:
    """A name without its version or variant: python3 is python, pip3 is pip, the script test:unit is test."""
    return re.sub(r"(?<=[A-Za-z])[\d.]+$", "", name.split(":", 1)[0] or name)


def _job(names: Sequence[str]) -> str:
    """What a command is for: its script or subcommand, or the program itself. `npm test`, `make test`
    and `npm run test:unit` all test; `pytest` and `uv run pytest` both run pytest."""
    return _base(names[-1]) if names else ""


def _options(words: List[str]) -> List[str]:
    """The long options a command was given, names only: a value or a short option glued to its value
    (`-pSECRET`) is never kept."""
    found = set()
    for word in words[1:]:
        if word == "--":
            break
        match = _LONG_OPTION.match(word)
        if match:
            found.add(match.group(0))
    return sorted(found)[:6]


def _hash(command: str) -> str:
    """Tells the same command line again from a different one, without keeping it."""
    normal = " ".join(" ".join(words) for words in shell.commands(command))
    return hashlib.sha256(normal.encode("utf-8", "surrogatepass")).hexdigest()[:12]


def main_command(command: str, output: str = "") -> Optional[List[str]]:
    """The simple command a failure is about: the last one that says how something is run, preferring
    one whose program the error names."""
    found = [w for w in shell.commands(command) if os.path.basename(w[0]) not in _TRIVIAL]
    if not found:
        return None
    head = output[:300].lower()
    named = [w for w in found if re.search(r"(?<![\w-])" + re.escape(os.path.basename(w[0]).lower()) + r"\b", head)]
    return (named or found)[-1]


def _age(state: Dict[str, Any]) -> None:
    kept = []
    for failure in state.get("failures") or []:
        failure["left"] = int(failure.get("left") or 0) - 1
        if failure["left"] > 0 and not failure.get("done"):
            kept.append(failure)
    state["failures"] = kept[-KEEP:]


def note(state: Dict[str, Any], command: str, error: str, root: Path,
         env: Sequence[str] = ()) -> Optional[Dict[str, Any]]:
    """Note a failed command in the session scratch. Returns what was noted, or None."""
    output = _output(error)
    words = main_command(command, output)
    _age(state)
    if words is None or exit_code(error) is None:
        return None
    kind, family = classify(output)
    signature = shell.signature(words)
    failure = {"sig": signature, "names": _names(signature), "options": _options(words), "kind": kind,
               "family": family, "exit": exit_code(error), "line": error_line(output, kind, root, env),
               "cmd": _hash(command), "left": WINDOW, "n": 1}
    same = next((f for f in state["failures"] if f["cmd"] == failure["cmd"] and f["kind"] == kind), None)
    if same is not None:
        same.update(left=WINDOW, n=int(same.get("n") or 1) + 1, line=failure["line"])
        return same
    state["failures"].append(failure)
    return failure


# ---------------------------------------------------------------- the fix that follows

def _distance(a: str, b: str) -> int:
    """Edits from a to b, swapping two neighbours counting as one."""
    d = [[i + j if i * j == 0 else 0 for j in range(len(b) + 1)] for i in range(len(a) + 1)]
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + (a[i - 1] != b[j - 1]))
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[-1][-1]


def _near_miss(a: str, b: str) -> bool:
    """A typo: `pnmp` for `pnpm`, `stauts` for `status`. `python` for `python3`, or `make` for `cmake`,
    is another program."""
    if a == b or min(len(a), len(b)) < 3 or a.startswith(b) or b.startswith(a) or a.endswith(b) or b.endswith(a):
        return False
    if max(len(a), len(b)) <= 4:
        return len(a) == len(b) and _distance(a, b) == 1
    return _distance(a, b) <= 2


def _typo(failure: Dict[str, Any], names: List[str]) -> bool:
    """Was the failure a slip of the keyboard? Only a name that didn't exist can be one."""
    failed, kind = list(failure.get("names") or []), failure.get("kind")
    if failed and names and failed[0] != names[0]:
        return kind == "command not found" and _near_miss(failed[0], names[0])
    if len(failed) > 1 and len(names) > 1 and failed[1] != names[1]:
        return kind in ("unknown command", "missing script", "no make target") and _near_miss(failed[1], names[1])
    return False


def _added_options(failure: Dict[str, Any], words: List[str]) -> List[str]:
    """Long options the working command has and the failed one didn't, leaving out a typo fixed."""
    before = list(failure.get("options") or [])
    now = _options(words)
    gone = [o for o in before if o not in now]
    return [o for o in now if o not in before and not any(_near_miss(o, g) for g in gone)]


def fixed(state: Dict[str, Any], command: str) -> Optional[Tuple[List[Dict[str, Any]], str]]:
    """After a command worked: the failures it is a different way around, if they are worth a lesson,
    and its signature. Each failure is answered once."""
    failures = list(state.get("failures") or [])
    if not failures:
        return None
    done_hash = _hash(command)
    cmds = [w for w in shell.commands(command) if os.path.basename(w[0]) not in _TRIVIAL]
    found: List[Dict[str, Any]] = []
    worked = ""
    for failure in reversed(failures):
        if failure.get("done"):
            continue
        if failure.get("cmd") == done_hash:
            failure["done"] = True  # the same command worked: a retry, or the code was fixed
            continue
        for words in cmds:
            signature = shell.signature(words)
            names = _names(signature)
            if not names or _job(names) != _job(failure.get("names") or []):
                continue
            failure["done"] = True  # answered, whatever it says
            if failure.get("family") not in ("how", "other") or _typo(failure, names):
                break
            if signature != failure.get("sig"):
                found.append(failure)
                worked = worked or signature
            else:
                added = _added_options(failure, words)
                if added:  # the same command with an option it needed: `npm install --legacy-peer-deps`
                    found.append(failure)
                    worked = worked or " ".join([signature] + added)
            break
    _age(state)
    return (list(reversed(found)), worked) if found else None


def nudge(failed: List[Dict[str, Any]], worked: str) -> str:
    """What Claude is told after a different way around a failure worked."""
    first = failed[0]
    names = []
    for failure in failed:
        if failure["sig"] not in names:
            names.append(failure["sig"])
    said = " and ".join(f"`{n}`" for n in names)
    known_kind = first.get("kind") in KINDS
    what = first["kind"] if known_kind else (first.get("line") or "an error")
    fails = f", fails \"{first['kind']}\"" if known_kind else ""
    return (f"{said} failed ({what}), then `{worked}` worked. If that is how this project works, and not a slip, "
            f"keep it as a lesson: call remember with kind \"lesson\", where \"everywhere\" (or the folder it is true "
            f"for), on \"{first['sig']}\"{fails}, and a line saying what works and why. Don't keep typos, flaky network "
            "errors or failures your own code caused.")


# ---------------------------------------------------------------- bringing a lesson back

def on_regex(entry: Entry) -> Optional[str]:
    on = str(entry.get("on") or "").strip()
    if not on:
        return None
    return on if on.startswith("^") else checks.command_regex(on.split())


def _matches(pattern: str, cmds: Sequence[List[str]]) -> bool:
    try:
        rx = re.compile(pattern)
    except re.error:
        return False
    return any(rx.search(view) for words in cmds for view in shell.views(words))


def _names_command(text: str, cmds: Sequence[List[str]]) -> bool:
    """Does the line name, in backticks, one of these commands?"""
    for span in re.findall(r"`([^`]+)`", text):
        words = checks._command_words(span)
        if words and _matches(checks.command_regex(words), cmds):
            return True
    return False


def _fails_so(entry: Entry, kind: str, output: str) -> bool:
    """Does this failure fail the way the lesson says? A lesson that doesn't say fits any failure."""
    fails = str(entry.get("fails") or "").strip().lower()
    if not fails or not kind:
        return True
    return kind in fails or fails in kind or fails in output.lower()


def lessons_for(root: Path, ledger: Optional[Ledger], cmds: Sequence[List[str]], kind: str = "",
                output: str = "") -> List[Union[Entry, Line]]:
    """Kept lessons about these commands, and lines a person wrote that warn about them."""
    found: List[Union[Entry, Line]] = []
    for entry in (ledger.active() if ledger is not None else []):
        if entry.get("kind") != "lesson":
            continue
        pattern = on_regex(entry)
        if pattern is not None:
            if not _matches(pattern, cmds) or not _fails_so(entry, kind, output):
                continue
        elif not _names_command(str(entry.get("text") or ""), cmds):
            continue
        found.append(entry)
    for line in instructions.scan(root):
        if not line.managed and _ADVICE.search(line.text) and _names_command(line.text, cmds) \
                and checks.compile_text(root, line.text) is None:  # a rule with a check is job 6's
            found.append(line)
    return found


def known(root: Path, ledger: Optional[Ledger], cmds: Sequence[List[str]], kind: str = "") -> bool:
    """Is there already a line about these commands, so no lesson is needed: a lesson, or any kept or
    written line that names them and warns about them?"""
    if lessons_for(root, ledger, cmds, kind):
        return True
    for entry in (ledger.active() if ledger is not None else []):
        text = str(entry.get("text") or "")
        if _ADVICE.search(text) and _names_command(text, cmds):
            return True
    return any(_ADVICE.search(l.text) and _names_command(l.text, cmds) for l in instructions.scan(root))


def lesson_note(root: Path, found: Sequence[Union[Entry, Line]]) -> List[str]:
    notes = []
    for item in found[:2]:
        if isinstance(item, Line):
            notes.append(f"{item.file}:{item.lineno}, written by hand, is about this: \"{item.text}\". Follow it "
                         "rather than working it out again.")
            continue
        line = instructions.locate(root, item)
        at = f"{line.file}:{line.lineno}" if line is not None else "the ledger"
        why = f": {str(item.get('why')).rstrip('.')}" if item.get("why") else ""
        notes.append(f"This failed before, and a lesson was kept (`{item.get('id')}`, "
                     f"{instructions.attribution(item)}, in {at}): \"{str(item.get('text')).rstrip('.')}{why}.\" "
                     "Follow it rather than working it out again.")
    return notes


# ---------------------------------------------------------------- holding a command that can't work

def hold_kind(entry: Entry) -> str:
    """"missing script" or "no make target" when a lesson's command can be checked before it runs."""
    fails = str(entry.get("fails") or "").lower()
    if entry.get("kind") != "lesson" or not entry.get("on"):
        return ""
    return next((kind for kind in HOLDING if kind in fails), "")


def holding(ledger: Optional[Ledger]) -> List[Entry]:
    return [e for e in (ledger.active() if ledger is not None else []) if hold_kind(e)]


_ELSEWHERE = {"-w", "--workspace", "-ws", "--workspaces", "--include-workspace-root", "--prefix", "-C", "--dir",
              "--cwd", "--filter", "-F", "-r", "--recursive", "--if-present"}


def npm_script(words: List[str]) -> str:
    """The package.json script an npm, pnpm, yarn or bun command runs, if that is all it does."""
    prog = os.path.basename(words[0])
    rest = words[1:]
    if prog not in ("npm", "pnpm", "yarn", "bun") or not rest or rest[0].startswith("-"):
        return ""
    head = rest[:rest.index("--")] if "--" in rest else rest
    if any(w.split("=", 1)[0] in _ELSEWHERE for w in head):
        return ""  # it runs in another package, or doesn't mind a missing script
    if rest[0] in ("run", "run-script"):
        name = next((w for w in rest[1:] if not w.startswith("-")), "")
        return "" if prog == "bun" and ("/" in name or "." in name) else name
    if rest[0] in ("test", "t", "tst") and prog != "bun":
        return "test"
    return "start" if rest[0] == "start" else ""


def _find_up(start: Path, root: Path, name: str) -> Optional[Path]:
    try:
        start.resolve().relative_to(root.resolve())
    except ValueError:
        return None
    here = start.resolve()
    while True:
        if (here / name).is_file():
            return here / name
        if here == root.resolve() or here.parent == here:
            return None
        here = here.parent


def _missing_script(root: Path, cwd: Path, words: List[str]) -> str:
    script = npm_script(words)
    package = _find_up(cwd, root, "package.json") if script else None
    if package is None:
        return ""
    try:
        scripts = json.loads(package.read_text(encoding="utf-8")).get("scripts") or {}
    except (OSError, ValueError, AttributeError):
        return ""
    if not isinstance(scripts, dict) or script in scripts or (script == "start" and (package.parent / "server.js").exists()):
        return ""
    names = ", ".join(f"`{s}`" for s in list(scripts)[:8])
    where = package.relative_to(root.resolve()).as_posix()
    return f"`{where}` has no `{script}` script" + (f"; it has {names}" if names else "")


def _missing_target(root: Path, cwd: Path, words: List[str]) -> str:
    if os.path.basename(words[0]) not in ("make", "gmake"):
        return ""
    directory, makefile, targets = cwd, "", []
    rest, k = words[1:], 0
    while k < len(rest):
        word = rest[k]
        if re.match(r"-[Cf].|--(?:directory|file|makefile)=", word):
            return ""  # another folder or makefile, written in a way not worth reading
        if word in ("-C", "--directory", "-f", "--file", "--makefile") and k + 1 < len(rest):
            if word in ("-C", "--directory"):
                directory = directory / rest[k + 1]
            else:
                makefile = rest[k + 1]
            k += 2
            continue
        if not word.startswith("-") and "=" not in word:
            targets.append(word)
        k += 1
    path = (directory / makefile) if makefile else next(
        (directory / n for n in ("GNUmakefile", "makefile", "Makefile") if (directory / n).is_file()), None)
    if not targets or path is None or not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8", errors="replace")
    if re.search(r"^\s*[-s]?include\s", text, re.M):
        return ""  # some targets live in other files
    defined = set()
    for match in re.finditer(r"^([^\s:#=][^:#=]*?)\s*::?(?!=)", text, re.M):
        defined.update(match.group(1).split())
    if any("$" in name or "%" in name for name in defined):
        return ""  # targets made by patterns or variables can't be listed
    missing = [t for t in targets if t not in defined]
    return f"the Makefile has no `{missing[0]}` target" if missing else ""


def cannot_work(root: Path, cwd: Path, words: List[str], entry: Entry) -> str:
    """Why this command can't work here, as a lesson says and the project still shows; "" otherwise."""
    pattern = on_regex(entry)
    if pattern is None or not _matches(pattern, [words]):
        return ""
    kind = hold_kind(entry)
    if kind == "missing script":
        return _missing_script(root, cwd, words)
    if kind == "no make target":
        return _missing_target(root, cwd, words)
    return ""
