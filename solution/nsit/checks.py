"""Rules that can be checked: which action breaks one, and the ladder from reminder to block.

A rule's check names the actions that break it:

  deny.paths     globs no edit may touch: Edit, Write, MultiEdit, NotebookEdit, or Bash writing there
  deny.commands  regexes no Bash command may match
  deny.text      a regex no edit may add (only in deny.paths, or in the rule's own paths, when given)
  gate           before a command matching `before`: a command matching `ran` has run since the
                 last edit, or a file matching `changed` has changed

Claude gives a check when it keeps a rule (remember) or reports a break (broken). A line without
one is read for a few plain shapes: "Never edit `src/generated/`", "Don't run `npm install`",
"Use `pnpm`, not `npm`", "Run `pnpm lint` before committing". A rule whose words add a condition
(unless, except, if, when, only, ...) stays a reminder.

The ladder: the first break goes through, and Claude is told right after it. Once a rule has
block_after breaks (1 unless the user set the plugin's option), the next attempt is denied before
it runs. Breaks are kept in the ledger, so they count across sessions. Only the user lifts a
block: /never-say-it-twice:allow for this session, or by ending or changing the rule.
"""

from __future__ import annotations

import hashlib
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from . import globs, instructions, scrub, shell, textsim
from .instructions import Line
from .ledger import Entry, Ledger
from .project import RULES_REL, git, project_path, today
from .stale import _is_file_name, _static_prefix

BLOCK_AFTER = 1
FILE_TOOLS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
HAND = "written by hand"


def block_after() -> int:
    """Breaks of a rule before its next attempt is blocked: the plugin's block_after option, else 1."""
    for key in ("CLAUDE_PLUGIN_OPTION_BLOCK_AFTER", "CLAUDE_PLUGIN_OPTION_block_after", "NSIT_BLOCK_AFTER"):
        raw = os.environ.get(key, "").strip()
        if raw:
            try:
                return max(0, min(10, int(float(raw))))
            except ValueError:
                continue
    return BLOCK_AFTER


# ---------------------------------------------------------------- a check Claude gives

class CheckError(ValueError):
    """A check that can't be kept, said in words Claude can act on."""


_HARMLESS_COMMANDS = ("", "ls", "ls -la", "pwd", "git status", "git diff", "git log", "cat README.md", "echo hi")
_HARMLESS_TEXT = ("", " ", "x", "the", "\n")
_CATCH_ALL = {"", "*", "**", "**/*", "*/**", "/", ".", "/**"}


def _regex(value: Any, name: str, harmless: Sequence[str] = _HARMLESS_COMMANDS) -> str:
    if not isinstance(value, str) or not value.strip():
        raise CheckError(f"check.{name} must be a regular expression.")
    value = value.strip()
    try:
        rx = re.compile(value)
    except re.error as exc:
        raise CheckError(f"check.{name} {value!r} isn't a valid regular expression ({exc}).") from None
    if any(rx.search(h) for h in harmless):
        raise CheckError(f"check.{name} {value!r} also matches ordinary things (like `ls` or an empty string). "
                         "Make it narrower, like ^npm (i|install)\\b.")
    return value


def _glob(root: Path, value: Any, name: str) -> str:
    pattern = globs.normalize(root, str(value or ""))
    if pattern.strip("/") in _CATCH_ALL or pattern in _CATCH_ALL:
        raise CheckError(f"check.{name} `{value}` would cover every file. Name the files or folder.")
    return pattern


def _list(value: Any) -> List[Any]:
    if value in (None, ""):
        return []
    return [value] if isinstance(value, str) else (list(value) if isinstance(value, list) else [value])


def clean(root: Path, raw: Any, at_stop: bool = False) -> Optional[Dict[str, Any]]:
    """A check Claude gave, made safe to keep; None when there is none. Raises CheckError. A rule for
    the end of a turn (where.at stop) may have a gate without before: the end of the turn is its moment."""
    if raw in (None, "", {}):
        return None
    if not isinstance(raw, dict):
        raise CheckError('check must be an object, like {"deny": {"paths": ["src/generated/**"]}}.')
    out: Dict[str, Any] = {}
    deny = raw.get("deny")
    if deny not in (None, {}):
        if not isinstance(deny, dict):
            raise CheckError("check.deny must be an object with paths, commands or text.")
        kept: Dict[str, Any] = {}
        paths = [_glob(root, p, "deny.paths") for p in _list(deny.get("paths")) if str(p).strip()]
        if paths:
            kept["paths"] = paths
        commands = [_regex(c, "deny.commands") for c in _list(deny.get("commands")) if str(c).strip()]
        if commands:
            kept["commands"] = commands
        if deny.get("text"):
            kept["text"] = _regex(deny["text"], "deny.text", _HARMLESS_TEXT)
        if kept:
            out["deny"] = kept
    gate = raw.get("gate")
    if gate not in (None, {}):
        if not isinstance(gate, dict):
            raise CheckError("check.gate must be an object with before, and ran or changed.")
        kept = {} if at_stop and not gate.get("before") else {"before": _regex(gate.get("before"), "gate.before")}
        if gate.get("ran"):
            kept["ran"] = _regex(gate["ran"], "gate.ran", ("",))
        if gate.get("changed"):
            kept["changed"] = _glob(root, gate["changed"], "gate.changed")
        if "ran" not in kept and "changed" not in kept:
            raise CheckError("check.gate needs ran (a command that must run first) or changed (a file that must "
                             "change first).")
        out["gate"] = kept
    if not out:
        raise CheckError("check needs deny (paths, commands or text) or gate.")
    instead = " ".join(str(raw.get("instead") or "").split())
    if instead:
        out["instead"] = instead[:120]
    return out


