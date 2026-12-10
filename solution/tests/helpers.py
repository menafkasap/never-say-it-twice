"""Shared test helpers: a throwaway git project, and fake secrets built at run time.

Fake secrets are assembled from pieces so that no secret-shaped string sits in this
repo's files (the repo's ./check would flag it).
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Dict, Optional

SOLUTION = Path(__file__).resolve().parent.parent
if str(SOLUTION) not in sys.path:
    sys.path.insert(0, str(SOLUTION))

TODAY = "2026-12-10"


def fake(kind: str) -> str:
    """A secret-shaped string, built at run time."""
    body = "Q7xK2mP9vL4nR8tW3yZ6aB1cD5eF0gH"
    if kind == "anthropic":
        return "sk-" + "ant-" + body
    if kind == "github":
        return "gh" + "p_" + body + "AbCd"
    if kind == "aws":
        return "AK" + "IA" + "QWERTYUIOPASDFGH"
    if kind == "random":
        return "x9" + body + "42"
    if kind == "url":
        return "postgres" + "://admin:" + "hunter2pass" + "@db.internal:5432/app"
    raise ValueError(kind)


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout


def run_plugin(*args: str, stdin: str = "", env: Optional[Dict[str, str]] = None,
               cwd: Optional[Path] = None) -> "subprocess.CompletedProcess[str]":
    """Run the plugin the way Claude Code does: through scripts/run."""
    return subprocess.run(["sh", str(SOLUTION / "scripts" / "run"), *args], input=stdin, capture_output=True,
                          text=True, timeout=30, env=env, cwd=cwd)


class ProjectCase(unittest.TestCase):
    """Each test gets a fresh git project with a person's name set, and today's date pinned."""

    files: Dict[str, str] = {}

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        git(self.root, "init", "-q", "-b", "main")
        git(self.root, "config", "user.name", "Test Person")
        git(self.root, "config", "user.email", "test@localhost")
        for rel, text in self.files.items():
            self.write(rel, text)
        if self.files:
            git(self.root, "add", "-A")
            git(self.root, "commit", "-q", "-m", "start")
        self._env = {k: os.environ.get(k) for k in ("CLAUDE_PROJECT_DIR", "NSIT_TODAY", "CLAUDE_PLUGIN_DATA")}
        os.environ["CLAUDE_PROJECT_DIR"] = str(self.root)
        os.environ["NSIT_TODAY"] = TODAY
        self._data = tempfile.TemporaryDirectory()
        os.environ["CLAUDE_PLUGIN_DATA"] = self._data.name

    def tearDown(self) -> None:
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()
        self._data.cleanup()

    def write(self, rel: str, text: str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def read(self, rel: str) -> str:
        return (self.root / rel).read_text(encoding="utf-8")

    def exists(self, rel: str) -> bool:
        return (self.root / rel).exists()

    def every_written_file(self) -> str:
        """Everything the plugin may have written, as one string."""
        parts = []
        for rel in ("CLAUDE.md", ".claude/CLAUDE.md", ".claude/never-say-it-twice/ledger.json"):
            if self.exists(rel):
                parts.append(self.read(rel))
        rules = self.root / ".claude" / "rules"
        if rules.is_dir():
            parts.extend(p.read_text(encoding="utf-8") for p in rules.rglob("*.md"))
        return "\n".join(parts)


def line_of(text: str, needle: str) -> Optional[int]:
    for number, line in enumerate(text.splitlines(), start=1):
        if needle in line:
            return number
    return None
