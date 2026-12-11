"""Reading a Bash command: its simple commands, the files it may change, and a short signature.

Rough on purpose. It splits on unquoted `;`, `&`, `|`, `(`, `)`, backticks and newlines, skips
comments and heredoc bodies, reads redirections and the usual file-changing programs, follows
`cd`, errs on the side of "may write", and says when the command runs inline code it can't read.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\+?=")
_KEYWORDS = {"if", "then", "else", "elif", "fi", "do", "done", "while", "until", "for", "case", "esac", "!", "{",
             "}", "[[", "function", "select", "coproc"}
# Programs that run another command, and their options that take a value.
_WRAPPERS = {
    "sudo": {"-u", "-g", "-h", "-p", "-C", "-D", "-r", "-t", "-U", "--user", "--group", "--host", "--prompt"},
    "doas": {"-u", "-C"},
    "env": {"-u", "-C", "-S", "--unset", "--chdir", "--split-string"},
    "command": set(), "builtin": set(), "exec": {"-a"}, "nohup": set(), "time": {"-f", "-o"},
    "nice": {"-n", "--adjustment"}, "timeout": {"-s", "-k", "--signal", "--kill-after"},
    "xargs": {"-I", "-i", "-n", "-P", "-L", "-l", "-s", "-d", "-E", "-e", "-a", "--max-args", "--max-procs",
              "--delimiter", "--arg-file", "--replace", "--max-lines"},
    "stdbuf": {"-i", "-o", "-e"}, "caffeinate": set(), "unbuffer": set(), "chronic": set(),
}
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}

_WRITE_ALL = {"tee", "sponge", "truncate", "touch", "mkdir", "mv"}
_DELETE = {"rm", "unlink", "shred", "rmdir"}
_WRITE_LAST = {"cp", "install", "rsync", "ln", "scp"}
_IN_PLACE = {"sed", "gsed", "perl", "ruby"}
_INTERPRETERS = {"python", "python3", "node", "ruby", "perl", "php", "bash", "sh", "zsh", "deno", "bun"}
_INLINE_FLAGS = {"-c", "-e", "-E", "--eval", "-p", "--print", "-pe", "-pi", "-ne", "-ie", "-"}

# Runners that start another program: `npx jest` runs jest.
_RUNNER_ALONE = {"npx", "bunx", "pnpx"}
_RUNNER_SUB = {"pnpm": {"exec", "dlx"}, "yarn": {"exec", "dlx"}, "npm": {"exec"}, "bun": {"x"}, "uv": {"run"},
               "poetry": {"run"}, "pipenv": {"run"}, "pdm": {"run"}, "hatch": {"run"}, "rye": {"run"},
               "bundle": {"exec"}}
_PYTHON = re.compile(r"^python(?:\d+(?:\.\d+)*)?$")

# Programs whose first word is a subcommand worth naming: `git commit`, `npm run test:unit`.
_HAS_SUBCOMMANDS = {
    "npm", "pnpm", "yarn", "bun", "npx", "bunx", "deno", "git", "gh", "docker", "docker-compose", "podman", "cargo",
    "go", "pip", "pip3", "uv", "poetry", "pipenv", "pdm", "hatch", "make", "just", "task", "rails", "rake",
    "bundle", "terraform", "helm", "kubectl", "dotnet", "mvn", "gradle", "gradlew", "composer", "brew", "apt",
    "apt-get", "systemctl", "aws", "gcloud", "az", "heroku", "vercel", "netlify", "flyctl", "firebase", "supabase",
    "prisma", "turbo", "nx", "lerna", "artisan", "alembic", "django-admin", "flask", "mix", "dart", "flutter",
}
_RUN_WORDS = {"run", "run-script", "exec", "x", "dlx"}
_PLAIN = re.compile(r"^[A-Za-z][\w:-]{0,40}$")
# A one-line command substitution in double-quoted text. Longer ones (a heredoc commit message) are left
# alone: they rarely run anything but `cat`, and their text is not a command.
# A heredoc inside a substitution, as in git commit -m "$(cat <<'EOF' ... EOF\n)": its text is not a command.
_HEREDOC_SUB = re.compile(r"\$\(([^()\n]*?)<<-?[ \t]*(['\"]?)([A-Za-z_]\w*)\2([^\n]*)\n.*?\n[ \t]*\3[ \t]*\n\s*\)",
                          re.S)
_QUOTED_SUB = re.compile(r"\$\(([^()\n]+)\)|(?<!\\)`([^`\n]+?)(?<!\\)`")
# Options before a subcommand that take a value: `git -C repo commit` is `git commit`.
_VALUE_OPTIONS = {
    "git": {"-C", "-c", "--git-dir", "--work-tree", "--namespace"},
    "npm": {"--prefix", "-w", "--workspace"},
    "pnpm": {"-C", "--dir", "-F", "--filter"},
    "yarn": {"--cwd"},
    "bun": {"--cwd"},
    "make": {"-C", "-f", "--directory", "--file"},
    "just": {"-f", "--justfile", "-d", "--working-directory"},
    "docker": {"-H", "--host", "-c", "--context", "--config", "-l", "--log-level"},
    "kubectl": {"-n", "--namespace", "--context", "--kubeconfig", "-s", "--server"},
    "cargo": {"-C", "-Z", "--config"},
    "go": {"-C"},
    "gh": {"-R", "--repo"},
    "uv": {"--directory", "--project"},
    "poetry": {"-C", "--directory", "-P", "--project"},
}


@dataclass
class _Segment:
    words: List[str] = field(default_factory=list)
    redirects: List[str] = field(default_factory=list)  # files written by >, >>, &>, >|
    heredoc: bool = False
    subs: List[str] = field(default_factory=list)  # what "$(...)" or "`...`" inside double quotes runs


def _skip_heredocs(command: str, i: int, docs: List[Tuple[str, bool]]) -> int:
    """Skip heredoc bodies that start at i; returns where the command goes on."""
    for delimiter, strip_tabs in docs:
        while i < len(command):
            j = command.find("\n", i)
            line = command[i:] if j < 0 else command[i:j]
            i = len(command) if j < 0 else j + 1
            if (line.lstrip("\t") if strip_tabs else line).rstrip("\r") == delimiter:
                break
    return i


def _segments(command: str) -> List[_Segment]:
    """Split a command line into simple commands, with quotes, escapes, comments and heredocs read."""
    segments: List[_Segment] = []
    seg = _Segment()
    word: Optional[str] = None
    target = ""  # what the next word is: "out" (a file written), "in" (a file read), "doc" (a heredoc delimiter)
    strip_tabs = False
    docs: List[Tuple[str, bool]] = []
    command = _HEREDOC_SUB.sub(lambda m: f"$({m.group(1)}{m.group(4)})", command)
    i, n = 0, len(command)

    def end_word() -> None:
        nonlocal word, target
        if word is None:
            return
        if target == "out":
            seg.redirects.append(word)
        elif target == "doc":
            docs.append((word, strip_tabs))
        elif target != "in":
            seg.words.append(word)
        word, target = None, ""

    def end_segment() -> None:
        nonlocal seg, target
        end_word()
        target = ""
        if seg.words or seg.redirects or seg.subs:
            segments.append(seg)
        seg = _Segment()

    while i < n:
        c = command[i]
        if c == "\\":
            if command.startswith("\n", i + 1):
                i += 2
                continue
            word = (word or "") + command[i + 1:i + 2]
            i += 2
            continue
        if c == "'":
            j = command.find("'", i + 1)
            j = n if j < 0 else j
            word = (word or "") + command[i + 1:j]
            i = j + 1
            continue
        if c == '"':
            j, buf = i + 1, []
            while j < n and command[j] != '"':
                if command[j] == "\\" and j + 1 < n and command[j + 1] in '"\\$`\n':
                    if command[j + 1] != "\n":
                        buf.append(command[j + 1])
                    j += 2
                    continue
                buf.append(command[j])
                j += 1
            word = (word or "") + "".join(buf)
            quoted = command[i + 1:j]
            if "\n" not in quoted:
                seg.subs.extend(m.group(1) or m.group(2) for m in _QUOTED_SUB.finditer(quoted))
            i = j + 1
            continue
        if c == "#" and word is None:
            while i < n and command[i] != "\n":
                i += 1
            continue
        if c in " \t\r":
            end_word()
            i += 1
            continue
        if c == "\n":
            end_segment()
            i += 1
            if docs:
                i = _skip_heredocs(command, i, docs)
                docs.clear()
            continue
        if c == ">" or (c == "&" and command.startswith(">", i + 1)):
            if c == ">" and word is not None and word.isdigit():
                word = None  # a file descriptor, as in 2>file
            else:
                end_word()
            i += 2 if c == "&" else 1
            if command.startswith((">", "|"), i):
                i += 1
            if command.startswith("&", i):  # >&2, >&-: a descriptor, not a file
                i += 1
                fd = re.match(r"\d+|-", command[i:])
                if fd:
                    i += fd.end()
                    continue
            target = "out"
            continue
        if c == "<":
            end_word()
            if command.startswith("<<<", i):
                i, target = i + 3, "in"
            elif command.startswith("<<", i):
                i += 2
                strip_tabs = command.startswith("-", i)
                i += 1 if strip_tabs else 0
                seg.heredoc = True
                target = "doc"
            elif command.startswith("<(", i):
                i += 1  # process substitution: the command inside is read as its own
            else:
                i, target = i + 1, "in"
            continue
        if c in ";&|()`":
            if c == "(" and word == "$":
                word = None  # $( ... ): the command inside is read as its own
            end_segment()
            i += 1
            continue
        word = (word or "") + c
        i += 1
    end_segment()
    return segments


def _strip(words: List[str]) -> List[str]:
    """Drop leading VAR=value assignments, shell keywords and wrappers like sudo, env or nohup."""
    words = list(words)
    while words:
        first = words[0]
        if _ASSIGNMENT.match(first) or first in _KEYWORDS:
            words.pop(0)
            continue
        name = os.path.basename(first)
        if name not in _WRAPPERS:
            break
        takes_value = _WRAPPERS[name]
        words.pop(0)
        while words and words[0].startswith("-") and words[0] != "-":
            flag = words.pop(0)
            if flag == "--":
                break
            if flag in takes_value and words:
                words.pop(0)
        if name == "timeout" and words:
            words.pop(0)  # the duration
    return words


def _inner(words: List[str]) -> Optional[str]:
    """The command string that `sh -c '...'` or `eval ...` runs."""
    prog = os.path.basename(words[0])
    if prog == "eval":
        return " ".join(words[1:])
    if prog in _SHELLS:
        for k in range(1, len(words) - 1):
            if re.fullmatch(r"-[A-Za-z]*c[A-Za-z]*", words[k]):
                return words[k + 1]
    return None


def commands(command: str, _depth: int = 0) -> List[List[str]]:
    """The simple commands in a command line, each as its words without leading VAR=value
    assignments and wrappers. What `sh -c '...'`, `eval` and "$(...)" run is read too."""
    found: List[List[str]] = []
    for seg in _segments(command):
        words = _strip(seg.words)
        if words:
            found.append(words)
        if _depth >= 3:
            continue
        inner = _inner(words) if words else None
        for text in ([inner] if inner else []) + seg.subs:
            found.extend(commands(text, _depth + 1))
    return found


def _drop_options(prog: str, rest: List[str]) -> List[str]:
    """The words after a program, without the options before its subcommand: `git -C repo commit -m x`
    gives `commit -m x`. Only for programs whose options are known."""
    takes = _VALUE_OPTIONS.get(prog)
    if takes is None:
        return rest
    k = 0
    while k < len(rest) and rest[k].startswith("-") and rest[k] != "-":
        if rest[k] == "--":
            return rest[k + 1:]
        k += 2 if rest[k] in takes else 1
    return rest[k:]


def views(words: List[str]) -> List[str]:
    """The ways a simple command is matched: as written, without options before its subcommand
    (`git -C repo commit` is also `git commit`), without `run` (`pnpm run lint` is also `pnpm lint`),
    and without a runner (`npx jest` is also `jest`)."""
    out = [" ".join(words)]
    prog = os.path.basename(words[0])
    rest = _drop_options(prog, words[1:])
    if len(rest) != len(words) - 1:
        out.append(" ".join([words[0]] + rest))
    if prog in ("npm", "pnpm", "yarn", "bun") and len(rest) > 1 and rest[0] in ("run", "run-script"):
        return out + [" ".join([words[0]] + rest[1:])]  # `pnpm run lint` is also `pnpm lint`
    if prog in _RUNNER_ALONE:
        pass
    elif rest and rest[0] in _RUNNER_SUB.get(prog, ()):
        rest = rest[1:]
    elif _PYTHON.match(prog) and len(rest) >= 2 and rest[0] == "-m":
        rest = rest[1:]
    else:
        return out
    while rest and rest[0].startswith("-"):
        rest = rest[1:]
    if rest:
        out.append(" ".join(rest))
    return out


def signature(words: List[str]) -> str:
    """A short name for a simple command, without values: `npm run test:unit`, `git commit`, `psql`.
    Pass the words from commands(), which has already dropped leading VAR=value assignments."""
    if not words:
        return ""
    prog = os.path.basename(words[0])
    out = [prog]
    if _PYTHON.match(prog) and len(words) > 2 and words[1] == "-m" and _PLAIN.match(words[2]):
        return f"{prog} -m {words[2]}"
    if prog in _HAS_SUBCOMMANDS or prog.endswith("gradlew"):
        rest = _drop_options(prog, words[1:])
        for k, word in enumerate(rest):
            if word.startswith("-"):
                continue
            if _PLAIN.match(word):
                out.append(word)
                if word in _RUN_WORDS:
                    nxt = next((w for w in rest[k + 1:] if not w.startswith("-")), "")
                    if _PLAIN.match(nxt):
                        out.append(nxt)
            break
    return " ".join(out)


def _join(base: str, path: str) -> str:
    path = os.path.expanduser(path)
    if os.path.isabs(path) or not base:
        return os.path.normpath(path)
    return os.path.normpath(os.path.join(base, path))


def _in_place_files(prog: str, rest: List[str]) -> List[str]:
    """The files `sed -i` or `perl -pi -e` changes: its arguments without the script."""
    files: List[str] = []
    script_given = skip = False
    for k, word in enumerate(rest):
        if skip:
            skip = False
            continue
        if word in ("-e", "--expression", "-f", "--file") or (
                prog in ("perl", "ruby") and re.fullmatch(r"-[A-Za-z]*e", word)):
            script_given = skip = True
            continue
        if word == "-i" and k + 1 < len(rest) and re.fullmatch(r"|\.\w*", rest[k + 1]):
            skip = True  # BSD sed: -i '' or -i .bak
            continue
        if not word.startswith("-"):
            files.append(word)
    if prog in ("sed", "gsed") and not script_given:
        files = files[1:]  # the first word is the script
    return files


def writes(command: str, cwd: str = "", _depth: int = 0) -> Tuple[List[Tuple[str, str]], bool]:
    """(paths the command may change, each with how: "write", "delete" or "restore" (git checkout or
    restore); whether it runs inline code that could write anything). Paths are resolved against
    cwd and any `cd` before them."""
    here = cwd
    found: List[Tuple[str, str]] = []
    opaque = False
    for seg in _segments(command):
        found.extend((_join(here, t), "write") for t in seg.redirects if t and not t.startswith("/dev/"))
        words = _strip(seg.words)
        if _depth < 3:
            for text in seg.subs:
                more, more_opaque = writes(text, here, _depth + 1)
                found.extend(more)
                opaque = opaque or more_opaque
        if not words:
            continue
        prog = os.path.basename(words[0])
        rest = words[1:]
        args = [w for w in rest if not w.startswith("-")]
        flags = [w for w in rest if w.startswith("-")]
        how, paths = "write", []  # type: Tuple[str, List[str]]
        if prog in ("cd", "pushd"):
            here = _join(here, args[0] if args else "~")
        elif prog in _DELETE:
            how, paths = "delete", args
        elif prog in _WRITE_ALL:
            paths = args
        elif prog in _WRITE_LAST and args:
            paths = args[-1:]
        elif prog in _IN_PLACE and any(re.match(r"^-[A-Za-z]*i", f) or f.startswith("--in-place") for f in flags):
            paths = _in_place_files(prog, rest)
        elif prog == "dd":
            paths = [w[3:] for w in rest if w.startswith("of=")]
        elif prog == "git" and args:
            if args[0] == "rm":
                how, paths = "delete", args[1:]
            elif args[0] == "mv":
                paths = args[1:]
            elif args[0] in ("checkout", "restore"):
                how, paths = "restore", args[1:]
        found.extend((_join(here, p), how) for p in paths if p)
        inner = _inner(words)
        if inner is not None and _depth < 3:
            more, more_opaque = writes(inner, here, _depth + 1)
            found.extend(more)
            opaque = opaque or more_opaque
        elif prog.rstrip("0123456789.") in _INTERPRETERS and (
                any(w in _INLINE_FLAGS for w in rest) or seg.heredoc):
            opaque = True
    return found, opaque


def written_paths(command: str, cwd: str = "") -> Tuple[List[str], bool]:
    """(paths the command may write, resolved against cwd and any `cd` in the command;
    whether it runs inline code that could write anything)."""
    found, opaque = writes(command, cwd)
    return [path for path, _ in found], opaque