def _usable(check: Any) -> Optional[Dict[str, Any]]:
    """A stored check, if every regex in it still compiles (a hand edit can break one)."""
    if not isinstance(check, dict):
        return None
    deny = check.get("deny") if isinstance(check.get("deny"), dict) else {}
    gate = check.get("gate") if isinstance(check.get("gate"), dict) else {}
    try:
        for pattern in list(deny.get("commands") or []) + [deny.get("text"), gate.get("before"), gate.get("ran")]:
            if pattern:
                re.compile(str(pattern))
    except re.error:
        return None
    if gate and not (gate.get("ran") or gate.get("changed")):
        return None
    return check if (deny or gate) else None


def describe(check: Dict[str, Any]) -> str:
    """The check in a few words."""
    if check.get("says"):
        return str(check["says"])
    parts: List[str] = []
    deny = check.get("deny") or {}
    if deny.get("text"):
        where = (" in " + ", ".join(f"`{p}`" for p in deny["paths"])) if deny.get("paths") else ""
        parts.append(f"no edit may add `{deny['text']}`{where}")
    elif deny.get("paths"):
        parts.append("no edits to " + ", ".join(f"`{p}`" for p in deny["paths"]))
    if deny.get("commands"):
        parts.append("no commands matching " + ", ".join(f"`{c}`" for c in deny["commands"]))
    gate = check.get("gate") or {}
    moment = f"before `{gate['before']}`" if gate.get("before") else "before Claude finishes a turn that changed files"
    if gate.get("ran"):
        parts.append(f"{moment}, `{gate['ran']}` must run after the last edit")
    elif gate.get("changed"):
        parts.append(f"{moment}, a file matching `{gate['changed']}` must change")
    return "; ".join(parts)


# ---------------------------------------------------------------- reading a check from a rule's words

_TRIGGER = re.compile(r"(?i)\b(?:never|don['’]?t|do\s+not|must\s+not|mustn['’]?t|should\s+not|shouldn['’]?t|"
                      r"cannot|can['’]?t|avoid|leave|alone|read[- ]?only|instead|rather|not|before|prior|"
                      r"out\s+of|hands\s+off|away\s+from)\b")
_NEG = re.compile(r"(?i)\b(?:never|don['’]?t|do\s+not|must\s+not|mustn['’]?t|should\s+not|shouldn['’]?t|cannot|"
                  r"can['’]?t|avoid|no\s+one\s+should|nobody\s+should)\b")
# Words that make a rule depend on something a check can't see.
_CONDITION = re.compile(r"(?i)\b(?:unless|except|if|when|whenever|without|while|before|after|until|once|outside|"
                        r"during)\b|(?<!read-)(?<!read )\bonly\b")
_GATE_CONDITION = re.compile(r"(?i)\b(?:unless|except|if|when|whenever|once)\b|(?<!read-)(?<!read )\bonly\b")
_TOKEN = re.compile(r"`[^`]+`|[^\s`]+")
_SPAN = re.compile(r"`[^`]+`")

_ADVERBS = {"ever", "manually", "directly", "really", "just", "by", "hand", "please", "again", "yourself", "go"}
_EDIT_VERBS = set("""
edit edits editing edited hand-edit hand-edits handedit modify modifies modifying change changes changing touch
touches touching alter alters altering overwrite overwrites overwriting rewrite rewrites rewriting write writes
writing update updates updating delete deletes deleting remove removes removing rename renames renaming move moves
moving reformat reformats reformatting format formats formatting
""".split())
_RUN_VERBS = {"run", "runs", "running", "call", "calls", "calling", "invoke", "invokes", "invoking", "execute",
              "executes", "executing"}
_USE_VERBS = {"use", "uses", "using"}
# Words that leave a rule as plain as it was: "Never edit `x` by hand, in this repo, ever."
_FILLER = set("""
by hand manually directly yourself ever again at all here in this repo repository project codebase anymore folder
folders directory directories dir files file contents content the a an any anything of under inside within its
their please or and nor for now to into
""".split())
_PRONOUNS = {"it", "them", "these", "those", "this", "that", "there"}

