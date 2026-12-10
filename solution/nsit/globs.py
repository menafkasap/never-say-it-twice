"""Globs for `paths:`, read the way Claude Code reads them in .claude/rules.

'src/**' is everything under src/, '**/*.ts' any .ts file, '*.md' any .md file at any
depth, '/README.md' only the top-level one, and 'src/**/*.{ts,tsx}' takes braces.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Pattern

_GLOB_CHARS = set("*?[{")


def has_glob(pattern: str) -> bool:
    return any(c in _GLOB_CHARS for c in pattern)


@lru_cache(maxsize=1024)
def compile_glob(pattern: str) -> Pattern[str]:
    glob = pattern.strip()
    anchored = glob.startswith("/")
    glob = glob.lstrip("/")
    if glob.startswith("./"):
        glob = glob[2:]
    if glob.endswith("/"):
        glob += "**"
    basename_only = "/" not in glob and not anchored
    out = []
    i = 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
            continue
        if glob.startswith("/**", i) and i + 3 == len(glob):
            out.append("(?:/.*)?")
            i += 3
            continue
        if glob.startswith("**", i):
            out.append(".*")
            i += 2
            continue
        char = glob[i]
        if char == "*":
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        elif char == "{" and "}" in glob[i:]:
            close = glob.index("}", i)
            options = glob[i + 1:close].split(",")
            out.append("(?:" + "|".join(re.escape(o) for o in options) + ")")
            i = close + 1
            continue
        elif char == "[" and "]" in glob[i + 1:]:
            close = glob.index("]", i + 1)
            out.append(glob[i:close + 1])
            i = close + 1
            continue
        else:
            out.append(re.escape(char))
        i += 1
    regex = "".join(out)
    if basename_only:
        regex = "(?:.*/)?" + regex
    return re.compile(regex + r"\Z")


def matches(pattern: str, path: str) -> bool:
    """Does the project-relative POSIX path match the glob?"""
    while path.startswith("./"):
        path = path[2:]
    return bool(compile_glob(pattern).match(path))


def any_match(pattern: str, paths: Iterable[str]) -> bool:
    rx = compile_glob(pattern)
    return any(rx.match(p) for p in paths)


def normalize(root: Path, pattern: str) -> str:
    """Tidy a path given by Claude: drop './', and turn a plain folder into 'folder/**'."""
    pattern = pattern.strip().strip("`")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    if not has_glob(pattern) and (Path(root) / pattern.strip("/")).is_dir():
        return pattern.strip("/") + "/**"
    return pattern
