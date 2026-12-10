"""Which files a Bash command may write to.

Rough on purpose: it reads redirections and the usual file-changing programs, follows `cd`,
errs on the side of "may write", and says when the command runs inline code it can't read.
"""

from __future__ import annotations

import os
import re
import shlex
from typing import List, Tuple

# '> file', '>> file', '2> file', '&> file', '>| file', but not '2>&1' or '>&2'.
_REDIRECT = re.compile(r"(?<![<>])(?:&|\d)?>>?\|?\s*(?!&)([^\s;&|<>()]+)")
_SEPARATORS = re.compile(r"&&|\|\||[;|&\n()]")
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_WRAPPERS = {"sudo", "env", "command", "exec", "nohup", "time", "nice", "xargs", "builtin"}
_WRITE_ALL = {"tee", "sponge", "truncate", "rm", "unlink", "shred", "touch", "mv"}
_WRITE_LAST = {"cp", "install", "rsync", "ln", "scp"}
_IN_PLACE = {"sed", "perl", "ruby"}
_INTERPRETERS = {"python", "python3", "node", "ruby", "perl", "php", "bash", "sh", "zsh", "deno", "bun"}
_INLINE_FLAGS = {"-c", "-e", "-E", "--eval", "-p", "--print", "-pe", "-pi", "-ne", "-ie", "-"}


def _words(simple: str) -> List[str]:
    try:
        return shlex.split(simple, posix=True)
    except ValueError:  # unbalanced quotes: a fragment of a larger command
        return simple.split()


def _join(base: str, path: str) -> str:
    path = os.path.expanduser(path)
    if os.path.isabs(path) or not base:
        return os.path.normpath(path)
    return os.path.normpath(os.path.join(base, path))


def written_paths(command: str, cwd: str = "") -> Tuple[List[str], bool]:
    """(paths the command may write, resolved against cwd and any `cd` in the command;
    whether it runs inline code that could write anything)."""
    here = cwd
    folders = [cwd]
    found: List[str] = []
    opaque = False
    for simple in _SEPARATORS.split(command):
        words = _words(simple)
        while words and (_ASSIGNMENT.match(words[0]) or words[0] in _WRAPPERS):
            words = words[1:]
        if not words:
            continue
        prog = os.path.basename(words[0])
        rest = words[1:]
        args = [w for w in rest if not w.startswith("-")]
        flags = [w for w in rest if w.startswith("-")]
        paths: List[str] = []
        if prog in ("cd", "pushd"):
            here = _join(here, args[0] if args else "~")
            folders.append(here)
        elif prog in _WRITE_ALL:
            paths = args
        elif prog in _WRITE_LAST and args:
            paths = args[-1:]
        elif prog in _IN_PLACE and any(re.match(r"^-[A-Za-z]*i", f) or f.startswith("--in-place") for f in flags):
            paths = args
        elif prog == "dd":
            paths = [w[3:] for w in rest if w.startswith("of=")]
        elif prog == "git" and args and args[0] in ("rm", "mv", "checkout", "restore", "apply"):
            paths = args[1:]
        if prog.rstrip("0123456789.") in _INTERPRETERS and (
                any(w in _INLINE_FLAGS for w in rest) or "<<" in simple):
            opaque = True
        found.extend(_join(here, p) for p in paths if p)
    # A redirection could follow any of the `cd`s, so try its target from each folder.
    for match in _REDIRECT.finditer(command):
        target = match.group(1).strip("'\"")
        found.extend(_join(folder, target) for folder in folders if target)
    return found, opaque