# Programs a rule may name by themselves ("Don't use `npm`"), so that `date-fns` or `any` are not read as commands.
_TOOLS = set("""
npm npx pnpm pnpx yarn bun bunx deno node corepack nvm volta pip pip3 pipx poetry uv pipenv pdm hatch conda mamba
python python3 pytest tox nox ruff black flake8 mypy pylint isort cargo rustc rustup go gofmt golangci-lint make cmake
just task docker docker-compose podman kubectl helm terraform tofu ansible vagrant git gh hub glab brew apt apt-get
yum dnf apk port curl wget ssh scp rsync rm mv cp sed awk chmod chown kill pkill killall sudo jest vitest mocha ava
playwright cypress karma eslint prettier tsc tsx ts-node biome stylelint webpack vite rollup esbuild parcel turbo nx
lerna next nuxt expo rails rake bundle gem rspec rubocop mvn gradle gradlew java javac kotlin sbt dotnet nuget
composer php artisan phpunit prisma drizzle-kit sequelize knex alembic flask django-admin psql mysql mongo mongosh
redis-cli sqlite3 grep egrep fgrep find aws gcloud az heroku vercel netlify flyctl firebase supabase wrangler serverless sam cdk pulumi
""".split())
_PROGRAM = re.compile(r"^[A-Za-z0-9_.@+-]*[A-Za-z][A-Za-z0-9_.@+-]*$")
_NPM_FAMILY = {"npm", "pnpm", "yarn", "bun"}

_MOMENT = (r"(?P<moment>commit(?:ting|s)?|push(?:ing|es)?|merg(?:e|es|ing)|open(?:ing)?\s+(?:a\s+)?"
           r"(?:pr|pull\s+request))\b")
_BEFORE = r"(?:before|prior\s+to)\s+(?:you\s+|we\s+|each\s+|every\s+|any\s+|a\s+|the\s+)?"
_GATES = [
    re.compile(rf"(?i)\b(?:always\s+)?run\s+`(?P<x>[^`]+)`\s+{_BEFORE}{_MOMENT}"),
    re.compile(rf"(?i)\b{_BEFORE}{_MOMENT}\s*,?\s*(?:always\s+)?run\s+`(?P<x>[^`]+)`"),
    re.compile(rf"(?i)`(?P<x>[^`]+)`\s+(?:must|has\s+to|should)\s+pass\s+{_BEFORE}{_MOMENT}"),
]
_INSTEAD = [
    re.compile(r"(?i)\b(?:use|uses|using|run|runs)\s+`(?P<x>[^`]+)`\s*,?\s*\(?\s*(?:and\s+|but\s+)?"
               r"(?:not|never|instead\s+of|rather\s+than)\s+`(?P<y>[^`]+)`"),
    re.compile(r"(?i)`(?P<x>[^`]+)`\s+(?:instead\s+of|rather\s+than)\s+`(?P<y>[^`]+)`"),
    re.compile(r"(?i)`(?P<x>[^`]+)`\s*,\s*\(?\s*(?:not|never)\s+`(?P<y>[^`]+)`"),
]
_MORE_NAMED = re.compile(r"^\s*(?:,|or|nor|and)\s*(?:or\s+)?`([^`]+)`")
_ALTERNATIVE = re.compile(r"(?i)\b(use|run)\s+`([^`]+)`")


def command_regex(words: Sequence[str]) -> str:
    """A regex for a command as a rule names it: the program, its words in order right after it, and its
    flags anywhere. `npm install` matches `npm install lodash`, not `npm run install`; `pnpm run lint` and
    `pnpm lint` match each other."""
    words = list(words)
    if len(words) > 2 and words[0] in _NPM_FAMILY and words[1] in ("run", "run-script"):
        words = [words[0]] + words[2:]
    plain = [w for w in words[1:] if not w.startswith("-")]
    flags = [w for w in words[1:] if w.startswith("-")]
    rx = r"^(?:\S*/)?" + re.escape(words[0])
    for word in plain:
        rx += r"\s+" + re.escape(word)
    rx += r"(?=\s|$)"
    for flag in flags:
        rx += r"(?=.*\s" + re.escape(flag) + r"(?=[\s=]|$))"
    return rx


def _word(token: str) -> str:
    return token.strip("`*_\"'()[],.;:!?").lower()


def _known_command(root: Path, program: str) -> bool:
    if program in _TOOLS:
        return True
    return any((root / folder / program).exists() for folder in ("node_modules/.bin", ".venv/bin", "vendor/bin"))


def _command_words(text: str) -> Optional[List[str]]:
    words = text.strip().split()
    if not words or not _PROGRAM.match(words[0]) or words[0].startswith("-") or "/" in words[0]:
        return None
    return words


def _path_token(root: Path, token: str) -> Optional[str]:
    """The project path a word names, or None. Bare words count only with a folder in them."""
    quoted = len(token) > 2 and token.startswith("`") and token.endswith("`")
    word = token[1:-1].strip() if quoted else token.strip("\"'*_()[],;!?").rstrip(".:")
    if not word or " " in word or "://" in word or re.search(r"[$<>|\\=@~`]", word):
        return None
    if word.startswith(("-", "/", "~", "..")):
        return None
    while word.startswith("./"):
        word = word[2:]
    name = word.rstrip("/").rsplit("/", 1)[-1]
    if not name.strip(".*"):
        return None
    if not ("/" in word or globs.has_glob(word) or _is_file_name(name)) or (not quoted and "/" not in word):
        return None
    first = _static_prefix(word).split("/")[0]
    if first and not (root / first).exists():
        return None  # prose, or a folder this project doesn't have
    return word


