"""Look for secrets in everything the plugin keeps, and scrub the plugin's own lines in place.

The plugin's own lines are its block in CLAUDE.md, the rules files it made, and the ledger.
Lines a person wrote are reported, never changed.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set

from . import instructions, scrub
from .ledger import Ledger, LedgerError
from .project import LEDGER_REL, RULES_REL, relpath


@dataclass
class Finding:
    file: str
    lineno: int
    kinds: List[str]
    owned: bool  # one of the plugin's own lines

    def __str__(self) -> str:
        who = "kept by the plugin" if self.owned else "written by hand"
        return f"{self.file}:{self.lineno}: looks like {', '.join(self.kinds)} ({who})"


def kept_files(root: Path) -> List[Path]:
    files = instructions.instruction_files(root)
    ledger = root / LEDGER_REL
    if ledger.is_file():
        files.append(ledger)
    return files


def _owned(root: Path, path: Path, lines: List[str]) -> Set[int]:
    """Indexes of the lines the plugin owns in this file."""
    rel = relpath(root, path)
    if rel == LEDGER_REL:
        return set(range(len(lines)))
    if rel.startswith(RULES_REL + "/"):
        _, body_start = instructions.frontmatter_paths(lines)
        return set(range(len(lines))) if instructions._is_plugin_rules_file(lines, body_start) else set()
    block = instructions._block(lines)
    return set(range(block[0], min(block[1] + 1, len(lines)))) if block else set()


def find(root: Path, env: Optional[Iterable[str]] = None) -> List[Finding]:
    env = sorted(scrub.env_values(root)) if env is None else list(env)
    found: List[Finding] = []
    for path in kept_files(root):
        lines = instructions.read_lines(path)
        owned = _owned(root, path, lines)
        for i, line in enumerate(lines):
            spans = scrub.find(line, env)
            if spans:
                kinds: List[str] = []
                for _, _, kind in spans:
                    if kind not in kinds:
                        kinds.append(kind)
                found.append(Finding(relpath(root, path), i + 1, kinds, i in owned))
    return found


def fix(root: Path, env: Optional[Iterable[str]] = None) -> List[Finding]:
    """Scrub the plugin's own lines in place. Returns what was fixed."""
    env = sorted(scrub.env_values(root)) if env is None else list(env)
    fixed = [f for f in find(root, env) if f.owned]
    by_file: Dict[str, List[Finding]] = {}
    for finding in fixed:
        by_file.setdefault(finding.file, []).append(finding)
    for rel, items in by_file.items():
        if rel == LEDGER_REL:
            try:
                Ledger(root).save(env)
                continue
            except LedgerError:
                pass  # not valid JSON: scrub it line by line below
        path = root / rel
        lines = instructions.read_lines(path)
        for finding in items:
            lines[finding.lineno - 1] = scrub.scrub(lines[finding.lineno - 1], env)[0]
        instructions.write_lines(path, lines)
    return fixed


def changed_since(root: Path, when: Optional[float]) -> bool:
    """Has any file the plugin keeps changed since `when` (a time.time() value)?"""
    if not when:
        return True
    for path in kept_files(root):
        try:
            if path.stat().st_mtime >= when:
                return True
        except OSError:
            continue
    return False