def _as_glob(root: Path, path: str) -> str:
    if globs.has_glob(path):
        return path
    if path.endswith("/") or (root / path).is_dir():
        return path.rstrip("/") + "/**"
    return path


def _sentences(text: str) -> List[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", text) if s.strip()]


def _clauses(sentence: str) -> List[str]:
    """Parts of a sentence a rule can stand in, with code spans kept whole."""
    spans: List[str] = []

    def hide(match: "re.Match[str]") -> str:
        spans.append(match.group(0))
        return f"\x00{len(spans) - 1}\x00"

    masked = _SPAN.sub(hide, sentence)
    parts = re.split(r"\s*[;:]\s+|\s+[—–-]\s+|[()]", masked)
    return [re.sub(r"\x00(\d+)\x00", lambda m: spans[int(m.group(1))], p) for p in parts if p.strip()]


def _plain_tail(tokens: Iterable[str]) -> bool:
    """Do these words, up to a comma, only repeat the rule ("by hand", "in this repo"), with no qualifier
    of their own? What follows a comma is another thought ("..., use `pnpm`"); conditions there were
    already looked for in the whole clause."""
    for token in tokens:
        word = _word(token)
        if word and word not in _FILLER and word not in _PRONOUNS:
            return False
        if token.rstrip("`").endswith(",") or token == ",":
            return True
    return True


def _alternative(text: str, denied: str) -> str:
    """What the line says to do instead: "run `make gen`", "use `pnpm`"."""
    for match in _ALTERNATIVE.finditer(text):
        before = re.split(r"[,.;:]", text[:match.start()])[-1]
        if match.group(2).strip() != denied and not _NEG.search(before):
            return f"{match.group(1).lower()} `{match.group(2).strip()}`"
    return ""


def _deny_paths(root: Path, paths: List[str], text: str) -> Dict[str, Any]:
    patterns = [_as_glob(root, p) for p in paths]
    check: Dict[str, Any] = {"deny": {"paths": patterns},
                             "says": "no edits to " + ", ".join(f"`{p}`" for p in patterns)}
    instead = _alternative(text, "")
    check["instead"] = instead or "leave those files as they are"
    return check


def _deny_command(command: str, says: str, instead: str) -> Dict[str, Any]:
    check: Dict[str, Any] = {"deny": {"commands": [command_regex(command.split())]}, "says": says}
    if instead:
        check["instead"] = instead
    return check


def _from_instead(root: Path, text: str) -> Optional[Dict[str, Any]]:
    """"Use `pnpm`, not `npm`", "`vitest` instead of `jest`"."""
    for pattern in _INSTEAD:
        for match in pattern.finditer(text):
            clause = next((c for c in _clauses(text) if match.group("y") in c), text)
            if _CONDITION.search(clause):
                continue
            named = [match.group("y")]
            rest = text[match.end():]
            more = _MORE_NAMED.match(rest)
            while more:
                named.append(more.group(1))
                rest = rest[more.end():]
                more = _MORE_NAMED.match(rest)
            tail = _TOKEN.findall(re.split(r"[.;:()]", rest, maxsplit=1)[0])
            if not _plain_tail(t for t in tail if _word(t) != "instead"):
                continue
            denied = [y.strip() for y in named
                      if _command_words(y) and _known_command(root, y.split()[0]) and y.strip() != match.group("x")]
            if not denied:
                continue
            x = match.group("x").strip()
            return {"deny": {"commands": [command_regex(y.split()) for y in denied]},
                    "says": "no " + " or ".join(f"`{y}`" for y in denied) + f" (use `{x}`)",
                    "instead": f"use `{x}`"}
    return None


def _from_stop(text: str) -> Optional[Dict[str, Any]]:
    """"Run `pytest` before you finish", kept for the end of a turn: the first command it names."""
    for match in re.finditer(r"`([^`]+)`", text):
        span = match.group(1)
        if re.search(r"(?i)\b(?:never|don['’]?t|do\s+not|not|no|without)\s+(?:run(?:ning)?|use|using|call(?:ing)?|"
                     r"do(?:ing)?)?\s*$", text[:match.start()]):
            continue  # "never run `npm publish` ...": a command to leave alone, not one to run
        words = _command_words(span)
        if words:
            return {"gate": {"ran": command_regex(words)},
                    "says": f"`{span}` must run before Claude finishes a turn that changed files, after the last edit",
                    "instead": f"run `{span}`"}
    return None


def _from_gate(text: str) -> Optional[Dict[str, Any]]:
    """"Run `pnpm lint` before committing", "Before you push, run `make test`"."""
    for pattern in _GATES:
        match = pattern.search(text)
        if not match:
            continue
        clause = next((c for c in _clauses(text) if match.group("x") in c), text)
        words = _command_words(match.group("x"))
        if not words or _GATE_CONDITION.search(clause):
            continue
        moment = match.group("moment").lower()
        if moment.startswith("commit"):
            before, name = r"^git\s+commit(?=\s|$)", "git commit"
        elif moment.startswith("push"):
            before, name = r"^git\s+push(?=\s|$)", "git push"
        elif moment.startswith("merg"):
            before, name = r"^git\s+merge(?=\s|$)", "git merge"
        else:
            before, name = r"^gh\s+pr\s+create(?=\s|$)", "gh pr create"
        x = " ".join(words)
        return {"gate": {"before": before, "ran": command_regex(words)},
                "says": f"`{x}` must run before `{name}`, after the last edit", "instead": f"run `{x}` first"}
    return None


def _from_never(root: Path, text: str, scope: Sequence[str]) -> Optional[Dict[str, Any]]:
    """"Never edit `src/generated/`", "Don't run `npm install`", "Do not touch these files"."""
    for sentence in _sentences(text):
        for clause in _clauses(sentence):
            neg = _NEG.search(clause)
            if not neg or _CONDITION.search(clause):
                continue
            tokens = _TOKEN.findall(clause[neg.end():])
            k = 0
            while k < len(tokens) and _word(tokens[k]) in _ADVERBS:
                k += 1
            if k >= len(tokens):
                continue
            verb, rest = _word(tokens[k]), tokens[k + 1:]
            if verb in _EDIT_VERBS:
                paths = [p for p in (_path_token(root, t) for t in rest) if p]
                if not _plain_tail(t for t in rest if not _path_token(root, t)):
                    continue
                if not paths:
                    named = [p for p in (_path_token(root, t) for t in _TOKEN.findall(sentence)) if p]
                    paths = named if len(named) == 1 else ([] if named else list(scope))
                if paths:
                    return _deny_paths(root, paths, text)
            elif verb in _RUN_VERBS or verb in _USE_VERBS:
                if not rest or not rest[0].startswith("`") or not _plain_tail(rest[1:]):
                    continue
                command = rest[0].strip("`").strip()
                words = _command_words(command)
                if not words or (verb in _USE_VERBS and not _known_command(root, words[0])):
                    continue
                return _deny_command(command, f"no `{command}`", _alternative(text, command))
    return None


def _from_hands_off(root: Path, text: str, scope: Sequence[str]) -> Optional[Dict[str, Any]]:
    """"Leave `src/checkout/` alone", "Treat `vendor/` as read-only", "Stay out of `legacy/`"."""
    for sentence in _sentences(text):
        for clause in _clauses(sentence):
            if _CONDITION.search(clause):
                continue
            match = (re.search(r"(?i)\b(?:leave|let)\s+(?P<obj>.+?)\s+alone\b(?P<tail>.*)$", clause)
                     or re.search(r"(?i)\b(?:stay|keep)\s+(?:away\s+from|out\s+of)\s+(?P<obj>.+?)(?P<tail>)$", clause)
                     or re.search(r"(?i)\bhands\s+off\s+(?P<obj>.+?)(?P<tail>)$", clause)
                     or re.search(r"(?i)^(?P<obj>.*?)\s+(?:is|are)\s+read[- ]?only\b(?P<tail>.*)$", clause)
                     or re.search(r"(?i)\btreat\s+(?P<obj>.+?)\s+as\s+read[- ]?only\b(?P<tail>.*)$", clause))
            if not match or not _plain_tail(_TOKEN.findall(match.group("tail"))):
                continue
            objects = _TOKEN.findall(match.group("obj"))
            paths = [p for p in (_path_token(root, t) for t in objects) if p]
            if not paths and scope:
                paths = list(scope)
            if paths:
                return _deny_paths(root, paths, text)
    return None


def compile_text(root: Path, text: str, scope: Sequence[str] = (), has_until: bool = False,
                 at_stop: bool = False) -> Optional[Dict[str, Any]]:
    """The check a rule's words say, for a few plain shapes; None for anything less plain. A rule for
    the end of a turn that names a command needs that command run before Claude finishes."""
    if at_stop:
        return _from_stop(text)
    if not text or not _TRIGGER.search(text):
        return None
    if has_until:  # the ledger ends the rule itself, so "until ..." is no condition here
        text = re.sub(r"(?i)\s*\buntil\b[^.;:]*", "", text)
    return (_from_instead(root, text) or _from_gate(text) or _from_never(root, text, scope)
            or _from_hands_off(root, text, scope))


# ---------------------------------------------------------------- the rules that have checks

@dataclass
class Rule:
    key: str                     # its ledger id, or the id it will get (a line a person wrote)
    text: str
    why: str
    check: Dict[str, Any]
    compiled: bool               # read from its words, not given
    entry: Optional[Entry]
    file: str                    # the file its line is in; "" when it lives only in the ledger
    scope: List[str]             # the paths it applies to, if it is for some files only

    @property
    def breaks(self) -> int:
        return len((self.entry or {}).get("breaks") or [])

    def blocked(self, after: int) -> bool:
        return self.breaks >= after


def _scope_of(root: Path, file: str, cache: Dict[str, List[str]]) -> List[str]:
    if not file.startswith(RULES_REL + "/"):
        return []
    if file not in cache:
        cache[file] = instructions.frontmatter_paths(instructions.read_lines(root / file))[0] or []
    return cache[file]


def collect(root: Path, ledger: Optional[Ledger]) -> List[Rule]:
    """Every active rule with a check: the ledger's, and lines a person wrote whose words say one."""
    rules: List[Rule] = []
    taken: Set[str] = {str(e.get("id")) for e in (ledger.entries if ledger is not None else [])}
    claimed: Set[Tuple[str, int]] = set()
    cache: Dict[str, List[Line]] = {}
    scopes: Dict[str, List[str]] = {}
    for entry in (ledger.active() if ledger is not None else []):
        text = str(entry.get("text") or "")
        home = str(entry.get("home") or "")
        scope = list((entry.get("where") or {}).get("paths") or [])
        if entry.get("source") == HAND:
            line = instructions.locate(root, entry, cache)
            if line is not None:
                claimed.add((line.file, line.lineno))
        check, compiled = _usable(entry.get("check")), False
        if check is None and not entry.get("check_off") and entry.get("kind") != "lesson":  # a lesson isn't a rule
            check, compiled = compile_text(root, text, scope, bool(entry.get("until")),
                                           (entry.get("where") or {}).get("at") == "stop"), True
        if check:
            rules.append(Rule(str(entry.get("id")), text, str(entry.get("why") or ""), check, compiled, entry,
                              "" if home == "ledger" else home, scope))
    for line in instructions.scan(root):
        if line.managed or (line.file, line.lineno) in claimed:
            continue
        scope = _scope_of(root, line.file, scopes)
        check = compile_text(root, line.text, scope)
        if check:
            key = textsim.slug(scrub.scrub(line.text)[0], taken)
            taken.add(key)
            rules.append(Rule(key, line.text, "", check, True, None, line.file, scope))
    return rules


# ---------------------------------------------------------------- what an action does

@dataclass
class Action:
    tool: str
    edits: List[Tuple[str, str, str]] = field(default_factory=list)  # (path, old text, new text)
    writes: List[Tuple[str, str]] = field(default_factory=list)      # (path, how) from Bash
    commands: List[List[str]] = field(default_factory=list)
    opaque: bool = False
    command: str = ""
    restores: Set[str] = field(default_factory=set)  # files it puts back as they were before a break

    @property
    def changes_files(self) -> bool:
        return bool(self.edits) or any(how != "restore" for _, how in self.writes) or self.opaque


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace") if path.stat().st_size < 2_000_000 else ""
    except OSError:
        return ""


def action_of(root: Path, tool: str, tin: Dict[str, Any], cwd: Optional[str]) -> Action:
    """What a tool call is about to do, as far as the checks care."""
    if tool in FILE_TOOLS:
        rel = project_path(root, str(tin.get("file_path") or tin.get("notebook_path") or ""), cwd)
        if not rel:
            return Action(tool)
        if tool == "Edit":
            old, new = str(tin.get("old_string") or ""), str(tin.get("new_string") or "")
        elif tool == "MultiEdit":
            edits = [e for e in tin.get("edits") or [] if isinstance(e, dict)]
            old = "\n".join(str(e.get("old_string") or "") for e in edits)
            new = "\n".join(str(e.get("new_string") or "") for e in edits)
        elif tool == "Write":
            old, new = _read(root / rel), str(tin.get("content") or "")
        else:
            old, new = "", str(tin.get("new_source") or "")
        return Action(tool, edits=[(rel, old, new)])
    if tool == "Bash":
        command = str(tin.get("command") or "")
        found, opaque = shell.writes(command, cwd or str(root))
        writes = [(rel, how) for rel, how in ((project_path(root, p, cwd), how) for p, how in found) if rel]
        return Action(tool, writes=writes, commands=shell.commands(command), opaque=opaque, command=command)
    return Action(tool)


# ---------------------------------------------------------------- undoing a break is allowed

MISSING = "missing"


def fingerprint(text: str) -> str:
    """A short hash of a file's content: enough to know a file is back as it was, without keeping it.
    12 characters, which the scrubber reads as an ordinary hash, not as a token."""
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:12]


def _text(path: Path) -> Optional[str]:
    try:
        return path.read_text(encoding="utf-8") if path.stat().st_size < 2_000_000 else None
    except (OSError, UnicodeDecodeError):
        return None


def file_fingerprint(root: Path, rel: str) -> str:
    """The fingerprint of a file as it is now: MISSING if there is none, "" if it can't be read."""
    path = root / rel
    if not path.exists():
        return MISSING
    text = _text(path)
    return fingerprint(text) if text is not None else ""


def _after(root: Path, tool: str, tin: Dict[str, Any], rel: str) -> Optional[str]:
    """The fingerprint of the file once this edit is made, when it can be worked out."""
    if tool == "Write":
        return fingerprint(str(tin.get("content") or ""))
    if tool not in ("Edit", "MultiEdit"):
        return None
    text = _text(root / rel)
    if text is None:
        return None
    edits = [tin] if tool == "Edit" else [e for e in tin.get("edits") or [] if isinstance(e, dict)]
    for edit in edits:
        old, new = str(edit.get("old_string") or ""), str(edit.get("new_string") or "")
        if not old or old not in text:
            return None
        text = text.replace(old, new) if edit.get("replace_all") else text.replace(old, new, 1)
    return fingerprint(text)


def restores(root: Path, action: Action, tin: Dict[str, Any], undo: Dict[str, List[str]]) -> Set[str]:
    """The files this action puts back the way they were before a break this session. Claude is told to
    undo a break, so undoing one is never blocked."""
    found: Set[str] = set()
    if not undo:
        return found
    for rel, _, _ in action.edits:
        if rel in undo and _after(root, action.tool, tin, rel) in undo[rel]:
            found.add(rel)
    for rel, how in action.writes:
        if how == "delete" and MISSING in (undo.get(rel) or []):
            found.add(rel)
    return found


def _untracked(root: Path, rel: str) -> bool:
    return git(root, "ls-files", "--error-unmatch", "--", rel) is None


def changed_paths(root: Path) -> List[str]:
    """Files with uncommitted changes, and files changed in commits not pushed yet."""
    found: List[str] = []
    fields = (git(root, "status", "--porcelain", "-z", "--untracked-files=all") or "").split("\0")
    skip = False
    for item in fields:
        if skip:
            skip = False
            continue
        if len(item) > 3:
            found.append(item[3:])
            skip = item[0] in "RC"
    if git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"):
        found.extend(p for p in (git(root, "diff", "--name-only", "@{upstream}...HEAD") or "").splitlines() if p)
    return found


@dataclass
class Hit:
    rule: Rule
    what: str          # what the action did, in a few words and without values
    hint: str = ""     # what to do instead


def _matches(pattern: "re.Pattern[str]", words: List[str]) -> bool:
    return any(pattern.search(view) for view in shell.views(words))


def _hit(root: Path, rule: Rule, action: Action, state: Dict[str, Any]) -> Optional[Hit]:
    check = rule.check
    instead = str(check.get("instead") or "")
    deny = check.get("deny") or {}
    paths = list(deny.get("paths") or [])
    if deny.get("text"):
        where = paths or rule.scope
        text = re.compile(str(deny["text"]))
        for rel, old, new in action.edits:
            if rel in action.restores:
                continue
            if (not where or any(globs.matches(g, rel) for g in where)) and \
                    len(text.findall(new)) > len(text.findall(old)):
                return Hit(rule, f"the edit to `{rel}` adds what the rule forbids", instead)
    elif paths:
        for rel, _, _ in action.edits:
            if rel not in action.restores and any(globs.matches(g, rel) for g in paths):
                return Hit(rule, f"editing `{rel}`", instead)
        for rel, how in action.writes:
            if how == "restore" or rel in action.restores or not any(globs.matches(g, rel) for g in paths):
                continue
            if how == "delete" and _untracked(root, rel):
                continue  # removing a file git doesn't have yet undoes its creation
            return Hit(rule, f"changing `{rel}` from Bash", instead)
        if action.opaque:
            for pattern in paths:
                prefix = _static_prefix(pattern)
                if prefix and prefix in action.command:
                    return Hit(rule, f"inline code that may change `{prefix}`", instead)
    for pattern in deny.get("commands") or []:
        rx = re.compile(str(pattern))
        for words in action.commands:
            if _matches(rx, words):
                return Hit(rule, f"running `{shell.signature(words)}`", instead)
    gate = check.get("gate") or {}
    if gate.get("before") and action.commands:
        before = re.compile(str(gate["before"]))
        for k, words in enumerate(action.commands):
            if not _matches(before, words):
                continue
            if gate.get("ran"):
                ran = re.compile(str(gate["ran"]))
                if any(_matches(ran, w) for w in action.commands[:k]):
                    continue
                ran_at = (state.get("ran") or {}).get(rule.key)
                if ran_at is not None and float(ran_at) >= float(state.get("edited") or 0):
                    continue
                return Hit(rule, f"running `{shell.signature(words)}` without what must run first", instead)
            if gate.get("changed"):
                if any(globs.matches(str(gate["changed"]), p) for p in changed_paths(root)):
                    continue
                return Hit(rule, f"running `{shell.signature(words)}` without a change to `{gate['changed']}`",
                           instead or f"change `{gate['changed']}` first")
    return None


def violations(root: Path, rules: List[Rule], action: Action, state: Dict[str, Any]) -> List[Hit]:
    """The rules this action would break, at most one hit per rule."""
    hits = []
    for rule in rules:
        hit = _hit(root, rule, action, state)
        if hit is not None:
            hits.append(hit)
    return hits


def gates_ran(rules: List[Rule], action: Action) -> List[str]:
    """Keys of the rules whose gate waits on a command this action runs."""
    keys = []
    for rule in rules:
        ran = (rule.check.get("gate") or {}).get("ran")
        if ran and any(_matches(re.compile(str(ran)), w) for w in action.commands):
            keys.append(rule.key)
    return keys


def has_ran_gates(rules: List[Rule]) -> bool:
    return any((r.check.get("gate") or {}).get("ran") for r in rules)


# ---------------------------------------------------------------- counting breaks

def adopt(root: Path, ledger: Ledger, line: Line, key: str = "") -> Entry:
    """A ledger entry for a line a person wrote, so its breaks can be counted. The line is not changed."""
    scope = instructions.frontmatter_paths(instructions.read_lines(root / line.file))[0] or [] \
        if line.file.startswith(RULES_REL + "/") else []
    entry: Entry = {
        "id": key if key and ledger.get(key) is None else ledger.new_id(line.text),
        "kind": "rule",
        "status": "active",
        "home": line.file,
        "text": line.text,
        "why": "",
        "source": HAND,
        "where": {"paths": scope} if scope else {"everywhere": True},
        "breaks": [],
        "stage": "remind",
        "history": [{"on": today(), "event": "noted, to count its breaks"}],
    }
    ledger.add(entry)
    return entry


def line_of(root: Path, rule: Rule) -> Optional[Line]:
    if rule.entry is not None:
        return instructions.locate(root, rule.entry)
    if not rule.file:
        return None
    want = textsim.normalize(rule.text)
    return next((l for l in instructions.scan_file(root, root / rule.file) if textsim.normalize(l.text) == want),
                None)


def set_stage(root: Path, entry: Entry, stage: str) -> None:
    """Move a rule up or down the ladder; the plugin's own line shows [enforced] while it blocks."""
    before = instructions.render(entry)
    line = instructions.locate(root, entry) if entry.get("source") != HAND else None
    entry["stage"] = stage
    if line is not None and line.raw.strip() == before:
        instructions.replace_at(root, line.file, line.lineno, instructions.render(entry))


def add_break(root: Path, entry: Entry, what: str, by: str) -> bool:
    """Count a break of a rule. True when this break makes its next attempt blocked."""
    breaks = entry.setdefault("breaks", [])
    breaks.append({"on": today(), "what": what, "by": by})
    entry.setdefault("history", []).append({"on": today(), "event": "broken", "what": what})
    if len(breaks) >= block_after() and entry.get("stage") != "block":
        set_stage(root, entry, "block")
        return True
    return False


def take_back(root: Path, entry: Entry) -> None:
    """Undo the last break a check counted (a false alarm), stepping back down the ladder if it was the one."""
    breaks = entry.get("breaks") or []
    for k in range(len(breaks) - 1, -1, -1):
        if breaks[k].get("by") == "check":
            del breaks[k]
            break
    if len(breaks) < block_after() and entry.get("stage") == "block":
        set_stage(root, entry, "remind")


# ---------------------------------------------------------------- what Claude is told

def _quote(text: str) -> str:
    return "\"" + text.strip().rstrip(".") + ".\""


def where_words(root: Path, rule: Rule) -> str:
    line = line_of(root, rule)
    at = f"{line.file}:{line.lineno}" if line is not None else (rule.file or "the ledger")
    if rule.entry is None or rule.entry.get("source") == HAND:
        return f"{at}, written by hand"
    return f"`{rule.key}`, {instructions.attribution(rule.entry)}, in {at}"


def break_note(root: Path, rule: Rule, what: str, blocked_now: bool, breaks: int) -> str:
    deny = rule.check.get("deny") or {}
    if rule.check.get("gate"):
        fix = "Do that now, before you go on."
    elif deny.get("paths") or deny.get("text"):
        fix = "Tell the user, and undo it unless they asked for exactly this: putting the file back is allowed."
    else:
        fix = "Tell the user, and undo what it changed unless they asked for exactly this, without breaking it again."
    hint = f" Instead: {rule.check['instead']}." if rule.check.get("instead") else ""
    if blocked_now:
        tail = "From now on this is blocked before it runs."
    else:
        left = max(1, block_after() - breaks)
        tail = f"{left} more break(s) and it is blocked."
    return f"That broke the rule {_quote(rule.text)} ({where_words(root, rule)}): {what}.{hint} {fix} {tail}"


def deny_reason(root: Path, hits: List[Hit]) -> str:
    parts = []
    for hit in hits[:2]:
        rule = hit.rule
        why = f" Why: {rule.why.strip().rstrip('.')}." if rule.why else ""
        hint = f" Instead: {hit.hint}." if hit.hint else ""
        n = rule.breaks
        enforced = f"it was broken {n} time(s) already, so it is enforced" if n else "it is enforced"
        parts.append(f"{hit.what} breaks the rule {_quote(rule.text)} ({where_words(root, rule)}), and "
                     f"{enforced}.{why}{hint}")
    ids = " ".join(h.rule.key for h in hits[:2])
    return ("never-say-it-twice blocked this: " + " Also: ".join(parts) +
            f" Only the user can lift this block. If they want it anyway, ask them to type "
            f"/never-say-it-twice:allow {ids} (for this session), or to change or end the rule. "
            "Don't look for another way around it.")
